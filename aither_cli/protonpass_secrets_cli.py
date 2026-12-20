"""CLI handlers for ``aither secrets protonpass ...``.

Like 1Password, the ``pass-cli`` binary is NOT auto-installed: Proton publishes
signed ``pass-cli`` releases with checksum verification, so Aither expects an
already-installed ``pass-cli`` and never silently downloads one.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.panel import Panel

from agent.secret_sources import protonpass as pp_src
from agent.secret_sources.registry import preserve_existing_names
from aither_cli._secrets_common import (
    arg,
    cfg_str,
    cli_version,
    console_safe,
    disable_secret_source,
    flag,
    print_status_panel,
    print_table,
    register_subcommands,
    require_enabled,
    rotate_token,
    section_cfg,
    yn,
)
from aither_cli.config import get_env_path, load_config, save_config, save_env_value

_DEFAULT_TOKEN_ENV = pp_src._DEFAULT_TOKEN_ENV
_DOCS_URL = pp_src._DOCS_URL

# Bound alias for tests to monkeypatch cleanly (matches _op_version / _bws_version).
_pass_cli_version = cli_version


def _pp_cfg() -> dict:
    return section_cfg(load_config(), "protonpass")


def _pp_cfg_for_write(cfg: dict) -> dict:
    return cfg.setdefault("secrets", {}).setdefault("protonpass", {})


def _references(pp_cfg: dict) -> dict:
    env = pp_cfg.get("env")
    return env if isinstance(env, dict) else {}


def register_cli(parent_parser: argparse.ArgumentParser) -> None:
    """Attach the ``protonpass`` subcommand tree to a parent parser."""
    register_subcommands(parent_parser, "secrets_pp_command", (
        ("setup", "Verify pass-cli, configure PAT / session settings, and enable", cmd_setup, (
            arg("--token-env", f"Env var holding the Personal Access Token (default {_DEFAULT_TOKEN_ENV})"),
            arg("--token", "Personal Access Token to verify and store in .env non-interactively"),
            arg("--session-dir", "Isolated PROTON_PASS_SESSION_DIR (empty = pass-cli default or env)"),
            arg("--key-provider", "PROTON_PASS_KEY_PROVIDER: env | fs | keyring"),
            arg("--agent-reason", "Default PROTON_PASS_AGENT_REASON for audited reads (<= 300 chars)"),
            arg("--binary-path", "Absolute path to the pass-cli binary (skips PATH lookup)"),
        )),
        ("status", "Show config + pass-cli binary + session + references", cmd_status, ()),
        ("doctor", "Diagnose pass-cli binary, session health, key provider, and references", cmd_doctor, ()),
        ("token", "Rotate the Personal Access Token: validate and store it in .env", cmd_token, (
            arg("--token", "Provide the new token non-interactively (default: masked prompt)"),
            flag("--no-verify", "Store without probing Proton Pass first (not recommended)"),
        )),
        ("set", "Map an env var to a pass:// reference", cmd_set, (
            arg("env_var", "Environment variable name, e.g. OPENAI_API_KEY"),
            arg("reference", "Proton Pass reference, e.g. pass://Private/OpenAI/api_key"),
        )),
        ("remove", "Remove an env-var -> reference mapping", cmd_remove, (
            arg("env_var", "Environment variable name to unmap"),
        )),
        ("sync", "Resolve references now and report what changed", cmd_sync, (
            flag("--apply", "Actually export resolved values into the current shell (default: dry-run)"),
        )),
        ("disable", "Turn off the Proton Pass integration", cmd_disable, ()),
    ))


def cmd_setup(args: argparse.Namespace) -> int:
    console = Console()
    console.print(
        Panel.fit(
            "[bold]Proton Pass secret source setup[/bold]\n\n"
            "Aither resolves [cyan]pass://vault/item/field[/cyan] references through the\n"
            "official Proton Pass CLI ([cyan]pass-cli[/cyan]).\n\n"
            f"Documentation & install: [cyan]{_DOCS_URL}[/cyan]",
            border_style="cyan",
        )
    )

    cfg = load_config()
    pp_cfg = _pp_cfg_for_write(cfg)

    console.print()
    console.print("[bold]Step 1[/bold]  Locate pass-cli")
    binary_path = (args.binary_path or pp_cfg.get("binary_path", "") or "").strip()
    binary = pp_src.find_pass_cli(binary_path)
    if binary is None:
        console.print(
            f"  [red]✗ {console_safe(binary_path)} is not an executable pass-cli binary.[/red]"
            if binary_path
            else "  [red]✗ pass-cli not found on PATH.[/red]"
        )
        console.print(f"  Install the Proton Pass CLI: {_DOCS_URL}")
        return 1
    console.print(f"  [green]✓[/green] {binary}  ({_pass_cli_version(binary)})")
    if binary_path:
        pp_cfg["binary_path"] = binary_path

    key_provider = (args.key_provider or pp_cfg.get("key_provider", "") or "").strip()
    if key_provider:
        if key_provider not in pp_src._VALID_KEY_PROVIDERS:
            console.print(
                f"  [red]✗ Invalid key provider {console_safe(key_provider)!r} "
                f"(expected one of: {', '.join(sorted(pp_src._VALID_KEY_PROVIDERS))}).[/red]"
            )
            return 1
        pp_cfg["key_provider"] = key_provider
        console.print(f"  Key provider: [cyan]{key_provider}[/cyan]")

    session_dir = (args.session_dir or pp_cfg.get("session_dir", "") or "").strip()
    if session_dir:
        pp_cfg["session_dir"] = session_dir
        console.print(f"  Session dir: [cyan]{console_safe(session_dir)}[/cyan]")

    agent_reason = (args.agent_reason or pp_cfg.get("agent_reason", "") or "").strip()
    if agent_reason:
        sanitized_reason = pp_src.sanitize_agent_reason(agent_reason)
        pp_cfg["agent_reason"] = sanitized_reason
        console.print(f"  Agent reason: [cyan]{console_safe(sanitized_reason)}[/cyan]")

    console.print()
    console.print("[bold]Step 2[/bold]  Authentication")
    token_env = (
        args.token_env or pp_cfg.get("personal_access_token_env") or _DEFAULT_TOKEN_ENV
    ).strip()
    pp_cfg["personal_access_token_env"] = token_env

    token = (args.token or "").strip()
    if token:
        console.print("  Verifying Personal Access Token via `pass-cli login` + `pass-cli info`…")
        probe = _probe_pat_token(binary, token, key_provider=key_provider)
        if not probe.identity:
            console.print(f"  [red]✗ {_probe_failure(probe)} — nothing was changed.[/red]")
            return 1
        console.print(f"  [green]✓[/green] token accepted ({console_safe(probe.identity)})")
        save_env_value(token_env, token)
        pp_src.clear_caches()
        console.print(f"  [green]✓[/green] token stored in {get_env_path()} as {token_env}")
    elif os.environ.get(token_env):
        console.print(f"  [green]✓[/green] using Personal Access Token from {token_env}")
    else:
        probe = _probe_info(binary, session_dir=session_dir, key_provider=key_provider)
        if probe.identity:
            console.print(f"  [green]✓[/green] using existing pass-cli session ({console_safe(probe.identity)})")
        else:
            console.print(
                "  [yellow]No Personal Access Token and no active pass-cli session detected.[/yellow]\n"
                "  Either run [cyan]pass-cli login[/cyan] (interactive) or store a PAT in "
                f"{token_env} with [cyan]aither secrets protonpass token[/cyan]."
            )

    pp_cfg["enabled"] = True
    pp_cfg.setdefault("env", {})
    pp_cfg.setdefault("cache_ttl_seconds", 300)
    pp_cfg.setdefault("override_existing", True)
    save_config(cfg)

    console.print()
    console.print("[green]✓ Proton Pass secret source is enabled.[/green]")
    console.print(
        "  Map credentials:  [cyan]aither secrets protonpass set OPENAI_API_KEY "
        "\"pass://Private/OpenAI/api_key\"[/cyan]\n"
        "  Preview:          [cyan]aither secrets protonpass sync[/cyan]\n"
        "  Diagnose:         [cyan]aither secrets protonpass doctor[/cyan]\n"
        "  Status:           [cyan]aither secrets protonpass status[/cyan]"
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    console = Console()
    pp_cfg = _pp_cfg()

    enabled = bool(pp_cfg.get("enabled"))
    token_env = pp_cfg.get("personal_access_token_env", _DEFAULT_TOKEN_ENV)
    session_dir = cfg_str(pp_cfg, "session_dir")
    key_provider = cfg_str(pp_cfg, "key_provider")
    agent_reason = cfg_str(pp_cfg, "agent_reason") or pp_src._DEFAULT_AGENT_REASON
    binary_path = cfg_str(pp_cfg, "binary_path")
    references = _references(pp_cfg)
    token_set = bool(os.environ.get(token_env))

    binary = pp_src.find_pass_cli(binary_path)

    print_status_panel(console, "Proton Pass secret source", (
        ("Enabled", yn(enabled)),
        ("Token env var", token_env),
        ("Token in env", yn(token_set)),
        ("Session dir", console_safe(session_dir) if session_dir else "[dim]default / env[/dim]"),
        ("Key provider", console_safe(key_provider) if key_provider else "[dim]default / env[/dim]"),
        ("Agent reason", console_safe(agent_reason)),
        ("Override existing", yn(bool(pp_cfg.get("override_existing", True)))),
        ("Cache TTL (s)", str(pp_cfg.get("cache_ttl_seconds", 300))),
        ("pass-cli binary", f"{binary} ({_pass_cli_version(binary)})" if binary else "[yellow]not found[/yellow]"),
        ("References", str(len(references))),
    ))

    if references:
        print_table(
            console,
            (("Env var", {"style": "cyan"}), "Reference"),
            ((name, console_safe(str(references[name]))) for name in sorted(references)),
        )

    if not enabled:
        console.print("\n  Run [cyan]aither secrets protonpass setup[/cyan] to enable.")
        return 0
    if binary:
        probe = _probe_info(binary, session_dir=session_dir, key_provider=key_provider)
        if probe.identity:
            console.print(f"\n  [green]Active pass-cli session:[/green] {console_safe(probe.identity)}")
        elif token_set:
            console.print(
                f"\n  [cyan]No cached pass-cli session right now — {token_env} is set "
                "and will auto-login on fetch (2h PAT session).[/cyan]"
            )
        else:
            console.print(
                f"\n  [yellow]No active pass-cli session and {token_env} is unset — "
                "Aither will warn and skip Proton Pass on next startup.[/yellow]"
            )
    if not references:
        console.print(
            "\n  [yellow]No references mapped yet.[/yellow]  Add one: "
            "[cyan]aither secrets protonpass set ENV_VAR \"pass://…\"[/cyan]"
        )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Run health & security diagnostics for the Proton Pass integration."""
    console = Console()
    cfg = load_config()
    pp_cfg = section_cfg(cfg, "protonpass")
    vault_cfg = (cfg.get("vault") or {}).get("protonpass") or {}

    token_env = pp_cfg.get("personal_access_token_env", _DEFAULT_TOKEN_ENV)
    session_dir = cfg_str(pp_cfg, "session_dir") or os.environ.get("PROTON_PASS_SESSION_DIR", "").strip()
    key_provider = cfg_str(pp_cfg, "key_provider") or os.environ.get("PROTON_PASS_KEY_PROVIDER", "").strip()
    agent_reason = cfg_str(pp_cfg, "agent_reason") or os.environ.get("PROTON_PASS_AGENT_REASON", "").strip()
    binary_path = cfg_str(pp_cfg, "binary_path")
    references = _references(pp_cfg)

    rows: list[tuple[str, str, str]] = []
    errors = 0

    # 1. pass-cli binary
    binary = pp_src.find_pass_cli(binary_path)
    if binary is None:
        errors += 1
        rows.append(("pass-cli binary", "[red]FAIL[/red]", f"Not found — install from {_DOCS_URL}"))
    else:
        rows.append(("pass-cli binary", "[green]OK[/green]", f"{binary} ({_pass_cli_version(binary)})"))

    # 2. Key provider & encryption key consistency
    if key_provider and key_provider not in pp_src._VALID_KEY_PROVIDERS:
        errors += 1
        rows.append(("Key provider", "[red]FAIL[/red]", f"Invalid value {console_safe(key_provider)!r}"))
    elif key_provider == "env" and not os.environ.get("PROTON_PASS_ENCRYPTION_KEY"):
        errors += 1
        rows.append(("Key provider", "[red]FAIL[/red]", "PROTON_PASS_KEY_PROVIDER=env requires PROTON_PASS_ENCRYPTION_KEY"))
    else:
        rows.append(("Key provider", "[green]OK[/green]", console_safe(key_provider or "default (keyring)")))

    # 3. Session dir permissions
    if session_dir:
        sdir = Path(session_dir)
        if sdir.exists():
            try:
                mode = stat.S_IMODE(sdir.stat().st_mode)
                if os.name == "posix" and (mode & 0o077):
                    rows.append((
                        "Session dir",
                        "[yellow]WARN[/yellow]",
                        f"{console_safe(session_dir)} has mode {oct(mode)}; recommend chmod 700",
                    ))
                else:
                    rows.append(("Session dir", "[green]OK[/green]", f"{console_safe(session_dir)} ({oct(mode)})"))
            except OSError as exc:
                rows.append(("Session dir", "[yellow]WARN[/yellow]", console_safe(str(exc))))
        else:
            rows.append(("Session dir", "[dim]INFO[/dim]", f"{console_safe(session_dir)} (will be created on login)"))
    else:
        rows.append(("Session dir", "[green]OK[/green]", "pass-cli default"))

    # 4. Agent reason
    if len(agent_reason) > pp_src._MAX_AGENT_REASON_LEN:
        rows.append((
            "Agent reason",
            "[yellow]WARN[/yellow]",
            f"Length {len(agent_reason)} exceeds 300 chars; will be truncated automatically",
        ))
    else:
        effective_reason = pp_src.sanitize_agent_reason(agent_reason)
        rows.append(("Agent reason", "[green]OK[/green]", f"{console_safe(effective_reason)} ({len(effective_reason)}/300)"))

    # 5. Auth / session check
    token_set = bool(os.environ.get(token_env, "").strip())
    if binary is not None:
        probe = _probe_info(binary, session_dir=session_dir, key_provider=key_provider)
        if probe.identity:
            rows.append(("Session", "[green]OK[/green]", f"Authenticated ({console_safe(probe.identity)})"))
        elif token_set:
            rows.append((
                "Session",
                "[green]OK[/green]",
                f"No active session cached; {token_env} is set for automatic 2h PAT login",
            ))
        else:
            if pp_cfg.get("enabled"):
                errors += 1
                status = "[red]FAIL[/red]"
            else:
                status = "[yellow]WARN[/yellow]"
            rows.append((
                "Session",
                status,
                f"Unauthenticated and {token_env} is unset ({console_safe(probe.detail or 'no session')})",
            ))

    # 6. References validation
    valid_refs, ref_warnings = pp_src._validate_references(references)
    if ref_warnings:
        errors += 1
        rows.append((
            "References",
            "[red]FAIL[/red]",
            f"{len(valid_refs)} valid, {len(ref_warnings)} invalid (first: {console_safe(ref_warnings[0])})",
        ))
    else:
        rows.append(("References", "[green]OK[/green]", f"{len(valid_refs)} valid pass:// mapping(s)"))

    # 7. Browser vault backend
    vault_opted_out = isinstance(vault_cfg, dict) and vault_cfg.get("enabled") is False
    if vault_opted_out:
        rows.append(("Browser vault", "[dim]OFF[/dim]", "Disabled via vault.protonpass.enabled: false"))
    elif binary is not None:
        rows.append(("Browser vault", "[green]OK[/green]", "ProtonPassLoginBackend ready (prefix protonpass:)"))
    else:
        rows.append(("Browser vault", "[dim]OFF[/dim]", "Waiting for pass-cli binary"))

    print_table(console, (("Check", {"style": "bold"}), "Status", "Detail"), rows)
    if errors:
        console.print(f"\n  [red]Proton Pass doctor found {errors} blocking issue(s).[/red]")
        return 1
    console.print("\n  [green]✓ Proton Pass configuration looks healthy.[/green]")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    console = Console()
    valid, warnings = pp_src._validate_references({args.env_var: args.reference})
    if args.env_var not in valid:
        for w in warnings:
            console.print(f"[red]{console_safe(w)}[/red]")
        return 1

    cfg = load_config()
    pp_cfg = _pp_cfg_for_write(cfg)
    if not isinstance(pp_cfg.get("env"), dict):
        pp_cfg["env"] = {}
    pp_cfg["env"][args.env_var] = valid[args.env_var]
    save_config(cfg)
    console.print(f"[green]✓[/green] mapped [cyan]{args.env_var}[/cyan] → {console_safe(valid[args.env_var])}")
    if not pp_cfg.get("enabled"):
        console.print(
            "  [yellow]Note: the integration is disabled — run "
            "[cyan]aither secrets protonpass setup[/cyan] to turn it on.[/yellow]"
        )
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    console = Console()
    cfg = load_config()
    pp_cfg = _pp_cfg_for_write(cfg)
    env_map = pp_cfg.get("env")
    if not isinstance(env_map, dict) or args.env_var not in env_map:
        console.print(f"[yellow]{console_safe(args.env_var)} is not mapped.[/yellow]")
        return 1
    del env_map[args.env_var]
    save_config(cfg)
    console.print(f"[green]✓[/green] removed mapping for [cyan]{console_safe(args.env_var)}[/cyan]")
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    """Rotate the Personal Access Token: verify via an isolated ``pass-cli login`` +
    ``pass-cli info`` (unless ``--no-verify``) and only then persist to .env."""
    console = Console()
    pp_cfg = _pp_cfg()
    token_env = pp_cfg.get("personal_access_token_env", _DEFAULT_TOKEN_ENV)
    key_provider = cfg_str(pp_cfg, "key_provider")
    binary_path = cfg_str(pp_cfg, "binary_path")

    def verify(token: str) -> bool:
        binary = pp_src.find_pass_cli(binary_path)
        if binary is None:
            console.print(
                f"[red]pass-cli not found — install it ({_DOCS_URL}) or "
                "re-run with --no-verify to store anyway.[/red]"
            )
            return False
        console.print("Verifying with `pass-cli login` + `pass-cli info`…")
        probe = _probe_pat_token(binary, token, key_provider=key_provider)
        if not probe.identity:
            console.print(f"[red]✗ {_probe_failure(probe)} — nothing was changed.[/red]")
            if not probe.ran:
                console.print("  Re-run with --no-verify to store it anyway.")
            return False
        console.print(f"[green]✓ Token accepted[/green] ({console_safe(probe.identity)}).")
        return True

    return rotate_token(
        console,
        args.token,
        token_env,
        flag="--token",
        intro=(
            "Create a Personal Access Token or audited AI agent token with:\n"
            "  pass-cli agent create --expiration 3m --vault <Vault> awsh\n"
            "  # or: pass-cli personal-access-token create --name awsh --expiration 3m\n"
        ),
        prompt=f"Paste new token ({token_env}): ",
        verify=None if args.no_verify else verify,
        save=save_env_value,
        env_path=get_env_path,
        clear_caches=pp_src.clear_caches,
        disabled_note=None if pp_cfg.get("enabled") else (
            "[yellow]Note: the Proton Pass integration is currently disabled — "
            "run `aither secrets protonpass setup` to turn it on.[/yellow]"
        ),
    )


