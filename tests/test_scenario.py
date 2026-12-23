"""The scenario of 23 December and the six accepted decisions, step by step."""

from __future__ import annotations

import json
import sqlite3

import pytest
from conftest import PROMPT, ROOT, finish, prompt_order, rules_order

from reviewbench import catalogue, evaluation, planning
from reviewbench.execution import builtin, worker


def rows(app, sql, *args):
    return app.store.connect().execute(sql, args).fetchall()


# The order: one new reviewer, run rules ------------------------------------------------------------------

def test_all_combinations_are_the_ones_the_models_accept(app):
    v = app.plan(prompt_order(combinations="all"))
    con = app.store.connect()
    accepted = sum(len(catalogue.efforts_of(m)) or 1 for m in catalogue.models(con))
    assert len([i for i in v["items"] if i["role"] == "new"]) == accepted > 50


def test_chosen_combinations_and_unsupported_ones_are_listed(app):
    v = app.plan(prompt_order(combinations=[{"model": "claude-haiku-5-5", "effort": "low"}, {"model": "gemini-3.1-flash-lite", "effort": "xhigh"}]))
    assert [i["name"].split(" · ")[1:] for i in v["items"] if i["role"] == "new"] == [["claude-haiku-5-5", "low"]]
    assert v["left_out_combinations"][0]["model"] == "gemini-3.1-flash-lite"


def test_model_and_effort_are_for_prompts_only(app):
    with pytest.raises(ValueError, match="prompts only"):
        app.plan(rules_order(combinations=[{"model": "claude-haiku-5-5", "effort": "low"}]))
    with pytest.raises(ValueError, match="combinations"):
        app.plan(prompt_order(combinations=[]))


def test_defaults_are_fast_mode_and_twelve_months(app):
    v = app.plan(rules_order())
    assert v["mode"] == "fast" and v["dataset"]["months"] == 12


def test_repeats_follow_the_mode(app):
    trials = lambda mode: {i["role"]: i["trials"] for i in app.plan(prompt_order(mode=mode))["items"]}
    assert trials("fast") == {"new": 1, "baseline": 1}
    assert trials("full") == {"new": 3, "baseline": 1}, "rule sets always give the same answer"


# Decision 2: the baseline is chosen before the run ----------------------------------------------------------

def test_baseline_must_be_chosen_or_declined(app):
    with pytest.raises(ValueError, match="baseline"):
        app.plan({"reviewer": PROMPT, "combinations": "all"})
    with pytest.raises(ValueError, match="itself"):
        app.plan(rules_order(baseline="rules:risk-rules-v2"))
    assert app.plan(rules_order(baseline="none"))["baseline"] is None


def test_baseline_without_a_result_joins_the_run_and_a_stored_one_is_reused(app):
    first = finish(app, rules_order())
    assert [(i["role"], i["reused"]) for i in first["items"]] == [("new", False), ("baseline", False)]
    second = app.plan(prompt_order())
    base = next(i for i in second["items"] if i["role"] == "baseline")
    assert base["reused"] and base["trials"] == 0 and base["usd"] == 0


# Decision 3: price, approval, consent ------------------------------------------------------------------------

def test_nothing_runs_before_approval(app):
    v = app.plan(rules_order())
    with pytest.raises(ValueError, match="only an approved run"):
        app.run(v["id"])
    assert not rows(app, "SELECT 1 FROM execution_case_result")


def test_price_is_tokens_times_catalogue_price(app):
    v = app.plan(prompt_order(simulate=False, combinations=[{"model": "claude-sonnet-5-5", "effort": "low"}]))
    n = v["dataset"]["cases"]
    tin, tout = n * 500 + n * app.cost["prompt_tokens"], n * app.cost["output_tokens"]["low"]
    assert v["tokens"] == tin + tout
    assert v["usd"] == pytest.approx((tin * 2.0 + tout * 10.0) / 1e6, rel=1e-3)


def test_code_leaves_only_after_a_separate_consent(app):
    v = app.plan(prompt_order(simulate=False))
    assert v["code_goes_to"] == ["anthropic (api.anthropic.com)"]
    with pytest.raises(ValueError, match="separate consent"):
        app.approve(v["id"])
    assert app.approve(v["id"], code_out=True)["status"] == "approved"


def test_rules_and_simulation_need_no_consent(app):
    assert not app.plan(rules_order())["needs_consent"]
    assert not app.plan(prompt_order())["needs_consent"]


def test_over_budget_is_refused_and_cheaper_variants_are_offered(app):
    v = app.plan(prompt_order(simulate=False, mode="full", budget_usd=0.5, combinations=[{"model": "claude-fable-5-2", "effort": e} for e in ("low", "max")]))
    assert v["over_budget"] and v["cheaper"] and all(c["usd"] < v["usd"] for c in v["cheaper"])
    with pytest.raises(ValueError, match="over the budget"):
        app.approve(v["id"], code_out=True)


def test_a_changed_price_needs_a_new_plan(app):
    v = app.plan(prompt_order(simulate=False))
    con = app.store.connect()
    con.execute("UPDATE catalogue_model_price SET valid_to = '2020-01-02' WHERE model_id = 'claude-haiku-5-5'")
    con.execute("INSERT INTO catalogue_model_price (model_id, valid_from, input_per_mtok, output_per_mtok) VALUES ('claude-haiku-5-5', '2020-01-02', 9, 9)")
    con.commit()
    with pytest.raises(ValueError, match="plan again"):
        app.approve(v["id"], code_out=True)


# Run, score, store --------------------------------------------------------------------------------------------

def test_every_configuration_gets_the_same_cases_and_a_stored_result(app):
    v = finish(app, prompt_order(combinations=[{"model": m, "effort": "low"} for m in ("claude-haiku-5-5", "gpt-6-luna")]))
    sets = {}
    for r in rows(app, "SELECT t.configuration_id AS c, r.case_id FROM execution_case_result r JOIN execution_trial t ON t.id = r.trial_id"):
        sets.setdefault(r["c"], set()).add(r["case_id"])
    assert len(sets) == 3 and len(set(map(frozenset, sets.values()))) == 1
    assert {i["state"] for i in v["items"]} == {"stored"}
    assert len(rows(app, "SELECT 1 FROM evaluation_result")) == 3


def test_metrics_match_a_hand_count(app):
    finish(app, rules_order(mode="full"))
    con = app.store.connect_scorer()
    res = con.execute("SELECT r.* FROM evaluation_result r JOIN planning_configuration c ON c.id = r.configuration_id WHERE c.reviewer_version_id LIKE 'risk-rules-v2%'").fetchone()
    data = con.execute("SELECT l.severity, r.alarm FROM execution_case_result r JOIN execution_trial t ON t.id = r.trial_id JOIN gt.label l ON l.case_id = r.case_id "
                       "AND l.dataset_id = t.dataset_id WHERE t.configuration_id = ?", (res["configuration_id"],)).fetchall()
    m = {r["metric"]: r["value"] for r in con.execute("SELECT * FROM evaluation_metric WHERE result_id = ?", (res["id"],))}
    bad, clean = [d for d in data if d["severity"]], [d for d in data if not d["severity"]]
    wd = sum(d["severity"] * d["alarm"] for d in bad) / sum(d["severity"] for d in bad)
    fa = sum(d["alarm"] for d in clean) / len(clean)
    assert m["weighted_detection"] == pytest.approx(wd) and m["false_alarm"] == pytest.approx(fa) and m["lift"] == pytest.approx(wd - fa)


def test_same_order_again_costs_nothing(app):
    finish(app, prompt_order())
    v = app.plan(prompt_order())
    assert all(i["reused"] for i in v["items"]) and v["usd"] == 0 and v["total"] == 0


def test_changed_prompt_is_a_new_version(app):
    a = app.plan(prompt_order())
    b = app.plan(prompt_order(reviewer={**PROMPT, "prompt": "Review carefully {diff}"}))
    assert a["items"][0]["configuration"] != b["items"][0]["configuration"]


def test_a_real_run_never_reuses_or_offers_a_simulated_result(app):
    finish(app, prompt_order())
    real = app.plan(prompt_order(simulate=False))
    assert not next(i for i in real["items"] if i["role"] == "new")["reused"]
    c = app.candidates(finish(app, rules_order())["id"])
    assert not any("my-prompt" in x["name"] for x in c["ready"])
    assert any("my-prompt" in x["name"] for x in c["missing"])


def test_an_incomplete_configuration_gets_no_result(app):
    v = app.plan(rules_order())
    app.approve(v["id"])
    app.run(v["id"])
    con = app.store.connect()
    con.execute("DELETE FROM evaluation_holdout_access")
    con.execute("DELETE FROM evaluation_metric")
    con.execute("DELETE FROM evaluation_result")
    con.execute("DELETE FROM execution_case_result WHERE rowid IN (SELECT rowid FROM execution_case_result LIMIT 1)")
    con.commit()
    assert evaluation.score_run(app.store, v["id"]) == {"stored": 1, "incomplete": 1}


def test_a_run_cannot_start_twice(app):
    v = app.plan(rules_order())
    app.approve(v["id"])
    worker.claim(app.store.connect(), v["id"], False)
    with pytest.raises(ValueError, match="running"):
        worker.claim(app.store.connect(), v["id"], False)


def test_an_interrupted_run_resumes_without_repeating_cases(app, monkeypatch):
    v = app.plan(rules_order(baseline="none"))
    app.approve(v["id"])
    real, calls = worker.A.Builtin.review, []

    def breaks(self, case):
        calls.append(case["id"])
        if len(calls) == 10:
            raise KeyboardInterrupt
        return real(self, case)
    monkeypatch.setattr(worker.A.Builtin, "review", breaks)
    with pytest.raises(KeyboardInterrupt):
        app.run(v["id"])
    assert app.run_view(v["id"])["done"] == 9
    done = app.run(v["id"], resume=True)
    assert done["items"][0]["state"] == "stored" and len(calls) == 10 + v["total"] - 9


# Decision 1: what may be compared ---------------------------------------------------------------------------------

def test_only_the_same_dataset_and_mode_are_offered(app):
    finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, baseline="none", mode="full"))
    finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, baseline="none", months=24))
    fast = finish(app, rules_order())
    c = app.candidates(fast["id"])
    assert c["ready"] == [] and [x["name"] for x in c["missing"]] == ["flag-everything"]
    with pytest.raises(ValueError, match="run it first"):
        app.compare(fast["id"], [c["missing"][0]["configuration"]])


def test_a_missing_configuration_can_be_run_and_then_compared(app):
    finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, baseline="none", mode="full"))
    v = finish(app, rules_order())
    want = app.candidates(v["id"])["missing"][0]["configuration"]
    extra = app.plan_missing(v["id"], want)
    assert extra["dataset"]["id"] == v["dataset"]["id"] and extra["mode"] == v["mode"] and extra["status"] == "planned"
    app.approve(extra["id"])
    app.run(extra["id"])
    assert [x["configuration"] for x in app.candidates(v["id"])["ready"]] == [want]
    roles = {m["name"]: m["role"] for m in app.compare(v["id"], [want])["members"]}
    assert roles == {"risk-rules-v2": "new", "risk-rules-v1": "baseline", "flag-everything": "added_after"}


# Decision 5: the report ---------------------------------------------------------------------------------------------

def test_the_mode_decides_the_kind_of_report(app):
    quick = app.compare(finish(app, rules_order())["id"], [])
    full = app.compare(finish(app, rules_order(mode="full"))["id"], [])
    assert (quick["title"], full["title"]) == ("Quick result", "Decision report")
    assert all(m["holdout_lift"] is None for m in quick["members"]) and all(m["holdout_lift"] is not None for m in full["members"])


def test_report_shows_intervals_verdicts_late_additions_and_limits(app):
    finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, baseline="none"))
    v = finish(app, rules_order())
    r = app.compare(v["id"], [app.candidates(v["id"])["ready"][0]["configuration"]])
    lift = r["members"][0]["deltas"][0]
    assert lift["metric"] == "lift" and lift["low"] <= lift["value"] <= lift["high"] and lift["verdict"] in ("better", "worse", "within noise")
    text = " ".join(r["limitations"])
    assert "Added after the run" in text and "flag-everything" in text and "Labels were not checked" in text and "by chance" in text


