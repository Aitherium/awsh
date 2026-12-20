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
    default_cmd = ads.build_container_run_cmd("docker", "aitherzeal-35b", use_gpu=True)
    assert "CTX=131072" in default_cmd
    assert "KV_QUANT=tq2" in default_cmd

    cuda_cmd = ads.build_container_run_cmd("docker", "aitherzeal-35b-lb2", use_gpu=True, port=8000, ctx=4096)
    assert "--gpus" in cuda_cmd
    assert "MODEL=aitherzeal-35b-lb2" in cuda_cmd
    assert "KV_QUANT=tq2" in cuda_cmd
    assert cuda_cmd[-1] == ads.GHCR_IMAGE_CUDA

    podman_cmd = ads.build_container_run_cmd("podman", "aitherbits-4b-omni", use_gpu=False, port=8123, ctx=2048, kv_quant="tq3")
    assert "--device" not in podman_cmd
    assert "FORCE_CPU=1" in podman_cmd
    assert "KV_QUANT=tq3" in podman_cmd
    assert "127.0.0.1:8123:8000" in podman_cmd
    assert podman_cmd[-1] == ads.GHCR_IMAGE_CPU


def test_setup_aithercore_docker_missing_runtime(monkeypatch) -> None:
    monkeypatch.setattr(ads, "detect_container_runtime", lambda: None)
    assert ads.setup_aithercore_docker({}, non_interactive=True) is False


def test_setup_aithercore_docker_persists_tq2_and_131072_context(monkeypatch) -> None:
    from types import SimpleNamespace

    captured_cmds: list[list[str]] = []
    saved_cfgs: list[dict] = []
    custom_providers: list[dict] = []

    monkeypatch.setattr(ads, "detect_container_runtime", lambda: "docker")
    monkeypatch.setattr(ads, "detect_nvidia_vram_gib", lambda: 0.0)
    monkeypatch.setattr(ads, "_probe_health", lambda port: {"ok": True})
    monkeypatch.setattr(ads, "_smoke_test", lambda port, alias: True)

    def fake_run(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ads.subprocess, "run", fake_run)
    monkeypatch.setattr("aither_cli.config.save_config", lambda cfg: saved_cfgs.append(dict(cfg)))
    monkeypatch.setattr(
        "aither_cli.main_provider_setup._save_custom_provider",
        lambda **kw: custom_providers.append(dict(kw)),
    )

    cfg: dict = {}
    ok = ads.setup_aithercore_docker(cfg, non_interactive=True, model_preset="3b")
    assert ok is True

    run_cmd = next(c for c in captured_cmds if c[:2] == ["docker", "run"])
    assert "CTX=131072" in run_cmd
    assert "KV_QUANT=tq2" in run_cmd
    assert cfg["model"]["context_length"] == 131072
    assert cfg["model"]["kv_quant"] == "tq2"
    assert cfg["model"]["default"] == "aithercore-3b-mixed"
    assert custom_providers and custom_providers[0]["context_length"] == 131072
    assert saved_cfgs and saved_cfgs[0]["model"]["kv_quant"] == "tq2"
