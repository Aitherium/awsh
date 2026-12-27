"""Refresh-free multi-provider auth status and Aitherium/Google auth helpers.

Supports bare ``awsh auth status`` (printing all configured/known providers),
``awsh auth status|add aitherium`` (Aitherium Account / ``~/.aither/auth.json``),
and ``awsh auth status|add google-ai-ultra|gemini`` (official Google plugin,
``GEMINI_API_KEY``, or local Google AI Plan / Antigravity bridge on ``:8287``).
Never prints secret tokens and never triggers live OAuth token refreshes on status.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from aither_cli.aither_connect import (
    AITHERIUM_GATEWAY_URL,
    _in_test_isolation,
    read_aither_auth_json,
    read_aither_shared_config,
)

GOOGLE_ULTRA_ALIASES = frozenset({
    "google-ai-ultra", "google-account", "google-ai-plan", "google-ultra", "antigravity",
})
GOOGLE_GEMINI_ALIASES = frozenset({"gemini", "google", "google-gemini", "google-ai-studio"})
GOOGLE_ALL_ALIASES = GOOGLE_ULTRA_ALIASES | GOOGLE_GEMINI_ALIASES
AITHERIUM_ALIASES = frozenset({"aitherium", "aither"})


def _aither_auth_json_path() -> Path | None:
    """Resolve ``~/.aither/auth.json`` hermetically in isolated test runs."""
    with contextlib.suppress(ImportError, OSError, ValueError):
        from aither_constants import get_aither_home
        home_dir = Path(get_aither_home())
        if home_dir.parent.name == ".aither":
            return home_dir.parent / "auth.json"
    user_home = Path.home()
    if not _in_test_isolation():
        return user_home / ".aither" / "auth.json"
    with contextlib.suppress(ImportError, KeyError, OSError):
        import pwd
        _getuid = getattr(os, "getuid", None)
        if _getuid is not None:
            real_home = Path(pwd.getpwuid(_getuid()).pw_dir).resolve()
            if user_home.resolve() != real_home:
                return user_home / ".aither" / "auth.json"
    return None


def get_aitherium_auth_status() -> dict[str, Any]:
    """Refresh-free status for the Aitherium Account (``~/.aither/auth.json``)."""
    auth_path = _aither_auth_json_path()
    data = read_aither_auth_json(auth_path) if auth_path is not None else {"token": "", "base_url": "", "profile": ""}
    if data.get("token"):
        return {
            "logged_in": True,
            "auth_type": "oauth_device_flow",
            "profile": data.get("profile") or "default",
            "api_base_url": data.get("base_url") or AITHERIUM_GATEWAY_URL,
        }
    return {
        "logged_in": False,
        "error": "No Aitherium session in ~/.aither/auth.json. Run `adk login` or `aither auth add aitherium` to sign in.",
    }


def _env_secret_present(names: tuple[str, ...]) -> str:
    """Return the first env var name in *names* that holds a non-empty value, else ''."""
    with contextlib.suppress(ImportError, OSError, ValueError):
        from aither_cli.config import get_env_value
        for name in names:
            if str(get_env_value(name) or "").strip():
                return name
    return ""


def _pool_has_entries(provider: str) -> bool:
    with contextlib.suppress(ImportError, OSError, ValueError):
        from agent.credential_pool import load_pool
        return load_pool(provider).has_credentials()
    return False


def _google_plugin_loaded(slug: str) -> bool:
    with contextlib.suppress(ImportError, OSError, ValueError):
        from providers import get_provider_profile
        return get_provider_profile(slug) is not None
    return False


def get_google_ai_ultra_status() -> dict[str, Any]:
    """Refresh-free status for Google AI Ultra / Antigravity OAuth subscription."""
    if _google_plugin_loaded("google-ai-ultra"):
        with contextlib.suppress(ImportError, OSError, ValueError):
            from aither_cli.auth import get_auth_status
            status = get_auth_status("google-ai-ultra")
            if isinstance(status, dict) and status.get("logged_in"):
                return status
    if _pool_has_entries("google-ai-ultra") or _env_secret_present(("AITHER_GOOGLE_OAUTH_ACCESS_TOKEN", "HERMES_GOOGLE_OAUTH_ACCESS_TOKEN")):
        return {"logged_in": True, "auth_type": "oauth"}
    shared = read_aither_shared_config()
    backend = shared.get("default_backend", "").lower()
    url = shared.get("inference_url", "")
    if backend in ("google-ai-plan", "google-ai-ultra", "antigravity", "local-bridge") or ":8287" in url:
        return {
            "logged_in": True,
            "auth_type": "local_bridge",
            "api_base_url": url or "http://127.0.0.1:8287/v1",
        }
    plugin_note = (
        "Run `aither auth add google-ai-ultra` to sign in."
        if _google_plugin_loaded("google-ai-ultra")
        else "Install the plugin with `aither plugins install google --enable` then run "
             "`aither auth add google-ai-ultra` (or route via `adk backend set google-ai-plan` on :8287)."
    )
    return {"logged_in": False, "error": plugin_note}


def get_gemini_auth_status() -> dict[str, Any]:
    """Refresh-free status for Google Gemini (API key)."""
    if _google_plugin_loaded("gemini"):
        with contextlib.suppress(ImportError, OSError, ValueError):
            from aither_cli.auth import get_auth_status
            status = get_auth_status("gemini")
            if isinstance(status, dict) and status.get("logged_in"):
                return status
    env_var = _env_secret_present(("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    if env_var or _pool_has_entries("gemini"):
        return {
            "logged_in": True,
            "auth_type": "api_key",
            "source": env_var or "credential_pool",
        }
    return {
        "logged_in": False,
        "error": "No Gemini API key configured. Run `aither auth add gemini --api-key <KEY>` or set GEMINI_API_KEY in .env.",
    }


def print_provider_status_dict(label: str, status: dict[str, Any]) -> None:
    """Render a single provider's auth status dict (matching ``auth_status_command`` format)."""
    if not status.get("logged_in"):
        reason = status.get("error")
        print(f"{label}: logged out" + (f" ({reason})" if reason else ""))
        return
    print(f"{label}: logged in")
    for key in ("auth_type", "profile", "source", "api_base_url", "expires_at"):
        value = status.get(key)
        if value:
            print(f"  {key}: {value}")


