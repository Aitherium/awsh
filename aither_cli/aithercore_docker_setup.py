"""Turnkey AitherCore Docker/Podman local setup inside ``awsh setup``.

Auto-detects Docker or Podman + NVIDIA GPU VRAM, pulls the public zero-PyTorch
``ghcr.io/aitherium/aithercore`` image (``:latest`` for CUDA ``sm_75..sm_120``,
``:cpu`` for CPU-only), starts the container with persistent model caching,
verifies ``/health`` and a live ``/v1/chat/completions`` response, and persists
the local provider directly into ``awsh``'s ``config.yaml`` so ``awsh`` chats
immediately with zero API keys or manual environment variables.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from typing import Any, Dict, List, Optional

GHCR_IMAGE_CUDA = "ghcr.io/aitherium/aithercore:latest"
GHCR_IMAGE_CPU = "ghcr.io/aitherium/aithercore:cpu"
DEFAULT_PORT = 8000
DEFAULT_VOLUME = "aithercore-models"
CONTAINER_NAME = "aither-aithercore-local"

AITHERCORE_TIERS: List[Dict[str, Any]] = [
    {
        "preset": "8b",
        "alias": "aithercore-8b-mixed",
        "label": "AitherCore-8B-Mixed (3.98 GiB · ~46 tok/s GPU · 5/6 code — best all-rounder)",
        "min_vram_gib": 6.0,
    },
    {
        "preset": "14b",
        "alias": "aithercore-14b-mixed",
        "label": "AitherCore-14B-Mixed (6.04 GiB · ~31 tok/s GPU · flagship 0.6636 AitherBench)",
        "min_vram_gib": 10.0,
    },
    {
        "preset": "3b",
        "alias": "aithercore-3b-mixed",
        "label": "AitherCore-3B-Mixed (1.77 GiB · ~103 tok/s GPU / fast CPU)",
        "min_vram_gib": 0.0,
    },
]


def detect_container_runtime() -> Optional[str]:
    """Return 'docker' or 'podman' if installed and responsive, else None."""
    for rt in ("docker", "podman"):
        if not shutil.which(rt):
            continue
        try:
            r = subprocess.run([rt, "info"], capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                return rt
        except Exception:
            continue
    return None


def aithercore_docker_available() -> bool:
    return detect_container_runtime() is not None


def detect_nvidia_vram_gib() -> float:
    if not shutil.which("nvidia-smi"):
        return 0.0
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if r.returncode != 0:
            return 0.0
        first = (r.stdout or "").strip().splitlines()[0].strip()
        return round(float(first) / 1024.0, 2)
    except Exception:
        return 0.0


def recommended_tier_index(vram_gib: float) -> int:
    """Index into AITHERCORE_TIERS best suited for local VRAM."""
    if vram_gib >= 10.0:
        return 1  # 14b
    if vram_gib >= 6.0:
        return 0  # 8b
    return 2  # 3b (CPU or <6 GiB)


def build_container_run_cmd(
    runtime: str,
    preset: str,
    *,
    use_gpu: bool,
    port: int = DEFAULT_PORT,
    ctx: int = 4096,
    name: str = CONTAINER_NAME,
    volume: str = DEFAULT_VOLUME,
) -> List[str]:
    image = GHCR_IMAGE_CUDA if use_gpu else GHCR_IMAGE_CPU
    cmd = [
        runtime,
        "run",
        "-d",
        "--name",
        name,
        "--restart",
        "unless-stopped",
        "-p",
        f"127.0.0.1:{int(port)}:8000",
        "-v",
        f"{volume}:/models",
        "-e",
        f"MODEL={preset}",
        "-e",
        f"CTX={int(ctx)}",
    ]
    if use_gpu:
        if runtime == "podman":
            cmd.extend(["--device", "nvidia.com/gpu=all"])
        else:
            cmd.extend(["--gpus", "all"])
    else:
        cmd.extend(["-e", "FORCE_CPU=1"])
    cmd.append(image)
    return cmd


def _probe_health(port: int, timeout: float = 3.0) -> Optional[Dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _smoke_test(port: int, model_alias: str, timeout: float = 90.0) -> bool:
    payload = json.dumps({
        "model": model_alias,
        "messages": [{"role": "user", "content": "Reply with ONLY OK."}],
        "max_tokens": 8,
        "temperature": 0.0,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{int(port)}/v1/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            choices = data.get("choices") or []
            return bool(choices and (choices[0].get("message") or {}).get("content"))
    except Exception:
        return False


def _persist_awsh_aithercore_config(config: dict, base_url: str, model_alias: str, ctx: int = 4096) -> None:
    """Save AitherCore Local into awsh's config.yaml as the active provider + saved custom provider."""
    from aither_cli.config import save_config
    from aither_cli.main_provider_setup import _save_custom_provider

    _save_custom_provider(
        base_url=base_url,
        api_key="local",
        model=model_alias,
        context_length=ctx,
        name="AitherCore Local",
    )
    config["model"] = {
        "provider": "custom",
        "base_url": base_url,
        "default": model_alias,
        "context_length": ctx,
    }
    save_config(config)


