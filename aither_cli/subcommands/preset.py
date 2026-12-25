"""``awsh preset`` subcommand parser (Task Engineering & Fusion presets incl. zero-GPU ``byok-starter``)."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_preset_parser(subparsers, *, cmd_preset: Callable) -> None:
    """Attach ``awsh preset <list|show|use>`` to ``subparsers``."""
    preset_parser = subparsers.add_parser(
        "preset",
        help="List, inspect, or switch routing presets (byok-starter, balanced, sovereign, max)",
        description=(
            "Manage Task Engineering & Copilot Fusion routing presets.\n\n"
            "Use 'awsh preset use byok-starter' on a zero-GPU laptop with your own frontier "
            "API key (Claude, GPT, Gemini, DeepSeek, or OpenRouter)."
        ),
    )
    add_json_flag(preset_parser, "Emit machine-readable JSON output")
    p_sub = preset_parser.add_subparsers(dest="preset_action", metavar="<subcommand>")

    ls_p = p_sub.add_parser("list", aliases=["ls"], help="List available routing presets")
    ls_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    ls_p.set_defaults(func=cmd_preset)

    sh_p = p_sub.add_parser("show", help="Show preset tier bindings, GPU requirement, and masked BYOK readiness")
    sh_p.add_argument("preset_name", nargs="?", default=None, help="Preset name (e.g. byok-starter, balanced, sovereign)")
    sh_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    sh_p.set_defaults(func=cmd_preset)

    use_p = p_sub.add_parser("use", help="Set the active routing preset in config.yaml")
    use_p.add_argument("preset_name", help="Preset name: byok-starter | balanced | sovereign | max | fast | local-cpu | hybrid-deepseek-neon | cloud-byok")
    use_p.add_argument(
        "--sync-router",
        dest="sync_router",
        action="store_true",
        default=False,
        help="Also push preset to local Aither Router (:8150/v1/fusion/policy)",
    )
    use_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    use_p.set_defaults(func=cmd_preset)

    preset_parser.set_defaults(func=cmd_preset)
