"""Execution context: runs approved trials and stores what each case cost.

A worker receives case ids and reads review cases only. It never opens the labels file and is not told
which cases caused incidents or belong to the holdout.

Every case is saved as soon as it is done, so an interrupted run continues where it stopped. Money is
checked before every call: calls already in flight are counted at their estimate, so the run stops at
the budget and cannot run past it by more than an estimation error.
"""

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .. import catalogue
from ..cases import load_cases, mode_case_ids
from . import adapters as A
from .builtin import ALARM_SEVERITY, SkipTool

MAX_OUTPUT_TOKENS = 64_000
MAX_ERRORS = 5              # a trial gives up after this many failed cases, so a wrong key costs little


class BudgetSpent(Exception):
    pass


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def make_reviewer(con, trial, cost_cfg: dict):
    cfg = con.execute("SELECT c.*, v.content FROM planning_configuration c JOIN catalogue_reviewer_version v "
                      "ON v.id = c.reviewer_version_id WHERE c.id = ?", (trial["configuration_id"],)).fetchone()
    content = json.loads(cfg["content"])
    kind = content["kind"]
    if kind == "rules":
        return A.Builtin(content["builtin"])
    if trial["simulated"]:
        return A.Simulated(content, cfg["effort"], cost_cfg, f"{trial['configuration_id']}|{trial['repeat_no']}")
    if kind == "product_app":
        return A.ProductApp(content)
    if kind == "product_api":
        return A.ProductApi(content)
    model = catalogue.model(con, cfg["model_id"])
    lvl = cfg["effort"] if cfg["effort"] in cost_cfg["output_tokens"] else "medium"
    max_tokens = min(MAX_OUTPUT_TOKENS, max(4_000, cost_cfg["output_tokens"][lvl] * 3))
    adapter = A.MODEL_ADAPTERS.get(model["adapter"])
    if adapter is None:
        raise SkipTool(f"no adapter {model['adapter']} for {model['id']}")
    return adapter(model, cfg["effort"], content["prompt"], max_tokens)


def case_cost(usage: A.Usage, price) -> float:
    if price is None:
        return 0.0
    cached_rate = price["cached_per_mtok"] if price["cached_per_mtok"] is not None else price["input_per_mtok"]
    return ((usage.input - usage.cached) * price["input_per_mtok"] + usage.cached * cached_rate
            + usage.output * price["output_per_mtok"]) / 1e6


def spent(con, run_id: str) -> float:
    """Everything the run was charged, unreadable answers included."""
    return con.execute("SELECT (SELECT COALESCE(SUM(r.cost_usd), 0) FROM execution_case_result r JOIN execution_trial t "
                       "ON t.id = r.trial_id WHERE t.run_id = :r) + (SELECT COALESCE(SUM(lost_usd), 0) FROM execution_trial "
                       "WHERE run_id = :r)", {"r": run_id}).fetchone()[0]


def claim(con, run_id: str, resume: bool) -> None:
    """Take the run, once: two windows or processes cannot run the same order twice."""
    if resume:
        got = con.execute("UPDATE planning_run SET status = 'running' WHERE id = ? AND status IN ('running', 'done', 'stopped') "
                          "AND EXISTS (SELECT 1 FROM execution_trial WHERE run_id = ? AND status <> 'done')", (run_id, run_id)).rowcount
        if got:
            con.execute("UPDATE execution_trial SET status = 'queued', reason = NULL WHERE run_id = ? AND status <> 'done'", (run_id,))
    else:
        got = con.execute("UPDATE planning_run SET status = 'running' WHERE id = ? AND status = 'approved'", (run_id,)).rowcount
    con.commit()
    if not got:
        row = con.execute("SELECT status FROM planning_run WHERE id = ?", (run_id,)).fetchone()
        raise ValueError(f"no run {run_id}" if not row else
                         f"run {run_id} is {row['status']}; " + ("nothing is left to resume" if resume else "only an approved run can start"))


def run(store, run_id: str, cost_cfg: dict, resume: bool = False, claimed: bool = False) -> dict:
    with store.session() as con:
        if not claimed:
            claim(con, run_id, resume)
        return _run(store, con, run_id, cost_cfg)


