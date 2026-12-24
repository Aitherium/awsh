"""Tests for agent/system_explorer.py — World Model / awpredict / Prospector pre-work seeding."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from agent import system_explorer as se


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    se._reset_cache_for_tests()
    monkeypatch.setattr(se, "get_aither_home", lambda: tmp_path / ".aither")
    monkeypatch.delenv("AITHER_SYSTEM_EXPLORATION", raising=False)
    monkeypatch.delenv("TERMINAL_ENV", raising=False)
    yield
    se._reset_cache_for_tests()


def test_wsl2_awnix_host_line_and_unmounted_usb_drive_tip(monkeypatch):
    monkeypatch.setattr(se, "is_wsl", lambda: True)
    monkeypatch.setattr(se, "is_container", lambda: False)
    monkeypatch.setenv("WSL_DISTRO_NAME", "awnix")
    monkeypatch.setattr(
        se,
        "_read_os_release",
        lambda path="/etc/os-release": {
            "NAME": "awnix",
            "PRETTY_NAME": "awnix (built on CentOS Stream 9)",
        },
    )
    monkeypatch.setattr(
        se,
        "_parse_wsl_drvfs_mounts",
        lambda path="/proc/mounts": [
            {"letter": "C", "mount": "/var/mnt/c", "alias": "/mnt/c"},
            {"letter": "D", "mount": "/var/mnt/d", "alias": "/mnt/d"},
        ],
    )
    monkeypatch.setattr(
        se,
        "_probe_windows_volumes",
        lambda: [
            {"letter": "C", "label": "", "fs": "NTFS", "drive_type": "Fixed", "bus_type": "NVMe", "size_gb": 1862, "free_gb": 300.6},
            {"letter": "F", "label": "", "fs": "", "drive_type": "Removable", "bus_type": "", "size_gb": 0, "free_gb": 0},
            {"letter": "G", "label": "demo", "fs": "exFAT", "drive_type": "Fixed", "bus_type": "USB", "model": "PNY USB 3.2.2 FD", "partition_style": "MBR", "size_gb": 931.5, "free_gb": 180.0},
        ],
    )
    monkeypatch.setattr(se, "_probe_wsl_distros", lambda: ["awnix", "NVIDIA-Workbench"])
    monkeypatch.setattr(se, "_probe_gpu", lambda: ["NVIDIA GeForce RTX 5090, 32607 MiB"])

    topo = se.probe_host_topology()
    assert "WSL2 on Windows" in topo["host_line"]
    assert "awnix" in topo["host_line"]
    assert topo["windows_volumes"][0]["mounted_in_wsl"] is True
    assert topo["windows_volumes"][1]["mounted_in_wsl"] is False
    assert topo["windows_volumes"][2]["mounted_in_wsl"] is False

    seed = {
        "ok": True,
        "ts": time.time(),
        "cwd": "/tmp/ws",
        "topology": topo,
        "workspace_map": {
            "ok": True,
            "root": "/tmp/ws",
            "engine": "awpredict.FsCartographer[prospector]+HistogramEncoder",
            "n_visited": 12,
            "n_landmarks": 5,
            "by_purpose": {"api": 3, "auth": 2, "test": 2},
            "top_landmarks": [{"dir": "api", "purpose": "api"}, {"dir": "auth", "purpose": "auth"}],
        },
        "world_model": {
            "world_model_url": "https://127.0.0.1:8197",
            "world_model_online": True,
            "train_steps": 134576,
            "seeded_to_wm": True,
            "router_online": True,
        },
    }
    block = se.format_system_exploration_block(seed)
    assert "## System Exploration Seed (World Model · awpredict · Prospector)" in block
    assert "awnix" in block
    assert "WSL2 on Windows" in block
    assert "G: ('demo' exFAT, USB 'PNY USB 3.2.2 FD' MBR, 180.0/931.5GB free, NOT mounted in WSL)" in block
    assert "F: (unformatted, Removable, no media/0GB, NOT mounted in WSL)" in block
    assert "mount -t drvfs" in block
    assert "train_steps=134576, boot-seeded" in block
    assert "awpredict.FsCartographer[prospector]" in block
    assert len(block) <= se._DEFAULT_MAX_CHARS


def test_parse_wsl_drvfs_mounts(tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "drivers /usr/lib/wsl/drivers 9p ro,aname=drivers 0 0\n"
        "C:\\134 /var/mnt/c 9p rw,noatime,aname=drvfs;path=C:\\ 0 0\n"
        "E:\\134 /var/mnt/e 9p rw,noatime,aname=drvfs;path=E:\\ 0 0\n",
        encoding="utf-8",
    )
    parsed = se._parse_wsl_drvfs_mounts(str(mounts))
    assert [m["letter"] for m in parsed] == ["C", "E"]
    assert parsed[0]["mount"] == "/var/mnt/c"


def test_prospector_builtin_explore_clusters_purposes(tmp_path):
    (tmp_path / "auth").mkdir()
    (tmp_path / "auth" / "oauth.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "routes.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_api.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "junk.js").write_text("x = 1\n", encoding="utf-8")

    res = se._prospector_builtin_explore(str(tmp_path), budget=20, goal="oauth routes")
    assert res["ok"] is True
    assert res["engine"] == "prospector-builtin-heuristic"
    assert "auth" in res["by_purpose"]
    assert "api" in res["by_purpose"]
    assert "test" in res["by_purpose"]
    dirs = [lm["dir"] for lm in res["top_landmarks"]]
    assert "node_modules" not in dirs
    # Goal-relevant directories bubble to the top
    assert dirs[0] in ("auth", "api")


def test_world_model_probe_and_observe_seeding(monkeypatch):
    calls: list[tuple[str, str, dict | None]] = []

    def fake_probe(url, *, method="GET", payload=None, headers=None, timeout=0.8):
        calls.append((method, url, payload))
        if url.endswith(":8197/health"):
            return {"ok": True, "service": "AitherWorldModel", "train_steps": 42000}
        if url.endswith(":8150/health"):
            return {"status": "healthy"}
        if url.endswith("/domain/observe"):
            return {"ok": True, "transitions_buffered": 1}
        return None

    monkeypatch.setenv("AITHER_WM_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(se, "_http_json_probe", fake_probe)
    res = se.probe_and_seed_world_model(
        {"host_line": "WSL2 on Windows — distro: awnix", "arch": "x86_64", "windows_volumes": []},
        {"root": "/repo", "engine": "prospector-builtin-heuristic", "n_landmarks": 4, "by_purpose": {"api": 2}},
    )
    assert res["world_model_online"] is True
    assert res["train_steps"] == 42000
    assert res["seeded_to_wm"] is True
    assert res["router_online"] is True
    assert any(m == "POST" and u.endswith("/domain/observe") for m, u, _ in calls)


def test_skips_remote_backends(monkeypatch, tmp_path):
    monkeypatch.setenv("TERMINAL_ENV", "docker")
    assert se.get_system_exploration_block(cwd=str(tmp_path)) == ""
    monkeypatch.setenv("TERMINAL_ENV", "ssh")
    assert se.get_system_exploration_block(cwd=str(tmp_path)) == ""


def test_disabled_via_env_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("AITHER_SYSTEM_EXPLORATION", "0")
    assert se.get_system_exploration_block(cwd=str(tmp_path)) == ""


def test_disk_cache_roundtrip_avoids_reprobe(monkeypatch, tmp_path):
    ws = tmp_path / "proj"
    ws.mkdir()
    probe_calls = {"n": 0}

    def fake_topo():
        probe_calls["n"] += 1
        return {
            "hostname": "box",
            "platform": "linux",
            "arch": "x86_64",
            "is_wsl": True,
            "is_container": False,
            "distro": "awnix",
            "pretty_os": "awnix",
            "host_line": "WSL2 on Windows — distro: awnix",
            "wsl_distro": "awnix",
            "wsl_distros": ["awnix"],
            "drvfs_mounts": [],
            "windows_volumes": [],
            "linux_devices": [],
            "macos_volumes": [],
            "gpus": [],
        }

    monkeypatch.setattr(se, "probe_host_topology", fake_topo)
    monkeypatch.setattr(se, "probe_and_seed_world_model", lambda t, w: {"world_model_online": False, "router_online": False})

    b1 = se.get_system_exploration_block(cwd=str(ws), ttl_s=300)
    assert "awnix" in b1
    assert probe_calls["n"] == 1

    # Clear in-memory cache; disk cache should satisfy the second call with zero reprobes.
    se._reset_cache_for_tests()
    b2 = se.get_system_exploration_block(cwd=str(ws), ttl_s=300)
    assert "awnix" in b2
    assert probe_calls["n"] == 1


def test_timeout_fails_open(monkeypatch, tmp_path):
    ws = tmp_path / "slow"
    ws.mkdir()
    gate = threading.Event()

    def slow_run(**kwargs):
        gate.wait(timeout=2.0)
        return {"ok": True, "ts": time.time(), "topology": {}, "workspace_map": {}, "world_model": {}}

    monkeypatch.setattr(se, "_WAIT_TIMEOUT", 0.05)
    monkeypatch.setattr(se, "run_system_exploration", slow_run)
    try:
        assert se.get_system_exploration_block(cwd=str(ws)) == ""
    finally:
        gate.set()


def test_aither_aw_prospector_and_awpredict_explore(tmp_path):
    pytest.importorskip("opencopilot")
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "server.py").write_text("def run(): pass\n", encoding="utf-8")
    from plugins.aitheros import _handle_aw

    res_p = json.loads(_handle_aw({
        "tool": "prospector",
        "action": "explore",
        "target": "server api",
        "args": {"cwd": str(tmp_path), "budget": 10},
    }))
    assert res_p["ok"] is True
    assert "api" in res_p["by_purpose"]

    res_w = json.loads(_handle_aw({
        "tool": "awpredict",
        "action": "explore",
        "target": "server",
        "args": {"cwd": str(tmp_path), "budget": 10},
    }))
    assert res_w["ok"] is True
    assert res_w["n_visited"] >= 1


def test_apply_openai_header_policy_sets_interactive_priority_for_aither_tui():
    from types import SimpleNamespace
    from agent.agent_init import _apply_openai_header_policy

    agent_tui = SimpleNamespace(
        platform="tui",
        model="aither-fusion-standard",
        provider="custom",
        requested_provider="custom",
        base_url="https://127.0.0.1:8150/v1",
        _apply_user_default_headers=lambda: None,
    )
    kw = {"base_url": "https://127.0.0.1:8150/v1", "api_key": "local"}
    _apply_openai_header_policy(agent_tui, kw)
    assert kw["default_headers"]["X-Priority"] == "critical"
    assert kw["default_headers"]["X-Caller-Priority"] == "0"

    agent_cron = SimpleNamespace(
        platform="cron",
        model="aither-fusion-standard",
        provider="custom",
        requested_provider="custom",
        base_url="https://127.0.0.1:8150/v1",
        _apply_user_default_headers=lambda: None,
    )
    kw_cron = {"base_url": "https://127.0.0.1:8150/v1", "api_key": "local"}
    _apply_openai_header_policy(agent_cron, kw_cron)
    assert "X-Priority" not in (kw_cron.get("default_headers") or {})
