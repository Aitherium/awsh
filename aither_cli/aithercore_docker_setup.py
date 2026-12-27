"""Turnkey Aither Model Family browser & Docker/Podman auto-setup inside ``awsh``.

Presents the complete canonical Aitherium model lineup across all 5 families:
  - **AitherCore** (3B / 8B / 14B dense Hadamard — CPU & GPU)
  - **AitherBits** (4B-v3-Omni / 4B-v2 — CPU & GPU)
  - **AitherZeal-35B** (LB2 / 128E / v2.1 / Orchestrator / Engineer — NVIDIA CUDA MoE)
  - **AitherGale** (95B / 422B Mistral-5 MoE — workstation/cluster)
  - **AitherApex** (552B DeepSeek-V4.1 MoE — 64 GB+ RAM / unified workstations / cluster)

Supports pressing Enter for the hardware-sized recommended default, selecting one or
multiple runnable models (e.g. ``1,3,6`` or ``all``) to pre-stage in volume
``aithercore-models`` and register in ``awsh``, inspecting workstation/cluster models,
or jumping to browse other open models (Qwen / DeepSeek / llama.cpp).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request
from typing import Any, Dict, List, Optional

from agent.model_metadata import SMALL_MODEL_MINIMUM_CONTEXT_LENGTH

GHCR_IMAGE_CUDA = "ghcr.io/aitherium/aithercore:latest"
GHCR_IMAGE_CPU = "ghcr.io/aitherium/aithercore:cpu"
DEFAULT_PORT = 8000
DEFAULT_CTX = 131072
DEFAULT_KV_QUANT = "tq2"
DEFAULT_VOLUME = "aithercore-models"
CONTAINER_NAME = "aither-aithercore-local"

AITHERCORE_TIERS: list[dict[str, Any]] = [
    # ── AitherCore (Dense Hadamard — CPU or NVIDIA GPU) ─────────────────────
    {
        "family": "AitherCore (Dense — CPU or NVIDIA GPU)",
        "preset": "3b",
        "name": "AitherCore-3B",
        "alias": "aithercore-3b-mixed",
        "size_gib": 1.77,
        "min_vram_gib": 0.0,
        "requires_gpu": False,
        "summary": "1.8 GB  · Fast on CPU or any laptop GPU (~103 tok/s GPU)",
    },
    {
        "family": "AitherCore (Dense — CPU or NVIDIA GPU)",
        "preset": "8b",
        "name": "AitherCore-8B",
        "alias": "aithercore-8b-mixed",
        "size_gib": 3.98,
        "min_vram_gib": 6.0,
        "requires_gpu": False,
        "summary": "4.0 GB  · Everyday coding & chat (~46 tok/s on 8 GB GPU)",
    },
    {
        "family": "AitherCore (Dense — CPU or NVIDIA GPU)",
        "preset": "14b",
        "name": "AitherCore-14B",
        "alias": "aithercore-14b-mixed",
        "size_gib": 6.04,
        "min_vram_gib": 10.0,
        "requires_gpu": False,
        "summary": "6.0 GB  · Dense flagship (10 GB+ VRAM, ~31 tok/s)",
    },
    # ── AitherBits (4B Edge / Omni — CPU or NVIDIA GPU) ─────────────────────
    {
        "family": "AitherBits (4B Edge / Omni — CPU or NVIDIA GPU)",
        "preset": "aitherbits-4b-omni",
        "name": "AitherBits-4B-v3-Omni",
        "alias": "aitherbits-4b-v3-omni",
        "size_gib": 1.40,
        "min_vram_gib": 0.0,
        "requires_gpu": False,
        "summary": "1.4 GB  · Ultra-compact Hadamard Omni (CPU or GPU)",
    },
    {
        "family": "AitherBits (4B Edge / Omni — CPU or NVIDIA GPU)",
        "preset": "aitherbits-4b",
        "name": "AitherBits-4B-v2",
        "alias": "aitherbits-4b-v2",
        "size_gib": 2.39,
        "min_vram_gib": 0.0,
        "requires_gpu": False,
        "summary": "2.4 GB  · Qwen3.5-4B ternary PTQ1_0 (CPU or GPU)",
    },
    # ── AitherZeal-35B (Qwen4 35B-A3B MoE — NVIDIA CUDA) ────────────────────
    {
        "family": "AitherZeal-35B (Qwen4 MoE, 3B active — NVIDIA CUDA)",
        "preset": "aitherzeal-35b-lb2",
        "name": "AitherZeal-35B-LB2",
        "alias": "aitherzeal-35b-lb2",
        "size_gib": 5.21,
        "min_vram_gib": 8.0,
        "requires_gpu": True,
        "summary": "5.2 GB  · Sub-1-bit 35B MoE (8 GB+ VRAM)",
    },
    {
        "family": "AitherZeal-35B (Qwen4 MoE, 3B active — NVIDIA CUDA)",
        "preset": "aitherzeal-35b-128e",
        "name": "AitherZeal-35B-128E",
        "alias": "aitherzeal-35b-128e",
        "size_gib": 18.61,
        "min_vram_gib": 10.0,
        "requires_gpu": True,
        "summary": "18.6 GB · 128E MoTE (~5.5 GB VRAM via PLE, 12 GB+ GPU)",
    },
    {
        "family": "AitherZeal-35B (Qwen4 MoE, 3B active — NVIDIA CUDA)",
        "preset": "aitherzeal-35b",
        "name": "AitherZeal-35B-v2.1",
        "alias": "aitherzeal-35b-v2.1",
        "size_gib": 21.93,
        "min_vram_gib": 16.0,
        "requires_gpu": True,
        "summary": "21.9 GB · 256E flagship MoTE (~8.8 GB VRAM via PLE, 16 GB+ GPU)",
    },
    {
        "family": "AitherZeal-35B (Qwen4 MoE, 3B active — NVIDIA CUDA)",
        "preset": "aitherzeal-35b-orchestrator",
        "name": "AitherZeal-35B-Orchestrator",
        "alias": "aitherzeal-35b-orchestrator",
        "size_gib": 21.93,
        "min_vram_gib": 16.0,
        "requires_gpu": True,
        "summary": "21.9 GB · Orchestrator v2 MoTE (~8.8 GB VRAM via PLE)",
    },
    {
        "family": "AitherZeal-35B (Qwen4 MoE, 3B active — NVIDIA CUDA)",
        "preset": "aitherzeal-35b-engineer",
        "name": "AitherZeal-35B-Engineer",
        "alias": "aitherzeal-35b-engineer",
        "size_gib": 27.43,
        "min_vram_gib": 24.0,
        "requires_gpu": True,
        "summary": "27.4 GB · Mixed coding specialist (~14.3 GB VRAM body, 24 GB+ GPU)",
    },
]

WORKSTATION_MODELS: list[dict[str, str]] = [
    {
        "name": "AitherGale-95B / 422B",
        "summary": "28.9–125.7 GB · Mistral-5 MoE (32 GB+ GPU / 48–192 GB unified)",
        "repos": (
            "https://huggingface.co/Aitherium/AitherGale-95B-MixedV3-Hadamard\n"
            "  https://huggingface.co/Aitherium/AitherGale-95B-PTQ1_0\n"
            "  https://huggingface.co/Aitherium/AitherGale-422B-MixedV3-Hadamard"
        ),
        "note": "Mistral-5 / Nemochonk MoE weights; run on 32 GB+ GPUs or 192 GB unified workstations.",
    },
    {
        "name": "AitherApex-552B",
        "summary": "232.3–313.4 GB · DeepSeek-V4.1 MoE (64 GB+ RAM io_uring / unified workstations)",
        "repos": (
            "https://huggingface.co/Aitherium/AitherApex-552B-1214-MixedV3-Hadamard\n"
            "  https://huggingface.co/Aitherium/AitherApex-552B-1214-PTQ1_0-Full384"
        ),
        "note": "DeepSeek-V4.1-Flash-1214 552B MoE; build native `make cuda` / `arm64-cpu` in https://github.com/Aitherium/awzeal-core.",
    },
]

_PRESET_ALIASES: dict[str, str] = {
    "aithercore-3b": "3b",
    "aithercore-8b": "8b",
    "aithercore-14b": "14b",
    "bits": "aitherbits-4b-omni",
    "zeal": "aitherzeal-35b",
    "zeal-lb2": "aitherzeal-35b-lb2",
    "zeal-128e": "aitherzeal-35b-128e",
}


def detect_container_runtime() -> Optional[str]:
    """Return 'docker' or 'podman' if installed and responsive, else None."""
    for candidate in ("docker", "podman"):
        if not shutil.which(candidate):
            continue
        try:
            r = subprocess.run(
                [candidate, "info"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if r.returncode == 0:
                return candidate
        except Exception:
            continue
    return None


def detect_nvidia_vram_gib() -> float:
    """Return primary NVIDIA GPU VRAM in GiB, or 0.0 when no CUDA GPU is found."""
    if not shutil.which("nvidia-smi"):
        return 0.0
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r.returncode != 0:
            return 0.0
        first = (r.stdout or "").strip().splitlines()[0].strip()
        return round(float(first) / 1024.0, 2)
    except Exception:
        return 0.0


def recommended_tier_index(vram_gib: float) -> int:
    """Index into AITHERCORE_TIERS best suited for local VRAM."""
    if vram_gib >= 16.0:
        return 7  # AitherZeal-35B-v2.1
    if vram_gib >= 10.0:
        return 2  # AitherCore-14B
    if vram_gib >= 6.0:
        return 1  # AitherCore-8B
    return 0  # AitherCore-3B


def fit_badge(tier: dict[str, Any], vram_gib: float, use_gpu: bool, is_recommended: bool) -> str:
    if is_recommended:
        return "★ Recommended"
    if tier.get("requires_gpu") and not use_gpu:
        return "Requires NVIDIA GPU"
    if use_gpu and vram_gib >= float(tier["min_vram_gib"]):
        return "✓ Fits GPU"
    if not use_gpu and float(tier["min_vram_gib"]) == 0.0:
        return "✓ CPU ready"
    if not use_gpu:
        return "CPU (slower)"
    return f"Needs {int(tier['min_vram_gib'])} GB+ VRAM"


def parse_model_selection(raw: str, count: int, default_idx: int) -> list[int]:
    """Parse user browser selection: '' -> [default], 'all' -> all, '1,3' -> [0, 2]."""
    txt = (raw or "").strip().lower()
    if not txt:
        return [default_idx]
    if txt in ("all", "*"):
        return list(range(count))
    picked: list[int] = []
    for part in txt.replace(" ", ",").split(","):
        part = part.strip()
        if not part.isdigit():
            continue
        idx = int(part) - 1
        if 0 <= idx < count and idx not in picked:
            picked.append(idx)
    return picked or [default_idx]


def discover_mounted_cartridges() -> list[dict[str, Any]]:
    """Return installed FP16 LoRA cartridges registered in ~/.aither/aithercore-cartridges.json."""
    from pathlib import Path

    reg_path = Path.home() / ".aither" / "aithercore-cartridges.json"
    if not reg_path.is_file():
        return []
    try:
        reg = json.loads(reg_path.read_text(encoding="utf-8-sig"))
        mounted = reg.get("mounted") if isinstance(reg, dict) else {}
        out: list[dict[str, Any]] = []
        if isinstance(mounted, dict):
            for cid, entry in mounted.items():
                if not isinstance(entry, dict):
                    continue
                p = Path(str(entry.get("path") or ""))
                if p.is_file() and p.stat().st_size > 0:
                    out.append({"id": cid, "alias": entry.get("alias", f"aithercore/{cid}"), "path": str(p), "file": p.name})
        return out
    except Exception:
        return []


def build_container_run_cmd(
    runtime: str,
    preset: str,
    *,
    use_gpu: bool,
    port: int = DEFAULT_PORT,
    ctx: int = DEFAULT_CTX,
    kv_quant: str = DEFAULT_KV_QUANT,
    volume: str = DEFAULT_VOLUME,
    name: str = CONTAINER_NAME,
) -> list[str]:
    """Build the exact docker/podman run command for any runnable Aither model preset."""
    from pathlib import Path

    image = GHCR_IMAGE_CUDA if use_gpu else GHCR_IMAGE_CPU
    kv_arg = (kv_quant or DEFAULT_KV_QUANT).strip().lower() or DEFAULT_KV_QUANT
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
        "-e",
        f"KV_QUANT={kv_arg}",
    ]
    cartridges = discover_mounted_cartridges()
    if cartridges:
        cdir = str(Path(cartridges[0]["path"]).parent)
        specs = ",".join(f"{c['alias']}=/cartridges/{c['file']}" for c in cartridges)
        cmd.extend(["-v", f"{cdir}:/cartridges:ro", "-e", f"AITHER_LORA_CARTRIDGES={specs}"])
    if use_gpu:
        if runtime == "podman":
            cmd.extend(["--device", "nvidia.com/gpu=all"])
        else:
            cmd.extend(["--gpus", "all"])
    else:
        cmd.extend(["-e", "FORCE_CPU=1"])
    cmd.append(image)
    return cmd


def _probe_health(port: int, timeout: float = 3.0) -> Optional[dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/health", timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _is_health_ok(health: Optional[dict[str, Any]]) -> bool:
    if not health:
        return False
    return bool(health.get("ok")) or str(health.get("status", "")).lower() == "ok"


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
    active_tier: dict[str, Any],
    all_selected: list[dict[str, Any]],
    ctx: int = DEFAULT_CTX,
    kv_quant: str = DEFAULT_KV_QUANT,
) -> None:
    """Save active Aither model + any additional selected models into awsh config.yaml."""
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
        "kv_quant": (kv_quant or DEFAULT_KV_QUANT).strip().lower() or DEFAULT_KV_QUANT,
    }
    skills_cfg = config.get("skills")
    if not isinstance(skills_cfg, dict):
        skills_cfg = config["skills"] = {}
    skills_cfg.setdefault("index_mode", "lazy")
    save_config(config)


def setup_aithercore_docker(
    config: dict,
    *,
    non_interactive: bool = False,
    model_preset: Optional[str] = None,
    port: int = DEFAULT_PORT,
    ctx: int = DEFAULT_CTX,
    kv_quant: str = DEFAULT_KV_QUANT,
) -> bool:
    """Interactive model browser or headless auto-setup for the full Aither model lineup."""
    from aither_cli.setup import (
        print_error,
        print_header,
        print_info,
        print_success,
        print_warning,
        prompt,
    )

    print_header("Aither Local Models — Browse & Run Free on Your Machine")

    runtime = detect_container_runtime()
    if runtime is None:
        print_error("Docker or Podman is required for Aither Local Models, but neither is running.")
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
        req_parts = [_PRESET_ALIASES.get(p.strip(), p.strip()) for p in env_preset.split(",") if p.strip()]
        selected = [t for t in AITHERCORE_TIERS if t["preset"] in req_parts]
        if not selected:
            selected = [AITHERCORE_TIERS[default_idx]]
    elif non_interactive:
        selected = [AITHERCORE_TIERS[default_idx]]
    else:
        n_runnable = len(AITHERCORE_TIERS)
        ws_start = n_runnable + 1
        other_num = ws_start + len(WORKSTATION_MODELS)

        last_family = ""
        for i, tier in enumerate(AITHERCORE_TIERS):
            fam = tier["family"]
            if fam != last_family:
                print()
                print(f"  {fam}:")
                last_family = fam
            badge = fit_badge(tier, vram_gib, use_gpu, i == default_idx)
            print(f"    [{i + 1:>2d}] {tier['name']:<27s} — {tier['summary']}  [{badge}]")

        print()
        print("  Workstation / Cluster (HuggingFace weights + native awzeal-core):")
        for j, ws in enumerate(WORKSTATION_MODELS):
            print(f"    [{ws_start + j:>2d}] {ws['name']:<27s} — {ws['summary']}")

        print()
        print(f"    [{other_num:>2d}] Browse other open models (Qwen / DeepSeek / llama.cpp)")
        print()
        raw = prompt(
            f"Pick model(s) (Enter={default_idx + 1}, e.g. 1,3,6 or all, or {other_num} for other models)",
            str(default_idx + 1),
        )
        raw_clean = (raw or "").strip()
        if raw_clean == str(other_num):
            from aither_cli.model_setup_flows_local import _model_flow_local
            _model_flow_local(config)
            return True
        if raw_clean.isdigit() and ws_start <= int(raw_clean) < other_num:
            ws = WORKSTATION_MODELS[int(raw_clean) - ws_start]
            print()
            print_info(f"{ws['name']} — {ws['note']}")
            print(f"  {ws['repos']}")
            print_info("Re-run `awsh setup aithercore` anytime to launch a local container model.")
            return False
        idxs = parse_model_selection(raw_clean, n_runnable, default_idx)
        selected = [AITHERCORE_TIERS[i] for i in idxs]

    if any(t.get("requires_gpu") for t in selected) and not use_gpu:
        gpu_names = ", ".join(t["name"] for t in selected if t.get("requires_gpu"))
        print_error(f"{gpu_names} requires an NVIDIA GPU (CUDA). No CUDA GPU was detected.")
        print_info("Pick AitherCore-3B / 8B / 14B or AitherBits-4B for CPU execution.")
        return False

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

    subprocess.run(
        [runtime, "rm", "-f", CONTAINER_NAME],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )

    run_cmd = build_container_run_cmd(
        runtime,
        active_tier["preset"],
        use_gpu=use_gpu,
        port=port,
        ctx=ctx,
        kv_quant=kv_quant,
    )
    print_info(
        f"Starting {active_tier['name']} on http://127.0.0.1:{port}/v1 "
        f"(kv_quant={kv_quant}, ctx={ctx}; first boot downloads + SHA-256 checks weights into volume `aithercore-models`)..."
    )
    start_r = subprocess.run(
        run_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=120
    )
    if start_r.returncode != 0:
        print_error((start_r.stderr or start_r.stdout or "Failed to start Aither container").strip())
        return False

    print_info("Waiting for /health (~1–5 min on first model download, ~2–10s on restarts)...")
    deadline = time.monotonic() + 600
    health = None
    while time.monotonic() < deadline:
        health = _probe_health(port)
        if _is_health_ok(health):
            break
        time.sleep(2)

    if not _is_health_ok(health):
        print_error(f"Aither Local did not become healthy on :{port}. Check: {runtime} logs {CONTAINER_NAME}")
        return False

    print_info("Verifying live completion...")
    if not _smoke_test(port, active_tier["alias"]):
        print_warning("Health check passed, but completion smoke test timed out; saving config anyway.")

    base_url = f"http://127.0.0.1:{port}/v1"
    _persist_awsh_aithercore_config(config, base_url, active_tier, selected, ctx=ctx, kv_quant=kv_quant)
    names = ", ".join(t["name"] for t in selected)
    print_success(f"Ready! Active: {active_tier['name']} ({base_url}) | Selected: {names}")
    print_info("Start chatting with `awsh`, or switch models anytime with `awsh model`.")
    return True
