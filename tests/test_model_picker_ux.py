"""Comprehensive tests for the awsh `/model` picker UX and complete 5-family Aither Model Roster."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aither_cli.aither_model_roster import (
    AITHER_5_FAMILY_ROSTER,
    FUSION_CONFIGURE_ACTION,
    LocalActivationResult,
    activate_local_aither_model,
    build_local_aither_roster_models,
    clear_roster_caches,
    deduplicate_awzeal_model_ids,
    enrich_picker_rows,
    find_roster_entry,
    hardware_fit_label,
    is_fusion_configure_action,
    match_gguf_to_roster,
    resolve_loaded_canonical_id,
    scan_local_aither_ggufs,
    strip_picker_badge,
)


EXPECTED_5_FAMILY_IDS = {
    # AitherBits
    "aitherbits-4b-v3-omni",
    "aitherbits-4b-v2",
    # AitherCore
    "aithercore-3b-mixed",
    "aithercore-8b-mixed",
    "aithercore-14b-mixed",
    "aithercore-14b-spine-v2.1-mixed",
    # AitherZeal
    "aitherzeal-35b-lb2",
    "aitherzeal-35b-128e",
    "aitherzeal-35b-v2.1",
    "aitherzeal-35b-orchestrator",
    "aitherzeal-35b-engineer",
    # AitherGale
    "aithergale-95b-mixedv3",
    "aithergale-95b-ptq1",
    # AitherApex
    "aitherapex-284b",
    "aitherapex-552b",
}

EXPECTED_FUSION_PRESETS = {
    "aither-fusion-standard",
    "aither-fusion-sovereign",
    "aither-fusion-balanced",
    "aither-fusion-max",
    "aither-fusion-fast",
    "aither-fusion-hybrid-deepseek",
    "aither-fusion-hybrid-neon",
}


# ---------------------------------------------------------------------------
# 1. Complete 5-Family Aither Model Roster across roster, catalog.json, static catalog
# ---------------------------------------------------------------------------


def test_5_family_roster_complete_in_all_sources():
    roster_ids = {e.id for e in AITHER_5_FAMILY_ROSTER}
    assert EXPECTED_5_FAMILY_IDS.issubset(roster_ids)
    assert {e.family for e in AITHER_5_FAMILY_ROSTER} == {
        "AitherBits",
        "AitherCore",
        "AitherZeal",
        "AitherGale",
        "AitherApex",
    }

    # local_runtime/catalog.json
    from aither_cli.local_runtime.catalog import CATALOG

    catalog_ids = {entry.id for entry in CATALOG}
    missing_catalog = EXPECTED_5_FAMILY_IDS - catalog_ids
    assert not missing_catalog, f"Missing from catalog.json: {missing_catalog}"
    # Upstream entries stay intact.
    assert "qwen3.8-27b" in catalog_ids

    # models_catalog_static.py
    from aither_cli.models_catalog_static import AITHER_MODEL_FAMILIES, COPILOT_FUSION_PRESETS

    assert {item["family"] for item in AITHER_MODEL_FAMILIES} == {
        "AitherBits",
        "AitherCore",
        "AitherZeal",
        "AitherGale",
        "AitherApex",
    }
    static_ids = {mid for item in AITHER_MODEL_FAMILIES for mid in item["models"]}
    assert EXPECTED_5_FAMILY_IDS <= static_ids
    assert set(COPILOT_FUSION_PRESETS) == EXPECTED_FUSION_PRESETS


# ---------------------------------------------------------------------------
# 2. Alias Deduplication (:10000 awzeal & :8150 standby router)
# ---------------------------------------------------------------------------


def test_deduplicate_7_awzeal_35b_aliases_to_one_canonical_loaded_entry():
    raw_aliases = [
        "aitherzeal-35b-5070",
        "aitherzeal-35b",
        "aitherzeal-35b-v2",
        "aitherzeal-35b-v2-128e",
        "aither-zeal-35b",
        "aither-vision",
        "default",
    ]
    health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        "vision": True,
        "max_ctx": 262144,
        "kv_quant": "tq2",
        "kv_tokens_capacity": 524288,
    }

    deduped = deduplicate_awzeal_model_ids(raw_aliases, health=health)
    assert deduped == ["aitherzeal-35b-v2-128e"]

    # Heuristic dedup (no /health available, e.g. cached config.yaml list) still collapses all 7!
    deduped_no_health = deduplicate_awzeal_model_ids(raw_aliases, health=None)
    assert deduped_no_health == ["aitherzeal-35b-v2-128e"]

    # Preserves :lora variants alongside the single canonical base entry.
    deduped_lora = deduplicate_awzeal_model_ids([*raw_aliases, "aitherzeal-35b-v2-128e:ignis"], health=health)
    assert deduped_lora == ["aitherzeal-35b-v2-128e", "aitherzeal-35b-v2-128e:ignis"]

    # Rendered picker label matches the exact canonical badge contract.
    models, meta = build_local_aither_roster_models(
        raw_aliases,
        health=health,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=30720,
    )
    assert models[0] == "aitherzeal-35b-v2-128e  [loaded · 256K tq2 · GPU · vision]"
    assert meta[models[0]]["context_length"] == 262144
    assert meta[models[0]]["kv_quant"] == "tq2"
    assert meta[models[0]]["aitherkvcache"] is True
    # None of the duplicate aliases appear anywhere in the picker list.
    bare_ids = {strip_picker_badge(m) for m in models}
    for dup in ("aitherzeal-35b-5070", "aitherzeal-35b", "aitherzeal-35b-v2", "aither-zeal-35b", "aither-vision", "default"):
        assert dup not in bare_ids


def test_deduplicate_awzeal_bonsai_c_and_respect_live_vision_flag():
    raw_aliases = [
        "aitherbits-4b-v3-omni",
        "aitherbits-4b",
        "aither-bits-4b",
        "aitherbits-4b-omni",
    ]
    health = {
        "status": "ok",
        "engine": "awzeal-bonsai-c",
        "model": "aitherbits-4b-v3-omni",
        "gguf": "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf",
        "mmproj": None,
        "vision": False,
        "n_ctx": 32768,
    }
    models, _meta = build_local_aither_roster_models(
        raw_aliases,
        health=health,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=30720,
    )
    assert models[0] == "aitherbits-4b-v3-omni  [loaded · 32K tq2 · CPU]"
    # Because aitherbits-4b-v3-omni is loaded, it must not be duplicated later as installable/on-disk.
    assert sum(1 for m in models if strip_picker_badge(m) == "aitherbits-4b-v3-omni") == 1


def test_local_discovery_probe_awzeal_details_deduplicates_qwen4_v2_and_extracts_kv():
    from aither_cli.local_discovery import _ProbeCandidate, _probe_awzeal_details

    health_payload = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        "max_ctx": 262144,
        "kv_quant": "tq2",
        "kv_tokens_capacity": 524288,
    }
    raw_models = [
        "aitherzeal-35b-5070",
        "aitherzeal-35b",
        "aitherzeal-35b-v2",
        "aitherzeal-35b-v2-128e",
        "aither-zeal-35b",
        "aither-vision",
        "default",
    ]
    cand = _ProbeCandidate(
        host="127.0.0.1",
        port=10000,
        kind="awzeal",
        label="Local awzeal-d (:10000)",
        provider_key="local-awzeal-10000",
        scope="local",
        scheme="http",
        ssl_verify=False,
    )
    with patch("aither_cli.local_discovery._http_get_json", return_value=health_payload):
        _label, models, ctx, kv_q, kv_cap, akv = _probe_awzeal_details(cand, raw_models, None, 0.5)
    assert models == ["aitherzeal-35b-v2-128e"]
    assert ctx == 262144
    assert kv_q == "tq2"
    assert kv_cap == 524288
    assert akv is True


# ---------------------------------------------------------------------------
# 3. Multi-Dir GGUF Scanning & Companion / MoLoRA-Router Filtering
# ---------------------------------------------------------------------------


def test_scan_local_aither_ggufs_finds_all_dirs_and_excludes_companions(tmp_path: Path):
    awnix_dir = tmp_path / ".local" / "share" / "awnix" / "models"
    gale_dir = awnix_dir / "aithergale-95b"
    src_dir = awnix_dir / "aitherbits-src"
    aither_dir = tmp_path / ".aither" / "models"
    audit_dir = tmp_path / ".cache" / "aither-audit-models"
    for d in (awnix_dir, gale_dir, src_dir, aither_dir, audit_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Real servable GGUFs across all 3 directories + subdir
    (awnix_dir / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherCore-8B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (gale_dir / "AitherGale-95B-MixedV3-Hadamard.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (aither_dir / "AitherCore-14B-Hadamard-PTQ2_A32.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    # Duplicate in audit cache (must dedupe) + unique 3B in audit cache
    (audit_dir / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (audit_dir / "AitherCore-3B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)

    # Companion / non-servable GGUFs that MUST be excluded
    (awnix_dir / "mmproj-AitherBits-4B-v3-F16.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "audioproj-AitherBits-4B-v3-F16.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "AitherCore-14B-Mixed-5Expert-MoLoRA-Router.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "AitherCore-14B-Rank64-Delta.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "AitherCore-14B-Reasoning-LoRA.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (src_dir / "draft-weight.gguf").write_bytes(b"GGUF" + b"\0" * 32)

    by_id, extras = scan_local_aither_ggufs(extra_dirs=[awnix_dir, aither_dir, audit_dir])
    assert set(by_id) == {
        "aitherbits-4b-v3-omni",
        "aithercore-3b-mixed",
        "aithercore-8b-mixed",
        "aithercore-14b-ptq2",
        "aitherzeal-35b-128e",
        "aithergale-95b-mixedv3",
    }
    assert extras == []
    # Deduplicated to the first (awnix) path.
    assert by_id["aitherbits-4b-v3-omni"].parent == awnix_dir


# ---------------------------------------------------------------------------
# 4. Full build_models_payload() + Copilot Fusion Presets + Badges
# ---------------------------------------------------------------------------


def test_build_models_payload_complete_roster_and_clean_fusion_presets(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither" / "tui"))
    monkeypatch.setenv("AITHER_DISABLE_LOCAL_DISCOVERY", "1")
    clear_roster_caches()

    # Stage representative GGUFs across families on disk
    awnix_dir = tmp_path / ".local" / "share" / "awnix" / "models"
    gale_dir = awnix_dir / "aithergale-95b"
    gale_dir.mkdir(parents=True, exist_ok=True)
    (awnix_dir / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherCore-3B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherCore-8B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherCore-14B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (awnix_dir / "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (gale_dir / "AitherGale-95B-MixedV3-Hadamard.gguf").write_bytes(b"GGUF" + b"\0" * 64)

    from aither_cli.inventory import ConfigContext, build_models_payload

    stale_awzeal_aliases = [
        "aitherzeal-35b-5070",
        "aitherzeal-35b",
        "aitherzeal-35b-v2",
        "aitherzeal-35b-v2-128e",
        "aither-zeal-35b",
        "aither-vision",
        "default",
    ]
    stale_fusion_dump = [
        *stale_awzeal_aliases,
        "aither-small",
        "aither-orchestrator",
        "deepseek-v4-flash-pool",
        "aither-coding",
    ]
    custom_providers = [
        {
            "name": "Local awzeal-d (:10000)",
            "base_url": "http://127.0.0.1:10000/v1",
            "api_key": "no-key-required",
            "models": stale_awzeal_aliases,
        },
        {
            "name": "Aither Copilot Fusion (Sovereign $0)",
            "base_url": "http://127.0.0.1:8150/v1",
            "api_key": "no-key-required",
            "models": stale_fusion_dump,
        },
    ]
    ctx = ConfigContext(
        current_provider="custom:local-awzeal-d-(:10000)",
        current_model="aitherzeal-35b-5070",
        current_base_url="http://127.0.0.1:10000/v1",
        user_providers={},
        custom_providers=custom_providers,
    )

    fake_health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        "vision": True,
        "max_ctx": 262144,
        "kv_quant": "tq2",
        "kv_tokens_capacity": 524288,
    }
    with (
        patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=fake_health),
        patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 30720, "RTX 5070")),
    ):
        payload = build_models_payload(
            ctx,
            capabilities=True,
            for_picker=True,
            probe_custom_providers=False,
            probe_current_custom_provider=False,
            non_blocking_catalogs=True,
        )

    providers_by_name = {p["name"]: p for p in payload["providers"]}
    assert "Local awzeal-d (:10000)" in providers_by_name
    assert "Aither Copilot Fusion (Sovereign $0)" in providers_by_name

    # ── Local awzeal-d (:10000) assertions ──
    local_row = providers_by_name["Local awzeal-d (:10000)"]
    local_models = local_row["models"]
    assert local_models[0] == "aitherzeal-35b-v2-128e  [loaded · 256K tq2 · GPU · vision]"
    # Zero duplicate alias spam (including current_model not re-prepended as bare alias!)
    bare_local = [strip_picker_badge(m) for m in local_models]
    for spam in (
        "aitherzeal-35b-5070",
        "aitherzeal-35b",
        "aitherzeal-35b-v2",
        "aither-zeal-35b",
        "aither-vision",
        "aither-coding",
        "aither-small",
        "aither-orchestrator",
        "deepseek-v4-flash-pool",
        "aitherbits-4b",
        "aither-bits-4b",
        "aitherbits-4b-omni",
        "default",
    ):
        assert spam not in bare_local
    assert not any(m.lower().startswith(("bonsai-", "bonsai2", "ternary-bonsai")) for m in bare_local)
    # All 5 families present with [on disk] and [installable] badges!
    assert any(m.startswith("aitherbits-4b-v3-omni  [on disk") and "audio+vision" in m for m in local_models)
    assert any(m.startswith("aithercore-3b-mixed  [on disk") for m in local_models)
    assert any(m.startswith("aithercore-8b-mixed  [on disk") for m in local_models)
    assert any(m.startswith("aithercore-14b-mixed  [on disk") for m in local_models)
    assert any(m.startswith("aithergale-95b-mixedv3  [on disk") and "nemochonk" in m for m in local_models)
    assert any(m.startswith("aitherzeal-35b-lb2  [installable") and "fits GPU" in m for m in local_models)
    # 284B/552B are hidden from clickable local pulls on <=32G laptop hosts (shown on 96GB+/DGX)
    assert not any(m.startswith("aitherapex-284b  [installable") for m in local_models)
    assert not any(m.startswith("aitherapex-552b  [installable") for m in local_models)
    # Capabilities populated cleanly for badged & clean keys
    assert local_row["capabilities"][local_models[0]]["context_window"] == 262144
    assert local_row["capabilities"][local_models[0]]["kv_quant"] == "tq2"
    assert local_row["capabilities"][local_models[0]]["aitherkvcache"] is True

    # ── Aither Copilot Fusion assertions ──
    fusion_row = providers_by_name["Aither Copilot Fusion (Sovereign $0)"]
    fusion_models = fusion_row["models"]
    assert len(fusion_models) == 8
    bare_fusion = [strip_picker_badge(m) for m in fusion_models[:-1]]
    assert set(bare_fusion) == EXPECTED_FUSION_PRESETS
    assert fusion_models[-1] == FUSION_CONFIGURE_ACTION
    # ZERO raw dump / virtual alias spam
    for forbidden in (
        "aither-small",
        "deepseek-v4-flash-pool",
        "aither-orchestrator",
        "aither-coding",
        "aither-vision",
        "aitherbits-4b",
        "aither-bits-4b",
        "aitherbits-4b-omni",
        "aitherzeal-35b-5070",
        "default",
    ):
        assert all(strip_picker_badge(m) != forbidden for m in fusion_models)
    # Action row skips reasoning step in Ink + Classic pickers
    assert fusion_row["capabilities"][FUSION_CONFIGURE_ACTION] == {"fast": False, "reasoning": False}


def test_public_fusion_row_not_stripped_by_whitespace_filter(tmp_path: Path, monkeypatch):
    """A Copilot Fusion row backed by https://fusion.a30.services/v1 keeps its badged presets & action."""
    monkeypatch.setenv("HOME", str(tmp_path))
    rows = [
        {
            "slug": "aither-copilot-fusion",
            "name": "Aither Copilot Fusion",
            "api_url": "https://fusion.a30.services/v1",
            "models": ["aither-small", "deepseek-v4-flash-pool"],
            "total_models": 2,
            "is_user_defined": True,
        }
    ]
    enrich_picker_rows(rows)
    assert rows[0]["fusion_presets"] is True
    assert len(rows[0]["models"]) == 8
    assert rows[0]["models"][-1] == FUSION_CONFIGURE_ACTION
    # Simulates inventory.py / model_switch_providers.py filtering guard
    from aither_cli.models_validate import drop_unofferable_model_ids

    drop_unofferable_model_ids([r for r in rows if not (r.get("aither_roster_enriched") or r.get("fusion_presets"))])
    assert len(rows[0]["models"]) == 8


