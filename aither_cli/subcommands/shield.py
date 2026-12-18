"""``awsh shield`` subcommand parser (delegates to ``opencopilot.shield``)."""

from __future__ import annotations

from typing import Callable


def build_shield_parser(subparsers, *, cmd_shield: Callable) -> None:
    """Attach the ``shield`` subcommand to ``subparsers``."""
    shield_parser = subparsers.add_parser(
        "shield",
        help="Real-time prompt-injection firewall, PII/secret redactor, and tool-call guard",
        description="Local real-time prompt-injection firewall, PII/secret redactor, and tool-call guard.",
    )
    try:
        from opencopilot.shield import build_shield_parser as _oc_build_shield_parser

        _oc_build_shield_parser(shield_parser)
    except ImportError:
        shield_parser.add_argument("--text", default=None, help="Input text to scan/redact (defaults to stdin)")
        shield_parser.add_argument("--redact", action="store_true", help="Redact secrets and PII instead of only scanning")
        shield_parser.add_argument("--tool", default=None, help="Optional tool name to run pre-execution tool-call guard")
        shield_parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    shield_parser.set_defaults(func=cmd_shield)
