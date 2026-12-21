"""Behaviour tests for local small-context models, CLI flags, ~/.aither/config.json,
cloud/Google AI Ultra auth, and fresh-install doctor checks."""

from __future__ import annotations

import json
import sys
import types
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


# ── 1. Small-context local & Aitherium models vs generic 64K floor ──────────


class TestSmallContextFloorAndBudget:
    """Aitherium & local small models run at 4K/8K/16K while generic models keep 64K."""

    @pytest.mark.parametrize("model", [
        "aitherbits-4b-v3-omni",
        "aitherbits-4b-v2",
        "aitherium/aitherbits-4b-v3-omni:ignis",
        "aithercore-3b-mixed",
        "aithercore-8b-mixed",
        "aithercore-14b-mixed",
        "bonsai-local",
        "bonsai2-2b",
        "bonsai-27b",
        "aither-small",
    ])
    def test_aither_models_accept_4k_floor(self, model: str) -> None:
        from agent.model_metadata import SMALL_MODEL_MINIMUM_CONTEXT_LENGTH, effective_minimum_context_length

        assert effective_minimum_context_length(model) == SMALL_MODEL_MINIMUM_CONTEXT_LENGTH == 4_096

    def test_generic_models_preserve_64k_floor_unless_explicit_config_or_custom_loopback(self) -> None:
        from agent.model_metadata import (
            MINIMUM_CONTEXT_LENGTH,
            SMALL_MODEL_MINIMUM_CONTEXT_LENGTH,
            effective_minimum_context_length,
        )

        assert effective_minimum_context_length("gemma3:27b", base_url="https://openrouter.ai/api/v1") == MINIMUM_CONTEXT_LENGTH
        assert effective_minimum_context_length("gemma3:27b", base_url="http://127.0.0.1:8422/v1", provider="") == MINIMUM_CONTEXT_LENGTH
        assert effective_minimum_context_length("gemma3:27b", base_url="http://192.168.1.50:8000/v1", provider="custom") == MINIMUM_CONTEXT_LENGTH
        assert effective_minimum_context_length("my-local-gguf", base_url="http://127.0.0.1:8000/v1", provider="custom") == SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
        assert effective_minimum_context_length("custom-hosted", base_url="https://example.invalid/v1", config_context_length=8192) == SMALL_MODEL_MINIMUM_CONTEXT_LENGTH

    def test_aithercore_docker_setup_agrees_with_small_model_floor(self) -> None:
        from agent.model_metadata import SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
        from aither_cli import aithercore_docker_setup as ads

        assert ads.DEFAULT_CTX >= SMALL_MODEL_MINIMUM_CONTEXT_LENGTH == 4_096

    @pytest.mark.parametrize("model,ctx", [
        ("aitherbits-4b-v3-omni", 4096),
        ("bonsai-local", 8192),
        ("aitherbits-4b-v2", 16384),
    ])
    def test_agent_init_and_turn1_prompt_fit_small_windows(self, tmp_path: Path, monkeypatch, model: str, ctx: int) -> None:
        import agent.context_compressor as cc_mod
        from agent.model_metadata import estimate_tokens_rough, _estimate_tools_tokens_rough
        from agent.system_prompt import build_system_prompt
        from run_agent import AIAgent

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(home))
        with patch.object(cc_mod, "get_model_context_length", return_value=ctx):
            agent = AIAgent(
                model=model,
                api_key="local",
                base_url="http://127.0.0.1:8000/v1",
                provider="custom",
                quiet_mode=True,
                skip_memory=True,
            )
        assert agent.context_compressor.context_length == ctx
        prompt = build_system_prompt(agent)
        overhead = estimate_tokens_rough(prompt) + _estimate_tools_tokens_rough(agent.tools)
        # Must leave generous room for user prompt + tool output + assistant reply on Turn 1.
        assert overhead < int(ctx * 0.65), f"Turn 1 overhead {overhead} too large for ctx={ctx}"
        assert len(agent.tools) >= 1
        assert "terminal" in agent.valid_tool_names

    def test_switching_between_local_small_and_cloud_model_does_not_leak_small_floor(self, tmp_path: Path, monkeypatch) -> None:
        import agent.context_compressor as cc_mod
        from run_agent import AIAgent

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(home))
        # First construct a 4K local AitherBits agent.
        with patch.object(cc_mod, "get_model_context_length", return_value=4096):
            local_agent = AIAgent(
                model="aitherbits-4b-v3-omni",
                api_key="local",
                base_url="http://127.0.0.1:8000/v1",
                provider="custom",
                quiet_mode=True,
                skip_memory=True,
            )
        assert local_agent.context_compressor.context_length == 4096
        # Next construct a cloud OpenRouter agent and a Google AI Plan (:8287) bridge agent:
        # full windows and full tool surfaces are preserved without inheriting the 4K compaction.
        with patch.object(cc_mod, "get_model_context_length", return_value=200_000):
            cloud_agent = AIAgent(
                model="anthropic/claude-sonnet-4.6",
                api_key="sk-or-test",
                base_url="https://openrouter.ai/api/v1",
                provider="openrouter",
                quiet_mode=True,
                skip_memory=True,
            )
        assert cloud_agent.context_compressor.context_length == 200_000
        assert len(cloud_agent.tools) > len(local_agent.tools)

        with patch.object(cc_mod, "get_model_context_length", return_value=1_048_576):
            bridge_agent = AIAgent(
                model="gemini-2.5-pro",
                api_key="oauth-bridge-token",
                base_url="http://127.0.0.1:8287/v1",
                provider="custom",
                quiet_mode=True,
                skip_memory=True,
            )
        assert bridge_agent.context_compressor.context_length == 1_048_576
        assert len(bridge_agent.tools) == len(cloud_agent.tools)


