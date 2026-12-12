"""Turns results/full.json into the data files behind the decision report page.

  python -m bench.export_report   ->  report/tools.json, report/cases.json
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KIND = {
    "ruff-linter": "Static analysis (stands in for a commercial product)",
    "bandit-security": "Security scanner (stands in for a commercial product)",
    "risk-rules-v1": "Engineer's own rules, version 1",
    "risk-rules-v2": "Engineer's own rules, version 2",
    "flag-everything": "Reference: alarms on every PR",
}


def main() -> None:
    full = json.loads((ROOT / "results" / "full.json").read_text())
    code = Path(__file__).read_text()
    rows = []
    for tool, t in full["tools"].items():
        m, ci, h = t["metrics"], t["ci"], t.get("holdout") or {}
        vs = t.get("vs_baseline", {}).get("lift")
        rows.append({
            "tool": tool, "kind": KIND.get(tool, tool),
            "lift": m["lift"], "lift_lo": ci["lift"][0], "lift_hi": ci["lift"][1],
            "detection": m["weighted_detection"],
            "detection_lo": ci["weighted_detection"][0], "detection_hi": ci["weighted_detection"][1],
            "severe": m["detect_severe"], "other": m["detect_other"],
            "false_alarm": m["false_alarm"],
            "false_alarm_lo": ci["false_alarm"][0], "false_alarm_hi": ci["false_alarm"][1],
            "noise": m["noise_clean"], "verified": m["verified_catch"],
            "cost_per_1000": m["cost_per_1000"],
            "holdout_lift": h["holdout"]["lift"] if h else None,
            "seen_lift": h["seen"]["lift"] if h else None,
            "lift_vs_v1": vs["delta"] if vs else None,
            "lift_vs_v1_lo": vs["ci"][0] if vs else None,
            "lift_vs_v1_hi": vs["ci"][1] if vs else None,
        })
    meta_common = [
        {"label": "Repository", "value": full["meta"]["source"]},
        {"label": "Data commit", "value": full["meta"]["data_commit"]},
        {"label": "Period", "value": " to ".join(full["meta"]["period"])},
        {"label": "Intervals", "value": "95% stratified bootstrap, 2000 resamples"},
        {"label": "export_report.py", "value": code, "type": "code", "lang": "python"},
    ]
    out = ROOT / "report"
    out.mkdir(exist_ok=True)
    (out / "tools.json").write_text(json.dumps({"rows": rows, "meta": meta_common}, indent=1))
    c = full["counts"]
    cases = [
        {"group": "Severity 4-5 incident", "key": "severe", "count": c["severe"]},
        {"group": "Severity 1-3 incident", "key": "other", "count": c["problem"] - c["severe"]},
        {"group": "Clean PR", "key": "clean", "count": c["clean"]},
        {"group": "Holdout (inside the above)", "key": "holdout", "count": c["holdout"]},
    ]
    (out / "cases.json").write_text(json.dumps({"rows": cases, "meta": meta_common}, indent=1))
    print(f"wrote {len(rows)} tools, {c['cases']} cases")


if __name__ == "__main__":
    main()
