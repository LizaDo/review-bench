"""Reporting context: turns a stored comparison into a report for a reader, and keeps it unchanged.

The mode decides the kind: fast = quick result, full = decision report. The snapshot holds its own copy
of every number. It is built from totals only, so the same object can be sent to a browser.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid

from . import planning
from .cases import mode_counts
from .evaluation import METRICS

LABELS = {
    "lift": "Lift over guessing", "weighted_detection": "Weighted detection",
    "detect_severe": "Caught, severity 4-5", "detect_other": "Caught, severity 1-3",
    "false_alarm": "False alarm rate", "noise_clean": "Comments per clean change", "verified_catch": "Verified catch",
    "usd_per_1000_cases": "USD per 1000 changes", "tokens_per_case": "Tokens per change", "seconds_per_case": "Seconds per change",
    "usd_per_severe_caught": "USD per severe incident caught",
}
PCT = {"lift", "weighted_detection", "detect_severe", "detect_other", "false_alarm", "verified_catch"}
HOLDOUT_WARN = 3
KIND_TITLE = {"quick_result": "Quick result", "decision_report": "Decision report"}


def fmt(metric: str, v, signed: bool = False) -> str:
    if v is None:
        return "—"
    if metric in PCT:
        s = f"{v * 100:+.0f}" if signed or metric == "lift" else f"{v * 100:.0f}"
        s = "0" if s in ("+0", "-0") else s
        return s + (" pp" if signed or metric == "lift" else "%")
    if metric.startswith("usd"):
        return (("+" if v > 0 else "-" if v < 0 else "") if signed else "") + f"${abs(v):,.2f}"
    if metric == "tokens_per_case":
        return f"{v:{'+' if signed else ''},.0f}"
    return f"{v:{'+' if signed else ''}.2f}"


def spread(metric: str, lo, hi, signed: bool = False) -> str:
    return "" if lo is None else f"{fmt(metric, lo, signed)} to {fmt(metric, hi, signed)}"


def snapshot(con, cmp_id: str) -> dict:
    c = con.execute("SELECT * FROM evaluation_comparison WHERE id = ?", (cmp_id,)).fetchone()
    order = con.execute("SELECT * FROM planning_run WHERE id = ?", (c["run_id"],)).fetchone()
    ds = con.execute("SELECT * FROM cases_dataset WHERE id = ?", (c["dataset_id"],)).fetchone()
    members = []
    for m in con.execute("SELECT m.*, r.configuration_id, r.simulated, r.repeats, r.created_at FROM evaluation_comparison_member m "
                         "JOIN evaluation_result r ON r.id = m.result_id WHERE comparison_id = ?", (cmp_id,)).fetchall():
        conf = planning.configuration(con, m["configuration_id"])
        metrics = {r["metric"]: r for r in con.execute("SELECT * FROM evaluation_metric WHERE result_id = ?", (m["result_id"],))}
        deltas = {r["metric"]: r for r in con.execute("SELECT * FROM evaluation_delta WHERE comparison_id = ? AND result_id = ?",
                                                      (cmp_id, m["result_id"]))}
        times = con.execute("SELECT COUNT(*) FROM evaluation_holdout_access WHERE reviewer_id = ?", (conf["reviewer_id"],)).fetchone()[0]
        members.append({
            "name": planning.name_of(conf), "role": m["role"], "simulated": bool(m["simulated"]), "repeats": m["repeats"],
            "result_date": m["created_at"][:10], "holdout_lift": metrics["lift"]["holdout_value"], "holdout_times": times,
            "metrics": [{"metric": k, "label": LABELS[k], "value": metrics[k]["value"], "low": metrics[k]["ci_low"], "high": metrics[k]["ci_high"],
                         "text": fmt(k, metrics[k]["value"]), "range": spread(k, metrics[k]["ci_low"], metrics[k]["ci_high"])} for k in METRICS],
            "deltas": [{"metric": k, "label": LABELS[k], "value": deltas[k]["delta"], "low": deltas[k]["ci_low"], "high": deltas[k]["ci_high"],
                        "text": fmt(k, deltas[k]["delta"], True), "range": spread(k, deltas[k]["ci_low"], deltas[k]["ci_high"], True),
                        "verdict": deltas[k]["verdict"].replace("_", " ")} for k in METRICS if k in deltas],
            "changes": None if m["started_catching"] is None else {
                "started_catching": m["started_catching"], "stopped_catching": m["stopped_catching"],
                "new_false_alarms": m["new_false_alarms"], "removed_false_alarms": m["removed_false_alarms"]},
        })
    rank = {"new": 0, "baseline": 1, "added_after": 2}
    members.sort(key=lambda m: (rank[m["role"]], -(m["metrics"][0]["value"] if m["metrics"][0]["value"] is not None else -9)))
    counts = mode_counts(ds, c["mode"])
    snap = {
        "kind": "quick_result" if c["mode"] == "fast" else "decision_report", "run": c["run_id"], "name": order["name"],
        "created": dt.datetime.now().isoformat(timespec="seconds"), "mode": c["mode"], "simulated": any(m["simulated"] for m in members),
        "dataset": {"id": ds["id"], "repo": ds["repo"], "commit": ds["end_commit"][:12], "commit_date": ds["end_date"], "months": ds["depth_months"],
                    "maturation_days": ds["maturation_days"], "left_out": ds["left_out_by_maturation"], **counts},
        "members": members, "comparisons": sum(1 for m in members if m["deltas"]),
    }
    snap["title"] = KIND_TITLE[snap["kind"]]
    snap["headline"] = headline(snap)
    snap["limitations"] = limitations(snap)
    return snap


def headline(s: dict) -> str:
    new = [m for m in s["members"] if m["role"] == "new"]
    base = next((m for m in s["members"] if m["role"] == "baseline"), None)
    if s["simulated"]:
        return "Simulated run: the findings are random, so the quality numbers mean nothing."
    if not new:
        return "No new configuration finished."
    best = new[0]
    lead = f"{best['name']}" + (f", the best of {len(new)} new configurations by lift," if len(new) > 1 else "")
    if not base:
        return f"{lead} has a lift of {best['metrics'][0]['text']} over guessing. No baseline was chosen, so there is no verdict."
    d = best["deltas"][0]
    word = {"better": "is better than", "worse": "is worse than", "within noise": "is within noise of", "unknown": "cannot be judged against"}[d["verdict"]]
    return f"{lead} {word} the baseline {base['name']}: lift {d['text']} ({d['range']})."


def limitations(s: dict) -> list[str]:
    d, out = s["dataset"], []
    if s["simulated"]:
        out.append("At least one result is simulated. Its costs follow the cost model and its findings are random.")
    if d["problem"] < planning.FEW_PROBLEMS:
        out.append(f"Only {d['problem']} changes with an incident, {d['severe']} of them severe: the intervals are wide.")
    if s["comparisons"] > 1:
        out.append(f"{s['comparisons']} configurations were compared with the baseline. At 95%, about 1 comparison in 20 looks different by chance; lift is the primary metric.")
    late = [m["name"] for m in s["members"] if m["role"] == "added_after"]
    if late:
        out.append(f"Added after the run, when its result was known: {', '.join(late)}. Read these comparisons as exploratory.")
    often = sorted({m["name"].split(" · ")[0] for m in s["members"] if m["holdout_lift"] is not None and m["holdout_times"] > HOLDOUT_WARN and m["role"] == "new"})
    if often:
        out.append(f"Scored on the holdout more than {HOLDOUT_WARN} times: {', '.join(often)}. The holdout no longer protects against tuning to the test.")
    if any(" · " in m["name"] for m in s["members"]):
        out.append("Public code and its fixes may be in a model's training data, which would flatter the model.")
    out.append("Labels were not checked by hand: severity comes from the wording of fixes, and \"clean\" means only that no later fix names the change.")
    out.append("One alarm threshold (severity 3) is used for every reviewer, though each rates severity in its own way.")
    return out


def store_report(con, cmp_id: str, by: str) -> str:
    snap = snapshot(con, cmp_id)
    rid = f"rep-{dt.datetime.now():%m%d-%H%M}-{uuid.uuid4().hex[:4]}"
    con.execute("INSERT INTO reporting_report (id, comparison_id, kind, snapshot, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (rid, cmp_id, snap["kind"], json.dumps(snap), by, snap["created"]))
    con.commit()
    return rid


def load_report(con, rid: str) -> dict:
    row = con.execute("SELECT * FROM reporting_report WHERE id = ?", (rid,)).fetchone()
    if not row:
        raise ValueError(f"no report {rid}")
    return {"id": rid, **json.loads(row["snapshot"])}


# Text for the command line -------------------------------------------------------------------------------

ROLE = {"new": "new", "baseline": "baseline, chosen before the run", "added_after": "added after the run"}


def table(headers: list[str], rows: list[list]) -> str:
    body = [[str(c) for c in r] for r in rows]
    w = [max(len(x[i]) for x in [headers, *body]) for i in range(len(headers))]
    line = lambda r: "  ".join(c.ljust(w[i]) for i, c in enumerate(r)).rstrip()
    return "\n".join([line(headers), "  ".join("-" * x for x in w), *map(line, body)])


def report_text(s: dict) -> str:
    d = s["dataset"]
    out = [f"{s['title']}: {s['name']}  [{s['id']}]", "", s["headline"], ""]
    out.append("Compared:")
    out += [f"  {m['name']} ({ROLE[m['role']]}{', simulated' if m['simulated'] else ''}; result of {m['result_date']})" for m in s["members"]]
    shown = ["lift", "detect_severe", "false_alarm", "verified_catch", "usd_per_1000_cases"] if s["kind"] == "quick_result" else METRICS
    if any(m["deltas"] for m in s["members"]):
        for m in s["members"]:
            if m["deltas"]:
                out += ["", f"{m['name']} against the baseline:",
                        table(["Metric", "Change", "95% interval", "Verdict"],
                              [[x["label"], x["text"], x["range"], x["verdict"]] for x in m["deltas"] if x["metric"] in shown])]
                ch = m["changes"]
                out.append(f"Cases that changed: {ch['started_catching']} incidents newly caught, {ch['stopped_catching']} no longer caught, "
                           f"{ch['new_false_alarms']} new false alarms, {ch['removed_false_alarms']} false alarms gone")
    out += ["", "All metrics:", table(["Metric", *[m["name"] for m in s["members"]]],
            [[LABELS[k], *[next(x["text"] + (f" ({x['range']})" if x["range"] and s["kind"] == "decision_report" and k in PCT else "")
                                for x in m["metrics"] if x["metric"] == k) for m in s["members"]]] for k in METRICS]
            + ([["Lift on the holdout", *[fmt("lift", m["holdout_lift"]) for m in s["members"]]]] if s["mode"] == "full" else []))]
    out += ["", f"Method: {d['repo']} at {d['commit']} ({d['commit_date']}), {d['months']} months, {s['mode']} mode; {d['cases']} cases: "
            f"{d['problem']} with an incident ({d['severe']} severe), {d['clean']} clean; {d['left_out']} recent changes left out "
            f"(under {d['maturation_days']} days)."]
    out += ["", "Limitations:"] + [f"  - {x}" for x in s["limitations"]]
    return "\n".join(out)
