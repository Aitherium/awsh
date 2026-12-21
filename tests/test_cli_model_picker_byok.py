"""Focused tests for prompt_toolkit `/model` BYOK connect flow, Fusion shortcut, and oversized local model gate."""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from aither_cli.aither_model_roster import (
    activate_local_aither_model,
    build_local_aither_roster_models,
    find_roster_entry,
    hardware_fit_label,
    model_exceeds_host_memory,
    strip_picker_badge,
)
from aither_cli.cli_model_switch_mixin import (
    MODEL_PICKER_CONNECT_LABEL,
    MODEL_PICKER_FUSION_CONFIGURE_LABEL,
    _picker_connect_rows,
    _picker_provider_stage_rows,
)


def _make_picker_cli(with_app: bool = False):
    from cli import AitherCLI

    cli = AitherCLI.__new__(AitherCLI)
    cli._model_picker_state = None
    cli._secret_state = None
    cli._secret_deadline = 0
    cli._sudo_state = None
    cli._modal_input_snapshot = None
    cli._last_invalidate = 0.0
    cli.reasoning_config = None
    cli.model = "gemini-4-neon"
    cli.provider = "google-ai-ultra"
    cli.base_url = ""
    cli.api_key = ""
    if with_app:
        buf = SimpleNamespace(text="", cursor_position=0, reset=MagicMock())
        cli._app = SimpleNamespace(current_buffer=buf, invalidate=MagicMock())
    else:
        cli._app = None
    cli._invalidate = MagicMock()
    cli._paint_now = MagicMock()
    return cli


# ---------------------------------------------------------------------------
# 1. Screen-1 prompt_toolkit `/model` layout: Fusion shortcut + updated Connect label
# ---------------------------------------------------------------------------


def test_screen1_places_fusion_configure_under_fusion_and_updates_connect_label():
    providers = [
        {"slug": "google-ai-ultra", "name": "Google AI Ultra plan", "models": ["gemini-4-neon"], "is_current": False},
        {
            "slug": "custom:aither-copilot-fusion",
            "name": "Aither Copilot Fusion (Sovereign $0)",
            "models": ["aither-fusion-sovereign"],
            "fusion_presets": True,
            "is_current": False,
        },
        {
            "slug": "custom:local-awzeal-d-(:10000)",
            "name": "Local awzeal-d (:10000)",
            "models": ["aitherzeal-35b-orchestrator"],
            "is_current": True,
        },
    ]

    rows = _picker_provider_stage_rows(providers)
    kinds = [r["kind"] for r in rows]
    assert kinds == ["provider", "provider", "fusion_configure", "provider", "connect", "cancel"]
    assert rows[2]["label"] == MODEL_PICKER_FUSION_CONFIGURE_LABEL
    assert rows[4]["label"] == MODEL_PICKER_CONNECT_LABEL
    assert "DeepSeek V4.1" in MODEL_PICKER_CONNECT_LABEL
    assert "OpenRouter" in MODEL_PICKER_CONNECT_LABEL
    assert "Fusion" in MODEL_PICKER_CONNECT_LABEL

    # _open_model_picker highlights the current provider (index 3, AFTER the inserted Fusion configure row!).
    cli = _make_picker_cli()
    cli._open_model_picker(providers, "aitherzeal-35b-orchestrator", "Local awzeal-d (:10000)")
    assert cli._model_picker_state["selected"] == 3

    # Rendered fragments include both new rows in order.
    fragments = cli._get_model_picker_display_fragments()
    rendered = "".join(text for _, text in fragments)
    assert MODEL_PICKER_FUSION_CONFIGURE_LABEL in rendered
    assert "+ Connect / Add API Key" in rendered
    assert "DeepSeek V4.1" in rendered
    assert "Fusion" in rendered
    assert rendered.index("Aither Copilot Fusion") < rendered.index(MODEL_PICKER_FUSION_CONFIGURE_LABEL)
    assert rendered.index(MODEL_PICKER_FUSION_CONFIGURE_LABEL) < rendered.index("❯ Local awzeal-d (:10000)")


