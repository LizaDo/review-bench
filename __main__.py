"""Command line.

  python -m bench build --repo PATH            build the dataset (cases + hidden labels)
  python -m bench run --tools a,b --baseline a  fast check for a developer
  python -m bench run --tools a,b,c --mode full full comparison for a decision report
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import dataset, report, runner, scorer
from .tools import REGISTRY

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    p = argparse.ArgumentParser(prog="bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--repo", type=Path, required=True)
    b.add_argument("--since", default="2021-01-01")
    b.add_argument("--until", default="2026-06-01")
    r = sub.add_parser("run")
    r.add_argument("--tools", required=True, help=f"comma list of {', '.join(REGISTRY)}")
    r.add_argument("--mode", choices=["fast", "full"], default="fast")
    r.add_argument("--baseline")
    args = p.parse_args()

    data = ROOT / "data"
    if args.cmd == "build":
        meta = dataset.build(args.repo, data, until=args.until, since=args.since)
        print(json.dumps(meta, indent=2))
        return

    tools = args.tools.split(",")
    out = runner.run(data, tools, args.mode, ROOT / "cache")
    labels = {l["id"]: l for l in runner.load_jsonl(data / "labels.jsonl")}
    scored = scorer.score(out, labels, baseline=args.baseline)
    results = ROOT / "results"
    results.mkdir(exist_ok=True)
    for key, run in out["runs"].items():
        state = f"skipped: {run['skipped']}" if run["skipped"] else f"{run['new_runs']} new runs"
        print(f"{key}@{run['version']}: {state}")
    if args.mode == "fast" and args.baseline:
        for key in scored["tools"]:
            if key != args.baseline:
                text = report.quick_result(scored, key)
                (results / f"quick-{key}.md").write_text(text)
                print("\n" + text)
    meta = json.loads((data / "meta.json").read_text())
    (results / f"{args.mode}.json").write_text(
        json.dumps(report.decision_data(scored, meta, args.mode), indent=2))
    print(f"\nSaved {results / (args.mode + '.json')}")


if __name__ == "__main__":
    main()
