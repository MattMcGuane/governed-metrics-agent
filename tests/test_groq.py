"""Groq provider: request shape and 429 handling, over a mock HTTP server.

No live API calls and no real keys. A dummy value is given to the OpenAI
client so it will send a request; tests never print it.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from governed_metrics_agent.llm.base import Message
from governed_metrics_agent.llm.errors import MissingAPIKeyError, ModelBusyError
from governed_metrics_agent.llm.factory import bind_role, make_provider
from governed_metrics_agent.llm.groq import GroqProvider, is_rate_limit


def test_groq_provider_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="console.groq.com"):
        GroqProvider()


def test_is_rate_limit_uses_status_not_body() -> None:
    class E(Exception):
        status_code = 429

    class Other(Exception):
        status_code = 500

    assert is_rate_limit(E())
    assert not is_rate_limit(Other("429 appears in a message"))
    assert not is_rate_limit(RuntimeError("nope"))


class _FakeChatClient:
    def __init__(self, text: str = '{"metric": "total_sales"}', status: int = 200) -> None:
        self.captured: dict = {}
        self.calls = 0
        self._text = text
        self._status = status

        def create(**kwargs):
            self.calls += 1
            self.captured.update(kwargs)
            if self._status == 429:
                err = type("RateLimitError", (Exception,), {"status_code": 429})()
                raise err
            return {
                "choices": [{"message": {"content": self._text}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 12},
            }

        self.chat = type("chat", (), {"completions": type("completions", (), {"create": staticmethod(create)})})()


def test_groq_request_uses_chat_completions_and_json_mode() -> None:
    client = _FakeChatClient()
    provider = GroqProvider(client=client)
    result = provider.complete(
        [Message(role="system", content="route"), Message(role="user", content="q")],
        model="openai/gpt-oss-120b",
        prompt_cache_key="ignored",
        reasoning_effort="low",
    )
    assert result.text == '{"metric": "total_sales"}'
    assert client.captured["model"] == "openai/gpt-oss-120b"
    assert client.captured["messages"][0] == {"role": "system", "content": "route"}
    assert client.captured["response_format"] == {"type": "json_object"}
    assert client.captured["reasoning_effort"] == "low"
    assert "prompt_cache_key" not in client.captured
    assert "input" not in client.captured  # Responses API shape must not be used
    assert result.usage.input_tokens == 80
    assert result.usage.output_tokens == 12


def test_groq_429_becomes_busy_and_is_not_retried() -> None:
    client = _FakeChatClient(status=429)
    provider = GroqProvider(client=client)
    with pytest.raises(ModelBusyError, match="model is busy, try again in a minute"):
        provider.complete([Message(role="user", content="q")], model="openai/gpt-oss-120b")
    assert client.calls == 1


def test_factory_binds_groq_role(tmp_path) -> None:
    yaml = tmp_path / "m.yaml"
    yaml.write_text("roles:\n  router:\n    provider: groq\n    model: openai/gpt-oss-120b\n    reasoning_effort: low\n")
    client = _FakeChatClient(text='{"refuse": true, "reason": "no"}')
    role = bind_role("router", yaml, client=client)
    out = role.complete([Message(role="user", content="profit?")])
    assert isinstance(role.provider, GroqProvider)
    assert role.spec.model == "openai/gpt-oss-120b"
    assert out.text.startswith('{"refuse"')
    assert client.captured["reasoning_effort"] == "low"


# ---- mock HTTP (the real OpenAI client, pointed at localhost, no retries) ----

class _GroqLikeHandler(BaseHTTPRequestHandler):
    server_version = "MockGroq"

    def log_message(self, fmt, *args):  # noqa: ANN001, ARG002 - do not log headers (Authorization)
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        self.server.requests.append({"path": self.path, "body": raw, "has_auth": "Authorization" in self.headers})
        if self.server.mode == "429":
            body = b'{"error":{"message":"rate limited","type":"rate_limit_exceeded"}}'
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Retry-After", "60")
            self.end_headers()
            self.wfile.write(body)
            return
        body = (
            b'{"id":"chatcmpl-test","object":"chat.completion","choices":'
            b'[{"index":0,"message":{"role":"assistant","content":"{\\"metric\\":\\"final_sales\\"}"},'
            b'"finish_reason":"stop"}],"usage":{"prompt_tokens":100,"completion_tokens":20}}'
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def groq_http():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _GroqLikeHandler)
    server.requests = []
    server.mode = "ok"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _provider(server, dummy_key: str = "test-key-not-real") -> GroqProvider:
    host, port = server.server_address
    return GroqProvider(api_key=dummy_key, base_url=f"http://127.0.0.1:{port}/openai/v1")


def test_mock_http_request_shape_is_chat_completions_json_mode(groq_http) -> None:
    provider = _provider(groq_http)
    result = provider.complete(
        [Message(role="system", content="Return JSON."), Message(role="user", content="final sales in 2017")],
        model="openai/gpt-oss-120b",
        reasoning_effort="low",
    )
    assert result.text == '{"metric":"final_sales"}'
    assert result.usage.input_tokens == 100
    assert len(groq_http.requests) == 1
    req = groq_http.requests[0]
    assert req["path"] == "/openai/v1/chat/completions"
    assert req["has_auth"] is True
    body = json.loads(req["body"])
    assert body["model"] == "openai/gpt-oss-120b"
    assert body["messages"][0]["role"] == "system"
    assert body["response_format"] == {"type": "json_object"}
    assert body["reasoning_effort"] == "low"
    assert "prompt_cache_key" not in body
    # Never persist or echo the dummy key.
    assert b"test-key-not-real" not in req["body"]


def test_mock_http_429_is_not_retried(groq_http) -> None:
    groq_http.mode = "429"
    provider = _provider(groq_http)
    with pytest.raises(ModelBusyError, match="model is busy, try again in a minute"):
        provider.complete([Message(role="user", content="q")], model="openai/gpt-oss-120b")
    assert len(groq_http.requests) == 1
