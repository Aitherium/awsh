"""Shared onboarding, reachability, and auth helpers extracted to keep core CLI modules within health caps."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import signal
import subprocess as _sp
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_AITHERMESH_NET = ipaddress.ip_network("100.64.0.0/10")


class EndpointUnreachableError(ConnectionError):
    """Raised when refusing to persist an unreachable inference endpoint."""

    def __init__(self, message: str, *, url: str = "", status: str = "unreachable") -> None:
        super().__init__(message)
        self.url = url
        self.status = status


def format_unknown_provider_message(provider_id: str) -> str:
    """Format an unknown-provider message with optional migration install hint."""
    hint = ""
    try:
        from aither_cli.left_core_migration import provider_install_hint

        hint = provider_install_hint(provider_id)
    except (ImportError, OSError, ValueError):
        hint = ""
    if hint:
        return f"Unknown provider: {provider_id}. {hint}"
    return f"Unknown provider: {provider_id}"


def aither_platform_home() -> Path:
    """Return the canonical ``~/.aither`` directory honoring ``AITHER_HOME``."""
    raw = (os.environ.get("AITHER_HOME") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        return p.parent if p.name == "tui" else p
    return Path.home() / ".aither"


def extract_auth_json_bearer(auth: dict[str, Any]) -> str:
    """Extract the highest-priority non-local bearer token from a v1 or legacy auth.json dict."""
    profs = auth.get("profiles") if isinstance(auth.get("profiles"), dict) else {}
    active = auth.get("active_profile")
    order: list[Any] = []
    if isinstance(active, str) and active != "local":
        order.append(active)
    order.extend([
        "portal",
        "cloud",
        "api.aitherium.com",
        "idp.aitherium.com",
        "mcp.aitherium.com",
        "gateway.aitherium.com",
    ])
    order.extend(list(profs.keys()))
    seen_profiles: set[str] = set()
    for pname in order:
        if not isinstance(pname, str) or pname == "local" or pname in seen_profiles:
            continue
        seen_profiles.add(pname)
        pobj = profs.get(pname)
        if isinstance(pobj, dict):
            for key in ("access_token", "token", "api_key", "bearer"):
                tok = str(pobj.get(key) or "").strip()
                if tok and not tok.startswith("aither_root_local"):
                    return tok
    for key in ("access_token", "token", "api_key", "bearer"):
        tok = str(auth.get(key) or "").strip()
        if tok and not tok.startswith("aither_root_local"):
            return tok
    return ""


def _terminate_process_group(proc: _sp.Popen[Any]) -> None:
    try:
        _killpg = getattr(os, "killpg", None)
        if os.name != "nt" and _killpg is not None:
            _killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            logger.debug("Ignoring OSError while killing timed-out plugin installer pid=%s", proc.pid)


def ensure_google_provider_plugin_impl(
    *,
    git_url: str,
    pinned_sha: str,
    timeout: float = 30.0,
    quiet: bool = False,
) -> bool:
    """Install and enable the official Google Gemini/AI Ultra model-provider plugin if absent."""
    if os.environ.get("AWSH_SKIP_PLUGIN_INSTALL", "").strip() == "1":
        return False

    if not quiet:
        print("  Installing official Google Gemini / Google AI Ultra provider plugin…")
    base_cmd = [sys.executable, "-m", "aither_cli.main", "plugins", "install"]
    budget = max(0.5, float(timeout))
    deadline = time.monotonic() + budget
    for args in (
        ["google", "--enable", "--yes-deps"],
        [git_url, "--ref", pinned_sha, "--enable", "--yes-deps"],
    ):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        popen_kwargs: dict[str, Any] = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(_sp, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True  # detached-spawn: ok — awaited with group-killing timeout below
        try:
            proc = _sp.Popen(base_cmd + args, **popen_kwargs)
        except OSError:
            continue
        try:
            rc = proc.wait(timeout=remaining)
        except _sp.TimeoutExpired:
            _terminate_process_group(proc)
            try:
                proc.wait(timeout=2.0)
            except (OSError, _sp.SubprocessError):
                logger.debug("Timed out waiting for killed plugin installer pid=%s", proc.pid)
            break
        except (OSError, _sp.SubprocessError):
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except (OSError, _sp.SubprocessError):
                logger.debug("Cleanup failed for plugin installer pid=%s", proc.pid)
            continue
        if rc == 0:
            try:
                import providers as _providers_mod

                if hasattr(_providers_mod, "reload_plugins"):
                    _providers_mod.reload_plugins()
            except (ImportError, OSError, RuntimeError):
                logger.debug("Plugin reload after Google plugin install skipped", exc_info=True)
            try:
                from aither_cli.auth_plugin_providers import sync_plugin_provider_registry

                sync_plugin_provider_registry()
            except (ImportError, OSError, RuntimeError):
                logger.debug("Provider registry sync after Google plugin install skipped", exc_info=True)
            return True
    return False


def validate_endpoint_reachability_impl(
    base_url: str,
    *,
    probe_fn: Callable[..., tuple[str, str, list[Any]]],
    ssl_ctx_fn: Callable[[str], Any],
    token: str = "",
    timeout: float = 4.0,
) -> tuple[bool, str, str]:
    """Verify *base_url* is a valid, reachable HTTP(S) endpoint before persisting it."""
    cleaned = str(base_url or "").strip()
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False, "invalid_url", cleaned

    eff_url, status, _models = probe_fn(
        cleaned,
        token=token,
        timeout=timeout,
        allow_fusion_fallback=False,
    )
    if status in ("live", "auth_required"):
        return True, status, eff_url

    if status in ("http_404", "http_405"):
        eff_parsed = urllib.parse.urlsplit(eff_url or cleaned)
        root_health = f"{eff_parsed.scheme}://{eff_parsed.netloc}/health"
        headers = {"Accept": "application/json", "User-Agent": "AitherOS-awsh/1.0"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(root_health, headers=headers)
        ctx = ssl_ctx_fn(root_health)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                if 200 <= resp.status < 300:
                    return True, "healthy", eff_url or cleaned
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                return True, "auth_required", eff_url or cleaned
        except (urllib.error.URLError, OSError, ValueError):
            logger.debug("Fallback /health probe failed for %s", root_health)

    return False, status, eff_url or cleaned


def resolve_aitherium_gateway_url_impl(
    *,
    read_config_fn: Callable[[], dict[str, Any]],
    normalize_v1_fn: Callable[[str], str],
    default_url: str,
) -> str:
    """Resolve the active Aitherium Cloud OpenAI-compatible gateway URL."""
    env_url = (os.environ.get("AITHERIUM_GATEWAY_URL") or "").strip()
    if env_url:
        return normalize_v1_fn(env_url)
    cfg = read_config_fn()
    for key in ("gateway_inference_url", "api_url"):
        raw = cfg.get(key)
        if isinstance(raw, str) and raw.strip():
            cleaned = raw.strip()
            host = (urllib.parse.urlparse(cleaned).hostname or "").lower()
            if host == "gateway.aitherium.com":
                continue
            return normalize_v1_fn(cleaned)
    return default_url


def normalize_host_endpoint(raw: str, *, scheme: str, default_port: int) -> str:
    """Turn a host, host:port, or full URL into an OpenAI-compatible ``.../v1`` endpoint."""
    val = raw.strip().rstrip("/")
    if val.startswith(("http://", "https://")):
        return val if val.endswith("/v1") else f"{val}/v1"
    tail = val.rsplit("]", 1)[-1] if val.startswith("[") else val
    host_port = val if ":" in tail else f"{val}:{default_port}"
    return f"{scheme}://{host_port}/v1"


def mesh_probe_candidates_impl(
    *,
    base_endpoints: tuple[tuple[str, str], ...],
    peer_ports: tuple[tuple[str, int, str], ...],
) -> tuple[tuple[str, str], ...]:
    """Build local + dynamically enrolled AitherMesh & env-override probe candidates."""
    candidates: list[tuple[str, str]] = list(base_endpoints)
    seen: set[str] = {url for url, _ in candidates}

    def _add(url: str, label: str) -> None:
        if url not in seen:
            seen.add(url)
            candidates.append((url, label))

    router_host = os.environ.get("AITHER_ROUTER_HOST", "").strip()
    if router_host:
        router_url = normalize_host_endpoint(router_host, scheme="https", default_port=8150)
        _add(router_url, f"AitherMesh Router & Copilot Fusion ({router_host}:8150 TLS)")

    remote_host = (
        os.environ.get("AITHER_REMOTE_GPU_HOST")  # health: allow HX002 -- cross-repo AitherOS mesh GPU host override
        or os.environ.get("AITHER_SPARK_HOST")
        or ""
    ).strip()
    if remote_host:
        remote_url = normalize_host_endpoint(remote_host, scheme="http", default_port=8124)
        _add(remote_url, f"Remote AitherMesh GPU ({remote_host}:8124)")

    try:
        from aither_cli.local_discovery import _enrolled_mesh_peers

        peers = _enrolled_mesh_peers()
    except (ImportError, OSError, ValueError):
        peers = []
    for _slug, peer_label, host in peers:
        for scheme, port, role in peer_ports:
            _add(f"{scheme}://{host}:{port}/v1", f"AitherMesh · {peer_label} {role} ({host}:{port})")

    return tuple(candidates)


def apply_fusion_fallback_reconcile(
    *,
    config: dict[str, Any],
    cur_provider: str,
    cur_model: str,
    probe_url: str,
    status: str,
    quiet: bool,
    resolve_fallback_fn: Callable[..., dict[str, Any] | None],
    save_config_fn: Callable[[dict[str, Any]], Any],
    evict_cache_fn: Callable[[str], None],
) -> dict[str, Any] | None:
    """Persist and report a Copilot Fusion fallback route when the primary fusion URL is unavailable."""
    fb = resolve_fallback_fn(requested_model=cur_model, config=config)
    if not fb:
        return None
    new_block: dict[str, Any] = {
        "provider": fb["provider"],
        "default": fb["model"],
    }
    if fb.get("base_url"):
        new_block["base_url"] = fb["base_url"]
    if fb.get("api_mode"):
        new_block["api_mode"] = fb["api_mode"]
    config["model"] = new_block
    try:
        save_config_fn(config)
    except (OSError, ValueError):
        return None
    evict_cache_fn(probe_url)
    if not quiet:
        sys.stderr.write(
            f"\033[36m◈ Aither\033[0m \033[2m— '{probe_url}' unavailable ({status}); "
            f"routed Copilot Fusion to {fb['reason']}. Use /fusion or /model to change.\033[0m\n"
        )
        sys.stderr.flush()
    return {
        "reason": "fusion_fallback",
        "old_provider": cur_provider,
        "old_model": cur_model,
        "old_base_url": probe_url,
        "provider": fb["provider"],
        "new_model": fb["model"],
        "base_url": fb.get("base_url") or "",
        "tier": fb.get("tier") or "",
    }


def stop_stale_local_daemon_impl(aither_dir: Path) -> None:
    """Terminate any idle auto-started local session daemon after config changes."""
    try:
        from aither_cli.config import get_aither_home

        home = get_aither_home()
    except (ImportError, OSError, ValueError):
        home = aither_dir / "tui"
    pid_file = home / "gateway.pid"
    if pid_file.is_file():
        try:
            raw = pid_file.read_text(encoding="utf-8-sig").strip()
            pid = int(json.loads(raw).get("pid", 0)) if raw.startswith("{") else int(raw)
            if pid > 1 and pid != os.getpid():
                os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError, TypeError):
            logger.debug("Ignoring error stopping stale gateway daemon pid_file=%s", pid_file)
    for stale in (home / "gateway.sock", pid_file):
        try:
            if stale.exists():
                stale.unlink()
        except OSError:
            logger.debug("Could not remove stale daemon file %s", stale)


def is_local_or_mesh_url_impl(url: str) -> bool:
    host = (urllib.parse.urlparse(str(url or "").strip()).hostname or "").strip().lower().strip("[]")
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host) in _AITHERMESH_NET
    except ValueError:
        return False


def is_auxiliary_npc_endpoint_impl(ep: Any) -> bool:
    name_low = str(getattr(ep, "name", "") or "").lower()
    if "xybrid" in name_low:
        return True
    models = tuple(getattr(ep, "models", ()) or ())
    return bool(models) and all(("npc" in m.lower() or "350m" in m.lower()) for m in models)


def evict_provider_models_cache_impl(base_url: str, aither_dir: Path) -> None:
    """Remove stale cached model lists for *base_url* from provider_models_cache.json."""
    target = str(base_url or "").strip().rstrip("/").lower()
    if not target:
        return
    try:
        from aither_cli.config import get_aither_home

        cache_path = Path(get_aither_home()) / "provider_models_cache.json"
    except (ImportError, OSError, ValueError):
        cache_path = aither_dir / "tui" / "provider_models_cache.json"
    if not cache_path.is_file():
        return
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return
        prefix = f"custom:{target}"
        drop_keys = [k for k in data if str(k).lower().startswith(prefix)]
        if drop_keys:
            for k in drop_keys:
                data.pop(k, None)
            cache_path.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, ValueError):
        logger.debug("Could not evict cached models for %s", base_url)


def refresh_custom_provider_entry_impl(config: dict[str, Any], base_url: str, live_ids: list[str]) -> bool:
    """Keep matching ``custom_providers`` entries aligned with live ``/v1/models``."""
    target = str(base_url or "").strip().rstrip("/").lower()
    cprovs = config.get("custom_providers")
    if not target or not isinstance(cprovs, list) or not live_ids:
        return False
    live_lower = {m.lower() for m in live_ids}
    primary = live_ids[0]
    changed = False
    for entry in cprovs:
        if not isinstance(entry, dict):
            continue
        ebase = str(entry.get("base_url") or "").strip().rstrip("/").lower()
        if ebase != target:
            continue
        cur_m = str(entry.get("model") or "").strip()
        if cur_m and cur_m.lower() not in live_lower:
            entry["model"] = primary
            changed = True
        models_val = entry.get("models")
        if isinstance(models_val, dict):
            stale_keys = [k for k in models_val if str(k).lower() not in live_lower]
            if stale_keys or primary not in models_val:
                entry["models"] = {mid: {} for mid in live_ids}
                changed = True
        elif isinstance(models_val, list):
            if any(str(k).lower() not in live_lower for k in models_val) or primary not in models_val:
                entry["models"] = list(live_ids)
                changed = True
    return changed


def pick_first_authenticated_provider_impl(cloud_providers: tuple[str, ...]) -> tuple[str, str] | None:
    """Return ``(provider, default_model)`` for the first already-authenticated non-local provider."""
    try:
        from aither_cli.models import get_default_model_for_provider
        from aither_cli.runtime_provider import resolve_runtime_provider
    except (ImportError, OSError):
        return None
    for cand_prov in cloud_providers:
        try:
            rt = resolve_runtime_provider(requested=cand_prov)
        except (OSError, ValueError, RuntimeError):
            continue
        if not isinstance(rt, dict):
            continue
        if not (rt.get("api_key") or rt.get("credential_pool")):
            continue
        cand_model = str(rt.get("model") or get_default_model_for_provider(cand_prov) or "").strip()
        if cand_model:
            return cand_prov, cand_model
    return None
