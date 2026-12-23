"""Tests for `awsh auth switch` and `/auth switch` TUI slash-command routing."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.credential_pool import load_pool
from aither_cli.auth_commands import auth_list_command, auth_switch_command
from aither_cli.cli_commands_mixin import CLICommandsMixin
from aither_cli.main import _build_cli_parser


def _seed_google_accounts(tmp_path, *, active_sub: str = "sub-xtheact") -> None:
    aither_home = tmp_path / "aither"
    creds_dir = aither_home / "credentials"
    creds_dir.mkdir(parents=True, exist_ok=True)
    (creds_dir / "google_accounts.json").write_text(
        json.dumps(
            {
                "active_sub": active_sub,
                "accounts": {
                    "sub-xtheact": {
                        "email": "xtheact@gmail.com",
                        "access_token": "ya29.xtheact-token",
                        "refresh_token": "1//xtheact-refresh",
                        "expires_at": 1900000000,
                        "client_id": "client-1",
                        "granted_scopes": ["openid", "email"],
                        "storage_backend": "file",
                    },
                    "sub-dp27148": {
                        "email": "dp27148@gmail.com",
                        "access_token": "ya29.dp27148-token",
                        "refresh_token": "1//dp27148-refresh",
                        "expires_at": 1900000000,
                        "client_id": "client-1",
                        "granted_scopes": ["openid", "email"],
                        "storage_backend": "file",
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def test_auth_switch_shorthand_syncs_google_accounts_and_updates_active_sub(tmp_path, monkeypatch, capsys):
    aither_home = tmp_path / "aither"
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    _seed_google_accounts(tmp_path, active_sub="sub-xtheact")

    # Seed only xtheact in the credential pool (simulating a second account present
    # only in google_accounts.json before `auth switch` runs).
    (aither_home / "auth.json").write_text(
        json.dumps(
            {
                "version": 1,
                "active_provider": "google-ai-ultra",
                "providers": {},
                "credential_pool": {
                    "google-ai-ultra": [
                        {
                            "id": "aa1111",
                            "label": "xtheact@gmail.com",
                            "auth_type": "oauth",
                            "priority": 0,
                            "source": "manual:loopback_pkce",
                            "access_token": "ya29.xtheact-token",
                            "refresh_token": "1//xtheact-refresh",
                            "google_sub": "sub-xtheact",
                            "email": "xtheact@gmail.com",
                        }
                    ],
                    "gemini": [
                        {
                            "id": "g11111",
                            "label": "xtheact@gmail.com",
                            "auth_type": "oauth",
                            "priority": 0,
                            "source": "manual:loopback_pkce",
                            "access_token": "ya29.xtheact-token",
                            "refresh_token": "1//xtheact-refresh",
                            "google_sub": "sub-xtheact",
                            "email": "xtheact@gmail.com",
                        },
                        {
                            "id": "g22222",
                            "label": "dp27148@gmail.com",
                            "auth_type": "oauth",
                            "priority": 1,
                            "source": "manual:loopback_pkce",
                            "access_token": "ya29.dp27148-token",
                            "refresh_token": "1//dp27148-refresh",
                            "google_sub": "sub-dp27148",
                            "email": "dp27148@gmail.com",
                        },
                    ],
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    auth_switch_command(SimpleNamespace(provider="dp27148@gmail.com", target=None, refresh=False))

    out = capsys.readouterr().out
    assert 'Switched google-ai-ultra credential "dp27148@gmail.com" to priority 0' in out

    ultra_entries = load_pool("google-ai-ultra").entries()
    assert [e.label for e in ultra_entries] == ["dp27148@gmail.com", "xtheact@gmail.com"]
    assert ultra_entries[0].priority == 0

    gemini_entries = load_pool("gemini").entries()
    assert gemini_entries[0].label == "dp27148@gmail.com"

    accts = json.loads((aither_home / "credentials" / "google_accounts.json").read_text(encoding="utf-8"))
    assert accts["active_sub"] == "sub-dp27148"


def test_auth_switch_explicit_provider_and_alias_back_to_other_account(tmp_path, monkeypatch, capsys):
    aither_home = tmp_path / "aither"
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    _seed_google_accounts(tmp_path, active_sub="sub-dp27148")

    # `auth list` should auto-discover both Google accounts from google_accounts.json.
    auth_list_command(SimpleNamespace(provider="google-ai-ultra"))
    list_out = capsys.readouterr().out
    assert "xtheact@gmail.com" in list_out
    assert "dp27148@gmail.com" in list_out

    # Switch using provider alias `google` + explicit target.
    auth_switch_command(SimpleNamespace(provider="google", target="xtheact@gmail.com", refresh=False))
    out = capsys.readouterr().out
    assert 'Switched google-ai-ultra credential "xtheact@gmail.com" to priority 0' in out
    assert load_pool("google-ai-ultra").entries()[0].label == "xtheact@gmail.com"
    accts = json.loads((aither_home / "credentials" / "google_accounts.json").read_text(encoding="utf-8"))
    assert accts["active_sub"] == "sub-xtheact"


def test_auth_switch_unknown_target_exits_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / "aither"))
    with pytest.raises(SystemExit, match="No signed-in credential matching"):
        auth_switch_command(SimpleNamespace(provider="nobody@example.com", target=None, refresh=False))


def test_auth_switch_parser_accepts_shorthand_and_use_alias():
    parser, _ = _build_cli_parser()
    ns1 = parser.parse_args(["auth", "switch", "dp27148@gmail.com"])
    assert ns1.auth_action == "switch"
    assert ns1.provider == "dp27148@gmail.com"
    assert ns1.target is None
    assert ns1.refresh is False

    ns2 = parser.parse_args(["auth", "use", "google", "dp27148@gmail.com", "--refresh"])
    assert ns2.auth_action == "use"
    assert ns2.provider == "google"
    assert ns2.target == "dp27148@gmail.com"
    assert ns2.refresh is True


class _DummyCLI(CLICommandsMixin):
    pass


def test_slash_auth_switch_and_list_dispatch_to_cli_subcommand():
    cli = _DummyCLI()
    calls: list[list[str]] = []

    def _fake_run(cmd, check=False):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    with patch("subprocess.run", side_effect=_fake_run):
        cli._handle_login_command("/auth switch dp27148@gmail.com")
        cli._handle_login_command("/auth list google-ai-ultra")
        cli._handle_login_command("/auth status")

    assert len(calls) == 3
    assert calls[0][-3:] == ["auth", "switch", "dp27148@gmail.com"]
    assert calls[1][-3:] == ["auth", "list", "google-ai-ultra"]
    assert calls[2][-2:] == ["auth", "status"]
