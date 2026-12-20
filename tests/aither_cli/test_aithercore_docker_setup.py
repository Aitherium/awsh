"""Tests for turnkey `awsh setup aithercore` / `awsh model` Aither Local browser."""
from __future__ import annotations

from aither_cli import aithercore_docker_setup as ads


def test_recommended_tier_index_and_clean_names() -> None:
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(12.0)]["name"] == "AitherCore-14B"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(8.0)]["name"] == "AitherCore-8B"
    assert ads.AITHERCORE_TIERS[ads.recommended_tier_index(0.0)]["name"] == "AitherCore-3B"


def test_parse_model_selection_single_multi_all_and_default() -> None:
    assert ads.parse_model_selection("", 3, 1) == [1]
    assert ads.parse_model_selection("1,3", 3, 1) == [0, 2]
    assert ads.parse_model_selection("all", 3, 1) == [0, 1, 2]
    assert ads.parse_model_selection("2 1 2", 3, 0) == [1, 0]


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


def test_setup_subcommand_and_quick_picker_expose_aither_local() -> None:
    import argparse
    from aither_cli.main_provider_setup import _build_quick_provider_picker_rows
    from aither_cli.subcommands.setup import build_setup_parser

    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command")
    build_setup_parser(sub, cmd_setup=lambda _a: 0)
    ns = ap.parse_args(["setup", "aithercore", "--non-interactive"])
    assert ns.section == "aithercore"
    assert ns.non_interactive is True

    keys = [k for k, _ in _build_quick_provider_picker_rows()]
    assert keys[0] == "aithercore-local"
