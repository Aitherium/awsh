"""``awsh fusion`` subcommand parser."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_fusion_parser(subparsers, *, cmd_fusion: Callable) -> None:
    """Attach the ``fusion`` subcommand to ``subparsers``."""
    fusion_parser = subparsers.add_parser(
        "fusion",
        help="Operate AitherOS Fusion presets, policy, usage, and task execution (:8150)",
        description="Local-first multi-tier AitherOS Fusion presets, policy, usage, and runs.",
    )
    fusion_parser.add_argument("--router-url", default="", help="Override :8150 router URL")
    fusion_parser.add_argument("--harness-url", default="", help="Fallback :8362 awsh daemon URL")
    fusion_parser.add_argument("--tenant", default="", help="Optional tenant id header")
    fusion_parser.add_argument("--workspace", default="", help="Optional workspace id header")
    add_json_flag(fusion_parser, "Emit machine-readable JSON output")
    fusion_sub = fusion_parser.add_subparsers(dest="fusion_command", metavar="<subcommand>")

    st_p = fusion_sub.add_parser("status", help="Show active Copilot Fusion preset, per-tier readiness, and BYOK credentials")
    st_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    st_p.set_defaults(func=cmd_fusion)

    su_p = fusion_sub.add_parser("setup", help="Interactive wizard to configure Fusion API keys (DeepSeek/OpenRouter/Gemini/etc.) and tier models")
    su_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    su_p.set_defaults(func=cmd_fusion)

    set_p = fusion_sub.add_parser("set", help="Bind a Fusion tier (fast|architect|builder|closer) to <provider:model>")
    set_p.add_argument("tier", choices=["fast", "architect", "builder", "closer"], help="Fusion tier to configure")
    set_p.add_argument("binding", help="Target model in <provider:model> form (e.g. deepseek:deepseek-v4.1-flash)")
    set_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    set_p.set_defaults(func=cmd_fusion)

    key_p = fusion_sub.add_parser("key", help="Save a Fusion BYOK provider key securely (masked prompt or --from-file, 0600)")
    key_p.add_argument("provider", help="Provider slug (deepseek|openrouter|google|gemini|anthropic|openai|aither)")
    key_p.add_argument("--from-file", dest="from_file", default="", help="Read API key from a file path instead of prompting")
    key_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    key_p.set_defaults(func=cmd_fusion)

    pr_p = fusion_sub.add_parser("presets", help="List available Fusion presets and cost baselines")
    pr_p.add_argument("--router-url", default=argparse.SUPPRESS, help="Override :8150 router URL")
    pr_p.add_argument("--tenant", default=argparse.SUPPRESS, help="Optional tenant id header")
    pr_p.add_argument("--workspace", default=argparse.SUPPRESS, help="Optional workspace id header")
    pr_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    pr_p.set_defaults(func=cmd_fusion)

    po_p = fusion_sub.add_parser("policy", help="Inspect or update active Fusion routing/spend policy")
    po_p.add_argument(
        "--preset",
        choices=["byok-starter", "sovereign", "balanced", "max", "fast", "local-cpu", "hybrid-deepseek-neon", "cloud-byok"],
        default="",
        help="Apply Fusion preset (use byok-starter for zero-GPU laptops)",
    )
    po_p.add_argument("--allow-cloud", dest="allow_cloud_egress", action="store_true", default=None)
    po_p.add_argument("--no-cloud", dest="allow_cloud_egress", action="store_false", default=argparse.SUPPRESS)
    po_p.add_argument("--max-task-usd", dest="max_task_usd", type=float, default=None)
    po_p.add_argument("--daily-cap-usd", dest="daily_cap_usd", type=float, default=None)
    po_p.add_argument("--router-url", default=argparse.SUPPRESS, help="Override :8150 router URL")
    po_p.add_argument("--tenant", default=argparse.SUPPRESS, help="Optional tenant id header")
    po_p.add_argument("--workspace", default=argparse.SUPPRESS, help="Optional workspace id header")
    po_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    po_p.set_defaults(func=cmd_fusion)

    us_p = fusion_sub.add_parser("usage", help="Show Fusion token/spend usage and daily budget")
    us_p.add_argument("--router-url", default=argparse.SUPPRESS, help="Override :8150 router URL")
    us_p.add_argument("--tenant", default=argparse.SUPPRESS, help="Optional tenant id header")
    us_p.add_argument("--workspace", default=argparse.SUPPRESS, help="Optional workspace id header")
    us_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    us_p.set_defaults(func=cmd_fusion)

    rn_p = fusion_sub.add_parser("run", help="Run a coding, QA, or research task through AitherOS Fusion")
    rn_p.add_argument("task", help="Task prompt / goal to execute")
    rn_p.add_argument(
        "--preset",
        choices=["byok-starter", "sovereign", "balanced", "max", "fast", "local-cpu", "hybrid-deepseek-neon", "cloud-byok"],
        default="sovereign",
    )
    rn_p.add_argument(
        "--mode",
        choices=["code_edit", "qa", "clean_room", "research", "legal_research", "writing"],
        default="code_edit",
    )
    rn_p.add_argument("--cwd", default=".", help="Workspace directory (default: .)")
    rn_p.add_argument("--budget-seconds", dest="budget_seconds", type=float, default=600.0)
    rn_p.add_argument("--router-url", default=argparse.SUPPRESS, help="Override :8150 router URL")
    rn_p.add_argument("--harness-url", default=argparse.SUPPRESS, help="Fallback :8362 harness URL")
    rn_p.add_argument("--tenant", default=argparse.SUPPRESS, help="Optional tenant id header")
    rn_p.add_argument("--workspace", default=argparse.SUPPRESS, help="Optional workspace id header")
    rn_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    rn_p.set_defaults(func=cmd_fusion)

    fusion_parser.set_defaults(func=cmd_fusion)
