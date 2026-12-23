"""Decision 6: labels never reach a tool or a browser."""

from __future__ import annotations

import http.client
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from conftest import MARK, ROOT, finish, prompt_order, rules_order

from reviewbench.app import public
from reviewbench.web import server as web


@pytest.fixture
def site(app):
    handler = type("H", (web.Handler,), {"app": app})
    s = web.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    port = s.server_address[1]
    seen = []

    def call(method, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        base = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"} if method == "POST" else {}
        c.request(method, path, json.dumps(body) if body is not None else None, {**base, **headers})
        r = c.getresponse()
        text = r.read().decode()
        seen.append((path, text, dict(r.getheaders())))
        return r.status, (json.loads(text) if text.startswith(("{", "[")) else text)
    yield call, seen, port
    s.shutdown()


def web_run(call, order):
    status, v = call("POST", "/api/plan", order)
    assert status == 200, v
    call("POST", f"/api/runs/{v['id']}/approve", {"send_code_out": True})
    assert call("POST", f"/api/runs/{v['id']}/start", {})[0] == 200
    for _ in range(400):
        v = call("GET", f"/api/runs/{v['id']}")[1]
        if not v["active"] and v["status"] in ("done", "stopped"):
            return v
        time.sleep(0.02)
    raise AssertionError("the run did not finish")


def test_whole_scenario_in_the_browser_leaks_nothing(site):
    call, seen, _ = site
    flag = {"id": "flag-everything", "kind": "rules", "builtin": "flag-everything"}
    web_run(call, rules_order(reviewer=flag, baseline="none", mode="full"))
    web_run(call, rules_order(reviewer=flag, baseline="none"))
    for mode in ("fast", "full"):
        v = web_run(call, rules_order(mode=mode))
        c = call("GET", f"/api/runs/{v['id']}/candidates")[1]
        status, r = call("POST", f"/api/runs/{v['id']}/compare", {"with": [x["configuration"] for x in c["ready"]]})
        assert status == 200 and len(r["members"]) == 3
        assert call("GET", f"/api/reports/{r['id']}")[1] == r
    web_run(call, prompt_order())
    for path in ("/", "/app.js", "/style.css", "/api/catalogue", "/api/runs"):
        assert call("GET", path)[0] == 200
    everything = "\n".join(text for _, text, _ in seen)
    assert len(seen) > 20
    assert MARK not in everything, "label evidence"
    assert not re.search(r"case\d{4}", everything), "case ids"
    data = "\n".join(text for path, text, _ in seen if path.startswith("/api/"))
    for word in ("fix_files", "evidence", "is_holdout", "case_id", "in_fast_sample", '"severity"', '"alarm"'):
        assert word not in data, word


def test_an_unlisted_field_cannot_leave_the_server():
    with pytest.raises(RuntimeError, match="severity"):
        public({"runs": [{"id": "x", "severity": 4}]})


def test_only_its_own_page_may_give_orders(site):
    call, _, port = site
    order = rules_order()
    assert call("POST", "/api/plan", order, Origin="https://evil.example")[0] == 403
    assert call("POST", "/api/plan", order, **{"Content-Type": "text/plain"})[0] == 415
    assert call("GET", "/api/runs", Host="evil.example")[0] == 403
    assert call("GET", "/api/runs", Host=f"localhost:{port}")[0] == 200
    assert call("GET", "/../store.py")[0] == 404 and call("GET", "/data/v3/ground_truth.sqlite")[0] == 404


def test_page_cannot_name_files_on_the_server(site):
    call, _, _ = site
    status, v = call("POST", "/api/plan", prompt_order(reviewer={"id": "x", "kind": "prompt", "prompt_file": "/etc/passwd"}))
    assert status == 400 and "prompt" in v["error"]


def test_errors_are_plain_and_hide_details(site, monkeypatch, app, capsys):
    call, _, _ = site
    assert call("POST", "/api/plan", {"baseline": "none"}) == (400, {"error": "name the new reviewer"})
    assert call("GET", "/api/runs/run-nope")[0] == 400
    monkeypatch.setattr(app, "runs", lambda: 1 / 0)
    status, v = call("GET", "/api/runs")
    assert status == 500 and "division" not in v["error"]


def test_page_uses_text_only_and_loads_nothing_from_outside(site):
    call, seen, _ = site
    call("GET", "/")
    assert "default-src 'none'" in seen[-1][2]["Content-Security-Policy"]
    js = (ROOT / "reviewbench/web/static/app.js").read_text(encoding="utf-8")
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", js)
    for f in ("index.html", "style.css"):
        assert not re.search(r"https?://", (ROOT / "reviewbench/web/static" / f).read_text(encoding="utf-8"))


def test_execution_and_the_web_server_cannot_read_labels(app):
    finish(app, rules_order())
    for table in ("label", "gt.label"):
        with pytest.raises(sqlite3.OperationalError):
            app.store.connect().execute(f"SELECT * FROM {table}").fetchall()
    readers = {p.relative_to(ROOT).as_posix() for p in Path(ROOT / "reviewbench").rglob("*.py") if "connect_scorer()" in p.read_text(encoding="utf-8") and p.name != "store.py"}
    assert readers == {"reviewbench/evaluation.py"}
    writers = {p.name for p in Path(ROOT / "reviewbench").rglob("*.py") if "connect_ground_truth()" in p.read_text(encoding="utf-8") and p.name != "store.py"}
    assert writers == {"cases.py"}
