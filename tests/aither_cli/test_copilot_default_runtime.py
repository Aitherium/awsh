"""Unit & CLI tests for unified Aither + OpenCopilot + aither-fusion default runtime in ``awsh``."""

from __future__ import annotations

import io
import json
import os
import sys
import types
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from aither_cli import copilot_runtime as cr
from aither_cli._parser import build_top_level_parser, top_level_value_flag_sets
from aither_cli import main as main_mod


@pytest.fixture(autouse=True)
def _isolate_copilot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "AITHER_COPILOT_RUNTIME_STACK",
        "AITHER_COPILOT_WORKFLOW",
        "AITHER_FUSION_ENGINE",
        "AITHER_FUSION_PRESET",
        "AITHER_FUSION_MODE",
        "AITHER_DEFAULT_MODEL",
        "AITHER_LORA_CARTRIDGE",
        "AITHER_COPILOT_AGENTS",
        "AITHER_COPILOT_PACKS",
        "AITHER_NOTEBOOK_TEMPLATE",
        "AITHER_AIONYN_TOKEN",
        "AITHER_AIONYN_SECRET",
        "AITHER_ENTITLEMENTS_PATH",
        "AITHER_HOME",
        "AITHER_HOME_OVERRIDE",
    ):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.setitem(os.environ, k, "")
        monkeypatch.delenv(k, raising=False)


def _clear_copilot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "AITHER_COPILOT_RUNTIME_STACK",
        "AITHER_COPILOT_WORKFLOW",
        "AITHER_FUSION_ENGINE",
        "AITHER_FUSION_PRESET",
        "AITHER_FUSION_MODE",
        "AITHER_DEFAULT_MODEL",
        "AITHER_LORA_CARTRIDGE",
        "AITHER_COPILOT_AGENTS",
        "AITHER_COPILOT_PACKS",
        "AITHER_NOTEBOOK_TEMPLATE",
        "AITHER_AIONYN_TOKEN",
        "AITHER_ENTITLEMENTS_PATH",
        "AITHER_HOME_OVERRIDE",
    ):
        monkeypatch.delenv(k, raising=False)


def test_workflow_flag_registered_in_top_level_and_chat_parsers():
    required, _optional = top_level_value_flag_sets()
    assert "--workflow" in required

    parser, _subparsers, _chat = build_top_level_parser()
    # Before subcommand
    args_pre = parser.parse_args(["--workflow", "deep-research", "chat"])
    assert args_pre.workflow == "deep-research"
    # After subcommand
    args_post = parser.parse_args(["chat", "--workflow", "coding"])
    assert args_post.workflow == "coding"
    # Omitted defaults to None (so runtime resolves default free 'coding')
    args_none = parser.parse_args(["chat"])
    assert args_none.workflow is None


def test_awsh_default_startup_uses_free_coding_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_copilot_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))

    env: dict[str, str] = {}
    resolved = cr.apply_startup_workflow(None, aither_home=tmp_path, env=env)

    assert resolved.workflow.id == "coding"
    assert resolved.workflow.tier == "free"
    assert resolved.workflow.is_default is True
    assert resolved.entitlement.entitled is True
    assert resolved.entitlement.source == "free_default"
    assert env == {
        "AITHER_COPILOT_RUNTIME_STACK": "Aither + OpenCopilot + awsh + awdk",
        "AITHER_COPILOT_WORKFLOW": "coding",
        "AITHER_FUSION_ENGINE": "aither-fusion",
        "AITHER_FUSION_PRESET": "balanced",
        "AITHER_FUSION_MODE": "code_edit",
        "AITHER_DEFAULT_MODEL": "AitherCore-14B-Spine-v2.1",
        "AITHER_LORA_CARTRIDGE": "aithercore/coding",
        "AITHER_COPILOT_AGENTS": "aither,demiurge,ignis",
        "AITHER_COPILOT_PACKS": "codegraph,prospector,headroom,awgit",
        "AITHER_NOTEBOOK_TEMPLATE": "code_review.anb",
    }
    badge = cr.format_runtime_badge(resolved)
    assert "Aither + OpenCopilot + awsh + awdk" in badge
    assert "aither-fusion" in badge
    assert "Coding [Free Default]" in badge