def cmd_sync(args: argparse.Namespace) -> int:
    console = Console()
    cfg = load_config()
    pp_cfg = section_cfg(cfg, "protonpass")
    preserve = preserve_existing_names(cfg.get("secrets"))
    if not require_enabled(console, pp_cfg, "Proton Pass", "protonpass"):
        return 1

    references = _references(pp_cfg)
    if not references:
        console.print(
            "[yellow]No pass:// references configured.  Add one with "
            "`aither secrets protonpass set ENV_VAR \"pass://…\"`.[/yellow]"
        )
        return 0

    token_env = pp_cfg.get("personal_access_token_env", _DEFAULT_TOKEN_ENV)
    session_dir = cfg_str(pp_cfg, "session_dir")
    key_provider = cfg_str(pp_cfg, "key_provider")
    agent_reason = cfg_str(pp_cfg, "agent_reason")
    binary_path = cfg_str(pp_cfg, "binary_path")
    override = bool(pp_cfg.get("override_existing", True))

    if args.apply:
        result = pp_src.apply_protonpass_secrets(
            enabled=True,
            env=references,
            personal_access_token_env=token_env,
            session_dir=session_dir,
            key_provider=key_provider,
            agent_reason=agent_reason,
            binary_path=binary_path,
            override_existing=override,
            cache_ttl_seconds=0,
            preserve=preserve,
        )
        if result.error:
            console.print(f"[red]{console_safe(result.error)}[/red]")
            return 1
        print_table(
            console,
            (("Env var", {"style": "cyan"}), "Action"),
            [(name, "[green]exported[/green]") for name in sorted(result.applied)]
            + [(name, "[dim]skipped (already set / protected)[/dim]") for name in sorted(result.skipped)],
            result.warnings,
        )
        console.print(f"\n  [green]Exported {len(result.applied)} secret(s) into current process.[/green]")
        return 0

    skips = {
        name: pp_src.skip_reason(name, token_env=token_env, override_existing=override, preserve=preserve)
        for name in references
    }
    valid, warnings = pp_src._validate_references(references)
    secrets: dict = {}
    to_fetch = {name: ref for name, ref in valid.items() if not skips[name]}
    if to_fetch:
        try:
            secrets, fetch_warnings = pp_src.fetch_protonpass_secrets(
                references=to_fetch,
                token_env=token_env,
                session_dir=session_dir,
                key_provider=key_provider,
                agent_reason=agent_reason,
                binary_path=binary_path,
                use_cache=False,
            )
        except RuntimeError as exc:
            console.print(f"[red]{console_safe(str(exc))}[/red]")
            return 1
        warnings += fetch_warnings

    def action(name: str) -> str:
        if skips[name]:
            return f"[dim]skip ({skips[name]})[/dim]"
        if name not in secrets:
            return "[red]unresolved (see warnings)[/red]"
        return "[green]would export[/green]" + (" (overrides)" if os.environ.get(name) else "")

    print_table(
        console,
        (("Env var", {"style": "cyan"}), "Action"),
        ((name, action(name)) for name in sorted(references)),
        warnings,
    )
    console.print(
        "\n  This was a dry-run — references resolve automatically on the next "
        "[cyan]aither[/cyan] invocation.  Re-run with [cyan]--apply[/cyan] to export "
        "into the current shell instead."
    )
    return 0


