"""Fast zero-daemon direct-HTTP `/v1/chat/completions` path for one-shot CLI runs."""

from __future__ import annotations

import json
import os
import re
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
    is_hosted_aitherium_url,
    is_local_or_private_url,
    is_loopback_url,
    is_offline_mode,
    read_aither_auth_json,
    read_aither_config_json,
    refresh_loopback_model_if_mismatched,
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
    if _has_configured_profile_or_env(user_cfg):
        return True
    # Also honor a saved local inference_url in ~/.aither/config.json (e.g. written by
    # `adk bonsai-local` before `~/.aither/tui/config.yaml` exists) so `awsh chat -q` gets
    # the full tool-enabled agent loop instead of silently dropping into zero-tool direct HTTP.
    try:
        cfg_json = read_aither_config_json()
        for key in ("inference_url", "local_inference_url"):
            val = str(cfg_json.get(key) or "").strip()
            if val and is_local_or_private_url(val):
                return True
    except Exception:
        pass
    return False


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
        from aither_constants import get_aither_home

        home = gateway_profile_home(get_aither_home())
        if not ((home / "gateway.sock").exists() or (home / "gateway.pid").exists()):
            return False
        return discover_gateway_endpoint(home, timeout=0.25).state == "ready"
    except Exception:
        return False


_TOOL_ACTION_PROMPT_RE = re.compile(
    r"(?is)"
    r"(?:"
    r"\b(?:create|write|save|edit|modify|update|patch|append|delete|remove|rename|move|mkdir|touch|read|inspect|open|list|make|fix|check|find|show|print|search|grep)\b"
    r"[^\n]{0,60}"
    r"\b(?:file|files|folder|directory|dir|script|code|codebase|module|patch|path|disk|repo|repository|current directory|working directory|workspace)\b"
    r"|"
    r"\b(?:what|which)\s+(?:files|folders|directories)\b"
    r"|"
    r"\b(?:create|write|save|edit|modify|patch|delete|remove|read|cat|open|check|show|fix|inspect|make)\b"
    r"[^\n]{0,40}"
    r"[\w./-]+\.(?:txt|py|js|ts|mjs|cjs|json|yaml|yml|toml|md|sh|bash|html|css|c|cpp|h|rs|go|java|rb|sql|env|cfg|ini|csv|log|xml)\b"
    r"|"
    r"\b(?:run|execute)\b[^\n]{0,40}\b(?:command|shell|bash|sh|script|tests?|pytest|pwd|ls|git|python|node|npm|make|cargo)\b"
    r"|"
    r"\b(?:use|call|invoke)\b[^\n]{0,30}\b(?:write_file|read_file|patch|terminal|execute_code|search_files|tool|tools)\b"
    r")"
)


def _prompt_requires_tools(prompt_text: str) -> bool:
    """True when *prompt_text* asks for file, code, directory, or shell execution work."""
    text = (prompt_text or "").strip()
    if not text:
        return False
    return bool(_TOOL_ACTION_PROMPT_RE.search(text))


