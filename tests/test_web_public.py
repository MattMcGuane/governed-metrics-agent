"""Public (hosted) mode: allowlist, healthz, Groq-or-offline, and caps.

Offline only except where a FakeProvider or injected client stands in for Groq.
No live API calls. Paid-provider keys must not be used when the public config
is Groq.
"""

from __future__ import annotations

import json
import threading

import pytest

from governed_metrics_agent.llm.errors import ModelBusyError
from governed_metrics_agent.llm.factory import bind_role
from governed_metrics_agent.web.app import (
    BUSY_MESSAGE,
    DISABLED_MESSAGE,
    OFFLINE_LABEL,
    PUBLIC_BANNER,
    PUBLIC_MODELS_PATH,
    REPO_URL,
    App,
    DisabledRouter,
    model_status,
)
from governed_metrics_agent.web.caps import LIMIT_MESSAGE, DemoCaps
from governed_metrics_agent.web.server import (
    ConfigError,
    HOST,
    PUBLIC_BIND,
    clean_host,
    create_server,
    env_flag,
    parse_allowed_hosts,
    resolve_listen,
)
from governed_metrics_agent.metrics.loader import REAL_CATALOG, load_catalog
from tests.test_checks import CLEAN, VIOLATIONS, _build_db
from tests.test_web import Boom, call, make_app


@pytest.fixture(scope="module")
def catalog():
    return load_catalog(REAL_CATALOG)


@pytest.fixture
def dirty_db(tmp_path):
    return _build_db(tmp_path / "dirty.duckdb", CLEAN + VIOLATIONS)


@pytest.fixture
def groq_models(tmp_path):
    p = tmp_path / "groq_models.yaml"
    p.write_text(
        "roles:\n  router:\n    provider: groq\n    model: openai/gpt-oss-120b\n    reasoning_effort: low\n"
    )
    return p


@pytest.fixture
def xai_models(tmp_path):
    p = tmp_path / "xai_models.yaml"
    p.write_text("roles:\n  router:\n    provider: xai\n    model: grok-4.3\n")
    return p


def test_local_defaults_are_unchanged() -> None:
    bind, port, hosts, limit = resolve_listen(False, None, {})
    assert bind == HOST == "127.0.0.1"
    assert port == 8765
    assert hosts == frozenset({"127.0.0.1", "localhost"})
    assert limit == 0


def test_public_mode_binds_all_interfaces_and_reads_port() -> None:
    bind, port, hosts, limit = resolve_listen(
        True, None, {"PORT": "10000", "RENDER_EXTERNAL_HOSTNAME": "demo.onrender.com"}
    )
    assert bind == PUBLIC_BIND == "0.0.0.0"
    assert port == 10000
    assert hosts == frozenset({"demo.onrender.com"})
    assert limit == 0  # caps apply to model calls, not every POST


def test_allowed_hosts_prefer_explicit_list_over_render_hostname() -> None:
    hosts = parse_allowed_hosts(
        True,
        {
            "GMA_ALLOWED_HOSTS": "demo.onrender.com, custom.example:443",
            "RENDER_EXTERNAL_HOSTNAME": "ignored.onrender.com",
        },
    )
    assert hosts == frozenset({"demo.onrender.com", "custom.example"})


def test_public_mode_without_an_allowlist_is_an_error() -> None:
    with pytest.raises(ConfigError, match="GMA_ALLOWED_HOSTS"):
        resolve_listen(True, None, {})
    assert parse_allowed_hosts(False, {"GMA_ALLOWED_HOSTS": "evil.example"}) == frozenset(
        {"127.0.0.1", "localhost"}
    )


def test_env_flag_and_host_cleaning() -> None:
    assert env_flag("GMA_PUBLIC", {"GMA_PUBLIC": "1"})
    assert not env_flag("GMA_PUBLIC", {"GMA_PUBLIC": "0"})
    assert clean_host("Demo.OnRender.com:443") == "demo.onrender.com"


def test_public_models_yaml_is_groq() -> None:
    from governed_metrics_agent.llm.factory import load_models_config

    cfg = load_models_config(PUBLIC_MODELS_PATH)
    assert cfg.roles["router"].provider == "groq"
    assert cfg.roles["router"].model == "openai/gpt-oss-120b"
    assert cfg.roles["sql_writer"].model == "openai/gpt-oss-20b"