def test_selecting_top_level_fusion_configure_row_invokes_cmd_fusion():
    providers = [
        {"slug": "custom:aither-copilot-fusion", "name": "Aither Copilot Fusion (Sovereign $0)", "models": ["aither-fusion-sovereign"], "fusion_presets": True},
        {"slug": "custom:local-awzeal-d-(:10000)", "name": "Local awzeal-d (:10000)", "models": ["aitherzeal-35b-orchestrator"]},
    ]
    cli = _make_picker_cli()
    fusion_calls: list[str] = []
    cli._cmd_fusion = lambda cmd: fusion_calls.append(cmd)
    cli._open_model_picker(providers, "aitherzeal-35b-orchestrator", "Local awzeal-d (:10000)")

    # Row 1 is "+ Configure Copilot Fusion tiers & API keys" right under Fusion.
    cli._model_picker_state["selected"] = 1
    cli._handle_model_picker_selection(persist_global=False)

    assert cli._model_picker_state is None
    assert fusion_calls == ["/fusion"]


# ---------------------------------------------------------------------------
# 2. Interactive Connect submenu + Esc / Back navigation + masked status booleans
# ---------------------------------------------------------------------------


def test_connect_submenu_lists_byok_providers_and_navigates_cleanly(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / "tui"))
    monkeypatch.setattr("aither_cli.aither_connect._aither_dir", lambda: tmp_path / ".aither")
    for var in ("DEEPSEEK_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-super-secret-should-never-appear")

    providers = [{"slug": "google-ai-ultra", "name": "Google AI Ultra plan", "models": ["gemini-4-neon"], "is_current": True}]
    cli = _make_picker_cli()
    cli._open_model_picker(providers, "gemini-4-neon", "Google AI Ultra plan")

    rows = _picker_provider_stage_rows(providers)
    connect_idx = next(i for i, r in enumerate(rows) if r["kind"] == "connect")
    cli._model_picker_state["selected"] = connect_idx
    cli._handle_model_picker_selection(persist_global=False)

    assert cli._model_picker_state["stage"] == "connect"
    connect_rows = cli._model_picker_state["connect_rows"]
    slugs = [r["spec"].slug for r in connect_rows if r["kind"] == "api_key"]
    assert slugs[:5] == ["deepseek", "openrouter", "gemini", "anthropic", "openai-api"]

    or_row = next(r for r in connect_rows if r["kind"] == "api_key" and r["spec"].slug == "openrouter")
    assert "OPENROUTER_API_KEY · ✓ configured" in or_row["label"]
    rendered = "".join(text for _, text in cli._get_model_picker_display_fragments())
    assert "Connect Provider / Add API Key" in rendered
    assert "DEEPSEEK_API_KEY · + add key" in rendered
    assert "OPENROUTER_API_KEY" in rendered and "✓" in rendered
    # Secret must NEVER appear anywhere in rendered picker chrome.
    assert "sk-or-super-secret" not in rendered

    # Down arrow advances within connect stage, clamped at final row.
    fake_event = SimpleNamespace(app=SimpleNamespace(invalidate=MagicMock(), current_buffer=SimpleNamespace(reset=MagicMock())))
    for _ in range(len(connect_rows) + 3):
        cli._tui_model_picker_down(fake_event)
    assert cli._model_picker_state["selected"] == len(connect_rows) - 1

    # Esc in connect stage steps back to provider stage on the Connect row (does NOT close picker).
    cli._tui_model_picker_escape(fake_event)
    assert cli._model_picker_state["stage"] == "provider"
    assert cli._model_picker_state["selected"] == connect_idx