def _run(store, con, run_id: str, cost_cfg: dict) -> dict:
    order = con.execute("SELECT * FROM planning_run WHERE id = ?", (run_id,)).fetchone()
    budget = order["budget_usd"]
    ids = set(mode_case_ids(con, order["dataset_id"], order["mode"]))
    cases = load_cases(store, order["dataset_id"], ids)
    tally = {"done": 0, "failed": 0, "skipped": 0}
    stopped = False
    for t in con.execute("SELECT * FROM execution_trial WHERE run_id = ? AND status = 'queued' ORDER BY id", (run_id,)).fetchall():
        if stopped:
            _finish(con, t["id"], "skipped", "budget spent")
            tally["skipped"] += 1
            continue
        con.execute("UPDATE execution_trial SET status = 'running', started_at = COALESCE(started_at, ?) WHERE id = ?", (_now(), t["id"]))
        con.commit()
        try:
            _run_trial(con, run_id, t, cases, cost_cfg, budget)
            state, reason = "done", None
        except BudgetSpent:
            state, reason, stopped = "skipped", "budget spent", True
        except SkipTool as exc:
            state, reason = "skipped", str(exc)
        except Exception as exc:
            state, reason = "failed", str(exc)[:500] or type(exc).__name__
        _finish(con, t["id"], state, reason)
        tally[state] += 1
    con.execute("UPDATE planning_run SET status = ? WHERE id = ?", ("stopped" if stopped else "done", run_id))
    con.commit()
    return {**tally, "spent_usd": round(spent(con, run_id), 4), "stopped_by_budget": stopped}


def _finish(con, trial_id: str, state: str, reason: str | None) -> None:
    con.execute("UPDATE execution_trial SET status = ?, reason = ?, finished_at = ? WHERE id = ?", (state, reason, _now(), trial_id))
    con.commit()


def _run_trial(con, run_id: str, t, cases: list[dict], cost_cfg: dict, budget: float | None) -> None:
    reviewer = make_reviewer(con, t, cost_cfg)
    reviewer.check()
    price = con.execute("SELECT * FROM catalogue_model_price WHERE id = ?", (t["price_id"],)).fetchone() if t["price_id"] else None
    have = {r["case_id"] for r in con.execute("SELECT case_id FROM execution_case_result WHERE trial_id = ?", (t["id"],))}
    todo = [c for c in cases if c["id"] not in have]
    money = spent(con, run_id)
    per_case = (t["estimate_usd"] or 0.0) / max(1, t["cases"])

    def save(case_id: str, res: A.Result) -> float:
        usd = res.cost_usd if res.cost_usd is not None else case_cost(res.usage, price)
        alarm = any(f["severity"] >= ALARM_SEVERITY for f in res.findings)
        con.execute("INSERT INTO execution_case_result VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (t["id"], case_id, int(alarm), len(res.findings), res.usage.input, res.usage.cached,
                     res.usage.output, res.usage.reasoning, round(usd, 8), res.latency_ms))
        con.executemany("INSERT INTO execution_finding (trial_id, case_id, file, line, category, severity, message) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [(t["id"], case_id, f["file"], f["line"], f["category"], f["severity"], f["message"]) for f in res.findings])
        con.commit()
        return usd

    def over(in_flight: int) -> bool:
        """The next call does not fit: what is spent, plus calls in flight and this one at their estimate."""
        return budget is not None and (per_case > 0 or money > 0) and money + (in_flight + 1) * per_case > budget + 1e-9

    if not reviewer.remote:
        for case in todo:
            if over(0):
                raise BudgetSpent
            money += save(case["id"], reviewer.review(case))
        return

    queue, flying, errors = iter(todo), {}, []
    with ThreadPoolExecutor(max_workers=int(cost_cfg["parallel_calls"])) as pool:
        nxt = next(queue, None)
        while nxt is not None or flying:
            while nxt is not None and len(errors) < MAX_ERRORS and len(flying) < int(cost_cfg["parallel_calls"]) and not over(len(flying)):
                flying[pool.submit(reviewer.review, nxt)] = nxt["id"]
                nxt = next(queue, None)
            if not flying:
                break
            for fut in wait(flying, return_when=FIRST_COMPLETED).done:
                case_id = flying.pop(fut)
                try:
                    money += save(case_id, fut.result())
                except A.BadAnswer as exc:
                    lost = case_cost(exc.usage, price)
                    money += lost
                    con.execute("UPDATE execution_trial SET lost_usd = lost_usd + ? WHERE id = ?", (lost, t["id"]))
                    con.commit()
                    errors.append(exc)
                except Exception as exc:
                    errors.append(exc)
    if errors:
        raise RuntimeError(f"{len(errors)} of {t['cases']} cases failed, the rest are stored; resume to retry. First error: {errors[0]}")
    if nxt is not None:
        raise BudgetSpent
