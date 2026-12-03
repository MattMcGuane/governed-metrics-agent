"""Web view: handlers, rendering, and the local-only server.

Offline only: FakeProvider and synthetic DuckDB files. No key, no network
beyond 127.0.0.1 sockets opened by the tests themselves.
"""

from __future__ import annotations

import http.client
import json
import threading

import pytest

from governed_metrics_agent.ask import LazyRouter
from governed_metrics_agent.costs.logger import CostLogger
from governed_metrics_agent.costs.prices import PriceBook
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.metrics import load_catalog
from governed_metrics_agent.metrics.loader import REAL_CATALOG
from governed_metrics_agent.web import server as web_server
from governed_metrics_agent.web.app import OFFLINE_LABEL, App, model_status
from tests.test_checks import CLEAN, VIOLATIONS, _build_db

FINAL_BY_MONTH_2017 = {
    "request": {
        "metric": "final_sales",
        "time_range": {"start": "2017-01-01", "end": "2018-01-01", "grain": "month"},
    }
}


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(REAL_CATALOG)


@pytest.fixture
def dirty_db(tmp_path):
    return _build_db(tmp_path / "dirty.duckdb", CLEAN + VIOLATIONS)


@pytest.fixture
def fake_models(tmp_path):
    p = tmp_path / "fake_models.yaml"
    p.write_text("roles:\n  router:\n    provider: fake\n    model: fake-router\n")
    return p


@pytest.fixture
def xai_models(tmp_path):
    p = tmp_path / "xai_models.yaml"
    p.write_text("roles:\n  router:\n    provider: xai\n    model: grok-4.3\n")
    return p


class Boom:
    """A router that fails the test if anything reaches the model."""

    def complete(self, *a, **k):
        raise AssertionError("the model must not be called on this path")


def make_app(catalog, db, router, tmp_path, models_config=None, public=False):
    return App(
        catalog,
        db,
        router,
        logger=CostLogger(tmp_path / "calls.jsonl", book=PriceBook.load()),
        models_config=models_config,
        public=public,
    )


@pytest.fixture
def offline_app(catalog, dirty_db, tmp_path):
    return make_app(catalog, dirty_db, Boom(), tmp_path)


def order_of(html: str, *markers: str) -> list[int]:
    return [html.index(m) for m in markers]


# ---- answer first -----------------------------------------------------------

def test_response_is_ordered_answer_definition_sql_flags(offline_app) -> None:
    body = offline_app.ask({"request": {"metric": "total_sales"}})
    keys = list(body)
    assert keys.index("answer") < keys.index("definition") < keys.index("query") < keys.index("flags")
    assert body["answer"]["kind"] == "number" and body["answer"]["value"] == 8
    assert body["answer"]["unit"] == "orders"
    html = body["html"]
    a, d, s, f = order_of(html, 'id="answer"', 'id="definition"', 'id="sql"', 'id="flags"')
    assert a < d < s < f
    assert html.rindex('class="flag ') > f  # flags are the last thing on the page
    assert "<details id=\"sql\"" in html  # collapsible
    assert "COUNT(DISTINCT o.order_id)" in html and "Parameters" in html


def test_table_answer_shows_month_and_order_counts(offline_app) -> None:
    body = offline_app.ask(FINAL_BY_MONTH_2017)
    assert body["status"] == "answered"
    assert body["answer"]["kind"] == "table"
    assert body["answer"]["columns"] == ["Month", "Final sales"]
    assert all(len(r[0]) == 7 for r in body["answer"]["rows"])  # 2017-01 style
    assert body["question"] == "Final sales by month, 2017"
    assert "$" not in json.dumps(body["answer"])  # order counts, not currency


# ---- flags -------------------------------------------------------------------

def test_flag_severities_labels_and_counts(offline_app) -> None:
    body = offline_app.ask({"request": {"metric": "total_sales"}})
    by_id = {f["check_id"]: f for f in body["flags"]}
    assert by_id["delivered_without_payment"]["label"] == "CRITICAL_FINANCIAL"
    assert by_id["canceled_or_unavailable_with_payment"]["label"] == "CRITICAL_FINANCIAL"
    assert by_id["canceled_or_unavailable_with_payment"]["count"] == 2
    assert by_id["reconciliation"]["label"] == "CRITICAL_FINANCIAL"
    assert by_id["reconciliation"]["drilldown"] is False
    for wid in ("delivered_without_delivery_date", "canceled_with_delivery_date", "payment_does_not_match_order_cost"):
        assert by_id[wid]["label"] == "WARNING" and by_id[wid]["severity"] == "warning"
    order = [f["severity"] for f in body["flags"]]
    assert order == sorted(order, key=lambda s: s != "critical")  # critical first
    html = body["html"]
    assert 'class="chip sev-critical">CRITICAL_FINANCIAL' in html
    assert 'class="chip sev-warning">WARNING' in html
    assert "<code class=\"check-id\">canceled_or_unavailable_with_payment</code>" in html
    assert "2 orders" in html and "1 order<" in html


