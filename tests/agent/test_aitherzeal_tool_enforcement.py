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
