"""Automatic background prefix-KV prewarmer for local inference endpoints.

When an interactive ``aither`` / ``awsh`` session opens (or switches models via
``/model``) against a local loopback server (e.g. ``awzeal-d`` on ``:8126`` or
``AitherMicroScheduler`` on ``:8150``), Turn 1 otherwise pays a 25–45s cold
prefill of the ~12K-token ``(system_prompt + tools)`` prefix *after* the user
presses Enter.

This module fires a single non-blocking, deduplicated ``max_tokens=1`` prefill
of the exact Turn-1 ``(system_prompt, tools)`` prefix on a daemon thread while
the user reads the banner or types their prompt — so Turn 1 hits ~99% prefix KV
cache and responds in seconds instead of waiting on cold prefill.

Strict guardrails:
  * **Local loopback ONLY** (``127.0.0.1``, ``localhost``, ``::1``, ``0.0.0.0``)
    — never sends requests to cloud APIs or incurs spend.
  * **Opt-out configurable** via ``agent.local_prefix_prewarm: false`` in
    ``config.yaml`` or ``AITHER_LOCAL_PREFIX_PREWARM=0``.
  * **Deduplicated** per ``(base_url, model, prefix_sha256)`` with a 90s TTL
    and in-flight tracking so repeated opens or switches never pile up.
  * **Never raises or blocks** the interactive TUI.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import threading
import time
from typing import Any, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_IN_FLIGHT: set[tuple[str, str, str]] = set()
_ACTIVE_CONNS: set[http.client.HTTPConnection] = set()
_WARMED_AT: dict[tuple[str, str, str], float] = {}
_DEFAULT_TTL_S = 90.0
_DEFAULT_TIMEOUT_S = 60.0
_FALSE_WORDS = frozenset({"0", "false", "no", "off", "disabled"})


def _reset_state_for_tests() -> None:
    cancel_in_flight_prewarm()
    with _LOCK:
        _IN_FLIGHT.clear()
        _WARMED_AT.clear()


def cancel_in_flight_prewarm() -> int:
    """Abort any in-flight background prewarm socket so a real Turn 1 gets 100% GPU immediately."""
    with _LOCK:
        conns = list(_ACTIVE_CONNS)
        _ACTIVE_CONNS.clear()
    cancelled = 0
    for conn in conns:
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(2)
                except Exception:
                    pass
                try:
                    sock.close()
                except Exception:
                    pass
            conn.close()
            cancelled += 1
        except Exception:
            pass
    if cancelled:
        logger.debug("local_prefix_prewarm: cancelled %d in-flight prewarm(s) for active Turn 1", cancelled)
    return cancelled


def is_local_prefix_prewarm_enabled(config: Optional[dict[str, Any]] = None) -> bool:
    """True when automatic local prefix-KV prewarming is allowed."""
    env_val = (os.environ.get("AITHER_LOCAL_PREFIX_PREWARM") or "").strip().lower()
    if env_val:
        return env_val not in _FALSE_WORDS
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AITHER_TEST_ISOLATION") == "1":
        return False
    cfg = config
    if cfg is None:
        try:
            from aither_cli.config import load_config_readonly
            cfg = load_config_readonly() or {}
        except Exception:
            cfg = {}
    agent_cfg = cfg.get("agent") if isinstance(cfg, dict) and isinstance(cfg.get("agent"), dict) else {}
    val = agent_cfg.get("local_prefix_prewarm", True)
    if isinstance(val, str):
        return val.strip().lower() not in _FALSE_WORDS
    return bool(val)


def is_local_prewarm_url(base_url: str) -> bool:
    """Strict loopback gate — NEVER prewarm paid/remote cloud endpoints."""
    raw = str(base_url or "").strip()
    if not raw:
        return False
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() not in ("http", "https"):
            return False
        host = (parts.hostname or "").strip().lower()
        if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            return True
        from agent.proxy_bypass import is_loopback_host
        return bool(is_loopback_host(host))
    except Exception:
        return False


def _chat_completions_url(base_url: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


def _prefix_digest(system_prompt: str, tools: list[Any]) -> str:
    h = hashlib.sha256()
    h.update(system_prompt.encode("utf-8", errors="replace"))
    h.update(b"\x00")
    if tools:
        try:
            h.update(json.dumps(tools, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except Exception:
            h.update(str(len(tools)).encode("ascii"))
    return h.hexdigest()[:16]


def build_prewarm_payload(
    *,
    model: str,
    system_prompt: str,
    tools: Optional[list[Any]] = None,
) -> dict[str, Any]:
    """Assemble the minimal ``max_tokens=1`` prefill payload matching Turn 1's exact prefix."""
    payload: dict[str, Any] = {
        "model": str(model or "").strip(),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": "."},
        ],
        "max_tokens": 1,
        "temperature": 0.0,
        "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_budget": 0,
    }
    if tools:
        payload["tools"] = tools
    return payload