def test_clean_data_has_no_flags_section(catalog, tmp_path, offline_app) -> None:
    clean = _build_db(tmp_path / "clean.duckdb", CLEAN)
    app = make_app(catalog, clean, Boom(), tmp_path)
    body = app.ask({"request": {"metric": "total_sales"}})
    assert body["flags"] == [] and 'id="flags"' not in body["html"]


def test_flag_drilldown_returns_ids_in_scope(offline_app) -> None:
    body = offline_app.ask({"request": {"metric": "total_sales"}})
    out = offline_app.flags({"check": "canceled_or_unavailable_with_payment", "request": body["request"]})
    assert out["status"] == "answered"
    assert sorted(out["ids"]) == ["c1", "u1"]
    assert out["limit"] == 1000 and out["truncated"] is False
    # the flags container carries the request so the page can drill down
    assert json.loads(_attr(body["html"], "data-request")) == body["request"]


def test_flag_drilldown_is_capped_at_1000(catalog, tmp_path) -> None:
    rows = [(f"x{i:04d}", "delivered", "2018-01-10 10:00:00", "2018-01-20 10:00:00", [], [(1.0, 0.0)]) for i in range(1005)]
    app = make_app(catalog, _build_db(tmp_path / "big.duckdb", rows), Boom(), tmp_path)
    out = app.flags({"check": "delivered_without_payment", "request": {"metric": "total_sales"}})
    assert len(out["ids"]) == 1000 and out["truncated"] is True


def test_flag_drilldown_rejects_bad_input(offline_app) -> None:
    assert offline_app.flags({"check": "nope", "request": {"metric": "total_sales"}})["status"] != "answered"
    assert offline_app.flags({"check": "delivered_without_payment", "request": {"metric": "x; DROP TABLE orders"}})["status"] != "answered"
    assert offline_app.flags("junk")["status"] == "invalid"


def _attr(html: str, name: str) -> str:
    import html as h

    start = html.index(f'{name}="') + len(name) + 2
    return h.unescape(html[start : html.index('"', start)])


# ---- refusal, clarification, unsupported (no key, no model) -------------------

@pytest.mark.parametrize("q", ["what is our profit", "what is the outlook for orders"])
def test_refusals_render_distinctly_and_skip_the_model(offline_app, q) -> None:
    body = offline_app.ask({"question": q})
    assert body["status"] == "refused"
    assert body["model"] == {"called": False, "why": "matched a refusal rule"}
    html = body["html"]
    assert 'class="result state-refused"' in html and "badge-refused" in html and "Not available" in html
    assert 'id="sql"' not in html and 'id="flags"' not in html and 'id="definition"' not in html
    assert "Not available: " not in html  # the badge says it once


def test_clarification_offers_clickable_metrics_and_reasks(offline_app) -> None:
    body = offline_app.ask({"question": "sales"})
    assert body["status"] == "clarify"
    html = body["html"]
    assert 'class="result state-clarify"' in html and "Which one do you mean?" in html
    ids = [o["metric"] for o in body["clarify"]["options"]]
    assert ids == ["total_sales", "final_sales", "cancelled_sales", "open_sales"]
    for mid in ids:
        assert f'class="option" data-metric="{mid}"' in html
    assert 'id="sql"' not in html and 'id="flags"' not in html
    # what the page sends when an option is clicked
    again = offline_app.ask({"request": {"metric": "final_sales"}})
    assert again["status"] == "answered" and again["definition"]["metric"] == "final_sales"


def test_unsupported_metric_has_its_own_state(offline_app) -> None:
    body = offline_app.ask({"request": {"metric": "returned_sales"}})
    assert body["status"] == "unsupported"
    assert 'class="result state-unsupported"' in body["html"]
    assert "Olist has no returns, refunds, or return status data" in body["html"]
    assert body["query"] is None and body["flags"] == []


def test_invalid_structured_request_is_reported_not_run(offline_app) -> None:
    body = offline_app.ask({"request": {"metric": "total_sales", "sql": "select 1"}})
    assert body["status"] == "invalid" and "state-failed" in body["html"]
    assert body["query"] is None
    assert offline_app.ask({"question": "x", "request": {}})["status"] == "error"
    assert offline_app.ask("junk")["status"] == "error"
    assert offline_app.ask({"question": 5})["status"] == "error"


def test_question_text_is_escaped(offline_app) -> None:
    body = offline_app.ask({"question": "<script>alert(1)</script> profit"})
    assert "<script>" not in body["html"] and "&lt;script&gt;" in body["html"]


# ---- model line, key handling, cost -----------------------------------------

