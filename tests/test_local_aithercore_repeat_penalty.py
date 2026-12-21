"""Tests for the local loopback awzeal aithercore-* / mistral3 repetition-penalty guard."""

from __future__ import annotations

import pytest

from agent.auxiliary_client import _build_call_kwargs
from agent.awzeal_repetition_guard import (
    DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY,
    apply_local_awzeal_repetition_guard,
    is_aithercore_or_mistral3_model,
    is_local_awzeal_endpoint,
)
from agent.transports.chat_completions import ChatCompletionsTransport


@pytest.mark.parametrize(
    ("base_url", "provider", "expected"),
    [
        ("http://127.0.0.1:10000/v1", "custom", True),
        ("http://127.0.0.1:8126/v1", "custom", True),
        ("http://localhost:10000/v1", "", True),
        ("http://localhost:8126/v1", "", True),
        ("http://[::1]:10000/v1", "", True),
        ("http://127.0.0.1:8124/v1", "", True),
        ("http://127.0.0.1:9999/v1", "custom:local-awzeal-gpu", True),
        ("http://127.0.0.1:11434/v1", "ollama", False),
        ("http://127.0.0.1:1234/v1", "lmstudio", False),
        ("https://api.openai.com/v1", "openai", False),
        ("https://openrouter.ai/api/v1", "openrouter", False),
        ("http://100.64.0.1:10000/v1", "custom", False),
        ("", "custom", False),
    ],
)
def test_is_local_awzeal_endpoint(base_url: str, provider: str, expected: bool) -> None:
    assert is_local_awzeal_endpoint(base_url, provider=provider) is expected


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("aithercore-14b-mixed", True),
        ("aithercore-14b-spine-v2.1-mixed", True),
        ("aithercore-8b-mixed", True),
        ("aithercore-3b-mixed", True),
        ("local/aithercore-14b-mixed", True),
        ("custom:aithercore-14b-mixed", True),
        ("mistral3-14b-instruct", True),
        ("ministral-3-14b", True),
        ("aitherzeal-35b-orchestrator", False),
        ("aitherbits-4b-v3-omni", False),
        ("gpt-5.4", False),
        ("deepseek-v4.1-flash", False),
        ("", False),
    ],
)
def test_is_aithercore_or_mistral3_model(model: str, expected: bool) -> None:
    assert is_aithercore_or_mistral3_model(model) is expected


def test_chat_completions_transport_injects_repeat_penalty_for_local_aithercore() -> None:
    transport = ChatCompletionsTransport()
    kwargs = transport.build_kwargs(
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://127.0.0.1:10000/v1",
        provider_name="custom",
    )
    assert kwargs["extra_body"]["repeat_penalty"] == DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY


def test_chat_completions_transport_preserves_existing_extra_body_without_mutating_caller() -> None:
    transport = ChatCompletionsTransport()
    caller_extra = {"chat_template_kwargs": {"enable_thinking": False}}
    kwargs = transport.build_kwargs(
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://localhost:8126/v1",
        extra_body_additions=caller_extra,
    )
    assert kwargs["extra_body"]["repeat_penalty"] == 1.08
    assert kwargs["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "repeat_penalty" not in caller_extra


@pytest.mark.parametrize(
    "overrides",
    [
        {"extra_body": {"repeat_penalty": 1.15}},
        {"extra_body": {"repetition_penalty": 1.12}},
        {"frequency_penalty": 0.2},
        {"presence_penalty": 0.3},
        {"extra_body": {"frequency_penalty": 0.1}},
        {"extra_body": {"presence_penalty": 0.1}},
    ],
)
def test_chat_completions_transport_respects_caller_explicit_penalties(overrides: dict) -> None:
    transport = ChatCompletionsTransport()
    kwargs = transport.build_kwargs(
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://127.0.0.1:10000/v1",
        request_overrides=overrides,
    )
    extra_body = kwargs.get("extra_body") or {}
    if "repeat_penalty" in (overrides.get("extra_body") or {}):
        assert extra_body["repeat_penalty"] == 1.15
    else:
        assert "repeat_penalty" not in extra_body


def test_chat_completions_transport_skips_non_aithercore_and_remote_endpoints() -> None:
    transport = ChatCompletionsTransport()
    kw_zeal = transport.build_kwargs(
        model="aitherzeal-35b-orchestrator",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://127.0.0.1:10000/v1",
    )
    assert "repeat_penalty" not in (kw_zeal.get("extra_body") or {})

    kw_remote = transport.build_kwargs(
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "hello"}],
        base_url="https://api.openai.com/v1",
    )
    assert "repeat_penalty" not in (kw_remote.get("extra_body") or {})