def test_no_groq_key_stays_offline_even_if_a_paid_key_is_set(
    catalog, dirty_db, tmp_path, groq_models, monkeypatch
) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("XAI_API_KEY", "sk-test-not-a-real-key")
    app = make_app(catalog, dirty_db, Boom(), tmp_path, groq_models, public=True)
    assert isinstance(app.agent.router, DisabledRouter)
    status = app.status()
    assert status["public"] is True
    assert status["banner"] == PUBLIC_BANNER
    assert status["repo"] == REPO_URL
    assert status["model"]["live"] is False
    assert status["model"]["label"] == OFFLINE_LABEL
    assert status["model"]["key_env"] == "GROQ_API_KEY"
    assert "sk-test-not-a-real-key" not in json.dumps(status)
    body = app.ask({"question": "how many orders came in during March 2017"})
    assert body["status"] == "disabled"
    assert "live model is disabled on this public demo" in body["answer"]["text"]
    assert "state-disabled" in body["html"]
    assert app.ask({"question": "what is our profit"})["status"] == "refused"
    assert app.ask({"question": "sales"})["status"] == "clarify"
    assert app.ask({"request": {"metric": "final_sales"}})["status"] == "answered"


def test_public_free_text_uses_injected_router_when_groq_key_is_set(
    catalog, dirty_db, tmp_path, groq_models, monkeypatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-a-real-key")
    from governed_metrics_agent.llm.fake import FakeProvider
    from governed_metrics_agent.llm.factory import BoundRole, load_models_config

    spec = load_models_config(groq_models).roles["router"]
    router = BoundRole(FakeProvider(default_reply='{"metric": "total_sales"}'), spec)
    app = make_app(catalog, dirty_db, router, tmp_path, groq_models, public=True)
    assert model_status(groq_models, public=True).live is True
    assert app.status()["model"]["label"] == "Model: openai/gpt-oss-120b (groq)"
    assert "gsk-test-not-a-real-key" not in json.dumps(app.status())
    body = app.ask({"question": "how many orders in total"})
    assert body["status"] == "answered" and body["answer"]["value"] == 8
    assert body["model"]["called"] is True
    assert "gsk-test-not-a-real-key" not in json.dumps(body)


def test_caps_count_only_model_calls(catalog, dirty_db, tmp_path, groq_models, monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-a-real-key")
    from governed_metrics_agent.llm.fake import FakeProvider
    from governed_metrics_agent.llm.factory import BoundRole, load_models_config

    spec = load_models_config(groq_models).roles["router"]
    router = BoundRole(FakeProvider(default_reply='{"metric": "total_sales"}'), spec)
    caps = DemoCaps(daily_global=800, per_ip_per_min=10, per_ip_per_day=3)
    app = App(catalog, dirty_db, router, public=True, models_config=groq_models, caps=caps)
    # Deterministic paths do not count.
    assert app.ask({"question": "what is our profit"}, client_ip="1.1.1.1")["status"] == "refused"
    assert app.ask({"question": "sales"}, client_ip="1.1.1.1")["status"] == "clarify"
    assert app.ask({"request": {"metric": "final_sales"}}, client_ip="1.1.1.1")["status"] == "answered"
    assert caps.snapshot()["daily_used"] == 0
    assert app.ask({"question": "how many orders in total"}, client_ip="1.1.1.1")["status"] == "answered"
    assert app.ask({"question": "how many orders in total"}, client_ip="1.1.1.1")["status"] == "answered"
    assert app.ask({"question": "how many orders in total"}, client_ip="1.1.1.1")["status"] == "answered"
    assert caps.snapshot()["daily_used"] == 3
    limited = app.ask({"question": "how many orders in total"}, client_ip="1.1.1.1")
    assert limited["status"] == "limited"
    assert LIMIT_MESSAGE in limited["answer"]["text"]
    assert "free model limit reached, structured picks still work" in limited["html"]
    # Structured picks still work after the cap, and still do not increment.
    assert app.ask({"request": {"metric": "total_sales"}}, client_ip="1.1.1.1")["status"] == "answered"
    assert caps.snapshot()["daily_used"] == 3
    # A different IP has its own daily budget.
    assert app.ask({"question": "how many orders in total"}, client_ip="2.2.2.2")["status"] == "answered"


def test_global_daily_cap_from_env(catalog, dirty_db, tmp_path, groq_models, monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-a-real-key")
    caps = DemoCaps.from_env({"GMA_DAILY_CAP": "2", "GMA_IP_PER_DAY": "40", "GMA_IP_PER_MIN": "10"})
    assert caps.daily_global == 2
    from governed_metrics_agent.llm.fake import FakeProvider
    from governed_metrics_agent.llm.factory import BoundRole, load_models_config

    spec = load_models_config(groq_models).roles["router"]
    app = App(
        catalog,
        dirty_db,
        BoundRole(FakeProvider(default_reply='{"metric": "total_sales"}'), spec),
        public=True,
        models_config=groq_models,
        caps=caps,
    )
    assert app.ask({"question": "how many orders in total"}, client_ip="a")["status"] == "answered"
    assert app.ask({"question": "how many orders in total"}, client_ip="b")["status"] == "answered"
    assert app.ask({"question": "how many orders in total"}, client_ip="c")["status"] == "limited"


def test_provider_busy_is_surfaced_without_retry(
    catalog, dirty_db, tmp_path, groq_models, monkeypatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-a-real-key")

    class OnceThenBusy:
        def __init__(self):
            self.calls = 0

        def complete(self, *a, **k):
            self.calls += 1
            raise ModelBusyError()

    from governed_metrics_agent.llm.factory import BoundRole, load_models_config

    inner = OnceThenBusy()
    spec = load_models_config(groq_models).roles["router"]
    app = App(catalog, dirty_db, BoundRole(inner, spec), public=True, models_config=groq_models)
    body = app.ask({"question": "how many orders in March 2017"})
    assert body["status"] == "busy"
    assert body["answer"]["text"] == BUSY_MESSAGE
    assert "state-busy" in body["html"]
    assert inner.calls == 1


def test_prompt_token_estimate_is_reported(catalog, dirty_db, tmp_path) -> None:
    app = make_app(catalog, dirty_db, Boom(), tmp_path)
    n = app.status()["prompt_tokens_approx"]
    assert 800 <= n <= 2500  # stable prefix is about 1,200 tokens (chars/4)


# ---- HTTP layer --------------------------------------------------------------

@pytest.fixture
def public_app(catalog, dirty_db, tmp_path, groq_models, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    return make_app(catalog, dirty_db, Boom(), tmp_path, groq_models, public=True)


@pytest.fixture
def public_server(public_app):
    srv = create_server(public_app, 0, host="127.0.0.1", allowed_hosts=frozenset({"demo.example"}))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_healthz_does_not_touch_the_database(tmp_path, catalog, groq_models, monkeypatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    missing = tmp_path / "no-such.duckdb"
    app = App(catalog, missing, Boom(), public=True, models_config=groq_models)
    srv = create_server(app, 0, host="127.0.0.1", allowed_hosts=frozenset({"demo.example"}))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        status, _, raw = call(srv, "GET", "/healthz", headers={"Host": "demo.example"})
        assert status == 200 and json.loads(raw) == {"ok": True}
        status, _, raw = call(
            srv, "POST", "/api/ask", {"request": {"metric": "total_sales"}}, headers={"Host": "demo.example"}
        )
        # The missing DB must not have been needed for /healthz (already 200).
        # A structured request against it should fail closed, not succeed.
        assert status in {200, 500}
        if status == 200:
            assert json.loads(raw)["status"] != "answered"
    finally:
        srv.shutdown()
        srv.server_close()


def test_allowlist_accepts_listed_host_and_rejects_others(public_server) -> None:
    ok, _, page = call(public_server, "GET", "/", headers={"Host": "demo.example"})
    assert ok == 200 and b"Governed metrics agent" in page
    assert PUBLIC_BANNER.encode() in page
    assert REPO_URL.encode() in page
    assert call(public_server, "GET", "/", headers={"Host": "demo.example:443"})[0] == 200
    assert call(public_server, "GET", "/healthz", headers={"Host": "demo.example"})[0] == 200
    for host in ("evil.example", "127.0.0.1", "localhost"):
        assert call(public_server, "GET", "/", headers={"Host": host})[0] == 403
        assert call(public_server, "GET", "/healthz", headers={"Host": host})[0] == 403
        assert call(public_server, "POST", "/api/ask", {"question": "sales"}, headers={"Host": host})[0] == 403


def test_status_and_deterministic_ask_over_http(public_server) -> None:
    status, _, raw = call(public_server, "GET", "/api/status", headers={"Host": "demo.example"})
    body = json.loads(raw)
    assert body["public"] is True and body["banner"] == PUBLIC_BANNER
    assert body["model"]["live"] is False
    status, _, raw = call(
        public_server, "POST", "/api/ask", {"question": "what is our profit"}, headers={"Host": "demo.example"}
    )
    assert json.loads(raw)["status"] == "refused"
    status, _, raw = call(
        public_server,
        "POST",
        "/api/ask",
        {"question": "how many orders in March"},
        headers={"Host": "demo.example"},
    )
    assert json.loads(raw)["status"] == "disabled"
    assert DISABLED_MESSAGE.split(".")[0] in json.loads(raw)["answer"]["text"]
