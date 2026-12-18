"""``awsh solve`` subcommand parser."""

from __future__ import annotations

from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_solve_parser(subparsers, *, cmd_solve: Callable) -> None:
    """Attach the ``solve`` subcommand to ``subparsers``."""
    solve_parser = subparsers.add_parser(
        "solve",
        help="Solve a task via awsh daemon (:8362 /solve) or `adk solve` reasoning loop",
        description="Execute bounded task solving via `:8362/solve` (with awdk spawn fallback) or `adk solve`.",
    )
    solve_parser.add_argument("prompt", nargs="?", default=None, help="Task prompt or goal to solve")
    solve_parser.add_argument("--cwd", default=None, help="Target workspace directory (default: current directory)")
    solve_parser.add_argument("--harness", default="awdk", help="Target harness for :8362 /solve (default: awdk)")
    solve_parser.add_argument("--verify-cmd", dest="verify_cmd", default=None, help="Optional verification command")
    solve_parser.add_argument("--model-profile", dest="model_profile", default=None, help="Optional model profile")
    solve_parser.add_argument("--timeout", type=int, default=90, help="Timeout in seconds (default: 90)")
    solve_parser.add_argument("--awsh-url", dest="awsh_url", default="", help="Override :8362 awsh daemon URL")
    solve_parser.add_argument("--env", default=None, help="Delegate to `adk solve --env <name>`")
    solve_parser.add_argument("--adk", action="store_true", default=False, help="Force delegation to `adk solve`")
    solve_parser.add_argument("--fusion", action="store_true", default=False, help="Run `adk solve --fusion` pipeline")
    solve_parser.add_argument("--preset", default=None, help="Fusion preset when --fusion is enabled")
    solve_parser.add_argument("--root", default=None, help="Source tree root for `adk solve --env debug`")
    solve_parser.add_argument("--task", default=None, help="Debug suite task name for `adk solve`")
    solve_parser.add_argument("--goal", default=None, help="Explicit goal for `adk solve`")
    solve_parser.add_argument("--test-cmd", dest="test_cmd", default=None, help="Test command for `adk solve`")
    solve_parser.add_argument("--test-timeout", dest="test_timeout", type=float, default=None, help="Test timeout for `adk solve`")
    solve_parser.add_argument("--game", default=None, help="ARC game id for `adk solve --env arc`")
    solve_parser.add_argument("--seed", type=int, default=None, help="Seed for `adk solve --env arc`")
    solve_parser.add_argument("--env-dir", dest="env_dir", default=None, help="ARC games dir for `adk solve`")
    solve_parser.add_argument("--spec", default=None, help="System spec path for `adk solve --env system`")
    solve_parser.add_argument("--mode", default=None, help="Reasoning mode for `adk solve` (sase|plain)")
    solve_parser.add_argument("--prism", default=None, help="PRISM strategy rotation for `adk solve` (on|off)")
    solve_parser.add_argument("--budget", type=int, default=None, help="Step budget for `adk solve`")
    solve_parser.add_argument("--backend", default=None, help="Model backend for `adk solve`")
    add_json_flag(solve_parser, "Emit machine-readable JSON output")
    solve_parser.set_defaults(func=cmd_solve)