# ---------------------------------------------------------------------------
# 3. Masked API-key entry (TUI `_secret_state` + headless `masked_secret_prompt`)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider_slug", "env_var", "fusion_slug", "example_model"),
    [
        ("deepseek", "DEEPSEEK_API_KEY", "deepseek", "deepseek-v4.1-flash"),
        ("openrouter", "OPENROUTER_API_KEY", "openrouter", "deepseek/deepseek-v4.1-flash"),
        ("gemini", "GEMINI_API_KEY", "google", "gemini-4-neon"),
        ("anthropic", "ANTHROPIC_API_KEY", "anthropic", "claude-opus-5-5"),
        ("openai-api", "OPENAI_API_KEY", "openai", "gpt-6.2-sol"),
    ],
)
def test_tui_connect_masked_secret_saves_0600_env_and_provider_keys_without_echoing(
    tmp_path: Path, monkeypatch, provider_slug: str, env_var: str, fusion_slug: str, example_model: str
):
    import cli as cli_mod

    aither_home = tmp_path / "tui"
    aither_home.mkdir(parents=True)
    aither_root = tmp_path / ".aither"
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    monkeypatch.setattr("aither_cli.aither_connect._aither_dir", lambda: aither_root)
    monkeypatch.setenv("AITHER_DISABLE_LOCAL_DISCOVERY", "1")
    monkeypatch.delenv(env_var, raising=False)

    secret_val = f"sk-live-{provider_slug}-9876543210-secret"
    printed: list[str] = []
    monkeypatch.setattr(cli_mod, "_cprint", lambda msg="": printed.append(str(msg)))

    cli = _make_picker_cli(with_app=True)
    cli._model_picker_state = {
        "stage": "connect",
        "providers": [],
        "connect_rows": _picker_connect_rows(),
        "selected": 0,
    }
    target_idx = next(
        i for i, r in enumerate(cli._model_picker_state["connect_rows"])
        if r["kind"] == "api_key" and r["spec"].slug == provider_slug
    )
    cli._model_picker_state["selected"] = target_idx

    cli._handle_model_picker_selection(persist_global=False)

    # Picker closed and prompt_toolkit masked _secret_state is now active!
    assert cli._model_picker_state is None
    assert cli._secret_state is not None
    assert cli._secret_state["var_name"] == env_var

    # Simulate user pasting key into PasswordProcessor-masked prompt and pressing Enter.
    cli._submit_secret_response(f"  {secret_val}\n")

    # Wait briefly for daemon saver thread to finish persisting and printing confirmation.
    env_path = aither_home / ".env"
    pk_path = aither_root / "provider_keys.json"
    deadline = time.time() + 3.0
    while (not env_path.is_file() or not pk_path.is_file() or not printed) and time.time() < deadline:
        time.sleep(0.02)

    assert env_path.is_file()
    assert pk_path.is_file()
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(pk_path.stat().st_mode) == 0o600

    assert f"{env_var}={secret_val}" in env_path.read_text(encoding="utf-8")
    assert json.loads(pk_path.read_text(encoding="utf-8"))[fusion_slug] == secret_val
    assert os.environ.get(env_var) == secret_val

    output = "\n".join(printed)
    assert secret_val not in output  # NEVER echo the secret!
    assert env_var in output
    assert "/model" in output
    assert example_model in output

    # For DeepSeek, verify deepseek-v4.1-flash is immediately selectable in build_models_payload!
    if provider_slug == "deepseek":
        from aither_cli.inventory import ConfigContext, build_models_payload

        ctx = ConfigContext(current_provider="", current_model="", current_base_url="", user_providers={}, custom_providers=[])
        payload = build_models_payload(
            ctx, for_picker=True, non_blocking_catalogs=True, probe_custom_providers=False, probe_current_custom_provider=False
        )
        ds_row = next((r for r in payload["providers"] if r["slug"] == "deepseek"), None)
        assert ds_row is not None
        assert "deepseek-v4.1-flash" in ds_row["models"]


def test_headless_connect_uses_masked_prompt_and_handles_cancel(tmp_path: Path, monkeypatch):
    import cli as cli_mod

    aither_home = tmp_path / "tui"
    aither_home.mkdir(parents=True)
    aither_root = tmp_path / ".aither"
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    monkeypatch.setattr("aither_cli.aither_connect._aither_dir", lambda: aither_root)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    printed: list[str] = []
    monkeypatch.setattr(cli_mod, "_cprint", lambda msg="": printed.append(str(msg)))

    # 1. Empty input (cancelled) writes nothing.
    cli = _make_picker_cli(with_app=False)
    cli._model_picker_state = {"stage": "connect", "providers": [], "connect_rows": _picker_connect_rows(), "selected": 0}
    with patch("aither_cli.secret_prompt.masked_secret_prompt", return_value=""):
        cli._handle_model_picker_selection(persist_global=False)
    assert not (aither_home / ".env").exists()
    assert not (aither_root / "provider_keys.json").exists()
    assert any("Cancelled" in line for line in printed)

    # 2. Valid key via masked_secret_prompt saves 0600 without echoing.
    printed.clear()
    cli._model_picker_state = {"stage": "connect", "providers": [], "connect_rows": _picker_connect_rows(), "selected": 0}
    with patch("aither_cli.secret_prompt.masked_secret_prompt", return_value="sk-ds-headless-secret-42"):
        cli._handle_model_picker_selection(persist_global=False)
    assert "DEEPSEEK_API_KEY=sk-ds-headless-secret-42" in (aither_home / ".env").read_text(encoding="utf-8")
    assert json.loads((aither_root / "provider_keys.json").read_text(encoding="utf-8"))["deepseek"] == "sk-ds-headless-secret-42"
    assert "sk-ds-headless-secret-42" not in "\n".join(printed)
    assert "deepseek-v4.1-flash" in "\n".join(printed)


