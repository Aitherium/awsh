"""``awsh guard`` subcommand parser (delegates to ``opencopilot.guard``)."""

from __future__ import annotations

from typing import Callable


def build_guard_parser(subparsers, *, cmd_guard: Callable) -> None:
    """Attach the ``guard`` subcommand to ``subparsers``."""
    guard_parser = subparsers.add_parser(
        "guard",
        help="Scan a repository or diff for security, secret, AST, and CI/CD risks (OpenCopilot)",
        description="Local-first autonomous PR, CI/CD, AST, secret, and supply-chain security scanner.",
    )
    try:
        from opencopilot.guard import build_guard_parser as _oc_build_guard_parser

        _oc_build_guard_parser(guard_parser)
    except ImportError:
        guard_parser.add_argument("path", nargs="?", default=".", help="Repository or directory to scan")
        guard_parser.add_argument(
            "--diff", default=None, dest="diff_range", help="Optional git diff range (e.g. origin/main...HEAD)"
        )
        guard_parser.add_argument("--format", default="text", choices=["text", "json", "markdown", "sarif"], dest="fmt")
        guard_parser.add_argument("--sarif", default=None, dest="sarif_path", help="Also write SARIF 2.1.0 output to this file")
        guard_parser.add_argument("--fail-on", default="high", choices=["critical", "high", "medium", "low", "none"])
        guard_parser.add_argument("--llm-url", default=None, help="Optional OpenAI-compatible router URL for local semantic triage")
        guard_parser.add_argument("--llm-model", default=None, help="Model name for optional local semantic triage (auto-detected if omitted)")
    guard_parser.set_defaults(func=cmd_guard)
