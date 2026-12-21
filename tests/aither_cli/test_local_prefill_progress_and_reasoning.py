"""Tests for live SSE prefill progress, loopback /health fallback, and local reasoning auto-tune."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent import chat_completion_helpers as h
from agent import chat_completion_local
from agent import chat_completion_wait_notice as wn
from aither_cli.model_switch import (
    LOCAL_AUTOTUNE_REASONING_NOTE,
    ModelSwitchResult,
    is_local_reasoning_autotune_target,
    resolve_local_auto_tuned_reasoning,
)


class _StubHealthServer:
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

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def _delta(**fields):
    base = dict(role=None, content=None, tool_calls=None, reasoning_content=None, reasoning=None, refusal=None)
    base.update(fields)
    return SimpleNamespace(**base)


def _aither_progress_chunk(progress: dict, *, style: str = "model_extra", delta_fields: dict | None = None, finish_reason=None):
    if style == "dict":
        return {
            "id": "chatcmpl-prog",
            "object": "chat.completion.chunk",
            "model": "aitherzeal-35b-v2-128e",
            "choices": [{"index": 0, "delta": dict(delta_fields or {}), "finish_reason": finish_reason}],
            "aither_progress": progress,
        }
    choice = SimpleNamespace(index=0, delta=_delta(**(delta_fields or {})), finish_reason=finish_reason)
    if style == "attr":
        return SimpleNamespace(
            id="chatcmpl-prog",
            model="aitherzeal-35b-v2-128e",
            choices=[choice],
            usage=None,
            aither_progress=progress,
        )
    return SimpleNamespace(
        id="chatcmpl-prog",
        model="aitherzeal-35b-v2-128e",
        choices=[choice],
        usage=None,
        model_extra={"aither_progress": progress},
    )


def _text_chunk(content: str, finish_reason=None):
    choice = SimpleNamespace(index=0, delta=_delta(role="assistant", content=content), finish_reason=finish_reason)
    return SimpleNamespace(
        id="chatcmpl-txt",
        model="aitherzeal-35b-v2-128e",
        choices=[choice],
        usage=None,
        model_extra={},
    )


# ---------------------------------------------------------------------------
# 1. SSE `aither_progress` parsing & formatting
# ---------------------------------------------------------------------------


class TestAitherProgressParsingAndFormatting:
    def test_extracts_from_raw_dict(self):
        payload = {"phase": "prefill", "done": 8192, "total": 14000, "pct": 58.5, "tps": 320.0, "pkv_hit": 0}
        chunk = _aither_progress_chunk(payload, style="dict")
        assert wn.extract_aither_progress(chunk) == payload

    def test_extracts_from_model_extra_object(self):
        payload = {"phase": "prefill", "done": 4096, "total": 14000, "pct": 29.3, "tps": 285.0, "pkv_hit": 0}
        chunk = _aither_progress_chunk(payload, style="model_extra")
        assert wn.extract_aither_progress(chunk) == payload

    def test_extracts_from_direct_attribute_and_real_openai_chunk(self):
        payload = {"phase": "prefill", "done": 6000, "total": 12000, "pct": 50.0, "tps": 310.0, "pkv_hit": 2000}
        assert wn.extract_aither_progress(_aither_progress_chunk(payload, style="attr")) == payload

        from openai.types.chat import ChatCompletionChunk

        sdk_chunk = ChatCompletionChunk.model_validate(
            {
                "id": "chatcmpl-sdk",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": "aitherzeal-35b-v2-128e",
                "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                "aither_progress": payload,
            }
        )
        assert wn.extract_aither_progress(sdk_chunk) == payload

    def test_extracts_with_empty_choices(self):
        payload = {"phase": "prefill", "done": 2048, "total": 8192, "pct": 25.0, "tps": 250.0, "pkv_hit": 0}
        chunk = {"id": "c1", "choices": [], "aither_progress": payload}
        assert wn.extract_aither_progress(chunk) == payload

    @pytest.mark.parametrize(
        "delta_fields,finish_reason",
        [
            ({"content": "Hi"}, None),
            ({"reasoning_content": "thinking..."}, None),
            ({"tool_calls": [{"index": 0}]}, None),
            ({}, "stop"),
        ],
    )
    def test_ignores_chunks_with_real_output_or_finish(self, delta_fields, finish_reason):
        payload = {"phase": "prefill", "done": 14000, "total": 14000, "pct": 100.0, "tps": 320.0, "pkv_hit": 0}
        chunk = _aither_progress_chunk(payload, style="model_extra", delta_fields=delta_fields, finish_reason=finish_reason)
        assert wn.extract_aither_progress(chunk) is None

    def test_formats_cold_prefill(self):
        msg = wn.format_aither_progress(
            {"phase": "prefill", "done": 4200, "total": 14800, "pct": 28.4, "tps": 180.0, "pkv_hit": 0}
        )
        assert msg == "prefilling 4.2K/14.8K (28%) [███░░░░░░░] · 180 tok/s · ~59s left"

    def test_formats_cached_prefix_prefill(self):
        msg = wn.format_aither_progress(
            {"phase": "prefill", "done": 14200, "total": 14800, "pct": 95.9, "tps": 180.0, "pkv_hit": 14000}
        )
        assert msg == "cached 14.0K · prefilling 14.2K/14.8K (96%) [██████████] · 180 tok/s · ~3s left"

    def test_formats_without_pct_or_with_zero_tps_or_done_complete(self):
        msg = wn.format_aither_progress({"phase": "prefill", "done": 7000, "total": 14000, "tps": 0.0, "pkv_hit": 0})
        assert msg == "prefilling 7.0K/14.0K (50%) [█████░░░░░]"
        # NVMe-warm frame with tps=0 cleanly omits tok/s and ETA.
        warm = wn.format_aither_progress(
            {"phase": "prefill", "done": 8640, "total": 8695, "pct": 99.4, "tps": 0.0, "pkv_hit": 8640}
        )
        assert warm == "cached 8.6K · prefilling 8.6K/8.7K (99%) [██████████]"
        # Completed prefill (done >= total) omits ETA while keeping tok/s.
        complete = wn.format_aither_progress(
            {"phase": "prefill", "done": 14000, "total": 14000, "pct": 100.0, "tps": 320.0, "pkv_hit": 0}
        )
        assert complete == "prefilling 14.0K/14.0K (100%) [██████████] · 320 tok/s"
        assert wn.format_aither_progress({}) is None
        assert wn.format_aither_progress("not-a-dict") is None

    def test_formats_stream_dispatch_notice(self):
        assert (
            wn.format_stream_dispatch_notice(
                "aitherzeal-35b-v2-128e", 14200, base_url="http://127.0.0.1:10000/v1"
            )
            == "⚙ sending ~14.2K tok → aitherzeal-35b-v2-128e (local :10000)"
        )
        assert (
            wn.format_stream_dispatch_notice(
                "gemini-4-hydrogen", 512, base_url="https://generativelanguage.googleapis.com/v1beta/openai"
            )
            == "⚙ sending ~512 tok → gemini-4-hydrogen (generativelanguage.googleapis.com)"
        )


# ---------------------------------------------------------------------------
# 2. Stream loop silence-timer reset & live progress emission
# ---------------------------------------------------------------------------


class TestStreamLoopAitherProgress:
    def test_aither_progress_resets_silence_timer_emits_status_and_clears_on_first_token(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(h.time, "time", lambda: now[0])

        notices: list[str] = []
        touches: list[str] = []
        agent = SimpleNamespace(
            base_url="http://127.0.0.1:10000/v1",
            provider="custom:local-awzeal-d-(:10000)",
            model="aitherzeal-35b-v2-128e",
            api_mode="chat_completions",
            _emit_wait_notice=notices.append,
            _touch_activity=touches.append,
        )
        call = h._StreamingCall(agent, {"model": "aitherzeal-35b-v2-128e"}, on_first_delta=None)
        call._mon = SimpleNamespace(
            last_heartbeat=1000.0,
            last_load_poll=0.0,
            last_health_poll=0.0,
            load_notice_shown=False,
            load_notice_misses=0,
            health_notice_active=False,
            wait_notice_started_ts=1060.0,
            wait_notice=wn.WaitNoticeState(),
        )
        diag = {"chunks": 0, "first_chunk_at": None, "bytes": 0}

        # Advance 45s and receive a cold prefill progress chunk -> timer resets, no first_chunk_at!
        now[0] = 1045.0
        cold_chunk = _aither_progress_chunk(
            {"phase": "prefill", "done": 8192, "total": 14000, "pct": 58.5, "tps": 320.0, "pkv_hit": 0},
            style="model_extra",
        )
        assert call._take_chunk(diag, cold_chunk, llamacpp=False) is True
        assert call.last_chunk_time["t"] == 1045.0
        assert diag["first_chunk_at"] is None
        assert diag["chunks"] == 0
        assert call._mon.wait_notice_started_ts is None
        assert notices[-1] == "⚙ prefilling 8.2K/14.0K (58%) [██████░░░░] · 320 tok/s · ~18s left"
        assert agent._live_prefill_prompt_tokens == 14000
        assert agent._live_prefill_prompt_exact is True

        # Advance another 30s (75s wall time total!) and receive a cached-prefix progress chunk.
        now[0] = 1075.0
        cached_chunk = _aither_progress_chunk(
            {"phase": "prefill", "done": 12000, "total": 14000, "pct": 85.7, "tps": 340.0, "pkv_hit": 4096},
            style="dict",
        )
        assert call._take_chunk(diag, cached_chunk, llamacpp=False) is True
        assert call.last_chunk_time["t"] == 1075.0
        assert notices[-1] == "⚙ cached 4.1K · prefilling 12.0K/14.0K (86%) [█████████░] · 340 tok/s · ~6s left"

        # Silence is only 5s at t=1080 -> heartbeat does NOT emit false "60s waiting" warning!
        now[0] = 1080.0
        call._stream_stale_timeout = 180.0
        call.clients = SimpleNamespace(diag=diag)
        call._heartbeat(int(now[0] - call.last_chunk_time["t"]))
        assert not any("waiting for the first stream chunk" in n for n in notices)

        # First real content token arrives -> clears prefill notice and records first_chunk_at.
        now[0] = 1082.0
        assert call._take_chunk(diag, _text_chunk("Hello"), llamacpp=False) is False
        assert diag["first_chunk_at"] == 1082.0
        assert diag["chunks"] == 1
        assert notices[-1] == ""

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_end_to_end_streaming_api_call_skips_aither_progress_and_streams_text(self, _close, mock_create):
        from run_agent import AIAgent

        chunks = [
            _aither_progress_chunk(
                {"phase": "prefill", "done": 4096, "total": 14000, "pct": 29.3, "tps": 300.0, "pkv_hit": 0},
                style="model_extra",
            ),
            _aither_progress_chunk(
                {"phase": "prefill", "done": 10000, "total": 14000, "pct": 71.4, "tps": 325.0, "pkv_hit": 4000},
                style="model_extra",
            ),
            _text_chunk("Done"),
            _text_chunk("!", finish_reason="stop"),
        ]
        client = MagicMock()
        client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = client

        agent = AIAgent(
            api_key="no-key-required",
            base_url="http://127.0.0.1:10000/v1",
            provider="custom",
            model="aitherzeal-35b-v2-128e",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        deltas: list[str] = []
        spinner_updates: list[str] = []
        agent.stream_delta_callback = deltas.append
        agent.thinking_callback = spinner_updates.append

        resp = agent._interruptible_streaming_api_call(
            {"model": "aitherzeal-35b-v2-128e", "messages": [{"role": "user", "content": "hi"}]}
        )

        assert resp.choices[0].message.content == "Done!"
        assert "".join(deltas) == "Done!"
        # Immediate dispatch status emitted before first chunk arrives
        assert any(s.startswith("⚙ sending ") and "aitherzeal-35b-v2-128e (local :10000)" in s for s in spinner_updates)
        assert any("prefilling 4.1K/14.0K (29%) [███░░░░░░░] · 300 tok/s · ~33s left" in s for s in spinner_updates)
        assert any("cached 4.0K · prefilling 10.0K/14.0K (71%) [███████░░░] · 325 tok/s · ~12s left" in s for s in spinner_updates)
        assert spinner_updates[-1] == ""
        assert agent._live_prefill_prompt_tokens == 14000
        assert agent._live_prefill_prompt_exact is True


# ---------------------------------------------------------------------------
# 3. Loopback `/health` fallback probe (and strict non-loopback isolation)
# ---------------------------------------------------------------------------


class TestLoopbackHealthFallbackProbe:
    def test_loopback_health_kv_pages_fallback_in_wait_notice_text(self):
        srv = _StubHealthServer(
            lambda path: (
                (200, {"status": "ok", "active_slots": 1, "kv_pages_used": 512})
                if path == "/health"
                else (404, {})
            )
        )
        try:
            text = wn.wait_notice_text(
                "aitherzeal-35b-v2-128e",
                12.0,
                "first_chunk",
                base_url=srv.base_url,
            )
            assert srv.requests == ["/health"]
            assert "prefilling ~32.8K tok (GPU active)" in text
            assert "waiting for the first stream chunk" not in text

            # Below 1.5s threshold: does NOT probe /health.
            srv.requests.clear()
            early = wn.wait_notice_text(
                "aitherzeal-35b-v2-128e",
                1.0,
                "first_chunk",
                base_url=srv.base_url,
            )
            assert srv.requests == []
            assert "1s waiting for the first stream chunk" in early
        finally:
            srv.close()

    def test_loopback_health_prefill_progress_dict_and_list(self):
        payload = {"status": "ok", "prefill_progress": {"phase": "prefill", "done": 8192, "total": 14000, "pct": 58.5, "tps": 320.0, "pkv_hit": 0}}
        srv = _StubHealthServer(lambda path: (200, payload) if path == "/health" else (404, {}))
        try:
            status = wn.probe_local_prefill_status(f"http://localhost:{srv.port}/v1")
            assert status == "prefilling 8.2K/14.0K (58%) [██████░░░░] · 320 tok/s · ~18s left"
        finally:
            srv.close()

        assert (
            wn.format_local_health_prefill(
                {
                    "prefill_progress": [
                        {"done": 6000, "total": 12000, "pct": 50.0, "tps": 280.0, "pkv_hit": 2000},
                    ]
                }
            )
            == "cached 2.0K · prefilling 6.0K/12.0K (50%) [█████░░░░░] · 280 tok/s · ~21s left"
        )
        assert wn.format_local_health_prefill({"active_slots": 0, "kv_pages_used": 205}) is None

    def test_loopback_health_bonsai_c_cpu_server_status(self):
        health = {
            "status": "ok",
            "engine": "awzeal-bonsai-c",
            "model": "aithercore-14b-mixed",
            "threads": 6,
            "n_ctx": 131072,
            "compute": {"slots_active": 1},
        }
        assert wn.format_local_health_prefill(health) == "prefilling on cpu (6t · aithercore-14b-mixed · 128K ctx)"
        # Idle CPU server (slots_active == 0) returns None.
        assert wn.format_local_health_prefill({**health, "compute": {"slots_active": 0}}) is None

    def test_loopback_health_bonsai_c_cuda_gpu_server_status(self):
        health = {
            "status": "ok",
            "ok": True,
            "engine": "awzeal-bonsai-c",
            "model": "aithercore-14b-mixed",
            "threads": 6,
            "n_ctx": 106496,
            "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cuda"},
            "compute": {
                "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
                "nvml_available": True,
                "slots_active": 1,
                "slots_total": 1,
            },
        }
        rendered = wn.format_local_health_prefill(health)
        assert rendered == "prefilling on GPU (RTX 5070 · aithercore-14b-mixed · 104K ctx)"
        assert "cpu" not in rendered.lower()
        assert "6t" not in rendered

    def test_stream_monitor_polls_loopback_health_after_1_5s_silence(self, monkeypatch):
        assert wn.LOCAL_HEALTH_PROBE_MIN_WAIT_SECS == 1.5
        assert wn.LOCAL_HEALTH_PROBE_INTERVAL_SECS == 1.0
        srv = _StubHealthServer(
            lambda path: (
                (200, {"status": "ok", "active_slots": 1, "kv_pages_used": 250})
                if path == "/health"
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
                _emit_wait_notice=notices.append,
                _touch_activity=touches.append,
            )
            call.api_kwargs = {"model": "aitherzeal-35b-v2-128e"}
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

            # At 1.0s: too early for loopback /health fallback
            assert call._poll_local_load_notice(1001.0) is False
            assert notices == []

            # At 1.6s: probes /health immediately and shows live GPU prefill status!
            assert call._poll_local_load_notice(1001.6) is True
            assert notices == ["⚙ prefilling ~16.0K tok (GPU active)"]
            assert srv.requests == ["/health"]

            # At 2.7s (1.1s later): polls again on the 1.0s interval.
            assert call._poll_local_load_notice(1002.7) is True
            assert len(srv.requests) == 2
        finally:
            srv.close()

    @pytest.mark.parametrize(
        "remote_url",
        [
            "https://api.openai.com/v1",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "https://fusion.a30.services/v1",
            "http://100.64.0.1:10000/v1",
            "http://192.168.1.50:10000/v1",
            "",
        ],
    )
    def test_remote_urls_are_never_probed(self, monkeypatch, remote_url):
        called = []

        def _forbid_network(*args, **kwargs):
            called.append((args, kwargs))
            raise AssertionError(f"Must NEVER probe non-loopback URL: {remote_url}")

        monkeypatch.setattr(wn.urllib.request, "build_opener", _forbid_network)
        assert wn.is_loopback_base_url(remote_url) is False
        assert wn.probe_local_prefill_status(remote_url) is None
        text = wn.wait_notice_text("gemini-4-hydrogen", 60.0, "first_chunk", base_url=remote_url)
        assert "60s waiting for the first stream chunk" in text
        assert called == []

    def test_loopback_probe_fails_soft_on_error_and_bad_json(self):
        srv = _StubHealthServer(lambda _path: (200, b"{not valid json"))
        try:
            assert wn.probe_local_prefill_status(srv.base_url) is None
        finally:
            srv.close()
        # Closed port fails soft cleanly.
        assert wn.probe_local_prefill_status(srv.base_url, timeout=0.1) is None


# ---------------------------------------------------------------------------
# 4. Auto-tune local reasoning effort on `/model` switch
# ---------------------------------------------------------------------------


class TestLocalReasoningAutoTune:
    @pytest.mark.parametrize(
        "model,base_url,provider,expected",
        [
            ("aitherzeal-35b-v2-128e", "http://127.0.0.1:10000/v1", "custom:local-awzeal-d-(:10000)", True),
            ("aitherzeal-35b-v2-128e  [loaded · 256K tq2 · vision]", "", "custom", True),
            ("aitherbits-4b-v3-omni", "", "custom", True),
            ("aithercore-14b-mixed", "", "custom", True),
            ("qwen3.5:35b", "http://localhost:11434/v1", "ollama", True),
            ("custom-local-model", "http://127.0.0.1:8080/v1", "custom", True),
            ("gemini-4-hydrogen", "https://generativelanguage.googleapis.com/v1beta/openai", "google-ai-ultra", False),
            ("claude-opus-4-7", "https://api.anthropic.com", "anthropic", False),
            ("gpt-5", "https://api.openai.com/v1", "openai", False),
            ("deepseek-reasoner", "https://api.deepseek.com/v1", "deepseek", False),
        ],
    )
    def test_target_detection(self, model, base_url, provider, expected):
        assert is_local_reasoning_autotune_target(model, base_url=base_url, provider=provider) is expected

    @pytest.mark.parametrize("high_level", ["high", "xhigh", "ultra", "max"])
    def test_steps_down_high_levels_for_local_targets(self, high_level):
        assert (
            resolve_local_auto_tuned_reasoning(
                model="aitherzeal-35b-v2-128e",
                base_url="http://127.0.0.1:10000/v1",
                provider="custom:local-awzeal-d-(:10000)",
                explicit_reasoning="",
                current_reasoning_config={"enabled": True, "effort": high_level},
                post_switch_reasoning_config={"enabled": True, "effort": high_level},
            )
            == "low"
        )

    @pytest.mark.parametrize("already_fast", ["minimal", "low", "medium"])
    def test_does_not_override_already_fast_or_disabled_levels(self, already_fast):
        assert (
            resolve_local_auto_tuned_reasoning(
                model="aitherzeal-35b-v2-128e",
                base_url="http://127.0.0.1:10000/v1",
                explicit_reasoning="",
                post_switch_reasoning_config={"enabled": True, "effort": already_fast},
            )
            is None
        )
        assert (
            resolve_local_auto_tuned_reasoning(
                model="aitherzeal-35b-v2-128e",
                base_url="http://127.0.0.1:10000/v1",
                explicit_reasoning="",
                current_reasoning_config={"enabled": True, "effort": "ultra"},
                post_switch_reasoning_config={"enabled": False},
            )
            is None
        )

    def test_respects_explicit_reasoning_flag_and_preserves_cloud_ultra(self):
        assert (
            resolve_local_auto_tuned_reasoning(
                model="aitherzeal-35b-v2-128e",
                base_url="http://127.0.0.1:10000/v1",
                explicit_reasoning="high",
                post_switch_reasoning_config={"enabled": True, "effort": "ultra"},
            )
            is None
        )
        assert (
            resolve_local_auto_tuned_reasoning(
                model="gemini-4-hydrogen",
                base_url="https://generativelanguage.googleapis.com/v1beta/openai",
                provider="google-ai-ultra",
                explicit_reasoning="",
                post_switch_reasoning_config={"enabled": True, "effort": "ultra"},
            )
            is None
        )

    def test_cli_commit_model_switch_auto_tunes_local_without_touching_global_config(self, monkeypatch):
        import cli as cli_mod
        from aither_cli.cli_model_switch_mixin import _commit_model_switch

        printed: list[str] = []
        saved_keys: list[tuple[str, str]] = []
        fake_cfg = {"agent": {"reasoning_effort": "ultra"}}

        monkeypatch.setattr(cli_mod, "CLI_CONFIG", fake_cfg)
        monkeypatch.setattr(cli_mod, "_cprint", lambda msg="", **_kw: printed.append(str(msg)))
        monkeypatch.setattr(cli_mod, "save_config_value", lambda k, v: saved_keys.append((k, v)) or True)
        monkeypatch.setattr("aither_cli.model_switch.persist_model_selection", lambda _r: None)
        monkeypatch.setattr("aither_cli.observability.shared_metrics_events.record_model_switch", lambda **_kw: None)
        monkeypatch.setattr(cli_mod.AitherCLI, "_persist_model_switch_to_session", lambda *_a, **_kw: None)

        pinned: list[dict] = []

        class _FakeAgent:
            def __init__(self):
                self.reasoning_config = {"enabled": True, "effort": "ultra"}
                self.session_id = "sess-1"

            def pin_reasoning(self, cfg):
                self.reasoning_config = cfg
                pinned.append(cfg)
                return True

        class _FakeCLI:
            def __init__(self):
                self.model = "gemini-4-hydrogen"
                self.provider = "google-ai-ultra"
                self.base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
                self.api_key = "k"
                self.reasoning_config = {"enabled": True, "effort": "ultra"}
                self._reasoning_user_set = False
                self.agent = _FakeAgent()

            def _stage_and_swap_model(self, res, _old_model):
                self.model = res.new_model
                self.provider = res.target_provider
                self.base_url = res.base_url
                # Simulates _resolve_cli_reasoning inheriting global ultra
                self.reasoning_config = {"enabled": True, "effort": "ultra"}
                self.agent.reasoning_config = {"enabled": True, "effort": "ultra"}
                return True

        local_res = ModelSwitchResult(
            success=True,
            new_model="aitherzeal-35b-v2-128e",
            target_provider="custom:local-awzeal-d-(:10000)",
            provider_label="Local awzeal-d (:10000)",
            base_url="http://127.0.0.1:10000/v1",
            api_key="no-key-required",
            api_mode="chat_completions",
            context_length=262144,
            kv_quant="tq2",
        )

        # 1. Switch to local model with no --reasoning (even with persist_global=True!):
        #    session steps down to low; global config stays ultra!
        fake_cli = _FakeCLI()
        _commit_model_switch(fake_cli, local_res, persist_global=True, reasoning_effort="")
        assert fake_cli.reasoning_config == {"enabled": True, "effort": "low"}
        assert fake_cli.agent.reasoning_config == {"enabled": True, "effort": "low"}
        assert pinned[-1] == {"enabled": True, "effort": "low"}
        assert fake_cfg["agent"]["reasoning_effort"] == "ultra"
        assert saved_keys == []
        assert any(LOCAL_AUTOTUNE_REASONING_NOTE in line for line in printed)

        # 2. Explicit `--reasoning high` overrides freely (no auto-tune message).
        printed.clear()
        fake_cli2 = _FakeCLI()
        _commit_model_switch(fake_cli2, local_res, persist_global=False, reasoning_effort="high")
        assert fake_cli2.reasoning_config == {"enabled": True, "effort": "high"}
        assert fake_cli2.agent.reasoning_config == {"enabled": True, "effort": "high"}
        assert not any("auto-tuned for fast local turns" in line for line in printed)
        assert any("Reasoning effort: high" in line for line in printed)

        # 3. Cloud model switch (`gemini-4-hydrogen`) keeps `ultra` untouched.
        printed.clear()
        cloud_res = ModelSwitchResult(
            success=True,
            new_model="gemini-4-hydrogen",
            target_provider="google-ai-ultra",
            provider_label="Google AI Ultra",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key="k",
            api_mode="chat_completions",
        )
        fake_cli3 = _FakeCLI()
        _commit_model_switch(fake_cli3, cloud_res, persist_global=False, reasoning_effort="")
        assert fake_cli3.reasoning_config == {"enabled": True, "effort": "ultra"}
        assert fake_cli3.agent.reasoning_config == {"enabled": True, "effort": "ultra"}
        assert not any("auto-tuned" in line for line in printed)

        # 4. Explicit /reasoning medium|high override works freely after local auto-tune.
        from aither_cli.cli_model_switch_mixin import _apply_reasoning_after_switch

        _apply_reasoning_after_switch(fake_cli, "high", persist_global=False)
        assert fake_cli.reasoning_config == {"enabled": True, "effort": "high"}
        assert fake_cli.agent.reasoning_config == {"enabled": True, "effort": "high"}
        assert fake_cfg["agent"]["reasoning_effort"] == "ultra"

        # 5. Session-pinned /reasoning ultra (even when global config is medium) auto-tunes down on local switch.
        printed.clear()
        fake_cfg["agent"]["reasoning_effort"] = "medium"
        fake_cli4 = _FakeCLI()
        fake_cli4._reasoning_user_set = True
        fake_cli4.reasoning_config = {"enabled": True, "effort": "ultra"}
        fake_cli4.agent.reasoning_config = {"enabled": True, "effort": "ultra"}

        def _swap_with_medium_global(res, _old):
            fake_cli4.model = res.new_model
            fake_cli4.provider = res.target_provider
            fake_cli4.base_url = res.base_url
            fake_cli4.reasoning_config = {"enabled": True, "effort": "medium"}
            fake_cli4.agent.reasoning_config = {"enabled": True, "effort": "medium"}
            return True

        fake_cli4._stage_and_swap_model = _swap_with_medium_global
        _commit_model_switch(fake_cli4, local_res, persist_global=False, reasoning_effort="")
        assert fake_cli4.reasoning_config == {"enabled": True, "effort": "low"}
        assert fake_cli4.agent.reasoning_config == {"enabled": True, "effort": "low"}
        assert fake_cfg["agent"]["reasoning_effort"] == "medium"
        assert any(LOCAL_AUTOTUNE_REASONING_NOTE in line for line in printed)

    def test_tui_gateway_apply_model_switch_auto_tunes_local_and_respects_explicit_override(self, monkeypatch):
        from tui_gateway import server

        class _Agent:
            def __init__(self, effort="ultra"):
                self.model = "gemini-4-hydrogen"
                self.provider = "google-ai-ultra"
                self.base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
                self.api_key = "k"
                self.api_mode = "chat_completions"
                self.reasoning_config = {"enabled": True, "effort": effort}

            def switch_model(self, **_kw):
                self.reasoning_config = {"enabled": True, "effort": "ultra"}

        local_result = SimpleNamespace(
            success=True,
            new_model="aitherzeal-35b-v2-128e",
            target_provider="custom:local-awzeal-d-(:10000)",
            base_url="http://127.0.0.1:10000/v1",
            api_key="no-key-required",
            api_mode="chat_completions",
            warning_message="",
            model_info=None,
            error_message="",
            runtime_capabilities=None,
        )
        monkeypatch.setattr("aither_cli.model_switch.switch_model", lambda **_kw: local_result)
        monkeypatch.setattr("aither_cli.model_switch.persist_model_selection", lambda _r: None)
        monkeypatch.setattr("aither_cli.model_cost_guard.expensive_model_warning", lambda *a, **k: None)
        for name in (
            "_restart_slash_worker",
            "_persist_live_session_runtime",
            "_persist_live_session_system_prompt",
            "_append_model_switch_marker",
            "_emit_session_info",
        ):
            monkeypatch.setattr(server, name, lambda *a, **k: None)
        written: dict[str, str] = {}
        monkeypatch.setattr(server, "_write_config_key", lambda k, v: written.__setitem__(k, v))

        # Auto-tune on local switch without --reasoning: steps session down to low, never writes global config!
        agent = _Agent("ultra")
        session: dict = {"agent": agent}
        out = server._apply_model_switch("sid", session, "aitherzeal-35b-v2-128e --session")
        assert agent.reasoning_config == {"enabled": True, "effort": "low"}
        assert session["create_reasoning_override"] == {"enabled": True, "effort": "low"}
        assert "agent.reasoning_effort" not in written
        assert LOCAL_AUTOTUNE_REASONING_NOTE in out["warning"]

        # Explicit --reasoning high overrides freely.
        agent2 = _Agent("ultra")
        session2: dict = {"agent": agent2}
        out2 = server._apply_model_switch("sid", session2, "aitherzeal-35b-v2-128e --reasoning high --session")
        assert agent2.reasoning_config == {"enabled": True, "effort": "high"}
        assert session2["create_reasoning_override"] == {"enabled": True, "effort": "high"}
        assert "auto-tuned" not in out2["warning"]


# ---------------------------------------------------------------------------
# 5. Live Turn 1 status bar context visibility (replaces `ctx --` during prefill)
# ---------------------------------------------------------------------------


class TestStatusBarLivePrefillContext:
    def test_status_bar_shows_live_turn1_estimated_and_exact_prefill_tokens(self):
        from datetime import datetime, timedelta
        from cli import AitherCLI
        from aither_cli.cli_stream_mixin import _extract_live_prefill_tokens_from_status

        cli_obj = AitherCLI.__new__(AitherCLI)
        cli_obj.model = "aitherzeal-35b-v2-128e"
        cli_obj.session_start = datetime.now() - timedelta(seconds=12)
        cli_obj.conversation_history = [{"role": "user", "content": "hi"}]
        cli_obj.agent = SimpleNamespace(
            model="aitherzeal-35b-v2-128e",
            provider="custom",
            base_url="http://127.0.0.1:10000/v1",
            session_input_tokens=0,
            session_output_tokens=0,
            session_cache_read_tokens=0,
            session_cache_write_tokens=0,
            session_prompt_tokens=0,
            session_completion_tokens=0,
            session_total_tokens=0,
            session_api_calls=0,
            get_rate_limit_state=lambda: None,
            _live_prefill_prompt_tokens=14200,
            _live_prefill_prompt_exact=False,
            context_compressor=SimpleNamespace(
                last_prompt_tokens=0,
                context_length=1_048_576,
                compression_count=0,
            ),
        )

        # Turn 1 dispatch estimate -> shows ~14.2K/1M (never 0/1M or ctx --)
        bar_est = cli_obj._build_status_bar_text(width=120)
        assert "~14.2K/1M" in bar_est
        assert "ctx --" not in bar_est

        # Exact aither_progress.total arrives -> removes tilde -> 14.2K/1M
        cli_obj.agent._live_prefill_prompt_exact = True
        bar_exact = cli_obj._build_status_bar_text(width=120)
        assert "14.2K/1M" in bar_exact
        assert "~14.2K/1M" not in bar_exact

        # Even without context_length (previously rendered `ctx --`), shows live prompt tokens!
        cli_obj.agent.context_compressor = None
        bar_no_ctxlen = cli_obj._build_status_bar_text(width=120)
        assert "14.2K" in bar_no_ctxlen
        assert "ctx --" not in bar_no_ctxlen

        # GatewayAgent-side spinner parser extracts exact & estimated prompt counts too.
        assert _extract_live_prefill_tokens_from_status(
            "⚙ prefilling 4.2K/14.8K (28%) [███░░░░░░░] · 180 tok/s · ~59s left"
        ) == (14800, True)
        assert _extract_live_prefill_tokens_from_status(
            "⚙ sending ~14.2K tok → aitherzeal-35b-v2-128e (local :10000)"
        ) == (14200, False)
        assert _extract_live_prefill_tokens_from_status("plain thinking") is None
