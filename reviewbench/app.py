"""Application service: the scenario, once, for both the web page and the command line.

    plan -> approve -> run (and score) -> candidates -> compare (and report)

Everything returned here may be shown to a person or sent to a browser. It is built from named fields,
and `public` refuses any field that is not on the ALLOWED list. Adding a field that could carry a label
or a case id is therefore a deliberate edit of that list, and tests/test_labels.py guards it.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
import sqlite3
import threading
import traceback
from pathlib import Path

from . import cases, catalogue, evaluation, planning, reporting
from .execution import worker
from .execution.builtin import BUILTINS
from .store import Store

ALLOWED = set("""
id name kind title headline mode simulated created status run runs report reports members metrics deltas changes limitations comparisons
dataset repo commit commit_date months maturation_days left_out cases problem severe clean period_from period_to
role repeats result_date holdout_lift holdout_times metric label value low high text range verdict
started_catching stopped_catching new_false_alarms removed_false_alarms
models provider tier efforts default_effort effort_verified input_per_mtok output_per_mtok retired key_ready key_env price_note
rule_sets configurations configuration version checked
usd usd_unknown tokens hours calls budget_usd baseline baseline_name items reused goes_to code_goes_to needs_consent left_out_combinations
model effort reason warnings cheaper change simulate
trials done total spent_usd state failures active can_resume
ready missing comparable price_unknown over_budget
""".split())


def public(value):
    """Fail closed: an unexpected field is an error, never a leak."""
    if isinstance(value, dict):
        extra = set(value) - ALLOWED
        if extra:
            raise RuntimeError(f"field not allowed to leave the server: {', '.join(sorted(extra))}")
        return {k: public(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [public(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise RuntimeError(f"type not allowed to leave the server: {type(value).__name__}")


def session(method):
    """Give the method a database connection of its own, as its first argument."""
    @functools.wraps(method)
    def call(self, *args, **kwargs):
        with self.store.session() as con:
            return method(self, con, *args, **kwargs)
    return call


class App:
    def __init__(self, root: Path, repo: Path, user: str = "cli"):
        self.root, self.repo, self.user = Path(root), Path(repo), user
        self.store = Store(self.root)
        self.cost = catalogue.load_yaml(self.root / "catalog" / "cost.yaml")
        self._active: set[str] = set()
        self._lock = threading.Lock()
        with self.store.session() as con:
            if not con.execute("SELECT 1 FROM catalogue_model").fetchone():
                catalogue.sync_models(con, self.root / "catalog" / "models.yaml")

    # Catalogue ------------------------------------------------------------------------------------------

    @session
    def sync_catalogue(self, con) -> dict:
        return catalogue.sync_models(con, self.root / "catalog" / "models.yaml")

    @session
    def catalogue(self, con) -> dict:
        today = _today()
        out = []
        for m in catalogue.models(con):
            p = catalogue.price_on(con, m["id"], today)
            out.append({"id": m["id"], "provider": m["provider"], "tier": m["tier"], "efforts": catalogue.efforts_of(m) or ["default"],
                        "default_effort": m["default_effort"] or "default", "effort_verified": bool(m["effort_verified"]),
                        "input_per_mtok": p["input_per_mtok"] if p else None, "output_per_mtok": p["output_per_mtok"] if p else None,
                        "retired": bool(m["retired_on"] and m["retired_on"] <= today),
                        "key_env": m["key_env"], "key_ready": bool(os.environ.get(m["key_env"] or ""))})
        checked = str(catalogue.load_yaml(self.root / "catalog" / "models.yaml").get("checked", ""))
        return public({"models": out, "rule_sets": list(BUILTINS), "configurations": self._known(con), "checked": checked})

    def _known(self, con) -> list[dict]:
        rows = con.execute("SELECT DISTINCT configuration_id AS id FROM evaluation_result").fetchall()
        return sorted(({"id": r["id"], "name": planning.name_of(planning.configuration(con, r["id"]))} for r in rows), key=lambda x: x["name"])

    # 1. Order and price ---------------------------------------------------------------------------------

    def plan(self, order: dict, base_dir: Path | None = None) -> dict:
        order = planning.normalise(order)
        ds = cases.build(self.store, self.repo, order["commit"], order["months"])
        with self.store.session() as con:
            plan = planning.build(con, order, ds, self.cost, base_dir)
            options = planning.cheaper(con, order, plan, ds, self.cost, base_dir)
            run_id = planning.save(con, order, ds, plan, options, self.user)
        return self.run_view(run_id)

    def plan_missing(self, run_id: str, configuration_id: str) -> dict:
        """The wanted configuration has no comparable result: price a run of it on the same dataset and mode."""
        with self.store.session() as con:
            r = self._run(con, run_id)
            ds = con.execute("SELECT * FROM cases_dataset WHERE id = ?", (r["dataset_id"],)).fetchone()
            conf = planning.configuration(con, configuration_id)
            item = planning.price_item(con, conf["reviewer_version_id"], conf["model_id"], conf["effort"], "new", ds, r["mode"],
                                       bool(r["simulate"]), self.cost, _today())
            order = {"mode": r["mode"], "months": ds["depth_months"], "commit": ds["end_commit"], "simulate": bool(r["simulate"]), "budget_usd": None,
                     "reviewer": {"id": conf["reviewer_id"]}, "baseline": "none", "name": f"{conf['reviewer_id']}, to compare with {r['name']}"}
            new_id = planning.save(con, order, ds, planning.Plan(items=[item]), [], self.user)
        return self.run_view(new_id)

    # 2. Approval ----------------------------------------------------------------------------------------

    def approve(self, run_id: str, code_out: bool = False) -> dict:
        with self.store.session() as con:
            planning.approve(con, run_id, code_out)
        return self.run_view(run_id)

    # 3. Run and score -----------------------------------------------------------------------------------

    def run(self, run_id: str, resume: bool = False) -> dict:
        """Run to the end, then score. Used by the command line."""
        with self.store.session() as con:
            worker.claim(con, run_id, resume)
        self._execute(run_id)
        return self.run_view(run_id)

    def start(self, run_id: str, resume: bool = False) -> dict:
        """The same in the background. Used by the web server; the page polls run_view."""
        with self._lock:
            if run_id in self._active:
                raise ValueError(f"run {run_id} is already going")
            with self.store.session() as con:
                worker.claim(con, run_id, resume)
            self._active.add(run_id)
        threading.Thread(target=self._background, args=(run_id,), daemon=True).start()
        return self.run_view(run_id)

    def _background(self, run_id: str) -> None:
        try:
            self._execute(run_id)
        except Exception:
            traceback.print_exc()
            with self.store.session() as con:
                con.execute("UPDATE planning_run SET status = 'stopped' WHERE id = ?", (run_id,))
        finally:
            with self._lock:
                self._active.discard(run_id)

    def _execute(self, run_id: str) -> None:
        worker.run(self.store, run_id, self.cost, claimed=True)
        evaluation.score_run(self.store, run_id)

    # 4. Compare and report ------------------------------------------------------------------------------

    @session
    def candidates(self, con, run_id: str) -> dict:
        r = self._run(con, run_id)
        ds = con.execute("SELECT * FROM cases_dataset WHERE id = ?", (r["dataset_id"],)).fetchone()
        c = evaluation.candidates(con, r)
        ready = [{"configuration": x["configuration"], "name": x["name"], "simulated": bool(x["result"]["simulated"]),
                  "result_date": x["result"]["created_at"][:10], "metrics": self._headline(con, x["result"]["id"])} for x in c["ready"]]
        missing = []
        for x in c["missing"]:
            conf = planning.configuration(con, x["configuration"])
            try:
                item = planning.price_item(con, conf["reviewer_version_id"], conf["model_id"], conf["effort"], "new", ds, r["mode"],
                                           bool(r["simulate"]), self.cost, _today())
            except ValueError:
                continue    # for example, a model without a current price
            missing.append({"configuration": x["configuration"], "name": x["name"], "usd": item.usd, "price_unknown": item.usd is None})
        return public({"run": run_id, "mode": r["mode"], "ready": ready, "missing": missing})

    def compare(self, run_id: str, configuration_ids: list[str]) -> dict:
        if not isinstance(configuration_ids, list) or not all(isinstance(c, str) for c in configuration_ids):
            raise ValueError("name the configurations to compare")
        cmp_id = evaluation.compare(self.store, run_id, configuration_ids)
        with self.store.session() as con:
            report_id = reporting.store_report(con, cmp_id, self.user)
        return self.report(report_id)

    @session
    def report(self, con, report_id: str) -> dict:
        return public(reporting.load_report(con, report_id))

    # Views ----------------------------------------------------------------------------------------------

    @staticmethod
    def _run(con: sqlite3.Connection, run_id: str):
        r = con.execute("SELECT * FROM planning_run WHERE id = ?", (run_id,)).fetchone()
        if not r:
            raise ValueError(f"no run {run_id}")
        return r

    @staticmethod
    def _headline(con, result_id: str) -> list[dict]:
        rows = {m["metric"]: m for m in con.execute("SELECT * FROM evaluation_metric WHERE result_id = ?", (result_id,))}
        return [{"metric": k, "label": reporting.LABELS[k], "text": reporting.fmt(k, rows[k]["value"]),
                 "range": reporting.spread(k, rows[k]["ci_low"], rows[k]["ci_high"])}
                for k in ("lift", "detect_severe", "false_alarm", "usd_per_1000_cases")]

    @session
    def run_view(self, con, run_id: str) -> dict:
        r = self._run(con, run_id)
        ds = con.execute("SELECT * FROM cases_dataset WHERE id = ?", (r["dataset_id"],)).fetchone()
        plan = json.loads(r["plan"])
        items = []
        for c in con.execute("SELECT * FROM planning_run_configuration WHERE run_id = ? ORDER BY role DESC, rowid", (run_id,)).fetchall():
            t = con.execute("SELECT COUNT(*) AS n, SUM(cases) AS total, SUM(estimate_usd) AS usd, SUM(estimate_usd IS NULL) AS unknown, SUM(estimate_tokens) AS tokens, "
                            "SUM(estimate_hours) AS hours FROM execution_trial WHERE run_id = ? AND configuration_id = ?", (run_id, c["configuration_id"])).fetchone()
            done = con.execute("SELECT COUNT(*) FROM execution_case_result r JOIN execution_trial t ON t.id = r.trial_id "
                               "WHERE t.run_id = ? AND t.configuration_id = ?", (run_id, c["configuration_id"])).fetchone()[0]
            states = {x["status"] for x in con.execute("SELECT status FROM execution_trial WHERE run_id = ? AND configuration_id = ?", (run_id, c["configuration_id"]))}
            res = evaluation.result_for(con, c["configuration_id"], r)
            state = "stored" if res else next((s for s in ("running", "failed", "skipped", "queued", "planned") if s in states), "done")
            items.append({"configuration": c["configuration_id"], "name": planning.name_of(planning.configuration(con, c["configuration_id"])),
                          "role": c["role"], "simulated": bool(c["simulated"]), "reused": bool(c["reused"]), "trials": t["n"],
                          "usd": t["usd"] or 0.0, "usd_unknown": bool(t["unknown"]), "tokens": t["tokens"] or 0, "hours": t["hours"] or 0.0,
                          "done": done, "total": t["total"] or 0, "state": state,
                          "metrics": self._headline(con, res["id"]) if res else []})
        failures = [{"name": planning.name_of(planning.configuration(con, x["configuration_id"])), "reason": x["reason"]} for x in con.execute(
            "SELECT DISTINCT configuration_id, reason FROM execution_trial WHERE run_id = ? AND status IN ('failed', 'skipped')", (run_id,)).fetchall()]
        unfinished = con.execute("SELECT 1 FROM execution_trial WHERE run_id = ? AND status <> 'done'", (run_id,)).fetchone()
        reports = [{"id": x["id"], "kind": x["kind"], "created": x["created_at"]} for x in con.execute(
            "SELECT p.id, p.kind, p.created_at FROM reporting_report p JOIN evaluation_comparison c ON c.id = p.comparison_id "
            "WHERE c.run_id = ? ORDER BY p.created_at", (run_id,))]
        goes_to, active = json.loads(r["code_goes_to"]), run_id in self._active
        base = r["baseline_config_id"]
        return public({
            "id": run_id, "name": r["name"], "mode": r["mode"], "status": r["status"], "simulate": bool(r["simulate"]), "created": r["created_at"],
            "dataset": {"id": ds["id"], "repo": ds["repo"], "commit": ds["end_commit"][:12], "commit_date": ds["end_date"], "months": ds["depth_months"],
                        "period_from": ds["period_from"], "period_to": ds["period_to"], "maturation_days": ds["maturation_days"],
                        "left_out": ds["left_out_by_maturation"], **cases.mode_counts(ds, r["mode"])},
            "usd": r["estimate_usd"], "usd_unknown": bool(r["estimate_unknown"]), "tokens": r["estimate_tokens"], "hours": r["estimate_hours"],
            "calls": plan["calls"] if "calls" in plan else 0, "budget_usd": r["budget_usd"],
            "over_budget": r["budget_usd"] is not None and r["estimate_usd"] > r["budget_usd"],
            "baseline": base, "baseline_name": planning.name_of(planning.configuration(con, base)) if base else None,
            "items": items, "code_goes_to": goes_to, "needs_consent": bool(goes_to),
            "left_out_combinations": plan["left_out"], "warnings": plan["warnings"],
            "cheaper": [{**{k: v for k, v in a.items() if k != "configurations"}, "total": a["configurations"]} for a in plan["cheaper"]],
            "done": sum(i["done"] for i in items), "total": sum(i["total"] for i in items), "spent_usd": worker.spent(con, run_id),
            "failures": failures, "active": active, "can_resume": bool(unfinished) and not active and r["status"] in ("running", "done", "stopped"),
            "comparable": r["status"] in ("done", "stopped") and any(i["state"] == "stored" for i in items), "reports": reports})

    @session
    def runs(self, con) -> dict:
        return public({
            "runs": [{"id": r["id"], "name": r["name"], "mode": r["mode"], "status": r["status"], "simulated": bool(r["simulate"]), "usd": r["estimate_usd"],
                      "created": r["created_at"]} for r in con.execute("SELECT * FROM planning_run ORDER BY created_at DESC, rowid DESC")],
            "reports": [{"id": r["id"], "kind": r["kind"], "created": r["created_at"], "name": (s := json.loads(r["snapshot"]))["name"], "headline": s["headline"],
                         "simulated": s["simulated"]} for r in con.execute("SELECT * FROM reporting_report ORDER BY created_at DESC, rowid DESC")]})


def _today() -> str:
    return dt.date.today().isoformat()
