"""``awsh router`` subcommand parser."""

from __future__ import annotations

import argparse
from typing import Callable

from aither_cli.subcommands._shared import add_json_flag


def build_router_parser(subparsers, *, cmd_router: Callable) -> None:
    """Attach the ``router`` subcommand to ``subparsers``."""
    router_parser = subparsers.add_parser(
        "router",
        help="Inspect, probe, and operate Aither Router (:8150 HTTP/HTTPS and `awrouter`)",
        description="Unified Aither Router CLI (:8150 scheme-negotiated health/models/status + awrouter/adk router).",
    )
    router_parser.add_argument("--router-url", default="", help="Override router URL (default: auto-negotiate :8150)")
    add_json_flag(router_parser, "Emit machine-readable JSON output")
    router_sub = router_parser.add_subparsers(dest="router_command", metavar="<subcommand>")

    for name, help_txt in (
        ("health", "Check :8150 Aither Router health (HTTPS/HTTP auto-negotiated)"),
        ("status", "Show :8150 router health, models, backends snapshot, and awrouter status"),
        ("models", "List live models served by :8150 Aither Router"),
        ("discover", "Discover live :8150 routers on loopback and AitherMesh"),
        ("posture", "Show GPU-wide model and Plane-1 posture"),
        ("policy", "Show active Fusion policy on :8150"),
        ("usage", "Show Fusion usage on :8150"),
        ("bricks", "Probe cognitive stack via :8150 or local bricks"),
    ):
        sp = router_sub.add_parser(name, help=help_txt)
        if name in ("health", "status", "models", "posture", "policy", "usage", "bricks"):
            sp.add_argument("--router-url", default=argparse.SUPPRESS, help="Override router URL")
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
        sp.set_defaults(func=cmd_router)

    be_p = router_sub.add_parser("backends", help="Show awrouter registry inventory")
    be_p.add_argument("--config", default=None, help="Router config JSON")
    be_p.add_argument("--enable-lumo", action="store_true", default=False, help="Enable Proton Lumo privacy backends")
    be_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    be_p.set_defaults(func=cmd_router)

    rs_p = router_sub.add_parser("resolve", help="Resolve a model to a backend via awrouter")
    rs_p.add_argument("model", help="Target model id or alias")
    rs_p.add_argument("--tier", default=None)
    rs_p.add_argument("--thinking", action="store_true", default=False)
    rs_p.add_argument("--requires", nargs="*", default=[])
    rs_p.add_argument("--prompt-chars", type=int, default=None)
    rs_p.add_argument("--cost-weight", type=float, default=None)
    rs_p.add_argument("--latency-weight", type=float, default=None)
    rs_p.add_argument("--priority", choices=["user", "agent", "background"], default=None)
    rs_p.add_argument("--config", default=None)
    rs_p.add_argument("--enable-lumo", action="store_true", default=False)
    rs_p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON output")
    rs_p.set_defaults(func=cmd_router)

    fit_p = router_sub.add_parser("fit", help="Context-window fit check via awrouter")
    fit_p.add_argument("--prompt-chars", type=int, required=True)
    fit_p.add_argument("--window", type=int, required=True)
    fit_p.add_argument("--output", type=int, default=1024)
    fit_p.set_defaults(func=cmd_router)

    srv_p = router_sub.add_parser("serve", help="Start `awrouter serve` OpenAI/Anthropic/Fusion server")
    srv_p.add_argument("--host", default="127.0.0.1")
    srv_p.add_argument("--port", type=int, default=8240)
    srv_p.add_argument("--config", default=None)
    srv_p.add_argument("--enable-lumo", action="store_true", default=False)
    srv_p.add_argument("--max-priority", choices=["user", "agent", "background"], default="agent")
    srv_p.add_argument("--forward", action="store_true", default=False)
    srv_p.add_argument("--timeout", type=float, default=60.0)
    srv_p.set_defaults(func=cmd_router)

    st_p = router_sub.add_parser("self-test", help="Run `awrouter self-test`")
    st_p.set_defaults(func=cmd_router)

    for adk_sub, help_txt in (
        ("up", "Start `adk router up` local multi-model router"),
        ("connect", "Point a coding agent at local router via `adk router connect`"),
        ("calibrate", "Calibrate backends via `adk router calibrate`"),
    ):
        ap = router_sub.add_parser(adk_sub, help=help_txt)
        ap.add_argument("adk_args", nargs=argparse.REMAINDER, help="Arguments passed to `adk router`")
        ap.set_defaults(func=cmd_router)

    router_parser.set_defaults(func=cmd_router)
