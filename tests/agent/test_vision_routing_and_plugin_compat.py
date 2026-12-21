"""Regression tests for upstream vision routing, plugin async client compat,
Google protobuf thinking_config stripping, live CLI runtime binding, and local
single-model server validation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


# ── 1. Dual AITHER_* / HERMES_* native client sentinel compatibility ─────────


class _FakeAsyncWrapper:
    def __init__(self, sync_client):
        self._sync = sync_client


class _HermesNativeSyncClient:
    HERMES_ASYNC_CLIENT = _FakeAsyncWrapper
    HERMES_SKIP_TRANSPORT_WRAP = True
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    api_key = "fake-token"


class _AitherNativeSyncClient:
    AITHER_ASYNC_CLIENT = _FakeAsyncWrapper
    AITHER_SKIP_TRANSPORT_WRAP = True
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    api_key = "fake-token"


class _AitherSkipAsyncClient:
    AITHER_SKIP_ASYNC_WRAP = True
    AITHER_SKIP_TRANSPORT_WRAP = True
    base_url = "acp://agent"
    api_key = "acp"


@pytest.mark.parametrize(
    "client_cls",
    [_HermesNativeSyncClient, _AitherNativeSyncClient],
    ids=["hermes-plugin-sentinel", "aither-native-sentinel"],
)
def test_to_async_client_honors_both_hermes_and_aither_async_sentinels(client_cls):
    """Out-of-tree plugins (e.g. google-ai-ultra GeminiNativeClient) declaring HERMES_ASYNC_CLIENT
    and native plugins declaring AITHER_ASYNC_CLIENT must both wrap properly instead of downgrading
    to raw openai.AsyncOpenAI."""
    from agent.auxiliary_client import _maybe_wrap_anthropic, _to_async_client

    sync_client = client_cls()
    async_client, model = _to_async_client(sync_client, "gemini-4-hydrogen", is_vision=True)
    assert isinstance(async_client, _FakeAsyncWrapper)
    assert async_client._sync is sync_client
    assert model == "gemini-4-hydrogen"
    # Transport wrap must also leave both sentinel families untouched.
    assert _maybe_wrap_anthropic(sync_client, "gemini-4-hydrogen", "k", "https://api.anthropic.com") is sync_client


def test_to_async_client_honors_aither_skip_async_wrap():
    from agent.auxiliary_client import _to_async_client

    sync_client = _AitherSkipAsyncClient()
    async_client, model = _to_async_client(sync_client, "acp-model")
    assert async_client is sync_client
    assert model == "acp-model"


# ── 2. Google protobuf thinking_config 400 recognition + nested strip ────────


_GOOGLE_PROTOBUF_400 = (
    "Error code: 400 - [{'error': {'code': 400, "
    "'message': 'Invalid JSON payload received. Unknown name \"thinking_config\": Cannot find field.', "
    "'status': 'INVALID_ARGUMENT'}}]"
)


def test_google_protobuf_thinking_config_400_is_classified_as_reasoning_rejection():
    from agent.error_classifier import is_reasoning_field_rejection

    assert is_reasoning_field_rejection(_GOOGLE_PROTOBUF_400) is True


def test_without_reasoning_fields_strips_top_level_and_nested_google_thinking_config():
    from agent.auxiliary_client import _without_reasoning_fields

    # Top-level extra_body.thinking_config
    top = _without_reasoning_fields({
        "model": "gemini-4-hydrogen",
        "messages": [],
        "extra_body": {"thinking_config": {"thinkingLevel": "high"}},
    })
    assert top is not None
    assert "extra_body" not in top

    # Nested extra_body.google.thinking_config (Vertex / Gemini OpenAI-compat subpath)
    nested_only = _without_reasoning_fields({
        "model": "gemini-4-hydrogen",
        "messages": [],
        "extra_body": {"google": {"thinking_config": {"thinking_level": "high"}}},
    })
    assert nested_only is not None
    assert "extra_body" not in nested_only

    # Unrelated sibling keys survive
    mixed = _without_reasoning_fields({
        "model": "gemini-4-hydrogen",
        "messages": [],
        "extra_body": {
            "google": {"thinking_config": {"thinking_level": "high"}, "cached_content": "abc"},
            "response_format": {"type": "json_object"},
        },
    })
    assert mixed is not None
    assert mixed["extra_body"] == {
        "google": {"cached_content": "abc"},
        "response_format": {"type": "json_object"},
    }

    # Unchanged when no reasoning fields exist
    assert _without_reasoning_fields({"model": "x", "extra_body": {"response_format": {"type": "json_object"}}}) is None


# ── 3. Local awzeal-d / llama-server native vision capability probe ──────────


def test_local_awzeal_health_vision_routes_natively():
    from agent import model_metadata
    from agent.auxiliary_client import scoped_runtime_main
    from agent.image_routing import decide_image_input_mode

    model_metadata._LOCAL_VISION_PROBE_CACHE.clear()
    health_resp = MagicMock(status_code=200)
    health_resp.json.return_value = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-v2-128e",
        "mmproj": "mmproj-Qwen4-35B-A3B-Q8_0.gguf",
        "vision": True,
    }
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.get.return_value = health_resp

    with (
        patch("agent.models_dev.get_model_capabilities", return_value=None),
        patch("agent.model_metadata.detect_local_server_type", return_value="awzeal"),
        patch("httpx.Client", return_value=fake_client),
        scoped_runtime_main({
            "provider": "custom",
            "model": "aitherzeal-35b-v2-128e",
            "base_url": "http://127.0.0.1:10000/v1",
            "api_key": "local-sovereign",
        }),
    ):
        assert decide_image_input_mode("custom", "aitherzeal-35b-v2-128e", {}) == "native"


def test_local_awzeal_text_only_and_model_mismatch_stay_text():
    from agent import model_metadata
    from agent.auxiliary_client import scoped_runtime_main
    from agent.image_routing import decide_image_input_mode

    model_metadata._LOCAL_VISION_PROBE_CACHE.clear()
    health_resp = MagicMock(status_code=200)
    health_resp.json.return_value = {
        "status": "ok",
        "engine": "awzeal-core",
        "model": "aithercore-14b-mixed",
        "vision": False,
    }
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.get.return_value = health_resp

    with (
        patch("agent.models_dev.get_model_capabilities", return_value=None),
        patch("agent.model_metadata.detect_local_server_type", return_value="awzeal"),
        patch("httpx.Client", return_value=fake_client),
        scoped_runtime_main({
            "provider": "custom",
            "model": "aithercore-14b-mixed",
            "base_url": "http://127.0.0.1:10000/v1",
        }),
    ):
        assert decide_image_input_mode("custom", "aithercore-14b-mixed", {}) == "text"


# ── 4. CLI + TUI gateway bind scoped_runtime_main during image routing ───────


def test_cli_preprocess_images_binds_active_session_runtime(tmp_path: Path):
    """Switching via /model to a local vision endpoint must propagate into vision_analyze_tool's
    context-local runtime instead of falling back to config.yaml's default provider."""
    from agent.auxiliary_client import _runtime_main_value
    from aither_cli.cli_stream_mixin import CLIStreamMixin

    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    captured: dict[str, str] = {}

    async def _fake_vision(image_url: str, user_prompt: str):
        captured["provider"] = str(_runtime_main_value("provider") or "")
        captured["model"] = str(_runtime_main_value("model") or "")
        captured["base_url"] = str(_runtime_main_value("base_url") or "")
        return json.dumps({"success": True, "analysis": "looks good"})

    class _FakeCLI(CLIStreamMixin):
        provider = "custom"
        requested_provider = "Local awzeal-d (:10000)"
        model = "aitherzeal-35b-v2-128e"
        base_url = "http://127.0.0.1:10000/v1"
        api_key = "local-sovereign"
        api_mode = "chat_completions"
        agent = None

    cli = _FakeCLI()
    with patch("tools.vision_tools.vision_analyze_tool", side_effect=_fake_vision):
        out = cli._preprocess_images_with_vision("check this", [img], announce=False)

    assert "looks good" in out
    assert captured == {
        "provider": "custom",
        "model": "aitherzeal-35b-v2-128e",
        "base_url": "http://127.0.0.1:10000/v1",
    }


