"""Evaluation context (core): stored case results + hidden labels -> results and comparisons.

The only code that reads labels, through Store.connect_scorer(). Two separate steps:

* score_run  - after a run, one stored result per configuration: metrics with 95% bootstrap intervals;
* compare    - any time later, stored results on the same dataset and in the same mode, paired against
               the baseline that was chosen before the run.

Scoring is per change: did the configuration raise an alarm on it. Repeats are averaged per case, so a
model that answers differently each time gets a fractional alarm. What leaves this module is totals:
no case id, no label.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import defaultdict
from contextlib import closing

import numpy as np

from . import planning
from .execution.builtin import ALARM_SEVERITY

PRIMARY = "lift"
QUALITY = ["lift", "weighted_detection", "detect_severe", "detect_other", "false_alarm", "noise_clean", "verified_catch"]
COST = ["usd_per_1000_cases", "tokens_per_case", "seconds_per_case", "usd_per_severe_caught"]
METRICS = QUALITY + COST
LOWER_IS_BETTER = {"false_alarm", "noise_clean", *COST}
B = 1000
SEED = 7


def _rows(con, result) -> dict[str, np.ndarray]:
    """Per case, as aligned arrays in case id order: severity, holdout flag, alarm, verified, findings, cost."""
    trials = [r["id"] for r in con.execute(
        "SELECT id FROM execution_trial WHERE run_id = ? AND configuration_id = ? AND status = 'done'",
        (result["run_id"], result["configuration_id"]))]
    marks = ",".join("?" * len(trials))
    per = defaultdict(list)
    for r in con.execute(f"SELECT * FROM execution_case_result WHERE trial_id IN ({marks})", trials):
        per[r["case_id"]].append(r)
    hits = defaultdict(set)
    for f in con.execute(f"SELECT trial_id, case_id, file FROM execution_finding WHERE trial_id IN ({marks}) AND severity >= ?",
                         (*trials, ALARM_SEVERITY)):
        hits[(f["trial_id"], f["case_id"])].add(f["file"])
    labels = {r["case_id"]: r for r in con.execute(
        "SELECT l.case_id, l.severity, l.fix_files, c.is_holdout FROM gt.label l JOIN cases_review_case c "
        "ON c.dataset_id = l.dataset_id AND c.case_id = l.case_id WHERE l.dataset_id = ?", (result["dataset_id"],))}
    cols = defaultdict(list)
    for case_id in sorted(per):
        runs, lab = per[case_id], labels[case_id]
        fix = set(json.loads(lab["fix_files"]))
        k = len(runs)
        cols["id"].append(case_id)
        cols["severity"].append(lab["severity"])
        cols["holdout"].append(bool(lab["is_holdout"]))
        cols["alarm"].append(sum(r["alarm"] for r in runs) / k)
        cols["verified"].append(sum(bool(hits[(r["trial_id"], case_id)] & fix) for r in runs) / k)
        cols["findings"].append(sum(r["findings_count"] for r in runs) / k)
        cols["usd"].append(sum(r["cost_usd"] for r in runs) / k)
        cols["tokens"].append(sum(r["input_tokens"] + r["output_tokens"] for r in runs) / k)
        cols["seconds"].append(sum((r["latency_ms"] or 0) / 1000 for r in runs) / k)
    return {c: np.array(v) for c, v in cols.items()}


def compute(rows: dict[str, np.ndarray], idx: np.ndarray | None = None) -> dict[str, np.ndarray]:
    """Metrics over the cases in idx. idx may be a B x n matrix: then every metric is a vector of B values."""
    idx = np.arange(len(rows["severity"])) if idx is None else idx
    g = lambda c: rows[c][idx].astype(float)
    sev, alarm = g("severity"), g("alarm")
    problem, clean = sev > 0, sev == 0
    severe, other = sev >= 4, problem & (sev < 4)

    def mean(x, mask):
        n = mask.sum(-1)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(n > 0, (x * mask).sum(-1) / n, np.nan)

    every = np.ones_like(problem)
    with np.errstate(divide="ignore", invalid="ignore"):
        wd = np.where(problem.any(-1), (sev * alarm).sum(-1) / sev.sum(-1), np.nan)
        caught = (alarm * severe).sum(-1)
        per_severe = np.where(caught > 0, g("usd").sum(-1) / caught, np.nan)
    fa = mean(alarm, clean)
    return {"lift": wd - fa, "weighted_detection": wd, "detect_severe": mean(alarm, severe), "detect_other": mean(alarm, other),
            "false_alarm": fa, "noise_clean": mean(g("findings"), clean), "verified_catch": mean(g("verified"), problem),
            "usd_per_1000_cases": mean(g("usd"), every) * 1000, "tokens_per_case": mean(g("tokens"), every),
            "seconds_per_case": mean(g("seconds"), every), "usd_per_severe_caught": per_severe}


def draws(severity: np.ndarray) -> np.ndarray:
    """Stratified bootstrap: problem and clean cases resampled apart. Same seed = same draws for every configuration."""
    rng = np.random.default_rng(SEED)
    p, c = np.flatnonzero(severity > 0), np.flatnonzero(severity == 0)
    return np.concatenate([rng.choice(p, (B, len(p))), rng.choice(c, (B, len(c)))], axis=1)


def interval(values: np.ndarray) -> tuple[float | None, float | None]:
    v = np.sort(values[~np.isnan(values)])
    if not len(v):
        return None, None
    return float(v[int(0.025 * (len(v) - 1))]), float(v[int(0.975 * (len(v) - 1))])


def _num(x) -> float | None:
    return None if x is None or np.isnan(x) else float(x)


# Step 1: score a run ------------------------------------------------------------------------------------

def score_run(store, run_id: str) -> dict:
    """Store one result per configuration that finished every repeat on every case. Others get none."""
    with closing(store.connect_scorer()) as con:
        return _score_run(con, run_id)


def _score_run(con, run_id: str) -> dict:
    order = con.execute("SELECT * FROM planning_run WHERE id = ?", (run_id,)).fetchone()
    n_cases = len(planning.mode_case_ids(con, order["dataset_id"], order["mode"]))
    stored, incomplete = 0, 0
    for c in con.execute("SELECT * FROM planning_run_configuration WHERE run_id = ? AND reused = 0", (run_id,)).fetchall():
        trials = con.execute("SELECT t.status, (SELECT COUNT(*) FROM execution_case_result r WHERE r.trial_id = t.id) AS n "
                             "FROM execution_trial t WHERE run_id = ? AND configuration_id = ?", (run_id, c["configuration_id"])).fetchall()
        if not trials or any(t["status"] != "done" or t["n"] != n_cases for t in trials):
            incomplete += 1
            continue
        key = (c["configuration_id"], order["dataset_id"], order["mode"], c["simulated"])
        if con.execute("SELECT 1 FROM evaluation_result WHERE configuration_id = ? AND dataset_id = ? AND mode = ? AND simulated = ?", key).fetchone():
            continue
        rid = f"res-{uuid.uuid4().hex[:10]}"
        result = {"run_id": run_id, "configuration_id": c["configuration_id"], "dataset_id": order["dataset_id"]}
        rows = _rows(con, result)
        point, boot = compute(rows), compute(rows, draws(rows["severity"]))
        hold = np.flatnonzero(rows["holdout"])
        on_hold = compute(rows, hold) if len(hold) else None
        con.execute("INSERT INTO evaluation_result (id, configuration_id, dataset_id, mode, simulated, run_id, repeats, n_cases, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (rid, *key, run_id, len(trials), n_cases, _now()))
        for m in METRICS:
            con.execute("INSERT INTO evaluation_metric VALUES (?, ?, ?, ?, ?, ?)",
                        (rid, m, _num(point[m]), *interval(boot[m]), _num(on_hold[m]) if on_hold and m == PRIMARY else None))
        if on_hold is not None:
            con.execute("INSERT INTO evaluation_holdout_access (reviewer_id, result_id) VALUES (?, ?)",
                        (planning.configuration(con, c["configuration_id"])["reviewer_id"], rid))
        stored += 1
    con.commit()
    return {"stored": stored, "incomplete": incomplete}


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# Step 2: what can be compared -----------------------------------------------------------------------------

def result_for(con, configuration_id: str, order):
    """The stored result comparable with this run. A real run never sees a simulated result."""
    rows = con.execute("SELECT * FROM evaluation_result WHERE configuration_id = ? AND dataset_id = ? AND mode = ? AND simulated <= ? "
                       "ORDER BY simulated DESC", (configuration_id, order["dataset_id"], order["mode"], order["simulate"])).fetchall()
    return rows[0] if rows else None


def candidates(con, order) -> dict:
    """Configurations the requester may add: with a comparable result, and those scored elsewhere that lack one."""
    own = {r["configuration_id"]: r["role"] for r in con.execute(
        "SELECT configuration_id, role FROM planning_run_configuration WHERE run_id = ?", (order["id"],))}
    ready, missing = [], []
    for c in con.execute("SELECT DISTINCT configuration_id AS id FROM evaluation_result ORDER BY 1").fetchall():
        if c["id"] in own:
            continue
        row = planning.configuration(con, c["id"])
        res = result_for(con, c["id"], order)
        (ready if res else missing).append({"configuration": c["id"], "name": planning.name_of(row), "result": res})
    return {"own": own, "ready": ready, "missing": missing}


def compare(store, run_id: str, configuration_ids: list[str]) -> str:
    """Compare the run's results and the chosen stored ones. Returns the id of the stored comparison."""
    with closing(store.connect_scorer()) as con:
        return _compare(con, run_id, configuration_ids)