# ---------------------------------------------------------------------------
# 5. Badge Stripping, Flag Parsing & Local Model Activation
# ---------------------------------------------------------------------------


def test_strip_picker_badge_and_parse_model_switch_args():
    from aither_cli.model_switch import parse_model_switch_args

    badged = "aitherbits-4b-v3-omni  [on disk · 1.4 GiB · 256K tq2 · audio+vision · select to switch]"
    assert strip_picker_badge(badged) == "aitherbits-4b-v3-omni"
    assert strip_picker_badge("aitherzeal-35b-v2-128e  [loaded · 256K tq2 · vision]") == "aitherzeal-35b-v2-128e"
    assert strip_picker_badge("aitherzeal-35b-lb2  [installable · 5.2 GiB · fits GPU]") == "aitherzeal-35b-lb2"
    assert strip_picker_badge("aither-fusion-balanced  [Local fast · DeepSeek V4 Flash · Gemini 4 Neon]") == "aither-fusion-balanced"
    assert strip_picker_badge(FUSION_CONFIGURE_ACTION) == FUSION_CONFIGURE_ACTION
    assert is_fusion_configure_action(FUSION_CONFIGURE_ACTION) is True

    # Ink TUI emits `/model <badged> --provider <slug> --session`
    req = parse_model_switch_args(f"{badged} --provider custom:local-awzeal-d-10000 --session")
    assert req.errors == ()
    assert req.explicit_provider == "custom:local-awzeal-d-10000"
    assert req.is_session is True
    assert strip_picker_badge(req.target) == "aitherbits-4b-v3-omni"


def test_activate_local_aither_model_already_loaded():
    health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        "max_ctx": 262144,
        "kv_quant": "tq2",
    }
    called = []

    def _never_run(*args, **kwargs):
        called.append(args)
        raise AssertionError("Should not invoke subprocess when already loaded")

    res = activate_local_aither_model(
        "aitherzeal-35b-v2-128e  [loaded · 256K tq2 · vision]",
        base_url="http://127.0.0.1:10000/v1",
        run_cmd=_never_run,
        probe_health_fn=lambda _u: health,
        scan_ggufs_fn=lambda: ({}, []),
    )
    assert res.ok is True
    assert res.already_loaded is True
    assert res.model_id == "aitherzeal-35b-v2-128e"
    assert res.context_length == 262144
    assert res.kv_quant == "tq2"
    assert called == []


