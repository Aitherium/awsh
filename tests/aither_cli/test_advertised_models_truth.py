"""End-to-end truth tests for advertised models across awsh pickers, OAuth, custom peers, and BYOK catalogs.

Covers all Wave 3 Surface 2 & Surface 4A fixes:
1. Google AI Ultra advertises ONLY the 5 live-verified working Ultra models (never gemini-2.5-pro / retired IDs).
2. Ghost Nous Portal (55 models) is never rendered when logged out with a connector-only guest record.
3. Unreachable custom peers: no bogus TLS warning on plain http://, fast fail without double-probe,
   explicit offline/unreachable picker status, and no silent accept or bogus `/v1` hint on switch.
4. Scrubbed Fusion presets, current BYOK catalogs, AitherCore Spine v2.1 registration, and suppression
   of duplicate raw-GGUF llamacpp clutter alongside Local awzeal-d (:10000).
"""

from __future__ import annotations

import logging
import time
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# 1. Google AI Ultra & Fusion extra models truth
# ---------------------------------------------------------------------------


LIVE_VERIFIED_ULTRA_MODELS = [
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
]


def test_google_ai_ultra_static_catalog_only_contains_five_live_verified_models():
    from aither_cli.models_catalog_static import _PROVIDER_MODELS

    assert _PROVIDER_MODELS["google-ai-ultra"] == LIVE_VERIFIED_ULTRA_MODELS
    for forbidden in ("gemini-2.5-pro", "gemini-3.8-flash", "gemini-4-argon", "gemini-3.6-flash"):
        assert forbidden not in _PROVIDER_MODELS["google-ai-ultra"]
        assert forbidden not in _PROVIDER_MODELS["gemini"]
        assert forbidden not in _PROVIDER_MODELS["google"]


def test_fusion_custom_row_extra_models_never_inject_retired_or_400_ids(monkeypatch):
    from aither_cli.model_switch_providers import list_authenticated_providers

    monkeypatch.setattr("agent.models_dev.fetch_models_dev", dict)
    monkeypatch.setattr(
        "aither_cli.aither_connect.get_fusion_provider_status",
        lambda: {
            "deepseek": {"configured": True},
            "google-ai-ultra": {"configured": True},
            "google": {"configured": True},
            "anthropic": {"configured": True},
            "openai": {"configured": True},
        },
    )
    monkeypatch.setattr("aither_cli.local_runtime.bootstrap.staged_model_ids", list)

    rows = list_authenticated_providers(
        current_provider="custom",
        current_base_url="https://fusion.a30.services/v1",
        custom_providers=[
            {
                "name": "Aither Copilot Fusion (Sovereign $0)",
                "base_url": "https://fusion.a30.services/v1",
                "model": "aither-fusion-balanced",
            }
        ],
        probe_custom_providers=False,
        max_models=50,
    )
    fusion_rows = [r for r in rows if "copilot fusion" in r["name"].lower()]
    assert len(fusion_rows) == 1
    models = fusion_rows[0]["models"]
    for live_ultra in LIVE_VERIFIED_ULTRA_MODELS:
        assert live_ultra in models
    for bad in ("gemini-2.5-pro", "deepseek-chat", "deepseek-reasoner", "claude-opus-4-7", "gpt-5.4", "gpt-5.3-codex"):
        assert bad not in models


# ---------------------------------------------------------------------------
# 2. Kill Ghost Nous Portal (55 models) when logged out
# ---------------------------------------------------------------------------