# ── 2. Explicit CLI flags & ~/.aither/config.json auto-discovery ────────────


class TestCliFlagsAndSharedConfigDiscovery:
    """Explicit CLI flags bypass first-run setup; ~/.aither/config.json wires adk backends."""

    def test_explicit_cli_provider_flags_bypass_first_run_setup_without_env(self, tmp_path: Path, monkeypatch) -> None:
        import aither_cli.main as main_mod
        from aither_cli._parser import build_top_level_parser

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(home))
        assert not (home / ".env").exists()

        parser, _sub, chat_parser = build_top_level_parser()
        chat_parser.set_defaults(func=main_mod.cmd_chat)
        args = parser.parse_args([
            "chat", "--oneshot", "-q", "hi",
            "--provider", "custom",
            "--base-url", "http://127.0.0.1:8000/v1",
            "--api-key", "local",
            "-m", "aitherbits-4b-v2",
        ])

        captured: dict = {}
        fake_cli = types.ModuleType("cli")
        fake_cli.main = lambda **kwargs: captured.update(kwargs)
        fake_banner = types.ModuleType("aither_cli.banner")
        fake_banner.prefetch_update_check = lambda: None
        fake_skills = types.ModuleType("tools.skills_sync")
        fake_skills.sync_skills = lambda quiet=True: None

        monkeypatch.setitem(sys.modules, "cli", fake_cli)
        monkeypatch.setitem(sys.modules, "aither_cli.banner", fake_banner)
        monkeypatch.setitem(sys.modules, "tools.skills_sync", fake_skills)
        monkeypatch.setattr(main_mod, "_has_any_provider_configured", lambda: False)
        monkeypatch.setattr(main_mod, "_pin_kanban_board_env", lambda: None)
        monkeypatch.setattr("aither_cli.oneshot_http.should_use_direct_http_oneshot", lambda _a: False)
        monkeypatch.setattr(
            main_mod, "_first_run_setup_guard",
            lambda _a: pytest.fail("first-run setup guard must not fire when explicit CLI flags are passed"),
        )

        main_mod.cmd_chat(args)
        assert captured["provider"] == "custom"
        assert captured["base_url"] == "http://127.0.0.1:8000/v1"
        assert captured["api_key"] == "local"
        assert captured["model"] == "aitherbits-4b-v2"

    def test_top_level_oneshot_accepts_base_url_and_api_key(self) -> None:
        from aither_cli._parser import build_top_level_parser
        from aither_cli.gateway_chat_startup import has_explicit_cli_provider

        parser, _sub, _chat = build_top_level_parser()
        args = parser.parse_args([
            "--oneshot", "ping",
            "--provider", "custom",
            "--base-url", "http://127.0.0.1:8000/v1",
            "--api-key", "local",
            "-m", "aitherbits-4b-v3-omni",
        ])
        assert args.oneshot == "ping"
        assert args.base_url == "http://127.0.0.1:8000/v1"
        assert args.api_key == "local"
        assert has_explicit_cli_provider(args) is True

    def test_auto_connect_reads_aither_shared_config_json_from_bonsai_local(self, tmp_path: Path, monkeypatch) -> None:
        import aither_cli.aither_connect as ac
        import aither_cli.local_discovery as ld

        aither_dir = tmp_path / ".aither"
        tui_home = aither_dir / "tui"
        tui_home.mkdir(parents=True)
        (aither_dir / "config.json").write_text(json.dumps({
            "setup_backend": "bonsai",
            "inference_url": "http://127.0.0.1:8090/v1",
            "inference_model": "bonsai-27b",
            "default_backend": "bonsai-local",
            "default_model": "bonsai2-2b",
        }), encoding="utf-8")

        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.delenv("AITHER_AUTO_CONNECT", raising=False)
        monkeypatch.setattr(ac, "read_aither_auth_json", lambda path=None: {"token": "", "base_url": "", "profile": ""})
        monkeypatch.setattr(ld, "discover_live_local_endpoints", lambda **_kw: [])

        saved: dict = {}
        monkeypatch.setattr("aither_cli.config.load_config", lambda: {"model": ""})
        monkeypatch.setattr("aither_cli.config.save_config", lambda cfg: saved.update(cfg))

        assert ac.auto_connect_from_aither_auth(quiet=True) is True
        assert saved["model"]["provider"] == "custom"
        assert saved["model"]["base_url"] == "http://127.0.0.1:8090/v1"
        assert saved["model"]["default"] == "bonsai2-2b"

    def test_auto_connect_reads_google_ai_plan_local_bridge_from_shared_config(self, tmp_path: Path, monkeypatch) -> None:
        import aither_cli.aither_connect as ac
        import aither_cli.local_discovery as ld

        aither_dir = tmp_path / ".aither"
        tui_home = aither_dir / "tui"
        tui_home.mkdir(parents=True)
        (aither_dir / "config.json").write_text(json.dumps({
            "default_backend": "google-ai-plan",
            "inference_url": "http://127.0.0.1:8287/v1",
            "default_model": "gemini-2.5-pro",
        }), encoding="utf-8")

        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.delenv("AITHER_AUTO_CONNECT", raising=False)
        monkeypatch.setattr(ac, "read_aither_auth_json", lambda path=None: {"token": "", "base_url": "", "profile": ""})
        monkeypatch.setattr(ld, "discover_live_local_endpoints", lambda **_kw: [])

        saved: dict = {}
        monkeypatch.setattr("aither_cli.config.load_config", lambda: {"model": {"provider": "auto"}})
        monkeypatch.setattr("aither_cli.config.save_config", lambda cfg: saved.update(cfg))

        assert ac.auto_connect_from_aither_auth(quiet=True) is True
        assert saved["model"]["base_url"] == "http://127.0.0.1:8287/v1"
        assert saved["model"]["default"] == "gemini-2.5-pro"


