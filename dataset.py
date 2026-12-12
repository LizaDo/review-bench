"""Dataset builder.

Turns a git history into two files that are kept apart on purpose:

* cases.jsonl  - what a reviewer is allowed to see (diff, description, code at that commit)
* labels.jsonl - the hidden truth (severity, the fix commits), read only by the scorer

Demo data source: the public Django repository. Django has no linked Jira/Slack/incident
platform, so "incidents" are regression fixes whose commit message says
"Regression in <hash>". Severity 1-5 is a proxy derived from the fix message.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

REGRESSION_RE = re.compile(r"regression in ((?:[0-9a-f]{7,40}(?:,?\s*(?:and\s+)?)?)+)", re.I)
HASH_RE = re.compile(r"[0-9a-f]{7,40}")
MAX_CHANGED_LINES = 600
MATURATION_DAYS = 180


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
        errors="replace",
    ).stdout


@dataclass
class Incident:
    severity: int = 0
    fixes: list[dict] = field(default_factory=list)
    fix_files: set[str] = field(default_factory=set)


def severity_from_fix(subject: str, body: str, files: list[str]) -> int:
    """Proxy for incident severity 1-5. Decided up front, never tuned on results."""
    text = f"{subject}\n{body}".lower()
    if any(w in text for w in ("data loss", "security", "cve-", "vulnerab")):
        return 5
    if any(w in text for w in ("crash", "exception", "traceback", "infinite", "hang")):
        return 4
    code = [f for f in files if f.endswith(".py") and not f.startswith(("tests/", "docs/"))]
    if not code:  # templates, css, js, docs only
        return 2
    if any(w in text for w in ("admin", "message", "label", "display", "widget")):
        return 2
    return 3


def changed_files(repo: Path, sha: str) -> list[tuple[int, int, str]]:
    out = git(repo, "show", "--format=", "--numstat", sha)
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            added = int(parts[0]) if parts[0].isdigit() else 0
            removed = int(parts[1]) if parts[1].isdigit() else 0
            rows.append((added, removed, parts[2]))
    return rows


def is_reviewable(files: list[tuple[int, int, str]]) -> bool:
    code = [f for f in files if f[2].startswith("django/") and f[2].endswith(".py")]
    total = sum(a + r for a, r, _ in files)
    return bool(code) and total <= MAX_CHANGED_LINES


def build(repo: Path, out_dir: Path, until: str, since: str, clean_ratio: float = 1.5,
          seed: int = 42) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    data_commit = git(repo, "rev-list", "-1", f"--before={until}", "main").strip()
    data_date = dt.date.fromisoformat(git(repo, "log", "-1", "--format=%as", data_commit).strip())
    period_end = data_date - dt.timedelta(days=MATURATION_DAYS)

    # 1. Incidents: fixes that name the commit that broke things (only history up to data_commit)
    incidents: dict[str, Incident] = defaultdict(Incident)
    log = git(repo, "log", "--format=%H%x1f%s%x1f%b%x1e", "-i", "--grep=regression in", data_commit)
    for record in log.split("\x1e"):
        if not record.strip():
            continue
        fix_sha, subject, body = (record.strip().split("\x1f") + ["", ""])[:3]
        fix_files = [f for _, _, f in changed_files(repo, fix_sha)]
        sev = severity_from_fix(subject, body, fix_files)
        for group in REGRESSION_RE.findall(f"{subject}\n{body}"):
            for short in HASH_RE.findall(group):
                try:
                    full = git(repo, "rev-parse", "--verify", "-q", f"{short}^{{commit}}").strip()
                except subprocess.CalledProcessError:
                    continue
                inc = incidents[full]
                inc.severity = max(inc.severity, sev)
                inc.fixes.append({"sha": fix_sha, "subject": subject, "severity": sev})
                inc.fix_files.update(fix_files)

    # 2. All candidate commits in the period on the main line, older than the maturation window
    rows = git(repo, "log", "--no-merges", "--format=%H%x1f%as%x1f%s",
               f"--since={since}", f"--until={period_end.isoformat()}", data_commit)
    mentioned = set(HASH_RE.findall(git(repo, "log", "--format=%B", data_commit)))
    mentioned7 = {h[:7] for h in mentioned}

    problem, clean_pool = [], []
    for line in rows.splitlines():
        sha, date, subject = line.split("\x1f", 2)
        files = changed_files(repo, sha)
        if not is_reviewable(files):
            continue
        item = {"sha": sha, "date": date, "subject": subject, "files": files}
        if sha in incidents:
            problem.append(item)
        elif sha[:7] not in mentioned7 and not subject.lower().startswith("revert"):
            clean_pool.append(item)

    rng = random.Random(seed)
    clean = rng.sample(clean_pool, min(len(clean_pool), int(len(problem) * clean_ratio)))

    # 3. Write cases (visible) and labels (hidden) to separate files
    with (out_dir / "cases.jsonl").open("w") as cases_f, (out_dir / "labels.jsonl").open("w") as labels_f:
        for item in sorted(problem + clean, key=lambda x: x["date"]):
            sha = item["sha"]
            message = git(repo, "log", "-1", "--format=%B", sha).strip()
            diff = git(repo, "show", "--format=", "--unified=3", sha)
            code_files = {}
            for added, _, path in item["files"]:
                if path.startswith("django/") and path.endswith(".py") and added:
                    try:
                        code_files[path] = git(repo, "show", f"{sha}:{path}")
                    except subprocess.CalledProcessError:
                        pass  # deleted file
            case_id = sha[:12]
            cases_f.write(json.dumps({
                "id": case_id, "commit": sha, "base_commit": f"{sha}^", "date": item["date"],
                "description": message, "diff": diff, "files_after": code_files,
            }) + "\n")
            inc = incidents.get(sha)
            labels_f.write(json.dumps({
                "id": case_id,
                "severity": inc.severity if inc else 0,
                "fixes": inc.fixes if inc else [],
                "fix_files": sorted(inc.fix_files) if inc else [],
                "holdout": int(hashlib.sha256(sha.encode()).hexdigest()[:8], 16) % 5 == 0,
            }) + "\n")

    meta = {
        "source": "github.com/django/django", "data_commit": data_commit,
        "data_date": data_date.isoformat(), "period": [since, period_end.isoformat()],
        "maturation_days": MATURATION_DAYS, "problem_cases": len(problem),
        "clean_cases": len(clean), "clean_pool": len(clean_pool), "seed": seed,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta
