"""Adapters against a local stand-in for the providers: request shape, answers, retries, budget. Not the live APIs."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import PROMPT, prompt_order

from reviewbench import catalogue
from reviewbench.execution import adapters as A

ANSWER = json.dumps({"findings": [{"file": "a.py", "line": 3, "severity": "4", "message": "breaks"}, "junk"]})


@pytest.fixture
def provider(app, monkeypatch):
    """Points every catalogue model at a local server and records what it receives."""
    seen, plan = [], {"status": [], "text": ANSWER}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), body))
            status = plan["status"].pop(0) if plan["status"] else 200
            t = plan["text"]
            out = {"/messages": {"content": [{"type": "text", "text": t}], "usage": {"input_tokens": 90, "cache_read_input_tokens": 10, "output_tokens": 50}},
                   "/responses": {"output": [{"type": "message", "content": [{"type": "output_text", "text": t}]}],
                                  "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 10}, "output_tokens": 50, "output_tokens_details": {"reasoning_tokens": 20}}},
                   "/chat/completions": {"choices": [{"message": {"content": t}}], "usage": {"prompt_tokens": 100, "completion_tokens": 50}},
                   "/product": {"findings": json.loads(ANSWER)["findings"], "cost_usd": 0.02}}.get(
                self.path, {"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}, {"text": t}]}}],
                            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 30, "thoughtsTokenCount": 20}})
            data = json.dumps(out).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    server = type("S", (ThreadingHTTPServer,), {"request_queue_size": 128})(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    con = app.store.connect()
    con.execute("UPDATE catalogue_model SET base_url = ?", (f"http://127.0.0.1:{server.server_address[1]}",))
    con.commit()
    for k in ("ANTHROPIC", "OPENAI", "GEMINI", "MOONSHOT"):
        monkeypatch.setenv(f"{k}_API_KEY", "test-key")
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    yield {"seen": seen, "plan": plan, "url": f"http://127.0.0.1:{server.server_address[1]}", "app": app}
    server.shutdown()


CASE = {"id": "c", "description": "Fix {context} handling", "diff": "+x", "files_after": {}}


@pytest.mark.parametrize("model, path, effort_at, header", [
    ("claude-haiku-5-5", "/messages", ("output_config", "effort"), "X-api-key"),
    ("gpt-6-luna", "/responses", ("reasoning", "effort"), "Authorization"),
    ("gemini-3.8-flash", "/models/gemini-3.8-flash:generateContent", ("generationConfig", "thinkingConfig", "thinkingLevel"), "X-goog-api-key"),
    ("kimi-k3.1-pro", "/chat/completions", ("reasoning_effort",), "Authorization")])
def test_each_adapter_sends_effort_and_returns_one_format(provider, model, path, effort_at, header):
    row = catalogue.model(provider["app"].store.connect(), model)
    r = A.MODEL_ADAPTERS[row["adapter"]](row, "low", "Look: {description} {diff}", 1000).review(CASE)
    got_path, headers, body = provider["seen"][-1]
    assert got_path == path and "test-key" in {k.lower(): v for k, v in headers.items()}[header.lower()]
    for key in effort_at:
        body = body[key]
    assert body == "low"
    assert r.findings == [{"file": "a.py", "line": 3, "category": "", "severity": 4, "message": "breaks"}]
    assert r.usage.input == 100 and r.usage.output == 50
    assert "Fix {context} handling +x" in json.dumps(provider["seen"][-1][2])


def test_busy_provider_is_retried_and_a_refusal_is_not(provider):
    row = catalogue.model(provider["app"].store.connect(), "claude-haiku-5-5")
    a = A.Anthropic(row, "low", "{diff}", 1000)
    provider["plan"]["status"] = [429, 529]
    assert a.review(CASE).findings and len(provider["seen"]) == 3
    provider["plan"]["status"] = [401]
    with pytest.raises(RuntimeError, match="401"):
        a.review(CASE)
    assert len(provider["seen"]) == 4


def test_real_run_through_the_stand_in_is_charged_by_usage(provider):
    app = provider["app"]
    v = app.plan(prompt_order(simulate=False))
    app.approve(v["id"], code_out=True)
    done = app.run(v["id"])
    n = v["dataset"]["cases"]
    assert done["items"][0]["state"] == "stored" and len(provider["seen"]) == n
    assert done["spent_usd"] == pytest.approx(n * (90 * 0.10 + 10 * 0.01 + 50 * 0.50) / 1e6, rel=1e-3)


def test_the_run_stops_at_the_budget_and_keeps_what_it_paid_for(provider):
    app = provider["app"]
    v = app.plan(prompt_order(simulate=False, baseline="none", combinations=[{"model": "claude-haiku-5-5", "effort": "low"}]))
    v = app.plan(prompt_order(simulate=False, baseline="none", budget_usd=v["usd"] + 0.001))
    app.approve(v["id"], code_out=True)
    con = app.store.connect()   # the provider turns out a hundred times dearer than the estimate
    con.execute("UPDATE catalogue_model_price SET input_per_mtok = 100, cached_per_mtok = 100, output_per_mtok = 100 WHERE model_id = 'claude-haiku-5-5'")
    con.commit()
    app.cost["parallel_calls"] = 2
    done = app.run(v["id"])
    assert done["status"] == "stopped" and 0 < done["done"] < done["total"] and not done["comparable"]
    assert done["spent_usd"] <= v["budget_usd"] + 2 * 0.015 + 1e-6
    assert "budget" in done["failures"][0]["reason"]


def test_an_unreadable_answer_is_a_failure_not_a_clean_review(provider):
    app = provider["app"]
    provider["plan"]["text"] = "Looks good to me!"
    v = app.plan(prompt_order(simulate=False, baseline="none"))
    app.approve(v["id"], code_out=True)
    done = app.run(v["id"])
    assert done["items"][0]["state"] == "failed" and "findings format" in done["failures"][0]["reason"]
    assert done["spent_usd"] > 0, "the provider charged for these answers"
    assert len(provider["seen"]) <= 5 + app.cost["parallel_calls"], "it gives up early"
    provider["plan"]["text"] = ANSWER
    assert app.run(v["id"], resume=True)["items"][0]["state"] == "stored"


def test_a_missing_key_skips_the_configuration_with_a_reason(provider, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    app = provider["app"]
    v = app.plan(prompt_order(simulate=False))
    app.approve(v["id"], code_out=True)
    done = app.run(v["id"])
    assert done["failures"] == [{"name": done["items"][0]["name"], "reason": "ANTHROPIC_API_KEY is not set"}] and not provider["seen"]


def test_product_api_bills_per_case_and_simulation_sends_nothing(provider):
    app = provider["app"]
    order = {"reviewer": {"id": "vendor", "kind": "product_api", "endpoint": provider["url"] + "/product", "price_per_case_usd": 0.02}, "baseline": "none"}
    v = app.plan({**order, "simulate": True})
    app.approve(v["id"])
    app.run(v["id"])
    assert not provider["seen"]
    v = app.plan(order)
    assert v["usd"] == pytest.approx(0.02 * v["dataset"]["cases"])
    app.approve(v["id"])
    done = app.run(v["id"])
    assert done["failures"] == [] and done["spent_usd"] == pytest.approx(v["usd"])


def test_reviewer_input_is_checked(app):
    for bad in ({**PROMPT, "prompt": "no placeholder"}, {"id": "p", "kind": "product_api", "endpoint": "http://example.com"},
                {"id": "p", "kind": "product_api", "endpoint": "https://example.com", "key_env": "AWS_SECRET_ACCESS_KEY"}, {"id": "<b>", "kind": "rules", "builtin": "ruff-linter"}):
        with pytest.raises(ValueError):
            app.plan(prompt_order(reviewer=bad))
