"""``aither model`` / ``Connect Aither`` → Local models: native ``awzeal``-first local AI setup.

Probes native ``awzeal`` FIRST (live ``http://127.0.0.1:10000/v1/health``, on-disk 5-family
Aither GGUFs in ``~/.local/share/awnix/models/``, installed ``awzeal-*.service`` units,
``libawzeal_*.so`` shared libraries, and ``awzeal-d`` / ``awzeal-serve`` / ``adk`` binaries).

Aither's 5-family quantized models (``PTQ1_0``, ``PTQ2_A32``, ``MoTE``, ``PLE`` Hadamard GGUFs)
run on native ``awzeal`` with ``aitherkvcache tq2`` — stock ``llama.cpp`` cannot run them and is
offered ONLY as an explicit secondary option for third-party GGUF models.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any

_POLL_S = 0.2
_PAUSE_WAIT_S = 15.0
_LOCAL_AWZEAL_URL = "http://127.0.0.1:10000/v1"
_LOCAL_AWZEAL_NAME = "Local awzeal-d (:10000)"
_THIRD_PARTY_OPTION = "More third-party GGUF models (llama.cpp)..."

_AITHER_FAMILY_NAMES = frozenset({"aitherbits", "aithercore", "aitherzeal", "aithergale", "aitherapex"})
_AITHER_ID_PREFIXES = (
    "aitherbits", "aither-bits",
    "aithercore", "aither-core",
    "aitherzeal", "aither-zeal",
    "aithergale", "aither-gale",
    "aitherapex", "aither-apex",
)


def local_models_available() -> bool:
    """Whether PM pins a llama.cpp engine for this machine at all. CPU is pinned on every target
    that has any build, so its absence means no backend can install; GPU detection waits for selection."""
    try:
        from aither_cli.local_runtime.binaries import unavailable_reason

        return unavailable_reason("cpu") is None
    except Exception:
        return False


def _is_aither_family_model(model_id: str = "", family: str = "") -> bool:
    """True for any Aither 5-family model (never offered under stock ``llama.cpp``)."""
    fam = str(family or "").strip().lower()
    if fam in _AITHER_FAMILY_NAMES:
        return True
    mid = str(model_id or "").strip().lower()
    if not mid:
        return False
    if mid.startswith(_AITHER_ID_PREFIXES):
        return True
    try:
        from aither_cli.aither_model_roster import find_roster_entry

        return find_roster_entry(mid) is not None
    except Exception:
        return False


def probe_local_awzeal_environment(*, api_url: str = _LOCAL_AWZEAL_URL) -> dict[str, Any]:
    """Detect native ``awzeal`` runtime, live ``:10000`` server, and on-disk Aither GGUFs."""
    from aither_cli.aither_model_roster import (
        _in_unisolated_home_test,
        probe_loopback_health,
        scan_local_aither_ggufs,
    )

    if _in_unisolated_home_test():
        return {
            "detected": False,
            "health": None,
            "on_disk_map": {},
            "extra_ggufs": [],
            "units": [],
            "native_libs": [],
            "binaries": [],
            "api_url": api_url,
        }

    health = probe_loopback_health(api_url, timeout=0.6, force=True)
    try:
        on_disk_map, extra_ggufs = scan_local_aither_ggufs()
    except Exception:
        on_disk_map, extra_ggufs = {}, []

    home = Path.home()
    units: list[str] = []
    unit_dir = home / ".config" / "systemd" / "user"
    if unit_dir.is_dir():
        try:
            units = sorted(p.name for p in unit_dir.glob("awzeal*.service") if p.is_file() or p.is_symlink())
        except OSError:
            units = []

    lib_candidates = (
        home / "awzeal-dyn" / "out-bonsai" / "libawzeal_qwen4_v2.so",
        home / "awzeal-dyn" / "out-v3" / "libawzeal_qwen4_v2.so",
        home / "awzeal-dyn" / "out-bonsai" / "libawzeal_bonsai.so",
        home / "dev" / "awzeal-core-swarm" / "build" / "libawzeal_bonsai.so",
        home / "dev" / "awzeal-core-swarm" / "build" / "libawzeal_cuda.so",
        Path("/opt/awzeal/out-bonsai/libawzeal_bonsai.so"),
        Path("/opt/awzeal/out-bonsai/libawzeal_qwen4_v2.so"),
        home / ".local" / "lib" / "libawzeal_bonsai.so",
        home / ".local" / "lib" / "libawzeal_qwen4_v2.so",
    )
    native_libs = [str(p) for p in lib_candidates if p.is_file()]

    serve_script_candidates = (
        Path("/opt/awzeal/awzeal_serve.py"),
        Path("/opt/awzeal/awzeal_qwen4_v2_serve.py"),
        home / "awzeal-dyn" / "awzeal_serve.py",
        home / "awzeal-dyn" / "awzeal_qwen4_v2_serve.py",
        home / ".aither" / "awzeal" / "awzeal_serve.py",
    )
    serve_scripts = [str(p) for p in serve_script_candidates if p.is_file()]

    # Only real awzeal runtime binaries count as an installed awzeal engine — having `adk` on PATH
    # alone (e.g. clean CPU-only Linux host) does NOT mean awzeal is available.
    binaries: list[str] = []
    for tool in ("awzeal-d", "awzeal-serve"):
        found = shutil.which(tool)
        if found:
            binaries.append(found)
    for local_bin_name in ("awzeal-d", "awzeal-serve"):
        local_bin_awzeal = home / ".local" / "bin" / local_bin_name
        if local_bin_awzeal.is_file() and str(local_bin_awzeal) not in binaries:
            binaries.append(str(local_bin_awzeal))

    adk_binary = shutil.which("adk")
    if not adk_binary:
        for candidate in (home / ".local" / "bin" / "adk", home / ".aither" / "bin" / "adk"):
            if candidate.is_file():
                adk_binary = str(candidate)
                break

    runtime_installed = bool(health or units or native_libs or binaries or serve_scripts)
    detected = bool(runtime_installed or on_disk_map)
    return {
        "detected": detected,
        "runtime_installed": runtime_installed,
        "health": health,
        "on_disk_map": on_disk_map,
        "extra_ggufs": extra_ggufs,
        "units": units,
        "native_libs": native_libs,
        "binaries": binaries,
        "serve_scripts": serve_scripts,
        "adk_binary": adk_binary,
        "api_url": api_url,
    }


def has_awzeal_runtime(awzeal_env: dict[str, Any] | None = None) -> bool:
    """True only when a runnable native ``awzeal`` engine (live server, systemd unit, shared lib,
    ``awzeal-d``/``awzeal-serve``, or ``awzeal_serve.py``) is actually available on this host."""
    env = awzeal_env if isinstance(awzeal_env, dict) else probe_local_awzeal_environment()
    if "runtime_installed" in env:
        return bool(env["runtime_installed"])
    return bool(env.get("detected"))


def awzeal_local_available() -> bool:
    """True when native ``awzeal`` / Aither local models are detected on this host."""
    try:
        return bool(probe_local_awzeal_environment().get("detected"))
    except Exception:
        return False


def _fmt_eta(seconds: int) -> str:
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


def _rate(bytes_per_sec: float) -> str:
    mb = bytes_per_sec / (1 << 20)
    return f"{mb / 1024:.1f} GB/s" if mb >= 1024 else f"{mb:.0f} MB/s" if mb >= 10 else f"{mb:.1f} MB/s"


def _progress_line(lm, view: dict) -> str:
    line = f"  {view.get('detail') or 'Starting'}"
    if view.get("phase") not in lm._DOWNLOAD_PHASES:
        return line  # bytes stay on the job after the transfer; later steps show no counter
    total = view.get("total_bytes")
    if total:
        line += f"  {view.get('percent', 0)}%  {lm._human_gb(view.get('done_bytes') or 0)} / {lm._human_gb(total)}"
    if view.get("bytes_per_sec"):
        line += f"  {_rate(view['bytes_per_sec'])}"
    if view.get("eta_seconds") is not None:
        line += f"  ~{_fmt_eta(view['eta_seconds'])} left"
    return line


def _follow_job(lm, job_id: str) -> str:
    """Render a job until it settles; returns its terminal status. Ctrl+C pauses a pausable
    phase (the downloader keeps finished bytes) and stops following anything else."""
    shown_phase, width = None, 0
    try:
        while True:
            with lm._JOBS_LOCK:
                view = lm._job_view(lm._JOBS[job_id])
            if view["status"] != "running":
                break
            if view["phase"] != shown_phase:
                if shown_phase is not None:
                    print()
                shown_phase, width = view["phase"], 0
            line = _progress_line(lm, view)
            print(f"\r{line}{' ' * max(0, width - len(line))}", end="", flush=True)
            width = len(line)
            time.sleep(_POLL_S)
    except KeyboardInterrupt:
        print()
        running = lm._RUNNING.get(job_id, {})
        with lm._JOBS_LOCK:
            pausable = lm._job_view(lm._JOBS[job_id])["can_pause"]
        if not pausable or running.get("pause") is None:
            print("  Stopped following. Setup continues only while this process runs.")
            return "interrupted"
        running["pause"].set()
        deadline = time.monotonic() + _PAUSE_WAIT_S
        while time.monotonic() < deadline and lm._JOBS[job_id]["status"] == "running":
            time.sleep(_POLL_S)
        print("  Paused. Run `aither model` → Local models again to resume; finished bytes are kept.")
        return "paused"
    if shown_phase is not None:
        print()
    if view["status"] == "error":
        print(f"  ✗ {view.get('error') or 'Setup failed'}")
    elif view["status"] == "done":
        print(f"  ✓ {view.get('detail')}")
    return view["status"]


def _start(lm, start) -> str | None:
    """Run a route handler that starts a job; its HTTP refusal becomes a printed line."""
    from fastapi import HTTPException

    try:
        result = start()
        if asyncio.iscoroutine(result):
            result = asyncio.run(result)
    except HTTPException as exc:
        print(f"  ✗ {exc.detail}")
        return None
    return result.get("job_id")


def _row_label(row: dict, active_id: str | None) -> str:
    label = f"{'★ ' if row.get('recommended') else '  '}{row['display_name']} ({row['size_label']}"
    label += ", downloaded)" if row.get("downloaded") else ")"
    label += f" — {row.get('fit_summary', '')}"
    if active_id and active_id in (row.get("downloaded_model_id"), row.get("model_id")):
        label += "  ← currently active"
    return label


def _recommended_aither_roster_id(*, vram_mb: int, ram_mb: int) -> str:
    """Hardware-appropriate recommended Aither 5-family model."""
    del ram_mb
    if vram_mb >= 6800:
        return "aitherzeal-35b-128e"
    return "aitherbits-4b-v3-omni"


def _persist_local_awzeal_default(config: dict | None, act) -> None:
    """Configure ``Local awzeal-d (:10000)`` as the active default provider in ``config.yaml``."""
    from aither_cli.config import load_config, save_config
    from aither_cli.providers import custom_provider_slug

    cfg = config if isinstance(config, dict) else (load_config() or {})
    if not cfg:
        try:
            loaded = load_config()
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass

    target_url = (getattr(act, "base_url", "") or _LOCAL_AWZEAL_URL).strip()
    target_norm = target_url.rstrip("/").lower()
    model_id = (getattr(act, "model_id", "") or "").strip()

    custom_list = cfg.get("custom_providers")
    if not isinstance(custom_list, list):
        custom_list = []
        cfg["custom_providers"] = custom_list

    matched_entry = None
    for entry in custom_list:
        if not isinstance(entry, dict):
            continue
        eurl = str(entry.get("base_url") or entry.get("url") or "").strip().rstrip("/").lower()
        if eurl == target_norm:
            matched_entry = entry
            break

    if matched_entry is None:
        matched_entry = {
            "name": _LOCAL_AWZEAL_NAME,
            "base_url": target_url,
            "api_key": "no-key-required",
            "model": model_id,
        }
        custom_list.insert(0, matched_entry)
    else:
        matched_entry["base_url"] = target_url
        if model_id:
            matched_entry["model"] = model_id
        if not matched_entry.get("api_key"):
            matched_entry["api_key"] = "no-key-required"

    provider_name = str(matched_entry.get("name") or _LOCAL_AWZEAL_NAME).strip()
    provider_slug = custom_provider_slug(provider_name)
    cfg["model"] = {
        "provider": provider_slug,
        "default": model_id,
        "base_url": target_url,
        "api_mode": "chat_completions",
    }
    try:
        save_config(cfg)
    except Exception:
        pass


def _format_awzeal_choice_label(
    entry,
    *,
    status: str,
    recommended: bool,
    live_ctx: int | None = None,
    live_kv: str | None = None,
    live_backend: str = "",
    live_vision: bool | None = None,
    live_audio: bool | None = None,
    actual_size_bytes: int | None = None,
    fit_text: str = "",
) -> str:
    from aither_cli.aither_model_roster import format_ctx_short, format_size_gib

    prefix = "★ " if recommended else "  "
    if status == "loaded":
        ctx_s = format_ctx_short(live_ctx or entry.context_length)
        kv_s = (live_kv or entry.kv_quant or "tq2").strip().lower()
        parts = ["loaded"]
        if ctx_s and kv_s:
            parts.append(f"{ctx_s} {kv_s}")
        elif ctx_s:
            parts.append(ctx_s)
        if live_backend:
            parts.append(live_backend)
        vis = entry.supports_vision if live_vision is None else live_vision
        aud = entry.supports_audio if live_audio is None else live_audio
        if aud and vis:
            parts.append("audio+vision")
        elif vis:
            parts.append("vision")
        elif aud:
            parts.append("audio")
        return f"{prefix}{entry.display_name}  [{' · '.join(parts)}]  ← currently active"

    if status == "on_disk":
        sz = format_size_gib(actual_size_bytes or entry.size_bytes)
        ctx_s = format_ctx_short(entry.context_length)
        kv_s = (entry.kv_quant or "tq2").strip().lower()
        parts = ["on disk"]
        if sz:
            parts.append(sz)
        if ctx_s and kv_s:
            parts.append(f"{ctx_s} {kv_s}")
        if entry.supports_audio and entry.supports_vision:
            parts.append("audio+vision")
        elif entry.supports_vision:
            parts.append("vision")
        return f"{prefix}{entry.display_name}  [{' · '.join(parts)}] — {entry.description}"

    sz = format_size_gib(entry.size_bytes)
    ctx_s = format_ctx_short(entry.context_length)
    kv_s = (entry.kv_quant or "tq2").strip().lower()
    parts = ["installable"]
    if sz:
        parts.append(sz)
    if ctx_s and kv_s:
        parts.append(f"{ctx_s} {kv_s}")
    if fit_text:
        parts.append(fit_text)
    return f"{prefix}{entry.display_name}  [{' · '.join(parts)}] — {entry.description}"


def _model_flow_local_awzeal(config, awzeal_env: dict[str, Any], current_model: str = "") -> None:
    """Native ``awzeal``-first local setup presenting Aither's 5-family roster first."""
    if not has_awzeal_runtime(awzeal_env):
        _model_flow_local_bonsai(config, awzeal_env, current_model=current_model)
        return
    del current_model
    from aither_cli.aither_model_roster import (
        AITHER_5_FAMILY_ROSTER,
        ensure_local_model_loaded,
        extract_health_ctx_and_kv,
        format_ctx_short,
        format_local_backend_badge,
        format_picker_backend_tag,
        format_size_gib,
        hardware_fit_label,
        install_local_aither_model,
        probe_host_memory_mb,
        resolve_loaded_canonical_id,
    )
    from aither_cli.main_provider_setup import _prompt_provider_choice
    from aither_cli.setup import prompt_yes_no

    vram_mb, ram_mb, gpu_name = probe_host_memory_mb()
    health = awzeal_env.get("health")
    on_disk_map: dict[str, Path] = dict(awzeal_env.get("on_disk_map") or {})
    api_url = str(awzeal_env.get("api_url") or _LOCAL_AWZEAL_URL)

    # Machine summary
    gpu_prefix = f"{gpu_name} · " if gpu_name else ""
    vram_str = f"{vram_mb / 1024:.1f} GiB GPU memory" if vram_mb > 0 else "CPU-only"
    ram_str = f"{ram_mb / 1024:.1f} GiB RAM" if ram_mb > 0 else "RAM unknown"
    print(f"  Machine:  {gpu_prefix}{vram_str} · {ram_str}")

    loaded_id = ""
    loaded_entry = None
    live_ctx = live_kv = None
    live_backend_badge = ""
    live_backend_tag = ""
    if isinstance(health, dict):
        loaded_id, loaded_entry = resolve_loaded_canonical_id(
            [str(health.get("model") or "")],
            health=health,
        )
        live_ctx, live_kv, _cap, _akv = extract_health_ctx_and_kv(health)
        live_backend_badge = format_local_backend_badge(health)
        live_backend_tag = format_picker_backend_tag(health)
        ctx_s = format_ctx_short(live_ctx or (loaded_entry.context_length if loaded_entry else None))
        live_parts = [p for p in (loaded_id or str(health.get("model") or ""), f"{ctx_s} ctx" if ctx_s else "", live_backend_badge) if p]
        print(f"  Engine:   awzeal (native · aitherkvcache {live_kv or 'tq2'}) — live on :10000: {' · '.join(live_parts)}")
    else:
        print("  Engine:   awzeal (native · aitherkvcache tq2)")
    print()

    rec_id = _recommended_aither_roster_id(vram_mb=vram_mb, ram_mb=ram_mb)
    items: list[dict[str, Any]] = []
    placed_ids: set[str] = set()
    incompatible_count = 0

    def _add_entry(entry, *, status: str, fit_text: str = "") -> None:
        placed_ids.add(entry.id)
        is_rec = entry.id == rec_id
        gguf_path = on_disk_map.get(entry.id)
        actual_size = None
        if gguf_path is not None:
            try:
                actual_size = gguf_path.stat().st_size
            except OSError:
                actual_size = entry.size_bytes
        label = _format_awzeal_choice_label(
            entry,
            status=status,
            recommended=is_rec,
            live_ctx=live_ctx if status == "loaded" else None,
            live_kv=live_kv if status == "loaded" else None,
            live_backend=live_backend_tag if status == "loaded" else "",
            live_vision=(bool(health.get("vision")) if (status == "loaded" and isinstance(health, dict) and "vision" in health) else None),
            live_audio=(bool(health.get("omni_mode") or health.get("audio")) if (status == "loaded" and isinstance(health, dict) and ("omni_mode" in health or "audio" in health or "mmproj" in health)) else None),
            actual_size_bytes=actual_size,
            fit_text=fit_text,
        )
        items.append({
            "kind": "aither",
            "status": status,
            "entry": entry,
            "model_id": loaded_id if status == "loaded" and loaded_id else entry.id,
            "label": label,
            "recommended": is_rec,
        })

    # 1. Currently loaded model on :10000
    if loaded_entry is not None:
        _add_entry(loaded_entry, status="loaded")
    elif loaded_id:
        ctx_s = format_ctx_short(live_ctx)
        parts = ["loaded"]
        if ctx_s:
            parts.append(f"{ctx_s} {live_kv or 'tq2'}")
        if live_backend_tag:
            parts.append(live_backend_tag)
        items.append({
            "kind": "aither",
            "status": "loaded",
            "entry": None,
            "model_id": loaded_id,
            "label": f"  {loaded_id}  [{' · '.join(parts)}]  ← currently active",
            "recommended": False,
        })

    # 2. Recommended model next (if not already loaded)
    rec_entry = next((e for e in AITHER_5_FAMILY_ROSTER if e.id == rec_id), None)
    if rec_entry is not None and rec_entry.id not in placed_ids:
        if rec_entry.id in on_disk_map:
            _add_entry(rec_entry, status="on_disk")
        else:
            _compat, fit_text = hardware_fit_label(rec_entry, vram_mb=vram_mb, ram_mb=ram_mb)
            _add_entry(rec_entry, status="installable", fit_text=fit_text)

    # 3. Remaining on-disk 5-family Aither models (skip deprecated pure-2-bit variants)
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.deprecated or entry.id in placed_ids or entry.id not in on_disk_map:
            continue
        _add_entry(entry, status="on_disk")

    # 4. Remaining compatible installable 5-family Aither models (skip deprecated variants)
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.deprecated or entry.id in placed_ids:
            continue
        compat, fit_text = hardware_fit_label(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        if not compat:
            incompatible_count += 1
            continue
        _add_entry(entry, status="installable", fit_text=fit_text)

    if incompatible_count:
        print(f"  {incompatible_count} larger Aither model(s) need more memory than this machine has.")

    labels = [item["label"] for item in items]
    third_party_idx: int | None = None
    if local_models_available():
        third_party_idx = len(labels)
        labels.append(_THIRD_PARTY_OPTION)
    leave_idx = len(labels)
    labels.append("Leave unchanged")

    default_idx = next((i for i, it in enumerate(items) if it["status"] == "loaded"), None)
    if default_idx is None:
        default_idx = next((i for i, it in enumerate(items) if it["recommended"]), 0)

    idx = _prompt_provider_choice(
        labels,
        default=default_idx,
        title="Select a local Aither model (★ recommended for this machine):",
    )
    if idx is None or idx == leave_idx:
        print("No change.")
        return

    if third_party_idx is not None and idx == third_party_idx:
        _model_flow_local_llamacpp(config, exclude_aither=True)
        return

    chosen = items[idx]
    entry = chosen["entry"]
    display_name = entry.display_name if entry is not None else chosen["model_id"]

    if chosen["status"] in {"loaded", "on_disk"}:
        act = ensure_local_model_loaded(
            chosen["model_id"],
            base_url=api_url,
            allow_pull=False,
        )
    else:
        size_s = format_size_gib(entry.size_bytes) if entry is not None else ""
        size_part = f" ({size_s})" if size_s else ""
        if not prompt_yes_no(f"  Download {display_name}{size_part} via Aither ADK / awzeal?", True):
            print("No change.")
            return
        act = install_local_aither_model(chosen["model_id"], base_url=api_url)

    if not act.ok:
        print(f"  ✗ {act.error_message or f'Could not activate {display_name} on awzeal.'}")
        return

    _persist_local_awzeal_default(config, act)
    print(f"  ✓ Default model set to: {display_name} (via {_LOCAL_AWZEAL_NAME})")
    if act.context_length:
        kv_part = f" (aitherkvcache {act.kv_quant})" if act.kv_quant else ""
        print(f"    Context: {act.context_length:,} tokens{kv_part}")
    if act.backend_badge:
        print(f"    Backend: {act.backend_badge}")
    if act.status_message and not act.already_loaded:
        print(f"    {act.status_message}")


def _model_flow_local_llamacpp(config, current_model: str = "", *, exclude_aither: bool = True) -> None:
    """Optional secondary flow for third-party GGUF models run via managed ``llama.cpp``.

    Strictly excludes Aither 5-family models (which require native ``awzeal``).
    """
    del config, current_model
    from aither_cli.main_provider_setup import _prompt_provider_choice
    from aither_cli.setup import prompt_yes_no
    from aither_cli.web_routers import local_models as lm

    hw = lm.local_models_hardware()
    status = lm.local_models_status()
    gpu = f"{hw['gpu_name']} · " if hw.get("gpu_name") else ""
    print(f"  Machine:  {gpu}{hw.get('vram_label')} {'unified' if hw.get('uma') else 'GPU'} memory · "
          f"{lm._human_gb(hw.get('ram_total_bytes') or 0)} RAM")
    if status["runtime_installed"]:
        print(f"  Engine:   llama.cpp {status['tag']} ({status['runtime_backend']})"
              + ("  (update available)" if status.get("update_available") else ""))
    else:
        print(f"  Engine:   not installed; llama.cpp {status['configured_tag']} installs with your first third-party model")
    print()

    rows = lm.local_models_catalog()["models"]
    if exclude_aither:
        rows = [
            r for r in rows
            if not _is_aither_family_model(str(r.get("id") or ""), str(r.get("family") or ""))
        ]
    choices = [r for r in rows if r.get("fits") and not r.get("needs_engine")]
    catalog_ids = {r.get("downloaded_model_id") for r in rows}
    staged = [
        m for m in status["models"]
        if m["id"] not in catalog_ids
        and (not exclude_aither or not _is_aither_family_model(str(m.get("id") or "")))
    ]
    active_id = status.get("active_model_id")
    labels = [_row_label(r, active_id) for r in choices]
    labels += [f"  {m['id']} — {m['size_label']} · on disk" + ("  ← currently active" if m["id"] == active_id else "")
               for m in staged]
    labels.append("Leave unchanged")
    skipped = len(rows) - len(choices)
    if skipped:
        print(f"  {skipped} catalog model(s) need more memory or a newer engine than this machine has.")
    default = next((i for i, r in enumerate(choices)
                    if active_id and active_id in (r.get("downloaded_model_id"), r.get("model_id"))),
                   next((i for i, r in enumerate(choices) if r.get("recommended")), 0))
    idx = _prompt_provider_choice(labels, default=default, title="Select a third-party local model (llama.cpp):")
    if idx is None or idx == len(labels) - 1:
        print("No change.")
        return

    if idx < len(choices):
        row = choices[idx]
        name, use_downloaded = row["display_name"], row.get("downloaded") and status["runtime_installed"]
        if not use_downloaded:
            need = [] if status["runtime_installed"] else [f"the llama.cpp engine ({status['configured_tag']})"]
            if not row.get("downloaded"):
                need.append(f"{name} ({row['size_label']})")
            if need and not prompt_yes_no(f"  Download {' and '.join(need)}?", True):
                print("No change.")
                return
            job_id = _start(lm, lambda: lm.local_models_quickstart(lm.QuickstartBody(model_id=row["id"])))
            if job_id is None or _follow_job(lm, job_id) != "done":
                return
            print(f"Default model set to: {name} (via Local models · llama.cpp)")
            return
        model_id = row["downloaded_model_id"]
    else:
        model_id = staged[idx - len(choices)]["id"]
        name = model_id

    if not status["runtime_installed"]:
        if not prompt_yes_no(f"  Download the llama.cpp engine ({status['configured_tag']})?", True):
            print("No change.")
            return
        job_id = _start(lm, lambda: lm.local_models_runtime_install(lm.RuntimeInstallBody()))
        if job_id is None or _follow_job(lm, job_id) != "done":
            return
    job_id = _start(lm, lambda: lm.local_models_activate(lm.ModelActivateBody(model_id=model_id)))
    if job_id is not None and _follow_job(lm, job_id) == "done":
        print(f"Default model set to: {name} (via Local models · llama.cpp)")


_BONSAI_LOCAL_CHOICES: tuple[tuple[str, str, str], ...] = (
    ("bonsai2-4b", "Bonsai-2 4B", "CPU-ready · recommended via adk bonsai-local · tool calling"),
    ("bonsai2-2b", "Bonsai-2 2B", "lightweight · faster on 4–8 GB RAM via adk bonsai-local"),
)


def _find_adk_binary(awzeal_env: dict[str, Any] | None = None) -> str | None:
    if isinstance(awzeal_env, dict) and awzeal_env.get("adk_binary"):
        return str(awzeal_env["adk_binary"])
    found = shutil.which("adk")
    if found:
        return found
    home = Path.home()
    for candidate in (home / ".local" / "bin" / "adk", home / ".aither" / "bin" / "adk"):
        if candidate.is_file():
            return str(candidate)
    return None


def _persist_local_bonsai_default(
    config: dict | None,
    *,
    base_url: str,
    model_id: str,
    provider_name: str = "Local Bonsai (adk bonsai-local)",
) -> None:
    """Persist ``adk bonsai-local`` endpoint and model to ``tui/config.yaml`` and ``~/.aither/config.json``."""
    from aither_cli.config import load_config, save_config
    from aither_cli.providers import custom_provider_slug

    cfg = config if isinstance(config, dict) else (load_config() or {})
    if not cfg:
        try:
            loaded = load_config()
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass

    target_url = base_url.strip() or "http://127.0.0.1:8090/v1"
    target_norm = target_url.rstrip("/").lower()
    clean_model = model_id.strip() or "bonsai2-4b"

    custom_list = cfg.get("custom_providers")
    if not isinstance(custom_list, list):
        custom_list = []
        cfg["custom_providers"] = custom_list

    matched = None
    for entry in custom_list:
        if not isinstance(entry, dict):
            continue
        eurl = str(entry.get("base_url") or entry.get("url") or "").strip().rstrip("/").lower()
        if eurl == target_norm:
            matched = entry
            break

    if matched is None:
        matched = {
            "name": provider_name,
            "base_url": target_url,
            "api_key": "no-key-required",
            "model": clean_model,
        }
        custom_list.insert(0, matched)
    else:
        matched["base_url"] = target_url
        matched["model"] = clean_model
        if not matched.get("api_key"):
            matched["api_key"] = "no-key-required"

    slug = custom_provider_slug(str(matched.get("name") or provider_name).strip())
    cfg["model"] = {
        "provider": slug,
        "default": clean_model,
        "base_url": target_url,
        "api_mode": "chat_completions",
    }
    try:
        save_config(cfg)
    except Exception:
        pass

    # Keep ~/.aither/config.json in sync so oneshot + gateway both resolve the local Bonsai server.
    try:
        import json

        cfg_json_path = Path.home() / ".aither" / "config.json"
        cfg_json_path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, Any] = {}
        if cfg_json_path.is_file():
            raw = json.loads(cfg_json_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                existing = raw
        existing["inference_url"] = target_url
        existing["local_inference_url"] = target_url
        existing["default_model"] = clean_model
        cfg_json_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _resolve_bonsai_local_endpoint(default_model: str) -> tuple[str, str]:
    """Read the live endpoint/model written by ``adk bonsai-local`` (or probe loopback)."""
    from aither_cli.aither_connect import (
        is_local_or_private_url,
        read_aither_config_json,
        refresh_loopback_model_if_mismatched,
    )

    cfg_json = read_aither_config_json()
    base_url = ""
    for key in ("inference_url", "local_inference_url"):
        val = str(cfg_json.get(key) or "").strip()
        if val and is_local_or_private_url(val):
            base_url = val
            break
    if not base_url:
        base_url = "http://127.0.0.1:8090/v1"
    saved_model = str(cfg_json.get("default_model") or default_model).strip() or default_model
    live_model = refresh_loopback_model_if_mismatched(base_url, saved_model, timeout=1.0)
    return base_url, live_model or saved_model


def _model_flow_local_bonsai(config, awzeal_env: dict[str, Any], current_model: str = "") -> None:
    """CPU-safe local setup when native ``awzeal`` is not installed on the machine.

    Recommends and wires ``bonsai2-4b`` via ``adk bonsai-local`` instead of downloading an
    unloadable ``AitherBits-4B-v3-Omni`` weight that requires ``awzeal``.
    """
    del current_model
    import subprocess
    from aither_cli.aither_model_roster import probe_host_memory_mb
    from aither_cli.main_provider_setup import _prompt_provider_choice
    from aither_cli.setup import prompt_yes_no

    vram_mb, ram_mb, gpu_name = probe_host_memory_mb()
    gpu_prefix = f"{gpu_name} · " if gpu_name else ""
    vram_str = f"{vram_mb / 1024:.1f} GiB GPU memory" if vram_mb > 0 else "CPU-only"
    ram_str = f"{ram_mb / 1024:.1f} GiB RAM" if ram_mb > 0 else "RAM unknown"
    print(f"  Machine:  {gpu_prefix}{vram_str} · {ram_str}")
    print("  Engine:   bonsai-local (native CPU/local via `adk bonsai-local` · no awzeal runtime installed)")
    print()

    labels: list[str] = []
    for idx_opt, (mid, display, desc) in enumerate(_BONSAI_LOCAL_CHOICES):
        prefix = "★ " if idx_opt == 0 else "  "
        labels.append(f"{prefix}{display} ({mid}) — {desc}")

    third_party_idx: int | None = None
    if local_models_available():
        third_party_idx = len(labels)
        labels.append(_THIRD_PARTY_OPTION)
    leave_idx = len(labels)
    labels.append("Leave unchanged")

    idx = _prompt_provider_choice(
        labels,
        default=0,
        title="Select a local CPU-ready model (★ recommended for this machine):",
    )
    if idx is None or idx == leave_idx:
        print("No change.")
        return
    if third_party_idx is not None and idx == third_party_idx:
        _model_flow_local_llamacpp(config, exclude_aither=True)
        return

    chosen_id, chosen_display, _ = _BONSAI_LOCAL_CHOICES[idx]
    adk_bin = _find_adk_binary(awzeal_env)
    if not adk_bin:
        print("  ✗ `adk` CLI was not found on PATH.")
        print(f"    Install awdk (`pip install awdk`) and run: adk bonsai-local --model {chosen_id} --backend cpu")
        return

    backend = "cpu" if vram_mb <= 0 else "auto"
    if not prompt_yes_no(f"  Download & start {chosen_display} ({chosen_id}) via `adk bonsai-local --backend {backend}`?", True):
        print("No change.")
        return

    cmd = [adk_bin, "bonsai-local", "--model", chosen_id, "--backend", backend]
    try:
        res = subprocess.run(cmd, check=False)
    except Exception as exc:
        print(f"  ✗ Failed to run `adk bonsai-local`: {exc}")
        return

    if getattr(res, "returncode", 1) != 0:
        print(f"  ✗ `adk bonsai-local` exited with status {getattr(res, 'returncode', 1)}.")
        print(f"    Retry manually with: adk bonsai-local --model {chosen_id} --backend {backend}")
        return

    base_url, live_model = _resolve_bonsai_local_endpoint(chosen_id)
    _persist_local_bonsai_default(config, base_url=base_url, model_id=live_model)
    print(f"  ✓ Default model set to: {chosen_display} ({live_model}) via adk bonsai-local ({base_url})")


def _model_flow_local(config, current_model=""):
    """Pick a local AI model sized for this machine and make it the default.

    Probes native ``awzeal`` FIRST and presents Aither's 5-family roster ONLY when a runnable
    ``awzeal`` engine is actually installed. On CPU-only / non-awzeal hosts, recommends and wires
    ``bonsai2-4b`` via ``adk bonsai-local`` instead of downloading an unloadable AitherBits weight.
    """
    awzeal_env = probe_local_awzeal_environment()
    if has_awzeal_runtime(awzeal_env):
        _model_flow_local_awzeal(config, awzeal_env, current_model=current_model)
        return

    # If llama.cpp is already explicitly installed AND the catalog contains ONLY non-Aither
    # third-party models (e.g. third-party-only llama.cpp test fixtures), go directly to it.
    try:
        from aither_cli.web_routers import local_models as lm

        status = lm.local_models_status()
        rows = lm.local_models_catalog().get("models") or []
        if (
            status.get("runtime_installed")
            and rows
            and all(not _is_aither_family_model(str(r.get("id") or ""), str(r.get("family") or "")) for r in rows)
        ):
            _model_flow_local_llamacpp(config, current_model=current_model, exclude_aither=True)
            return
    except Exception:
        pass

    _model_flow_local_bonsai(config, awzeal_env, current_model=current_model)
