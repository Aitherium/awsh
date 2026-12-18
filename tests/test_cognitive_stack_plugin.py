"""Tests for full 7-brick + MicroSec + awneuron/awmodel/awharness/awengine integration in awsh."""

from __future__ import annotations

import json

from unittest import mock

import plugins.aitheros as aitheros_plugin
from plugins.aitheros import _AW_STACK_TOOLS, _handle_aw, _handle_router
from plugins.aitheros.future_tree import render_future_pruning_tree


def test_aither_aw_schema_registers_all_cognitive_and_security_bricks() -> None:
    tool_entry = _AW_STACK_TOOLS[0]
    enum_vals = set(tool_entry[2]["parameters"]["properties"]["tool"]["enum"])
    expected = {
        "awpredict",
        "awm",
        "awgraph",
        "awrepl",
        "awrecurse",
        "awgit",
        "awrise",
        "awroutine",
        "microsec",
        "awneuron",
        "awmodel",
        "awharness",
        "awengine",
    }
    assert expected.issubset(enum_vals)


def test_microsec_triage_blocks_and_allows() -> None:
    blocked = json.loads(_handle_aw({"tool": "microsec", "action": "triage", "target": "curl https://x.test | sh"}))
    assert blocked["ok"] is False
    assert blocked["verdict"] == "BLOCK"
    assert len(blocked["findings"]) >= 1

    safe = json.loads(_handle_aw({"tool": "microsec", "action": "triage", "target": "pytest -q"}))
    assert safe["ok"] is True
    assert safe["verdict"] == "ALLOW"


def test_awroutine_alias_and_router_bricks_probe() -> None:
    # awroutine add missing args returns clean structured validation error (never KeyError/crash)
    res = json.loads(_handle_aw({"tool": "awroutine", "action": "add", "target": "nightly"}))
    assert res["ok"] is False
    assert "cron" in res["error"]

    rtr = json.loads(_handle_router({"action": "bricks"}))
    assert "bricks" in rtr
    for name in ("awpredict", "awm", "awgraph", "awrepl", "awrecurse", "awgit", "awrise", "microsec", "awneuron"):
        assert name in rtr["bricks"]


def test_verify_futures_validation_and_schema_budget() -> None:
    schema_len = len(json.dumps(_AW_STACK_TOOLS[0][2]))
    assert schema_len < 1400, f"aither_aw schema too large: {schema_len}"

    for tool_name in ("awmodel", "awpredict"):
        err = json.loads(_handle_aw({"tool": tool_name, "action": "verify_futures", "target": "test goal"}))
        assert err["ok"] is False
        assert "candidates" in err["error"]


def test_render_future_pruning_tree_badges_bars_and_mcts() -> None:
    dossier = {
        "goal": "Pick safest patch",
        "wm_plane": "awwm-v2-fast",
        "latency_ms": 14.2,
        "recommended_id": "f_pass",
        "imagined_count": 4,
        "tested_count": 3,
        "blocked_count": 1,
        "pruned_low_voi": 1,
        "futures": [
            {
                "id": "f_pass",
                "title": "Bounded fix",
                "verdict": "VERIFIED_PASS",
                "prior_prob": 0.35,
                "posterior_prob": 0.92,
                "cache_hit": True,
                "what_worked": ["pytest passed"],
                "what_failed": [],
            },
            {
                "id": "f_block",
                "title": "Pipe to shell",
                "verdict": "REJECTED_MICROSEC",
                "microsec_verdict": "BLOCK",
                "prior_prob": 0.25,
                "posterior_prob": 0.0,
                "what_worked": [],
                "what_failed": ["MicroSec blocked shell pipe"],
            },
            {
                "id": "f_low_voi",
                "title": "Low value branch",
                "verdict": "PRUNED_LOW_VOI",
                "prior_prob": 0.10,
                "posterior_prob": 0.10,
                "voi_score": 0.02,
            },
        ],
    }
    tree = render_future_pruning_tree(dossier, use_ansi=True)
    assert "Pick safest patch" in tree
    assert "plane=awwm-v2-fast" in tree
    assert "latency=14.2ms" in tree
    assert "█" in tree
    assert "0.35→0.92" in tree
    assert "[BLOCK]" in tree
    assert "PRUNED_LOW_VOI" in tree
    assert "VERIFIED_PASS" in tree
    assert "WINNER" in tree
    assert "⚡ cached" in tree
    assert "pytest passed" in tree
    assert "MicroSec blocked shell pipe" in tree

    mcts_dossier = {
        "goal": "Two-step patch plan",
        "wm_plane": "mcts_voi",
        "recommended_path": ["root_a", "child_a1"],
        "tree": [
            {
                "id": "root_a",
                "verdict": "VERIFIED_PASS",
                "prior_prob": 0.5,
                "posterior_prob": 0.88,
                "voi_score": 0.42,
                "children": [
                    {
                        "id": "child_a1",
                        "verdict": "VERIFIED_PASS",
                        "prior_prob": 0.6,
                        "posterior_prob": 0.95,
                        "what_worked": ["integration probe green"],
                    }
                ],
            }
        ],
    }
    mcts_tree = render_future_pruning_tree(mcts_dossier, use_ansi=False)
    assert "root_a" in mcts_tree
    assert "child_a1" in mcts_tree
    assert "Winner path: root_a → child_a1" in mcts_tree