def _allow_cloud_fallback(args: Any) -> bool:
    if getattr(args, "allow_cloud_fallback", False):
        return True
    return (os.environ.get("AITHER_ALLOW_CLOUD_FALLBACK") or "").strip().lower() in ("1", "true", "yes", "on")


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

    if getattr(args, "output_format", "text") == "stream-json" and not (explicit_oneshot or explicit_route):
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
        "toolset",
        "t",
        "skills",
        "yolo",
    ):
        if getattr(args, flag, None):
            return False

    # Never hijack file/code/shell prompts onto the zero-tool direct completion path,
    # where a small model would hallucinate file creation and exit 0 with nothing written.
    full_prompt_text = prompt_text or _extract_oneshot_prompt(args, include_q_alias=True)
    if _prompt_requires_tools(full_prompt_text):
        return False

    if os.environ.get("AITHER_KANBAN_TASK", "").strip():
        return False
    if os.environ.get("AITHER_KANBAN_GOAL_MODE", "").strip() == "1":
        return False
    if os.environ.get("AITHER_TUI_GATEWAY_URL", "").strip():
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
    offline = is_offline_mode()
    allow_cloud_fb = _allow_cloud_fallback(args)
    fail_code = 2 if _is_unattended_oneshot(args) else 1
    stream_pref = bool(
        isinstance(user_cfg.get("streaming"), dict) and user_cfg["streaming"].get("enabled")
    )

    # 1. Explicit --base-url always wins.
    if explicit_base_url:
        if offline and not is_local_or_private_url(explicit_base_url):
            raise OneshotDirectError(
                f"AITHER_OFFLINE=1 refuses non-local endpoint {explicit_base_url}. "
                "Use a local endpoint (e.g. http://127.0.0.1:8090/v1) or unset AITHER_OFFLINE.",
                exit_code=fail_code,
            )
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

    # Check ~/.aither/config.json early so a user's saved local inference_url supersedes a stale
    # installer-written hosted default in ~/.aither/tui/config.yaml and takes priority over generic port scans.
    cfg_json = read_aither_config_json()
    saved_local_urls: list[str] = []
    for key in ("inference_url", "local_inference_url"):
        val = str(cfg_json.get(key) or "").strip()
        if val and is_local_or_private_url(val) and val not in saved_local_urls:
            saved_local_urls.append(val)

    # 2. Explicit --provider / --api-key or configured profile/env.
    prov_low = explicit_provider.lower()
    if prov_low in _NON_CHAT_COMPLETIONS_PROVIDERS:
        return None
    has_explicit_prov = bool(prov_low and prov_low != "auto")
    user_model_cfg = user_cfg.get("model") if isinstance(user_cfg.get("model"), dict) else {}
    user_cfg_base = str(user_model_cfg.get("base_url") or "").strip()
    stale_hosted_overridden_by_local = (
        not has_explicit_prov
        and not explicit_api_key
        and bool(saved_local_urls)
        and bool(user_cfg_base)
        and is_hosted_aitherium_url(user_cfg_base)
    )
    offline_blocked_urls: list[str] = []
    if (
        not is_bypass
        and not stale_hosted_overridden_by_local
        and (has_explicit_prov or explicit_api_key or _has_configured_profile_or_env(user_cfg))
    ):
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
            if rt_base and offline and not is_local_or_private_url(rt_base):
                if has_explicit_prov:
                    raise OneshotDirectError(
                        f"AITHER_OFFLINE=1 refuses non-local endpoint {rt_base}. "
                        "Start a local model (e.g. `adk bonsai-local`) or unset AITHER_OFFLINE.",
                        exit_code=fail_code,
                    )
                offline_blocked_urls.append(rt_base)
                rt_base = ""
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
                elif not explicit_model and is_loopback_url(rt_base):
                    model = refresh_loopback_model_if_mismatched(rt_base, model, api_key=rt_key, timeout=1.0)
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
        except OneshotDirectError:
            raise
        except Exception as exc:
            if has_explicit_prov:
                raise OneshotDirectError(str(exc), exit_code=fail_code) from exc

    if is_bypass and explicit_model:
        # --safe-mode / --ignore-user-config without --base-url or --provider falls through to gateway
        return None

    # 3. Zero-touch resolution (strictly in-memory; never writes config.yaml).
    in_test_isolation = (
        os.environ.get("AITHER_TEST_ISOLATION") == "1"
        or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )

    auth_json = read_aither_auth_json()
    raw_auth_tok = auth_json.get("token")
    raw_cfg_key = cfg_json.get("api_key")
    token = (
        explicit_api_key
        or (raw_auth_tok.strip() if isinstance(raw_auth_tok, str) else "")
        or (raw_cfg_key.strip() if isinstance(raw_cfg_key, str) else "")
    )

    def _probe_candidate(cand_url: str) -> dict[str, Any] | None:
        is_local = is_local_or_private_url(cand_url)
        ok, models = _probe_models(cand_url, api_key=token, timeout=1.0 if is_local else 3.0)
        if not ok:
            return None
        model = (
            explicit_model
            or (models[0] if models else "")
            or str(cfg_json.get("default_model") or cfg_json.get("inference_model") or "").strip()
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

    # 3a. P2-5: Explicitly saved local inference_url / local_inference_url ALWAYS runs BEFORE
    # generic port scanning so saving e.g. 127.0.0.1:18501 is never overridden by :8090.
    if saved_local_urls:
        for local_url in saved_local_urls:
            resolved = _probe_candidate(local_url)
            if resolved is not None:
                return resolved
        # Also try any explicitly configured local failovers / local gateway_inference_url.
        extra_local_cands: list[str] = []
        failovers = cfg_json.get("failover_inference_urls")
        if isinstance(failovers, list):
            for item in failovers:
                val = str(item or "").strip()
                if val and is_local_or_private_url(val) and val not in saved_local_urls and val not in extra_local_cands:
                    extra_local_cands.append(val)
        gw_url = str(cfg_json.get("gateway_inference_url") or "").strip()
        if gw_url and is_local_or_private_url(gw_url) and gw_url not in saved_local_urls and gw_url not in extra_local_cands:
            extra_local_cands.append(gw_url)
        for local_fb in extra_local_cands:
            resolved = _probe_candidate(local_fb)
            if resolved is not None:
                return resolved

        # P0-4: NEVER silently fail over to https://mcp.aitherium.com/v1 or any cloud endpoint
        # when the user configured a local model and it is down!
        if not allow_cloud_fb or offline:
            tried_str = ", ".join(saved_local_urls)
            hint = (
                "Start your local model server (e.g. `adk bonsai-local`), pass --base-url, "
                "or unset AITHER_OFFLINE and pass --allow-cloud-fallback to allow cloud fallback."
                if offline
                else (
                    "Start your local model server (e.g. `adk bonsai-local`), pass --base-url, "
                    "or pass --allow-cloud-fallback to allow cloud fallback."
                )
            )
            raise OneshotDirectError(
                f"Configured local inference endpoint ({tried_str}) is not reachable; "
                f"refusing silent cloud fallback. {hint}",
                exit_code=fail_code,
            )

    # 3b. No saved local URL (or explicit --allow-cloud-fallback): scan live local ports first.
    if not in_test_isolation and not saved_local_urls:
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

    candidates: list[str] = []
    for key in ("inference_url", "local_inference_url"):
        val = str(cfg_json.get(key) or "").strip()
        if val and val not in saved_local_urls and val not in candidates:
            candidates.append(val)
    failovers = cfg_json.get("failover_inference_urls")
    if isinstance(failovers, list):
        for item in failovers:
            val = str(item or "").strip()
            if val and val not in saved_local_urls and val not in candidates:
                candidates.append(val)
    gw_url = str(cfg_json.get("gateway_inference_url") or "").strip()
    if gw_url and gw_url not in saved_local_urls and gw_url not in candidates:
        candidates.append(gw_url)
    env_gw = os.environ.get("AITHERIUM_GATEWAY_URL", "").strip()
    if env_gw and env_gw not in candidates:
        candidates.append(env_gw)
    if (
        not in_test_isolation
        and not env_gw
        and not offline
        and (not saved_local_urls or allow_cloud_fb)
        and _PUBLIC_AITHERIUM_INFERENCE_URL not in candidates
    ):
        candidates.append(_PUBLIC_AITHERIUM_INFERENCE_URL)

    for cand_url in candidates:
        if offline and not is_local_or_private_url(cand_url):
            offline_blocked_urls.append(cand_url)
            continue
        resolved = _probe_candidate(cand_url)
        if resolved is not None:
            return resolved

    if offline and offline_blocked_urls:
        blocked_str = ", ".join(dict.fromkeys(offline_blocked_urls))
        raise OneshotDirectError(
            f"AITHER_OFFLINE=1 is set and no local inference endpoint is reachable "
            f"(refused non-local endpoint(s): {blocked_str}). "
            "Start a local model (e.g. `adk bonsai-local`) or unset AITHER_OFFLINE.",
            exit_code=fail_code,
        )

    raise OneshotDirectError(
        "No live local or configured inference endpoint found. Start a local model "
        "(e.g. `adk bonsai-local`), pass --base-url, or run `awsh setup`.",
        exit_code=fail_code,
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


def _read_sse_stream(resp: Any, *, on_delta: Any = None) -> tuple[str, dict[str, Any]]:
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
            piece = ""
            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                piece = delta["content"]
            elif isinstance(choices[0].get("text"), str):
                piece = choices[0]["text"]
            if piece:
                chunks.append(piece)
                if on_delta is not None:
                    on_delta(piece)
    return "".join(chunks), usage


_LOCAL_ONESHOT_DEFAULT_TIMEOUT = 300.0
_REMOTE_ONESHOT_DEFAULT_TIMEOUT = 60.0


def _resolve_timeout_seconds(args: Any, *, base_url: str = "") -> float:
    budget = getattr(args, "run_budget", None)
    if budget is not None:
        try:
            val = float(budget)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    env_timeout = os.environ.get("AITHER_ONESHOT_TIMEOUT", "").strip()
    if env_timeout:
        try:
            val = float(env_timeout)
            if val > 0:
                return val
        except ValueError:
            pass
    if base_url and is_local_or_private_url(base_url):
        return _LOCAL_ONESHOT_DEFAULT_TIMEOUT
    return _REMOTE_ONESHOT_DEFAULT_TIMEOUT


def run_direct_http_oneshot(args: Any, *, emitter: Any = None) -> int | None:
    """Execute one-shot directly over HTTP ``/v1/chat/completions``.

    Returns an integer exit code when handled directly, or ``None`` to yield to the
    gateway path.
    """
    if not should_use_direct_http_oneshot(args):
        return None

    if emitter is None and getattr(args, "output_format", "text") == "stream-json":
        from aither_cli.stream_json import StreamJsonEmitter
        emitter = StreamJsonEmitter(model=getattr(args, "model", None) or "")

    unattended = _is_unattended_oneshot(args)
    usage_file = getattr(args, "usage_file", None)
    fail_code = 2 if unattended else 1

    try:
        target = resolve_oneshot_http_target(args)
    except OneshotDirectError as exc:
        from aither_cli.oneshot import _write_usage_file
        _write_usage_file(usage_file, {"completed": False, "failed": True}, failure=str(exc))
        print(f"Error: {exc}", file=sys.stderr)
        if emitter is not None:
            return emitter.emit_result({"failed": True, "error": str(exc)}, exit_code=fail_code)
        return fail_code

    if target is None:
        return None

    prompt = (
        args.oneshot
        if unattended
        else (getattr(args, "query", None) or getattr(args, "q", None) or getattr(args, "prompt", None) or "")
    )
    prompt = str(prompt)
    chat_url = target["chat_url"]
    timeout = _resolve_timeout_seconds(args, base_url=str(target.get("base_url") or chat_url))
    api_key = expand_env_secret_ref(str(target.get("api_key") or ""))
    model = str(target.get("model") or "")
    stream = bool(target.get("stream", False)) or (emitter is not None)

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

    emitted_deltas = False

    def _emit_delta(chunk: str) -> None:
        nonlocal emitted_deltas
        if emitter is not None and chunk:
            emitted_deltas = True
            emitter.on_text_delta(chunk)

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
        delta_cb = _emit_delta if emitter is not None else None
        with urllib.request.urlopen(req_obj, timeout=timeout, context=ctx) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype:
                return _read_sse_stream(resp, on_delta=delta_cb)
            raw_text = resp.read().decode("utf-8", errors="replace")
            if raw_text.lstrip().startswith("data:"):
                return _read_sse_stream(raw_text.encode("utf-8").splitlines(keepends=True), on_delta=delta_cb)
            data = json.loads(raw_text) if raw_text.strip() else {}
            if isinstance(data, dict):
                text, parsed_usage = _extract_reply_and_usage_from_json(data)
                if emitter is not None and text and not emitted_deltas:
                    _emit_delta(text)
                return text, parsed_usage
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
        if is_offline_mode() and not is_local_or_private_url(fb_base):
            return None
        if is_local_or_private_url(str(target.get("base_url") or chat_url)) and not is_local_or_private_url(fb_base) and not _allow_cloud_fallback(args):
            return None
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

    def _fail_request(err_detail: str) -> int:
        _write_usage_file(
            usage_file,
            {"model": model, "provider": active_provider, "api_calls": 1, "completed": False, "failed": True},
            failure=err_detail,
        )
        msg = f"request to {chat_url} failed ({err_detail})."
        print(f"Error: {msg}", file=sys.stderr)
        if emitter is not None:
            return emitter.emit_result({"failed": True, "error": msg}, exit_code=fail_code)
        return fail_code

    def _http_err_detail(http_exc: urllib.error.HTTPError) -> str:
        detail = f"HTTP {http_exc.code}"
        try:
            err_body = http_exc.read().decode("utf-8", errors="replace")[:300].strip()
            if err_body:
                detail = f"{detail}: {err_body}"
        except OSError:
            pass
        return detail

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
                return _fail_request(_http_err_detail(fb_exc))
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as fb_exc:
                return _fail_request(str(fb_exc))
        else:
            return _fail_request(_http_err_detail(exc))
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
                return _fail_request(_http_err_detail(fb_exc))
            except (urllib.error.URLError, OSError, TimeoutError, ValueError) as fb_exc:
                return _fail_request(str(fb_exc))
        else:
            return _fail_request(str(exc))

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
        if emitter is not None:
            return emitter.emit_result(
                {
                    "final_response": "",
                    "failed": True,
                    "error": "provider returned an empty response.",
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": tot_tok,
                },
                exit_code=1,
            )
        return 1

    if emitter is not None:
        return emitter.emit_result(
            {
                "final_response": reply,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": tot_tok,
            },
            exit_code=0,
        )

    sys.stdout.write(reply if reply.endswith("\n") else f"{reply}\n")
    sys.stdout.flush()
    return 0