def test_no_key_message_and_offline_label(catalog, dirty_db, tmp_path, xai_models, monkeypatch) -> None:
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    app = make_app(catalog, dirty_db, LazyRouter(xai_models), tmp_path, xai_models)
    assert model_status(xai_models).label == OFFLINE_LABEL == "Model: none / offline (deterministic path)"
    assert app.status()["model"]["label"] == OFFLINE_LABEL
    body = app.ask({"question": "how many orders came in during March 2017"})
    assert body["status"] == "needs_key"
    assert "needs the model" in body["answer"]["text"] and "XAI_API_KEY" in body["answer"]["text"]
    assert 'class="result state-needs-key"' in body["html"]
    assert body["model"]["called"] is False
    # deterministic paths still work with no key
    assert app.ask({"question": "what is our profit"})["status"] == "refused"
    assert app.ask({"question": "sales"})["status"] == "clarify"
    assert app.ask({"request": {"metric": "final_sales"}})["status"] == "answered"
    assert app.ask({"request": {"metric": "returned_sales"}})["status"] == "unsupported"


def test_live_label_when_a_key_is_set_and_value_never_shown(catalog, dirty_db, tmp_path, xai_models, monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "sk-test-not-a-real-key")
    app = make_app(catalog, dirty_db, Boom(), tmp_path, xai_models)
    status = app.status()
    assert status["model"] == {"live": True, "label": "Model: grok-4.3 (xai)", "key_env": "XAI_API_KEY"}
    assert "sk-test-not-a-real-key" not in json.dumps(status)


def test_model_call_shows_tokens_and_cost(catalog, dirty_db, tmp_path, fake_models) -> None:
    router = bind_role("router", fake_models, reply_fn=lambda m: '{"metric": "total_sales"}', model_alias="grok-4.3")
    app = make_app(catalog, dirty_db, router, tmp_path, fake_models)
    body = app.ask({"question": "how many orders in total"})
    assert body["status"] == "answered" and body["answer"]["value"] == 8
    m = body["model"]
    assert m["called"] and m["model"] == "grok-4.3" and m["input_tokens"] > 0 and m["output_tokens"] > 0
    assert m["estimated_usd"] > 0
    assert "Model call: grok-4.3" in body["html"] and "tokens in" in body["html"] and "est. $" in body["html"]
    assert app.status()["session"]["model_calls"] == 1
    assert (tmp_path / "calls.jsonl").read_text().count("\n") == 1  # the existing cost log


def test_model_failure_does_not_leak_details(catalog, dirty_db, tmp_path) -> None:
    class Broken:
        def complete(self, *a, **k):
            raise RuntimeError("secret-looking detail sk-123")

    body = make_app(catalog, dirty_db, Broken(), tmp_path).ask({"question": "how many orders in March"})
    assert body["status"] == "error" and "RuntimeError" in body["answer"]["text"]
    assert "sk-123" not in json.dumps(body)


# ---- the server --------------------------------------------------------------

@pytest.fixture
def running(offline_app):
    srv = web_server.create_server(offline_app, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    h = dict(headers or {})
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    out = (r.status, dict(r.getheaders()), r.read())
    conn.close()
    return out


def test_binds_to_loopback_only(running) -> None:
    assert running.server_address[0] == "127.0.0.1"
    assert web_server.HOST == "127.0.0.1"


def test_no_option_can_change_the_host() -> None:
    with pytest.raises(SystemExit):
        web_server.main(["--host", "0.0.0.0"])


def test_page_and_static_files_are_self_contained(running) -> None:
    status, headers, body = call(running, "GET", "/")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    page = body.decode()
    stripped = page.replace("http://127.0.0.1", "").replace("https://github.com/MattMcGuane/governed-metrics-agent", "")
    assert "http://" not in stripped and "https://" not in stripped
    for quick in ("sales", "what is our profit", "what is the outlook for orders", "Final sales by month in 2017", "Returned sales"):
        assert quick in call(running, "GET", "/static/app.js")[2].decode()
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert call(running, "GET", "/static/app.css")[0] == 200
    assert call(running, "GET", "/nope")[0] == 404


def test_api_ask_over_http(running) -> None:
    status, _, raw = call(running, "POST", "/api/ask", {"question": "what is our profit"})
    body = json.loads(raw)
    assert status == 200 and body["status"] == "refused"
    status, _, raw = call(running, "GET", "/api/status")
    assert status == 200 and json.loads(raw)["years"] == [2016, 2017, 2018]
    status, _, raw = call(running, "POST", "/api/flags", {"check": "delivered_without_payment", "request": {"metric": "total_sales"}})
    assert json.loads(raw)["ids"] == ["d1"]


def test_foreign_host_wrong_type_and_bad_bodies_are_refused(running) -> None:
    assert call(running, "GET", "/", headers={"Host": "evil.example"})[0] == 403
    assert call(running, "POST", "/api/ask", {"question": "x"}, headers={"Host": "evil.example:80"})[0] == 403
    assert call(running, "POST", "/api/ask", b'{"question": "x"}', headers={"Content-Type": "text/plain"})[0] == 415
    assert call(running, "POST", "/api/ask", b"{not json")[0] == 400
    assert call(running, "POST", "/api/ask", b"x" * 20000)[0] == 413
    assert call(running, "POST", "/api/other", {})[0] == 404
