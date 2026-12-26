"""Tests for Task Engineering operating modes, zero-GPU ``byok-starter``, MCP onboarding, status, and doctor."""

from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path

import pytest


def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    fake_home = tmp_path / "home"
    aither_dir = fake_home / ".aither"
    tui_home = aither_dir / "tui"
    tui_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    for var in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_TOKEN",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENROUTER_API_KEY",
        "AITHER_AUTH_TOKEN",
    ):
        monkeypatch.delenv(var, raising=False)
    return aither_dir, tui_home


def test_mode_list_show_use_and_aliases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    aither_dir, _tui_home = _isolated_home(tmp_path, monkeypatch)
    from aither_cli.mode_cmd import cmd_mode, resolve_mode_id

    assert resolve_mode_id("mode-business-desk") == "business-desk"
    assert resolve_mode_id("mode-iris-eusyra-studio") == "iris-studio"
    assert resolve_mode_id("mode-engineering-team") == "engineering-team"
    assert resolve_mode_id("unknown-xyz") is None

    # List --json
    rc = cmd_mode(argparse.Namespace(mode_action="list", json=True))
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    ids = [m["id"] for m in payload["modes"]]
    assert ids == ["business-desk", "iris-studio", "engineering-team"]
    packs = {m["id"]: m["pack"] for m in payload["modes"]}
    assert packs == {
        "business-desk": "mode-business-desk",
        "iris-studio": "mode-iris-eusyra-studio",
        "engineering-team": "mode-engineering-team",
    }

    # Show engineering-team (human + --mcp-json)
    rc = cmd_mode(argparse.Namespace(mode_action="show", mode_name="engineering-team", mcp_json=True, json=False))
    assert rc == 0
    out = capsys.readouterr().out
    assert "mode-engineering-team" in out
    assert "https://opencopilot.dev/mcp" in out
    assert "https://mcp.aitherium.com/mcp" in out
    assert "https://iris.a30.run/mcp" in out
    assert "https://www.openaw.org/mcp" in out

    # Use iris-studio with byok-starter + --apply-mcp
    rc = cmd_mode(
        argparse.Namespace(
            mode_action="use",
            mode_name="mode-iris-eusyra-studio",
            preset="byok-starter",
            apply_mcp=True,
            sync_router=False,
            json=True,
        )
    )
    assert rc == 0
    used = json.loads(capsys.readouterr().out)
    assert used["ok"] is True
    assert used["mode"] == "iris-studio"
    assert used["pack"] == "mode-iris-eusyra-studio"
    assert used["preset"] == "byok-starter"
    assert set(used["wired_mcp_servers"]) == {"iris-studio", "aitherium", "openaw"}

    state_file = aither_dir / "task_engineering_mode.json"
    assert state_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    state_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert state_data["mode"] == "iris-studio"
    assert state_data["preset"] == "byok-starter"

    # Unknown mode returns exit code 2
    rc = cmd_mode(argparse.Namespace(mode_action="show", mode_name="does-not-exist", mcp_json=False, json=True))
    assert rc == 2


