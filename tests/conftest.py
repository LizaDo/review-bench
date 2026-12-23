"""Shared fixtures. No network and no git: datasets are synthetic, labels carry a mark that must never leak."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from reviewbench import cases  # noqa: E402
from reviewbench.app import App  # noqa: E402

MARK = "SECRETLABEL"


def fake_dataset(store, ds_id="ds1", n=90, commit="abc1234def", months=12) -> str:
    """Every third case is a problem (severity 2-5), the rest clean; 1 in 5 in the holdout and out of the fast sample."""
    con, gt = store.connect(), store.connect_ground_truth()
    folder = store.data / "datasets" / ds_id
    folder.mkdir(parents=True)
    severity = {f"case{i:04d}": (i // 3 % 4) + 2 if i % 3 == 0 else 0 for i in range(n)}
    fast = {c for i, c in enumerate(severity) if i % 5 != 4}
    cases.insert_dataset(con, {"id": ds_id, "repo": "test/repo", "end_requested": "x", "end_commit": commit, "end_date": "2026-01-01",
                               "depth_months": months, "maturation_days": 180, "builder_version": "test", "left_out_by_maturation": 7,
                               "payload_path": str((folder / "cases.jsonl").relative_to(store.root)), **cases.counts(severity, fast)})
    with (folder / "cases.jsonl").open("w") as f:
        for i, (cid, sev) in enumerate(severity.items()):
            removed = "\n".join(f"-if x == {k}:" for k in range(4)) if i % 2 == 0 else "-x = 1"
            path = "django/db/models/query.py" if i % 7 == 0 else "django/utils/text.py"
            diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,4 +1,4 @@\n{removed}\n+y = 2\n"
            f.write(json.dumps({"id": cid, "commit": cid, "description": f"Change {i}", "diff": diff, "files_after": {}}) + "\n")
            con.execute("INSERT INTO cases_review_case VALUES (?, ?, ?, ?, '2025-01-01', ?, ?, 500, ?)",
                        (ds_id, cid, cid, cid + "^", int(cid in fast), int(cid not in fast), f"Change {i}"))
            gt.execute("INSERT INTO label VALUES (?, ?, ?, ?, ?)",
                       (ds_id, cid, sev, json.dumps([{"subject": MARK}] if sev else []), json.dumps([path] if sev else [])))
    con.commit()
    gt.commit()
    return ds_id


@pytest.fixture
def app(tmp_path, monkeypatch):
    for folder in ("catalog", "prompts"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    a = App(tmp_path, tmp_path / "no-repo")
    fake_dataset(a.store)

    def build(store, repo, end, months, **_):
        con = store.connect()
        row = con.execute("SELECT * FROM cases_dataset WHERE depth_months = ?", (months,)).fetchone()
        return dict(row or con.execute("SELECT * FROM cases_dataset WHERE id = ?",
                                       (fake_dataset(store, f"ds{months}", commit="fff", months=months),)).fetchone())
    monkeypatch.setattr(cases, "build", build)
    return a


RULES2 = {"id": "risk-rules-v2", "kind": "rules", "builtin": "risk-rules-v2"}
PROMPT = {"id": "my-prompt", "kind": "prompt", "prompt": "Review {diff}"}


def rules_order(**over) -> dict:
    return {"reviewer": RULES2, "baseline": "rules:risk-rules-v1", **over}


def prompt_order(**over) -> dict:
    return {"reviewer": PROMPT, "baseline": "rules:risk-rules-v1", "simulate": True,
            "combinations": [{"model": "claude-haiku-5-5", "effort": "low"}], **over}


def finish(app, order) -> dict:
    v = app.plan(order)
    app.approve(v["id"], code_out=True)
    return app.run(v["id"])