def test_without_a_baseline_there_is_no_verdict(app):
    finish(app, rules_order())
    v = finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, baseline="none"))
    r = app.compare(v["id"], [app.candidates(v["id"])["ready"][0]["configuration"]])
    assert "no verdict" in r["headline"] and not any(m["deltas"] for m in r["members"])


def test_a_configuration_is_within_noise_of_itself_and_verdicts_have_a_direction(app):
    v = finish(app, rules_order(reviewer={"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}, mode="full"))
    d = {x["metric"]: x for x in app.compare(v["id"], [])["members"][0]["deltas"]}
    assert d["false_alarm"]["value"] > 0 and d["false_alarm"]["verdict"] == "worse"
    assert d["weighted_detection"]["verdict"] == "better"


def test_reports_are_stored_and_frozen(app):
    v = finish(app, rules_order())
    r = app.compare(v["id"], [])
    con = app.store.connect()
    con.execute("UPDATE evaluation_metric SET value = 0.99")
    con.commit()
    assert app.report(r["id"]) == r
    with pytest.raises(sqlite3.IntegrityError, match="never changes"):
        con.execute("UPDATE reporting_report SET snapshot = '{}'")
    assert app.runs()["reports"][0]["id"] == r["id"]


def test_the_holdout_warning_comes_after_three_scorings(app):
    for k in range(5):
        v = finish(app, prompt_order(mode="full", reviewer={**PROMPT, "prompt": f"v{k} {{diff}}"}))
        limits = " ".join(app.compare(v["id"], [])["limitations"])
        assert ("more than 3 times" in limits) == (k >= 3)


def test_v1_metric_definitions_are_unchanged(app):
    from bench import scorer
    data = [{"severity": s, "alarm": a, "verified": a * 0.5, "findings": a + 1, "cost": 0.01, "seconds": 1.0} for s, a in ((5, 1), (4, 0), (2, 1), (0, 0), (0, 1), (0, 0))]
    import numpy as np
    rows_ = {k: np.array([d[v] for d in data]) for k, v in (("severity", "severity"), ("alarm", "alarm"), ("verified", "verified"), ("findings", "findings"), ("usd", "cost"), ("seconds", "seconds"))}
    rows_["tokens"] = rows_["usd"] * 0
    old, new = scorer.compute(data), evaluation.compute(rows_)
    for a, b in {"lift": "lift", "weighted_detection": "weighted_detection", "detect_severe": "detect_severe", "detect_other": "detect_other", "false_alarm": "false_alarm",
                 "noise_clean": "noise_clean", "verified_catch": "verified_catch", "cost_per_1000": "usd_per_1000_cases", "seconds_per_case": "seconds_per_case"}.items():
        assert float(new[b]) == pytest.approx(old[a]), a


def test_plan_snapshot_is_plain_data(app):
    v = app.plan(rules_order())
    assert json.loads(json.dumps(v)) == v
    assert planning.REPEATS == {"fast": 1, "full": 3}


def test_one_prompt_from_a_file_and_from_the_page_is_one_version(app):
    text = (ROOT / "prompts" / "review-v1.txt").read_text(encoding="utf-8")
    with app.store.session() as con:
        spec = {"id": "p", "kind": "prompt"}
        ids = {catalogue.register_reviewer(con, {**spec, "prompt": t}) for t in (text, text.strip(), text.replace("\n", "\r\n"))}
        assert len(ids) == 1
        assert catalogue.register_reviewer(con, {**spec, "prompt": text + "Be strict."}) not in ids


def test_rule_sets_name_the_same_file_every_time():
    paths = [f"django/db/backends/{n}/base.py" for n in ("sqlite3", "oracle", "mysql", "postgresql", "dummy", "base")]
    diff = "".join(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-a\n+b\n" for p in paths)
    assert list(builtin.diff_stats(diff)["files"]) == paths
    assert builtin.RiskRulesV2().review({"diff": diff})["findings"][0]["file"] == paths[0]