def test_activate_local_aither_model_on_disk_via_systemd_unit(tmp_path: Path):
    gguf = tmp_path / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf"
    gguf.write_bytes(b"GGUF" + b"\0" * 64)
    cmds: list[list[str]] = []
    probe_state = {"switched": False}

    def _fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "cat"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="[Unit]\n", stderr="")
        if cmd[:3] == ["systemctl", "--user", "start"]:
            probe_state["switched"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

    def _fake_probe(_url):
        if probe_state["switched"]:
            return {
                "status": "ok",
                "engine": "awzeal-qwen4-v2",
                "model": "aitherbits-4b-v3-omni",
                "gguf": gguf.name,
                "max_ctx": 262144,
                "kv_quant": "tq2",
            }
        return {"status": "ok", "model": "aitherzeal-35b-5070", "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"}

    with patch("aither_cli.aither_model_roster._drain_awzeal_gpu") as drain_mock:
        res = activate_local_aither_model(
            "aitherbits-4b-v3-omni  [on disk · 1.4 GiB · 256K tq2 · audio+vision · select to switch]",
            base_url="http://127.0.0.1:10000/v1",
            wait_s=2.0,
            run_cmd=_fake_run,
            probe_health_fn=_fake_probe,
            scan_ggufs_fn=lambda: ({"aitherbits-4b-v3-omni": gguf}, []),
        )

    assert res.ok is True
    assert res.model_id == "aitherbits-4b-v3-omni"
    assert res.context_length == 262144
    assert res.kv_quant == "tq2"
    assert "awzeal-aitherbits-4b-omni.service" in res.status_message
    drain_mock.assert_called_once()
    assert ["systemctl", "--user", "start", "awzeal-aitherbits-4b-omni.service"] in cmds


def test_activate_local_aither_model_on_disk_cpu_via_orchestrator_posture(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    gguf = tmp_path / "AitherCore-8B-Hadamard-Mixed.gguf"
    gguf.write_bytes(b"GGUF" + b"\0" * 64)
    cmds: list[list[str]] = []
    switched = {"done": False}

    def _fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "cat"] and cmd[3] == "awzeal-orchestrator.service":
            return subprocess.CompletedProcess(cmd, 0, stdout="[Unit]\n", stderr="")
        if cmd[:4] == ["systemctl", "--user", "restart", "awzeal-orchestrator.service"]:
            switched["done"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    def _fake_probe(_url):
        if switched["done"]:
            return {"status": "ok", "model": "aithercore-8b-mixed", "gguf": gguf.name, "max_ctx": 131072, "kv_quant": "tq2"}
        return {"status": "ok", "model": "aitherzeal-35b-5070", "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"}

    with patch("aither_cli.aither_model_roster._drain_awzeal_gpu"):
        res = activate_local_aither_model(
            "aithercore-8b-mixed  [on disk · 4.0 GiB · 256K tq2 · select to switch]",
            base_url="http://127.0.0.1:10000/v1",
            wait_s=2.0,
            run_cmd=_fake_run,
            probe_health_fn=_fake_probe,
            scan_ggufs_fn=lambda: ({"aithercore-8b-mixed": gguf}, []),
        )

    assert res.ok is True
    assert res.model_id == "aithercore-8b-mixed"
    assert res.context_length == 131072
    posture_env = (tmp_path / ".aither" / "awzeal-posture.env").read_text(encoding="utf-8-sig")
    assert f"AWZEAL_ORCH_MODEL={gguf}" in posture_env
    assert "AWZEAL_ORCH_ALIAS=aithercore-8b-mixed" in posture_env
    assert "AWZEAL_ORCH_KV_QUANT=tq2" in posture_env


def test_activate_local_aither_model_installable_pulls_then_uses_adk(tmp_path: Path):
    gguf = tmp_path / "AitherZeal-35B-v2-LB2-v2.gguf"
    cmds: list[list[str]] = []
    pulled_state = {"on_disk": False}

    def _fake_scan():
        if pulled_state["on_disk"]:
            return ({"aitherzeal-35b-lb2": gguf}, [])
        return ({}, [])

    def _fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        if cmd[:3] == ["adk", "models", "pull"]:
            gguf.write_bytes(b"GGUF" + b"\0" * 64)
            pulled_state["on_disk"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="Downloaded OK\n", stderr="")
        if cmd[:3] == ["adk", "models", "use"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="Serving on http://127.0.0.1:8126/v1\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no unit")

    def _fake_probe(url):
        if ":8126" in url:
            return {"status": "ok", "model": "aitherzeal-35b-lb2", "max_ctx": 262144, "kv_quant": "tq2"}
        return {"status": "ok", "model": "aitherzeal-35b-5070", "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"}

    res = activate_local_aither_model(
        "aitherzeal-35b-lb2  [installable · 5.2 GiB · fits GPU]",
        base_url="http://127.0.0.1:10000/v1",
        wait_s=2.0,
        run_cmd=_fake_run,
        probe_health_fn=_fake_probe,
        scan_ggufs_fn=_fake_scan,
    )
    assert res.ok is True
    assert res.pulled is True
    assert res.model_id == "aitherzeal-35b-lb2"
    assert res.base_url == "http://127.0.0.1:8126/v1"
    assert res.context_length == 262144
    assert res.kv_quant == "tq2"
    assert ["adk", "models", "pull", "aitherzeal-35b-v2-lb2"] in cmds
    assert any(c[:4] == ["adk", "models", "use", "aitherzeal-35b-v2-lb2"] and "--kv-quant" in c for c in cmds)


# ---------------------------------------------------------------------------
# 6. End-to-End switch_model() & CLI Picker Action Routing
# ---------------------------------------------------------------------------


def test_switch_model_handles_badged_on_disk_local_model():
    from aither_cli.model_switch import switch_model

    custom_providers = [
        {
            "name": "Local awzeal-d (:10000)",
            "base_url": "http://127.0.0.1:10000/v1",
            "api_key": "no-key-required",
            "models": ["aitherzeal-35b-v2-128e"],
        }
    ]
    fake_act = LocalActivationResult(
        ok=True,
        model_id="aitherbits-4b-v3-omni",
        base_url="http://127.0.0.1:10000/v1",
        context_length=262144,
        kv_quant="tq2",
        aitherkvcache=True,
        status_message="Switched local awzeal (:10000) via awzeal-aitherbits-4b-omni.service",
    )
    with (
        patch("aither_cli.aither_model_roster.activate_local_aither_model", return_value=fake_act) as act_mock,
        patch(
            "aither_cli.models_validate.validate_requested_model",
            return_value={"accepted": True, "persist": True, "recognized": True, "message": None},
        ),
        patch(
            "aither_cli.runtime_provider.resolve_runtime_provider",
            return_value={
                "provider": "custom:local-awzeal-d-(:10000)",
                "api_key": "no-key-required",
                "base_url": "http://127.0.0.1:10000/v1",
                "api_mode": "chat_completions",
            },
        ),
    ):
        res = switch_model(
            raw_input="aitherbits-4b-v3-omni  [on disk · 1.4 GiB · 256K tq2 · audio+vision · select to switch]",
            current_provider="google-ai-ultra",
            current_model="gemini-4-neon",
            explicit_provider="custom:local-awzeal-d-(:10000)",
            custom_providers=custom_providers,
        )

    assert res.success is True
    assert res.new_model == "aitherbits-4b-v3-omni"
    assert "[" not in res.new_model
    assert res.context_length == 262144
    assert res.kv_quant == "tq2"
    assert "awzeal-aitherbits-4b-omni.service" in res.status_message
    act_mock.assert_called_once()


def test_switch_model_handles_copilot_fusion_preset_cleanly():
    from aither_cli.model_switch import switch_model

    custom_providers = [
        {
            "name": "Aither Copilot Fusion (Sovereign $0)",
            "base_url": "http://127.0.0.1:8150/v1",
            "api_key": "no-key-required",
            "models": ["aither-fusion-sovereign"],
        }
    ]
    with (
        patch(
            "aither_cli.aither_model_roster.apply_fusion_preset_selection",
            return_value=(True, "Fusion preset set to 'balanced'"),
        ) as preset_mock,
        patch(
            "aither_cli.runtime_provider.resolve_runtime_provider",
            return_value={
                "provider": "custom:aither-copilot-fusion-(sovereign-$0)",
                "api_key": "no-key-required",
                "base_url": "http://127.0.0.1:8150/v1",
                "api_mode": "chat_completions",
            },
        ),
    ):
        res = switch_model(
            raw_input="aither-fusion-balanced  [Local fast · DeepSeek V4 Flash · Gemini 4 Neon]",
            current_provider="google-ai-ultra",
            current_model="gemini-4-neon",
            explicit_provider="custom:aither-copilot-fusion-(sovereign-$0)",
            custom_providers=custom_providers,
        )

    assert res.success is True
    assert res.new_model == "aither-fusion-balanced"
    assert res.context_length == 262144
    assert res.kv_quant == "tq2"
    assert "balanced" in res.status_message
    preset_mock.assert_called_once_with("aither-fusion-balanced", sync_router=True)


def test_cli_model_picker_and_command_launch_fusion_configure_action():
    from aither_cli.cli_model_switch_mixin import CLIModelSwitchMixin, _picker_offers_reasoning

    # Reasoning step is skipped for the Fusion configure action, and badge-aware for badged rows.
    provider_data = {
        "slug": "custom:aither-copilot-fusion-(sovereign-$0)",
        "fusion_presets": True,
        "capabilities": {
            FUSION_CONFIGURE_ACTION: {"fast": False, "reasoning": False},
            "aither-fusion-sovereign": {"fast": False, "reasoning": True},
        },
    }
    assert _picker_offers_reasoning(provider_data, FUSION_CONFIGURE_ACTION) is False
    assert _picker_offers_reasoning(provider_data, "aither-fusion-sovereign  [Local $0 · AitherBits + AitherZeal]") is True

    # Selecting "+ Configure Fusion tiers ..." in the model picker closes it and invokes _cmd_fusion("/fusion")
    fusion_calls: list[str] = []
    closed = {"flag": False}

    class _StubCLI(CLIModelSwitchMixin):
        model = "gemini-4-neon"
        provider = "google-ai-ultra"
        base_url = ""
        api_key = ""

        def _close_model_picker(self):
            closed["flag"] = True
            self._model_picker_state = None

        def _invalidate(self, min_interval: float = 0.0):
            pass

        def _cmd_fusion(self, cmd: str):
            fusion_calls.append(cmd)

    cli = _StubCLI()
    cli._model_picker_state = {
        "stage": "model",
        "provider_data": provider_data,
        "model_list": ["aither-fusion-sovereign  [Local $0 · AitherBits + AitherZeal]", FUSION_CONFIGURE_ACTION],
        "selected": 1,
        "providers": [provider_data],
    }
    cli._handle_model_picker_selection(persist_global=False)
    assert closed["flag"] is True
    assert fusion_calls == ["/fusion"]
    assert cli.model == "gemini-4-neon"

    # Also works via `/model + Configure Fusion tiers (Local / DeepSeek Flash / Neon) --provider ... --session`
    fusion_calls.clear()
    with patch("aither_cli.inventory.load_picker_context", return_value=SimpleNamespace(
        with_overrides=lambda **kw: SimpleNamespace(user_providers={}, custom_providers=[])
    )):
        cli._handle_model_switch(
            f"/model {FUSION_CONFIGURE_ACTION} --provider custom:aither-copilot-fusion-(sovereign-$0) --session"
        )
    assert fusion_calls == ["/fusion"]
    assert cli.model == "gemini-4-neon"


def test_hardware_fit_and_roster_lookup_helpers():
    bits = find_roster_entry("AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf")
    assert bits is not None and bits.id == "aitherbits-4b-v3-omni"
    assert match_gguf_to_roster("/tmp/AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf") is find_roster_entry("aitherzeal-35b-128e")

    compat_gpu, label_gpu = hardware_fit_label(bits, vram_mb=12231, ram_mb=30720)
    assert compat_gpu is True and label_gpu == "fits GPU/CPU"

    compat_cpu, label_cpu = hardware_fit_label(bits, vram_mb=0, ram_mb=16384)
    assert compat_cpu is True and label_cpu == "fits CPU"

    apex = find_roster_entry("aitherapex-552b")
    assert apex is not None
    compat_apex, label_apex = hardware_fit_label(apex, vram_mb=12231, ram_mb=30720)
    assert compat_apex is False and "DGX" in label_apex

    canon, matched = resolve_loaded_canonical_id(
        ["aitherzeal-35b-5070", "aitherzeal-35b-v2-128e", "default"],
        health={"gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"},
    )
    assert canon == "aitherzeal-35b-v2-128e"
    assert matched is find_roster_entry("aitherzeal-35b-128e")


# ---------------------------------------------------------------------------
# 7. Wave 8 #124 + #125 + #127/#128: 1M Context, Non-Frozen Picker, Post-Swap Refresh, GPU-First
# ---------------------------------------------------------------------------


def test_1m_context_roster_defaults_and_live_gpu_nvme_vs_cpu_badges():
    one_m_ids = {
        "aitherzeal-35b-lb2",
        "aitherzeal-35b-128e",
        "aitherzeal-35b-v2.1",
        "aitherzeal-35b-orchestrator",
        "aitherzeal-35b-engineer",
        "aithergale-95b-mixedv3",
        "aithergale-95b-ptq1",
        "aitherapex-284b",
        "aitherapex-552b",
    }
    for mid in one_m_ids:
        entry = find_roster_entry(mid)
        assert entry is not None, f"missing roster entry {mid}"
        assert entry.context_length == 1048576, f"{mid} expected 1M default ctx"
        assert "1M tq2" in entry.description, f"{mid} description should mention 1M tq2"

    # Without live /health, aitherzeal-35b-v2-128e defaults to 1M tq2!
    models_no_health, meta_no_health = build_local_aither_roster_models(
        ["aitherzeal-35b-v2-128e"],
        health=None,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=30720,
    )
    assert models_no_health[0] == "aitherzeal-35b-v2-128e  [loaded · 1M tq2 · vision]"
    assert meta_no_health[models_no_health[0]]["context_length"] == 1048576

    # Live GPU NVMe KV /health produces `[loaded · 1M tq2 · GPU · NVMe KV · vision]`
    gpu_health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        "vision": True,
        "max_ctx": 1048576,
        "kv_quant": "tq2",
        "ple_mode": "ssd-lru",
        "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
    }
    models_gpu, meta_gpu = build_local_aither_roster_models(
        ["aitherzeal-35b-5070", "aitherzeal-35b-v2-128e", "default"],
        health=gpu_health,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=30720,
    )
    assert models_gpu[0] == "aitherzeal-35b-v2-128e  [loaded · 1M tq2 · GPU · NVMe KV · vision]"
    assert meta_gpu[models_gpu[0]]["backend_badge"] == "GPU (RTX 5070 · NVMe KV)"

    # Live CPU 6t /health produces `[loaded · 128K tq2 · CPU 6t]`
    cpu_health = {
        "status": "ok",
        "engine": "awzeal-bonsai-c",
        "model": "aithercore-14b-mixed",
        "gguf": "AitherCore-14B-Hadamard-Mixed.gguf",
        "vision": False,
        "max_ctx": 131072,
        "kv_quant": "tq2",
        "threads": 6,
        "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cpu"},
    }
    models_cpu, meta_cpu = build_local_aither_roster_models(
        ["aithercore-14b-mixed"],
        health=cpu_health,
        on_disk_map={},
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=30720,
    )
    assert models_cpu[0] == "aithercore-14b-mixed  [loaded · 128K tq2 · CPU 6t]"
    assert meta_cpu[models_cpu[0]]["backend_badge"] == "CPU (6 threads · 0 MiB VRAM)"


