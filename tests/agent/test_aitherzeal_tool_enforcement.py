"""Regression tests for AitherZeal / Aither Fusion tool-use enforcement and awzeal-d sampling defaults."""

from __future__ import annotations

import pytest

from agent.awzeal_repetition_guard import (
    DEFAULT_AWZEAL_PRESENCE_PENALTY,
    apply_local_awzeal_repetition_guard,
)
from agent.prompt_builder import (
    EXECUTION_GUIDANCE_MODELS,
    TOOL_USE_ENFORCEMENT_MODELS,
)
from agent.system_prompt import _model_gate


@pytest.mark.parametrize(
    "model_id",
    [
        "aitherzeal-35b",
        "aitherzeal-35b-v2",
        "aither-fusion",
        "aither-fusion-standard",
        "aither-fusion-sovereign",
        "aithercore-14b",
        "aitherapex-35b",
        "aither-orchestrator",
    ],
)
def test_aither_models_receive_tool_use_enforcement_and_execution_guidance(model_id):
    assert _model_gate("auto", model_id, TOOL_USE_ENFORCEMENT_MODELS) is True
    assert _model_gate("auto", model_id, EXECUTION_GUIDANCE_MODELS) is True


def test_aitherzeal_default_presence_penalty_is_zero_to_prevent_tool_call_collapse(monkeypatch):
    monkeypatch.delenv("AITHER_AWZEAL_DEFAULT_PRESENCE_PENALTY", raising=False)
    assert DEFAULT_AWZEAL_PRESENCE_PENALTY == 0.0
    kwargs = {"model": "aitherzeal-35b", "messages": [{"role": "user", "content": "hi"}], "tools": [{"type": "function"}]}
    out = apply_local_awzeal_repetition_guard(
        kwargs,
        base_url="http://127.0.0.1:8126/v1",
        model="aitherzeal-35b",
        provider="custom:local-awzeal-8126",
    )
    assert "presence_penalty" not in out
    assert out["temperature"] == 0.2
    assert out["max_tokens"] == 16384


def test_aitherzeal_presence_penalty_still_env_overridable(monkeypatch):
    monkeypatch.setenv("AITHER_AWZEAL_DEFAULT_PRESENCE_PENALTY", "0.4")
    kwargs = {"model": "aitherzeal-35b", "messages": [{"role": "user", "content": "hi"}]}
    out = apply_local_awzeal_repetition_guard(
        kwargs,
        base_url="http://127.0.0.1:8126/v1",
        model="aitherzeal-35b",
        provider="custom:local-awzeal-8126",
    )
    assert out["presence_penalty"] == 0.4


def test_memory_char_limits_scale_with_detected_context_window():
    from tools.memory_tool import resolve_memory_char_limits, scale_memory_char_limits_for_context

    assert scale_memory_char_limits_for_context(None) == (2200, 1375)
    assert scale_memory_char_limits_for_context(16_384) == (2200, 1375)
    assert scale_memory_char_limits_for_context(32_768) == (2200, 1375)
    assert scale_memory_char_limits_for_context(128_000) == (8000, 3000)
    assert scale_memory_char_limits_for_context(262_144) == (16000, 5000)
    assert scale_memory_char_limits_for_context(1_048_576) == (24000, 8000)

    # "auto" (new-user default) scales cleanly from detected context_length
    cfg_auto = {"memory": {"memory_char_limit": "auto", "user_char_limit": "auto"}}
    assert resolve_memory_char_limits(cfg_auto, context_length=1_048_576) == (24000, 8000)
    assert resolve_memory_char_limits(cfg_auto, context_length=16_384) == (2200, 1375)

    # Explicit user numeric pins always override auto-scaling
    cfg_pinned = {"memory": {"memory_char_limit": 5000, "user_char_limit": "auto"}}
    assert resolve_memory_char_limits(cfg_pinned, context_length=1_048_576) == (5000, 8000)

    # Falls back to config model.context_length when context_length arg is omitted
    cfg_model_ctx = {"model": {"context_length": 1_048_576}, "memory": {"memory_char_limit": "auto"}}
    assert resolve_memory_char_limits(cfg_model_ctx) == (24000, 8000)


def test_intent_ack_continuation_auto_enables_for_aitherzeal_and_fusion():
    from types import SimpleNamespace
    from agent.agent_runtime_helpers import intent_ack_continuation_mode

    for model_id in ("aitherzeal-35b", "aither-fusion-standard", "aithercore-14b"):
        ag = SimpleNamespace(_intent_ack_continuation="auto", api_mode="chat_completions", model=model_id)
        assert intent_ack_continuation_mode(ag) == "all"

    other = SimpleNamespace(_intent_ack_continuation="auto", api_mode="chat_completions", model="gpt-5.4")
    assert intent_ack_continuation_mode(other) == "off"