# ── 3. Bare `awsh auth status` + Google AI Ultra / Cloud / Aitherium auth ───


class TestAuthStatusAndCloudOAuthProviders:
    """Bare `auth status`, per-provider status, and non-TTY `auth add` work cleanly."""

    def test_auth_status_parser_makes_provider_optional(self) -> None:
        from aither_cli._parser import build_top_level_parser
        from aither_cli.subcommands.auth import build_auth_parser

        parser, subparsers, _chat = build_top_level_parser()
        build_auth_parser(subparsers, cmd_auth=lambda _args: None)
        bare = parser.parse_args(["auth", "status"])
        assert bare.auth_action == "status"
        assert bare.provider is None

        named = parser.parse_args(["auth", "status", "google-ai-ultra"])
        assert named.provider == "google-ai-ultra"

    def test_bare_auth_status_prints_all_providers_without_error(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import auth_commands

        aither_dir = tmp_path / ".aither"
        tui_home = aither_dir / "tui"
        tui_home.mkdir(parents=True)
        (aither_dir / "auth.json").write_text(json.dumps({"access_token": "tok-redacted-secret", "profile": "dev"}), encoding="utf-8")
        (aither_dir / "config.json").write_text(json.dumps({
            "default_backend": "google-ai-plan",
            "inference_url": "http://127.0.0.1:8287/v1",
            "default_model": "gemini-2.5-pro",
        }), encoding="utf-8")
        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-key-value")

        auth_commands.auth_status_command(SimpleNamespace(provider=None))
        out = capsys.readouterr().out
        assert "aitherium" in out and "logged in" in out
        assert "google-ai-ultra" in out and ":8287" in out
        assert "gemini" in out and "GEMINI_API_KEY" in out
        assert "openai-codex" in out
        assert "tok-redacted-secret" not in out
        assert "AIza-fake-key-value" not in out
        assert "hermes auth add" not in out

    def test_per_provider_auth_status_for_aitherium_google_and_codex(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import auth_commands

        aither_dir = tmp_path / ".aither"
        tui_home = aither_dir / "tui"
        tui_home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

        for provider in ("aitherium", "google-ai-ultra", "gemini", "openai-codex", "anthropic", "openrouter"):
            auth_commands.auth_status_command(SimpleNamespace(provider=provider))
        out = capsys.readouterr().out
        assert "aitherium: logged out" in out
        assert "google-ai-ultra: logged out" in out
        assert "gemini: logged out" in out
        assert "openai-codex: logged out" in out
        assert "awsh auth add openai-codex --type oauth" in out
        assert "hermes auth add" not in out

    def test_auth_add_google_aitherium_and_api_key_non_tty_messages(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import auth_commands

        aither_dir = tmp_path / ".aither"
        tui_home = aither_dir / "tui"
        tui_home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

        # google-ai-ultra on non-TTY without plugin gives clean actionable guidance (not Unknown provider).
        with pytest.raises(SystemExit) as ultra_exc:
            auth_commands.auth_add_command(SimpleNamespace(provider="google-ai-ultra"))
        msg = str(ultra_exc.value)
        assert "Unknown provider" not in msg
        assert "hermes " not in msg
        assert "aither plugins install google" in msg

        # gemini with explicit --api-key saves GEMINI_API_KEY cleanly non-interactively.
        auth_commands.auth_add_command(SimpleNamespace(provider="gemini", api_key="AIza-test-save"))
        assert "GEMINI_API_KEY=AIza-test-save" in (tui_home / ".env").read_text(encoding="utf-8")

        # aitherium with explicit --api-key writes ~/.aither/auth.json hermetically; without key gives non-TTY hint.
        with pytest.raises(SystemExit) as aither_exc:
            auth_commands.auth_add_command(SimpleNamespace(provider="aitherium"))
        assert "adk login" in str(aither_exc.value)
        assert "Unknown provider" not in str(aither_exc.value)

        auth_commands.auth_add_command(SimpleNamespace(provider="aitherium", api_key="aither-tok-123"))
        saved_auth = json.loads((aither_dir / "auth.json").read_text(encoding="utf-8"))
        saved_token = saved_auth.get("access_token") or (
            saved_auth.get("profiles", {}).get(saved_auth.get("active_profile", "default"), {}).get("access_token")
        )
        assert saved_token == "aither-tok-123"
        capsys.readouterr()  # drain

        # openrouter without --api-key on non-TTY exits cleanly without getpass warning.
        with pytest.raises(SystemExit) as or_exc:
            auth_commands.auth_add_command(SimpleNamespace(provider="openrouter", auth_type="api-key", api_key=None))
        assert "No API key provided." in str(or_exc.value)
        assert "--api-key" in str(or_exc.value)


# ── 4. Doctor: Aither branding, uv tool installs, clean minimal config ──────


class TestDoctorBrandingUvAndMinimalConfig:
    """Fresh uv tool installs and a30.sh/awsh minimal configs pass doctor cleanly."""

    def test_doctor_banner_and_auth_providers_use_aither_branding(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import doctor

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(home))
        monkeypatch.setattr(doctor, "DOCTOR_CHECKS", (("Auth Providers", doctor._check_auth_providers),))

        rc = doctor.run_doctor(Namespace(fix=False, ack=None, live=False))
        out = capsys.readouterr().out
        assert rc == 0
        assert "awsh Doctor" in out
        assert "Hermes Doctor" not in out
        assert "Aitherium account" in out
        assert "Google AI Ultra / Antigravity" in out
        assert "hermes auth add" not in out

    @pytest.mark.platforms("posix")
    def test_doctor_recognizes_uv_tool_install_without_hermes_venv_error(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import doctor, doctor_platform

        uv_root = tmp_path / "uv" / "tools" / "awsh-tui" / "lib" / "python3.12" / "site-packages"
        uv_root.mkdir(parents=True)
        bin_dir = tmp_path / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        awsh_bin = bin_dir / "awsh"
        awsh_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        awsh_bin.chmod(0o755)

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        monkeypatch.setenv("AITHER_HOME", str(home))
        monkeypatch.setenv("PATH", str(bin_dir))
        monkeypatch.setattr(doctor, "PROJECT_ROOT", uv_root)
        monkeypatch.setattr(doctor, "AITHER_HOME", home)
        monkeypatch.setattr(doctor, "DOCTOR_CHECKS", ((None, doctor_platform._check_command_installation),))

        rc = doctor.run_doctor(Namespace(fix=False, ack=None, live=False))
        out = capsys.readouterr().out
        assert rc == 0
        assert "awsh command managed by uv" in out
        assert "Repair or reinstall the Hermes launcher" not in out

    def test_doctor_accepts_minimal_unversioned_a30_config(self, tmp_path: Path, monkeypatch, capsys) -> None:
        from aither_cli import doctor, doctor_config

        home = tmp_path / ".aither" / "tui"
        home.mkdir(parents=True)
        (home / "config.yaml").write_text(
            "skills:\n  index_mode: lazy\nmodel:\n  provider: custom\n  base_url: http://127.0.0.1:8000/v1\n  default: aitherbits-4b-v3-omni\n  context_length: 4096\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("AITHER_HOME", str(home))
        monkeypatch.setattr(doctor, "AITHER_HOME", home)
        monkeypatch.setattr(doctor, "DOCTOR_CHECKS", (("Configuration Files", doctor_config._check_config_drift),))

        rc = doctor.run_doctor(Namespace(fix=False, ack=None, live=False))
        out = capsys.readouterr().out
        assert rc == 0
        assert "Config schema valid" in out
        assert "Config version outdated" not in out