def test_probe_loopback_health_never_caches_none_failures(monkeypatch, tmp_path: Path):
    import io
    import json as _json
    import urllib.error
    import aither_cli.aither_model_roster as roster

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AITHER_DISABLE_LOCAL_DISCOVERY", raising=False)
    clear_roster_caches()

    attempts = {"n": 0}

    class _Resp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=None):
        attempts["n"] += 1
        assert timeout == 0.6
        if attempts["n"] == 1:
            raise urllib.error.URLError("connection refused (booting)")
        return _Resp(_json.dumps({"status": "ok", "model": "aitherzeal-35b-v2-128e", "max_ctx": 1048576}).encode())

    monkeypatch.setattr(roster.urllib.request, "urlopen", _fake_urlopen)

    first = roster.probe_loopback_health("http://127.0.0.1:10000/v1")
    assert first is None
    assert "http://127.0.0.1:10000" not in roster._HEALTH_CACHE

    # Second call (without force=True!) immediately retries and succeeds.
    second = roster.probe_loopback_health("http://127.0.0.1:10000/v1")
    assert second is not None and second["max_ctx"] == 1048576
    assert attempts["n"] == 2
    assert "http://127.0.0.1:10000" in roster._HEALTH_CACHE


def test_enrich_picker_rows_refreshes_live_health_after_boot_and_swap(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("AITHER_DISABLE_LOCAL_DISCOVERY", raising=False)
    clear_roster_caches()

    health_seq = [
        None,
        {
            "status": "ok",
            "engine": "awzeal-qwen4-v2",
            "model": "aitherzeal-35b-5070",
            "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
            "vision": True,
            "max_ctx": 1048576,
            "kv_quant": "tq2",
            "prefix_kv": {"disk_enabled": True},
            "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
        },
        {
            "status": "ok",
            "engine": "awzeal-bonsai-c",
            "model": "aithercore-14b-mixed",
            "gguf": "AitherCore-14B-Hadamard-Mixed.gguf",
            "vision": False,
            "max_ctx": 131072,
            "kv_quant": "tq2",
            "threads": 6,
            "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cpu"},
        },
    ]
    probe_calls: list[bool] = []

    def _fake_probe(_url, *, timeout=0.6, force=False):
        probe_calls.append(force)
        return health_seq.pop(0)

    rows = [
        {
            "slug": "custom:local-awzeal-d-(:10000)",
            "name": "Local awzeal-d (:10000)",
            "api_url": "http://127.0.0.1:10000/v1",
            "models": ["aitherzeal-35b-v2-128e"],
            "total_models": 1,
            "is_user_defined": True,
        }
    ]

    with (
        patch("aither_cli.aither_model_roster.probe_loopback_health", side_effect=_fake_probe),
        patch("aither_cli.aither_model_roster.scan_local_aither_ggufs", return_value=({}, [])),
        patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 30720, "RTX 5070")),
    ):
        # 1. Server booting (health=None)
        enrich_picker_rows(rows)
        assert rows[0]["aither_roster_enriched"] is True
        assert rows[0]["models"][0] == "aitherzeal-35b-v2-128e  [loaded · 1M tq2 · vision]"

        # 2. Server booted with 1M GPU NVMe KV — must NOT stay frozen on Call 1!
        enrich_picker_rows(rows)
        assert rows[0]["models"][0] == "aitherzeal-35b-v2-128e  [loaded · 1M tq2 · GPU · NVMe KV · vision]"
        assert rows[0]["context_length"] == 1048576
        assert rows[0]["backend_badge"] == "GPU (RTX 5070 · NVMe KV)"

        # 3. Server swapped to CPU 6t 128K AitherCore-14B-Mixed — updates immediately!
        enrich_picker_rows(rows)
        assert rows[0]["models"][0] == "aithercore-14b-mixed  [loaded · 128K tq2 · CPU 6t]"
        assert rows[0]["context_length"] == 131072
        assert rows[0]["backend_badge"] == "CPU (6 threads · 0 MiB VRAM)"

    assert probe_calls == [True, True, True]