def _compare(con, run_id: str, configuration_ids: list[str]) -> str:
    order = con.execute("SELECT * FROM planning_run WHERE id = ?", (run_id,)).fetchone()
    if not order:
        raise ValueError(f"no run {run_id}")
    if order["status"] not in ("done", "stopped"):
        raise ValueError(f"run {run_id} is {order['status']}: compare after it finishes")
    roles = {r["configuration_id"]: r["role"] for r in con.execute(
        "SELECT configuration_id, role FROM planning_run_configuration WHERE run_id = ?", (run_id,))}
    members = []
    for cid in list(roles) + [c for c in dict.fromkeys(configuration_ids) if c not in roles]:
        conf = planning.configuration(con, cid)
        res = result_for(con, cid, order)
        if res is None:
            if cid in roles and roles[cid] == "new" and len([r for r in roles.values() if r == "new"]) > 1:
                continue    # one of several combinations did not finish; the report covers the others
            what = "did not finish in this run" if cid in roles else "has no result on this dataset and mode: run it first"
            raise ValueError(f"{planning.name_of(conf)} {what}")
        members.append((res, roles.get(cid, "added_after")))
    if not any(role == "new" for _, role in members) and order["baseline_config_id"] is None:
        raise ValueError("nothing to compare: no configuration of this run finished")
    if len(members) < 2:
        raise ValueError("choose at least one stored configuration to compare with")

    cmp_id = f"cmp-{uuid.uuid4().hex[:10]}"
    data = {res["id"]: _rows(con, res) for res, _ in members}
    ref = next(iter(data.values()))
    if any(not np.array_equal(d["id"], ref["id"]) for d in data.values()):
        raise ValueError("the stored results do not cover the same cases")
    base = next((res for res, role in members if role == "baseline"), None)
    con.execute("INSERT INTO evaluation_comparison (id, run_id, dataset_id, mode, baseline_result_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (cmp_id, run_id, order["dataset_id"], order["mode"], base["id"] if base else None, _now()))
    idx = draws(ref["severity"])
    b_point, b_boot = (compute(data[base["id"]]), compute(data[base["id"]], idx)) if base else (None, None)
    for res, role in members:
        rows = data[res["id"]]
        moved = (None,) * 4
        if base and res["id"] != base["id"]:
            now, was = rows["alarm"] >= 0.5, data[base["id"]]["alarm"] >= 0.5
            bad = rows["severity"] > 0
            moved = tuple(int(x.sum()) for x in (now & ~was & bad, ~now & was & bad, now & ~was & ~bad, ~now & was & ~bad))
        con.execute("INSERT INTO evaluation_comparison_member VALUES (?, ?, ?, ?, ?, ?, ?)", (cmp_id, res["id"], role, *moved))
        if not base or res["id"] == base["id"]:
            continue
        point, boot = compute(rows), compute(rows, idx)
        for m in METRICS:
            delta, (lo, hi) = _num(point[m] - b_point[m]), interval(boot[m] - b_boot[m])
            if delta is None or lo is None:
                verdict = "unknown"
            elif lo <= 0 <= hi:
                verdict = "within_noise"
            else:
                verdict = "better" if (delta < 0) == (m in LOWER_IS_BETTER) else "worse"
            con.execute("INSERT INTO evaluation_delta VALUES (?, ?, ?, ?, ?, ?, ?)", (cmp_id, res["id"], m, delta, lo, hi, verdict))
    con.commit()
    return cmp_id
