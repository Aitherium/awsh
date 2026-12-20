"""``awsh copilot`` subcommand parser (OpenCopilot default runtime & workflow plugins)."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_copilot_parser(subparsers, *, cmd_copilot: Callable) -> None:
    """Attach ``awsh copilot <status|workflows|use|install>`` to ``subparsers``."""
    copilot_parser = subparsers.add_parser(
        "copilot",
        help="OpenCopilot default runtime & multi-agent task-engineering workflow plugins",
        description=(
            "Manage the unified Aither + OpenCopilot + awsh + awdk default runtime "
            "(free Coding default + pluggable multi-agent task-engineering workflows)."
        ),
    )
    copilot_parser.add_argument("--aither-home", dest="aither_home", default="", help="Override ~/.aither directory")
    add_json_flag(copilot_parser, "Emit machine-readable JSON output")
    c_sub = copilot_parser.add_subparsers(dest="copilot_command", metavar="<subcommand>")

    st_p = c_sub.add_parser("status", help="Show active OpenCopilot runtime, model, Fusion route, and workflow")
    st_p.add_argument("--aither-home", dest="aither_home", default=argparse.SUPPRESS)
    st_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    st_p.set_defaults(func=cmd_copilot)

    wf_p = c_sub.add_parser("workflows", aliases=["list", "ls"], help="List available & installed workflow plugins")
    wf_p.add_argument("--installed-only", action="store_true", default=False)
    wf_p.add_argument("--aither-home", dest="aither_home", default=argparse.SUPPRESS)
    wf_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    wf_p.set_defaults(func=cmd_copilot)

    use_p = c_sub.add_parser("use", help="Activate a Copilot workflow plugin (e.g. coding, deep-research)")
    use_p.add_argument("workflow_id", help="Workflow plugin ID (free default: coding)")
    use_p.add_argument("--aither-home", dest="aither_home", default=argparse.SUPPRESS)
    use_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    use_p.set_defaults(func=cmd_copilot)

    ins_p = c_sub.add_parser("install", help="Install a workflow plugin from catalog ID or manifest file")
    ins_p.add_argument("target", help="Catalog workflow ID or path to .workflow.yaml/.json manifest")
    ins_p.add_argument("--aither-home", dest="aither_home", default=argparse.SUPPRESS)
    ins_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ins_p.set_defaults(func=cmd_copilot)

    copilot_parser.set_defaults(func=cmd_copilot)
