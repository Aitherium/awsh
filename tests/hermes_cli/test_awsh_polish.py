"""Unit tests for awsh doctor branding/tool detection and bare `awsh auth status`."""

from __future__ import annotations

import argparse
import base64
import json
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from aither_cli import auth as auth_mod
from aither_cli import auth_commands, auth_error_copy, browser_runtime, doctor, doctor_platform, doctor_tools
from aither_cli.subcommands.auth import build_auth_parser


def _jwt_with_email(email: str) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256","typ":"JWT"}').rstrip(b"=").decode()
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.sig"


def test_doctor_header_uses_awsh_not_hermes(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ())
    rc = doctor.run_doctor(Namespace(fix=False))
    out = capsys.readouterr().out
    assert rc == 0
    assert "awsh Doctor" in out
    assert "Hermes" not in out
    assert "hermes" not in out


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("method", ["uv", "pip"])
def test_doctor_command_installation_uv_and_pip_managed(tmp_path, monkeypatch, capsys, method):
    project = tmp_path / "site-packages"
    project.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    awsh_bin = bindir / "awsh"
    awsh_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    awsh_bin.chmod(0o755)

    monkeypatch.setattr(doctor, "PROJECT_ROOT", project)
    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, doctor_platform._check_command_installation),))
    monkeypatch.setattr("aither_cli.config.detect_install_method", lambda _root=None: method)
    monkeypatch.setenv("PATH", str(bindir))

    rc = doctor.run_doctor(Namespace(fix=False))
    out = capsys.readouterr().out
    assert rc == 0
    assert f"awsh command managed by {method} ({awsh_bin})" in out
    assert "Hermes" not in out
    assert "entry point not found" not in out


@pytest.mark.platforms("posix")
def test_doctor_command_installation_git_venv_awsh_and_missing_copy(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "checkout"
    project.mkdir()
    (project / ".install_method").write_text("git", encoding="utf-8")
    link_dir = home / ".local" / "bin"
    link_dir.mkdir(parents=True)

    monkeypatch.setenv("HERMES_HOME", str(home / ".aither" / "tui"))
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(home / ".aither" / "tui" / "tools"))
    monkeypatch.delenv("PREFIX", raising=False)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(doctor, "PROJECT_ROOT", project)
    monkeypatch.setattr(doctor, "HERMES_HOME", home / ".aither" / "tui")
    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, doctor_platform._check_command_installation),))
    monkeypatch.setenv("PATH", str(link_dir))

    # Missing entry point reports awsh branding (no Hermes leak).
    rc_missing = doctor.run_doctor(Namespace(fix=False))
    out_missing = capsys.readouterr().out
    assert rc_missing == 1
    assert "awsh entry point not found" in out_missing
    assert "Repair or reinstall the awsh launcher through the installation owner" in out_missing
    assert "Hermes" not in out_missing

    # Present .venv/bin/awsh is discovered and linked cleanly.
    venv_awsh = project / ".venv" / "bin" / "awsh"
    venv_awsh.parent.mkdir(parents=True)
    venv_awsh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    venv_awsh.chmod(0o755)
    (link_dir / "awsh").symlink_to(venv_awsh)

    rc_ok = doctor.run_doctor(Namespace(fix=False))
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert f"awsh entry point exists ({venv_awsh})" in out_ok
    assert "~/.local/bin/awsh → correct target" in out_ok
    assert "Hermes" not in out_ok