def test_tui_route_turn_images_binds_agent_runtime(tmp_path: Path):
    from agent.auxiliary_client import _runtime_main_value
    from tui_gateway.server import _route_turn_images

    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    seen: dict[str, str] = {}

    def _fake_decide(provider, model, cfg, requested_provider=""):
        seen["provider"] = str(_runtime_main_value("provider") or "")
        seen["model"] = str(_runtime_main_value("model") or "")
        seen["base_url"] = str(_runtime_main_value("base_url") or "")
        return "text"

    agent = SimpleNamespace(
        provider="custom",
        requested_provider="Local awzeal-d (:10000)",
        model="aitherzeal-35b-v2-128e",
        base_url="http://127.0.0.1:10000/v1",
        api_key="local-sovereign",
        api_mode="chat_completions",
    )
    with patch("agent.image_routing.decide_image_input_mode", side_effect=_fake_decide):
        _route_turn_images(agent, "hello", [str(img)])

    assert seen == {
        "provider": "custom",
        "model": "aitherzeal-35b-v2-128e",
        "base_url": "http://127.0.0.1:10000/v1",
    }


# ── 5. Local single-model awzeal/llamacpp server rejects unloaded /model ─────


def test_validate_custom_rejects_unloaded_model_on_local_awzeal_server():
    from aither_cli.models_validate import validate_requested_model

    fake_probe = {
        "models": ["aitherzeal-35b-v2-128e"],
        "probed_url": "http://127.0.0.1:10000/v1/models",
    }
    with (
        patch("aither_cli.models.probe_api_models", return_value=fake_probe),
        patch("agent.model_metadata.detect_local_server_type", return_value="awzeal"),
    ):
        # Unloaded model is rejected loudly instead of silently hitting aitherzeal-35b-v2-128e.
        res = validate_requested_model(
            "aithercore-14b-mixed",
            "custom",
            base_url="http://127.0.0.1:10000/v1",
            api_mode="chat_completions",
        )
        assert res["accepted"] is False
        assert "not loaded" in (res.get("message") or "")
        assert "aitherzeal-35b-v2-128e" in (res.get("message") or "")

        # Exact loaded model and LoRA cartridge variant on the loaded model stay accepted.
        ok = validate_requested_model(
            "aitherzeal-35b-v2-128e",
            "custom",
            base_url="http://127.0.0.1:10000/v1",
            api_mode="chat_completions",
        )
        assert ok["accepted"] is True

        lora = validate_requested_model(
            "aitherzeal-35b-v2-128e:coding",
            "custom",
            base_url="http://127.0.0.1:10000/v1",
            api_mode="chat_completions",
        )
        assert lora["accepted"] is True


def test_validate_custom_keeps_soft_accept_for_remote_proxies():
    from aither_cli.models_validate import validate_requested_model

    fake_probe = {
        "models": ["gpt-4o"],
        "probed_url": "https://proxy.example.com/v1/models",
    }
    with patch("aither_cli.models.probe_api_models", return_value=fake_probe):
        res = validate_requested_model(
            "hidden-alias-model",
            "custom",
            base_url="https://proxy.example.com/v1",
            api_mode="chat_completions",
        )
        assert res["accepted"] is True
        assert res["recognized"] is False
