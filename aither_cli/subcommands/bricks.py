"""``awsh bricks`` subcommand parser."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_bricks_parser(subparsers, *, cmd_bricks: Callable) -> None:
    """Attach the ``bricks`` subcommand to ``subparsers``."""
    bricks_parser = subparsers.add_parser(
        "bricks",
        help="Inspect, probe, verify, triage, and manage Aither cognitive stack bricks",
        description="Unified cognitive stack CLI across opencopilot.bricks and `adk bricks`.",
    )
    bricks_parser.add_argument("--no-planes", action="store_true", default=False, help="Skip live HTTP plane probes")
    add_json_flag(bricks_parser, "Emit machine-readable JSON output")
    bricks_sub = bricks_parser.add_subparsers(dest="bricks_command", metavar="<subcommand>")

    st_p = bricks_sub.add_parser("status", aliases=["probe"], help="Probe all 15 cognitive bricks and live planes")
    st_p.add_argument("--no-planes", action="store_true", default=argparse.SUPPRESS, help="Skip live HTTP plane probes")
    st_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    st_p.set_defaults(func=cmd_bricks)

    ip_p = bricks_sub.add_parser(
        "install-plan",
        aliases=["install_plan"],
        help="Show PyPI vs optional monorepo brick install plan (avoids unpublished PyPI 404s)",
    )
    ip_p.add_argument("--include-optional", action="store_true", default=False, help="Also print monorepo brick names")
    ip_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    ip_p.set_defaults(func=cmd_bricks)

    tr_p = bricks_sub.add_parser("triage", help="Run zero-libc MicroSec command/payload triage")
    tr_p.add_argument("target", nargs="?", default="", help="Command or payload text to inspect (or pipe via stdin)")
    tr_p.add_argument("--target", dest="target_opt", default="", help="Explicit command or payload text to inspect")
    tr_p.add_argument("--payload", default="", help="Explicit payload string")
    tr_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    tr_p.set_defaults(func=cmd_bricks)

    vf_p = bricks_sub.add_parser("verify", help="Verify imagined futures with MicroSec gate + pruning tree")
    vf_p.add_argument("goal", nargs="?", default="", help="Verification goal")
    vf_p.add_argument("--goal", dest="goal_opt", default="", help="Explicit verification goal")
    vf_p.add_argument("--candidates-json", default="[]", help="JSON array of candidate future specs")
    vf_p.add_argument("--candidates-file", default="", help="Path to JSON file containing candidate future specs")
    vf_p.add_argument("--cwd", default=".", help="Workspace directory")
    vf_p.add_argument("--fuzz", action="store_true", default=False, help="Enable adversarial fuzzing")
    vf_p.add_argument("--no-cache", action="store_true", default=False, help="Disable verification cache")
    vf_p.add_argument("--no-shell", action="store_true", default=False, help="Disable shell probes")
    vf_p.add_argument("--no-neurons", action="store_true", default=False, help="Disable neuron priors")
    vf_p.add_argument("--tree", action="store_true", default=False, help="Render pruning tree output")
    vf_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    vf_p.set_defaults(func=cmd_bricks)

    at_p = bricks_sub.add_parser("attest", help="Format signed verification receipt attestation trailers")
    at_p.add_argument("--ledger", default=None, help="Optional receipt ledger JSONL path")
    at_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    at_p.set_defaults(func=cmd_bricks)

    rc_p = bricks_sub.add_parser("receipts", help="List recent signed verification receipts")
    rc_p.add_argument("--limit", type=int, default=20, help="Maximum receipts to return")
    rc_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    rc_p.set_defaults(func=cmd_bricks)

    rn_p = bricks_sub.add_parser("run", help="Invoke a cognitive brick by name or alias")
    rn_p.add_argument("brick", help="Brick name or alias (e.g. awpredict, microsec, awroutine, awrouter)")
    rn_p.add_argument("action", nargs="?", default="status", help="Action to run (default: status)")
    rn_p.add_argument("target", nargs="?", default="", help="Optional target argument")
    rn_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    rn_p.set_defaults(func=cmd_bricks)

    for adk_sub, help_txt in (
        ("list", "Delegate to `adk bricks list`"),
        ("outdated", "Delegate to `adk bricks outdated`"),
        ("upgrade", "Delegate to `adk bricks upgrade`"),
        ("rollback", "Delegate to `adk bricks rollback`"),
        ("history", "Delegate to `adk bricks history`"),
        ("os", "Delegate to `adk bricks os`"),
        ("test", "Delegate to `adk bricks test`"),
    ):
        ap = bricks_sub.add_parser(adk_sub, help=help_txt)
        ap.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
        ap.add_argument("extra_args", nargs=argparse.REMAINDER, help="Additional arguments passed to `adk bricks`")
        ap.set_defaults(func=cmd_bricks)

    bricks_parser.set_defaults(func=cmd_bricks)
