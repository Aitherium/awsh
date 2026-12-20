"""Turnkey AitherCore Local model browser & Docker/Podman auto-setup inside ``awsh``.

Presents the canonical AitherCore catalog (**AitherCore-3B**, **AitherCore-8B**, **AitherCore-14B**)
with live hardware-fit badges, supports pressing Enter for the auto-sized
recommended default OR selecting one or multiple models (e.g. ``1,2`` or ``all``)
to pre-stage in volume ``aithercore-models`` and register in ``awsh``, plus a
one-click jump to browse other open models (Qwen / DeepSeek / llama.cpp).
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
        "preset": "3b",
        "name": "AitherCore-3B",
        "alias": "aithercore-3b-mixed",
        "size_gib": 1.77,
        "min_vram_gib": 0.0,
        "summary": "1.8 GB · Fast on CPU or any laptop (~103 tok/s GPU)",
    },
    {
        "preset": "8b",
        "name": "AitherCore-8B",
        "alias": "aithercore-8b-mixed",
        "size_gib": 3.98,
        "min_vram_gib": 6.0,
        "summary": "4.0 GB · Everyday coding & chat (~46 tok/s on 8 GB GPU)",
    },
    {
        "preset": "14b",
        "name": "AitherCore-14B",
        "alias": "aithercore-14b-mixed",
        "size_gib": 6.04,
        "min_vram_gib": 10.0,
        "summary": "6.0 GB · Flagship reasoning on 12 GB+ GPU (~31 tok/s)",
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
        return 2  # AitherCore-14B
    if vram_gib >= 6.0:
        return 1  # AitherCore-8B
    return 0  # AitherCore-3B


def fit_badge(tier: Dict[str, Any], vram_gib: float, use_gpu: bool, is_recommended: bool) -> str:
    if is_recommended:
        return "★ Recommended"
    if use_gpu and vram_gib >= float(tier["min_vram_gib"]):
        return "✓ Fits GPU"
    if not use_gpu and tier["preset"] == "3b":
        return "✓ CPU ready"
    if not use_gpu:
        return "CPU (slower)"
    return f"Needs {int(tier['min_vram_gib'])} GB+ VRAM"


def parse_model_selection(raw: str, count: int, default_idx: int) -> List[int]:
    """Parse user browser selection: '' -> [default], 'all' -> all, '1,3' -> [0, 2]."""
    txt = (raw or "").strip().lower()
    if not txt:
        return [default_idx]
    if txt in ("all", "*"):
        return list(range(count))
    picked: List[int] = []
    for part in txt.replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < count and idx not in picked:
                picked.append(idx)
    return picked or [default_idx]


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


def _prestage_extra_model(runtime: str, image: str, preset: str, volume: str = DEFAULT_VOLUME) -> bool:
    """Download & SHA-256 verify an extra selected model into the shared Docker volume."""
    cmd = [
        runtime,
        "run",
        "--rm",
        "-v",
        f"{volume}:/models",
        "-e",
        f"MODEL={preset}",
        "--entrypoint",
        "python3",
        image,
        "-c",
        (
            "import sys; sys.path.insert(0, '/opt/awzeal'); "
            "from pathlib import Path; import aithercore_docker_entrypoint as e; "
            f"e._ensure_model({preset!r}, Path('/models'))"
        ),
    ]
    return subprocess.run(cmd, check=False).returncode == 0


def _persist_awsh_aithercore_config(
    config: dict,
    base_url: str,
    active_tier: Dict[str, Any],
    all_selected: List[Dict[str, Any]],
    ctx: int = 4096,
) -> None:
    """Save active Aither Local model + any additional selected models into awsh config.yaml."""
    from aither_cli.config import save_config
    from aither_cli.main_provider_setup import _save_custom_provider

    for tier in all_selected:
        _save_custom_provider(
            base_url=base_url,
            api_key="local",
            model=tier["alias"],
            context_length=ctx,
            name=f"{tier['name']} (Local)",
        )
    config["model"] = {
        "provider": "custom",
        "base_url": base_url,
        "default": active_tier["alias"],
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
    """Interactive model browser or headless auto-setup for Aither Local."""
    from aither_cli.setup import (
        print_error,
        print_header,
        print_info,
        print_success,
        print_warning,
        prompt,
    )

    print_header("AitherCore Local — Browse & Run Free on Your Machine")

    runtime = detect_container_runtime()
    if runtime is None:
        print_error("Docker or Podman is required for AitherCore Local, but neither is running.")
        print_info("Install Docker Desktop (https://docker.com) or Podman, then re-run: awsh setup aithercore")
        return False

    vram_gib = detect_nvidia_vram_gib()
    force_cpu = os.environ.get("AITHERCORE_FORCE_CPU", "").strip().lower() in ("1", "true", "yes")
    use_gpu = (not force_cpu) and (vram_gib >= 4.0)
    image = GHCR_IMAGE_CUDA if use_gpu else GHCR_IMAGE_CPU
    default_idx = recommended_tier_index(vram_gib if use_gpu else 0.0)
    print_info(
        f"Runtime: {runtime} | Hardware: "
        + (f"NVIDIA GPU ({vram_gib:.1f} GB VRAM)" if use_gpu else "CPU-only")
    )

    env_preset = (model_preset or os.environ.get("AITHERCORE_MODEL") or "").strip().lower()
    if env_preset:
        req_parts = [p.strip() for p in env_preset.split(",") if p.strip()]
        selected = [t for t in AITHERCORE_TIERS if t["preset"] in req_parts]
        if not selected:
            selected = [AITHERCORE_TIERS[default_idx]]
    elif non_interactive:
        selected = [AITHERCORE_TIERS[default_idx]]
    else:
        print()
        print("  Available AitherCore models:")
        for i, tier in enumerate(AITHERCORE_TIERS):
            badge = fit_badge(tier, vram_gib, use_gpu, i == default_idx)
            print(f"    [{i + 1}] {tier['name']:<14s} — {tier['summary']}  [{badge}]")
        print("    [4] Browse other open models (Qwen / DeepSeek / llama.cpp)")
        print()
        raw = prompt(
            f"Pick model(s) (Enter={default_idx + 1}, e.g. 1,2 or all, or 4 for other models)",
            str(default_idx + 1),
        )
        if (raw or "").strip() == "4":
            from aither_cli.model_setup_flows_local import _model_flow_local
            _model_flow_local(config)
            return True
        idxs = parse_model_selection(raw, len(AITHERCORE_TIERS), default_idx)
        selected = [AITHERCORE_TIERS[i] for i in idxs]

    active_tier = selected[0]
    extra_tiers = selected[1:]

    print_info(f"Pulling public image {image} (GitHub Container Registry, zero login required)...")
    pull_r = subprocess.run([runtime, "pull", image], check=False)
    if pull_r.returncode != 0:
        print_error(f"Failed to pull {image} via {runtime} (exit {pull_r.returncode}).")
        return False

    for extra in extra_tiers:
        print_info(f"Caching additional selected model: {extra['name']} ({extra['summary']})...")
        if not _prestage_extra_model(runtime, image, extra["preset"]):
            print_warning(f"Could not pre-cache {extra['name']} right now; continuing with {active_tier['name']}.")

    subprocess.run([runtime, "rm", "-f", CONTAINER_NAME], capture_output=True, text=True, check=False)

    run_cmd = build_container_run_cmd(runtime, active_tier["preset"], use_gpu=use_gpu, port=port, ctx=ctx)
    print_info(
        f"Starting {active_tier['name']} on http://127.0.0.1:{port}/v1 "
        "(first boot downloads + SHA-256 checks weights into volume `aithercore-models`)..."
    )
    start_r = subprocess.run(run_cmd, capture_output=True, text=True, check=False)
    if start_r.returncode != 0:
        print_error((start_r.stderr or start_r.stdout or "Failed to start AitherCore container").strip())
        return False

    print_info("Waiting for /health (~1–3 min on first model download, ~2s on restarts)...")
    deadline = time.monotonic() + 420
    health = None
    while time.monotonic() < deadline:
        health = _probe_health(port)
        if health and health.get("ok"):
            break
        time.sleep(2)

    if not health or not health.get("ok"):
        print_error(f"AitherCore Local did not become healthy on :{port}. Check: {runtime} logs {CONTAINER_NAME}")
        return False

    print_info("Verifying live completion...")
    if not _smoke_test(port, active_tier["alias"]):
        print_warning("Health check passed, but completion smoke test timed out; saving config anyway.")

    base_url = f"http://127.0.0.1:{port}/v1"
    _persist_awsh_aithercore_config(config, base_url, active_tier, selected, ctx=ctx)
    names = ", ".join(t["name"] for t in selected)
    print_success(f"Ready! Active: {active_tier['name']} ({base_url}) | Selected: {names}")
    print_info("Start chatting with `awsh`, or switch models anytime with `awsh model`.")
    return True
