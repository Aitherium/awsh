"""Tests for live awzeal KV cache & suffix-preservation telemetry in awsh HUD."""
from __future__ import annotations

from aither_cli import awcopilot_bridge as bridge


def test_copilot_snapshot_kv_badge_formats_live_stats():
    snap = bridge.CopilotSnapshot(
        router_online=True,
        kv_format="tq2",
        kv_cached_pct=60.28,
        kv_saved_tokens=132032,
        kv_evicts=45,
        kv_shared_pages=2063,
        kv_pool_gib=4.031,
        kv_local_nodes=4,
        kv_suffix_preserved=True,
    )
    assert snap.kv_badge == "KV tq2 60% · 132K preserved · 45 pruned · $0×4"
    assert bridge.CopilotSnapshot().kv_badge == ""


def test_fetch_copilot_snapshot_parses_kv_telemetry(monkeypatch, tmp_path):
    def fake_router_request(path: str, timeout: float = 0.9):
        if path == "/v1/fusion/policy":
            return 200, {"policy": {"preset": "hybrid-deepseek"}}, "http://127.0.0.1:8150"
        if path == "/v1/fusion/usage":
            return (
                200,
                {
                    "runs": 12,
                    "spend_usd": 0.14,
                    "saved_vs_copilot_usd": 42.0,
                    "tier_tokens": {"local_share_pct": 85.0},
                    "ignis_pass_rate": 92.0,
                    "kv_telemetry": {
                        "enabled": True,
                        "kv_format": "tq3",
                        "cached_pct": 74.5,
                        "saved_tokens": 256000,
                        "evicts": 18,
                        "shared_page_links": 910,
                        "kv_pool_gib": 3.2,
                        "local_zero_cost_nodes": 2,
                        "suffix_preserved": True,
                    },
                },
                "http://127.0.0.1:8150",
            )
        return 404, None, ""

    monkeypatch.setattr(bridge, "_router_request", fake_router_request)
    monkeypatch.setattr(bridge, "list_awsh_sessions", lambda aither_home=None: [])
    snap = bridge.fetch_copilot_snapshot(aither_home=tmp_path, include_harness=False)
    assert snap.router_online is True
    assert snap.kv_format == "tq3"
    assert snap.kv_saved_tokens == 256000
    assert snap.kv_evicts == 18
    assert snap.kv_shared_pages == 910
    assert snap.kv_local_nodes == 2
    assert snap.kv_suffix_preserved is True
    assert snap.kv_badge == "KV tq3 74% · 256K preserved · 18 pruned · $0×2"