def test_byok_starter_preset_zero_gpu_and_never_leaks_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    aither_dir, _tui_home = _isolated_home(tmp_path, monkeypatch)
    sentinel_secret = "sk-ant-TEST-SUPER-SECRET-DO-NOT-ECHO-998877"
    pk_path = aither_dir / "provider_keys.json"
    pk_path.write_text(json.dumps({"anthropic": sentinel_secret}), encoding="utf-8")
    os.chmod(pk_path, 0o600)

    from aither_cli.aither_model_roster import COPILOT_FUSION_PRESET_SPECS, _fusion_preset_readiness_suffix
    from aither_cli.cli_fusion_command import FUSION_PRESETS, _build_router_policy_payload
    from aither_cli.mode_cmd import cmd_preset, get_byok_starter_status

    assert "byok-starter" in FUSION_PRESETS
    payload = _build_router_policy_payload({"preset": "byok-starter", "tiers": dict(FUSION_PRESETS["byok-starter"])})
    assert payload["allow_cloud_egress"] is True
    assert payload["require_local_gpu"] is False

    spec_ids = [mid for mid, _p, _b in COPILOT_FUSION_PRESET_SPECS]
    assert "aither-fusion-byok-starter" in spec_ids
    assert _fusion_preset_readiness_suffix("byok-starter", {"anthropic": {"configured": True}}) == "✓ ready"
    assert "needs" in _fusion_preset_readiness_suffix("byok-starter", {"anthropic": {"configured": False}})

    st = get_byok_starter_status()
    assert st["require_local_gpu"] is False
    assert st["ready"] is True
    assert "anthropic" in st["ready_providers"]
    assert sentinel_secret not in json.dumps(st)

    # CLI preset list / show / use must never echo raw key
    assert cmd_preset(argparse.Namespace(preset_action="list", json=False)) == 0
    out_list = capsys.readouterr().out
    assert "byok-starter" in out_list
    assert sentinel_secret not in out_list

    assert cmd_preset(argparse.Namespace(preset_action="show", preset_name="byok-starter", json=True)) == 0
    out_show = capsys.readouterr().out
    assert sentinel_secret not in out_show
    parsed = json.loads(out_show)
    assert parsed["preset"]["require_local_gpu"] is False
    assert parsed["preset"]["allow_cloud_egress"] is True

    assert cmd_preset(argparse.Namespace(preset_action="use", preset_name="byok-starter", sync_router=False, json=True)) == 0
    out_use = capsys.readouterr().out
    assert sentinel_secret not in out_use
    assert json.loads(out_use)["ok"] is True


def test_mcp_snippet_and_presets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _isolated_home(tmp_path, monkeypatch)
    from aither_cli.mcp_config import _MCP_PRESETS, cmd_mcp_snippet

    for key in ("aitherium", "iris-studio", "openaw", "opencopilot"):
        assert key in _MCP_PRESETS
        assert _MCP_PRESETS[key]["url"].startswith("https://")

    assert cmd_mcp_snippet(argparse.Namespace(mode_name=None, as_json=True)) == 0
    data = json.loads(capsys.readouterr().out)
    servers = data["mcp_json"]["mcpServers"]
    assert servers["aitherium"]["url"] == "https://mcp.aitherium.com/mcp"
    assert servers["iris-studio"]["url"] == "https://iris.a30.run/mcp"
    assert servers["openaw"]["url"] == "https://www.openaw.org/mcp"
    assert servers["opencopilot"]["url"] == "https://opencopilot.dev/mcp"
    assert "adk mcp deploy" in data["self_deploy_command"]


def test_doctor_task_engineering_audits_and_fixes_provider_keys_perms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    aither_dir, _tui_home = _isolated_home(tmp_path, monkeypatch)
    sentinel_secret = "sk-openai-TEST-MASKED-KEY-12345"
    pk_path = aither_dir / "provider_keys.json"
    pk_path.write_text(json.dumps({"openai": sentinel_secret}), encoding="utf-8")
    if os.name != "nt":
        os.chmod(pk_path, 0o644)

    from aither_cli.doctor_task_eng import _check_task_engineering

    finding = _check_task_engineering(False)
    out = capsys.readouterr().out
    assert "byok-starter" in out
    assert "mcp.aitherium.com" in out
    assert sentinel_secret not in out
    if os.name != "nt":
        assert finding.issues, "Expected 0644 provider_keys.json to be flagged"
        fixed_finding = _check_task_engineering(True)
        out_fix = capsys.readouterr().out
        assert fixed_finding.fixed >= 1
        assert stat.S_IMODE(pk_path.stat().st_mode) == 0o600
        assert sentinel_secret not in out_fix


