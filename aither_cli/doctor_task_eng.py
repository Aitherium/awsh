"""Doctor check for Task Engineering operating modes, zero-GPU ``byok-starter``, egress guard, and MCP surfaces."""

from __future__ import annotations

import os
from pathlib import Path

from aither_cli.doctor_report import Finding, check_info, check_ok, check_warn, doctor_check


@doctor_check("Task Engineering check", "(could not inspect: {e})")
def _check_task_engineering(should_fix: bool, f: Finding) -> None:
    """Audit Task Engineering mode, zero-GPU ``byok-starter`` vault hygiene, egress guard, and MCP surfaces."""
    from aither_cli.config import load_config
    from aither_cli.mode_cmd import (
        TASK_ENGINEERING_MCP_ENDPOINTS,
        get_active_mode_state,
        get_byok_starter_status,
    )

    cfg = load_config() or {}
    mode_state = get_active_mode_state(cfg)
    byok = get_byok_starter_status(cfg)

    # 1. Active Task Engineering operating mode
    if mode_state["mode"]:
        check_ok(
            f"Operating mode: {mode_state['mode']}",
            f"(pack={mode_state['pack']}, preset={mode_state['preset']})",
        )
    else:
        check_ok(
            "Task Engineering modes available",
            "(business-desk, iris-studio, engineering-team — select via `awsh mode use <mode>`)",
        )

    # 2. Zero-GPU byok-starter readiness (masked provider names only — NEVER raw keys)
    ready_provs = byok["ready_providers"]
    ext_secrets = byok["external_secret_backends"]
    if ready_provs:
        check_ok(
            "byok-starter (zero-GPU frontier BYOK)",
            f"(ready: {', '.join(ready_provs)}; active preset={byok['active_preset']})",
        )
    elif ext_secrets:
        check_ok(
            "byok-starter (zero-GPU frontier BYOK via external secrets)",
            f"(backends: {', '.join(ext_secrets)}; active preset={byok['active_preset']})",
        )
    else:
        check_warn(
            "byok-starter (zero-GPU frontier BYOK)",
            "(no frontier API key detected yet — optional if running sovereign local)",
        )
        check_info(
            "Add a key anytime: `awsh fusion key anthropic|openai|google|deepseek` or `adk quickstart --cloud`"
        )

    # 3. ~/.aither/provider_keys.json 0600 permissions audit
    pk_info = byok["provider_keys_file"]
    if pk_info["exists"]:
        if pk_info["secure_perms"]:
            count = len(pk_info["providers"])
            check_ok(
                "~/.aither/provider_keys.json",
                f"(mode={pk_info['mode_octal']}, {count} masked provider(s))",
            )
        elif should_fix and os.name != "nt":
            try:
                os.chmod(Path(pk_info["path"]), 0o600)
                check_ok("~/.aither/provider_keys.json", "(repaired permissions to 0600)")
                f.fixed += 1
            except OSError as exc:
                check_warn("~/.aither/provider_keys.json permissions", f"(chmod 0600 failed: {exc})")
                f.manual_issues.append(f"Restrict permissions on {pk_info['path']}: chmod 600 {pk_info['path']}")
        else:
            check_warn(
                "~/.aither/provider_keys.json permissions too open",
                f"(mode={pk_info['mode_octal']}, expected 0600)",
            )
            f.issues.append(f"Tighten permissions on {pk_info['path']} (`awsh doctor --fix` or `chmod 600`)")

    # 4. awsh egress iron-proxy guard (informational — keeps BYOK keys out of prompts)
    egress = byok["egress_guard"]
    if egress["running"]:
        check_ok("awsh egress (iron-proxy firewall)", "(running — BYOK keys injected outside prompt context)")
    elif egress["enabled"]:
        check_warn("awsh egress (iron-proxy firewall)", "(configured but stopped — run `awsh egress start`)")
    else:
        check_ok("awsh egress (iron-proxy firewall)", "(optional — enable with `awsh egress setup` for zero-key-leak sandboxes)")

    # 5. MCP surfaces + turnkey onboarding
    configured_mcp = cfg.get("mcp_servers") if isinstance(cfg.get("mcp_servers"), dict) else {}
    ep_urls = ", ".join(ep["url"] for ep in TASK_ENGINEERING_MCP_ENDPOINTS.values())
    check_ok(
        f"MCP surfaces ({len(configured_mcp)} configured in config.yaml)",
        "(Task Engineering catalog: mcp.aitherium.com, iris.a30.run/mcp, openaw.org/mcp, opencopilot.dev/mcp)",
    )
    check_info(f"Copy-paste .mcp.json: `awsh mcp snippet`  |  Self-host: `adk mcp deploy --dry-run` ({ep_urls})")