def _assemble_turn1_prefix(
    *,
    model: str,
    base_url: str,
    api_key: str,
    provider: str,
    platform: str,
    enabled_toolsets: Optional[list[str]],
    disabled_toolsets: Optional[list[str]],
    ephemeral_system_prompt: Optional[str],
    session_id: Optional[str],
) -> tuple[str, list[Any]]:
    """Build the exact ``(system_prompt, tools)`` that Turn 1 will send on the wire."""
    from run_agent import AIAgent
    from agent.system_prompt import build_system_prompt
    from aither_cli.config import load_config_readonly
    from tools.toolsets import _get_platform_tools
    from agent.skill_utils import parse_config_string_list

    cfg = load_config_readonly() or {}
    agent_cfg = cfg.get("agent") if isinstance(cfg.get("agent"), dict) else {}
    eff_enabled = list(enabled_toolsets) if enabled_toolsets else sorted(_get_platform_tools(cfg, platform))
    eff_disabled = (
        list(disabled_toolsets)
        if disabled_toolsets is not None
        else (parse_config_string_list(agent_cfg.get("disabled_toolsets")) or None)
    )
    probe_agent = AIAgent(
        model=model,
        api_key=api_key or "local",
        base_url=base_url,
        provider=provider or "custom",
        quiet_mode=True,
        save_trajectories=False,
        platform=platform,
        enabled_toolsets=eff_enabled,
        disabled_toolsets=eff_disabled,
        ephemeral_system_prompt=ephemeral_system_prompt or None,
        session_id=session_id,
    )
    sys_prompt = build_system_prompt(probe_agent) or ""
    tools = list(getattr(probe_agent, "tools", None) or [])
    return sys_prompt, tools


def _send_prewarm_request(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_s: float = _DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    url = _chat_completions_url(base_url)
    parts = urlsplit(url)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {api_key or 'local'}",
        # Normal priority so real interactive Turn 1 (critical) preempts background prewarm on awzeal-d.
        "X-Priority": "normal",
        "X-Aither-Prewarm": "1",
        "User-Agent": "awsh-prewarm/1.0.0",
    }
    is_https = parts.scheme.lower() == "https"
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if is_https else 80)
    path = parts.path or "/v1/chat/completions"
    if parts.query:
        path = f"{path}?{parts.query}"
    if is_https:
        try:
            from aither_cli.aither_connect import _ssl_context_for_url
            ctx = _ssl_context_for_url(url)
        except Exception:
            import ssl
            ctx = ssl._create_unverified_context()
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(host, port, timeout=timeout_s, context=ctx)
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout_s)
    with _LOCK:
        _ACTIVE_CONNS.add(conn)
    try:
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="ignore")
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {raw[:120]}")
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {}
    finally:
        with _LOCK:
            _ACTIVE_CONNS.discard(conn)
        try:
            conn.close()
        except Exception:
            pass


