"""Bidirectional bridge between ``awsh`` / ``aither`` TUI and ``awcopilot`` (OpenCopilot + :8150 Fusion + :8362 Harness).

Provides:
- Non-blocking cached sync with local Aither Router (``:8150/v1/fusion/{policy,usage,presets,run}``).
- Shared state synchronization with ``~/.aither/copilot_runtime.json`` (active OpenCopilot workflow,
  Fusion preset, and execution mode ``chat`` / ``agent_do`` / ``code_fix``).
- Live ``aither`` TUI session publication under ``~/.aither/awsh_sessions/<session_id>.json`` so
  ``awdk`` harness daemon (``:8362/sessions/unified``) and the ``awcopilot`` browser sidepanel
  (``awconnect-next``) discover and can steer every live ``aither`` tab.
- File-backed inbox (``<session_id>.inbox.jsonl``) for zero-daemon steering into live ``aither`` tabs.
"""

from __future__ import annotations

import ipaddress
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

COPILOT_PRESET_CYCLE: tuple[str, ...] = (
    "byok-starter",
    "sovereign",
    "balanced",
    "max",
    "hybrid-deepseek-neon",
)

COPILOT_EXEC_MODES: tuple[str, ...] = ("chat", "agent_do", "code_fix")

_PRESET_LABELS: dict[str, str] = {
    "byok-starter": "BYOK Starter (0-GPU)",
    "sovereign": "Sovereign $0",
    "balanced": "Balanced",
    "max": "Max",
    "hybrid-deepseek-neon": "Hybrid",
    "fast": "Fast",
    "local-cpu": "Local CPU",
    "cloud-byok": "Cloud BYOK",
}

_MODE_LABELS: dict[str, str] = {
    "chat": "Chat",
    "agent_do": "AgentDo",
    "code_fix": "CodeFix",
}

_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE: tuple[float, CopilotSnapshot] | None = None
_REFRESH_IN_FLIGHT = False


