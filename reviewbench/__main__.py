"""Review Bench v3, command line. The web page (`serve`) follows the same steps.

  python -m reviewbench plan --rules risk-rules-v2 --commit 7711cceea646 --months 64 --baseline rules:risk-rules-v1
  python -m reviewbench plan --prompt prompts/review-v1.txt --combination claude-haiku-5-5:low --baseline rules:risk-rules-v1
  python -m reviewbench plan orders/prompt-all-models.yaml        the same rules from a file
  python -m reviewbench approve <run> [--send-code-out]           accept the price; the second consent is separate
  python -m reviewbench run <run>                                 run, score, store the results
  python -m reviewbench candidates <run>                          what the run can be compared with
  python -m reviewbench compare <run> [--with <configuration>]    compare, print the report and store it
  python -m reviewbench plan-missing <run> <configuration>        price the run of a configuration that has no result yet
  python -m reviewbench report <report>  |  list  |  show <run>  |  costs  |  catalog sync
  python -m reviewbench serve                                     the web page
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import catalogue, reporting
from .app import App

ROOT = Path(__file__).resolve().parent.parent


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="reviewbench", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--root", type=Path, default=Path(os.environ.get("BENCH_ROOT", ROOT)))
    p.add_argument("--repo", type=Path, default=Path(os.environ.get("BENCH_REPO", "/tmp/django")))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("catalog").add_argument("action", choices=["sync", "list"])
    pl = sub.add_parser("plan", help="price a check; nothing runs")
    pl.add_argument("order", type=Path, nargs="?", help="YAML file with the order")
    who = pl.add_mutually_exclusive_group()
    who.add_argument("--prompt", type=Path, help="file with the new prompt")
    who.add_argument("--rules", help="built-in rule set")
    who.add_argument("--product", help="https address of a product")
    pl.add_argument("--name")
    pl.add_argument("--key-env", help="variable that holds the product's key, such as VENDOR_API_KEY")
    pl.add_argument("--price-per-case", type=float)
    pl.add_argument("--commit", help="commit id or date on main; default: the latest commit")
    pl.add_argument("--months", type=int, help="period before the commit; default 12")
    pl.add_argument("--mode", choices=["fast", "full"])
    pl.add_argument("--combination", action="append", metavar="MODEL:EFFORT", help="repeat for several")
    pl.add_argument("--all-combinations", action="store_true", help="every model at every effort level it accepts")
    pl.add_argument("--baseline", help='"none", rules:<rule set>, config:<id> or combination:<model>:<effort>')
    pl.add_argument("--budget", type=float, help="US dollars")
    pl.add_argument("--simulate", action="store_true", help="nothing leaves the machine; findings are random")
    a = sub.add_parser("approve")
    a.add_argument("run")
    a.add_argument("--send-code-out", action="store_true", help="consent to sending source code to the services the plan names")
    r = sub.add_parser("run")
    r.add_argument("run")
    r.add_argument("--resume", action="store_true", help="continue an interrupted run; finished cases are not paid for again")
    for name in ("show", "candidates"):
        sub.add_parser(name).add_argument("run")
    c = sub.add_parser("compare")
    c.add_argument("run")
    c.add_argument("--with", dest="others", action="append", default=[], metavar="CONFIGURATION")
    m = sub.add_parser("plan-missing")
    m.add_argument("run")
    m.add_argument("configuration")
    sub.add_parser("report").add_argument("report")
    sub.add_parser("list")
    sub.add_parser("costs").add_argument("--by", default="reviewer,model,effort")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    return p


def order_from(args) -> tuple[dict, Path | None]:
    order, base = {}, None
    if args.order:
        order, base = catalogue.load_yaml(args.order), args.order.parent
    if args.prompt:
        order["reviewer"] = {"id": args.name or args.prompt.stem, "kind": "prompt", "prompt": args.prompt.read_text(encoding="utf-8")}
    elif args.rules:
        order["reviewer"] = {"id": args.name or args.rules, "kind": "rules", "builtin": args.rules}
    elif args.product:
        order["reviewer"] = {"id": args.name or "product", "kind": "product_api", "endpoint": args.product, "key_env": args.key_env,
                             "price_per_case_usd": args.price_per_case}
    for key, value in (("commit", args.commit), ("months", args.months), ("mode", args.mode), ("baseline", args.baseline), ("budget_usd", args.budget)):
        if value is not None:
            order[key] = value
    if args.all_combinations:
        order["combinations"] = "all"
    elif args.combination:
        order["combinations"] = [combination(c) for c in args.combination]
    if args.simulate:
        order["simulate"] = True
    return order, base


def combination(text: str) -> dict:
    model, colon, effort = text.rpartition(":")
    return {"model": model, "effort": effort} if colon else {"model": text, "effort": "default"}


def money(x: float, unknown: bool = False) -> str:
    return "unknown" if unknown and not x else f"${x:,.2f}" + (" + unknown" if unknown else "")


def run_text(v: dict) -> str:
    d = v["dataset"]
    out = [f"Run {v['id']}: {v['name']} · {v['mode']} mode · {v['status']}" + (" · SIMULATED" if v["simulate"] else ""), "",
           f"Dataset {d['id']}: {d['repo']} at {d['commit']} ({d['commit_date']}), {d['months']} months",
           f"  {d['cases']} cases: {d['problem']} with an incident ({d['severe']} severe), {d['clean']} clean; {d['left_out']} too recent, left out",
           f"Baseline: {v['baseline_name'] or 'none (the report will give no verdict)'}", ""]
    rows = [[i["name"], i["role"], "stored, reused" if i["reused"] else i["state"], i["trials"], f"{i['done']}/{i['total']}" if i["total"] else "",
             "$0.00" if i["reused"] else money(i["usd"], i["usd_unknown"]), f"{i['tokens']:,}",
             i["metrics"][0]["text"] if i["metrics"] else ""] for i in v["items"]]
    out += [reporting.table(["Configuration", "Role", "State", "Trials", "Cases", "Price", "Tokens", "Lift"], rows), "",
            f"Price: {money(v['usd'], v['usd_unknown'])}, {v['calls']:,} model calls, {v['tokens']:,} tokens, about {v['hours']:.2f} hours"
            + (f"; budget ${v['budget_usd']:,.2f}" + (" - OVER BUDGET" if v["over_budget"] else "") if v["budget_usd"] is not None else "")]
    if v["status"] != "planned":
        out.append(f"Spent: ${v['spent_usd']:,.4f}" + (" (simulated: nothing was paid)" if v["simulate"] else ""))
    if v["code_goes_to"]:
        out.append(f"Source code would go to: {', '.join(v['code_goes_to'])}")
    if v["left_out_combinations"]:
        out += ["Left out:"] + [f"  {x['model']} {x['effort']}: {x['reason']}" for x in v["left_out_combinations"]]
    out += [f"Warning: {w}" for w in v["warnings"]]
    if v["cheaper"] and v["status"] == "planned":
        out += ["Cheaper variants:"] + [f"  {c['change']}: ${c['usd']:,.2f}, about {c['hours']:.2f} hours" for c in v["cheaper"]]
    out += [f"Not finished: {f['name']}: {f['reason']}" for f in v["failures"]]
    return "\n".join(out)


def candidates_text(c: dict) -> str:
    out = []
    if c["ready"]:
        out += ["Can be compared now (same dataset, same mode):",
                reporting.table(["Configuration", "Name", "Lift", "Result of"], [[x["configuration"], x["name"] + (" (simulated)" if x["simulated"] else ""),
                                x["metrics"][0]["text"], x["result_date"]] for x in c["ready"]])]
    if c["missing"]:
        out += [""] * bool(out) + ["No result on this dataset and mode yet; can be run:",
                reporting.table(["Configuration", "Name", "Price"], [[x["configuration"], x["name"], money(x["usd"] or 0, x["price_unknown"])] for x in c["missing"]])]
    return "\n".join(out) or "Nothing else is stored yet."


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # an old console must not stop a run
    args = parser().parse_args(argv)
    try:
        app = App(args.root, args.repo)
        if args.cmd == "catalog":
            if args.action == "sync":
                print(app.sync_catalogue())
            else:
                print(reporting.table(["Model", "Provider", "Input $/MTok", "Output $/MTok", "Effort levels"],
                      [[m["id"], m["provider"], m["input_per_mtok"], m["output_per_mtok"], ", ".join(m["efforts"])] for m in app.catalogue()["models"]]))
        elif args.cmd == "plan":
            v = app.plan(*order_from(args))
            print(run_text(v))
            print(f"\nNext: python -m reviewbench approve {v['id']}" + (" --send-code-out" if v["needs_consent"] else ""))
        elif args.cmd == "plan-missing":
            v = app.plan_missing(args.run, args.configuration)
            print(run_text(v) + f"\n\nNext: python -m reviewbench approve {v['id']}" + (" --send-code-out" if v["needs_consent"] else ""))
        elif args.cmd == "approve":
            v = app.approve(args.run, args.send_code_out)
            print(f"Approved: {money(v['usd'], v['usd_unknown'])}." + (f" Code goes to {', '.join(v['code_goes_to'])}." if v["code_goes_to"] else "")
                  + f"\n\nNext: python -m reviewbench run {v['id']}")
        elif args.cmd == "run":
            v = app.run(args.run, args.resume)
            print(run_text(v))
            if v["comparable"]:
                print("\n" + candidates_text(app.candidates(args.run)))
                print(f"\nNext: python -m reviewbench compare {v['id']}" + (" [--with <configuration>]" if v["baseline"] else " --with <configuration>"))
        elif args.cmd == "show":
            print(run_text(app.run_view(args.run)))
        elif args.cmd == "candidates":
            print(candidates_text(app.candidates(args.run)))
        elif args.cmd == "compare":
            print(reporting.report_text(app.compare(args.run, args.others)))
        elif args.cmd == "report":
            print(reporting.report_text(app.report(args.report)))
        elif args.cmd == "list":
            v = app.runs()
            print(reporting.table(["Run", "Name", "Mode", "Status", "Price"], [[r["id"], r["name"], r["mode"], r["status"] + (", simulated" if r["simulated"] else ""),
                  money(r["usd"])] for r in v["runs"]]))
            if v["reports"]:
                print("\n" + reporting.table(["Report", "Name", "Headline"], [[r["id"], r["name"], r["headline"]] for r in v["reports"]]))
        elif args.cmd == "costs":
            with app.store.session() as con:
                print(costs_text(con, args.by.split(",")))
        elif args.cmd == "serve":
            from .web.server import serve
            serve(args.root, args.repo, args.port)
    except (ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


DIMENSIONS = {"model": "model_id", "effort": "effort", "provider": "provider", "reviewer": "reviewer_id", "dataset": "dataset_id", "run": "run_id", "mode": "mode"}


def costs_text(con, by: list[str]) -> str:
    unknown = [b for b in by if b not in DIMENSIONS]
    if unknown:
        raise ValueError(f"group costs by {', '.join(DIMENSIONS)}")
    cols = ", ".join(DIMENSIONS[b] for b in by)
    rows = con.execute(f"SELECT {cols}, simulated, COUNT(*) AS trials, SUM(cases) AS cases, SUM(tokens) AS tokens, SUM(cost_usd) AS usd, "
                       f"SUM(call_seconds) / 3600.0 AS hours FROM execution_trial_cost GROUP BY {cols}, simulated ORDER BY usd DESC").fetchall()
    return reporting.table([*by, "Trials", "Cases", "Tokens", "Money", "Call hours", "Simulated"],
                           [[*(r[DIMENSIONS[b]] or "-" for b in by), r["trials"], r["cases"], f"{r['tokens']:,}", f"${r['usd']:,.4f}", f"{r['hours']:.2f}",
                             "yes" if r["simulated"] else ""] for r in rows])


if __name__ == "__main__":
    sys.exit(main())