def test_activate_aithercore_14b_prefers_local_gpu_service_with_auto_ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    gguf = tmp_path / "AitherCore-14B-Hadamard-Mixed.gguf"
    gguf.write_bytes(b"GGUF" + b"\0" * 64)
    cmds: list[list[str]] = []
    switched = {"done": False}

    def _fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "cat"] and cmd[3] in {
            "awzeal-local-gpu.service",
            "awzeal-orchestrator.service",
        }:
            return subprocess.CompletedProcess(cmd, 0, stdout="[Unit]\n", stderr="")
        if cmd[:4] == ["systemctl", "--user", "is-enabled", "awzeal-local-gpu.service"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="enabled\n", stderr="")
        if cmd[:4] == ["systemctl", "--user", "restart", "awzeal-local-gpu.service"]:
            switched["done"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    def _fake_probe(_url):
        if switched["done"]:
            return {
                "status": "ok",
                "engine": "awzeal-bonsai-c",
                "model": "aithercore-14b-mixed",
                "gguf": gguf.name,
                "max_ctx": 196608,
                "kv_quant": "tq2",
                "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cuda"},
                "compute": {"gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU"},
            }
        return {"status": "ok", "model": "aitherzeal-35b-5070", "gguf": "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"}

    with (
        patch("aither_cli.aither_model_roster._drain_awzeal_gpu") as drain_mock,
        patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 30720, "NVIDIA GeForce RTX 5070 Laptop GPU")),
    ):
        res = activate_local_aither_model(
            "aithercore-14b-mixed  [on disk · 6.0 GiB · 256K tq2 · select to switch]",
            base_url="http://127.0.0.1:10000/v1",
            wait_s=2.0,
            run_cmd=_fake_run,
            probe_health_fn=_fake_probe,
            scan_ggufs_fn=lambda: ({"aithercore-14b-mixed": gguf}, []),
        )

    assert res.ok is True
    assert res.model_id == "aithercore-14b-mixed"
    assert res.context_length == 196608
    assert res.backend_badge == "GPU (RTX 5070)"
    assert res.status_message == "Loaded aithercore-14b-mixed on :10000 via awzeal-local-gpu.service (GPU)"
    drain_mock.assert_called_once()
    assert ["systemctl", "--user", "restart", "awzeal-local-gpu.service"] in cmds
    assert ["systemctl", "--user", "restart", "awzeal-orchestrator.service"] not in cmds

    gpu_env = (tmp_path / ".aither" / "awzeal-gpu.env").read_text(encoding="utf-8-sig")
    assert f"AWZEAL_GPU_MODEL={gguf}" in gpu_env
    assert "AWZEAL_GPU_ALIAS=aithercore-14b-mixed" in gpu_env
    assert "AWZEAL_GPU_CTX=auto" in gpu_env
    assert "AWZEAL_GPU_KV_QUANT=tq2" in gpu_env


def test_activate_aithercore_14b_falls_back_to_cpu_on_cpu_host_or_gpu_lease(tmp_path: Path, monkeypatch):
    import json as _json

    aither_dir = tmp_path / ".aither"
    aither_dir.mkdir(parents=True)
    monkeypatch.setenv("AITHER_HOME", str(aither_dir))
    gguf = tmp_path / "AitherCore-14B-Hadamard-Mixed.gguf"
    gguf.write_bytes(b"GGUF" + b"\0" * 64)

    def _run_case(*, vram_mb: int, write_lease: bool):
        lease_file = aither_dir / "awzeal-gpu-lease.json"
        if write_lease:
            lease_file.write_text(_json.dumps({"active": True, "holder": "media-forge"}), encoding="utf-8")
        elif lease_file.exists():
            lease_file.unlink()
        cmds: list[list[str]] = []
        switched = {"done": False}

        def _fake_run(cmd, **kwargs):
            cmds.append(list(cmd))
            if cmd[:3] == ["systemctl", "--user", "cat"] and cmd[3] in {
                "awzeal-local-gpu.service",
                "awzeal-orchestrator.service",
            }:
                return subprocess.CompletedProcess(cmd, 0, stdout="[Unit]\n", stderr="")
            if cmd[:4] == ["systemctl", "--user", "restart", "awzeal-orchestrator.service"]:
                switched["done"] = True
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

        def _fake_probe(_url):
            if switched["done"]:
                return {
                    "status": "ok",
                    "engine": "awzeal-bonsai-c",
                    "model": "aithercore-14b-mixed",
                    "gguf": gguf.name,
                    "max_ctx": 131072,
                    "kv_quant": "tq2",
                    "threads": 6,
                    "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cpu"},
                }
            return None

        with (
            patch("aither_cli.aither_model_roster._drain_awzeal_gpu"),
            patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(vram_mb, 32768, "" if vram_mb == 0 else "RTX 5070")),
        ):
            res = activate_local_aither_model(
                "aithercore-14b-mixed",
                base_url="http://127.0.0.1:10000/v1",
                wait_s=2.0,
                run_cmd=_fake_run,
                probe_health_fn=_fake_probe,
                scan_ggufs_fn=lambda: ({"aithercore-14b-mixed": gguf}, []),
            )
        return res, cmds

    # Case A: CPU-only host -> awzeal-orchestrator.service
    res_cpu, cmds_cpu = _run_case(vram_mb=0, write_lease=False)
    assert res_cpu.ok is True
    assert res_cpu.context_length == 131072
    assert res_cpu.backend_badge == "CPU (6 threads · 0 MiB VRAM)"
    assert ["systemctl", "--user", "restart", "awzeal-orchestrator.service"] in cmds_cpu
    assert ["systemctl", "--user", "restart", "awzeal-local-gpu.service"] not in cmds_cpu

    # Case B: GPU host with active Media-Hub GPU lease -> awzeal-orchestrator.service
    res_leased, cmds_leased = _run_case(vram_mb=12231, write_lease=True)
    assert res_leased.ok is True
    assert res_leased.backend_badge == "CPU (6 threads · 0 MiB VRAM)"
    assert ["systemctl", "--user", "restart", "awzeal-orchestrator.service"] in cmds_leased
    assert ["systemctl", "--user", "restart", "awzeal-local-gpu.service"] not in cmds_leased


def test_post_swap_switch_summary_refreshes_context_and_prints_backend(monkeypatch):
    from agent import model_metadata as mm
    from aither_cli.cli_model_switch_mixin import _print_switch_summary
    from aither_cli.model_switch import ModelSwitchResult, switch_model

    url = "http://127.0.0.1:10000/v1"
    # Seed stale 1M cache from the previous GPU model on :10000
    mm._endpoint_model_metadata_cache[(url, "")] = {"aithercore-14b-mixed": {"context_length": 1048576}}
    mm._LOCAL_CTX_PROBE_CACHE[("aithercore-14b-mixed", url)] = 1048576

    cpu_health = {
        "status": "ok",
        "engine": "awzeal-bonsai-c",
        "model": "aithercore-14b-mixed",
        "gguf": "AitherCore-14B-Hadamard-Mixed.gguf",
        "max_ctx": 131072,
        "kv_quant": "tq2",
        "threads": 6,
        "aitherkvcache": {"enabled": True, "format": "tq2", "backend": "cpu"},
    }
    fake_act = LocalActivationResult(
        ok=True,
        model_id="aithercore-14b-mixed",
        base_url=url,
        context_length=131072,
        kv_quant="tq2",
        aitherkvcache=True,
        backend_badge="CPU (6 threads · 0 MiB VRAM)",
        status_message="Loaded aithercore-14b-mixed on :10000 via awzeal-orchestrator.service",
    )
    custom_providers = [
        {
            "name": "Local awzeal-d (:10000)",
            "base_url": url,
            "api_key": "no-key-required",
            "models": ["aitherzeal-35b-v2-128e"],
        }
    ]
    with (
        patch("aither_cli.aither_model_roster.activate_local_aither_model", return_value=fake_act),
        patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=cpu_health),
        patch(
            "aither_cli.models_validate.validate_requested_model",
            return_value={"accepted": True, "persist": True, "recognized": True, "message": None},
        ),
        patch(
            "aither_cli.runtime_provider.resolve_runtime_provider",
            return_value={
                "provider": "custom:local-awzeal-d-(:10000)",
                "api_key": "no-key-required",
                "base_url": url,
                "api_mode": "chat_completions",
            },
        ),
    ):
        res = switch_model(
            raw_input="aithercore-14b-mixed  [on disk · 6.0 GiB · 256K tq2 · select to switch]",
            current_provider="custom:local-awzeal-d-(:10000)",
            current_model="aitherzeal-35b-v2-128e",
            current_base_url=url,
            explicit_provider="custom:local-awzeal-d-(:10000)",
            custom_providers=custom_providers,
        )

    assert res.success is True
    assert res.context_length == 131072
    assert res.backend_badge == "CPU (6 threads · 0 MiB VRAM)"
    # Stale 1M endpoint cache entries were invalidated!
    assert (url, "") not in mm._endpoint_model_metadata_cache
    assert ("aithercore-14b-mixed", url) not in mm._LOCAL_CTX_PROBE_CACHE

    # Switch summary prints true 131,072 ctx (NOT stale 1,048,576!) and CPU Backend line
    printed: list[str] = []
    monkeypatch.setattr("cli._cprint", lambda msg="", **_kw: printed.append(str(msg)))
    fake_cli = SimpleNamespace(agent=None, base_url=url, api_key="", model="aithercore-14b-mixed")
    with (
        patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=cpu_health),
        patch("aither_cli.model_switch.resolve_display_context_length", return_value=1048576),
    ):
        _print_switch_summary(fake_cli, res, "aitherzeal-35b-v2-128e", one_turn=False, strict_context=False, probe_key="")
    out_cpu = "\n".join(printed)
    assert "131,072" in out_cpu
    assert "1,048,576" not in out_cpu
    assert "Backend: CPU (6 threads · 0 MiB VRAM)" in out_cpu

    # And GPU switch summary prints 1,048,576 and GPU (RTX 5070 · NVMe KV)
    printed.clear()
    gpu_health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-v2-128e",
        "max_ctx": 1048576,
        "kv_quant": "tq2",
        "ple_mode": "ssd-lru",
        "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
    }
    res_gpu = ModelSwitchResult(
        success=True,
        new_model="aitherzeal-35b-v2-128e",
        target_provider="custom:local-awzeal-d-(:10000)",
        base_url=url,
        provider_label="Local awzeal-d (:10000)",
    )
    with (
        patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=gpu_health),
        patch("aither_cli.model_switch.resolve_display_context_length", return_value=1048576),
    ):
        _print_switch_summary(fake_cli, res_gpu, "aithercore-14b-mixed", one_turn=False, strict_context=False, probe_key="")
    out_gpu = "\n".join(printed)
    assert "1,048,576" in out_gpu
    assert "Backend: GPU (RTX 5070 · NVMe KV)" in out_gpu


