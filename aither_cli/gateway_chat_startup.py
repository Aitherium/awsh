"""Frontend startup checks shared by classic chat and top-level one-shot."""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def has_explicit_cli_provider(args) -> bool:
    """True when explicit CLI flags already supply an endpoint, key, or non-auto provider."""
    if getattr(args, "base_url", None) or getattr(args, "api_key", None):
        return True
    prov = str(getattr(args, "provider", None) or "").strip().lower()
    return bool(prov and prov != "auto")


def ensure_launch_provider(args) -> bool:
    from aither_cli.gateway_chat import bypass_launch
    if bypass_launch(args):
        # The owner freezes code defaults for this launch; the profile is the thing under
        # investigation, so the client must not probe or repair it either.
        return True
    from aither_cli.main import _first_run_setup_guard, _has_any_provider_configured

    # A resumed/remote session owns its provider policy. Explicit endpoint/key/provider
    # launches are usable without a configured local profile.
    if (
        getattr(args, "resume", None)
        or os.environ.get("AITHER_TUI_GATEWAY_URL", "").strip()
        or os.environ.get("HERMES_TUI_GATEWAY_URL", "").strip()
        or has_explicit_cli_provider(args)
    ):
        return True
    if not _has_any_provider_configured():
        try:
            from aither_cli.aither_connect import auto_connect_from_aither_auth
            if auto_connect_from_aither_auth(quiet=bool(getattr(args, "quiet", False) or getattr(args, "oneshot", None))):
                return True
        except (ImportError, OSError, ValueError):
            logger.debug("auto_connect_from_aither_auth skipped during launch", exc_info=True)
    from aither_cli.free_tier_bootstrap import run_bootstrap

    run_bootstrap(announce=False)
    if _has_any_provider_configured():
        return True
    _first_run_setup_guard(args)
    return False


def launch_gateway_chat(args) -> int:
    try:
        from aither_cli.main import _confirm_startup_expensive_model_override
        from aither_cli.gateway_chat import launch_from_args, bypass_launch

        # Consent belongs before discovery/admission, even with --yolo. A bypass launch has
        # no profile-derived model/provider to guard and must not read config.yaml here.
        if not bypass_launch(args):
            _confirm_startup_expensive_model_override(args)
        return launch_from_args(args)
    except ImportError as exc:
        from aither_constants import emit_partial_update_hint

        if emit_partial_update_hint(exc):
            return 1
        raise
