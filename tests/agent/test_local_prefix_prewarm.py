"""Unit tests for agent.local_prefix_prewarm (automatic startup prefix-KV warming)."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

import pytest

from agent import local_prefix_prewarm as lpp


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    lpp._reset_state_for_tests()
    monkeypatch.delenv("AITHER_LOCAL_PREFIX_PREWARM", raising=False)
    yield
    lpp._reset_state_for_tests()


def test_strict_loopback_only_gate():
    assert lpp.is_local_prewarm_url("http://127.0.0.1:8126/v1") is True
    assert lpp.is_local_prewarm_url("https://127.0.0.1:8150/v1") is True
    assert lpp.is_local_prewarm_url("http://localhost:10000/v1") is True
    assert lpp.is_local_prewarm_url("https://api.deepseek.com/v1") is False
    assert lpp.is_local_prewarm_url("https://openrouter.ai/api/v1") is False
    assert lpp.is_local_prewarm_url("") is False


def test_env_and_config_opt_out(monkeypatch):
    monkeypatch.setenv("AITHER_LOCAL_PREFIX_PREWARM", "0")
    assert lpp.is_local_prefix_prewarm_enabled({"agent": {"local_prefix_prewarm": True}}) is False
    monkeypatch.setenv("AITHER_LOCAL_PREFIX_PREWARM", "1")
    assert lpp.is_local_prefix_prewarm_enabled({"agent": {"local_prefix_prewarm": False}}) is True


def test_sync_prewarm_sends_exact_prefix_and_deduplicates():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append((self.path, dict(self.headers), body))
            resp = json.dumps({
                "id": "chatcmpl-prewarm",
                "model": body["model"],
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "."}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 12400, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 0}},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}]
        res1 = lpp.warm_local_prefix_kv_sync(
            model="aitherzeal-35b",
            base_url=f"http://127.0.0.1:{port}/v1",
            system_prompt="You are Aither.",
            tools=tools,
            force=True,
        )
        assert res1["ok"] is True
        assert res1["prompt_tokens"] == 12400
        assert len(received) == 1
        path, hdrs, body = received[0]
        assert path == "/v1/chat/completions"
        assert hdrs.get("X-Priority") == "normal"
        assert hdrs.get("X-Aither-Prewarm") == "1"
        assert body["max_tokens"] == 1
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert body["reasoning_budget"] == 0
        assert body["messages"][0] == {"role": "system", "content": "You are Aither."}
        assert body["tools"] == tools

        # Second call within TTL deduplicates without hitting server again
        _res2 = lpp.warm_local_prefix_kv_sync(
            model="aitherzeal-35b",
            base_url=f"http://127.0.0.1:{port}/v1",
            system_prompt="You are Aither.",
            tools=tools,
            ttl_s=90.0,
            force=False,
        )
        # Note: under pytest, is_local_prefix_prewarm_enabled() returns False unless env=1;
        # verify dedup explicitly with env=1 below.
        assert len(received) == 1
    finally:
        srv.shutdown()
        srv.server_close()


def test_sync_prewarm_dedup_within_ttl(monkeypatch):
    monkeypatch.setenv("AITHER_LOCAL_PREFIX_PREWARM", "1")
    calls = []

    def fake_send(**kwargs):
        calls.append(kwargs)
        return {"usage": {"prompt_tokens": 5000, "prompt_tokens_details": {"cached_tokens": 0}}}

    monkeypatch.setattr(lpp, "_send_prewarm_request", fake_send)
    r1 = lpp.warm_local_prefix_kv_sync(
        model="aitherzeal-35b", base_url="http://127.0.0.1:8126/v1", system_prompt="SYS", tools=[],
    )
    r2 = lpp.warm_local_prefix_kv_sync(
        model="aitherzeal-35b", base_url="http://127.0.0.1:8126/v1", system_prompt="SYS", tools=[],
    )
    assert r1["ok"] is True
    assert r2 == {"ok": True, "skipped": "fresh"}
    assert len(calls) == 1


def test_remote_cloud_url_never_prewarms(monkeypatch):
    monkeypatch.setenv("AITHER_LOCAL_PREFIX_PREWARM", "1")
    res = lpp.warm_local_prefix_kv_sync(
        model="deepseek-flash", base_url="https://api.deepseek.com/v1", system_prompt="SYS", tools=[],
    )
    assert res == {"ok": False, "skipped": "not_local"}


def test_cancel_in_flight_prewarm_aborts_slow_server():
    started = threading.Event()
    release = threading.Event()

    class SlowHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            started.set()
            release.wait(timeout=10.0)

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), SlowHandler)
    port = srv.server_address[1]
    st = threading.Thread(target=srv.serve_forever, daemon=True)
    st.start()
    result_box: dict = {}

    def _run():
        result_box.update(
            lpp.warm_local_prefix_kv_sync(
                model="aitherzeal-35b",
                base_url=f"http://127.0.0.1:{port}/v1",
                system_prompt="SYS-SLOW",
                tools=[],
                timeout_s=10.0,
                force=True,
            )
        )

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    try:
        assert started.wait(timeout=3.0)
        cancelled = lpp.cancel_in_flight_prewarm()
        assert cancelled >= 1
        th.join(timeout=3.0)
        assert not th.is_alive()
        assert result_box.get("ok") is False
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()