def test_activate_local_aither_model_uses_universal_gpu_service_for_any_family(tmp_path, monkeypatch):
    """ONE universal awzeal-local-gpu.service loads AitherZeal-35B-Orchestrator, AitherZeal-35B-128E,
    and AitherCore-8B-Mixed seamlessly on GPU without needing per-model systemd units."""
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    orch_gguf = tmp_path / "AitherZeal-35B-v2-PTQ1_0-MoTE.gguf"
    orch_gguf.write_bytes(b"gguf")

    cmds: list[list[str]] = []

    def fake_run(cmd, **_kw):
        cmds.append(list(cmd))
        if cmd[:3] == ["systemctl", "--user", "cat"] and cmd[3] == "awzeal-local-gpu.service":
            return SimpleNamespace(returncode=0, stdout="[Unit]\n", stderr="")
        if cmd[:3] == ["systemctl", "--user", "is-enabled"]:
            return SimpleNamespace(returncode=1, stdout="disabled\n", stderr="")
        if cmd[:4] == ["systemctl", "--user", "restart", "awzeal-local-gpu.service"]:
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    probes = iter(
        [
            {"status": "ok", "model": "aithercore-14b-mixed", "gguf": "AitherCore-14B-Hadamard-Mixed.gguf"},
            {
                "status": "ok",
                "engine": "awzeal-qwen4-v2",
                "model": "aitherzeal-35b-orchestrator",
                "gguf": "AitherZeal-35B-v2-PTQ1_0-MoTE.gguf",
                "max_ctx": 1048576,
                "kv_quant": "tq2",
                "ple_mode": "ssd-lru",
                "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
            },
        ]
    )

    with patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 32768, "RTX 5070")):
        res = activate_local_aither_model(
            "aitherzeal-35b-orchestrator",
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=fake_run,
            probe_health_fn=lambda _u: next(probes),
            scan_ggufs_fn=lambda: ({"aitherzeal-35b-orchestrator": orch_gguf}, []),
            wait_s=2.0,
        )

    assert res.ok is True
    assert res.model_id == "aitherzeal-35b-orchestrator"
    assert res.context_length == 1048576
    assert "awzeal-local-gpu.service" in res.status_message
    assert ["systemctl", "--user", "restart", "awzeal-local-gpu.service"] in cmds
    env_text = (tmp_path / ".aither" / "awzeal-gpu.env").read_text(encoding="utf-8-sig")
    assert f"AWZEAL_GPU_MODEL={orch_gguf}" in env_text
    assert "AWZEAL_GPU_ALIAS=aitherzeal-35b-orchestrator" in env_text
    assert "AWZEAL_GPU_CTX=auto" in env_text


def test_drain_and_release_never_hit_loopback_under_pytest_or_dry_run(monkeypatch):
    """Mocked/pytest runs must NEVER fire live POST :10000/v1/gpu/drain (would wedge real host in HTTP 503)."""
    from aither_cli.aither_model_roster import _drain_awzeal_gpu, _release_awzeal_gpu

    called_urls: list[str] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=2.0):
        called_urls.append(req.full_url)
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        # 1. Under pytest (PYTEST_CURRENT_TEST set), neither drain nor release touches loopback.
        _drain_awzeal_gpu("http://127.0.0.1:10000/v1")
        _release_awzeal_gpu("http://127.0.0.1:10000/v1")
        assert called_urls == []

        # 2. Even with PYTEST_CURRENT_TEST cleared, dry_run=True blocks any live HTTP call.
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        _drain_awzeal_gpu("http://127.0.0.1:10000/v1", dry_run=True)
        _release_awzeal_gpu("http://127.0.0.1:10000/v1", dry_run=True)
        assert called_urls == []

        # 3. Live non-test, non-dry-run call DOES hit /v1/gpu/drain and /v1/gpu/release.
        _drain_awzeal_gpu("http://127.0.0.1:10000/v1", dry_run=False)
        _release_awzeal_gpu("http://127.0.0.1:10000/v1", dry_run=False)
        assert called_urls == [
            "http://127.0.0.1:10000/v1/gpu/drain",
            "http://127.0.0.1:10000/v1/gpu/release",
        ]


def test_activate_local_aither_model_releases_gpu_drain_when_systemctl_fails(tmp_path, monkeypatch):
    """If systemctl fails after draining :10000, _release_awzeal_gpu must clear draining=True."""
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    orch_gguf = tmp_path / "AitherZeal-35B-v2-PTQ1_0-MoTE.gguf"
    orch_gguf.write_bytes(b"gguf")

    def fake_run(cmd, **_kw):
        if cmd[:3] == ["systemctl", "--user", "cat"] and cmd[3] == "awzeal-local-gpu.service":
            return SimpleNamespace(returncode=0, stdout="[Unit]\n", stderr="")
        if cmd[:3] == ["systemctl", "--user", "is-enabled"]:
            return SimpleNamespace(returncode=1, stdout="disabled\n", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unit start failed")

    with (
        patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 32768, "RTX 5070")),
        patch("aither_cli.aither_model_roster._drain_awzeal_gpu") as drain_mock,
        patch("aither_cli.aither_model_roster._release_awzeal_gpu") as release_mock,
    ):
        res = activate_local_aither_model(
            "aitherzeal-35b-orchestrator",
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=fake_run,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aithercore-14b-mixed"},
            scan_ggufs_fn=lambda: ({"aitherzeal-35b-orchestrator": orch_gguf}, []),
            wait_s=0.5,
        )

    assert res.ok is False
    drain_mock.assert_called()
    release_mock.assert_called()


def test_screen1_picker_prioritizes_ready_and_core_byok_and_openrouter_key_env():
    """Screen 1 of /model puts active, local awzeal, Fusion, and core BYOK providers (DeepSeek/OpenRouter/Gemini/Anthropic/OpenAI) first, with OPENROUTER_API_KEY enabled."""
    from aither_cli.inventory import _prioritize_tui_picker_rows, _provider_auth_hint
    from aither_cli.models_catalog_static import _PROVIDER_MODELS
    from tui_gateway.methods_complete import _resolve_key_provider_meta

    # OpenRouter must expose OPENROUTER_API_KEY for inline masked paste in /model AND model.save_key.
    auth_type, key_env = _provider_auth_hint("openrouter")
    assert auth_type == "api_key"
    assert key_env == "OPENROUTER_API_KEY"
    or_meta = _resolve_key_provider_meta("openrouter")
    assert or_meta is not None
    assert or_meta[1] == "api_key"
    assert "OPENROUTER_API_KEY" in or_meta[2]

    # DeepSeek direct catalog lists only live DeepSeek API IDs (never stale v4.1-flash / v4-flash).
    assert _PROVIDER_MODELS["deepseek"] == ["deepseek-flash", "deepseek-v4-pro"]

    # Screen-1 ordering: current -> local awzeal -> Fusion -> other authed -> DeepSeek/OpenRouter/Gemini/Anthropic/OpenAI -> rest.
    raw = [
        {"slug": "nous", "name": "Nous Portal", "authenticated": False},
        {"slug": "fireworks", "name": "Fireworks AI", "authenticated": False},
        {"slug": "openrouter", "name": "OpenRouter", "authenticated": False},
        {"slug": "anthropic", "name": "Anthropic", "authenticated": False},
        {"slug": "openai-api", "name": "OpenAI API", "authenticated": False},
        {"slug": "google-ai-ultra", "name": "Google AI Ultra plan", "authenticated": True, "is_current": True},
        {"slug": "gemini", "name": "Gemini API key", "authenticated": False},
        {"slug": "deepseek", "name": "DeepSeek", "authenticated": False},
        {"slug": "custom:aither-copilot-fusion", "name": "Aither Copilot Fusion", "authenticated": True, "fusion_presets": True},
        {"slug": "custom:local-awzeal-d-(:10000)", "name": "Local awzeal-d (:10000)", "authenticated": True, "aither_roster_enriched": True},
    ]
    ordered = [r["slug"] for r in _prioritize_tui_picker_rows(raw)]
    assert ordered[:8] == [
        "google-ai-ultra",
        "custom:local-awzeal-d-(:10000)",
        "custom:aither-copilot-fusion",
        "deepseek",
        "openrouter",
        "gemini",
        "anthropic",
        "openai-api",
    ]