def test_cmd_chat_defaults_to_coding_and_blocks_locked_paid_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _clear_copilot_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))

    parser, _subparsers, chat_parser = build_top_level_parser()
    chat_parser.set_defaults(func=main_mod.cmd_chat)

    captured: dict = {}
    fake_cli = types.ModuleType("cli")
    fake_cli.main = lambda **kwargs: captured.update(kwargs)
    fake_banner = types.ModuleType("aither_cli.banner")
    fake_banner.prefetch_update_check = lambda: None
    fake_skills_sync = types.ModuleType("tools.skills_sync")
    fake_skills_sync.sync_skills = lambda quiet=True: None

    monkeypatch.setitem(sys.modules, "cli", fake_cli)
    monkeypatch.setitem(sys.modules, "aither_cli.banner", fake_banner)
    monkeypatch.setitem(sys.modules, "tools.skills_sync", fake_skills_sync)
    monkeypatch.setattr(main_mod, "_has_any_provider_configured", lambda: True)
    monkeypatch.setattr(main_mod, "_pin_kanban_board_env", lambda: None)

    # 1. Default launch (no --workflow) -> succeeds in free 'coding' mode
    args_default = parser.parse_args(["chat"])
    main_mod.cmd_chat(args_default)
    assert os.environ["AITHER_COPILOT_WORKFLOW"] == "coding"
    assert os.environ["AITHER_FUSION_ENGINE"] == "aither-fusion"
    assert os.environ["AITHER_LORA_CARTRIDGE"] == "aithercore/coding"

    # 2. --workflow deep-research without entitlement -> FAILS CLOSED (exit 2) before launching CLI
    captured.clear()
    args_locked = parser.parse_args(["--workflow", "deep-research", "chat"])
    err_buf = io.StringIO()
    with redirect_stderr(err_buf):
        with pytest.raises(SystemExit) as exc:
            main_mod.cmd_chat(args_locked)
    assert exc.value.code == 2
    assert captured == {}
    assert "copilot_plugin_deep_research" in err_buf.getvalue()
    assert "https://shop.aitherium.com/shop/copilot_plugin_deep_research" in err_buf.getvalue()

    # 3. Grant entitlement -> --workflow deep-research activates cleanly
    (tmp_path / "entitlements.json").write_text(
        json.dumps({"skus": ["copilot_plugin_deep_research"]}),
        encoding="utf-8",
    )
    args_unlocked = parser.parse_args(["--workflow", "deep-research", "chat"])
    main_mod.cmd_chat(args_unlocked)
    assert os.environ["AITHER_COPILOT_WORKFLOW"] == "deep-research"
    assert os.environ["AITHER_FUSION_PRESET"] == "balanced"
    assert os.environ["AITHER_FUSION_MODE"] == "qa"
    assert os.environ["AITHER_LORA_CARTRIDGE"] == "aithercore/aitheros"
    assert os.environ["AITHER_COPILOT_AGENTS"] == "lyra,vera,aither"
    assert os.environ["AITHER_NOTEBOOK_TEMPLATE"] == "deep_research_report.anb"


def test_aionyn_token_unlocks_awsh_workflow_and_rejects_forged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_copilot_env(monkeypatch)
    secret = "awsh-aionyn-test-secret"
    good_tok = cr.encode_aionyn_token(
        {"sub": "dev_1", "exp": 9_999_999_999, "skus": ["copilot_all_access_pass"]},
        secret=secret,
    )
    env: dict[str, str] = {}
    resolved = cr.apply_startup_workflow(
        "security-soc",
        aither_home=tmp_path,
        env=env,
        aionyn_token=good_tok,
        aionyn_secret=secret,
    )
    assert resolved.workflow.id == "security-soc"
    assert resolved.entitlement.source == "aionyn_token"
    assert env["AITHER_FUSION_PRESET"] == "max"
    assert env["AITHER_FUSION_MODE"] == "security_soc"
    assert env["AITHER_LORA_CARTRIDGE"] == "aithercore/engineering"

    with pytest.raises(cr.WorkflowEntitlementError):
        cr.apply_startup_workflow(
            "security-soc",
            aither_home=tmp_path,
            env={},
            aionyn_token=good_tok,
            aionyn_secret="wrong-secret",
        )


def test_awsh_copilot_subcommand_cli_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _clear_copilot_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))

    parser, _subparsers = main_mod._build_cli_parser()

    def _exec(argv: list[str]) -> tuple[int, str, str]:
        args = parser.parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = args.func(args)
        return int(rc or 0), out.getvalue(), err.getvalue()

    # status
    rc, out, err = _exec(["copilot", "status", "--json"])
    assert rc == 0, err
    st = json.loads(out)
    assert st["active_workflow_id"] == "coding"
    assert st["default_runtime"]["fusion_engine"] == "aither-fusion"
    assert st["default_runtime"]["default_model"] == "AitherCore-14B-Spine-v2.1"

    # workflows
    rc, out, err = _exec(["copilot", "workflows", "--json"])
    assert rc == 0, err
    shelf = json.loads(out)
    assert [w["id"] for w in shelf["workflows"]] == [
        "coding", "deep-research", "business-ops", "creative-studio", "security-soc",
    ]
    assert shelf["all_access_sku"] == "copilot_all_access_pass"
    assert shelf["all_access_url"] == "https://shop.aitherium.com/shop/copilot_all_access_pass"

    # install + fail-closed use
    rc, out, err = _exec(["copilot", "install", "deep-research", "--json"])
    assert rc == 0, err
    assert json.loads(out)["installed"] is True

    rc, out, err = _exec(["copilot", "use", "deep-research", "--json"])
    assert rc == 2
    locked = json.loads(out)
    assert locked["ok"] is False
    assert locked["error"] == "workflow_entitlement_required"
    assert locked["shop_sku"] == "copilot_plugin_deep_research"

    # entitled use
    (tmp_path / "entitlements.json").write_text(
        json.dumps({"skus": ["copilot_plugin_deep_research"]}),
        encoding="utf-8",
    )
    rc, out, err = _exec(["copilot", "use", "deep-research", "--json"])
    assert rc == 0, err
    act = json.loads(out)
    assert act["ok"] is True and act["activated"] is True and act["workflow_id"] == "deep-research"