def warm_local_prefix_kv_sync(
    *,
    model: str,
    base_url: str,
    api_key: str = "local",
    provider: str = "",
    platform: str = "cli",
    enabled_toolsets: Optional[list[str]] = None,
    disabled_toolsets: Optional[list[str]] = None,
    ephemeral_system_prompt: Optional[str] = None,
    session_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    tools: Optional[list[Any]] = None,
    ttl_s: float = _DEFAULT_TTL_S,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    force: bool = False,
) -> dict[str, Any]:
    """Run a bounded, deduplicated local prefix-KV prewarm synchronously (never raises)."""
    clean_model = str(model or "").strip()
    clean_url = str(base_url or "").strip()
    if not clean_model or not is_local_prewarm_url(clean_url):
        return {"ok": False, "skipped": "not_local"}
    if not force and not is_local_prefix_prewarm_enabled():
        return {"ok": False, "skipped": "disabled"}

    t0 = time.perf_counter()
    try:
        if system_prompt is None:
            sys_prompt, eff_tools = _assemble_turn1_prefix(
                model=clean_model,
                base_url=clean_url,
                api_key=api_key,
                provider=provider,
                platform=platform,
                enabled_toolsets=enabled_toolsets,
                disabled_toolsets=disabled_toolsets,
                ephemeral_system_prompt=ephemeral_system_prompt,
                session_id=session_id,
            )
        else:
            sys_prompt = system_prompt
            eff_tools = list(tools or [])
    except Exception as exc:
        logger.debug("local_prefix_prewarm: prefix assembly failed: %s", exc)
        return {"ok": False, "error": str(exc)}

    if not sys_prompt:
        return {"ok": False, "skipped": "empty_prompt"}

    key = (clean_url.rstrip("/"), clean_model, _prefix_digest(sys_prompt, eff_tools))
    now = time.monotonic()
    with _LOCK:
        if key in _IN_FLIGHT:
            return {"ok": False, "skipped": "in_flight"}
        last = _WARMED_AT.get(key)
        if not force and last is not None and (now - last) < ttl_s:
            return {"ok": True, "skipped": "fresh"}
        _IN_FLIGHT.add(key)

    try:
        payload = build_prewarm_payload(model=clean_model, system_prompt=sys_prompt, tools=eff_tools)
        resp = _send_prewarm_request(
            base_url=clean_url,
            api_key=api_key,
            payload=payload,
            timeout_s=timeout_s,
        )
        elapsed_s = time.perf_counter() - t0
        usage = resp.get("usage") if isinstance(resp, dict) else None
        prompt_tok = int((usage or {}).get("prompt_tokens") or 0)
        cached_tok = int((((usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
        with _LOCK:
            _WARMED_AT[key] = time.monotonic()
        logger.info(
            "local_prefix_prewarm: warmed model=%s url=%s in=%d cached=%d tools=%d elapsed=%.2fs",
            clean_model, clean_url, prompt_tok, cached_tok, len(eff_tools), elapsed_s,
        )
        return {
            "ok": True,
            "model": clean_model,
            "base_url": clean_url,
            "prompt_tokens": prompt_tok,
            "cached_tokens": cached_tok,
            "tools_count": len(eff_tools),
            "elapsed_s": round(elapsed_s, 3),
        }
    except Exception as exc:
        logger.debug("local_prefix_prewarm: request failed for %s at %s: %s", clean_model, clean_url, exc)
        return {"ok": False, "error": str(exc)}
    finally:
        with _LOCK:
            _IN_FLIGHT.discard(key)


def warm_local_prefix_kv_async(
    *,
    model: str,
    base_url: str,
    api_key: str = "local",
    provider: str = "",
    platform: str = "cli",
    enabled_toolsets: Optional[list[str]] = None,
    disabled_toolsets: Optional[list[str]] = None,
    ephemeral_system_prompt: Optional[str] = None,
    session_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    tools: Optional[list[Any]] = None,
    ttl_s: float = _DEFAULT_TTL_S,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    force: bool = False,
) -> Optional[threading.Thread]:
    """Start a background daemon thread to prewarm local prefix KV cache before Turn 1."""
    if not str(model or "").strip() or not is_local_prewarm_url(base_url):
        return None
    if not force and not is_local_prefix_prewarm_enabled():
        return None
    th = threading.Thread(
        target=warm_local_prefix_kv_sync,
        kwargs={
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
            "provider": provider,
            "platform": platform,
            "enabled_toolsets": enabled_toolsets,
            "disabled_toolsets": disabled_toolsets,
            "ephemeral_system_prompt": ephemeral_system_prompt,
            "session_id": session_id,
            "system_prompt": system_prompt,
            "tools": tools,
            "ttl_s": ttl_s,
            "timeout_s": timeout_s,
            "force": force,
        },
        name="local-prefix-prewarm",
        daemon=True,
    )
    th.start()
    return th
