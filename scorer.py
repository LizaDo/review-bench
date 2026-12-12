"""Scorer: the only component that reads the hidden labels.

Scoring is at PR level, because labels exist at PR level: did the tool raise an alarm on
this case? Every metric gets a 95% bootstrap interval (cases resampled with replacement,
problem and clean cases separately, so the mix stays the same).
"""

from __future__ import annotations

import random
import statistics

from .tools import ALARM_SEVERITY

METRICS = ["lift", "weighted_detection", "detect_severe", "detect_other", "false_alarm",
           "noise_clean", "verified_catch", "cost_per_1000", "seconds_per_case"]
# For these metrics lower is better.
LOWER_IS_BETTER = {"false_alarm", "noise_clean", "cost_per_1000", "seconds_per_case"}


def per_case(runs: list[dict], fix_files: set[str]) -> dict:
    """Average over repeated runs, so a non-deterministic tool gets a fractional alarm."""
    alarm, verified, count, cost, secs = [], [], [], [], []
    for r in runs:
        hits = [f for f in r["findings"] if (f.get("severity") or 0) >= ALARM_SEVERITY]
        alarm.append(1.0 if hits else 0.0)
        verified.append(1.0 if any(f.get("file") in fix_files for f in hits) else 0.0)
        count.append(len(r["findings"]))
        cost.append(r.get("cost_usd", 0.0))
        secs.append(r.get("seconds", 0.0))
    mean = statistics.fmean
    return {"alarm": mean(alarm), "verified": mean(verified), "findings": mean(count),
            "cost": mean(cost), "seconds": mean(secs)}


def compute(rows: list[dict]) -> dict:
    """rows: [{"severity", "alarm", "verified", "findings", "cost", "seconds"}]"""
    problem = [r for r in rows if r["severity"] > 0]
    clean = [r for r in rows if r["severity"] == 0]
    severe = [r for r in problem if r["severity"] >= 4]
    other = [r for r in problem if r["severity"] < 4]
    mean = lambda xs: statistics.fmean(xs) if xs else float("nan")  # noqa: E731
    total_sev = sum(r["severity"] for r in problem)
    wd = (sum(r["severity"] * r["alarm"] for r in problem) / total_sev
          if total_sev else float("nan"))
    fa = mean([r["alarm"] for r in clean])
    return {
        "lift": wd - fa,
        "weighted_detection": sum(r["severity"] * r["alarm"] for r in problem) / total_sev
        if total_sev else float("nan"),
        "detect_severe": mean([r["alarm"] for r in severe]),
        "detect_other": mean([r["alarm"] for r in other]),
        "false_alarm": mean([r["alarm"] for r in clean]),
        "noise_clean": mean([r["findings"] for r in clean]),
        "verified_catch": mean([r["verified"] for r in problem]),
        "cost_per_1000": mean([r["cost"] for r in rows]) * 1000,
        "seconds_per_case": mean([r["seconds"] for r in rows]),
    }


def _resample(rows: list[dict], rng: random.Random) -> list[int]:
    """Stratified bootstrap: indices drawn separately from problem and clean cases."""
    idx_p = [i for i, r in enumerate(rows) if r["severity"] > 0]
    idx_c = [i for i, r in enumerate(rows) if r["severity"] == 0]
    return [rng.choice(idx_p) for _ in idx_p] + [rng.choice(idx_c) for _ in idx_c]


def score(run_output: dict, labels: dict[str, dict], baseline: str | None = None,
          n_boot: int = 2000, seed: int = 7) -> dict:
    ids = run_output["case_ids"]
    table: dict[str, list[dict]] = {}
    skipped = {}
    for key, run in run_output["runs"].items():
        if run["skipped"]:
            skipped[key] = run["skipped"]
            continue
        table[key] = [{"id": i, "severity": labels[i]["severity"],
                       "holdout": labels[i]["holdout"],
                       **per_case(run["results"][i], set(labels[i]["fix_files"]))}
                      for i in ids]

    rng = random.Random(seed)
    any_rows = next(iter(table.values()))
    boots = [_resample(any_rows, rng) for _ in range(n_boot)]  # same draws for every tool

    def interval(values: list[float]) -> list[float]:
        vals = sorted(v for v in values if v == v)  # drop NaN
        if not vals:
            return [float("nan"), float("nan")]
        return [vals[int(0.025 * (len(vals) - 1))], vals[int(0.975 * (len(vals) - 1))]]

    result = {"skipped": skipped, "tools": {}, "baseline": baseline,
              "counts": {"cases": len(ids),
                         "problem": sum(1 for r in any_rows if r["severity"] > 0),
                         "severe": sum(1 for r in any_rows if r["severity"] >= 4),
                         "clean": sum(1 for r in any_rows if r["severity"] == 0),
                         "holdout": sum(1 for r in any_rows if r["holdout"])}}
    boot_metrics = {}
    for key, rows in table.items():
        point = compute(rows)
        boot_metrics[key] = [compute([rows[i] for i in b]) for b in boots]
        result["tools"][key] = {
            "metrics": point,
            "ci": {m: interval([bm[m] for bm in boot_metrics[key]]) for m in METRICS},
        }
        holdout_rows = [r for r in rows if r["holdout"]]
        seen_rows = [r for r in rows if not r["holdout"]]
        if holdout_rows and seen_rows and any(r["severity"] == 0 for r in holdout_rows):
            result["tools"][key]["holdout"] = {"holdout": compute(holdout_rows),
                                               "seen": compute(seen_rows)}

    if baseline and baseline in table:
        for key in table:
            if key == baseline:
                continue
            delta = {}
            for m in METRICS:
                diffs = [a[m] - b[m] for a, b in zip(boot_metrics[key], boot_metrics[baseline])]
                lo, hi = interval(diffs)
                point = result["tools"][key]["metrics"][m] - result["tools"][baseline]["metrics"][m]
                delta[m] = {"delta": point, "ci": [lo, hi], "significant": lo > 0 or hi < 0}
            changed = []
            for a, b in zip(table[key], table[baseline]):
                if round(a["alarm"]) != round(b["alarm"]):
                    if a["severity"] > 0:
                        kind = "now catches" if a["alarm"] > b["alarm"] else "stopped catching"
                    else:
                        kind = "new false alarm" if a["alarm"] > b["alarm"] else "false alarm removed"
                    changed.append({"id": a["id"], "severity": a["severity"], "change": kind,
                                    "holdout": a["holdout"]})
            result["tools"][key]["vs_baseline"] = {"delta": delta, "changed_cases": changed}
    return result