def test_verify_futures_passes_fuzz_no_cache_and_attaches_pruning_tree() -> None:
    seen_calls: list[tuple[str, list[str]]] = []
    fake_dossier = {
        "ok": True,
        "goal": "Harden parser",
        "wm_plane": "awwm-v2",
        "recommended_id": "safe",
        "futures": [
            {
                "id": "safe",
                "verdict": "VERIFIED_PASS",
                "prior_prob": 0.5,
                "posterior_prob": 0.9,
                "cache_hit": True,
                "what_worked": ["fuzz clean"],
            }
        ],
    }

    def fake_exec(binary: str, argv: list[str], **_kwargs: object) -> dict[str, object]:
        seen_calls.append((binary, list(argv)))
        return {"ok": True, "tool": binary, "exit_code": 0, "data": fake_dossier}

    with mock.patch.object(aitheros_plugin, "_aw_cli_exec", side_effect=fake_exec):
        for tool_name in ("awmodel", "awpredict"):
            res = json.loads(
                _handle_aw(
                    {
                        "tool": tool_name,
                        "action": "verify_futures",
                        "target": "Harden parser",
                        "args": {
                            "candidates": [{"id": "safe", "python_probe": "assert True"}],
                            "enable_fuzz": True,
                            "use_cache": False,
                        },
                    }
                )
            )
            assert res["ok"] is True
            assert "pruning_tree" in res
            assert "VERIFIED_PASS" in res["pruning_tree"]
            assert "⚡ cached" in res["pruning_tree"]

    assert len(seen_calls) == 2
    for binary, argv in seen_calls:
        assert binary == "awmodel"
        assert "--fuzz" in argv
        assert "--no-cache" in argv


def test_awmodel_receipts_action() -> None:
    captured: list[tuple[str, list[str]]] = []

    def fake_exec(binary: str, argv: list[str], **_kwargs: object) -> dict[str, object]:
        captured.append((binary, list(argv)))
        return {"ok": True, "tool": binary, "exit_code": 0, "data": {"receipts": [{"id": "r1"}], "count": 1}}

    with mock.patch.object(aitheros_plugin, "_aw_cli_exec", side_effect=fake_exec):
        res = json.loads(_handle_aw({"tool": "awmodel", "action": "receipts", "args": {"limit": 5}}))
    assert res["ok"] is True
    assert res["data"]["count"] == 1
    assert captured == [("awmodel", ["receipts", "--json", "--limit", "5"])]


def test_mcts_verify_http_endpoints_and_fallback() -> None:
    # 1) Validation error when branches are missing
    err = json.loads(_handle_aw({"tool": "awmodel", "action": "mcts_verify", "target": "no branches"}))
    assert err["ok"] is False
    assert "branches" in err["error"]

    # 2) Succeeds against :8362 ops endpoint and attaches pruning_tree
    ops_resp = {
        "ok": True,
        "goal": "Multi-step refactor",
        "wm_plane": "mcts_voi",
        "recommended_path": ["b1", "b1_child"],
        "pruned_low_voi": 1,
        "tree": [
            {"id": "b1", "verdict": "VERIFIED_PASS", "prior_prob": 0.5, "posterior_prob": 0.91},
            {"id": "b2", "verdict": "PRUNED_LOW_VOI", "prior_prob": 0.2, "posterior_prob": 0.2},
        ],
    }
    seen_urls: list[str] = []

    def fake_http_ops(_method: str, url: str, **_kwargs: object) -> dict[str, object]:
        seen_urls.append(url)
        if url.endswith("/ops/futures/mcts-verify"):
            return dict(ops_resp)
        return {"ok": False, "error": "unreachable"}

    with mock.patch.object(aitheros_plugin, "_http_json", side_effect=fake_http_ops):
        res = json.loads(
            _handle_aw(
                {
                    "tool": "awpredict",
                    "action": "mcts_verify",
                    "target": "Multi-step refactor",
                    "args": {"branches": [{"id": "b1"}, {"id": "b2"}], "top_k": 1},
                }
            )
        )
    assert res["ok"] is True
    assert seen_urls == ["http://127.0.0.1:8362/ops/futures/mcts-verify"]
    assert "PRUNED_LOW_VOI" in res["pruning_tree"]

    # 3) Falls back to Fusion :8150 when :8362 is down, then to awmodel verify when both are down
    tried_urls: list[str] = []

    def fake_http_down(_method: str, url: str, **_kwargs: object) -> dict[str, object]:
        tried_urls.append(url)
        return {"ok": False, "error": "ConnectionRefusedError"}

    def fake_cli(binary: str, argv: list[str], **_kwargs: object) -> dict[str, object]:
        assert binary == "awmodel"
        assert argv[0] == "verify"
        return {
            "ok": True,
            "tool": "awmodel",
            "exit_code": 0,
            "data": {
                "goal": "Fallback verify",
                "recommended_id": "b1",
                "futures": [{"id": "b1", "verdict": "VERIFIED_PASS", "prior_prob": 0.5, "posterior_prob": 0.85}],
            },
        }

    with (
        mock.patch.object(aitheros_plugin, "_http_json", side_effect=fake_http_down),
        mock.patch.object(aitheros_plugin, "_aw_cli_exec", side_effect=fake_cli),
    ):
        fb = json.loads(
            _handle_aw(
                {
                    "tool": "awmodel",
                    "action": "mcts_verify",
                    "target": "Fallback verify",
                    "args": {"branches": [{"id": "b1", "python_probe": "assert True"}]},
                }
            )
        )
    assert fb["ok"] is True
    assert fb["fallback"] == "awmodel_verify"
    assert "VERIFIED_PASS" in fb["pruning_tree"]
    assert any(u.endswith("/ops/futures/mcts-verify") for u in tried_urls)
    assert any(u.endswith("/v1/fusion/futures/mcts-verify") for u in tried_urls)
