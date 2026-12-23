"""Planning context: from an order to a priced run.

An order names one new reviewer and the run rules:

    reviewer       {id, kind, ...}: a prompt, a rule set or a product
    commit         commit id or date on main; default: the latest commit
    months         period before the commit; default 12
    mode           fast | full; default fast
    combinations   prompts only: "all", or a list of {model, effort}
    baseline       "none", "rules:<rule set>", "config:<id>", or "combination:<model>:<effort>" of this run
    budget_usd     optional
    simulate       optional: nothing leaves the machine, findings are random

The planner expands the combinations, leaves out those a model does not accept, reuses stored results,
adds the baseline when it has no result on this dataset and mode, and prices the rest. Nothing runs
until the price is approved.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import catalogue
from .cases import MODES, mode_case_ids, mode_counts

REPEATS = {"fast": 1, "full": 3}   # prompts and products; rule sets are deterministic and run once
FEW_PROBLEMS = 30


@dataclass
class Item:
    """One configuration of the run."""
    configuration_id: str
    reviewer_version_id: str
    model_id: str | None
    effort: str | None
    role: str                       # new | baseline
    simulated: bool
    repeats: int
    cases: int
    usd: float | None = 0.0         # for all repeats; None = unknown
    tokens: int = 0
    hours: float = 0.0
    price_id: int | None = None
    reused: bool = False
    goes_to: str | None = None


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    left_out: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    baseline_id: str | None = None

    @property
    def usd(self) -> float:
        return round(sum(i.usd or 0 for i in self.items), 4)

    @property
    def tokens(self) -> int:
        return sum(i.tokens for i in self.items)

    @property
    def hours(self) -> float:
        return round(sum(i.hours for i in self.items), 3)

    @property
    def calls(self) -> int:
        return sum(i.cases * i.repeats for i in self.items if i.model_id and not i.reused)

    @property
    def unknown_cost(self) -> bool:
        return any(i.usd is None for i in self.items)

    @property
    def goes_to(self) -> list[str]:
        return sorted({i.goes_to for i in self.items if i.goes_to and not i.reused and not i.simulated})


def normalise(order: dict) -> dict:
    o = {"mode": "fast", "months": 12, "commit": None, "combinations": [], "budget_usd": None, "simulate": False, **order}
    if not isinstance(o.get("reviewer"), dict):
        raise ValueError("name the new reviewer")
    if o["mode"] not in MODES:
        raise ValueError("mode must be fast or full")
    try:
        o["months"] = int(o["months"])
        o["budget_usd"] = None if o["budget_usd"] in (None, "") else float(o["budget_usd"])
    except (TypeError, ValueError):
        raise ValueError("the period and the budget must be numbers") from None
    if o["budget_usd"] is not None and not o["budget_usd"] >= 0:
        raise ValueError("the budget cannot be negative")
    if not o.get("baseline"):
        raise ValueError('choose a baseline before the run, or say "none"')
    o["simulate"] = bool(o["simulate"])
    return o


def config_id(version_id: str, model_id: str | None, effort: str | None) -> str:
    return hashlib.sha256(f"{version_id}|{model_id}|{effort}".encode()).hexdigest()[:12]


def configuration(con, cid: str):
    row = con.execute("SELECT c.*, v.reviewer_id, v.content FROM planning_configuration c JOIN catalogue_reviewer_version v "
                      "ON v.id = c.reviewer_version_id WHERE c.id = ?", (cid,)).fetchone()
    if not row:
        raise ValueError(f"no configuration {cid}")
    return row


def name_of(row) -> str:
    """review-prompt@ab12 · model · effort"""
    rid, _, digest = row["reviewer_version_id"].rpartition("@")
    label = rid if json.loads(row["content"])["kind"] == "rules" else f"{rid}@{digest[:4]}"
    return label + (f" · {row['model_id']} · {row['effort']}" if row["model_id"] else "")


def expand(con, combinations, today: str) -> tuple[list[tuple[str, str]], list[dict], list[str]]:
    """All accepted model + effort combinations, or the chosen ones."""
    wanted: list[tuple[str, str | None]] = []
    if combinations == "all":
        for m in catalogue.models(con):
            wanted += [(m["id"], e) for e in (catalogue.efforts_of(m) or ["default"])]
    else:
        if not isinstance(combinations, list) or not combinations:
            raise ValueError('a prompt needs model and effort combinations: "all", or a list')
        wanted = [(c.get("model"), c.get("effort") or "default") for c in combinations]
    out, left, warn = [], [], []
    for m, e in wanted:
        row = catalogue.model(con, m)
        accepted = catalogue.efforts_of(row)
        level = row["default_effort"] if e == "default" and accepted else e
        if row["retired_on"] and row["retired_on"] <= today:
            left.append({"model": m, "effort": e, "reason": "the model is retired"})
        elif (accepted and level not in accepted) or (not accepted and level != "default"):
            left.append({"model": m, "effort": e, "reason": f"the model accepts {', '.join(accepted) or 'no effort setting'}"})
        elif (m, level) not in out:
            out.append((m, level))
            if not row["effort_verified"]:
                warn.append(f"{m}: effort levels are not confirmed on the provider's page")
    if not out:
        raise ValueError("no valid combination is left: " + "; ".join(f"{x['model']} {x['effort']}: {x['reason']}" for x in left))
    return out, left, list(dict.fromkeys(warn))


def has_result(con, cid: str, ds_id: str, mode: str, simulated: bool) -> bool:
    return bool(con.execute("SELECT 1 FROM evaluation_result WHERE configuration_id = ? AND dataset_id = ? AND mode = ? "
                            "AND simulated = ?", (cid, ds_id, mode, int(simulated))).fetchone())


def price_item(con, version_id: str, model_id, effort, role: str, ds, mode: str, simulate: bool, cost: dict, today: str) -> Item:
    content = json.loads(catalogue.version(con, version_id)["content"])
    kind = content["kind"]
    ids = mode_case_ids(con, ds["id"], mode)
    n = len(ids)
    item = Item(config_id(version_id, model_id, effort), version_id, model_id, effort, role,
                simulated=simulate and kind != "rules", repeats=1 if kind == "rules" else REPEATS[mode], cases=n,
                goes_to=catalogue.destination(con, content, model_id))
    con.execute("INSERT OR IGNORE INTO planning_configuration VALUES (?, ?, ?, ?)", (item.configuration_id, version_id, model_id, effort))
    total = n * item.repeats
    if kind == "prompt":
        price = catalogue.price_on(con, model_id, today)
        if price is None:
            raise ValueError(f"{model_id} has no price on {today}; run `catalog sync`")
        lvl = effort if effort in cost["output_tokens"] else "medium"
        where = "AND in_fast_sample = 1" if mode == "fast" else ""
        est_in = con.execute(f"SELECT COALESCE(SUM(input_tokens_estimate), 0) FROM cases_review_case WHERE dataset_id = ? {where}",
                             (ds["id"],)).fetchone()[0]
        context = cost["context_tokens"] if "{context}" in content["prompt"] else 0
        tin = est_in * item.repeats + total * (max(cost["prompt_tokens"], len(content["prompt"]) // 4) + context)
        tout = total * cost["output_tokens"][lvl]
        item.usd = (tin * price["input_per_mtok"] + tout * price["output_per_mtok"]) / 1e6
        item.tokens, item.price_id = tin + tout, price["id"]
        item.hours = total * cost["seconds_per_call"][lvl] / 3600 / cost["parallel_calls"]
    elif kind == "product_api":
        per = content.get("price_per_case_usd")
        item.usd = None if per is None else per * total
        item.hours = total * 20 / 3600 / cost["parallel_calls"]
    elif kind == "product_app":
        item.usd = None
    else:
        item.hours = total * 0.2 / 3600
    if has_result(con, item.configuration_id, ds["id"], mode, item.simulated):
        item.reused, item.usd, item.tokens, item.hours = True, 0.0, 0, 0.0
    return item


def _baseline(con, ref: str, items: list[Item]) -> tuple[str, str | None, str | None] | None:
    """The configuration the baseline names: (reviewer version, model, effort)."""
    if ref == "none":
        return None
    kind, _, rest = ref.partition(":")
    if kind == "rules":
        return catalogue.register_reviewer(con, {"id": rest, "kind": "rules", "builtin": rest}), None, None
    if kind == "config":
        c = configuration(con, rest)
        return c["reviewer_version_id"], c["model_id"], c["effort"]
    if kind == "combination":
        m, _, e = rest.rpartition(":")
        for i in items:
            if i.model_id == m and i.effort == e:
                return i.reviewer_version_id, m, e
        raise ValueError(f"the baseline {m} {e} is not among the combinations of this run")
    raise ValueError('a baseline is "none", "rules:<rule set>", "config:<id>" or "combination:<model>:<effort>"')


def build(con, order: dict, ds, cost: dict, base_dir: Path | None = None, today: str | None = None) -> Plan:
    today = today or dt.date.today().isoformat()
    spec, mode, sim = order["reviewer"], order["mode"], order["simulate"]
    version_id = catalogue.register_reviewer(con, spec, base_dir)
    plan = Plan()
    if spec["kind"] == "prompt":
        combos, plan.left_out, plan.warnings = expand(con, order["combinations"], today)
    elif order["combinations"]:
        raise ValueError("model and effort apply to prompts only; rule sets and products bring their own")
    else:
        combos = [(None, None)]
    plan.items = [price_item(con, version_id, m, e, "new", ds, mode, sim, cost, today) for m, e in combos]

    base = _baseline(con, order["baseline"], plan.items)
    if base:
        plan.baseline_id = config_id(*base)
        own = next((i for i in plan.items if i.configuration_id == plan.baseline_id), None)
        if own and len(plan.items) == 1:
            raise ValueError("the baseline is the new reviewer itself: choose another one, or none")
        if own:
            own.role = "baseline"
        else:
            plan.items.append(price_item(con, *base, "baseline", ds, mode, sim, cost, today))
    n = mode_counts(ds, mode)
    if n["problem"] < FEW_PROBLEMS:
        plan.warnings.insert(0, f"only {n['problem']} changes with an incident in this set: intervals will be wide. Take a longer period.")
    if plan.unknown_cost:
        plan.warnings.append("the price of a product is unknown: the total leaves it out")
    return plan


def cheaper(con, order: dict, plan: Plan, ds, cost: dict, base_dir: Path | None = None) -> list[dict]:
    """Cheaper versions of the same order, each priced. Offered only when they save something."""
    variants = []
    if order["mode"] == "full":
        variants.append(("fast mode", {"mode": "fast"}))
    if order["reviewer"]["kind"] == "prompt":
        low = {}
        for i in plan.items:
            if i.role == "new" and i.model_id:
                rank = list(cost["output_tokens"]).index(i.effort) if i.effort in cost["output_tokens"] else 0
                if i.model_id not in low or rank < low[i.model_id][0]:
                    low[i.model_id] = (rank, i.effort)
        lowest = {"combinations": [{"model": m, "effort": e} for m, (_, e) in low.items()]}
        if not str(order["baseline"]).startswith("combination:"):
            variants.append(("lowest chosen effort of each model", lowest))
            if order["mode"] == "full":
                variants.append(("fast mode and lowest effort", {"mode": "fast", **lowest}))
    out = []
    for label, change in variants:
        p = build(con, {**order, **change}, ds, cost, base_dir)
        if p.usd < plan.usd - 0.005:
            out.append({"change": label, "usd": p.usd, "tokens": p.tokens, "hours": p.hours, "configurations": len(p.items)})
    return sorted(out, key=lambda a: a["usd"])


def save(con, order: dict, ds, plan: Plan, alternatives: list[dict], created_by: str) -> str:
    run_id = f"run-{dt.datetime.now():%m%d-%H%M}-{uuid.uuid4().hex[:4]}"
    new = next(i for i in plan.items)
    snapshot = {"left_out": plan.left_out, "warnings": plan.warnings, "cheaper": alternatives, "calls": plan.calls,
                "commit": order["commit"] or "latest", "months": order["months"], "baseline": order["baseline"]}
    con.execute("INSERT INTO planning_run (id, name, reviewer_version_id, dataset_id, mode, baseline_config_id, simulate, budget_usd, "
                "estimate_usd, estimate_unknown, estimate_tokens, estimate_hours, code_goes_to, status, plan, created_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
                (run_id, order.get("name") or order["reviewer"]["id"], new.reviewer_version_id, ds["id"], order["mode"], plan.baseline_id,
                 int(order["simulate"]), order["budget_usd"], plan.usd, int(plan.unknown_cost), plan.tokens, plan.hours,
                 json.dumps(plan.goes_to), json.dumps(snapshot), created_by))
    k = 0
    for i in plan.items:
        con.execute("INSERT INTO planning_run_configuration VALUES (?, ?, ?, ?, ?)",
                    (run_id, i.configuration_id, i.role, int(i.simulated), int(i.reused)))
        for r in range(1, (0 if i.reused else i.repeats) + 1):
            k += 1
            con.execute("INSERT INTO execution_trial (id, run_id, configuration_id, dataset_id, mode, repeat_no, price_id, simulated, cases, "
                        "estimate_usd, estimate_tokens, estimate_hours, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned')",
                        (f"{run_id}:{k:04d}", run_id, i.configuration_id, ds["id"], order["mode"], r, i.price_id, int(i.simulated), i.cases,
                         None if i.usd is None else i.usd / i.repeats, i.tokens // i.repeats, i.hours / i.repeats))
    con.commit()
    return run_id


def approve(con, run_id: str, code_out: bool = False, today: str | None = None) -> dict:
    today = today or dt.date.today().isoformat()
    r = con.execute("SELECT * FROM planning_run WHERE id = ?", (run_id,)).fetchone()
    if not r:
        raise ValueError(f"no run {run_id}")
    if r["status"] != "planned":
        raise ValueError(f"run {run_id} is {r['status']}, not waiting for approval")
    if r["budget_usd"] is not None and r["estimate_usd"] > r["budget_usd"]:
        raise ValueError(f"the price ${r['estimate_usd']:.2f} is over the budget ${r['budget_usd']:.2f}: take a cheaper variant")
    if r["budget_usd"] is not None and r["estimate_unknown"]:
        raise ValueError("a budget needs a known price: give the product's price per case")
    for t in con.execute("SELECT DISTINCT t.price_id, p.model_id FROM execution_trial t JOIN catalogue_model_price p ON p.id = t.price_id "
                         "WHERE t.run_id = ? AND t.simulated = 0", (run_id,)):
        if catalogue.price_on(con, t["model_id"], today)["id"] != t["price_id"]:
            raise ValueError(f"the price of {t['model_id']} changed since this plan: plan again")
    goes_to = json.loads(r["code_goes_to"])
    if goes_to and not code_out:
        raise ValueError(f"source code would go to {', '.join(goes_to)}: this needs a separate consent")
    done = con.execute("UPDATE planning_run SET status = 'approved', code_out_confirmed = ?, approved_at = datetime('now') "
                       "WHERE id = ? AND status = 'planned'", (int(bool(goes_to)), run_id)).rowcount
    if done:
        con.execute("UPDATE execution_trial SET status = 'queued' WHERE run_id = ? AND status = 'planned'", (run_id,))
    con.commit()
    return {"run": run_id, "code_goes_to": goes_to}
