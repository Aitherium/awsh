"""Default repetition-penalty guard for local loopback ``awzeal`` ``aithercore-*`` / ``mistral3`` models.

``awzeal_serve.py`` reads ``repeat_penalty`` (default ``1.0``) and ``presence_penalty`` (default ``0.0``)
from the top-level JSON body of ``/v1/chat/completions`` (it does not consume ``frequency_penalty`` or
``repetition_penalty`` on chat completions). Under greedy or low-temperature decoding without a mild
repetition penalty, local ``mistral3`` / ``AitherCore-14B-Mixed`` checkpoints can enter degenerate loops.

This helper injects ``extra_body={"repeat_penalty": 1.08}`` ONLY when:
1. The target ``base_url`` is a local loopback ``awzeal`` endpoint (``:10000``, ``:8126``, ``:8124``, or
   an ``awzeal`` provider on loopback).
2. The target model is an ``aithercore-*`` or ``mistral3`` / ``ministral-3`` model.
3. The caller did NOT explicitly set ``repeat_penalty``, ``repetition_penalty``, ``frequency_penalty``,
   or ``presence_penalty`` (either top-level or inside ``extra_body``).
"""

from __future__ import annotations

import ipaddress
import math
import os
from typing import Any
from urllib.parse import urlparse

DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY: float = 1.08
DEFAULT_AWZEAL_TEMPERATURE: float = 0.2
# awzeal-d (:8126) runs native AWZEAL_LOOP_STEER=1; applying presence_penalty=1.0 on top of a
# 13K+ tool-rich system prompt penalizes <tool_call>, [INTENT], and tool-name tokens already
# present in the prompt and causes tool-call collapse. Keep default 0.0 (env-overridable).
DEFAULT_AWZEAL_PRESENCE_PENALTY: float = 0.0
_LOCAL_AWZEAL_PORTS: frozenset[int] = frozenset({10000, 8126, 8124})
_AWZEAL_MESH_PORTS: frozenset[int] = frozenset({10000, 8124, 8126, 8131, 8150})
_CGNAT_MESH_NET = ipaddress.ip_network("100.64.0.0/10")
_CALLER_PENALTY_KEYS: frozenset[str] = frozenset({
    "repeat_penalty",
    "repetition_penalty",
    "frequency_penalty",
    "presence_penalty",
})
_MISTRAL3_MODEL_MARKERS: tuple[str, ...] = ("mistral3", "mistral-3", "ministral-3")