def test_connector_only_nous_guest_never_renders_ghost_nous_portal(tmp_path, monkeypatch):
    """A stale connector-only anonymous record in auth.json (welcome_claim unset / False, no
    NOUS_API_KEY, no paid pool entry) must NOT render a 55-model 'Nous Portal' picker row."""
    from agent import models_dev
    from aither_cli import anon_auth
    from aither_cli import model_switch_providers as msp
    from aither_cli import models as models_mod
    from aither_cli.auth import _save_auth_store

    aither_home = tmp_path / "aither"
    aither_home.mkdir()
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    monkeypatch.setenv("AITHER_SHARED_AUTH_DIR", str(tmp_path / "shared-store"))
    for var in ("NOUS_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "LM_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    # Exact shape observed on logged-out profiles with connector-only guest state.
    connector_only_guest = {
        "auth_method": "anonymous",
        "account_tier": "anonymous",
        "anon_token": "anon_connector_only",
        "client_id": "nas-anonymous",
        "portal_base_url": "https://portal.nousresearch.com",
        "user_id": "anon_u1",
        "org_id": "anon_o1",
        "welcome_claim": False,
    }
    _save_auth_store({"providers": {"nous": connector_only_guest}})

    assert anon_auth.has_guest() is True
    assert anon_auth.guest_allowed() is True
    assert anon_auth.free_inference_active() is False
    assert anon_auth.guest_without_free_tier(connector_only_guest) is True

    # Direct helper checks
    assert msp._auth_store_has_provider("nous") is False
    assert msp._free_tier_nous_row({"name": "Nous Portal", "models": []}) is None

    # Full picker check (must never even fetch the Portal catalog!)
    monkeypatch.setattr(models_dev, "fetch_models_dev", lambda *a, **k: {})
    monkeypatch.setattr(models_mod, "fetch_ollama_cloud_models", lambda *a, **k: [])
    monkeypatch.setattr(
        msp,
        "_nous_picker_model_ids",
        lambda *a, **k: pytest.fail("logged-out connector guest must not fetch Nous Portal catalog"),
    )
    rows = msp.list_picker_providers(
        current_provider="",
        current_base_url="",
        user_providers={},
        custom_providers=[],
        probe_custom_providers=False,
    )
    nous_rows = [r for r in rows if str(r.get("slug", "")).lower() == "nous"]
    assert nous_rows == []

    # If a real NOUS_API_KEY is explicitly configured alongside the guest record, it still surfaces.
    monkeypatch.setenv("NOUS_API_KEY", "sk-real-nous-key")
    assert msp._free_tier_nous_row({"name": "Nous Portal", "models": []}) == {
        "name": "Nous Portal",
        "models": [],
    }


# ---------------------------------------------------------------------------
# 3. Unreachable custom peer handling & plain http:// TLS warning suppression
# ---------------------------------------------------------------------------


def test_ssl_verify_false_suppresses_bogus_tls_warning_for_plain_http(caplog):
    from agent.ssl_verify import build_client_ssl_context, resolve_httpx_verify

    with caplog.at_level(logging.WARNING, logger="agent.ssl_verify"):
        assert resolve_httpx_verify(ssl_verify=False, base_url="http://100.64.0.1:8131/v1") is False
        assert build_client_ssl_context(ssl_verify=False, base_url="http://100.64.0.1:8131/v1") is False
    assert "TLS certificate verification DISABLED" not in caplog.text

    # Genuine https:// with ssl_verify=False MUST still warn.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agent.ssl_verify"):
        assert resolve_httpx_verify(ssl_verify=False, base_url="https://100.64.0.1:8131/v1") is False
    assert "TLS certificate verification DISABLED" in caplog.text


def test_probe_api_models_fails_fast_without_double_probe_or_bogus_v1_hint(monkeypatch):
    from aither_cli import models as models_mod

    models_mod._probe_neg_cache.clear()
    calls: list[str] = []

    def _timeout_get(url, **_kwargs):
        calls.append(url)
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(models_mod, "_get_json", _timeout_get)
    result = models_mod.probe_api_models("", "http://100.64.0.1:8131/v1", timeout=1.0)
    # Must NOT double-probe the alternate path on the same unreachable host:port.
    assert calls == ["http://100.64.0.1:8131/v1/models"]
    assert result["models"] is None
    assert result["unreachable"] is True
    assert result["suggested_base_url"] is None
    assert models_mod.is_endpoint_recently_unreachable("http://100.64.0.1:8131/v1") is True

    # Second probe hits negative cache instantaneously with zero new network calls.
    t0 = time.monotonic()
    result2 = models_mod.probe_api_models("", "http://100.64.0.1:8131/v1", timeout=1.0)
    assert (time.monotonic() - t0) < 0.2
    assert calls == ["http://100.64.0.1:8131/v1/models"]
    assert result2["unreachable"] is True
    assert result2["suggested_base_url"] is None


def test_unreachable_custom_peer_marked_offline_in_picker_and_rejected_on_switch(tmp_path, monkeypatch):
    from aither_cli import models as models_mod
    from aither_cli.model_switch import switch_model
    from aither_cli.model_switch_providers import list_picker_providers
    from aither_cli.models_validate import validate_requested_model

    aither_home = tmp_path / "aither"
    aither_home.mkdir()
    (aither_home / "config.yaml").write_text(
        "model:\n"
        "  provider: custom\n"
        "  default: aitherzeal-35b-v2-128e\n"
        "  base_url: http://127.0.0.1:10000/v1\n"
        "custom_providers:\n"
        "- name: DGX Spark AitherApex-552B\n"
        "  base_url: http://100.64.0.1:8131/v1\n"
        "  api_key: no-key-required\n"
        "  model: aitherapex-552b\n"
        "  models:\n"
        "  - aitherapex-552b\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    models_mod._probe_neg_cache.clear()

    def _conn_refused(url, **_kwargs):
        raise urllib.error.URLError(ConnectionRefusedError("Connection refused"))

    monkeypatch.setattr(models_mod, "_get_json", _conn_refused)
    monkeypatch.setattr("agent.models_dev.fetch_models_dev", dict)
    monkeypatch.setattr("aither_cli.aither_model_roster.probe_loopback_health", lambda *a, **k: None)

    custom_providers = [
        {
            "name": "DGX Spark AitherApex-552B",
            "base_url": "http://100.64.0.1:8131/v1",
            "api_key": "no-key-required",
            "model": "aitherapex-552b",
            "models": ["aitherapex-552b"],
        }
    ]
    rows = list_picker_providers(
        current_provider="custom",
        current_base_url="http://127.0.0.1:10000/v1",
        custom_providers=custom_providers,
        probe_custom_providers=True,
    )
    spark = next(r for r in rows if "dgx spark" in r["name"].lower())
    assert spark.get("unreachable") is True
    assert spark.get("status") == "offline"
    assert "unreachable" in str(spark.get("warning") or "").lower()

    # Validation refuses unreachable peer cleanly with NO bogus `/v1` suggestion.
    verdict = validate_requested_model(
        "aitherapex-552b",
        "custom:dgx-spark-aitherapex-552b",
        api_key="",
        base_url="http://100.64.0.1:8131/v1",
        api_mode="chat_completions",
    )
    assert verdict["accepted"] is False
    assert verdict["persist"] is False
    assert verdict.get("unreachable") is True
    assert "expects `/v1`" not in verdict["message"]
    assert "cannot reach" in verdict["message"].lower()

    # switch_model does NOT silently accept via _config_declares_model when peer is unreachable.
    res = switch_model(
        "aitherapex-552b",
        current_provider="custom",
        current_model="aitherzeal-35b-v2-128e",
        current_base_url="http://127.0.0.1:10000/v1",
        explicit_provider="custom:dgx-spark-aitherapex-552b",
        custom_providers=custom_providers,
    )
    assert res.success is False
    assert "cannot reach" in (res.error_message or "").lower()
    assert "expects `/v1`" not in (res.error_message or "")


# ---------------------------------------------------------------------------
# 4. Scrubbed Fusion presets, BYOK catalogs, Spine v2.1 & llamacpp dedup
# ---------------------------------------------------------------------------


def test_scrubbed_fusion_presets_and_byok_catalogs_have_no_retired_defaults():
    from aither_cli.aither_model_roster import COPILOT_FUSION_PRESET_SPECS
    from aither_cli.cli_fusion_command import FUSION_PRESETS
    from aither_cli.models_catalog_static import (
        FUSION_CLOUD_MODELS,
        OPENROUTER_MODELS,
        _PROVIDER_MODELS,
    )

    # Fusion presets
    assert all(v == "local:aitherbits-4b-v3-omni" for v in FUSION_PRESETS["fast"].values())
    assert FUSION_PRESETS["max"]["builder"] == "anthropic:claude-opus-5-5"
    max_badge = dict((mid, badge) for mid, _p, badge in COPILOT_FUSION_PRESET_SPECS)["aither-fusion-max"]
    assert "Claude Opus 5.5" in max_badge and "4.7" not in max_badge

    # Scrubbed BYOK catalogs
    assert "deepseek-chat" not in _PROVIDER_MODELS["deepseek"]
    assert "deepseek-reasoner" not in _PROVIDER_MODELS["deepseek"]
    assert _PROVIDER_MODELS["deepseek"][0] == "deepseek-v4-flash"

    for stale_google in ("gemini-3.8-flash", "gemini-4-argon", "gemini-2.5-pro"):
        assert stale_google not in _PROVIDER_MODELS["gemini"]
        assert stale_google not in _PROVIDER_MODELS["google"]
        assert f"google/{stale_google}" not in _PROVIDER_MODELS["vertex"]
        assert f"google/{stale_google}" not in [mid for mid, _ in OPENROUTER_MODELS]

    for stale_openai in ("gpt-5.4", "gpt-5.5", "gpt-4o", "gpt-4o-mini"):
        assert stale_openai not in _PROVIDER_MODELS["openai"]
        assert stale_openai not in _PROVIDER_MODELS["openai-api"]

    for stale_anthropic in ("claude-opus-4-20250514", "claude-sonnet-4-20250514", "claude-opus-4-5-20251101"):
        assert stale_anthropic not in _PROVIDER_MODELS["anthropic"]

    assert "deepseek/deepseek-v3-0324" not in _PROVIDER_MODELS["novita"]
    for stale_fusion in ("deepseek-chat", "deepseek-reasoner", "gemini-2.5-pro", "claude-opus-4-7", "gpt-5.3-codex"):
        assert stale_fusion not in FUSION_CLOUD_MODELS


def test_aithercore_spine_v2_1_registered_and_llamacpp_awzeal_dupes_suppressed(tmp_path, monkeypatch):
    from agent.model_metadata import get_model_context_length
    from aither_cli.aither_model_roster import (
        enrich_picker_rows,
        find_roster_entry,
        match_gguf_to_roster,
    )
    from aither_cli.local_runtime.catalog import CATALOG
    from aither_cli.models_catalog_static import AITHER_MODEL_FAMILIES

    # Spine v2.1 registration across all 4 sources
    entry = find_roster_entry("aithercore-14b-spine-v2.1-mixed")
    assert entry is not None and entry.family == "AitherCore"
    assert match_gguf_to_roster("AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf") is entry
    assert "aithercore-14b-spine-v2.1-mixed" in {c.id for c in CATALOG}
    core_family = next(f for f in AITHER_MODEL_FAMILIES if f["family"] == "AitherCore")
    assert "aithercore-14b-spine-v2.1-mixed" in core_family["models"]
    assert get_model_context_length("aithercore-14b-spine-v2.1-mixed") == 262144

    # Duplicate raw-GGUF llamacpp clutter is suppressed when Local awzeal-d is present
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither" / "tui"))
    awnix_dir = tmp_path / ".local" / "share" / "awnix" / "models"
    awnix_dir.mkdir(parents=True)
    (awnix_dir / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf").write_bytes(b"GGUF" + b"\0" * 32)
    (awnix_dir / "loyal-6gb.gguf").write_bytes(b"GGUF" + b"\0" * 32)

    rows = [
        {
            "slug": "custom:local-awzeal-d-(:10000)",
            "name": "Local awzeal-d (:10000)",
            "api_url": "http://127.0.0.1:10000/v1",
            "is_current": True,
            "is_user_defined": True,
            "models": ["aitherzeal-35b-v2-128e"],
            "total_models": 1,
        },
        {
            "slug": "llamacpp",
            "name": "Local",
            "is_current": False,
            "is_user_defined": False,
            "models": [
                "AitherBits-4B-v3-Hadamard-PTQ2_A32",
                "AitherCore-14B-Spine-v2.1-Hadamard-Mixed",
                "Ternary-Bonsai-2-4B-PTQ1_0",
                "Qwen4-35B-A3B-PTQ1_0-MoTE",
                "loyal-6gb",
            ],
            "total_models": 5,
        },
    ]
    with patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=None):
        enrich_picker_rows(rows)

    slugs = [r["slug"] for r in rows]
    assert "llamacpp" not in slugs
    awzeal_row = next(r for r in rows if r["slug"].startswith("custom:local-awzeal"))
    assert any("aithercore-14b-spine-v2.1-mixed  [on disk" in m for m in awzeal_row["models"])

    # Genuine third-party llama.cpp GGUFs stay visible even alongside Local awzeal-d.
    rows_with_third_party = [
        {
            "slug": "custom:local-awzeal-d-(:10000)",
            "name": "Local awzeal-d (:10000)",
            "api_url": "http://127.0.0.1:10000/v1",
            "is_current": True,
            "is_user_defined": True,
            "models": ["aitherzeal-35b-v2-128e"],
            "total_models": 1,
        },
        {
            "slug": "llamacpp",
            "name": "Local",
            "is_current": False,
            "is_user_defined": False,
            "models": ["AitherBits-4B-v3-Hadamard-PTQ2_A32", "Qwen3.5-9B-IQ4_XS"],
            "total_models": 2,
        },
    ]
    with patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=None):
        enrich_picker_rows(rows_with_third_party)

    llama_row = next(r for r in rows_with_third_party if r["slug"] == "llamacpp")
    assert llama_row["models"] == ["Qwen3.5-9B-IQ4_XS"]
    assert llama_row["total_models"] == 1


def test_deprecated_aithercore_ptq2_models_hidden_from_default_pickers_and_catalogs(tmp_path, monkeypatch):
    """Empirically broken pure-2-bit aithercore-{3b,8b,14b}-ptq2 entries must stay hidden from
    default /model pickers, static family listings, and CATALOG even when their GGUFs are on disk,
    while explicit lookup/GGUF matching stays intact and healthy -mixed / spine-v2.1 stay advertised."""
    from aither_cli.aither_model_roster import (
        build_local_aither_roster_models,
        enrich_picker_rows,
        find_roster_entry,
        match_gguf_to_roster,
        strip_picker_badge,
    )
    from aither_cli.local_runtime.catalog import CATALOG
    from aither_cli.models_catalog_static import AITHER_MODEL_FAMILIES

    deprecated_ids = ("aithercore-3b-ptq2", "aithercore-8b-ptq2", "aithercore-14b-ptq2")
    catalog_ids = {c.id for c in CATALOG}
    static_ids = {mid for fam in AITHER_MODEL_FAMILIES for mid in fam["models"]}

    for dep_id in deprecated_ids:
        entry = find_roster_entry(dep_id)
        assert entry is not None and entry.deprecated is True
        assert match_gguf_to_roster(entry.gguf_filename) is entry
        assert dep_id not in catalog_ids
        assert dep_id not in static_ids

    # Stage both deprecated PTQ2 and healthy Mixed/Spine GGUFs on disk.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither" / "tui"))
    awnix_dir = tmp_path / ".local" / "share" / "awnix" / "models"
    awnix_dir.mkdir(parents=True)
    on_disk = {}
    for mid, fname in (
        ("aithercore-3b-ptq2", "AitherCore-3B-Hadamard-PTQ2_A32.gguf"),
        ("aithercore-8b-ptq2", "AitherCore-8B-Hadamard-PTQ2_A32.gguf"),
        ("aithercore-14b-ptq2", "AitherCore-14B-Hadamard-PTQ2_A32.gguf"),
        ("aithercore-8b-mixed", "AitherCore-8B-Hadamard-Mixed.gguf"),
        ("aithercore-14b-mixed", "AitherCore-14B-Hadamard-Mixed.gguf"),
        ("aithercore-14b-spine-v2.1-mixed", "AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf"),
        ("aitherbits-4b-v3-omni", "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf"),
    ):
        p = awnix_dir / fname
        p.write_bytes(b"GGUF" + b"\0" * 32)
        on_disk[mid] = p

    models, _meta = build_local_aither_roster_models([], health=None, on_disk_map=on_disk, extra_ggufs=[])
    bare_ids = {strip_picker_badge(m) for m in models}
    for dep_id in deprecated_ids:
        assert dep_id not in bare_ids
    for healthy in ("aitherbits-4b-v3-omni", "aithercore-8b-mixed", "aithercore-14b-mixed", "aithercore-14b-spine-v2.1-mixed"):
        assert healthy in bare_ids

    # Enriching picker rows keeps PTQ2 hidden from BOTH Local awzeal-d and llamacpp.
    rows = [
        {
            "slug": "custom:local-awzeal-d-(:10000)",
            "name": "Local awzeal-d (:10000)",
            "api_url": "http://127.0.0.1:10000/v1",
            "is_current": True,
            "is_user_defined": True,
            "models": ["aitherzeal-35b-v2-128e"],
            "total_models": 1,
        },
        {
            "slug": "llamacpp",
            "name": "Local",
            "is_current": False,
            "is_user_defined": False,
            "models": [
                "AitherCore-3B-Hadamard-PTQ2_A32",
                "AitherCore-8B-Hadamard-PTQ2_A32",
                "AitherCore-14B-Hadamard-PTQ2_A32",
            ],
            "total_models": 3,
        },
    ]
    with patch("aither_cli.aither_model_roster.probe_loopback_health", return_value=None):
        enrich_picker_rows(rows)

    assert [r["slug"] for r in rows] == ["custom:local-awzeal-d-(:10000)"]
    awzeal_bare = {strip_picker_badge(m) for m in rows[0]["models"]}
    for dep_id in deprecated_ids:
        assert dep_id not in awzeal_bare