def test_auxiliary_build_call_kwargs_injects_and_respects_caller_penalty() -> None:
    kw_default = _build_call_kwargs(
        provider="custom",
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "summarize"}],
        base_url="http://127.0.0.1:10000/v1",
    )
    assert kw_default["extra_body"]["repeat_penalty"] == 1.08

    kw_explicit = _build_call_kwargs(
        provider="custom",
        model="aithercore-14b-mixed",
        messages=[{"role": "user", "content": "summarize"}],
        base_url="http://127.0.0.1:10000/v1",
        extra_body={"presence_penalty": 0.25},
    )
    assert "repeat_penalty" not in kw_explicit["extra_body"]
    assert kw_explicit["extra_body"]["presence_penalty"] == 0.25


def test_chat_completions_transport_profile_path_injects_repeat_penalty() -> None:
    from providers import get_provider_profile

    transport = ChatCompletionsTransport()
    profile = get_provider_profile("custom")
    if profile is not None:
        kwargs = transport.build_kwargs(
            model="aithercore-14b-mixed",
            messages=[{"role": "user", "content": "hello"}],
            base_url="http://127.0.0.1:10000/v1",
            provider_profile=profile,
            provider_name="custom",
        )
        assert kwargs["extra_body"]["repeat_penalty"] == DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY


def test_env_override_and_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AITHER_LOCAL_AITHERCORE_REPEAT_PENALTY", "1.12")
    kw = apply_local_awzeal_repetition_guard(
        {"model": "aithercore-14b-mixed", "messages": []},
        base_url="http://127.0.0.1:10000/v1",
    )
    assert kw["extra_body"]["repeat_penalty"] == 1.12

    monkeypatch.setenv("AITHER_LOCAL_AITHERCORE_REPEAT_PENALTY", "off")
    kw_off = apply_local_awzeal_repetition_guard(
        {"model": "aithercore-14b-mixed", "messages": []},
        base_url="http://127.0.0.1:10000/v1",
    )
    assert "extra_body" not in kw_off


def test_mesh_and_local_aitherzeal_injects_temp_and_presence_penalty_without_mutating_caller() -> None:
    from agent.awzeal_repetition_guard import (
        DEFAULT_AWZEAL_PRESENCE_PENALTY,
        DEFAULT_AWZEAL_TEMPERATURE,
        is_aitherzeal_or_apex_model,
        is_awzeal_local_or_mesh_endpoint,
    )

    assert is_awzeal_local_or_mesh_endpoint("http://100.64.0.1:8124/v1", provider="custom") is True
    assert is_awzeal_local_or_mesh_endpoint("http://100.64.0.1:8131/v1", provider="custom") is True
    assert is_awzeal_local_or_mesh_endpoint("http://127.0.0.1:8150/v1", provider="custom") is True
    assert is_awzeal_local_or_mesh_endpoint("https://api.openai.com/v1", provider="openai") is False
    assert is_aitherzeal_or_apex_model("aitherzeal-35b-engineer") is True
    assert is_aitherzeal_or_apex_model("aitherapex-284b") is True
    assert is_aitherzeal_or_apex_model("aither-fusion-sovereign") is True
    assert is_aitherzeal_or_apex_model("gpt-5") is False

    transport = ChatCompletionsTransport()
    kw = transport.build_kwargs(
        model="aitherzeal-35b-engineer",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://100.64.0.1:8124/v1",
        provider_name="custom",
    )
    assert kw["temperature"] == DEFAULT_AWZEAL_TEMPERATURE
    assert kw["presence_penalty"] == DEFAULT_AWZEAL_PRESENCE_PENALTY
    assert "repeat_penalty" not in (kw.get("extra_body") or {})

    # Caller explicit temperature & presence_penalty are preserved untouched (both override and profile paths)
    kw_explicit = transport.build_kwargs(
        model="aitherzeal-35b-engineer",
        messages=[{"role": "user", "content": "hello"}],
        base_url="http://100.64.0.1:8124/v1",
        provider_name="custom",
        request_overrides={"temperature": 0.0, "presence_penalty": 0.4},
    )
    assert kw_explicit["temperature"] == 0.0
    assert kw_explicit["presence_penalty"] == 0.4

    from providers import get_provider_profile
    profile = get_provider_profile("custom")
    if profile is not None:
        kw_prof = transport.build_kwargs(
            model="aitherzeal-35b-engineer",
            messages=[{"role": "user", "content": "hello"}],
            base_url="http://100.64.0.1:8124/v1",
            provider_profile=profile,
            provider_name="custom",
            temperature=0.0,
        )
        assert kw_prof["temperature"] == 0.0
        assert kw_prof["presence_penalty"] == DEFAULT_AWZEAL_PRESENCE_PENALTY