def _is_loopback_host(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if not clean:
        return False
    if clean == "localhost":
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def is_local_awzeal_endpoint(base_url: str | None, *, provider: str | None = None) -> bool:
    """True when ``base_url`` points at a local loopback ``awzeal`` server (``:10000``, ``:8126``, ``:8124``)."""
    raw = str(base_url or "").strip()
    if not raw:
        return False
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return False
    if not _is_loopback_host(host):
        return False
    if port in _LOCAL_AWZEAL_PORTS:
        return True
    return "awzeal" in str(provider or "").strip().lower()


def is_aithercore_or_mistral3_model(model: str | None) -> bool:
    """True for ``aithercore-*`` and ``mistral3`` / ``ministral-3`` local model IDs."""
    raw = str(model or "").strip().lower()
    if not raw:
        return False
    if any(marker in raw for marker in _MISTRAL3_MODEL_MARKERS):
        return True
    tail = raw.rsplit("/", 1)[-1]
    candidates = [tail]
    if ":" in tail:
        candidates.append(tail.split(":", 1)[1])
    return any(
        c == "aithercore" or c.startswith(("aithercore-", "aithercore_"))
        for c in candidates
    )


def _caller_set_repetition_penalty(api_kwargs: dict[str, Any]) -> bool:
    containers: list[dict[str, Any]] = [api_kwargs]
    extra_body = api_kwargs.get("extra_body")
    if isinstance(extra_body, dict):
        containers.append(extra_body)
    return any(
        key in container and container[key] is not None
        for container in containers
        for key in _CALLER_PENALTY_KEYS
    )


def _resolve_repeat_penalty() -> float | None:
    raw = os.environ.get("AITHER_LOCAL_AITHERCORE_REPEAT_PENALTY", "").strip()
    if not raw:
        return DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY
    if raw.lower() in {"0", "off", "false", "none", "disabled"}:
        return None
    try:
        val = float(raw)
    except ValueError:
        return DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY
    if not math.isfinite(val) or val <= 0.0:
        return DEFAULT_LOCAL_AITHERCORE_REPEAT_PENALTY
    if abs(val - 1.0) <= 1e-6:
        return None
    return max(0.1, min(val, 2.0))


def _is_local_or_mesh_host(host: str) -> bool:
    clean = host.strip().lower().strip("[]")
    if not clean:
        return False
    if clean == "localhost" or clean.endswith((".local", ".lan", ".internal", ".ts.net")):
        return True
    try:
        addr = ipaddress.ip_address(clean)
        return addr.is_loopback or addr.is_private or (addr.version == 4 and addr in _CGNAT_MESH_NET)
    except ValueError:
        return False


def is_awzeal_local_or_mesh_endpoint(base_url: str | None, *, provider: str | None = None) -> bool:
    """True when ``base_url`` targets a local loopback, LAN, or RFC 6598 mesh ``awzeal-d`` / router endpoint."""
    raw = str(base_url or "").strip()
    if not raw:
        return False
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return False
    if not _is_local_or_mesh_host(host):
        return False
    if port in _AWZEAL_MESH_PORTS:
        return True
    return "awzeal" in str(provider or "").strip().lower()


def is_aitherzeal_or_apex_model(model: str | None) -> bool:
    """True for ``aitherzeal-*`` / ``aitherapex*`` / ``qwen4-35b-*`` / local Fusion models served by ``awzeal-d``."""
    raw = str(model or "").strip().lower()
    if not raw:
        return False
    tail = raw.rsplit("/", 1)[-1]
    candidates = [tail]
    if ":" in tail:
        candidates.append(tail.split(":", 1)[1])
    prefixes = (
        "aitherzeal-",
        "aitherzeal_",
        "aither-zeal-",
        "aitherapex",
        "qwen4-35b-",
        "aither-fusion",
    )
    return any(c == "aitherzeal" or c.startswith(prefixes) for c in candidates)


DEFAULT_AWZEAL_TOOL_MAX_TOKENS = 16384


def _resolve_int_env(env_name: str, default: int, *, min_val: int, max_val: int) -> int | None:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    if raw.lower() in {"off", "false", "none", "disabled", "0"}:
        return None
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(min_val, min(val, max_val))


def _resolve_float_env(env_name: str, default: float, *, min_val: float, max_val: float) -> float | None:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    if raw.lower() in {"off", "false", "none", "disabled"}:
        return None
    try:
        val = float(raw)
    except ValueError:
        return default
    if not math.isfinite(val):
        return default
    return max(min_val, min(val, max_val))


def apply_local_awzeal_repetition_guard(
    api_kwargs: dict[str, Any],
    *,
    base_url: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    unsupported_params: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Inject safe anti-loop defaults for local/mesh ``awzeal-d`` endpoints without overriding caller params.

    - Loopback ``aithercore-*`` / ``mistral3``: ``extra_body.repeat_penalty = 1.08``.
    - Local or RFC 6598 mesh ``aitherzeal-*`` / ``aitherapex*`` / local Fusion:
      ``temperature = 0.2`` and ``presence_penalty = 1.0`` when omitted by the caller
      (``awzeal-d`` otherwise defaults to greedy ``temperature=0.0, presence_penalty=0.0``,
      which can lock long tool-calling sessions into deterministic repeat attractors).
    """
    effective_model = str(model if model is not None else api_kwargs.get("model") or "")

    # 1. Loopback aithercore-* / mistral3 guard (awzeal_serve.py repeat_penalty)
    if (
        "repeat_penalty" not in unsupported_params
        and is_local_awzeal_endpoint(base_url, provider=provider)
        and is_aithercore_or_mistral3_model(effective_model)
        and not _caller_set_repetition_penalty(api_kwargs)
    ):
        penalty = _resolve_repeat_penalty()
        if penalty is not None:
            raw_eb = api_kwargs.get("extra_body")
            merged_eb = dict(raw_eb) if isinstance(raw_eb, dict) else {}
            merged_eb["repeat_penalty"] = penalty
            api_kwargs["extra_body"] = merged_eb
        return api_kwargs

    # 2. Local / mesh awzeal-d aitherzeal-* / aitherapex* anti-loop sampling defaults
    if is_awzeal_local_or_mesh_endpoint(base_url, provider=provider) and is_aitherzeal_or_apex_model(effective_model):
        if "temperature" not in unsupported_params and api_kwargs.get("temperature") is None:
            eb = api_kwargs.get("extra_body")
            if not (isinstance(eb, dict) and eb.get("temperature") is not None):
                temp = _resolve_float_env("AITHER_AWZEAL_DEFAULT_TEMPERATURE", DEFAULT_AWZEAL_TEMPERATURE, min_val=0.0, max_val=2.0)
                if temp is not None:
                    api_kwargs["temperature"] = temp
        if "presence_penalty" not in unsupported_params and not _caller_set_repetition_penalty(api_kwargs):
            pp = _resolve_float_env("AITHER_AWZEAL_DEFAULT_PRESENCE_PENALTY", DEFAULT_AWZEAL_PRESENCE_PENALTY, min_val=0.0, max_val=2.0)
            if pp is not None and pp > 0.0:
                api_kwargs["presence_penalty"] = pp
        # Prevent premature finish_reason="length" truncation mid-<tool_call> when Six Pillars
        # thinking consumes a low server default max_tokens on tool-calling turns.
        if (
            api_kwargs.get("tools")
            and "max_tokens" not in unsupported_params
            and api_kwargs.get("max_tokens") is None
            and api_kwargs.get("max_completion_tokens") is None
        ):
            tool_max = _resolve_int_env(
                "AITHER_AWZEAL_TOOL_MAX_TOKENS",
                DEFAULT_AWZEAL_TOOL_MAX_TOKENS,
                min_val=2048,
                max_val=65536,
            )
            if tool_max is not None:
                api_kwargs["max_tokens"] = tool_max

    return api_kwargs
