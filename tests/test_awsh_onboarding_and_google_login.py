"""Regression tests for awsh-tui onboarding, catalog URL, Google AI Ultra login, and /tutorial."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit


def test_live_catalog_url_matches_allowed_hosts():
    from aither_cli.plugin_catalog import LIVE_CATALOG_URL, _LIVE_CATALOG_HOSTS

    parts = urlsplit(LIVE_CATALOG_URL)
    assert parts.scheme == "https"
    assert parts.hostname in _LIVE_CATALOG_HOSTS
    assert parts.path.endswith("/plugin-catalog.json")


def test_quick_provider_picker_lists_google_ai_ultra():
    from aither_cli.main_provider_setup import QUICK_PROVIDER_PICKER_ROWS

    by_key = dict(QUICK_PROVIDER_PICKER_ROWS)
    assert "Google AI Ultra" in by_key["frontier-subs"]


def test_tutorial_and_login_commands_registered():
    from cli import AitherCLI
    from aither_cli.commands import COMMAND_REGISTRY

    by_name = {c.name: c for c in COMMAND_REGISTRY}
    assert "tutorial" in by_name
    assert "quickstart" in by_name["tutorial"].aliases
    assert "guide" in by_name["tutorial"].aliases
    assert AitherCLI._slash_handler("tutorial") == ("_handle_tutorial_command", True)
    assert "google" in by_name["login"].subcommands


def test_login_help_and_tutorial_output():
    from aither_cli import cli_commands_mixin as mod

    printed: list[str] = []
    cli = SimpleNamespace()
    cli._handle_login_command = mod.CLICommandsMixin._handle_login_command.__get__(cli)
    cli._handle_tutorial_command = mod.CLICommandsMixin._handle_tutorial_command.__get__(cli)

    with patch.object(mod, "_cp", side_effect=lambda *lines: printed.extend(lines)):
        cli._handle_login_command("/login help")
        cli._handle_tutorial_command("/tutorial")

    joined = "\n".join(printed)
    assert "/login google" in joined
    assert "google-ai-ultra" in joined
    assert "https://docs.aitherium.com/docs/awsh" in joined


def test_model_picker_connect_row_prints_guide_and_closes():
    import cli as cli_mod
    from aither_cli.cli_model_switch_mixin import _picker_provider_stage_rows

    printed: list[str] = []
    closed = MagicMock()
    providers = [{"slug": "custom", "name": "Custom endpoint", "models": ["aitherzeal-35b"]}]
    connect_idx = next(i for i, r in enumerate(_picker_provider_stage_rows(providers)) if r["kind"] == "connect")
    self_ = SimpleNamespace(
        _model_picker_state={
            "stage": "provider",
            "providers": providers,
            "selected": connect_idx,
        },
        _close_model_picker=closed,
        _invalidate=MagicMock(),
    )
    with patch.object(cli_mod, "_cprint", side_effect=lambda msg="": printed.append(str(msg))):
        # Selecting "+ Connect / Add API Key (...)" opens the interactive connect stage.
        cli_mod.AitherCLI._handle_model_picker_selection.__get__(self_, SimpleNamespace)()
        assert self_._model_picker_state["stage"] == "connect"
        closed.assert_not_called()

        # Selecting the OAuth / Device Flow row closes the picker and prints the login guide.
        oauth_idx = next(
            i for i, r in enumerate(self_._model_picker_state["connect_rows"]) if r["kind"] == "oauth_guide"
        )
        self_._model_picker_state["selected"] = oauth_idx
        cli_mod.AitherCLI._handle_model_picker_selection.__get__(self_, SimpleNamespace)()

    closed.assert_called_once()
    joined = "\n".join(printed)
    assert "/login google" in joined
    assert "awsh model" in joined