def _active_route_summary() -> str:
    with contextlib.suppress(ImportError, OSError, ValueError):
        from aither_cli.config import load_config
        cfg = load_config() or {}
        model_cfg = cfg.get("model")
        if isinstance(model_cfg, dict):
            model = str(model_cfg.get("default") or model_cfg.get("model") or "").strip()
            provider = str(model_cfg.get("provider") or "").strip()
            base_url = str(model_cfg.get("base_url") or "").strip()
            if model or provider or base_url:
                route = f"{provider or 'auto'}" + (f" @ {base_url}" if base_url else "")
                return f"{model or '(auto)'} ({route})"
        elif isinstance(model_cfg, str) and model_cfg.strip():
            return model_cfg.strip()
    shared = read_aither_shared_config()
    if shared.get("inference_url"):
        model = shared.get("default_model") or "(auto)"
        return f"{model} (shared ~/.aither/config.json @ {shared['inference_url']})"
    return ""


def _configured_api_key_rows() -> list[tuple[str, str]]:
    """Return ``(provider, detail)`` rows for configured API-key and pooled providers."""
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    with contextlib.suppress(ImportError, OSError, ValueError):
        from agent.credential_pool import list_custom_pool_providers, load_pool
        from aither_cli.auth import PROVIDER_REGISTRY, _openrouter_auto_detected
        from aither_cli.config import get_env_value
        from aither_cli.models_detect import provider_has_credentials

        if _openrouter_auto_detected(lambda name: str(get_env_value(name) or "")):
            rows.append(("openrouter", "configured"))
            seen.add("openrouter")
        for pid, pconfig in sorted(PROVIDER_REGISTRY.items()):
            if pid in seen or getattr(pconfig, "auth_type", "") != "api_key":
                continue
            if provider_has_credentials(pid):
                rows.append((pid, "configured"))
                seen.add(pid)
        for pid in sorted(list_custom_pool_providers()):
            if pid not in seen and load_pool(pid).has_credentials():
                rows.append((pid, "pooled"))
                seen.add(pid)
    return rows


