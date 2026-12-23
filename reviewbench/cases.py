"""Case Preparation context: frozen datasets of review cases.

A dataset is identified by repository, end commit, period, maturation window and builder version. It is
built once and never changed. Building writes:

* review cases (what a reviewer may see) to data/v3/datasets/<id>/cases.jsonl and cases_review_case;
* labels (hidden truth) to the separate ground truth file.

The fast sample and the holdout are decided here, once. A trial receives case ids only and is not told
which ones are in the holdout.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from . import ground_truth as gt
from .ground_truth import git

BUILDER_VERSION = "v3.0"
MATURATION_DAYS = 180
MAX_CHANGED_LINES = 600
CODE_PREFIX = "django/"
FAST_OTHER = 40
MODES = ("fast", "full")


def resolve_end(repo: Path, end: str | None) -> str:
    """End point = a commit id or a date (YYYY-MM-DD) on main; default = the latest commit."""
    if not Path(repo).exists():
        raise ValueError(f"no git repository at {repo}; set BENCH_REPO or --repo")
    if not end:
        return git(repo, "rev-parse", "main").strip()
    if re.fullmatch(r"[0-9a-f]{7,40}", end):
        try:
            sha = git(repo, "rev-parse", "--verify", "-q", f"{end}^{{commit}}").strip()
        except subprocess.CalledProcessError:
            raise ValueError(f"commit {end} does not exist") from None
        if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, "main"]).returncode:
            raise ValueError(f"commit {end} is not on main")
        return sha
    try:
        dt.date.fromisoformat(end)
    except ValueError:
        raise ValueError(f"{end!r} is neither a commit id nor a date (YYYY-MM-DD)") from None
    sha = git(repo, "rev-list", "-1", f"--before={end}T23:59:59", "main").strip()
    if not sha:
        raise ValueError(f"no commit on main before {end}")
    return sha


def dataset_id(repo_name: str, end_commit: str, depth_months: int) -> str:
    key = f"{repo_name}|{end_commit}|{depth_months}|{MATURATION_DAYS}|{BUILDER_VERSION}"
    return hashlib.sha256(key.encode()).hexdigest()[:10]


def is_reviewable(files) -> bool:
    code = [f for f in files if f[2].startswith(CODE_PREFIX) and f[2].endswith(".py")]
    return bool(code) and sum(a + r for a, r, _ in files) <= MAX_CHANGED_LINES


def is_holdout(sha: str) -> bool:
    return int(hashlib.sha256(sha.encode()).hexdigest()[:8], 16) % 5 == 0


def fast_sample(severity: dict[str, int], holdout: dict[str, bool], seed: int = 42) -> set[str]:
    """All severe incidents, a fixed sample of milder ones, as many clean; holdout excluded."""
    rng = random.Random(seed)
    pool = [c for c in severity if not holdout[c]]
    severe = [c for c in pool if severity[c] >= 4]
    other = sorted(c for c in pool if 1 <= severity[c] <= 3)
    clean = sorted(c for c in pool if severity[c] == 0)
    other = rng.sample(other, min(FAST_OTHER, len(other)))
    clean = rng.sample(clean, min(len(severe) + len(other), len(clean)))
    return set(severe) | set(other) | set(clean)


def build(store, repo: Path, end: str | None, depth_months: int, repo_name: str = "django/django",
          clean_ratio: float = 1.5, seed: int = 42) -> dict:
    """Build the dataset, or return the one already built for the same identity."""
    end = str(end) if end not in (None, "") else None  # YAML reads 2024-06-01 as a date
    with store.session() as con, closing(store.connect_ground_truth()) as gt_con:
        return _build(store, con, gt_con, repo, end, depth_months, repo_name, clean_ratio, seed)


def _build(store, con, gt_con, repo, end, depth_months, repo_name, clean_ratio, seed) -> dict:
    if not 1 <= int(depth_months) <= 240:
        raise ValueError("the period must be between 1 and 240 months")
    data_commit = resolve_end(repo, end)
    ds_id = dataset_id(repo_name, data_commit, depth_months)
    row = con.execute("SELECT * FROM cases_dataset WHERE id = ?", (ds_id,)).fetchone()
    if row:
        return dict(row)

    data_date = dt.date.fromisoformat(git(repo, "log", "-1", "--format=%cs", data_commit).strip())
    since = data_date - dt.timedelta(days=round(depth_months * 30.44))
    period_end = data_date - dt.timedelta(days=MATURATION_DAYS)
    incidents = gt.find_incidents(repo, data_commit)
    mentioned = gt.mentioned_commits(repo, data_commit)

    problem, clean_pool, matured_out = [], [], 0
    log = git(repo, "log", "--no-merges", "--format=%x1e%H%x1f%as%x1f%s%x1f", "--numstat",
              f"--since={since.isoformat()}", data_commit)
    for record in log.split("\x1e")[1:]:
        sha, date, subject, stat = record.split("\x1f", 3)
        files = gt.parse_numstat(stat.splitlines())
        if not is_reviewable(files):
            continue
        if date > period_end.isoformat():
            matured_out += 1
            continue
        item = {"sha": sha, "date": date, "subject": subject, "files": files}
        if sha in incidents:
            problem.append(item)
        elif sha[:7] not in mentioned and not subject.lower().startswith("revert"):
            clean_pool.append(item)
    if not problem or not clean_pool:
        raise ValueError(f"no usable changes in this period: {len(problem)} with an incident, {len(clean_pool)} clean, "
                         f"{matured_out} too recent (under {MATURATION_DAYS} days). Take a longer period.")
    rng = random.Random(seed)
    chosen = problem + rng.sample(clean_pool, min(len(clean_pool), int(len(problem) * clean_ratio)))
    chosen.sort(key=lambda x: x["date"])

    severity = {it["sha"][:12]: (incidents[it["sha"]].severity if it["sha"] in incidents else 0) for it in chosen}
    holdout = {it["sha"][:12]: is_holdout(it["sha"]) for it in chosen}
    fast = fast_sample(severity, holdout, seed)

    folder = store.data / "datasets" / ds_id
    folder.mkdir(parents=True, exist_ok=True)
    payload_path = folder / "cases.jsonl"
    with payload_path.open("w", encoding="utf-8") as out, ThreadPoolExecutor(max_workers=8) as pool:
        rows = []
        for it, (message, diff, files_after) in zip(chosen, pool.map(lambda x: _content(repo, x), chosen), strict=True):
            sha, cid = it["sha"], it["sha"][:12]
            out.write(json.dumps({"id": cid, "commit": sha, "base_commit": f"{sha}^", "date": it["date"],
                                  "description": message, "diff": diff, "files_after": files_after}) + "\n")
            est = (len(message) + min(len(diff), 60_000)) // 4
            rows.append((ds_id, cid, sha, f"{sha}^", it["date"], int(cid in fast), int(holdout[cid]), est,
                         it["subject"][:140]))
            inc = incidents.get(sha)
            gt_con.execute("INSERT OR REPLACE INTO label VALUES (?, ?, ?, ?, ?)",
                           (ds_id, cid, severity[cid], json.dumps(inc.fixes if inc else []),
                            json.dumps(sorted(inc.fix_files) if inc else [])))
    gt_con.commit()
    insert_dataset(con, {
        "id": ds_id, "repo": repo_name, "end_requested": end or "latest", "end_commit": data_commit,
        "end_date": data_date.isoformat(), "depth_months": depth_months, "maturation_days": MATURATION_DAYS,
        "builder_version": BUILDER_VERSION, "period_from": since.isoformat(), "period_to": period_end.isoformat(),
        "left_out_by_maturation": matured_out, "payload_path": str(payload_path.relative_to(store.root)),
        **counts(severity, fast)})
    con.executemany("INSERT INTO cases_review_case VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    return dict(con.execute("SELECT * FROM cases_dataset WHERE id = ?", (ds_id,)).fetchone())


def _content(repo: Path, item: dict) -> tuple[str, str, dict]:
    """What a reviewer sees of one change: description, diff, changed files as they were after it."""
    sha, files_after = item["sha"], {}
    message = git(repo, "log", "-1", "--format=%B", sha).strip()
    diff = git(repo, "show", "--format=", "--unified=3", sha)
    for added, _, path in item["files"]:
        if path.startswith(CODE_PREFIX) and path.endswith(".py") and added:
            try:
                files_after[path] = git(repo, "show", f"{sha}:{path}")
            except subprocess.CalledProcessError:
                pass
    return message, diff, files_after


def counts(severity: dict[str, int], fast: set[str]) -> dict:
    """Totals only: how many cases, problems and severe problems the dataset holds."""
    sub = [severity[c] for c in fast]
    allv = list(severity.values())
    return {"case_count": len(allv), "problem_count": sum(s > 0 for s in allv), "severe_count": sum(s >= 4 for s in allv),
            "fast_count": len(sub), "fast_problem_count": sum(s > 0 for s in sub),
            "fast_severe_count": sum(s >= 4 for s in sub)}


def insert_dataset(con, row: dict) -> None:
    con.execute(f"INSERT INTO cases_dataset ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def load_cases(store, ds_id: str, case_ids: set[str]) -> list[dict]:
    """What a reviewer may see, for the given case ids only."""
    with store.session() as con:
        row = con.execute("SELECT payload_path FROM cases_dataset WHERE id = ?", (ds_id,)).fetchone()
    with (store.root / row["payload_path"]).open(encoding="utf-8") as f:
        return [case for case in map(json.loads, f) if case["id"] in case_ids]


def mode_case_ids(con, ds_id: str, mode: str) -> list[str]:
    where = "AND in_fast_sample = 1" if mode == "fast" else ""
    return [r["case_id"] for r in con.execute(
        f"SELECT case_id FROM cases_review_case WHERE dataset_id = ? {where} ORDER BY case_id", (ds_id,))]


def mode_counts(ds, mode: str) -> dict:
    p = "fast_" if mode == "fast" else ""
    total, problem, severe = ds[f"{p}count" if p else "case_count"], ds[f"{p}problem_count"], ds[f"{p}severe_count"]
    return {"cases": total, "problem": problem, "severe": severe, "clean": total - problem}