# ---------------------------------------------------------------------------
# 4. Oversized installable local models: badge & pull gate (`aither_model_roster.py`)
# ---------------------------------------------------------------------------


def test_oversized_apex_models_marked_too_large_and_gated_before_pull(monkeypatch):
    apex_284 = find_roster_entry("aitherapex-284b")
    apex_552 = find_roster_entry("aitherapex-552b")
    zeal_lb2 = find_roster_entry("aitherzeal-35b-lb2")
    assert apex_284 is not None and apex_552 is not None and zeal_lb2 is not None

    # On a 12 GiB RTX 5070 + 30.6 GiB RAM laptop:
    assert model_exceeds_host_memory(apex_284, vram_mb=12231, ram_mb=31358) is True
    assert model_exceeds_host_memory(apex_552, vram_mb=12231, ram_mb=31358) is True
    assert model_exceeds_host_memory(zeal_lb2, vram_mb=12231, ram_mb=31358) is False

    compat_284, label_284 = hardware_fit_label(apex_284, vram_mb=12231, ram_mb=31358)
    assert compat_284 is False
    assert label_284 == "needs 96GB+ / DGX · too large for this box"

    compat_552, label_552 = hardware_fit_label(apex_552, vram_mb=12231, ram_mb=31358)
    assert compat_552 is False
    assert label_552 == "needs 120GB+ / DGX · too large for this box"

    models, meta = build_local_aither_roster_models(
        ["aitherzeal-35b-orchestrator"],
        health={"status": "ok", "model": "aitherzeal-35b-orchestrator", "max_ctx": 262144, "kv_quant": "tq2"},
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=31358,
    )
    # Oversized 284B/552B tiers are hidden from default clickable local rows on a 30.6 GiB RAM box:
    assert not any(m.startswith("aitherapex-284b") for m in models)
    assert not any(m.startswith("aitherapex-552b") for m in models)

    # When explicitly included (include_oversized=True), they carry the too-large badge and metadata:
    models_all, meta_all = build_local_aither_roster_models(
        ["aitherzeal-35b-orchestrator"],
        health={"status": "ok", "model": "aitherzeal-35b-orchestrator", "max_ctx": 262144, "kv_quant": "tq2"},
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=31358,
        include_oversized=True,
    )
    row_284 = next(m for m in models_all if m.startswith("aitherapex-284b  [installable"))
    row_552 = next(m for m in models_all if m.startswith("aitherapex-552b  [installable"))
    assert "needs 96GB+ / DGX · too large for this box" in row_284
    assert "needs 120GB+ / DGX · too large for this box" in row_552
    assert meta_all[row_284]["too_large_for_host"] is True
    assert meta_all[row_552]["too_large_for_host"] is True
    assert strip_picker_badge(row_284) == "aitherapex-284b"
    assert strip_picker_badge(row_552) == "aitherapex-552b"

    # On a 128 GiB DGX Spark they DO appear as clickable installable pulls by default:
    models_dgx, _ = build_local_aither_roster_models(
        [],
        health=None,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=0,
        ram_mb=131072,
    )
    assert any(m.startswith("aitherapex-284b  [installable") for m in models_dgx)
    assert any(m.startswith("aitherapex-552b  [installable") for m in models_dgx)

    # Attempting to activate/pull aitherapex-284b on this 30.6 GiB RAM laptop is GATED before `adk models pull`!
    subprocess_called: list = []

    def _forbid_pull(*args, **kwargs):
        subprocess_called.append(args)
        raise AssertionError("Must NEVER invoke `adk models pull` for an oversized model on a 30.6 GiB box")

    monkeypatch.delenv("AITHER_ALLOW_OVERSIZED_PULL", raising=False)
    with patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 31358, "RTX 5070")):
        res = activate_local_aither_model(
            row_284,
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=_forbid_pull,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aitherzeal-35b-orchestrator"},
            scan_ggufs_fn=lambda: ({}, []),
        )
    assert res.ok is False
    assert subprocess_called == []
    assert "exceeds this machine's memory" in res.error_message
    assert "adk models pull aitherapex-284b" in res.error_message

    # On a 128 GiB DGX Spark unified box, Apex fits cleanly (not marked too large).
    compat_dgx, label_dgx = hardware_fit_label(apex_284, vram_mb=0, ram_mb=131072)
    assert compat_dgx is True
    assert "too large" not in label_dgx
