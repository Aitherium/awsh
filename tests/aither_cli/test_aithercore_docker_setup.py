"""Tests for turnkey `awsh setup aithercore` Docker/Podman auto-setup."""
from __future__ import annotations

from aither_cli import aithercore_docker_setup as ads


def test_recommended_tier_index_by_vram() -> None:
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(12.0)]["preset"] == "14b"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(8.0)]["preset"] == "8b"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(0.0)]["preset"] == "3b"


def test_build_container_run_cmd_docker_podman_and_cpu() -> None:
    cmd_docker = ads.build_container_run_cmd("docker", "8b", use_gpu=True)
    assert cmd_docker[0] == "docker"
    assert "--gpus" in cmd_docker and "all" in cmd_docker
    assert "MODEL=8b" in cmd_docker
    assert cmd_docker[-1] == ads.GHCR_IMAGE_CUDA

    cmd_podman = ads.build_container_run_cmd("podman", "14b", use_gpu=True)
    assert "--device" in cmd_podman and "nvidia.com/gpu=all" in cmd_podman
    assert "MODEL=14b" in cmd_podman

    cmd_cpu = ads.build_container_run_cmd("docker", "3b", use_gpu=False)
    assert "--gpus" not in cmd_cpu and "FORCE_CPU=1" in cmd_cpu
    assert cmd_cpu[-1] == ads.GHCR_IMAGE_CPU


def test_setup_subcommand_accepts_aithercore_section() -> None:
    import argparse
    from aither_cli.subcommands.setup import build_setup_parser

    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    build_setup_parser(sub, cmd_setup=lambda _a: 0)
    ns = ap.parse_args(["setup", "aithercore", "--non-interactive"])
    assert ns.section == "aithercore"
    assert ns.non_interactive is True