def test_google_ai_ultra_dict_accounts_detected_and_fusion_setup_wizard(tmp_path, monkeypatch):
    """credentials/google_accounts.json (dict accounts) is detected by Fusion, and setup wizard saves masked keys + deepseek-v4.1-flash tiers."""
    import json
    from aither_cli.aither_connect import get_fusion_provider_status
    from aither_cli.cli_fusion_command import run_fusion_command, run_fusion_setup_wizard

    home = tmp_path / "tui"
    (home / "credentials").mkdir(parents=True)
    (home / "credentials" / "google_accounts.json").write_text(
        json.dumps({"accounts": {"sub-1": {"email": "u@example.com"}}, "active_sub": "sub-1"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.setattr("aither_cli.aither_connect._aither_dir", lambda: tmp_path / ".aither")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    st = get_fusion_provider_status()
    assert st["google-ai-ultra"]["configured"] is True

    # Key ingestion via --from-file works cleanly (zero raw secret on command line).
    key_file = tmp_path / "ds.key"
    key_file.write_text("sk-test-deepseek-from-file\n", encoding="utf-8")
    out_file: list[str] = []
    res_file = run_fusion_command(f"key deepseek --from-file {key_file}", emit=out_file.append, sync_router=False)
    assert res_file["ok"] is True
    assert "DEEPSEEK_API_KEY=sk-test-deepseek-from-file" in (home / ".env").read_text(encoding="utf-8-sig")

    # Interactive wizard saves OpenRouter key (masked) and binds Hybrid DeepSeek V4.1 Flash + Neon.
    answers = iter(["2", "1"])
    secrets = iter(["sk-or-test-wizard-key"])
    wiz_out: list[str] = []
    res_wiz = run_fusion_setup_wizard(
        emit=wiz_out.append,
        input_fn=lambda _p: next(answers),
        secret_fn=lambda _p: next(secrets),
        sync_router=False,
    )
    assert res_wiz["ok"] is True
    assert res_wiz["interactive"] is True
    assert res_wiz["saved_keys"] == ["openrouter"]
    assert res_wiz["fusion"]["tiers"]["builder"] == "deepseek:deepseek-v4.1-flash"
    assert res_wiz["fusion"]["tiers"]["closer"] == "google-ai-ultra:gemini-4-neon"
    assert "sk-or-test-wizard-key" not in "\n".join(wiz_out)


# ---------------------------------------------------------------------------
# 8. Wave 10 #168: Bug #1 (Spine v2.1 Precedence), Bug #3 (Unbootable On-Disk
#    & Honest Host Memory), and Honest 12 GiB GPU Context Badges (#5)
# ---------------------------------------------------------------------------


def _make_gguf_header_with_arch(arch: str) -> bytes:
    """Build a minimal valid GGUF header containing ``general.architecture = arch``."""
    import struct

    enc = arch.encode("utf-8")
    return (
        b"GGUF"
        + struct.pack("<IQQ", 3, 0, 1)
        + struct.pack("<Q", len(b"general.architecture"))
        + b"general.architecture"
        + struct.pack("<IQ", 8, len(enc))
        + enc
        + b"\x00" * 32
    )


def test_bug1_scan_local_aither_ggufs_prefers_canonical_filename_over_alt_filenames(tmp_path: Path):
    """Canonical ``entry.gguf_filename`` (Spine-v2.1) must always beat legacy ``alt_filenames``
    (Spine-v2), even though ``'-' (45) < '.' (46)`` sorts Spine-v2 alphabetically first."""
    awnix_dir = tmp_path / ".local" / "share" / "awnix" / "models"
    aither_dir = tmp_path / ".aither" / "models"
    audit_dir = tmp_path / ".cache" / "aither-audit-models"
    for d in (awnix_dir, aither_dir, audit_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Case 1: Both Spine-v2 (alt) and Spine-v2.1 (canonical) in the same dir.
    legacy_spine = awnix_dir / "AitherCore-14B-Spine-v2-Hadamard-Mixed.gguf"
    canon_spine = awnix_dir / "AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf"
    legacy_spine.write_bytes(b"GGUF" + b"\0" * 64)
    canon_spine.write_bytes(b"GGUF" + b"\0" * 64)

    # Case 2: Equal-rank canonical duplicates across dirs still prefer the earlier dir.
    (awnix_dir / "AitherCore-14B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (audit_dir / "AitherCore-14B-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 64)

    by_id, extras = scan_local_aither_ggufs(extra_dirs=[awnix_dir, aither_dir, audit_dir])
    assert extras == []
    assert by_id["aithercore-14b-spine-v2.1-mixed"] == canon_spine
    assert by_id["aithercore-14b-mixed"].parent == awnix_dir

    # Case 3: Legacy alt in higher-priority dir vs canonical in lower-priority dir -> canonical STILL wins!
    canon_spine.unlink()
    canon_in_aither = aither_dir / "AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf"
    canon_in_aither.write_bytes(b"GGUF" + b"\0" * 64)
    by_id_cross, _ = scan_local_aither_ggufs(extra_dirs=[awnix_dir, aither_dir])
    assert by_id_cross["aithercore-14b-spine-v2.1-mixed"] == canon_in_aither

    # Case 4: Only legacy alt exists -> still discovered as fallback.
    canon_in_aither.unlink()
    by_id_fallback, _ = scan_local_aither_ggufs(extra_dirs=[awnix_dir, aither_dir])
    assert by_id_fallback["aithercore-14b-spine-v2.1-mixed"] == legacy_spine


def test_bug3_model_exceeds_host_memory_and_unbootable_on_disk_badges_and_fail_fast(tmp_path: Path):
    """Non-PLE models must not pool discrete VRAM + RAM; unbootable on-disk models (nemochonk /
    AitherGale-95B or oversized Apex) must never show ``select to switch`` and must fail fast
    before draining :10000 or restarting awzeal-local-gpu.service."""
    from aither_cli.aither_model_roster import (
        detect_gguf_architecture,
        model_exceeds_host_memory,
        unsupported_local_runtime_reason,
    )

    clear_roster_caches()

    gale_mix = find_roster_entry("aithergale-95b-mixedv3")
    gale_ptq1 = find_roster_entry("aithergale-95b-ptq1")
    zeal_128e = find_roster_entry("aitherzeal-35b-128e")
    zeal_orch = find_roster_entry("aitherzeal-35b-orchestrator")
    apex_284 = find_roster_entry("aitherapex-284b")
    assert all(e is not None for e in (gale_mix, gale_ptq1, zeal_128e, zeal_orch, apex_284))

    # 1. model_exceeds_host_memory must NOT blindly sum 12G VRAM + 30.6G RAM (= 42.6G) to claim 40G fits!
    assert model_exceeds_host_memory(gale_mix, vram_mb=12231, ram_mb=31358) is True
    assert model_exceeds_host_memory(gale_ptq1, vram_mb=12231, ram_mb=31358) is True
    assert model_exceeds_host_memory(gale_ptq1, vram_mb=12231, ram_mb=32768) is True
    assert model_exceeds_host_memory(apex_284, vram_mb=12231, ram_mb=31358) is True
    # PLE AitherZeal models DO fit 12G RTX 5070 VRAM!
    assert model_exceeds_host_memory(zeal_128e, vram_mb=12231, ram_mb=31358) is False
    assert model_exceeds_host_memory(zeal_orch, vram_mb=12231, ram_mb=31358) is False
    # On 32G RTX 5090 / 128G DGX Spark unified, memory fits (even though nemochonk runtime is still unsupported).
    assert model_exceeds_host_memory(gale_mix, vram_mb=32768, ram_mb=65536) is False
    assert model_exceeds_host_memory(gale_mix, vram_mb=0, ram_mb=131072) is False
    assert model_exceeds_host_memory(apex_284, vram_mb=0, ram_mb=131072) is False

    # 2. GGUF header architecture detection (nemochonk vs qwen4exp)
    gale_mix_gguf = tmp_path / "AitherGale-95B-MixedV3-Hadamard.gguf"
    gale_ptq1_gguf = tmp_path / "AitherGale-95B-PTQ1_0.gguf"
    custom_nemo_gguf = tmp_path / "Custom-NemoChonk-Preview.gguf"
    zeal_gguf = tmp_path / "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"
    apex_gguf = tmp_path / "AitherApex-284B-PTQ1_0-MoTE.gguf"

    gale_mix_gguf.write_bytes(_make_gguf_header_with_arch("nemochonk"))
    gale_ptq1_gguf.write_bytes(_make_gguf_header_with_arch("nemochonk"))
    custom_nemo_gguf.write_bytes(_make_gguf_header_with_arch("nemochonk"))
    zeal_gguf.write_bytes(_make_gguf_header_with_arch("qwen4exp"))
    apex_gguf.write_bytes(_make_gguf_header_with_arch("qwen4exp"))

    assert detect_gguf_architecture(gale_mix_gguf) == "nemochonk"
    assert detect_gguf_architecture(zeal_gguf) == "qwen4exp"
    assert unsupported_local_runtime_reason(None, gguf_path=custom_nemo_gguf) == "nemochonk runtime"
    assert unsupported_local_runtime_reason(zeal_128e, gguf_path=zeal_gguf) is None

    # 3. On-disk picker badges on 12 GiB RTX 5070 + 30.6 GiB RAM
    on_disk = {
        "aithergale-95b-mixedv3": gale_mix_gguf,
        "aithergale-95b-ptq1": gale_ptq1_gguf,
        "aitherzeal-35b-128e": zeal_gguf,
    }
    models_5070, meta_5070 = build_local_aither_roster_models(
        [],
        health=None,
        on_disk_map=on_disk,
        extra_ggufs=[custom_nemo_gguf],
        vram_mb=12231,
        ram_mb=31358,
        include_extras=True,
    )
    row_mix = next(m for m in models_5070 if m.startswith("aithergale-95b-mixedv3  [on disk"))
    row_ptq = next(m for m in models_5070 if m.startswith("aithergale-95b-ptq1  [on disk"))
    row_custom = next(m for m in models_5070 if m.startswith("Custom-NemoChonk-Preview  [on disk"))

    assert "needs 40 GB+ / nemochonk runtime · cannot run on this box" in row_mix
    assert "select to switch" not in row_mix
    assert "1M tq2" not in row_mix
    assert meta_5070[row_mix]["compatible"] is False
    assert meta_5070[row_mix]["too_large_for_host"] is True
    assert strip_picker_badge(row_mix) == "aithergale-95b-mixedv3"

    assert "needs 32 GB+ / nemochonk runtime · cannot run on this box" in row_ptq
    assert "select to switch" not in row_ptq
    assert meta_5070[row_ptq]["compatible"] is False
    assert meta_5070[row_ptq]["too_large_for_host"] is True

    assert "nemochonk runtime" in row_custom
    assert "select to switch" not in row_custom
    assert meta_5070[row_custom]["compatible"] is False

    # On a 32G RTX 5090 host, memory fits but nemochonk is still flagged unsupported locally.
    models_5090, meta_5090 = build_local_aither_roster_models(
        [],
        health=None,
        on_disk_map=on_disk,
        extra_ggufs=[],
        vram_mb=32768,
        ram_mb=65536,
    )
    row_mix_5090 = next(m for m in models_5090 if m.startswith("aithergale-95b-mixedv3  [on disk"))
    assert "needs nemochonk runtime · unsupported locally" in row_mix_5090
    assert "select to switch" not in row_mix_5090
    assert meta_5090[row_mix_5090]["compatible"] is False

    # 4. activate_local_aither_model() fails fast BEFORE draining :10000 or running systemctl/adk!
    cmds: list[list[str]] = []

    def _forbid_run(cmd, **_kw):
        cmds.append(list(cmd))
        raise AssertionError(f"Must never invoke subprocess for unbootable model: {cmd}")

    with (
        patch("aither_cli.aither_model_roster._drain_awzeal_gpu") as drain_mock,
        patch("aither_cli.aither_model_roster.probe_host_memory_mb", return_value=(12231, 31358, "RTX 5070")),
    ):
        res_mix = activate_local_aither_model(
            row_mix,
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=_forbid_run,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aitherzeal-35b-v2-128e"},
            scan_ggufs_fn=lambda: (on_disk, [custom_nemo_gguf]),
        )
        res_ptq = activate_local_aither_model(
            "aithergale-95b-ptq1",
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=_forbid_run,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aitherzeal-35b-v2-128e"},
            scan_ggufs_fn=lambda: (on_disk, [custom_nemo_gguf]),
        )
        res_custom = activate_local_aither_model(
            "Custom-NemoChonk-Preview",
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=_forbid_run,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aitherzeal-35b-v2-128e"},
            scan_ggufs_fn=lambda: (on_disk, [custom_nemo_gguf]),
        )
        res_apex = activate_local_aither_model(
            "aitherapex-284b",
            base_url="http://127.0.0.1:10000/v1",
            run_cmd=_forbid_run,
            probe_health_fn=lambda _u: {"status": "ok", "model": "aitherzeal-35b-v2-128e"},
            scan_ggufs_fn=lambda: ({"aitherapex-284b": apex_gguf}, []),
        )

    for res in (res_mix, res_ptq, res_custom, res_apex):
        assert res.ok is False
        assert res.error_message
    assert "nemochonk" in res_mix.error_message and "40 GB+" in res_mix.error_message
    assert "nemochonk" in res_ptq.error_message and "32 GB+" in res_ptq.error_message
    assert "nemochonk" in res_custom.error_message
    assert "96GB+" in res_apex.error_message or "too large" in res_apex.error_message
    drain_mock.assert_not_called()
    assert cmds == []


def test_honest_12g_gpu_context_badges_vs_24g_and_dgx(tmp_path: Path):
    """On <=14 GiB GPUs (e.g. RTX 5070 12 GiB), [on disk] rows advertise realistic achievable
    context (128e=1M, orchestrator=256K tq2 on 12G GPU, 14b=104K, 8b=180K), while >=24 GiB
    GPUs and DGX unified hosts keep full 1M / 256K badges."""
    on_disk: dict[str, Path] = {}
    for mid, fname in (
        ("aitherzeal-35b-128e", "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"),
        ("aitherzeal-35b-orchestrator", "AitherZeal-35B-v2-PTQ1_0-MoTE.gguf"),
        ("aithercore-14b-mixed", "AitherCore-14B-Hadamard-Mixed.gguf"),
        ("aithercore-14b-spine-v2.1-mixed", "AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf"),
        ("aithercore-8b-mixed", "AitherCore-8B-Hadamard-Mixed.gguf"),
        ("aithercore-3b-mixed", "AitherCore-3B-Hadamard-Mixed.gguf"),
        ("aitherbits-4b-v3-omni", "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf"),
    ):
        p = tmp_path / fname
        p.write_bytes(b"GGUF" + b"\0" * 64)
        on_disk[mid] = p

    # 1. RTX 5070 12 GiB (<= 14 GiB VRAM)
    models_12g, meta_12g = build_local_aither_roster_models(
        [],
        health=None,
        on_disk_map=on_disk,
        extra_ggufs=[],
        vram_mb=12231,
        ram_mb=31358,
    )
    by_id_12g = {strip_picker_badge(m): m for m in models_12g}
    assert "1M tq2" in by_id_12g["aitherzeal-35b-128e"]
    assert "on 12G GPU" not in by_id_12g["aitherzeal-35b-128e"]
    assert meta_12g["aitherzeal-35b-128e"]["context_length"] == 1048576

    assert "256K tq2 on 12G GPU" in by_id_12g["aitherzeal-35b-orchestrator"]
    assert meta_12g["aitherzeal-35b-orchestrator"]["context_length"] == 262144

    assert "104K tq2" in by_id_12g["aithercore-14b-mixed"]
    assert meta_12g["aithercore-14b-mixed"]["context_length"] == 106496

    assert "104K tq2" in by_id_12g["aithercore-14b-spine-v2.1-mixed"]
    assert meta_12g["aithercore-14b-spine-v2.1-mixed"]["context_length"] == 106496

    assert "180K tq2" in by_id_12g["aithercore-8b-mixed"]
    assert meta_12g["aithercore-8b-mixed"]["context_length"] == 184320

    assert "256K tq2" in by_id_12g["aithercore-3b-mixed"]
    assert "256K tq2" in by_id_12g["aitherbits-4b-v3-omni"]

    # 2. 24 GiB GPU & 128 GiB DGX Spark keep full 1M tq2 / 256K tq2!
    for vram, ram in ((24576, 65536), (0, 131072)):
        models_hi, meta_hi = build_local_aither_roster_models(
            [],
            health=None,
            on_disk_map=on_disk,
            extra_ggufs=[],
            vram_mb=vram,
            ram_mb=ram,
        )
        by_id_hi = {strip_picker_badge(m): m for m in models_hi}
        assert "1M tq2" in by_id_hi["aitherzeal-35b-128e"]
        assert "1M tq2" in by_id_hi["aitherzeal-35b-orchestrator"]
        assert "on 12G GPU" not in by_id_hi["aitherzeal-35b-orchestrator"]
        assert meta_hi["aitherzeal-35b-orchestrator"]["context_length"] == 1048576
        assert "256K tq2" in by_id_hi["aithercore-14b-mixed"]
        assert "256K tq2" in by_id_hi["aithercore-14b-spine-v2.1-mixed"]
        assert "256K tq2" in by_id_hi["aithercore-8b-mixed"]


def test_unified_aithermesh_collapses_individual_mesh_and_pooled_node_rows(tmp_path: Path, monkeypatch):
    """When :8150 AitherMesh router is live, Screen 1 collapses individual mesh peer & pooled node rows into ONE AitherMesh provider."""
    from aither_cli.aither_model_roster import enrich_picker_rows
    from aither_cli.inventory import ConfigContext, inject_live_local_rows
    from aither_cli.local_discovery import DiscoveredEndpoint

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("aither_cli.mesh_picker_pool.show_individual_mesh_nodes", lambda _cfg=None: False)

    fake_eps = [
        DiscoveredEndpoint(
            slug="custom:local-router-8150",
            provider_key="local-router-8150",
            name="Local · Aither Router (:8150)",
            base_url="http://127.0.0.1:8150/v1",
            models=("aither-fusion-sovereign",),
            port=8150,
            ssl_verify=False,
            scope="local",
        ),
        DiscoveredEndpoint(
            slug="custom:mesh-dgx-spark-8124",
            provider_key="mesh-dgx-spark-8124",
            name="AitherMesh · DGX Spark (:8124)",
            base_url="http://100.64.0.1:8124/v1",
            models=("aitherzeal-35b-engineer",),
            port=8124,
            ssl_verify=False,
            scope="mesh",
        ),
        DiscoveredEndpoint(
            slug="custom:mesh-garg-jason-10000",
            provider_key="mesh-garg-jason-10000",
            name="AitherMesh · Garg Jason (:10000)",
            base_url="http://100.64.0.6:10000/v1",
            models=("aitherzeal-35b-5070",),
            port=10000,
            ssl_verify=False,
            scope="mesh",
        ),
    ]
    monkeypatch.setattr("aither_cli.local_discovery.discover_live_local_endpoints", lambda **_kw: fake_eps)

    base_rows = [
        {
            "slug": "google-ai-ultra",
            "name": "Google AI Ultra plan",
            "models": ["gemini-4-neon"],
            "is_current": True,
        },
        {
            "slug": "custom:aither-copilot-fusion",
            "name": "Aither Copilot Fusion (Sovereign $0)",
            "api_url": "http://127.0.0.1:8150/v1",
            "models": ["aither-fusion-sovereign"],
            "is_current": False,
            "is_user_defined": True,
        },
        {
            "slug": "custom:dgx-spark-apex",
            "name": "DGX Spark AitherApex-284B (100.64.0.1:8131)",
            "api_url": "http://100.64.0.1:8131/v1",
            "models": ["aitherapex-284b"],
            "is_current": False,
            "is_user_defined": True,
        },
    ]
    ctx = ConfigContext(
        current_provider="google-ai-ultra",
        current_model="gemini-4-neon",
        current_base_url="",
        user_providers={},
        custom_providers=[],
    )
    rows, _added = inject_live_local_rows(base_rows, ctx)
    # Individual custom:mesh-* peers were NOT injected because :8150 router is present
    slugs = [r["slug"] for r in rows]
    assert "custom:mesh-dgx-spark-8124" not in slugs
    assert "custom:mesh-garg-jason-10000" not in slugs

    # When :8150/health reports pooled upstreams, manual pooled custom rows (Apex :8131) also collapse into ONE AitherMesh row
    monkeypatch.setattr(
        "aither_cli.aither_model_roster.probe_loopback_health",
        lambda url, **_kw: (
            {
                "ok": True,
                "inference_upstream": "http://100.64.0.1:8124/v1",
                "aux_upstreams": ["http://100.64.0.1:8131/v1", "http://100.64.0.6:10000/v1"],
                "mesh_node_count": 3,
                "pooled_upstreams": [
                    {"label": "standby-awzeal", "healthy": True, "url": "http://100.64.0.1:8124/v1", "models": ["aitherzeal-35b-engineer-mixed"]},
                    {"label": "standby-apex", "healthy": True, "url": "http://100.64.0.1:8131/v1", "models": ["aitherapex-284b"]},
                    {"label": "standby-mesh-0", "healthy": True, "url": "http://100.64.0.6:10000/v1", "models": ["aitherzeal-35b-5070"]},
                ],
            }
            if "8150" in str(url)
            else None
        ),
    )
    enrich_picker_rows(rows)
    final_slugs = [r["slug"] for r in rows]
    assert final_slugs == ["google-ai-ultra", "custom:aither-copilot-fusion"]
    assert "AitherMesh" in rows[1]["name"]
    assert "3 nodes" in rows[1]["name"]
    assert rows[1]["mesh_node_count"] == 3

    # Escape hatch: mesh.show_individual_nodes=true in config.yaml expands individual mesh nodes
    monkeypatch.setattr("aither_cli.mesh_picker_pool.show_individual_mesh_nodes", lambda _cfg=None: True)
    expanded_rows, _ = inject_live_local_rows(base_rows, ctx)
    expanded_slugs = {r["slug"] for r in expanded_rows}
    assert "custom:mesh-dgx-spark-8124" in expanded_slugs
    assert "custom:mesh-garg-jason-10000" in expanded_slugs