def print_all_auth_status() -> None:
    """Render a refresh-free status overview for all configured and OAuth providers."""
    from aither_cli import auth as auth_mod
    from aither_cli.auth_commands import _print_azure_entra_status, _print_bedrock_status

    active = _active_route_summary()
    if active:
        print(f"Active model: {active}")
        print()

    print("Account & Subscription Providers:")
    oauth_rows: list[tuple[str, dict[str, Any]]] = [
        ("aitherium", get_aitherium_auth_status()),
        ("google-ai-ultra", get_google_ai_ultra_status()),
        ("gemini", get_gemini_auth_status()),
        ("openai-codex", auth_mod.get_codex_auth_status() or {}),
        ("nous", auth_mod.get_nous_auth_status_local() or {}),
        ("minimax-oauth", auth_mod.get_minimax_oauth_auth_status() or {}),
        ("xai-oauth", auth_mod.get_xai_oauth_auth_status() or {}),
    ]
    for name, status in oauth_rows:
        if status.get("free_tier"):
            print(f"  {name:18s} free tier")
        elif status.get("logged_in"):
            extra = status.get("api_base_url") or status.get("source") or status.get("auth_type") or ""
            suffix = f" ({extra})" if extra else ""
            print(f"  {name:18s} logged in{suffix}")
        else:
            print(f"  {name:18s} logged out")

    api_rows = _configured_api_key_rows()
    if api_rows:
        print()
        print("Configured API Key / Pooled Providers:")
        for name, state in api_rows:
            print(f"  {name:18s} {state}")

    _print_bedrock_status()
    _print_azure_entra_status()
    print()
    print("Run `aither auth status <provider>` for details, or `aither auth add <provider>` to sign in.")


def handle_aitherium_auth_add(args: Any) -> None:
    """Sign in to Aitherium (RFC 8628 ``adk login`` on TTY, or ``--api-key`` non-interactively)."""
    token = str(getattr(args, "api_key", None) or "").strip()
    if token:
        auth_path = _aither_auth_json_path() or (Path.home() / ".aither" / "auth.json")
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {}
        if auth_path.is_file():
            with contextlib.suppress(OSError, ValueError):
                loaded = json.loads(auth_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    payload = loaded
        payload["access_token"] = token
        payload.setdefault("base_url", AITHERIUM_GATEWAY_URL)
        auth_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(auth_path, 0o600)
        print("Saved Aitherium credentials to ~/.aither/auth.json.")
        return

    if sys.stdin.isatty():
        adk_bin = shutil.which("adk")
        if adk_bin:
            proc = subprocess.run([adk_bin, "login"], check=False, timeout=600)
            if proc.returncode != 0:
                raise SystemExit(proc.returncode)
            return

    raise SystemExit(
        "Aitherium account sign-in uses RFC 8628 device flow: run `adk login` in an interactive "
        "terminal, or pass `aither auth add aitherium --api-key <token>` non-interactively."
    )


def handle_google_auth_add(args: Any, provider: str) -> None:
    """Handle ``auth add google-ai-ultra|gemini`` when the ``google`` plugin is not yet installed."""
    key = str(getattr(args, "api_key", None) or "").strip()
    if provider in GOOGLE_GEMINI_ALIASES and key:
        from aither_cli.config import save_env_value
        save_env_value("GEMINI_API_KEY", key)
        print("Saved GEMINI_API_KEY to .env.")
        if not _google_plugin_loaded("gemini"):
            print("Note: enable the Google provider plugin with `awsh plugins install google --enable` to use Gemini directly, or use `awsh fusion key google` for BYOK Fusion.")
        return

    if sys.stdin.isatty() and not _in_test_isolation():
        from aither_cli.auth_plugin_providers import dispatch_plugin_auth
        from aither_cli.main import _ensure_google_provider_plugin
        target = "google-ai-ultra" if provider in GOOGLE_ULTRA_ALIASES else "gemini"
        if _ensure_google_provider_plugin() and dispatch_plugin_auth("add", args, target):
            return

    if provider in GOOGLE_ULTRA_ALIASES:
        raise SystemExit(
            "Google AI Ultra OAuth requires the 'google' provider plugin (or the local Google AI Plan bridge on :8287). "
            "Install it with `awsh plugins install google --enable`, then run `awsh auth add google-ai-ultra` "
            "in an interactive terminal — or use a Gemini API key directly with "
            "`awsh auth add google --api-key <GEMINI_API_KEY>` / `awsh fusion key google`."
        )
    raise SystemExit(
        "Google Gemini requires either the 'google' provider plugin (`awsh plugins install google --enable`) "
        "or a Gemini API key passed directly via `awsh auth add google --api-key <GEMINI_API_KEY>` "
        "/ `awsh fusion key google` (or set GEMINI_API_KEY in .env)."
    )
