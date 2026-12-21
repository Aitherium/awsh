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
_LOCAL_AWZEAL_PORTS: frozenset[int] = frozenset({10000, 8126, 8124})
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


def apply_local_awzeal_repetition_guard(
    api_kwargs: dict[str, Any],
    *,
    base_url: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    unsupported_params: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Inject default ``extra_body.repeat_penalty`` for local loopback ``awzeal`` ``aithercore-*`` calls.

    Never mutates a caller-provided ``extra_body`` dict in place and never overrides any
    caller-supplied ``repeat_penalty`` / ``repetition_penalty`` / ``frequency_penalty`` / ``presence_penalty``.
    """
    if "repeat_penalty" in unsupported_params:
        return api_kwargs
    if not is_local_awzeal_endpoint(base_url, provider=provider):
        return api_kwargs
    effective_model = model if model is not None else api_kwargs.get("model")
    if not is_aithercore_or_mistral3_model(str(effective_model or "")):
        return api_kwargs
    if _caller_set_repetition_penalty(api_kwargs):
        return api_kwargs
    penalty = _resolve_repeat_penalty()
    if penalty is None:
        return api_kwargs
    raw_eb = api_kwargs.get("extra_body")
    merged_eb = dict(raw_eb) if isinstance(raw_eb, dict) else {}
    merged_eb["repeat_penalty"] = penalty
    api_kwargs["extra_body"] = merged_eb
    return api_kwargs