def cmd_disable(args: argparse.Namespace) -> int:
    return disable_secret_source(
        "protonpass",
        "[green]Disabled.[/green]  Proton Pass references will NOT be resolved on the "
        "next Aither invocation.\n"
        "  Your reference mappings are left in config.yaml — remove them with "
        "[cyan]aither secrets protonpass remove ENV_VAR[/cyan] if you no longer "
        "need them.",
    )


@dataclass(frozen=True)
class _SessionProbe:
    """One ``pass-cli info`` / candidate PAT login probe."""

    identity: str = ""
    ran: bool = True
    detail: str = ""


def _probe_failure(probe: _SessionProbe) -> str:
    if not probe.ran:
        return f"Could not verify the token: pass-cli did not run ({console_safe(probe.detail)})"
    return f"pass-cli did not accept the token: {console_safe(probe.detail)}"


def _format_info_identity(stdout: str) -> str:
    text = (stdout or "").strip()
    if not text:
        return "authenticated"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text.replace("\n", " ")[:120]
    if isinstance(data, dict):
        for key in ("email", "username", "user_email", "name", "user_id", "id"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:120]
    return "authenticated"


def _probe_info(binary: Path, *, session_dir: str = "", key_provider: str = "") -> _SessionProbe:
    """Run ``pass-cli info --output json`` against the configured/default session."""
    env = pp_src._pass_child_env(
        session_dir=session_dir,
        key_provider=key_provider,
        include_token=False,
    )
    try:
        res = subprocess.run(
            [str(binary), "info", "--output", "json"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _SessionProbe(ran=False, detail="timed out after 10s")
    except OSError as exc:
        return _SessionProbe(ran=False, detail=str(exc))
    if res.returncode != 0:
        err = pp_src._scrub(res.stderr or res.stdout or "").replace("\n", " ")[:200]
        return _SessionProbe(detail=err or f"pass-cli info exited {res.returncode}")
    return _SessionProbe(identity=_format_info_identity(res.stdout or ""))


def _probe_pat_token(binary: Path, token_value: str, *, key_provider: str = "") -> _SessionProbe:
    """Verify a candidate PAT in a disposable temp ``PROTON_PASS_SESSION_DIR`` so an
    invalid paste never disturbs the operator's active working session. The token is
    passed exclusively via child env (NEVER argv)."""
    eff_provider = key_provider or "fs"
    with tempfile.TemporaryDirectory(prefix="awsh-pass-probe-") as tmp_dir:
        try:
            os.chmod(tmp_dir, 0o700)
        except OSError:
            pass
        login_env = pp_src._pass_child_env(
            token_value=token_value,
            session_dir=tmp_dir,
            key_provider=eff_provider,
            include_token=True,
        )
        try:
            login_res = subprocess.run(
                [str(binary), "login"],
                env=login_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return _SessionProbe(ran=False, detail="timed out after 15s")
        except OSError as exc:
            return _SessionProbe(ran=False, detail=str(exc))
        if login_res.returncode != 0:
            err = pp_src._scrub(
                login_res.stderr or login_res.stdout or "",
                redact_values=(token_value,),
            ).replace("\n", " ")[:200]
            return _SessionProbe(detail=err or f"pass-cli login exited {login_res.returncode}")
        return _probe_info(binary, session_dir=tmp_dir, key_provider=eff_provider)
