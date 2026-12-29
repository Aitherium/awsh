"""Per-response *served model* capture for routing proxies (#54864).

A LiteLLM-style proxy answers with the configured alias in the body's ``model`` field and puts
the deployment it really routed to in a response header (``x-litellm-model-id``, else the
upstream ``x-litellm-model-api-base``). The OpenAI SDK's parsed objects drop headers, so the
capture rides an ``httpx`` response hook on the client Aither builds for the agent; it stores
the header onto ``agent.last_served_model`` (``None`` when the response carried none, so a
value never outlives the request that produced it). Consumers: ``agent/turn_finalizer.py``
(result ``served_model`` / ``requested_model``) and the opt-in gateway footer field
``served_model`` (``gateway/runtime_footer.py``). Fail-open everywhere.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

SERVED_MODEL_HEADERS: tuple[str, ...] = (
    "x-aither-served-model",
    "x-aither-model-route",
    "x-litellm-model-id",
    "x-litellm-model-api-base",
)
_HOOK_MARK = "_aither_served_model_hook"


def served_model_from_headers(headers: Any) -> Optional[str]:
    """First non-empty served-model header, or ``None``."""
    if headers is None or not hasattr(headers, "get"):
        return None
    for name in SERVED_MODEL_HEADERS:
        value = headers.get(name)
        if value not in (None, ""):
            return str(value).strip()
    return None


def failover_info_from_headers(headers: Any) -> tuple[Optional[str], Optional[str]]:
    """Return ``(failover, failover_reason)`` from Aither gateway headers, if present."""
    if headers is None or not hasattr(headers, "get"):
        return None, None
    failover = headers.get("x-aither-failover")
    reason = headers.get("x-aither-failover-reason")
    return (
        str(failover).strip() if failover not in (None, "") else None,
        str(reason).strip() if reason not in (None, "") else None,
    )


def record_response_model(agent: Any, response_model: Optional[str]) -> None:
    """Capture the response body/chunk ``model`` when it differs from the requested model."""
    rm = str(response_model or "").strip()
    if not rm:
        return
    requested = str(getattr(agent, "model", "") or "").strip()
    if not getattr(agent, "last_served_model", None) and requested and rm != requested:
        agent.last_served_model = rm
        logger.warning(
            "Gateway model swap detected (body): requested=%s served_by=%s",
            requested,
            rm,
        )


def install_served_model_capture(agent: Any, client: Any) -> None:
    """Register the response hook on *client*'s ``httpx`` transport (idempotent per client)."""
    http_client = getattr(client, "_client", None)
    hooks = getattr(http_client, "event_hooks", None)
    if not isinstance(hooks, dict):
        return
    if any(getattr(h, _HOOK_MARK, False) for h in hooks.get("response", ())):
        return

    def _on_response(response: Any) -> None:
        try:
            if 200 <= int(getattr(response, "status_code", 0)) < 300:
                hdrs = getattr(response, "headers", None)
                served = served_model_from_headers(hdrs)
                failover, failover_reason = failover_info_from_headers(hdrs)
                agent.last_served_model = served
                agent.last_failover = failover
                agent.last_failover_reason = failover_reason
                requested = str(getattr(agent, "model", "") or "").strip()
                if failover or (served and requested and served != requested):
                    logger.warning(
                        "Gateway model swap detected: requested=%s served_by=%s failover=%s reason=%s",
                        requested or "<unknown>",
                        served or "<unknown>",
                        failover or "none",
                        failover_reason or "unspecified",
                    )
        except Exception:
            logger.debug("served-model header capture skipped", exc_info=True)

    setattr(_on_response, _HOOK_MARK, True)
    if http_client is None:
        return
    try:
        # httpx copies on assignment; rebuild the mapping instead of mutating the live list.
        http_client.event_hooks = {**hooks, "response": [*hooks.get("response", ()), _on_response]}
    except Exception:
        logger.debug("served-model hook install skipped", exc_info=True)


def result_model_fields(agent: Any) -> dict[str, Optional[str]]:
    """``requested_model`` / ``served_model`` for the turn result: the proxy header when the
    last response carried one, else Aither' own fallback route (primary → active model)."""
    served = getattr(agent, "last_served_model", None)
    requested = agent.model
    if not served and getattr(agent, "_fallback_activated", False):
        primary = str((getattr(agent, "_primary_runtime", None) or {}).get("model") or "").strip()
        if primary and primary != agent.model:
            requested, served = primary, agent.model
    out: dict[str, Optional[str]] = {"requested_model": requested, "served_model": served or None}
    failover = getattr(agent, "last_failover", None)
    if failover:
        out["failover"] = failover
        reason = getattr(agent, "last_failover_reason", None)
        if reason:
            out["failover_reason"] = reason
    return out