def setup_aithercore_docker(
    config: dict,
    *,
    non_interactive: bool = False,
    model_preset: Optional[str] = None,
    port: int = DEFAULT_PORT,
    ctx: int = 4096,
) -> bool:
    """Interactive or non-interactive AitherCore Docker/Podman setup for ``awsh setup``."""
    from aither_cli.setup import (
        print_error,
        print_header,
        print_info,
        print_success,
        print_warning,
        prompt_choice,
    )

    print_header("AitherCore Local (Zero-PyTorch Docker/Podman)")

    runtime = detect_container_runtime()
    if runtime is None:
        print_error("Docker or Podman is required for AitherCore Local, but neither is running.")
        print_info("Install Docker Desktop (https://docker.com) or Podman, then re-run: awsh setup aithercore")
        return False

    vram_gib = detect_nvidia_vram_gib()
    force_cpu = os.environ.get("AITHERCORE_FORCE_CPU", "").strip().lower() in ("1", "true", "yes")
    use_gpu = (not force_cpu) and (vram_gib >= 4.0)
    image = GHCR_IMAGE_CUDA if use_gpu else GHCR_IMAGE_CPU
    print_info(
        f"Runtime: {runtime} | Hardware: "
        + (f"NVIDIA GPU ({vram_gib:.1f} GiB VRAM)" if use_gpu else "CPU-only")
    )

    env_preset = (model_preset or os.environ.get("AITHERCORE_MODEL") or "").strip().lower()
    if env_preset and any(t["preset"] == env_preset for t in AITHERCORE_TIERS):
        tier = next(t for t in AITHERCORE_TIERS if t["preset"] == env_preset)
    elif non_interactive:
        tier = AITHERCORE_TIERS[recommended_tier_index(vram_gib if use_gpu else 0.0)]
    else:
        default_idx = recommended_tier_index(vram_gib if use_gpu else 0.0)
        labels = [
            ("★ " if i == default_idx else "  ") + t["label"]
            for i, t in enumerate(AITHERCORE_TIERS)
        ]
        pick = prompt_choice("Select an AitherCore model (★ recommended for this machine):", labels, default_idx)
        tier = AITHERCORE_TIERS[pick]

    print_info(f"Pulling public image {image} (GitHub Container Registry, no login required)...")
    pull_r = subprocess.run([runtime, "pull", image], check=False)
    if pull_r.returncode != 0:
        print_error(f"Failed to pull {image} via {runtime} (exit {pull_r.returncode}).")
        return False

    subprocess.run([runtime, "rm", "-f", CONTAINER_NAME], capture_output=True, text=True, check=False)

    run_cmd = build_container_run_cmd(runtime, tier["preset"], use_gpu=use_gpu, port=port, ctx=ctx)
    print_info(
        f"Starting {tier['alias']} on http://127.0.0.1:{port}/v1 "
        "(first boot downloads + SHA-256 verifies the GGUF into volume `aithercore-models`)..."
    )
    start_r = subprocess.run(run_cmd, capture_output=True, text=True, check=False)
    if start_r.returncode != 0:
        print_error((start_r.stderr or start_r.stdout or "Failed to start AitherCore container").strip())
        return False

    print_info("Waiting for AitherCore /health (this takes ~1–3 min on first model download, ~2s on restarts)...")
    deadline = time.monotonic() + 420
    health = None
    while time.monotonic() < deadline:
        health = _probe_health(port)
        if health and health.get("ok"):
            break
        time.sleep(2)

    if not health or not health.get("ok"):
        print_error(f"AitherCore did not become healthy on :{port}. Check logs with: {runtime} logs {CONTAINER_NAME}")
        return False

    print_info("Running live /v1/chat/completions smoke test...")
    if not _smoke_test(port, tier["alias"]):
        print_warning("Health check passed, but completion smoke test timed out; saving config anyway.")

    base_url = f"http://127.0.0.1:{port}/v1"
    _persist_awsh_aithercore_config(config, base_url, tier["alias"], ctx=ctx)
    print_success(f"AitherCore Local is live! Model: {tier['alias']} ({base_url})")
    print_info("Start chatting right now with: awsh")
    return True
