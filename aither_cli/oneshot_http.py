"""Fast zero-daemon direct-HTTP `/v1/chat/completions` path for one-shot CLI runs."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from aither_cli.aither_connect import (
    _is_internal_tls_host,
    _ssl_context_for_url,
    expand_env_secret_ref,
    is_copilot_fusion_route,
    read_aither_auth_json,
    read_aither_config_json,
    resolve_copilot_fusion_fallback,
)
from aither_cli.local_discovery import is_placeholder_local_key

_AWSH_USER_AGENT = "AitherOS-awsh/1.0"
_PUBLIC_AITHERIUM_INFERENCE_URL = "https://mcp.aitherium.com/v1"
_NON_CHAT_COMPLETIONS_PROVIDERS = frozenset({
    "anthropic",
    "openai-codex",
    "bedrock",
    "moa",
    "vertex",
    "azure-foundry",
})


class OneshotDirectError(RuntimeError):
    """Error raised when direct-HTTP one-shot resolution or execution fails."""

    def __init__(self, message: str, *, exit_code: int = 2) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _is_unattended_oneshot(args: Any) -> bool:
    return isinstance(getattr(args, "oneshot", None), str)


def _stdio_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except Exception:
        return False


def _extract_oneshot_prompt(args: Any, *, include_q_alias: bool = True) -> str:
    oneshot_val = getattr(args, "oneshot", None)
    if isinstance(oneshot_val, str):
        return oneshot_val
    val = getattr(args, "query", None) or (getattr(args, "q", None) if include_q_alias else None) or getattr(args, "prompt", None) or ""
    return str(val)


def _is_synthetic_cli_stub() -> bool:
    cli_mod = sys.modules.get("cli")
    return cli_mod is not None and getattr(cli_mod, "__file__", None) is None


def _has_configured_user_profile(args: Any) -> bool:
    try:
        from aither_cli.gateway_chat import bypass_launch
        if bypass_launch(args):
            return False
        from aither_cli.config import load_config
        loaded = load_config()
        user_cfg = loaded if isinstance(loaded, dict) else {}
    except Exception:
        user_cfg = {}
    return _has_configured_profile_or_env(user_cfg)


def _has_explicit_cli_route(args: Any) -> bool:
    if (getattr(args, "base_url", None) or "").strip():
        return True
    if (getattr(args, "api_key", None) or "").strip():
        return True
    prov = (getattr(args, "provider", None) or "").strip().lower()
    return bool(prov and prov != "auto")


def _ready_gateway_exists() -> bool:
    """Fast-check whether a local gateway daemon is already ``ready`` (<1ms when absent)."""
    try:
        from aither_cli.gateway_runtime import discover_gateway_endpoint, gateway_profile_home
        from hermes_constants import get_hermes_home

        home = gateway_profile_home(get_hermes_home())
        if not ((home / "gateway.sock").exists() or (home / "gateway.pid").exists()):
            return False
        return discover_gateway_endpoint(home, timeout=0.25).state == "ready"
    except Exception:
        return False


def should_use_direct_http_oneshot(args: Any) -> bool:
    """Return True when this finite one-shot invocation should bypass gateway boot."""
    oneshot_val = getattr(args, "oneshot", None)
    oneshot_exit = bool(getattr(args, "oneshot_exit", False))
    explicit_route = _has_explicit_cli_route(args)
    prompt_text = _extract_oneshot_prompt(args, include_q_alias=explicit_route or oneshot_exit)
    has_prompt = bool(prompt_text.strip())
    explicit_oneshot = (isinstance(oneshot_val, str) and bool(oneshot_val.strip())) or oneshot_exit
    implicit_oneshot = has_prompt and (bool(getattr(args, "quiet", False)) or not _stdio_is_tty())
    if not explicit_oneshot:
        if not implicit_oneshot:
            return False
        if not explicit_route:
            if _is_synthetic_cli_stub() or _has_configured_user_profile(args):
                return False

    if getattr(args, "output_format", "text") == "stream-json":
        return False
    for flag in (
        "tui",
        "tui_native",
        "resume",
        "continue_last",
        "image",
        "worktree",
        "w",
        "checkpoints",
        "pass_session_id",
        "toolsets",
        "skills",
    ):
        if getattr(args, flag, None):
            return False

    if os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return False
    if os.environ.get("HERMES_KANBAN_GOAL_MODE", "").strip() == "1":
        return False
    if os.environ.get("HERMES_TUI_GATEWAY_URL", "").strip():
        return False
    if os.environ.get("AWSH_ONESHOT_FORCE_GATEWAY", "").strip() == "1":
        return False

    if not _has_explicit_cli_route(args) and _ready_gateway_exists():
        return False
    return True


def _chat_completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/chat/completions"):
        return cleaned
    if path in ("", "/"):
        return f"{cleaned}/v1/chat/completions"
    return f"{cleaned}/chat/completions"


def _models_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    path = (parsed.path or "").rstrip("/")
    if path in ("", "/"):
        return f"{cleaned}/v1/models"
    return f"{cleaned}/models"


def _should_omit_auth_header(api_key: str, url: str) -> bool:
    key = (api_key or "").strip()
    if not key:
        return True
    if key.lower().startswith("env:") or (key.startswith("${") and key.endswith("}")):
        return True
    if key.lower() in {"no-key-required", "aither-local", "not-needed", "lm-studio", "ollama"}:
        return True
    host = urllib.parse.urlparse(url).hostname
    return is_placeholder_local_key(key, host)


def _probe_models(base_url: str, api_key: str = "", timeout: float = 1.5) -> tuple[bool, list[str]]:
    url = _models_url(base_url)
    headers = {
        "User-Agent": _AWSH_USER_AGENT,
        "Accept": "application/json",
    }
    parsed = urllib.parse.urlparse(url)
    if _is_internal_tls_host(parsed.hostname):
        headers["X-Priority"] = "critical"
        headers["X-Caller-Priority"] = "0"
    if not _should_omit_auth_header(api_key, url):
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    ctx = _ssl_context_for_url(url)
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if not (200 <= resp.status < 300):
                return False, []
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return False, []

    raw_items = payload.get("data") if isinstance(payload, dict) else []
    preferred: list[str] = []
    fallback: list[str] = []
    if isinstance(raw_items, list):
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid or item.get("accessible") is False:
                continue
            am = item.get("aither")
            if isinstance(am, dict) and (am.get("available") is False or am.get("parked") or am.get("alias_of")):
                continue
            fallback.append(mid)
            if mid.lower() != "default":
                preferred.append(mid)
    return True, (preferred or fallback)


def _extract_cfg_model(cfg: dict[str, Any]) -> str:
    model_cfg = cfg.get("model")
    if isinstance(model_cfg, str):
        return model_cfg.strip()
    if isinstance(model_cfg, dict):
        val = model_cfg.get("default")
        if isinstance(val, str):
            return val.strip()
        if isinstance(val, dict):
            return str(val.get("default") or "").strip()
    return ""


def _has_configured_profile_or_env(cfg: dict[str, Any]) -> bool:
    model_cfg = cfg.get("model")
    if isinstance(model_cfg, dict):
        prov = str(model_cfg.get("provider") or "").strip().lower()
        base = str(model_cfg.get("base_url") or "").strip()
        if base or (prov and prov != "auto"):
            return True
    for env_var in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENROUTER_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_TOKEN",
        "DEEPSEEK_API_KEY",
        "XAI_API_KEY",
    ):
        if os.environ.get(env_var, "").strip():
            return True
    return False


def _default_model_for_url(base_url: str, api_key: str, *, explicit_model: str = "") -> str:
    if explicit_model:
        return explicit_model
    is_local = _is_internal_tls_host(urllib.parse.urlparse(base_url).hostname)
    ok, models = _probe_models(base_url, api_key=api_key, timeout=1.5 if is_local else 2.5)
    if ok and models:
        return models[0]
    host = (urllib.parse.urlparse(base_url).hostname or "").lower()
    if host == "aitherium.com" or host.endswith(".aitherium.com") or host.endswith(".a30.services"):
        return "aitherbits-4b-v2"
    return "default"


def resolve_oneshot_http_target(args: Any) -> dict[str, Any] | None:
    """Resolve direct-HTTP endpoint/model/auth without mutating ``config.yaml``."""
    from aither_cli.gateway_chat import bypass_launch
    from aither_cli.runtime_provider import _host_gated_env_key_candidates, resolve_runtime_with_fallback

    is_bypass = bypass_launch(args)
    user_cfg: dict[str, Any] = {}
    if not is_bypass:
        try:
            from aither_cli.config import load_config
            loaded = load_config()
            if isinstance(loaded, dict):
                user_cfg = loaded
        except Exception:
            user_cfg = {}

    explicit_base_url = (getattr(args, "base_url", None) or "").strip()
    explicit_api_key = (getattr(args, "api_key", None) or "").strip()
    explicit_provider = (getattr(args, "provider", None) or "").strip()
    explicit_model = (getattr(args, "model", None) or "").strip()
    stream_pref = bool(
        isinstance(user_cfg.get("streaming"), dict) and user_cfg["streaming"].get("enabled")
    )

    # 1. Explicit --base-url always wins.
    if explicit_base_url:
        prov_low = explicit_provider.lower()
        if prov_low and prov_low not in ("auto", "custom"):
            if prov_low in _NON_CHAT_COMPLETIONS_PROVIDERS:
                return None
            try:
                rt, _ = resolve_runtime_with_fallback(
                    user_cfg,
                    requested=explicit_provider,
                    target_model=explicit_model or None,
                    explicit_base_url=explicit_base_url,
                    explicit_api_key=explicit_api_key or None,
                )
                if rt.get("api_mode") and rt.get("api_mode") != "chat_completions":
                    return None
            except Exception:
                pass
        api_key = expand_env_secret_ref(explicit_api_key)
        if not api_key:
            cands = _host_gated_env_key_candidates(explicit_base_url, ollama=False)
            api_key = next((str(c).strip() for c in cands if str(c or "").strip()), "")
        model = _default_model_for_url(explicit_base_url, api_key, explicit_model=explicit_model)
        return {
            "provider": explicit_provider or "custom",
            "base_url": explicit_base_url,
            "chat_url": _chat_completions_url(explicit_base_url),
            "api_key": api_key,
            "model": model,
            "extra_headers": {},
            "extra_body": {},
            "stream": stream_pref,
        }

    # 2. Explicit --provider / --api-key or configured profile/env.
    prov_low = explicit_provider.lower()
    if prov_low in _NON_CHAT_COMPLETIONS_PROVIDERS:
        return None
    has_explicit_prov = bool(prov_low and prov_low != "auto")
    if not is_bypass and (has_explicit_prov or explicit_api_key or _has_configured_profile_or_env(user_cfg)):
        try:
            rt, fb_entry = resolve_runtime_with_fallback(
                user_cfg,
                requested=explicit_provider or None,
                target_model=explicit_model or None,
                explicit_api_key=explicit_api_key or None,
            )
            if callable(rt.get("api_key")):
                return None
            api_mode = str(rt.get("api_mode") or "chat_completions").strip()
            if api_mode != "chat_completions":
                return None
            rt_base = str(rt.get("base_url") or "").strip()
            rt_key = expand_env_secret_ref(explicit_api_key or str(rt.get("api_key") or "").strip())
            rt_prov = str(rt.get("provider") or explicit_provider or "custom").strip()
            # Do not treat a bare key-less OpenRouter fallback as configured unless explicitly requested.
            if (
                rt_base
                and not (rt_prov == "openrouter" and not rt_key and not has_explicit_prov)
            ):
                model = (
                    explicit_model
                    or str((fb_entry or {}).get("model") or "").strip()
                    or str(rt.get("model") or "").strip()
                    or _extract_cfg_model(user_cfg)
                )
                if not model:
                    model = _default_model_for_url(rt_base, rt_key)
                return {
                    "provider": rt_prov,
                    "base_url": rt_base,
                    "chat_url": _chat_completions_url(rt_base),
                    "api_key": rt_key,
                    "model": model,
                    "extra_headers": dict(rt.get("extra_headers") or {}),
                    "extra_body": dict(rt.get("extra_body") or {}),
                    "stream": stream_pref,
                }
        except Exception as exc:
            if has_explicit_prov:
                raise OneshotDirectError(str(exc), exit_code=2 if _is_unattended_oneshot(args) else 1) from exc

    if is_bypass and explicit_model:
        # --safe-mode / --ignore-user-config without --base-url or --provider falls through to gateway
        return None

    # 3. Zero-touch fallback (strictly in-memory; never writes config.yaml).
    in_test_isolation = (
        os.environ.get("HERMES_TEST_ISOLATION") == "1"
        or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )

    if not in_test_isolation:
        try:
            from aither_cli.local_discovery import discover_live_local_endpoints
            discovered = discover_live_local_endpoints(include_mesh=False)
            for ep in discovered:
                if ep.models:
                    return {
                        "provider": ep.slug,
                        "base_url": ep.base_url,
                        "chat_url": _chat_completions_url(ep.base_url),
                        "api_key": explicit_api_key,
                        "model": explicit_model or ep.models[0],
                        "extra_headers": {},
                        "extra_body": {},
                        "stream": stream_pref,
                    }
        except Exception:
            pass

    cfg_json = read_aither_config_json()
    auth_json = read_aither_auth_json()
    token = (
        explicit_api_key
        or str(auth_json.get("token") or "").strip()
        or str(cfg_json.get("api_key") or "").strip()
    )

    candidates: list[str] = []
    for key in ("inference_url", "local_inference_url"):
        val = str(cfg_json.get(key) or "").strip()
        if val and val not in candidates:
            candidates.append(val)
    failovers = cfg_json.get("failover_inference_urls")
    if isinstance(failovers, list):
        for item in failovers:
            val = str(item or "").strip()
            if val and val not in candidates:
                candidates.append(val)
    gw_url = str(cfg_json.get("gateway_inference_url") or "").strip()
    if gw_url and gw_url not in candidates:
        candidates.append(gw_url)
    env_gw = os.environ.get("AITHERIUM_GATEWAY_URL", "").strip()
    if env_gw and env_gw not in candidates:
        candidates.append(env_gw)
    offline = (os.environ.get("AITHER_OFFLINE") or "").strip().lower() in ("1", "true", "yes", "on")
    if not in_test_isolation and not env_gw and not offline and _PUBLIC_AITHERIUM_INFERENCE_URL not in candidates:
        candidates.append(_PUBLIC_AITHERIUM_INFERENCE_URL)

    for cand_url in candidates:
        is_local = _is_internal_tls_host(urllib.parse.urlparse(cand_url).hostname)
        ok, models = _probe_models(cand_url, api_key=token, timeout=1.0 if is_local else 3.0)
        if not ok:
            continue
        model = (
            explicit_model
            or (models[0] if models else "")
            or str(cfg_json.get("inference_model") or "").strip()
            or _default_model_for_url(cand_url, token)
        )
        return {
            "provider": "custom",
            "base_url": cand_url,
            "chat_url": _chat_completions_url(cand_url),
            "api_key": token,
            "model": model,
            "extra_headers": {},
            "extra_body": {},
            "stream": stream_pref,
        }

    raise OneshotDirectError(
        "No live local or configured inference endpoint found. Pass --base-url or run `awsh setup`.",
        exit_code=2 if _is_unattended_oneshot(args) else 1,
    )


def _extract_reply_and_usage_from_json(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    choices = payload.get("choices")
    text = ""
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str):
                    text = content
                elif isinstance(content, list):
                    text = "".join(
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    )
            elif isinstance(first.get("text"), str):
                text = first["text"]
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    return text, usage


def _read_sse_stream(resp: Any) -> tuple[str, dict[str, Any]]:
    chunks: list[str] = []
    usage: dict[str, Any] = {}
    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            evt = json.loads(data_str)
        except ValueError:
            continue
        if not isinstance(evt, dict):
            continue
        if isinstance(evt.get("usage"), dict):
            usage = evt["usage"]
        choices = evt.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta")
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                chunks.append(delta["content"])
            elif isinstance(choices[0].get("text"), str):
                chunks.append(choices[0]["text"])
    return "".join(chunks), usage


def _resolve_timeout_seconds(args: Any) -> float:
    budget = getattr(args, "run_budget", None)
    if budget is not None:
        try:
            val = float(budget)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    env_timeout = os.environ.get("HERMES_ONESHOT_TIMEOUT", "").strip()
    if env_timeout:
        try:
            val = float(env_timeout)
            if val > 0:
                return val
        except ValueError:
            pass
    return 60.0


def run_direct_http_oneshot(args: Any) -> int | None:
    """Execute one-shot directly over HTTP ``/v1/chat/completions``.

    Returns an integer exit code when handled directly, or ``None`` to yield to the
    gateway path.
    """
    if not should_use_direct_http_oneshot(args):
        return None

    unattended = _is_unattended_oneshot(args)
    usage_file = getattr(args, "usage_file", None)
    fail_code = 2 if unattended else 1

    try:
        target = resolve_oneshot_http_target(args)
    except OneshotDirectError as exc:
        from aither_cli.oneshot import _write_usage_file
        _write_usage_file(usage_file, {"completed": False, "failed": True}, failure=str(exc))
        print(f"Error: {exc}", file=sys.stderr)
        return fail_code

    if target is None:
        return None

    prompt = (
        args.oneshot
        if unattended
        else (getattr(args, "query", None) or getattr(args, "q", None) or getattr(args, "prompt", None) or "")
    )
    prompt = str(prompt)
    timeout = _resolve_timeout_seconds(args)
    chat_url = target["chat_url"]
    api_key = expand_env_secret_ref(str(target.get("api_key") or ""))
    model = str(target.get("model") or "")
    stream = bool(target.get("stream", False))

    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": stream,
    }
    if isinstance(target.get("extra_body"), dict):
        for k, v in target["extra_body"].items():
            if k not in body:
                body[k] = v
    reasoning = (getattr(args, "reasoning", None) or "").strip()
    if reasoning:
        body["reasoning_effort"] = reasoning

    def _build_headers(req_url: str, req_key: str) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
            "User-Agent": _AWSH_USER_AGENT,
        }
        parsed = urllib.parse.urlparse(req_url)
        if _is_internal_tls_host(parsed.hostname):
            hdrs["X-Priority"] = "critical"
            hdrs["X-Caller-Priority"] = "0"
        if isinstance(target.get("extra_headers"), dict):
            for k, v in target["extra_headers"].items():
                hdrs[str(k)] = str(v)
        if not _should_omit_auth_header(req_key, req_url):
            hdrs["Authorization"] = f"Bearer {req_key}"
        return hdrs

    def _send_once(req_url: str, req_body: dict[str, Any], req_key: str) -> tuple[str, dict[str, Any]]:
        req_headers = _build_headers(req_url, req_key)
        req_obj = urllib.request.Request(
            req_url,
            data=json.dumps(req_body).encode("utf-8"),
            headers=req_headers,
            method="POST",
        )
        ctx = _ssl_context_for_url(req_url)
        with urllib.request.urlopen(req_obj, timeout=timeout, context=ctx) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                return _read_sse_stream(resp)
            raw_text = resp.read().decode("utf-8", errors="replace")
            if raw_text.lstrip().startswith("data:"):
                return _read_sse_stream(raw_text.encode("utf-8").splitlines(keepends=True))
            data = json.loads(raw_text) if raw_text.strip() else {}
            if isinstance(data, dict):
                return _extract_reply_and_usage_from_json(data)
            return "", {}

    def _resolve_fusion_failover_target() -> dict[str, str] | None:
        user_cfg: dict[str, Any] = {}
        try:
            from aither_cli.config import load_config
            from aither_cli.gateway_chat import bypass_launch

            if not bypass_launch(args):
                loaded = load_config()
                if isinstance(loaded, dict):
                    user_cfg = loaded
        except Exception:
            user_cfg = {}
        if not is_copilot_fusion_route(
            str(target.get("provider") or ""),
            str(target.get("base_url") or chat_url),
            model=model,
            config=user_cfg,
        ):
            return None
        fb = resolve_copilot_fusion_fallback(
            requested_model=model,
            config=user_cfg,
            exclude_urls=(str(target.get("base_url") or ""), chat_url),
        )
        if not fb or not fb.get("base_url"):
            return None
        if str(fb.get("api_mode") or "chat_completions").strip() != "chat_completions":
            return None
        fb_base = str(fb["base_url"]).strip()
        fb_chat_url = _chat_completions_url(fb_base)
        if fb_chat_url.rstrip("/").lower() == chat_url.rstrip("/").lower():
            return None
        return {
            "provider": str(fb.get("provider") or "custom"),
            "chat_url": fb_chat_url,
            "api_key": expand_env_secret_ref(fb.get("api_key") or ""),
            "model": str(fb.get("model") or model).strip() or model,
        }

    from aither_cli.oneshot import _write_usage_file

    started = time.monotonic()
    reply = ""
    usage: dict[str, Any] = {}
    active_provider = str(target.get("provider") or "")
    try:
        reply, usage = _send_once(chat_url, body, api_key)
    except urllib.error.HTTPError as exc:
        fb_target = _resolve_fusion_failover_target() if exc.code in (502, 503, 504) else None
        if fb_target is not None:
            try:
                chat_url = fb_target["chat_url"]
                api_key = fb_target["api_key"]
                model = fb_target["model"]
                active_provider = fb_target["provider"]
                body["model"] = model
                reply, usage = _send_once(chat_url, body, api_key)
            except urllib.error.HTTPError as fb_exc:
                err_detail = f"HTTP {fb_exc.code}"
                try:
                    err_body = fb_exc.read().decode("utf-8", errors="replace")[:300].strip()
                    if err_body:
                        err_detail = f"{err_detail}: {err_body}"
                except OSError:
                    pass
                _write_usage_file(
                    usage_file,
                    {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                    failure=err_detail,
                )
                print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
                return fail_code
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as fb_exc:
                err_detail = str(fb_exc)
                _write_usage_file(
                    usage_file,
                    {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                    failure=err_detail,
                )
                print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
                return fail_code
        else:
            err_detail = f"HTTP {exc.code}"
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300].strip()
                if err_body:
                    err_detail = f"{err_detail}: {err_body}"
            except OSError:
                pass
            _write_usage_file(
                usage_file,
                {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                failure=err_detail,
            )
            print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
            return fail_code
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        fb_target = _resolve_fusion_failover_target() if not isinstance(exc, ValueError) else None
        if fb_target is not None:
            try:
                chat_url = fb_target["chat_url"]
                api_key = fb_target["api_key"]
                model = fb_target["model"]
                active_provider = fb_target["provider"]
                body["model"] = model
                reply, usage = _send_once(chat_url, body, api_key)
            except urllib.error.HTTPError as fb_exc:
                err_detail = f"HTTP {fb_exc.code}"
                try:
                    err_body = fb_exc.read().decode("utf-8", errors="replace")[:300].strip()
                    if err_body:
                        err_detail = f"{err_detail}: {err_body}"
                except OSError:
                    pass
                _write_usage_file(
                    usage_file,
                    {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                    failure=err_detail,
                )
                print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
                return fail_code
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as fb_exc:
                err_detail = str(fb_exc)
                _write_usage_file(
                    usage_file,
                    {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                    failure=err_detail,
                )
                print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
                return fail_code
        else:
            err_detail = str(exc)
            _write_usage_file(
                usage_file,
                {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
                failure=err_detail,
            )
            print(f"Error: request to {chat_url} failed ({err_detail}).", file=sys.stderr)
            return fail_code

    elapsed_ms = int((time.monotonic() - started) * 1000)
    in_tok = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    result_record = {
        "model": model,
        "provider": target.get("provider"),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": tot_tok,
        "api_calls": 1,
        "completed": True,
        "failed": False,
        "elapsed_ms": elapsed_ms,
    }
    _write_usage_file(usage_file, result_record)

    if not reply.strip():
        print("Error: provider returned an empty response.", file=sys.stderr)
        return 1

    sys.stdout.write(reply if reply.endswith("\n") else f"{reply}\n")
    sys.stdout.flush()
    return 0
