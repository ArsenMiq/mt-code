"""The LiteLLM adapter against a local fake server: request shape, errors, retries."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mt_code.llm import LLM, HumanMessage, SystemMessage, build_chat, describe_llm_error

MESSAGES = [SystemMessage("be brief"), HumanMessage("hello")]


class Server:
    """Answers every POST with the next queued ``(status, body)``, repeating the last."""

    def __init__(self) -> None:
        self.replies: list[tuple[int, dict]] = []
        self.requests: list[tuple[str, dict, dict]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                headers = {k.lower(): v for k, v in self.headers.items()}
                server.requests.append((self.path, headers, body))
                status, reply = (
                    server.replies.pop(0) if len(server.replies) > 1 else server.replies[0]
                )
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.send_header("retry-after", "0")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def server(monkeypatch):
    for name in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_PROVIDER", "LLM_TIMEOUT_S"):
        for prefix in ("", "MT_CODE_"):
            monkeypatch.delenv(prefix + name, raising=False)
    for name in ("MONAT_LLM_API_KEY", "MONAT_LLM_BASE_URL", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-secret")
    fake = Server()
    yield fake
    fake.http.shutdown()
    fake.http.server_close()


def openai_reply(text: str | None = "OK", finish: str = "stop") -> dict:
    return {
        "id": "1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": text},
            }
        ],
    }


def anthropic_reply(text: str = "OK", stop: str = "end_turn") -> dict:
    return {
        "id": "1",
        "type": "message",
        "role": "assistant",
        "model": "m",
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def test_openai_compatible_request(server, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", f"{server.url}/v1/chat/completions")
    server.replies = [(200, openai_reply())]
    chat = build_chat("openai:llama3:8b")
    # Twice, each in its own event loop, as the CLI's check and command do.
    assert chat.invoke(MESSAGES).content == "OK"
    assert chat.invoke(MESSAGES).content == "OK"
    path, headers, body = server.requests[0]
    assert path == "/v1/chat/completions"
    assert body["model"] == "llama3:8b" and body["temperature"] == 0.0
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert "openai-secret" not in json.dumps(headers)


def test_anthropic_request(server, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", server.url)
    server.replies = [(200, anthropic_reply())]
    assert build_chat("anthropic:claude-test").invoke(MESSAGES).content == "OK"
    path, headers, body = server.requests[0]
    assert path == "/v1/messages"
    assert headers["x-api-key"] == "anthropic-secret"
    assert body["max_tokens"] == 16_000 and "temperature" not in body
    assert "be brief" in json.dumps(body["system"])


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (openai_reply(finish="length"), "ran out of output tokens"),
        (openai_reply(text=None, finish="content_filter"), "declined"),
        (openai_reply(text=""), "no message content"),
    ],
)
def test_unusable_replies_raise(server, reply, message):
    server.replies = [(200, reply)]
    chat = LLM("m", api_key="k", base_url=f"{server.url}/v1")
    with pytest.raises(RuntimeError, match=message):
        chat.invoke(MESSAGES)


def test_rate_limits_are_retried(server):
    server.replies = [(429, {"error": {"message": "slow down"}}), (200, openai_reply())]
    chat = LLM("m", api_key="k", base_url=f"{server.url}/v1")
    assert chat.invoke(MESSAGES).content == "OK"
    assert len(server.requests) == 2


def test_errors_are_described(server):
    server.replies = [(401, {"error": {"message": "bad key sk-abcdefgh12345678"}})]
    chat = LLM("m", api_key="k", base_url=f"{server.url}/v1", max_retries=0)
    with pytest.raises(Exception) as caught:
        chat.invoke(MESSAGES)
    category, detail = describe_llm_error(caught.value)
    assert category == "http_error" and "401" in detail
    assert "abcdefgh" not in detail


def test_unreachable_server(server):
    closed = LLM("m", api_key="k", base_url="http://127.0.0.1:9/v1", max_retries=0)
    with pytest.raises(Exception) as caught:
        asyncio.run(closed.ainvoke(MESSAGES))
    assert describe_llm_error(caught.value)[0] in {"unreachable", "http_error"}
