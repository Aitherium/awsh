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


def test_run_in_tui_terminal_suspends_live_app_on_app_loop(monkeypatch):
    import asyncio
    import threading
    from contextlib import asynccontextmanager
    from aither_cli import cli_commands_mixin as mix_mod

    events: list[str] = []
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _loop_runner():
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    t = threading.Thread(target=_loop_runner, daemon=True)
    t.start()
    ready.wait(timeout=2.0)

    fake_app = SimpleNamespace(_is_running=True, loop=loop)
    cli = SimpleNamespace(_app=fake_app)

    @asynccontextmanager
    async def _fake_in_terminal(render_cli_done: bool = False):
        events.append(f"enter:{render_cli_done}")
        try:
            yield
        finally:
            events.append("exit")

    import prompt_toolkit.application as pt_app
    monkeypatch.setattr(pt_app, "in_terminal", _fake_in_terminal)

    try:
        res = mix_mod._run_in_tui_terminal(cli, lambda: (events.append("body") or "ok"))
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=2.0)
        loop.close()

    assert res == "ok"
    assert events == ["enter:False", "body", "exit"]


@pytest.mark.parametrize("exit_code", [3221225786, -1073741510, 130, -2])
def test_slash_auth_reports_ctrl_c_cancel_cleanly(monkeypatch, exit_code):
    from aither_cli import cli_commands_mixin as mix_mod

    printed: list[str] = []
    cli = _DummyCLI()
    monkeypatch.setattr(mix_mod, "_cp", lambda *lines: printed.extend(lines))
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/adk" if name == "adk" else None)
    monkeypatch.setattr("subprocess.run", lambda *_a, **_k: SimpleNamespace(returncode=exit_code))

    cli._handle_login_command("/auth")

    assert any("cancelled" in line.lower() for line in printed), printed
    assert not any("3221225786" in line for line in printed), printed


def test_slash_login_builtin_keyboard_interrupt_reports_cancelled(monkeypatch):
    from aither_cli import cli_commands_mixin as mix_mod

    printed: list[str] = []
    cli = _DummyCLI()
    monkeypatch.setattr(mix_mod, "_cp", lambda *lines: printed.extend(lines))
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.setattr(
        "aither_cli.aither_connect.login_and_sync_aitherium",
        lambda **_k: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    cli._handle_login_command("/auth")
    assert any("cancelled" in line.lower() for line in printed), printed
