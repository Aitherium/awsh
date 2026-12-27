"""``awsh mode`` subcommand parser (Task Engineering operating modes)."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_mode_parser(subparsers, *, cmd_mode: Callable) -> None:
    """Attach ``awsh mode <list|show|use|mcp-json>`` to ``subparsers``."""
    mode_parser = subparsers.add_parser(
        "mode",
        help="Switch Task Engineering operating modes (business-desk, iris-studio, engineering-team)",
        description=(
            "Configure Task Engineering operating modes (Agent Harness + Model).\n\n"
            "Switches the active mode pack bundle (mode-business-desk, mode-iris-eusyra-studio, "
            "mode-engineering-team), recommended preset (byok-starter / balanced / sovereign), "
            "and connected MCP endpoints (mcp.aitherium.com, iris.a30.run/mcp, openaw.org/mcp, "
            "opencopilot.dev/mcp)."
        ),
    )
    add_json_flag(mode_parser, "Emit machine-readable JSON output")
    m_sub = mode_parser.add_subparsers(dest="mode_action", metavar="<subcommand>")

    ls_p = m_sub.add_parser("list", aliases=["ls"], help="List all Task Engineering operating modes")
    ls_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ls_p.set_defaults(func=cmd_mode)

    sh_p = m_sub.add_parser("show", help="Show pack bundle, preset, BYOK readiness, and MCP endpoints for a mode")
    sh_p.add_argument(
        "mode_name",
        nargs="?",
        default=None,
        help="Mode name: business-desk | iris-studio | engineering-team (defaults to active mode)",
    )
    sh_p.add_argument("--mcp-json", dest="mcp_json", action="store_true", default=False,
                      help="Also print copy-paste .mcp.json for this mode")
    sh_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sh_p.set_defaults(func=cmd_mode)

    use_p = m_sub.add_parser("use", help="Activate a Task Engineering operating mode")
    use_p.add_argument(
        "mode_name",
        help="Mode name: business-desk | iris-studio | engineering-team (or full pack ID)",
    )
    use_p.add_argument(
        "--preset",
        default="",
        help="Override recommended preset (e.g. byok-starter, balanced, sovereign, max)",
    )
    use_p.add_argument(
        "--apply-mcp",
        dest="apply_mcp",
        action="store_true",
        default=False,
        help="Also register this mode's MCP endpoints into config.yaml mcp_servers",
    )
    use_p.add_argument(
        "--sync-router",
        dest="sync_router",
        action="store_true",
        default=False,
        help="Push the selected preset to local Aither Router (:8150/v1/fusion/policy)",
    )
    use_p.add_argument(
        "--apply-pack",
        dest="apply_pack",
        action="store_true",
        default=False,
        help="Install (if needed) and enable this mode's adk pack bundle via 'adk pack install && adk pack enable'",
    )
    use_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    use_p.set_defaults(func=cmd_mode)

    snip_p = m_sub.add_parser(
        "mcp-json",
        aliases=["snippet"],
        help="Emit copy-paste .mcp.json & adk mcp deploy command for a mode",
    )
    snip_p.add_argument("mode_name", nargs="?", default=None, help="Optional mode name (defaults to active/all)")
    snip_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    snip_p.set_defaults(func=cmd_mode)

    mode_parser.set_defaults(func=cmd_mode)