def _aither_home() -> Path:
    raw = os.environ.get("AITHER_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".aither"


def awsh_sessions_dir(aither_home: Path | None = None) -> Path:
    base = aither_home or _aither_home()
    env_dir = os.environ.get("AITHER_AWSH_SESSIONS_DIR", "").strip()
    if env_dir and aither_home is None:
        return Path(env_dir).expanduser()
    return base / "awsh_sessions"


def _copilot_runtime_path(aither_home: Path | None = None) -> Path:
    return (aither_home or _aither_home()) / "copilot_runtime.json"


def _is_loopback_host(hostname: str | None) -> bool:
    """Return True strictly for loopback hosts (localhost, 127.0.0.0/8, ::1)."""
    if not hostname:
        return False
    host = hostname.strip().lower().strip("[]")
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return addr.is_loopback
    if isinstance(addr, ipaddress.IPv6Address):
        return addr == ipaddress.IPv6Address("::1")
    return False


def _ssl_context_for_loopback(url: str | None = None) -> ssl.SSLContext:
    """Return a relaxed SSLContext strictly for loopback self-signed routers.

    When *url* is provided and does not target a loopback host (or when
    ``AITHER_VERIFY_INTERNAL_TLS`` is truthy), fails closed with
    ``ssl.create_default_context()`` (``CERT_REQUIRED`` + ``check_hostname=True``).
    """
    verify_internal = os.environ.get("AITHER_VERIFY_INTERNAL_TLS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if verify_internal:
        return ssl.create_default_context()
    if url is not None:
        try:
            parsed = urllib.parse.urlparse(url)
            hostname = parsed.hostname
        except ValueError:
            return ssl.create_default_context()
        if not _is_loopback_host(hostname):
            return ssl.create_default_context()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _ssl_context_for_url(url: str) -> ssl.SSLContext | None:
    """Return an SSLContext suited to *url* (None for non-HTTPS schemes).

    Enforces strict default TLS verification (``CERT_REQUIRED`` + ``check_hostname=True``)
    for ALL non-loopback HTTPS URLs (including subdomain spoofs, IPv4-mapped IPv6,
    malformed IPv6 URLs, and CGNAT/LAN IPs).
    """
    try:
        parsed = urllib.parse.urlparse(url)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
    except ValueError:
        if isinstance(url, str) and url.strip().lower().startswith("http://"):
            return None
        return ssl.create_default_context()
    if scheme != "https":
        return None
    if _is_loopback_host(hostname):
        return _ssl_context_for_loopback(url)
    return ssl.create_default_context()


def _router_base_candidates() -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for env_key in ("AITHER_ROUTER_URL", "AWROUTER_URL"):
        raw = (os.environ.get(env_key) or "").strip().rstrip("/")
        if raw:
            base = raw.removesuffix("/v1")
            if base and base not in seen:
                seen.add(base)
                out.append(base)
    for cand in ("http://127.0.0.1:8150", "https://127.0.0.1:8150"):
        if cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def _router_request(
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 1.5,
) -> tuple[int, Any, str]:
    """Query local Aither Router (:8150) over HTTP/HTTPS; returns ``(status, data, base_url)``."""
    headers = {"Accept": "application/json"}
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    token = (os.environ.get("AITHER_AUTH_TOKEN") or os.environ.get("AITHER_ROUTER_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for base in _router_base_candidates():
        url = f"{base}{path}"
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            ctx = _ssl_context_for_url(url)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw), base
                except json.JSONDecodeError:
                    return resp.status, raw, base
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8", errors="replace")
                data = json.loads(raw)
            except Exception:
                data = {}
            return exc.code, data, base
        except Exception:
            continue
    return 0, None, ""


def _read_runtime_json(aither_home: Path | None = None) -> dict[str, Any]:
    path = _copilot_runtime_path(aither_home)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_runtime_json(patch: dict[str, Any], aither_home: Path | None = None) -> Path:
    path = _copilot_runtime_path(aither_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_runtime_json(aither_home)
    current.update(patch)
    current["updated_at"] = time.time()
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


@dataclass(frozen=True)
class CopilotSnapshot:
    """Point-in-time view of live awcopilot / OpenCopilot / Fusion Router state."""

    router_online: bool = False
    router_url: str = ""
    preset: str = "balanced"
    exec_mode: str = "chat"
    workflow_id: str = "coding"
    workflow_name: str = "Coding"
    runs: int = 0
    spend_usd: float = 0.0
    saved_vs_copilot_usd: float = 0.0
    local_share_pct: float = 0.0
    ignis_pass_rate: float = 0.0
    tier0_fast_model: str = ""
    tier0_architect_model: str = ""
    tier1_builder_model: str = ""
    tier2_closer_model: str = ""
    kv_format: str = ""
    kv_cached_pct: float = 0.0
    kv_saved_tokens: int = 0
    kv_evicts: int = 0
    kv_shared_pages: int = 0
    kv_pool_gib: float = 0.0
    kv_local_nodes: int = 0
    kv_suffix_preserved: bool = False
    harness_online: bool = False
    harness_sessions: int = 0
    awsh_live_sessions: int = 0
    fetched_at: float = field(default_factory=time.time)

    @property
    def preset_label(self) -> str:
        return _PRESET_LABELS.get(self.preset, self.preset)

    @property
    def mode_label(self) -> str:
        return _MODE_LABELS.get(self.exec_mode, self.exec_mode)

    @property
    def kv_badge(self) -> str:
        """Compact live awzeal KV cache badge for status bars & cockpit."""
        if not self.kv_format and self.kv_saved_tokens <= 0 and self.kv_local_nodes <= 0:
            return ""
        parts: list[str] = []
        fmt = self.kv_format or "kv"
        if self.kv_cached_pct > 0:
            parts.append(f"KV {fmt} {self.kv_cached_pct:.0f}%")
        else:
            parts.append(f"KV {fmt}")
        if self.kv_saved_tokens >= 1000:
            parts.append(f"{self.kv_saved_tokens // 1000}K preserved")
        elif self.kv_saved_tokens > 0:
            parts.append(f"{self.kv_saved_tokens} preserved")
        if self.kv_evicts > 0:
            parts.append(f"{self.kv_evicts} pruned")
        if self.kv_local_nodes > 0:
            parts.append(f"$0×{self.kv_local_nodes}")
        return " · ".join(parts)


def _active_workflow_info(aither_home: Path | None = None) -> tuple[str, str]:
    try:
        from aither_cli.copilot_runtime import CopilotWorkflowRuntime

        rt = CopilotWorkflowRuntime(aither_home=aither_home)
        resolved = rt.resolve()
        return resolved.workflow.id, resolved.workflow.name
    except Exception:
        data = _read_runtime_json(aither_home)
        wid = str(data.get("active_workflow_id") or "coding").strip().lower() or "coding"
        return wid, wid.replace("-", " ").title()


def fetch_copilot_snapshot(
    *,
    aither_home: Path | None = None,
    timeout: float = 0.9,
    include_harness: bool = True,
) -> CopilotSnapshot:
    """Live probe of local :8150 Fusion Router, OpenCopilot workflow runtime, and :8362 harness."""
    rt_json = _read_runtime_json(aither_home)
    wf_id, wf_name = _active_workflow_info(aither_home)

    exec_mode = str(rt_json.get("exec_mode") or "chat").strip().lower()
    if exec_mode not in COPILOT_EXEC_MODES:
        exec_mode = "chat"

    preset = str(rt_json.get("fusion_preset") or "").strip().lower()
    if not preset:
        try:
            from aither_cli.config import load_config

            cfg = load_config()
            preset = str(((cfg.get("fusion") or {}) if isinstance(cfg, dict) else {}).get("preset") or "").strip().lower()
        except Exception:
            preset = ""
    if not preset:
        preset = "balanced"

    router_online = False
    router_url = ""
    tier0_fast = ""
    tier0_arch = ""
    tier1_builder = ""
    tier2_closer = ""
    runs = 0
    spend_usd = 0.0
    saved_usd = 0.0
    local_share = 0.0
    ignis_rate = 0.0
    kv_format = ""
    kv_cached_pct = 0.0
    kv_saved_tokens = 0
    kv_evicts = 0
    kv_shared_pages = 0
    kv_pool_gib = 0.0
    kv_local_nodes = 0
    kv_suffix_preserved = False

    status, pol_data, base = _router_request("/v1/fusion/policy", timeout=timeout)
    if status == 200 and isinstance(pol_data, dict):
        router_online = True
        router_url = base
        pol = pol_data.get("policy") if isinstance(pol_data.get("policy"), dict) else pol_data
        if isinstance(pol, dict):
            live_preset = str(pol.get("preset") or "").strip().lower()
            if live_preset:
                preset = live_preset
            tier0_fast = str(pol.get("tier0_fast_model") or "")
            tier0_arch = str(pol.get("tier0_architect_model") or "")
            tier1_builder = str(pol.get("tier1_builder_model") or "")
            tier2_closer = str(pol.get("tier2_closer_model") or "")

        u_status, u_data, _ = _router_request("/v1/fusion/usage", timeout=timeout)
        if u_status == 200 and isinstance(u_data, dict):
            try:
                runs = int(u_data.get("runs") or 0)
            except (TypeError, ValueError):
                runs = 0
            try:
                spend_usd = float(u_data.get("spend_usd") or 0.0)
            except (TypeError, ValueError):
                spend_usd = 0.0
            try:
                saved_usd = float(u_data.get("saved_vs_copilot_usd") or 0.0)
            except (TypeError, ValueError):
                saved_usd = 0.0
            tt = u_data.get("tier_tokens") if isinstance(u_data.get("tier_tokens"), dict) else {}
            try:
                local_share = float(tt.get("local_share_pct") or 0.0)
            except (TypeError, ValueError):
                local_share = 0.0
            try:
                ignis_rate = float(u_data.get("ignis_pass_rate") or 0.0)
            except (TypeError, ValueError):
                ignis_rate = 0.0
            kv_t = u_data.get("kv_telemetry") if isinstance(u_data.get("kv_telemetry"), dict) else {}
            if kv_t:
                kv_format = str(kv_t.get("kv_format") or "").strip()
                try:
                    kv_cached_pct = float(kv_t.get("cached_pct") or 0.0)
                except (TypeError, ValueError):
                    kv_cached_pct = 0.0
                try:
                    kv_saved_tokens = int(kv_t.get("saved_tokens") or 0)
                except (TypeError, ValueError):
                    kv_saved_tokens = 0
                try:
                    kv_evicts = int(kv_t.get("evicts") or 0)
                except (TypeError, ValueError):
                    kv_evicts = 0
                try:
                    kv_shared_pages = int(kv_t.get("shared_page_links") or 0)
                except (TypeError, ValueError):
                    kv_shared_pages = 0
                try:
                    kv_pool_gib = float(kv_t.get("kv_pool_gib") or 0.0)
                except (TypeError, ValueError):
                    kv_pool_gib = 0.0
                try:
                    kv_local_nodes = int(kv_t.get("local_zero_cost_nodes") or 0)
                except (TypeError, ValueError):
                    kv_local_nodes = 0
                kv_suffix_preserved = bool(kv_t.get("suffix_preserved"))

    harness_online = False
    harness_sessions = 0
    if include_harness:
        try:
            from aither_cli.awdesk_bridge import fetch_harness_status

            hstat = fetch_harness_status()
            harness_online = bool(hstat.get("online"))
            harness_sessions = int(hstat.get("sessions") or 0)
        except Exception:
            pass

    awsh_live = len(list_awsh_sessions(aither_home=aither_home))

    snap = CopilotSnapshot(
        router_online=router_online,
        router_url=router_url,
        preset=preset,
        exec_mode=exec_mode,
        workflow_id=wf_id,
        workflow_name=wf_name,
        runs=runs,
        spend_usd=spend_usd,
        saved_vs_copilot_usd=saved_usd,
        local_share_pct=local_share,
        ignis_pass_rate=ignis_rate,
        tier0_fast_model=tier0_fast,
        tier0_architect_model=tier0_arch,
        tier1_builder_model=tier1_builder,
        tier2_closer_model=tier2_closer,
        kv_format=kv_format,
        kv_cached_pct=kv_cached_pct,
        kv_saved_tokens=kv_saved_tokens,
        kv_evicts=kv_evicts,
        kv_shared_pages=kv_shared_pages,
        kv_pool_gib=kv_pool_gib,
        kv_local_nodes=kv_local_nodes,
        kv_suffix_preserved=kv_suffix_preserved,
        harness_online=harness_online,
        harness_sessions=harness_sessions,
        awsh_live_sessions=awsh_live,
    )
    if aither_home is None:
        with _CACHE_LOCK:
            global _SNAPSHOT_CACHE
            _SNAPSHOT_CACHE = (time.monotonic(), snap)
    return snap


def get_cached_copilot_snapshot(
    *,
    max_age_s: float = 5.0,
    trigger_refresh: bool = True,
    on_updated: Any = None,
) -> CopilotSnapshot:
    """Return cached ``CopilotSnapshot`` without blocking the UI thread; refreshes asynchronously when stale."""
    global _REFRESH_IN_FLIGHT
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _SNAPSHOT_CACHE
        stale = cached is None or (now - cached[0]) > max_age_s
        should_spawn = stale and trigger_refresh and not _REFRESH_IN_FLIGHT
        if should_spawn:
            _REFRESH_IN_FLIGHT = True
        snap = cached[1] if cached is not None else CopilotSnapshot()

    if should_spawn:
        def _bg() -> None:
            global _REFRESH_IN_FLIGHT
            try:
                fetch_copilot_snapshot(timeout=0.8, include_harness=True)
                if callable(on_updated):
                    on_updated()
            except Exception:
                pass
            finally:
                with _CACHE_LOCK:
                    _REFRESH_IN_FLIGHT = False

        threading.Thread(target=_bg, name="awcopilot-refresh", daemon=True).start()
    return snap


def set_copilot_preset(
    preset: str,
    *,
    max_task_usd: float | None = None,
    aither_home: Path | None = None,
) -> tuple[bool, str]:
    """Update Fusion preset across config.yaml, local :8150 Router, and ~/.aither/copilot_runtime.json."""
    norm = (preset or "").strip().lower()
    if not norm:
        return False, "Preset name required (byok-starter, sovereign, balanced, max, hybrid-deepseek-neon, fast, local-cpu)"

    from aither_cli.cli_fusion_command import FUSION_PRESETS

    if norm not in FUSION_PRESETS:
        return False, f"Unknown preset '{norm}'. Choose from: {', '.join(FUSION_PRESETS)}"

    caps = {
        "byok-starter": 1.5,
        "sovereign": 0.0,
        "fast": 0.0,
        "local-cpu": 0.0,
        "balanced": 1.5,
        "hybrid-deepseek-neon": 1.0,
        "max": 5.0,
    }
    cap = caps.get(norm, 1.5) if max_task_usd is None else float(max_task_usd)

    # 1. Persist to config.yaml when running against default home.
    if aither_home is None:
        try:
            from aither_cli.config import load_config, save_config

            cfg = load_config()
            if isinstance(cfg, dict):
                fusion_cfg = cfg.setdefault("fusion", {})
                if isinstance(fusion_cfg, dict):
                    fusion_cfg["preset"] = norm
                    fusion_cfg["tiers"] = dict(FUSION_PRESETS[norm])
                    fusion_cfg["max_task_usd"] = cap
                    save_config(cfg)
        except Exception:
            pass

    # 2. Push to local :8150 Aither Router so awcopilot sidepanel & other agents see it immediately.
    router_synced = False
    status, _, _ = _router_request(
        "/v1/fusion/policy",
        method="PUT",
        payload={
            "workspace_id": "ws_default",
            "preset": norm,
            "max_task_usd": cap,
            "apply_preset_defaults": True,
        },
        timeout=1.5,
    )
    if status in (200, 201):
        router_synced = True
    else:
        try:
            from aither_cli.cli_fusion_command import _sync_fusion_policy_to_router

            router_synced = bool(_sync_fusion_policy_to_router({"preset": norm, "tiers": dict(FUSION_PRESETS[norm])}))
        except Exception:
            router_synced = False

    # 3. Sync shared ~/.aither/copilot_runtime.json.
    try:
        _write_runtime_json({"fusion_preset": norm, "max_task_usd": cap}, aither_home=aither_home)
    except Exception:
        pass

    # Refresh cache immediately in default mode.
    if aither_home is None:
        with _CACHE_LOCK:
            global _SNAPSHOT_CACHE
            _SNAPSHOT_CACHE = None

    sync_note = " (synced live to :8150 + awcopilot)" if router_synced else " (saved locally; :8150 offline)"
    return True, f"Copilot preset -> {_PRESET_LABELS.get(norm, norm)} [{norm}]{sync_note}"


def cycle_copilot_preset(current: str | None = None, *, aither_home: Path | None = None) -> tuple[bool, str, str]:
    """Cycle to the next preset in ``COPILOT_PRESET_CYCLE`` and sync live."""
    cur = (current or "").strip().lower()
    if not cur:
        cur = get_cached_copilot_snapshot(trigger_refresh=False).preset
    try:
        idx = COPILOT_PRESET_CYCLE.index(cur)
        nxt = COPILOT_PRESET_CYCLE[(idx + 1) % len(COPILOT_PRESET_CYCLE)]
    except ValueError:
        nxt = COPILOT_PRESET_CYCLE[0]
    ok, msg = set_copilot_preset(nxt, aither_home=aither_home)
    return ok, nxt, msg


def set_copilot_exec_mode(mode: str, *, aither_home: Path | None = None) -> tuple[bool, str]:
    """Switch awcopilot execution mode (``chat`` | ``agent_do`` | ``code_fix``)."""
    aliases = {
        "chat": "chat",
        "agent": "agent_do",
        "agentdo": "agent_do",
        "agent_do": "agent_do",
        "do": "agent_do",
        "codefix": "code_fix",
        "code_fix": "code_fix",
        "fix": "code_fix",
        "code": "code_fix",
    }
    norm = aliases.get((mode or "").strip().lower(), "")
    if norm not in COPILOT_EXEC_MODES:
        return False, f"Unknown mode '{mode}'. Choose from: chat, agent_do (AgentDo), code_fix (CodeFix)"
    _write_runtime_json({"exec_mode": norm}, aither_home=aither_home)
    if aither_home is None:
        with _CACHE_LOCK:
            global _SNAPSHOT_CACHE
            _SNAPSHOT_CACHE = None
    return True, f"Copilot mode -> {_MODE_LABELS[norm]} ({norm})"


def cycle_copilot_exec_mode(current: str | None = None, *, aither_home: Path | None = None) -> tuple[bool, str, str]:
    cur = (current or "").strip().lower()
    if not cur:
        cur = get_cached_copilot_snapshot(trigger_refresh=False).exec_mode
    try:
        idx = COPILOT_EXEC_MODES.index(cur)
        nxt = COPILOT_EXEC_MODES[(idx + 1) % len(COPILOT_EXEC_MODES)]
    except ValueError:
        nxt = COPILOT_EXEC_MODES[0]
    ok, msg = set_copilot_exec_mode(nxt, aither_home=aither_home)
    return ok, nxt, msg


def set_copilot_workflow(workflow_id: str, *, aither_home: Path | None = None) -> tuple[bool, str]:
    """Activate an OpenCopilot multi-agent workflow plugin via ``CopilotWorkflowRuntime``."""
    try:
        from aither_cli.copilot_runtime import CopilotWorkflowRuntime, WorkflowEntitlementError, WorkflowNotFoundError

        rt = CopilotWorkflowRuntime(aither_home=aither_home)
        resolved = rt.use(workflow_id)
        for k, v in resolved.to_env().items():
            os.environ[k] = v
        if aither_home is None:
            with _CACHE_LOCK:
                global _SNAPSHOT_CACHE
                _SNAPSHOT_CACHE = None
        return True, f"Copilot workflow -> {resolved.workflow.name} ({resolved.workflow.id} · {resolved.fusion_route})"
    except WorkflowEntitlementError as exc:
        return False, str(exc)
    except WorkflowNotFoundError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"Failed to switch workflow: {exc}"


def run_copilot_fusion(
    task: str,
    *,
    mode: str = "agent_do",
    preset: str | None = None,
    workspace_id: str = "ws_default",
    timeout: float = 120.0,
) -> tuple[bool, dict[str, Any]]:
    """Invoke local :8150 ``POST /v1/fusion/run`` directly (same contract as awcopilot AgentDo/CodeFix)."""
    clean_task = (task or "").strip()
    if not clean_task:
        return False, {"error": "Task prompt is required"}
    api_mode = "code_edit" if mode in {"code_fix", "code_edit", "fix"} else "agent_do"
    eff_preset = (preset or get_cached_copilot_snapshot(trigger_refresh=False).preset or "balanced").strip().lower()
    status, data, base = _router_request(
        f"/v1/fusion/run?workspace_id={urllib.parse.quote(workspace_id)}",
        method="POST",
        payload={
            "task": clean_task,
            "mode": api_mode,
            "preset": eff_preset,
            "workspace_id": workspace_id,
            "surface": "awsh",
            "enable_neurons": True,
            "enable_mcts_checkpoints": True,
        },
        timeout=timeout,
    )
    if status == 200 and isinstance(data, dict):
        with _CACHE_LOCK:
            global _SNAPSHOT_CACHE
            _SNAPSHOT_CACHE = None
        return True, {**data, "router_url": base}
    err = ""
    if isinstance(data, dict):
        err = str(data.get("error") or data.get("detail") or "")
    if not err:
        err = f":8150 /v1/fusion/run failed (HTTP {status})" if status else "Local Aither Router (:8150) unreachable"
    return False, {"error": err, "status": status}


# ── Live awsh <-> awdk (:8362) <-> awcopilot session registry & inbox ────────

def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil
        return bool(psutil.pid_exists(pid))
    except ImportError:
        if os.name == "nt":
            return False
        try:
            os.kill(pid, 0)  # windows-footgun: ok — guarded by os.name != "nt" fallback when psutil is absent
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False


def _safe_sid(session_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in (session_id or "").strip())[:96]


def session_state_path(session_id: str, *, aither_home: Path | None = None) -> Path:
    return awsh_sessions_dir(aither_home) / f"{_safe_sid(session_id)}.json"


def session_inbox_path(session_id: str, *, aither_home: Path | None = None) -> Path:
    return awsh_sessions_dir(aither_home) / f"{_safe_sid(session_id)}.inbox.jsonl"


def publish_awsh_session(
    *,
    session_id: str,
    title: str = "",
    cwd: str = "",
    model: str = "",
    status: str = "idle",
    tabs: list[dict[str, Any]] | None = None,
    copilot_preset: str = "",
    copilot_mode: str = "",
    workflow_id: str = "",
    transcript_path: str = "",
    pid: int | None = None,
    aither_home: Path | None = None,
) -> Path | None:
    """Publish a live ``aither`` / ``awsh`` TUI session heartbeat for ``:8362`` & ``awcopilot``."""
    sid = (session_id or "").strip()
    if not sid:
        return None
    sdir = awsh_sessions_dir(aither_home)
    try:
        sdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    target = session_state_path(sid, aither_home=aither_home)
    inbox = session_inbox_path(sid, aither_home=aither_home)
    payload = {
        "sessionId": sid,
        "id": sid,
        "pid": os.getpid() if pid is None else int(pid),
        "title": (title or f"aither:{sid[:10]}").strip(),
        "cwd": cwd or os.getenv("TERMINAL_CWD") or os.getcwd(),
        "model": model or "",
        "status": status or "idle",
        "harness": "awsh",
        "harnessLabel": "Aither TUI (awsh)",
        "entrypoint": "awsh-tui",
        "tabs": list(tabs or []),
        "tabsCount": len(tabs or []) or 1,
        "copilotPreset": copilot_preset or "",
        "copilotMode": copilot_mode or "",
        "workflowId": workflow_id or "",
        "transcriptPath": transcript_path or "",
        "inboxPath": str(inbox),
        "updatedTs": time.time(),
    }
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, target)
        return target
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def unpublish_awsh_session(session_id: str, *, aither_home: Path | None = None) -> None:
    sid = (session_id or "").strip()
    if not sid:
        return
    for p in (
        session_state_path(sid, aither_home=aither_home),
        session_inbox_path(sid, aither_home=aither_home),
    ):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def list_awsh_sessions(
    *,
    aither_home: Path | None = None,
    max_age_seconds: float = 3600.0,
    prune_dead: bool = True,
) -> list[dict[str, Any]]:
    """Return live ``aither`` TUI sessions published under ``~/.aither/awsh_sessions/``."""
    sdir = awsh_sessions_dir(aither_home)
    if not sdir.is_dir():
        return []
    now = time.time()
    out: list[dict[str, Any]] = []
    for path in sorted(sdir.glob("*.json")):
        if path.name.endswith(".tmp"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pid = int(data.get("pid") or 0)
        updated = float(data.get("updatedTs") or 0.0)
        dead = (pid > 0 and not _pid_alive(pid)) or (updated and (now - updated) > max_age_seconds)
        if dead:
            if prune_dead:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            continue
        out.append(data)
    out.sort(key=lambda item: float(item.get("updatedTs") or 0.0), reverse=True)
    return out


def send_to_awsh_session(
    session_id: str,
    text: str,
    *,
    sender: str = "awcopilot",
    aither_home: Path | None = None,
) -> tuple[bool, str]:
    """Queue a steer message into a live ``aither`` TUI session's inbox."""
    clean = (text or "").strip()
    if not clean:
        return False, "Empty message"
    state_p = session_state_path(session_id, aither_home=aither_home)
    if not state_p.is_file():
        return False, f"awsh session {session_id} is not active"
    inbox = session_inbox_path(session_id, aither_home=aither_home)
    entry = {"ts": time.time(), "sender": sender, "text": clean}
    try:
        inbox.parent.mkdir(parents=True, exist_ok=True)
        with inbox.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        return True, f"Delivered to awsh session {session_id[:12]}"
    except OSError as exc:
        return False, f"Failed writing inbox: {exc}"


def drain_awsh_inbox(session_id: str, *, aither_home: Path | None = None) -> list[dict[str, Any]]:
    """Atomically drain any incoming steer messages sent from ``awcopilot`` or another session."""
    sid = (session_id or "").strip()
    if not sid:
        return []
    inbox = session_inbox_path(sid, aither_home=aither_home)
    if not inbox.is_file():
        return []
    tmp = inbox.with_name(f"{inbox.name}.draining.{os.getpid()}")
    try:
        os.replace(inbox, tmp)
    except OSError:
        return []
    messages: list[dict[str, Any]] = []
    try:
        for line in tmp.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict) and str(obj.get("text") or "").strip():
                    messages.append(obj)
            except ValueError:
                continue
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return messages
