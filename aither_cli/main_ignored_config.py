"""The ``aither`` commands that run while ``--ignore-user-config`` (or ``--safe-mode``) is on.

Such a run's loaders serve the defaults (and any managed settings; a frozen worker session keeps
its own snapshot) and Aither refuses its own config writes, so a command that changes settings
would edit a view that is not the file, and most touch other files first (``.env``, ``auth.json``,
an install). Only commands that change no settings are let through; what they are explicitly told
to do (an export, an upload) still happens. The dashboard is refused too: its settings pages would
show and save the defaults view."""
import sys
from typing import Any

from aither_cli.config_backend import ConfigIgnoredError, user_config_ignored

# command -> the argparse values each of its dests must hold for it to run (empty: every form runs).
_RUNS_IGNORING_CONFIG: dict[str, dict[str, frozenset[Any]]] = {
    "chat": {}, "status": {}, "dump": {}, "insights": {}, "usage": {},
    "acp": {"setup": frozenset({False}), "setup_browser": frozenset({False})},  # the server, --check, --version
    "logs": {}, "prompt-size": {}, "completion": {},
    "doctor": {"fix": frozenset({False}), "ack": frozenset({None})},
    "config": {"config_command": frozenset({None, "show", "get", "path", "env-path", "check"})},
    "gateway": {"gateway_command": frozenset({"run", "status"})},
    "sessions": {"sessions_action": frozenset({None, "list", "browse", "export", "stats", "pinned"})},
    "guard": {},
    "shield": {},
    "bricks": {"bricks_command": frozenset({None, "status", "probe", "install-plan", "install_plan", "triage", "verify", "attest", "receipts", "list", "outdated"})},
    "router": {"router_command": frozenset({None, "health", "status", "models", "discover", "posture", "policy", "usage", "bricks", "backends", "resolve", "fit", "self-test"})},
    "fusion": {"fusion_command": frozenset({None, "presets", "usage"})},
    "mode": {"mode_action": frozenset({None, "list", "ls", "show", "mcp-json", "snippet"})},
    "preset": {"preset_action": frozenset({None, "list", "ls", "show"})},
    "mcp": {"mcp_action": frozenset({None, "list", "ls", "snippet", "onboard"})},
}


def _runs_ignoring_config(args: Any) -> bool:
    rules = _RUNS_IGNORING_CONFIG.get(args.command)
    return rules is not None and all(getattr(args, dest, None) in values for dest, values in rules.items())


def run_command(args: Any) -> Any:
    try:
        if user_config_ignored() and not _runs_ignoring_config(args):
            raise ConfigIgnoredError()
        return args.func(args)
    except ConfigIgnoredError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
