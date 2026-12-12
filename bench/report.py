"""Reporter: one evaluation, two messages.

* quick_result  - for a developer: delta to baseline, which cases changed (never holdout cases)
* decision data - for a manager: a JSON summary that report_html.py turns into a page
"""

from __future__ import annotations

LABELS = {
    "lift": ("Lift over guessing", "pct", "weighted detection minus false alarm rate"),
    "weighted_detection": ("Weighted detection", "pct", "share of incident damage caught"),
    "detect_severe": ("Caught, severity 4-5", "pct", "crashes, data loss, security"),
    "detect_other": ("Caught, severity 1-3", "pct", "wrong behaviour, UI"),
    "false_alarm": ("False alarm rate", "pct", "clean PRs that got an alarm"),
    "noise_clean": ("Comments per clean PR", "num", "time spent on noise"),
    "verified_catch": ("Verified catch", "pct", "alarm in a file the fix later touched"),
    "cost_per_1000": ("Cost per 1000 PRs", "usd", "API spend"),
    "seconds_per_case": ("Seconds per PR", "num", "run time"),
}


def fmt(value: float, kind: str) -> str:
    if value != value:  # NaN
        return "n/a"
    if kind == "pct":
        return f"{value * 100:.0f}%"
    if kind == "usd":
        return f"${value:,.2f}"
    return f"{value:.2f}"


def quick_result(scored: dict, tool: str) -> str:
    base = scored["baseline"]
    t = scored["tools"][tool]
    c = scored["counts"]
    lines = [f"# Quick result: {tool} vs {base}", "",
             f"{c['cases']} cases: {c['problem']} with a later incident "
             f"({c['severe']} severe), {c['clean']} clean. Fast mode, holdout excluded.", "",
             "| Metric | Baseline | New | Change | Verdict |", "| --- | --- | --- | --- | --- |"]
    for m, d in t["vs_baseline"]["delta"].items():
        name, kind, _ = LABELS[m]
        b = scored["tools"][base]["metrics"][m]
        n = t["metrics"][m]
        sign = "+" if d["delta"] >= 0 else "-"
        change = (f"{sign}{abs(d['delta']) * 100:.0f} pp" if kind == "pct"
                  else f"{sign}{fmt(abs(d['delta']), kind)}")
        verdict = "significant" if d["significant"] else "within noise"
        lines.append(f"| {name} | {fmt(b, kind)} | {fmt(n, kind)} | {change} | {verdict} |")
    changed = [x for x in t["vs_baseline"]["changed_cases"] if not x["holdout"]]
    lines += ["", f"Changed cases ({len(changed)}):"]
    for x in sorted(changed, key=lambda x: (x["change"], -x["severity"])):
        sev = f"severity {x['severity']}" if x["severity"] else "clean"
        lines.append(f"- {x['id']}  {x['change']}  ({sev})")
    return "\n".join(lines)


def decision_data(scored: dict, meta: dict, mode: str) -> dict:
    return {"meta": meta, "mode": mode, "counts": scored["counts"],
            "skipped": scored["skipped"], "tools": {
                k: {"metrics": v["metrics"], "ci": v["ci"], "holdout": v.get("holdout"),
                    "vs_baseline": {m: d for m, d in v.get("vs_baseline", {}).get("delta", {}).items()}}
                for k, v in scored["tools"].items()},
            "labels": LABELS}