def test_status_and_slash_commands_surface_mode_and_byok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    aither_dir, _tui_home = _isolated_home(tmp_path, monkeypatch)
    sentinel_secret = "AIza-TEST-GEMINI-SECRET-0000"
    pk_path = aither_dir / "provider_keys.json"
    pk_path.write_text(json.dumps({"google": sentinel_secret}), encoding="utf-8")
    os.chmod(pk_path, 0o600)

    from aither_cli.commands import resolve_command
    from aither_cli.mode_cmd import apply_task_engineering_mode, run_mode_slash_command, run_preset_slash_command
    from aither_cli.status import _task_engineering_summary_lines

    assert resolve_command("mode") is not None
    assert resolve_command("preset") is not None

    apply_task_engineering_mode("business-desk", preset="byok-starter", sync_router=False)
    from aither_cli.config import load_config

    lines = _task_engineering_summary_lines(load_config())
    joined = "\n".join(f"{k} {v}" for k, v in lines)
    assert "business-desk" in joined
    assert "byok-starter" in joined
    assert "mcp.aitherium.com" in joined
    assert sentinel_secret not in joined

    captured: list[str] = []
    res_mode = run_mode_slash_command("show engineering-team", emit=captured.append)
    assert res_mode["ok"] is True
    assert any("mode-engineering-team" in line for line in captured)

    captured.clear()
    res_preset = run_preset_slash_command("list", emit=captured.append)
    assert res_preset["ok"] is True
    assert any("byok-starter" in line for line in captured)


def test_parser_wires_mode_preset_and_mcp_snippet() -> None:
    from aither_cli.main import _build_cli_parser

    parser, _sub = _build_cli_parser()
    ns_mode = parser.parse_args(["mode", "show", "engineering-team", "--json"])
    assert ns_mode.mode_action == "show"
    assert ns_mode.mode_name == "engineering-team"
    assert ns_mode.json is True

    ns_preset = parser.parse_args(["preset", "use", "byok-starter"])
    assert ns_preset.preset_action == "use"
    assert ns_preset.preset_name == "byok-starter"

    ns_mcp = parser.parse_args(["mcp", "snippet", "iris-studio", "--json"])
    assert ns_mcp.mcp_action == "snippet"
    assert ns_mcp.mode_name == "iris-studio"
    assert ns_mcp.as_json is True


def test_lite_flag_aliases_classic_cli_and_disables_early_tui() -> None:
    from aither_cli.main import _build_cli_parser, _wants_tui_early

    parser, _sub = _build_cli_parser()

    ns_top = parser.parse_args(["--lite"])
    assert ns_top.cli is True

    ns_chat = parser.parse_args(["chat", "--lite"])
    assert ns_chat.cli is True

    assert _wants_tui_early(["--lite"]) is False
    assert _wants_tui_early(["chat", "--lite"]) is False


def test_safe_mode_allows_readonly_mode_preset_and_mcp_snippet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    _isolated_home(tmp_path, monkeypatch)
    monkeypatch.setenv("AITHER_IGNORE_USER_CONFIG", "1")
    from aither_cli.main import _build_cli_parser
    from aither_cli.main_ignored_config import _runs_ignoring_config, run_command

    parser, _sub = _build_cli_parser()

    for argv in (
        ["--safe-mode", "mode", "list", "--json"],
        ["--ignore-user-config", "preset", "show", "byok-starter", "--json"],
        ["--safe-mode", "mcp", "snippet", "--json"],
    ):
        ns = parser.parse_args(argv)
        assert _runs_ignoring_config(ns) is True
        rc = run_command(ns)
        assert rc == 0
        out = capsys.readouterr().out
        assert out.strip()

    # Mutating mode/preset commands remain blocked when user config is ignored.
    ns_mut_mode = parser.parse_args(["--safe-mode", "mode", "use", "engineering-team"])
    ns_mut_preset = parser.parse_args(["--safe-mode", "preset", "use", "byok-starter"])
    assert _runs_ignoring_config(ns_mut_mode) is False
    assert _runs_ignoring_config(ns_mut_preset) is False
    with pytest.raises(SystemExit) as exc_info:
        run_command(ns_mut_mode)
    assert exc_info.value.code == 1
    capsys.readouterr()

