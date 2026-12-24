"""Unit tests for live prefill progress: SSE `: aither-prefill` parsing, `/v1/prefill/status` polling,
direct awzeal-d `/health` (`n_prompt`) fallback, ETA & bar formatting, and bottom context bar updates.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from agent import chat_completion_helpers as h
from agent import chat_completion_local
from agent import chat_completion_wait_notice as wn
from aither_cli.cli_stream_mixin import _extract_live_prefill_tokens_from_status


class _StubServer:
    def __init__(self, handler_fn):
        self.requests: list[str] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parent.requests.append(self.path)
                status, body = handler_fn(self.path)
                raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._srv.server_port
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def health_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/health"

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


# ---------------------------------------------------------------------------
# 1. SSE `: aither-prefill {...}` comment parsing & progress bar formatting
# ---------------------------------------------------------------------------


class TestSsePrefillCommentParsingAndFormatting:
    def test_parses_valid_sse_comment_line_and_formats_bar_with_backend_and_eta(self):
        line = (
            ': aither-prefill {"pos":124320,"n_prompt":296000,"pct":42.0,'
            '"tps":465.0,"eta_s":370.0,"backend":"awzeal-5090","slot":5}'
        )
        parsed = wn.parse_aither_prefill_sse_line(line)
        assert parsed is not None
        assert parsed["done"] == 124320.0
        assert parsed["total"] == 296000.0
        assert parsed["pct"] == 42.0
        assert parsed["tps"] == 465.0
        assert parsed["eta_s"] == 370.0
        assert parsed["backend"] == "awzeal-5090"

        formatted = wn.format_aither_progress(parsed)
        assert formatted == "prefilling 124K/296K (42%) [████░░░░░░] · 465 tok/s · ~6m10s left (awzeal-5090)"
        assert _extract_live_prefill_tokens_from_status(f"⏳ {formatted}") == (296000, True)

    def test_parses_bytes_and_compact_colon_spacing(self):
        raw = b':aither-prefill {"pos":42000,"n_prompt":296000,"tps":465.0,"backend":"awzeal-5090"}\n'
        parsed = wn.parse_aither_prefill_sse_line(raw)
        assert parsed is not None
        assert parsed["pct"] == pytest.approx(42000 / 296000 * 100.0, abs=0.05)
        formatted = wn.format_aither_progress(parsed)
        assert formatted is not None
        assert "prefilling 42.0K/296K (14%) [█░░░░░░░░░]" in formatted
        assert "465 tok/s" in formatted
        assert "~9m06s left" in formatted
        assert "(awzeal-5090)" in formatted

    def test_zero_division_safety_and_edge_cases(self):
        # n_prompt == 0 and tps == 0 must never raise ZeroDivisionError
        z = wn.parse_aither_prefill_sse_line(': aither-prefill {"pos":0,"n_prompt":0,"tps":0,"backend":"awzeal-5090"}')
        assert z is not None
        assert wn.format_aither_progress(z) is None

        # pos == 0 with non-zero n_prompt and tps == 0 omits tok/s & ETA cleanly
        cold0 = wn.parse_aither_prefill_sse_line(': aither-prefill {"pos":0,"n_prompt":304429,"tps":0,"backend":"awzeal-5090"}')
        assert cold0 is not None
        assert wn.format_aither_progress(cold0) == "prefilling 0/304K (0%) [░░░░░░░░░░] (awzeal-5090)"
        assert _extract_live_prefill_tokens_from_status(f"⏳ {wn.format_aither_progress(cold0)}") == (304000, True)

        # Queued-only payload
        queued = wn.parse_aither_prefill_sse_line(': aither-prefill {"pos":0,"n_prompt":0,"queued_total":2,"backend":"awzeal-spark"}')
        assert queued is not None
        assert wn.format_aither_progress(queued) == "queued (2 ahead) (awzeal-spark)"

    @pytest.mark.parametrize(
        "bad_line",
        [
            "",
            "data: {}",
            ": keep-alive",
            ": aither-prefill not-json",
            ": aither-prefill []",
            ": aither-prefill {}",
            None,
        ],
    )
    def test_ignores_non_prefill_and_malformed_lines(self, bad_line):
        assert wn.parse_aither_prefill_sse_line(bad_line) is None


# ---------------------------------------------------------------------------
# 2. Real `awzeal-d` `/health` (`n_prompt` + `last_prefill_tps`) & Router `/v1/prefill/status`
# ---------------------------------------------------------------------------


class TestRouterPrefillStatusAndDirectAwzealFallback:
    def test_formats_real_awzeal_d_scheduler_prefilling_with_n_prompt(self):
        health = {
            "active_slots": 5,
            "engine": "awzeal-qwen4-v2",
            "scheduler": {
                "last_prefill_tps": 465.0,
                "queued_total": 0,
                "prefilling": [
                    {"n_prompt": 304429, "pos": 25472, "priority": 3, "slot": 4},
                    {"n_prompt": 14359, "pos": 5888, "priority": 0, "slot": 1},
                ],
            },
        }
        # Without est_tokens: prefers highest priority (priority=0)
        msg_prio = wn.format_local_health_prefill(health, backend="awzeal-5090")
        assert msg_prio is not None
        assert "prefilling 5.9K/14.4K (41%)" in msg_prio
        assert "(awzeal-5090)" in msg_prio

        # With est_tokens=300000: matches the 304K slot!
        msg_300k = wn.format_local_health_prefill(health, est_tokens=300000, backend="awzeal-5090")
        assert msg_300k is not None
        assert "prefilling 25.5K/304K (8%) [█░░░░░░░░░] · 465 tok/s · ~10m00s left (awzeal-5090)" == msg_300k

    def test_router_health_triggers_v1_prefill_status_poll(self):
        def _handler(path: str):
            if path == "/health":
                return 200, {"status": "healthy", "service": "AitherMicroScheduler", "uptime_sec": 42.0}
            if path.startswith("/v1/prefill/status"):
                return 200, {
                    "status": "prefilling",
                    "active_prefills": 1,
                    "queued_total": 0,
                    "primary": {
                        "pos": 101120,
                        "n_prompt": 140562,
                        "pct": 71.9,
                        "prefill_tps": 164.8,
                        "eta_s": 239.3,
                        "backend": "awzeal-spark",
                        "queued_total": 2,
                    },
                    "prefilling": [
                        {
                            "pos": 101120,
                            "n_prompt": 140562,
                            "pct": 71.9,
                            "prefill_tps": 164.8,
                            "eta_s": 239.3,
                            "backend": "awzeal-spark",
                            "queued_total": 2,
                        }
                    ],
                }
            return 404, {}

        srv = _StubServer(_handler)
        try:
            formatted, prog = wn.probe_local_prefill_progress(srv.base_url, est_tokens=140000)
            assert formatted == "prefilling 101K/141K (72%) [███████░░░] · 165 tok/s · ~3m59s left (awzeal-spark)"
            assert prog is not None
            assert prog["total"] == 140562.0
            assert prog["backend"] == "awzeal-spark"
            assert "/v1/prefill/status?est_tokens=140000" in srv.requests
        finally:
            srv.close()

    def test_router_falls_back_to_direct_awzeal_health_when_prefill_status_404s(self):
        router = _StubServer(
            lambda path: (
                (200, {"status": "healthy", "service": "AitherMicroScheduler"})
                if path == "/health"
                else (404, {})
            )
        )
        awzeal = _StubServer(
            lambda path: (
                (
                    200,
                    {
                        "active_slots": 1,
                        "scheduler": {
                            "last_prefill_tps": 465.0,
                            "queued_total": 0,
                            "prefilling": [{"n_prompt": 296000, "pos": 124320, "priority": 0, "slot": 5}],
                        },
                    },
                )
                if path == "/health"
                else (404, {})
            )
        )
        try:
            formatted, prog = wn.probe_local_prefill_progress(
                router.base_url,
                est_tokens=296000,
                fallback_health_urls=[("awzeal-5090", awzeal.health_url)],
            )
            assert formatted == "prefilling 124K/296K (42%) [████░░░░░░] · 465 tok/s · ~6m09s left (awzeal-5090)"
            assert prog is not None
            assert prog["total"] == 296000.0
            assert awzeal.requests == ["/health"]
        finally:
            router.close()
            awzeal.close()


# ---------------------------------------------------------------------------
# 3. Live OpenAI SDK SSE decoder hook & stream monitor integration
# ---------------------------------------------------------------------------


class TestStreamingSseCommentHookAndMonitor:
    def test_openai_sse_decoder_hook_intercepts_prefill_comment_and_preserves_data_events(self, monkeypatch):
        from openai._streaming import SSEDecoder

        now = [2000.0]
        monkeypatch.setattr(h.time, "time", lambda: now[0])

        notices: list[str] = []
        touches: list[str] = []
        agent = SimpleNamespace(
            base_url="https://127.0.0.1:8150/v1",
            provider="aither-router",
            model="aither-fusion-balanced",
            api_mode="chat_completions",
            _emit_wait_notice=notices.append,
            _touch_activity=touches.append,
        )
        call = h._StreamingCall(agent, {"model": "aither-fusion-balanced"}, on_first_delta=None)
        call._mon = SimpleNamespace(
            last_heartbeat=2000.0,
            last_load_poll=0.0,
            last_health_poll=0.0,
            load_notice_shown=False,
            load_notice_misses=0,
            health_notice_active=False,
            wait_notice_started_ts=2060.0,
            wait_notice=wn.WaitNoticeState(),
        )

        decoder = SSEDecoder()
        fake_stream = SimpleNamespace(_decoder=decoder, response=None)
        call._attach_sse_prefill_decoder_hook(fake_stream)

        now[0] = 2015.0
        wire = [
            b': aither-prefill {"pos":124320,"n_prompt":296000,"pct":42.0,"tps":465.0,"eta_s":370.0,"backend":"awzeal-5090"}\n\n',
            b'data: {"id":"c1","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"Hi"}}]}\n\n',
        ]
        events = list(decoder.iter_bytes(iter(wire)))
        assert len(events) == 1
        assert '"content":"Hi"' in events[0].data
        assert call.last_chunk_time["t"] == 2015.0
        assert agent._live_prefill_prompt_tokens == 296000
        assert agent._live_prefill_prompt_exact is True
        assert notices[-1] == "⏳ prefilling 124K/296K (42%) [████░░░░░░] · 465 tok/s · ~6m10s left (awzeal-5090)"

    def test_stream_monitor_updates_context_bar_tokens_from_router_poll(self, monkeypatch):
        srv = _StubServer(
            lambda path: (
                (200, {"status": "healthy", "service": "AitherMicroScheduler"})
                if path == "/health"
                else (
                    200,
                    {
                        "status": "prefilling",
                        "active_prefills": 1,
                        "queued_total": 0,
                        "prefilling": [
                            {
                                "pos": 42000,
                                "n_prompt": 296000,
                                "pct": 14.2,
                                "prefill_tps": 465.0,
                                "eta_s": 546.2,
                                "backend": "awzeal-5090",
                            }
                        ],
                    },
                )
                if path.startswith("/v1/prefill/status")
                else (404, {})
            )
        )
        try:
            call = h._StreamingCall.__new__(h._StreamingCall)
            notices: list[str] = []
            touches: list[str] = []
            call.agent = SimpleNamespace(
                base_url=srv.base_url,
                provider="custom",
                _live_prefill_prompt_tokens=290000,
                _live_prefill_prompt_exact=False,
                _emit_wait_notice=notices.append,
                _touch_activity=touches.append,
            )
            call.api_kwargs = {"model": "aither-fusion-balanced"}
            call.last_chunk_time = {"t": 1000.0}
            call.clients = SimpleNamespace(diag={"first_chunk_at": None})
            call.prompt_progress = {"progress": None, "t": 0.0}
            call.aither_progress = {"progress": None, "t": 0.0}
            call._mon = SimpleNamespace(
                last_heartbeat=1000.0,
                last_load_poll=0.0,
                last_health_poll=0.0,
                load_notice_shown=False,
                load_notice_misses=0,
                health_notice_active=False,
                wait_notice_started_ts=None,
                wait_notice=wn.WaitNoticeState(),
            )
            monkeypatch.setattr(chat_completion_local, "_managed_local_load_notice", lambda *a: None)

            assert call._poll_local_load_notice(1002.1) is True
            assert notices[-1] == "⏳ prefilling 42.0K/296K (14%) [█░░░░░░░░░] · 465 tok/s · ~9m06s left (awzeal-5090)"
            assert call.agent._live_prefill_prompt_tokens == 296000
            assert call.agent._live_prefill_prompt_exact is True
        finally:
            srv.close()
