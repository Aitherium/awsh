"""``aither login`` subcommand parser."""

from __future__ import annotations

from typing import Callable


def build_login_parser(subparsers, *, cmd_login: Callable) -> None:
    """Attach the ``login`` subcommand (Aitherium RFC 8628 device flow + provider dispatch)."""
    login_parser = subparsers.add_parser(
        "login",
        help="Sign in to Aitherium (RFC 8628 device flow) and sync workspace settings",
        description="Sign in to Aitherium via RFC 8628 device flow and sync workspace settings, "
            "or pass --provider <name> to authenticate with a specific provider.",
    )
    login_parser.add_argument(
        "--provider", default=None, help="Optional provider name (default: aitherium)")
    login_parser.add_argument("--portal-url", help="Portal / API base URL (default: https://api.aitherium.com)")
    login_parser.add_argument(
        "--inference-url", help="Inference API base URL override")
    login_parser.add_argument(
        "--client-id", default=None, help="OAuth client id to use (default: awsh)")
    login_parser.add_argument("--scope", default=None, help="OAuth scope to request")
    login_parser.add_argument(
        "--no-browser", action="store_true",
        help="Do not attempt to open the browser automatically")
    login_parser.add_argument(
        "--no-sync", action="store_true", default=False,
        help="Skip pulling workspace settings after sign-in")
    login_parser.add_argument(
        "--timeout", type=float, default=15.0, help="HTTP request timeout in seconds (default: 15)")
    login_parser.add_argument("--ca-bundle", help="Path to CA bundle PEM file for TLS verification")
    login_parser.add_argument(
        "--insecure", action="store_true", help="Disable TLS verification (testing only)")
    login_parser.set_defaults(func=cmd_login)