def test_doctor_auth_providers_codex_hint_uses_awsh(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(doctor, "DOCTOR_CHECKS", (("Auth Providers", doctor._check_auth_providers),))
    monkeypatch.setattr(auth_mod, "get_nous_auth_status_local", lambda: {"logged_in": False})
    monkeypatch.setattr(auth_mod, "get_minimax_oauth_auth_status", lambda: {"logged_in": False})
    monkeypatch.setattr(auth_mod, "get_xai_oauth_auth_status", lambda: {"logged_in": False})

    doctor.run_doctor(Namespace(fix=False))
    out = capsys.readouterr().out
    assert "awsh auth add openai-codex --type oauth" in out
    assert "hermes auth add" not in out
    assert "Hermes" not in out


@pytest.mark.platforms("posix")
def test_doctor_node_detected_via_path_and_standard_dirs(tmp_path, monkeypatch, capsys):
    node_dir = tmp_path / "std_bin"
    node_dir.mkdir()
    node_exe = node_dir / "node"
    node_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node_exe.chmod(0o755)

    monkeypatch.setattr(doctor_tools, "_pm_tool_path", lambda _name: None)
    monkeypatch.setattr(doctor_tools, "_is_termux", lambda: False)
    monkeypatch.setattr(doctor_tools, "_check_chromium", lambda _fix: None)
    monkeypatch.setattr(doctor_tools, "_check_lightpanda", lambda: None)

    # 1. Found via PATH (shutil.which)
    monkeypatch.setenv("PATH", str(node_dir))
    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", ())
    doctor_tools._check_node_and_browser(False)
    out_path = capsys.readouterr().out
    assert f"✓ Node.js ({node_exe})" in out_path

    # 2. Found via standard bin dir fallback even when PATH omits it
    empty_dir = tmp_path / "empty_bin"
    empty_dir.mkdir()
    monkeypatch.setenv("PATH", str(empty_dir))
    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", (str(node_dir),))
    doctor_tools._check_node_and_browser(False)
    out_std = capsys.readouterr().out
    assert f"✓ Node.js ({node_exe})" in out_std

    # 3. Missing warns with awsh hint
    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", ())
    doctor_tools._check_node_and_browser(False)
    out_missing = capsys.readouterr().out
    assert "Node.js not found" in out_missing
    assert "awsh pm install node" in out_missing


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("binary_name", ["chromium-browser", "chromium", "google-chrome"])
def test_doctor_chromium_detects_system_browsers(tmp_path, monkeypatch, capsys, binary_name):
    bin_dir = tmp_path / "browser_bin"
    bin_dir.mkdir()
    browser_exe = bin_dir / binary_name
    browser_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    browser_exe.chmod(0o755)

    monkeypatch.setattr("aither_cli.browser_runtime.chromium_executable", lambda **_kw: None)
    monkeypatch.setattr(doctor_tools, "_chromium_not_needed_reason", lambda: "")
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", ())

    doctor_tools._check_chromium(False)
    out = capsys.readouterr().out
    assert f"✓ Chromium ({browser_exe})" in out
    assert "Chromium not installed" not in out


@pytest.mark.platforms("posix")
def test_doctor_chromium_standard_dir_fallback_and_missing_hint(tmp_path, monkeypatch, capsys):
    std_dir = tmp_path / "usr_bin"
    std_dir.mkdir()
    browser_exe = std_dir / "chromium-browser"
    browser_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    browser_exe.chmod(0o755)
    empty_dir = tmp_path / "empty_bin"
    empty_dir.mkdir()

    monkeypatch.setattr("aither_cli.browser_runtime.chromium_executable", lambda **_kw: None)
    monkeypatch.setattr(doctor_tools, "_chromium_not_needed_reason", lambda: "")
    monkeypatch.setenv("PATH", str(empty_dir))
    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", (str(std_dir),))

    doctor_tools._check_chromium(False)
    out_found = capsys.readouterr().out
    assert f"✓ Chromium ({browser_exe})" in out_found

    monkeypatch.setattr(doctor_tools, "_STANDARD_POSIX_BIN_DIRS", ())
    doctor_tools._check_chromium(False)
    out_missing = capsys.readouterr().out
    assert "Chromium not installed" in out_missing
    assert "awsh pm install chromium" in out_missing
    assert "Hermes" not in browser_runtime.chromium_missing_hint()


def test_auth_status_parser_accepts_optional_provider():
    parser = argparse.ArgumentParser(prog="awsh")
    subparsers = parser.add_subparsers(dest="command")
    build_auth_parser(subparsers, cmd_auth=lambda _args: None)

    bare = parser.parse_args(["auth", "status"])
    assert bare.command == "auth"
    assert bare.auth_action == "status"
    assert bare.provider is None

    specific = parser.parse_args(["auth", "status", "openai-codex"])
    assert specific.command == "auth"
    assert specific.auth_action == "status"
    assert specific.provider == "openai-codex"


def test_bare_auth_status_prints_summary_table_refresh_free(tmp_path, monkeypatch, capsys):
    hermes_home = tmp_path / "home"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    for env_var in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(env_var, raising=False)

    # Bare status must never invoke the network-refreshing Nous status check.
    monkeypatch.setattr(
        auth_mod,
        "get_nous_auth_status",
        lambda: pytest.fail("bare auth status must stay refresh-free"),
    )

    auth_commands.auth_status_command(SimpleNamespace(provider=None))
    out = capsys.readouterr().out
    assert "Auth Provider Status" in out
    assert "PROVIDER" in out and "STATUS" in out
    assert "openai-codex" in out
    assert "nous" in out
    assert "openrouter" in out
    assert "Run `awsh auth status <provider>`" in out
    assert "hermes" not in out.lower()


def test_bare_auth_status_orders_configured_providers_first(tmp_path, monkeypatch, capsys):
    hermes_home = tmp_path / "home"
    hermes_home.mkdir()
    (hermes_home / "auth.json").write_text(
        json.dumps(
            {
                "version": 1,
                "active_provider": "openai-codex",
                "providers": {},
                "credential_pool": {
                    "openai-codex": [
                        {
                            "id": "codex-1",
                            "label": "dev@example.com",
                            "auth_type": "oauth",
                            "priority": 0,
                            "source": "manual:device_code",
                            "access_token": _jwt_with_email("dev@example.com"),
                            "refresh_token": "rt-1",
                            "base_url": "https://chatgpt.com/backend-api/codex",
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key-12345")

    auth_commands.auth_status_command(SimpleNamespace(provider=None))
    out = capsys.readouterr().out
    assert "Active provider: openai-codex" in out
    assert "openai-codex" in out and "logged in" in out and "(active)" in out
    assert "openrouter" in out
    # Configured providers appear ahead of unconfigured providers in the table.
    codex_idx = out.index("openai-codex")
    openrouter_idx = out.index("openrouter")
    anthropic_idx = out.index("anthropic")
    assert codex_idx < anthropic_idx
    assert openrouter_idx < anthropic_idx


def test_auth_status_specific_provider_keeps_working_with_awsh_copy(tmp_path, monkeypatch, capsys):
    hermes_home = tmp_path / "home"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    auth_commands.auth_status_command(SimpleNamespace(provider="openai-codex"))
    out = capsys.readouterr().out
    assert "openai-codex: logged out" in out
    assert "awsh auth add openai-codex --type oauth" in out
    assert "hermes" not in out.lower()


def test_auth_error_copy_uses_awsh_instead_of_hermes():
    from agent.credential_sources import EXTERNAL_LOGINS_NOT_ADOPTED_NOTICE
    from agent.turn_failure_copy import auth_add_command, discontinued_login_remedy, oauth_relogin_command

    exc = auth_commands._unknown_provider_exit("nonexistent-provider-xyz")
    assert "awsh auth" in str(exc)
    assert "hermes" not in str(exc).lower()

    assert oauth_relogin_command("openai-codex") == "awsh auth add openai-codex --type oauth"
    assert oauth_relogin_command("nous") == "awsh portal"
    assert oauth_relogin_command("qwen-oauth") == "awsh model"
    assert auth_add_command("anthropic") == "awsh auth add anthropic"
    assert "hermes" not in discontinued_login_remedy("qwen-oauth").lower()

    invalid_client = str(auth_error_copy.device_flow_error("invalid_client", "bad client"))
    assert "awsh" in invalid_client
    assert "hermes" not in invalid_client.lower()

    net_lines = "\n".join(auth_error_copy.sign_in_failure_lines(ConnectionError("offline")))
    assert "awsh" in net_lines
    assert "hermes" not in net_lines.lower()

    assert "awsh" in EXTERNAL_LOGINS_NOT_ADOPTED_NOTICE
    assert "hermes" not in EXTERNAL_LOGINS_NOT_ADOPTED_NOTICE.lower()
