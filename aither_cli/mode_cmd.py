"""Task Engineering operating modes & zero-GPU BYOK preset CLI (``awsh mode`` / ``awsh preset``).

Task Engineering = Agent Harness (Tools, Memory, Security, Approvals, Workflows)
                   + Model (BYOK Frontier or Sovereign Local).

Provides:
- ``awsh mode list|show|use|mcp-json <business-desk|iris-studio|engineering-team>``
- ``awsh preset list|show|use <byok-starter|balanced|sovereign|...>``
- Masked BYOK readiness inspection from ``~/.aither/provider_keys.json``, env,
  ``awsh secrets``, and ``awsh egress`` iron-proxy guard status — NEVER prints raw keys.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from aither_cli.colors import Colors, color

# ---------------------------------------------------------------------------
# Canonical Task Engineering MCP Endpoints
# ---------------------------------------------------------------------------

TASK_ENGINEERING_MCP_ENDPOINTS: dict[str, dict[str, str]] = {
    "aitherium": {
        "name": "aitherium",
        "label": "Aitherium MCP Gateway",
        "url": "https://mcp.aitherium.com/mcp",
        "transport": "streamable-http",
        "auth": "oauth",
    },
    "iris-studio": {
        "name": "iris-studio",
        "label": "Iris × Eusyra Studio MCP",
        "url": "https://iris.a30.run/mcp",
        "transport": "streamable-http",
        "auth": "optional-byok",
    },
    "openaw": {
        "name": "openaw",
        "label": "openAW Workspace MCP",
        "url": "https://www.openaw.org/mcp",
        "transport": "streamable-http",
        "auth": "oauth",
    },
    "opencopilot": {
        "name": "opencopilot",
        "label": "OpenCopilot Dev MCP",
        "url": "https://opencopilot.dev/mcp",
        "transport": "streamable-http",
        "auth": "oauth",
    },
}

# ---------------------------------------------------------------------------
# Canonical Task Engineering Operating Modes
# ---------------------------------------------------------------------------

TASK_ENGINEERING_MODES: dict[str, dict[str, Any]] = {
    "business-desk": {
        "id": "business-desk",
        "label": "Business Desk",
        "pack": "mode-business-desk",
        "recommended_preset": "byok-starter",
        "supported_presets": ("byok-starter", "balanced", "sovereign"),
        "copilot_workflow": "business-ops",
        "description": (
            "Founder, operator, agency, or SMB desk — CRM, invoicing, mail/calendar, "
            "AitherOne docs, and Decision-Card approvals (BYOK frontier or sovereign local)."
        ),
        "member_packs": (
            "openaw",
            "smb-ops-desk",
            "smb-lead-response",
            "smb-order-intake",
            "smb-invoicing",
            "smb-customer-followup",
            "salescompel",
            "zeroauthy",
            "aither-mail-calendar",
            "aither-brain-mcp",
            "secure-mcp",
        ),
        "mcp_endpoints": ("aitherium", "openaw"),
        "quickstart_commands": (
            "adk pack install mode-business-desk && adk pack enable mode-business-desk",
            "awsh mode use business-desk --preset byok-starter",
            "adk mcp deploy --packs mode-business-desk --dry-run",
        ),
    },
    "iris-studio": {
        "id": "iris-studio",
        "label": "Iris × Eusyra Studio",
        "pack": "mode-iris-eusyra-studio",
        "recommended_preset": "byok-starter",
        "supported_presets": ("byok-starter", "balanced", "sovereign"),
        "copilot_workflow": "creative-studio",
        "description": (
            "Creator studio for art, music, music videos, 3D avatars, and DarkMatter films "
            "via BYOK (Gemini/OpenAI/Claude) or sovereign local GPU."
        ),
        "member_packs": (
            "iris-studio",
            "persona",
            "aither-brain-mcp",
            "secure-mcp",
        ),
        "mcp_endpoints": ("iris-studio", "aitherium", "openaw"),
        "quickstart_commands": (
            "adk pack install mode-iris-eusyra-studio && adk pack enable mode-iris-eusyra-studio",
            "awsh mode use iris-studio --preset byok-starter",
            "adk mcp deploy --packs mode-iris-eusyra-studio --dry-run",
        ),
    },
    "engineering-team": {
        "id": "engineering-team",
        "label": "Full Engineering Team",
        "pack": "mode-engineering-team",
        "recommended_preset": "balanced",
        "supported_presets": ("byok-starter", "balanced", "sovereign", "max"),
        "copilot_workflow": "coding",
        "description": (
            "Multi-agent engineering harness — OpenCopilot coding router, specs, browser QA, "
            "autonomous security patching, and edge deploys (zero-GPU BYOK or local Fusion)."
        ),
        "member_packs": (
            "opencopilot-dev",
            "fusion-coding",
            "app-factory",
            "awpatch",
            "microsec_playbook",
            "deep-research",
            "aitherbrowser",
            "aither-brain-mcp",
            "secure-mcp",
        ),
        "mcp_endpoints": ("opencopilot", "aitherium", "openaw", "iris-studio"),
        "quickstart_commands": (
            "adk pack install mode-engineering-team && adk pack enable mode-engineering-team",
            "awsh mode use engineering-team --preset byok-starter",
            "adk mcp deploy --packs mode-engineering-team --dry-run",
        ),
    },
}

_PACK_SLUG_ALIASES: dict[str, str] = {
    "opencopilot.dev": "opencopilot-dev",
    "mode.business-desk": "mode-business-desk",
    "mode.iris-eusyra-studio": "mode-iris-eusyra-studio",
    "mode.engineering-team": "mode-engineering-team",
}


def normalize_pack_slug(slug: str) -> str:
    """Normalize legacy dotted pack slugs to canonical hyphenated catalog slugs."""
    cleaned = str(slug or "").strip()
    return _PACK_SLUG_ALIASES.get(cleaned.lower(), cleaned)


def ensure_mode_pack_enabled(
    pack_slug: str,
    *,
    auto_install: bool = True,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Ensure a mode pack is installed before enabling it via ``adk``.

    Never crashes if ``adk`` is absent on PATH; returns a structured status dict
    with an actionable fallback command.
    """
    pack = normalize_pack_slug(pack_slug)
    cmd_hint = f"adk pack install {pack} && adk pack enable {pack}"
    adk_bin = shutil.which("adk")
    if not adk_bin:
        return {
            "ok": False,
            "pack": pack,
            "installed": False,
            "enabled": False,
            "adk_available": False,
            "error": f"`adk` CLI not found on PATH. Install `awdk`, then run: {cmd_hint}",
            "command": cmd_hint,
        }

    installed_locally = (_aither_shared_dir() / "packs" / pack).exists()
    did_install = False

    if not installed_locally and auto_install:
        try:
            inst = subprocess.run(
                [adk_bin, "pack", "install", pack],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "ok": False,
                "pack": pack,
                "installed": False,
                "enabled": False,
                "adk_available": True,
                "error": str(exc),
                "command": cmd_hint,
            }
        if inst.returncode != 0:
            detail = (inst.stderr or inst.stdout or f"adk pack install {pack} exited {inst.returncode}").strip()
            return {
                "ok": False,
                "pack": pack,
                "installed": False,
                "enabled": False,
                "adk_available": True,
                "error": detail,
                "command": cmd_hint,
            }
        did_install = True

    try:
        en = subprocess.run(
            [adk_bin, "pack", "enable", pack],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "pack": pack,
            "installed": installed_locally or did_install,
            "enabled": False,
            "adk_available": True,
            "error": str(exc),
            "command": cmd_hint,
        }

    if en.returncode != 0 and auto_install and not did_install:
        try:
            inst_retry = subprocess.run(
                [adk_bin, "pack", "install", pack],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if inst_retry.returncode == 0:
                did_install = True
                en = subprocess.run(
                    [adk_bin, "pack", "enable", pack],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
        except (OSError, subprocess.SubprocessError):
            pass

    err_detail = "" if en.returncode == 0 else (en.stderr or en.stdout or f"adk pack enable {pack} exited {en.returncode}").strip()
    return {
        "ok": en.returncode == 0,
        "pack": pack,
        "installed": installed_locally or did_install or en.returncode == 0,
        "enabled": en.returncode == 0,
        "adk_available": True,
        "error": err_detail,
        "command": cmd_hint,
    }

_MODE_ALIASES: dict[str, str] = {
    "business-desk": "business-desk",
    "mode-business-desk": "business-desk",
    "mode.business-desk": "business-desk",
    "business": "business-desk",
    "business-ops": "business-desk",
    "smb": "business-desk",
    "iris-studio": "iris-studio",
    "mode-iris-eusyra-studio": "iris-studio",
    "mode.iris-eusyra-studio": "iris-studio",
    "iris-eusyra-studio": "iris-studio",
    "iris": "iris-studio",
    "studio": "iris-studio",
    "creator": "iris-studio",
    "creative-studio": "iris-studio",
    "engineering-team": "engineering-team",
    "mode-engineering-team": "engineering-team",
    "mode.engineering-team": "engineering-team",
    "engineering": "engineering-team",
    "eng": "engineering-team",
    "dev": "engineering-team",
    "coding": "engineering-team",
}

BYOK_FRONTIER_PROVIDERS: tuple[tuple[str, str, str], ...] = (
    ("anthropic", "Claude (Anthropic)", "ANTHROPIC_API_KEY"),
    ("openai", "GPT (OpenAI)", "OPENAI_API_KEY"),
    ("google", "Gemini (Google)", "GEMINI_API_KEY"),
    ("deepseek", "DeepSeek", "DEEPSEEK_API_KEY"),
    ("openrouter", "OpenRouter", "OPENROUTER_API_KEY"),
)

PRESET_DESCRIPTIONS: dict[str, dict[str, Any]] = {
    "byok-starter": {
        "label": "BYOK Starter (Zero-GPU Laptop)",
        "require_local_gpu": False,
        "allow_cloud_egress": True,
        "description": (
            "Zero local GPU required — bring your own frontier API key "
            "(Claude, GPT, Gemini, DeepSeek, or OpenRouter) with awsh harness, "
            "mode packs, and egress iron-proxy guard."
        ),
    },
    "balanced": {
        "label": "Balanced Fusion (Local-First + Frontier)",
        "require_local_gpu": False,
        "allow_cloud_egress": True,
        "description": "Local fast tier + frontier architect/builder/closer escalation ($1.50/task cap).",
    },
    "sovereign": {
        "label": "Sovereign Local ($0/task, Zero Cloud Egress)",
        "require_local_gpu": True,
        "allow_cloud_egress": False,
        "description": "100% local AitherZeal / AitherBits / AitherApex inference with zero cloud egress.",
    },
    "max": {
        "label": "Frontier Max (Multi-Tier Frontier)",
        "require_local_gpu": False,
        "allow_cloud_egress": True,
        "description": "Full frontier multi-tier escalation across DeepSeek, Claude, and Gemini.",
    },
    "fast": {
        "label": "Fast Compact ($0 Local 4B)",
        "require_local_gpu": False,
        "allow_cloud_egress": False,
        "description": "Low-latency local 4B edge tier ($0.00, zero cloud egress).",
    },
    "local-cpu": {
        "label": "Local CPU / Edge ($0 Serialized)",
        "require_local_gpu": False,
        "allow_cloud_egress": False,
        "description": "CPU/edge-only local inference ($0.00, zero cloud egress).",
    },
    "hybrid-deepseek-neon": {
        "label": "Hybrid Local + DeepSeek + Gemini Neon",
        "require_local_gpu": False,
        "allow_cloud_egress": True,
        "description": "Local fast tier + DeepSeek Flash builder + Gemini 4 Neon closer.",
    },
    "cloud-byok": {
        "label": "Cloud BYOK (DeepSeek + Gemini)",
        "require_local_gpu": False,
        "allow_cloud_egress": True,
        "description": "Cloud-only BYOK preset routed via DeepSeek and Gemini keys.",
    },
}


# ---------------------------------------------------------------------------
# Resolution & State Helpers
# ---------------------------------------------------------------------------


def resolve_mode_id(raw: str | None) -> str | None:
    """Resolve a canonical mode ID or alias (e.g. ``mode-engineering-team`` -> ``engineering-team``)."""
    key = str(raw or "").strip().lower()
    if not key:
        return None
    return _MODE_ALIASES.get(key)


def _aither_shared_dir() -> Path:
    from aither_cli.aither_connect import _aither_dir

    return _aither_dir()


def _mode_state_file() -> Path:
    return _aither_shared_dir() / "task_engineering_mode.json"


def _provider_keys_path() -> Path:
    return _aither_shared_dir() / "provider_keys.json"


def _inspect_provider_keys_file() -> dict[str, Any]:
    """Read ONLY provider key names + file mode from ``~/.aither/provider_keys.json``.

    NEVER returns or logs any secret values.
    """
    path = _provider_keys_path()
    info: dict[str, Any] = {
        "path": str(path),
        "exists": False,
        "mode_octal": None,
        "secure_perms": True,
        "providers": [],
    }
    if not path.is_file():
        return info
    info["exists"] = True
    try:
        st = path.stat()
        perm = stat.S_IMODE(st.st_mode)
        info["mode_octal"] = f"{perm:04o}"
        if os.name != "nt":
            info["secure_perms"] = (perm & 0o077) == 0
    except OSError:
        pass
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            present = sorted(
                str(k).strip().lower()
                for k, v in raw.items()
                if isinstance(k, str) and isinstance(v, str) and v.strip()
            )
            info["providers"] = present
    except (OSError, ValueError):
        pass
    return info


def _inspect_external_secrets(config: dict[str, Any]) -> list[str]:
    """Return enabled external secret managers configured via ``awsh secrets``."""
    secrets_cfg = config.get("secrets") if isinstance(config.get("secrets"), dict) else {}
    enabled: list[str] = []
    for name in ("bitwarden", "onepassword", "protonpass"):
        entry = secrets_cfg.get(name)
        if isinstance(entry, dict) and entry.get("enabled"):
            enabled.append(name)
    return enabled


def _inspect_egress_guard(config: dict[str, Any]) -> dict[str, Any]:
    """Inspect ``awsh egress`` (iron-proxy) status cleanly without starting processes."""
    proxy_cfg = config.get("proxy") if isinstance(config.get("proxy"), dict) else {}
    enabled = bool(proxy_cfg.get("enabled", False))
    running = False
    listening = False
    binary_installed = False
    try:
        from agent.proxy_sources import iron_proxy as ip

        binary_installed = ip.find_iron_proxy(install_if_missing=False) is not None
        st = ip.get_status()
        running = st.pid is not None
        listening = bool(getattr(st, "listening", False))
    except Exception:
        pass
    return {
        "enabled": enabled,
        "running": running,
        "listening": listening,
        "binary_installed": binary_installed,
        "guard_command": "awsh egress setup",
    }


def get_byok_starter_status(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize zero-GPU ``byok-starter`` readiness using masked booleans only.

    Never exposes raw API keys or tokens.
    """
    from aither_cli.aither_connect import get_fusion_provider_status
    from aither_cli.config import load_config

    cfg = config if isinstance(config, dict) else (load_config() or {})
    statuses = get_fusion_provider_status()
    pk_info = _inspect_provider_keys_file()
    secret_backends = _inspect_external_secrets(cfg)
    egress = _inspect_egress_guard(cfg)

    providers: dict[str, dict[str, Any]] = {}
    ready_providers: list[str] = []
    for slug, label, env_var in BYOK_FRONTIER_PROVIDERS:
        st = statuses.get(slug) or {}
        configured = bool(st.get("configured"))
        source = str(st.get("source") or "")
        if slug == "google" and not configured:
            ultra = statuses.get("google-ai-ultra") or {}
            if ultra.get("configured"):
                configured = True
                source = str(ultra.get("source") or "oauth:google-ai-ultra")
        providers[slug] = {
            "label": label,
            "env_var": env_var,
            "configured": configured,
            "source": source,
        }
        if configured:
            ready_providers.append(slug)

    fusion_cfg = cfg.get("fusion") if isinstance(cfg.get("fusion"), dict) else {}
    active_preset = str(fusion_cfg.get("preset") or "balanced").strip().lower()

    return {
        "preset": "byok-starter",
        "active_preset": active_preset,
        "require_local_gpu": False,
        "ready": bool(ready_providers or secret_backends),
        "ready_providers": ready_providers,
        "providers": providers,
        "provider_keys_file": pk_info,
        "external_secret_backends": secret_backends,
        "egress_guard": egress,
    }


def get_active_mode_state(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the active Task Engineering mode state from config.yaml / shared state file."""
    from aither_cli.config import load_config

    cfg = config if isinstance(config, dict) else (load_config() or {})
    te_cfg = cfg.get("task_engineering") if isinstance(cfg.get("task_engineering"), dict) else {}
    mode_id = resolve_mode_id(te_cfg.get("mode"))
    preset = str(te_cfg.get("preset") or "").strip().lower()

    if not mode_id:
        state_file = _mode_state_file()
        if state_file.is_file():
            try:
                loaded = json.loads(state_file.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    mode_id = resolve_mode_id(loaded.get("mode"))
                    if not preset:
                        preset = str(loaded.get("preset") or "").strip().lower()
            except (OSError, ValueError):
                pass

    if not preset:
        fusion_cfg = cfg.get("fusion") if isinstance(cfg.get("fusion"), dict) else {}
        preset = str(fusion_cfg.get("preset") or "").strip().lower()

    spec = TASK_ENGINEERING_MODES.get(mode_id) if mode_id else None
    return {
        "mode": mode_id,
        "label": spec["label"] if spec else None,
        "pack": spec["pack"] if spec else None,
        "preset": preset or (spec["recommended_preset"] if spec else "byok-starter"),
        "mcp_endpoints": [
            TASK_ENGINEERING_MCP_ENDPOINTS[k]
            for k in (spec["mcp_endpoints"] if spec else tuple(TASK_ENGINEERING_MCP_ENDPOINTS))
            if k in TASK_ENGINEERING_MCP_ENDPOINTS
        ],
    }


def build_mcp_client_snippet(mode_id: str | None = None) -> dict[str, Any]:
    """Build a copy-paste ``.mcp.json`` snippet (zero raw secrets) + ``adk mcp deploy`` hint."""
    resolved = resolve_mode_id(mode_id) if mode_id else None
    if resolved and resolved in TASK_ENGINEERING_MODES:
        ep_keys = TASK_ENGINEERING_MODES[resolved]["mcp_endpoints"]
        pack_name = TASK_ENGINEERING_MODES[resolved]["pack"]
    else:
        ep_keys = tuple(TASK_ENGINEERING_MCP_ENDPOINTS.keys())
        pack_name = "mode-engineering-team"

    mcp_servers: dict[str, dict[str, str]] = {}
    for key in ep_keys:
        ep = TASK_ENGINEERING_MCP_ENDPOINTS.get(key)
        if ep:
            mcp_servers[key] = {"type": "http", "url": ep["url"]}

    return {
        "mode": resolved or "all",
        "pack": pack_name,
        "mcp_json": {"mcpServers": mcp_servers},
        "self_deploy_command": f"adk mcp deploy --packs {pack_name} --expose local --dry-run",
        "add_commands": [f"awsh mcp add {k} --preset {k}" for k in ep_keys],
    }


def _mode_detail_dict(mode_id: str, *, active_mode: str | None = None) -> dict[str, Any]:
    spec = TASK_ENGINEERING_MODES[mode_id]
    endpoints = [
        dict(TASK_ENGINEERING_MCP_ENDPOINTS[k])
        for k in spec["mcp_endpoints"]
        if k in TASK_ENGINEERING_MCP_ENDPOINTS
    ]
    return {
        "id": spec["id"],
        "label": spec["label"],
        "active": mode_id == active_mode,
        "pack": spec["pack"],
        "recommended_preset": spec["recommended_preset"],
        "supported_presets": list(spec["supported_presets"]),
        "copilot_workflow": spec["copilot_workflow"],
        "description": spec["description"],
        "member_packs": list(spec["member_packs"]),
        "mcp_endpoints": endpoints,
        "quickstart_commands": list(spec["quickstart_commands"]),
        "mcp_json": build_mcp_client_snippet(mode_id)["mcp_json"],
    }


def apply_task_engineering_mode(
    raw_mode: str,
    *,
    preset: str | None = None,
    apply_mcp: bool = False,
    sync_router: bool = False,
    apply_pack: bool = False,
) -> dict[str, Any]:
    """Activate and persist a Task Engineering operating mode cleanly."""
    from aither_cli.cli_fusion_command import FUSION_PRESETS, _sync_fusion_policy_to_router
    from aither_cli.config import load_config, save_config
    from utils.files import atomic_write_text

    mode_id = resolve_mode_id(raw_mode)
    if not mode_id:
        valid = ", ".join(TASK_ENGINEERING_MODES.keys())
        return {"ok": False, "error": f"Unknown mode {raw_mode!r}. Choose one of: {valid}"}

    spec = TASK_ENGINEERING_MODES[mode_id]
    chosen_preset = str(preset or spec["recommended_preset"]).strip().lower()
    if chosen_preset not in FUSION_PRESETS:
        valid_p = ", ".join(FUSION_PRESETS.keys())
        return {"ok": False, "error": f"Unknown preset {chosen_preset!r}. Choose one of: {valid_p}"}

    config = load_config() or {}
    endpoints = [
        dict(TASK_ENGINEERING_MCP_ENDPOINTS[k])
        for k in spec["mcp_endpoints"]
        if k in TASK_ENGINEERING_MCP_ENDPOINTS
    ]
    te_block = {
        "mode": mode_id,
        "pack": spec["pack"],
        "preset": chosen_preset,
        "copilot_workflow": spec["copilot_workflow"],
        "member_packs": list(spec["member_packs"]),
        "mcp_endpoints": [ep["url"] for ep in endpoints],
    }
    config["task_engineering"] = te_block
    fusion_cfg = {
        "preset": chosen_preset,
        "tiers": dict(FUSION_PRESETS[chosen_preset]),
    }
    config["fusion"] = fusion_cfg

    wired_mcp: list[str] = []
    if apply_mcp:
        mcp_servers = config.get("mcp_servers")
        if not isinstance(mcp_servers, dict):
            mcp_servers = {}
        for ep in endpoints:
            name = ep["name"]
            if name not in mcp_servers:
                mcp_servers[name] = {"url": ep["url"], "enabled": True}
                wired_mcp.append(name)
        config["mcp_servers"] = mcp_servers

    save_config(config)

    state_payload = {
        "schema": "aither.task_engineering.mode/v1",
        **te_block,
    }
    state_file = _mode_state_file()
    state_file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(state_file, json.dumps(state_payload, indent=2) + "\n", mode=0o600)

    router_synced = _sync_fusion_policy_to_router(fusion_cfg) if sync_router else False
    byok = get_byok_starter_status(config)
    pack_status = ensure_mode_pack_enabled(spec["pack"]) if apply_pack else None

    result: dict[str, Any] = {
        "ok": True,
        "mode": mode_id,
        "label": spec["label"],
        "pack": spec["pack"],
        "preset": chosen_preset,
        "member_packs": list(spec["member_packs"]),
        "mcp_endpoints": endpoints,
        "wired_mcp_servers": wired_mcp,
        "router_synced": router_synced,
        "byok_ready": byok["ready"],
        "byok_ready_providers": byok["ready_providers"],
        "state_file": str(state_file),
        "mcp_json": build_mcp_client_snippet(mode_id)["mcp_json"],
    }
    if pack_status is not None:
        result["pack_status"] = pack_status
    return result


# ---------------------------------------------------------------------------
# CLI Formatters & Dispatchers
# ---------------------------------------------------------------------------


def _emit_json(data: Any) -> None:
    print(json.dumps(data, indent=2))


def _print_mode_list(active_mode: str | None, *, emit: Callable[[str], Any] = print) -> None:
    emit("")
    emit(color("  ◈ Task Engineering Modes (Agent Harness + Model)", Colors.CYAN, Colors.BOLD))
    emit(color("  Switch operating mode pack bundle, preset (byok-starter / balanced / sovereign), and MCP endpoints.", Colors.DIM))
    emit("")
    for mode_id, spec in TASK_ENGINEERING_MODES.items():
        marker = color(" *", Colors.GREEN, Colors.BOLD) if mode_id == active_mode else "  "
        tag = color(" [ACTIVE]", Colors.GREEN) if mode_id == active_mode else ""
        eps = ", ".join(TASK_ENGINEERING_MCP_ENDPOINTS[k]["url"] for k in spec["mcp_endpoints"])
        emit(f"{marker} {color(mode_id, Colors.BOLD):<24} {spec['label']}{tag}")
        emit(f"      Pack bundle : {spec['pack']} ({len(spec['member_packs'])} packs)")
        emit(f"      Preset      : {spec['recommended_preset']}  (supports: {', '.join(spec['supported_presets'])})")
        emit(f"      MCP         : {eps}")
        emit(f"      Summary     : {spec['description']}")
    emit("")
    emit(color("  Commands: awsh mode show <mode>  |  awsh mode use <mode> [--preset byok-starter] [--apply-mcp] [--apply-pack]", Colors.DIM))
    emit(color("            awsh mode mcp-json [mode]  |  adk pack install <mode-pack> && adk pack enable <mode-pack>  |  adk mcp deploy --dry-run", Colors.DIM))
    emit("")


def _print_mode_detail(detail: dict[str, Any], byok: dict[str, Any], *, emit: Callable[[str], Any] = print) -> None:
    emit("")
    active_badge = color(" [ACTIVE]", Colors.GREEN, Colors.BOLD) if detail["active"] else ""
    emit(color(f"  ◈ Task Engineering Mode: {detail['id']} — {detail['label']}", Colors.CYAN, Colors.BOLD) + active_badge)
    emit(f"    {detail['description']}")
    emit("")
    emit(f"    Pack Bundle        : {detail['pack']}")
    emit(f"    Member Packs ({len(detail['member_packs']):>2})  : {', '.join(detail['member_packs'])}")
    emit(f"    Recommended Preset : {detail['recommended_preset']}  (options: {', '.join(detail['supported_presets'])})")
    emit(f"    Copilot Workflow   : {detail['copilot_workflow']}")
    ready_str = (
        color("✓ ready (" + ", ".join(byok["ready_providers"]) + ")", Colors.GREEN)
        if byok["ready_providers"]
        else color("○ no BYOK key configured yet (run `awsh fusion key <provider>` or `adk quickstart --cloud`)", Colors.YELLOW)
    )
    emit(f"    Zero-GPU BYOK      : {ready_str}")
    egress = byok["egress_guard"]
    egress_str = (
        color("✓ iron-proxy active", Colors.GREEN)
        if egress["running"]
        else (color("configured (stopped)", Colors.YELLOW) if egress["enabled"] else color("off (optional: `awsh egress setup`)", Colors.DIM))
    )
    emit(f"    Egress Iron-Proxy  : {egress_str}")
    emit("")
    emit(color("    Connected MCP Endpoints:", Colors.CYAN))
    for ep in detail["mcp_endpoints"]:
        emit(f"      • {ep['name']:<12} {ep['url']}  ({ep['label']})")
    emit("")
    emit(color("    Quickstart:", Colors.CYAN))
    for cmd in detail["quickstart_commands"]:
        emit(f"      $ {cmd}")
    emit("")


def _emit_mode_error(err: str, *, as_json: bool) -> int:
    if as_json:
        _emit_json({"ok": False, "error": err})
    else:
        print(color(f"  ✗ {err}", Colors.RED), file=sys.stderr)
    return 2


def cmd_mode(args: Any) -> int:
    """Handler for ``awsh mode <list|show|use|mcp-json>``."""
    action = str(getattr(args, "mode_action", None) or "list").strip().lower()
    as_json = bool(getattr(args, "json", False))
    state = get_active_mode_state()
    active_mode = state["mode"]

    if action in ("list", "ls"):
        rows = [_mode_detail_dict(mid, active_mode=active_mode) for mid in TASK_ENGINEERING_MODES]
        if as_json:
            _emit_json({"ok": True, "active_mode": active_mode, "active_preset": state["preset"], "modes": rows})
            return 0
        _print_mode_list(active_mode)
        return 0

    if action == "show":
        target_raw = getattr(args, "mode_name", None) or active_mode or "engineering-team"
        mode_id = resolve_mode_id(target_raw)
        if not mode_id:
            return _emit_mode_error(f"Unknown mode {target_raw!r}. Choose one of: {', '.join(TASK_ENGINEERING_MODES)}", as_json=as_json)
        detail = _mode_detail_dict(mode_id, active_mode=active_mode)
        byok = get_byok_starter_status()
        if as_json:
            _emit_json({"ok": True, "mode": detail, "byok_starter": byok})
            return 0
        _print_mode_detail(detail, byok)
        if getattr(args, "mcp_json", False):
            print(color("    Copy-paste .mcp.json:", Colors.CYAN))
            print(json.dumps(detail["mcp_json"], indent=2))
            print()
        return 0

    if action in ("mcp-json", "snippet"):
        target_raw = getattr(args, "mode_name", None) or active_mode
        if target_raw and not resolve_mode_id(target_raw):
            return _emit_mode_error(f"Unknown mode {target_raw!r}. Choose one of: {', '.join(TASK_ENGINEERING_MODES)}", as_json=as_json)
        snippet = build_mcp_client_snippet(target_raw)
        if as_json:
            _emit_json({"ok": True, **snippet})
            return 0
        print(json.dumps(snippet["mcp_json"], indent=2))
        print(color(f"\n  # Turnkey self-deployed MCP: {snippet['self_deploy_command']}", Colors.DIM))
        return 0

    if action == "use":
        target_raw = str(getattr(args, "mode_name", "") or "").strip()
        if not target_raw:
            return _emit_mode_error(f"Usage: awsh mode use <{'|'.join(TASK_ENGINEERING_MODES)}>", as_json=as_json)
        preset_override = str(getattr(args, "preset", "") or "").strip() or None
        apply_mcp = bool(getattr(args, "apply_mcp", False))
        sync_router = bool(getattr(args, "sync_router", False))
        apply_pack = bool(getattr(args, "apply_pack", False))
        res = apply_task_engineering_mode(
            target_raw,
            preset=preset_override,
            apply_mcp=apply_mcp,
            sync_router=sync_router,
            apply_pack=apply_pack,
        )
        if as_json:
            _emit_json(res)
            return 0 if res.get("ok") else 2
        if not res.get("ok"):
            print(color(f"  ✗ {res.get('error')}", Colors.RED), file=sys.stderr)
            return 2
        print()
        print(color(f"  ✓ Active Task Engineering mode: {res['mode']} ({res['label']})", Colors.GREEN, Colors.BOLD))
        print(f"    Pack bundle : {res['pack']}  (`adk pack install {res['pack']} && adk pack enable {res['pack']}`)")
        if "pack_status" in res:
            pst = res["pack_status"]
            if pst.get("ok"):
                print(color(f"    Pack enabled: ✓ {pst['pack']}", Colors.GREEN))
            else:
                print(color(f"    Pack status : ○ {pst.get('error') or pst.get('command')}", Colors.YELLOW))
        print(f"    Preset      : {res['preset']}" + (" (synced to :8150)" if res["router_synced"] else ""))
        eps = ", ".join(ep["url"] for ep in res["mcp_endpoints"])
        print(f"    MCP         : {eps}")
        if res["wired_mcp_servers"]:
            print(f"    MCP added   : {', '.join(res['wired_mcp_servers'])}")
        if res["preset"] == "byok-starter" and not res["byok_ready"]:
            print(color("    Tip         : Add a frontier key via `awsh fusion key anthropic|openai|google|deepseek` (zero GPU needed).", Colors.YELLOW))
        print()
        return 0

    print(color(f"  ✗ Unknown mode action {action!r}. Use list|show|use|mcp-json.", Colors.RED), file=sys.stderr)
    return 2


def cmd_preset(args: Any) -> int:
    """Handler for ``awsh preset <list|show|use>`` with first-class zero-GPU ``byok-starter`` support."""
    from aither_cli.cli_fusion_command import FUSION_PRESETS, _normalize_fusion_config, run_fusion_command
    from aither_cli.config import load_config

    action = str(getattr(args, "preset_action", None) or "list").strip().lower()
    as_json = bool(getattr(args, "json", False))
    config = load_config() or {}
    fusion_cfg = _normalize_fusion_config(config)
    active_preset = fusion_cfg["preset"]
    byok = get_byok_starter_status(config)

    if action in ("list", "ls"):
        rows: list[dict[str, Any]] = []
        for pname, tiers in FUSION_PRESETS.items():
            meta = PRESET_DESCRIPTIONS.get(pname, {})
            rows.append({
                "id": pname,
                "label": meta.get("label", pname),
                "active": pname == active_preset,
                "require_local_gpu": bool(meta.get("require_local_gpu", pname == "sovereign")),
                "allow_cloud_egress": bool(meta.get("allow_cloud_egress", pname not in ("sovereign", "fast", "local-cpu"))),
                "description": meta.get("description", ""),
                "tiers": dict(tiers),
            })
        if as_json:
            _emit_json({"ok": True, "active_preset": active_preset, "byok_starter": byok, "presets": rows})
            return 0
        print()
        print(color("  ◈ Task Engineering & Fusion Presets", Colors.CYAN, Colors.BOLD))
        print()
        for row in rows:
            mark = color(" *", Colors.GREEN, Colors.BOLD) if row["active"] else "  "
            gpu_tag = color("[0-GPU BYOK]", Colors.CYAN) if row["id"] == "byok-starter" else (
                color("[Local $0]", Colors.GREEN) if not row["allow_cloud_egress"] else color("[Hybrid/Cloud]", Colors.DIM)
            )
            print(f"{mark} {color(row['id'], Colors.BOLD):<24} {gpu_tag}  {row['label']}")
            if row["description"]:
                print(f"      {color(row['description'], Colors.DIM)}")
        print()
        ready_str = ", ".join(byok["ready_providers"]) if byok["ready_providers"] else "none yet"
        print(f"  BYOK frontier keys (masked): {ready_str}")
        print(color("  Switch preset: awsh preset use byok-starter  |  Details: awsh preset show byok-starter", Colors.DIM))
        print()
        return 0

    if action == "show":
        pname = str(getattr(args, "preset_name", None) or active_preset).strip().lower()
        if pname not in FUSION_PRESETS:
            err = f"Unknown preset {pname!r}. Choose one of: {', '.join(FUSION_PRESETS)}"
            if as_json:
                _emit_json({"ok": False, "error": err})
            else:
                print(color(f"  ✗ {err}", Colors.RED), file=sys.stderr)
            return 2
        meta = PRESET_DESCRIPTIONS.get(pname, {})
        payload = {
            "id": pname,
            "label": meta.get("label", pname),
            "active": pname == active_preset,
            "require_local_gpu": bool(meta.get("require_local_gpu", pname == "sovereign")),
            "allow_cloud_egress": bool(meta.get("allow_cloud_egress", pname not in ("sovereign", "fast", "local-cpu"))),
            "description": meta.get("description", ""),
            "tiers": dict(FUSION_PRESETS[pname]),
            "byok_starter": byok,
        }
        if as_json:
            _emit_json({"ok": True, "preset": payload})
            return 0
        print()
        print(color(f"  ◈ Preset: {pname} — {payload['label']}", Colors.CYAN, Colors.BOLD))
        print(f"    {payload['description']}")
        print(f"    Requires Local GPU : {'yes' if payload['require_local_gpu'] else 'no (zero-GPU laptop ready)'}")
        print(f"    Cloud Egress       : {'allowed (BYOK / iron-proxy guarded)' if payload['allow_cloud_egress'] else 'disabled (sovereign local)'}")
        print("    Tiers:")
        for tier, binding in payload["tiers"].items():
            print(f"      - {tier:<10}: {binding}")
        print("    BYOK Frontier Keys (masked booleans only):")
        for slug, pinfo in byok["providers"].items():
            mark = color("✓", Colors.GREEN) if pinfo["configured"] else color("○", Colors.DIM)
            src = f" ({pinfo['source']})" if pinfo["configured"] and pinfo["source"] else ""
            print(f"      {mark} {slug:<12} {pinfo['label']}{src}")
        print()
        return 0

    if action == "use":
        pname = str(getattr(args, "preset_name", "") or "").strip().lower()
        sync_router = bool(getattr(args, "sync_router", False))
        res = run_fusion_command(
            f"preset {shlex.quote(pname)}",
            emit=(lambda _m: None) if as_json else print,
            sync_router=sync_router,
        )
        if as_json:
            _emit_json(res)
        return 0 if res.get("ok") else 2

    print(color(f"  ✗ Unknown preset action {action!r}. Use list|show|use.", Colors.RED), file=sys.stderr)
    return 2


def run_mode_slash_command(arg: str = "", *, emit: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Interactive ``/mode [list|show <mode>|use <mode> [preset]|mcp-json [mode]]`` handler."""
    out_fn = emit or print
    try:
        tokens = shlex.split(str(arg or "").strip())
    except ValueError:
        tokens = str(arg or "").strip().split()
    sub = tokens[0].lower() if tokens else "list"
    state = get_active_mode_state()

    if sub in ("list", "ls", ""):
        _print_mode_list(state["mode"], emit=out_fn)
        return {"ok": True, "action": "list", "active_mode": state["mode"]}
    if sub == "show":
        target = tokens[1] if len(tokens) > 1 else (state["mode"] or "engineering-team")
        mode_id = resolve_mode_id(target)
        if not mode_id:
            msg = f"Unknown mode {target!r}. Choose: {', '.join(TASK_ENGINEERING_MODES)}"
            out_fn(f"  ✗ {msg}")
            return {"ok": False, "error": msg}
        _print_mode_detail(_mode_detail_dict(mode_id, active_mode=state["mode"]), get_byok_starter_status(), emit=out_fn)
        return {"ok": True, "action": "show", "mode": mode_id}
    if sub == "use":
        if len(tokens) < 2:
            msg = f"Usage: /mode use <{'|'.join(TASK_ENGINEERING_MODES)}> [byok-starter|balanced|sovereign]"
            out_fn(f"  {msg}")
            return {"ok": False, "error": msg}
        preset = tokens[2] if len(tokens) > 2 else None
        res = apply_task_engineering_mode(tokens[1], preset=preset)
        if not res.get("ok"):
            out_fn(f"  ✗ {res.get('error')}")
            return res
        out_fn(f"  ✓ Switched Task Engineering mode to '{res['mode']}' (pack={res['pack']}, preset={res['preset']})")
        return res
    if sub in ("mcp-json", "snippet"):
        target = tokens[1] if len(tokens) > 1 else state["mode"]
        snippet = build_mcp_client_snippet(target)
        out_fn(json.dumps(snippet["mcp_json"], indent=2))
        out_fn(f"  # Turnkey self-hosted MCP: {snippet['self_deploy_command']}")
        return {"ok": True, "action": "mcp-json", **snippet}
    # Convenience: `/mode engineering-team` acts as `/mode show engineering-team`
    if resolve_mode_id(sub):
        mode_id = resolve_mode_id(sub)
        assert mode_id is not None
        _print_mode_detail(_mode_detail_dict(mode_id, active_mode=state["mode"]), get_byok_starter_status(), emit=out_fn)
        return {"ok": True, "action": "show", "mode": mode_id}
    msg = f"Usage: /mode [list | show <mode> | use <{'|'.join(TASK_ENGINEERING_MODES)}> [preset] | mcp-json]"
    out_fn(f"  {msg}")
    return {"ok": False, "error": msg}


def run_preset_slash_command(arg: str = "", *, emit: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Interactive ``/preset [list|show <name>|use <name>]`` handler."""
    from aither_cli.cli_fusion_command import FUSION_PRESETS, run_fusion_command

    out_fn = emit or print
    try:
        tokens = shlex.split(str(arg or "").strip())
    except ValueError:
        tokens = str(arg or "").strip().split()
    if not tokens or tokens[0].lower() in ("list", "ls"):
        return run_fusion_command("presets", emit=out_fn, sync_router=False)
    sub = tokens[0].lower()
    if sub == "use" and len(tokens) >= 2:
        return run_fusion_command(f"preset {shlex.quote(tokens[1])}", emit=out_fn, sync_router=False)
    if sub in FUSION_PRESETS:
        return run_fusion_command(f"preset {shlex.quote(sub)}", emit=out_fn, sync_router=False)
    msg = f"Usage: /preset [list | use <{'|'.join(FUSION_PRESETS)}>]"
    out_fn(f"  {msg}")
    return {"ok": False, "error": msg}
