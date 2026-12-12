"""Sampler and runner.

The runner only ever opens cases.jsonl. It never reads labels.jsonl, so a tool cannot see
the hidden truth. The sampler reads labels only to stratify the sample; it passes on case ids.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

from .tools import REGISTRY, SkipTool, Tool


def load_jsonl(path: Path) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def sample(labels: list[dict], mode: str, seed: int = 42, fast_other: int = 40) -> list[str]:
    """fast: no holdout; all severity 4-5, a fixed sample of 1-3, same number of clean cases.
    full: every case, holdout included."""
    if mode == "full":
        return [l["id"] for l in labels]
    rng = random.Random(seed)
    pool = [l for l in labels if not l["holdout"]]
    severe = [l["id"] for l in pool if l["severity"] >= 4]
    other = [l["id"] for l in pool if 1 <= l["severity"] <= 3]
    clean = [l["id"] for l in pool if l["severity"] == 0]
    other = rng.sample(other, min(fast_other, len(other)))
    clean = rng.sample(clean, min(len(severe) + len(other), len(clean)))
    return sorted(severe + other + clean)


def run_tool(tool: Tool, cases: list[dict], cache_dir: Path, repeats: int = 1) -> dict:
    """Run one tool on every case. Outputs are cached per tool version, case and repeat."""
    folder = cache_dir / f"{tool.name}@{tool.version}"
    folder.mkdir(parents=True, exist_ok=True)
    results, new_runs, skipped = {}, 0, None
    for case in cases:
        runs = []
        for r in range(repeats):
            path = folder / f"{case['id']}.{r}.json"
            if path.exists():
                runs.append(json.loads(path.read_text()))
                continue
            start = time.perf_counter()
            try:
                out = tool.review(case)
            except SkipTool as exc:
                skipped = str(exc)
                break
            out["seconds"] = round(time.perf_counter() - start, 4)
            path.write_text(json.dumps(out))
            runs.append(out)
            new_runs += 1
        if skipped:
            break
        results[case["id"]] = runs
    return {"tool": tool.name, "version": tool.version, "results": results,
            "new_runs": new_runs, "skipped": skipped}


def run(data_dir: Path, tool_keys: list[str], mode: str, cache_dir: Path) -> dict:
    labels = load_jsonl(data_dir / "labels.jsonl")
    ids = set(sample(labels, mode))
    cases = [c for c in load_jsonl(data_dir / "cases.jsonl") if c["id"] in ids]
    repeats = 3 if mode == "full" else 1
    runs = {}
    for key in tool_keys:
        tool = REGISTRY[key]()
        # Deterministic tools give the same answer every time: one run is enough.
        reps = repeats if key == "llm-reviewer" else 1
        runs[key] = run_tool(tool, cases, cache_dir, reps)
    return {"mode": mode, "case_ids": sorted(ids), "runs": runs}
