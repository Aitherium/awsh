from __future__ import annotations

from aither_cli import aithercore_docker_setup as ads


def test_recommended_tier_index_and_canonical_names() -> None:
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(24.0)]["name"] == "AitherZeal-35B-v2.1"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(12.0)]["name"] == "AitherCore-14B"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(8.0)]["name"] == "AitherCore-8B"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(0.0)]["name"] == "AitherCore-3B"

    names = [t["name"] for t in ads.AITHERCORE_TIERS]
    assert "AitherBits-4B-v3-Omni" in names
    assert "AitherBits-4B-v2" in names
    assert "AitherZeal-35B-LB2" in names
    assert "AitherZeal-35B-128E" in names
    assert "AitherZeal-35B-Orchestrator" in names
    assert "AitherZeal-35B-Engineer" in names

    ws_names = [w["name"] for w in ads.WORKSTATION_MODELS]
    assert any("AitherGale" in n for n in ws_names)
    assert any("AitherApex" in n for n in ws_names)


def test_fit_badge_and_health_shapes() -> None:
    zeal = next(t for t in ads.AITHERCORE_TIERS if t["preset"] == "aitherzeal-35b")
    assert ads.fit_badge(zeal, 0.0, False, False) == "Requires NVIDIA GPU"
    assert ads.fit_badge(zeal, 24.0, True, True) == "★ Recommended"
    assert ads._is_health_ok({"ok": True}) is True
    assert ads._is_health_ok({"status": "ok", "engine": "awzeal-qwen4-v2"}) is True
    assert ads._is_health_ok({"status": "loading"}) is False
    assert ads._is_health_ok(None) is False


def test_parse_model_selection_single_multi_all_and_default() -> None:
    assert ads.parse_model_selection("", 10, 2) == [2]
    assert ads.parse_model_selection("1,3,6", 10, 2) == [0, 2, 5]
    assert ads.parse_model_selection("all", 10, 0) == list(range(10))
    assert ads.parse_model_selection("bogus", 10, 1) == [1]


def test_build_container_run_cmd_cuda_and_cpu() -> None:
    cuda_cmd = ads.build_container_run_cmd("docker", "aitherzeal-35b-lb2", use_gpu=True, port=8000, ctx=4096)
    assert "--gpus" in cuda_cmd
    assert "MODEL=aitherzeal-35b-lb2" in cuda_cmd
    assert cuda_cmd[-1] == ads.GHCR_IMAGE_CUDA

    podman_cmd = ads.build_container_run_cmd("podman", "aitherbits-4b-omni", use_gpu=False, port=8123, ctx=2048)
    assert "--device" not in podman_cmd
    assert "FORCE_CPU=1" in podman_cmd
    assert "127.0.0.1:8123:8000" in podman_cmd
    assert podman_cmd[-1] == ads.GHCR_IMAGE_CPU


def test_setup_aithercore_docker_missing_runtime(monkeypatch) -> None:
    monkeypatch.setattr(ads, "detect_container_runtime", lambda: None)
    assert ads.setup_aithercore_docker({}, non_interactive=True) is False
