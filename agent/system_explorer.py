"""Pre-work system exploration seeding via World Model (AitherWorldModel / awpredict) and Prospector.

Runs asynchronously at session start (same bounded, fail-open concurrency model as
``agent/environment_probe.py``) so the agent starts turn 1 already knowing:

1. **Host & OS topology** — exact distro from ``/etc/os-release`` (e.g. ``awnix`` inside
   WSL2 on Windows vs. bare-metal Linux vs. native Windows with WSL2 ``awnix``), GPU,
   mounted drives, and removable/USB/unmounted Windows volumes via bounded interop.
2. **Workspace semantic landmarks** — explored with ``awpredict.explorer.FsCartographer``
   (``HistogramEncoder`` + ``StructuredAdapter`` + ``MapMemory``, ``prospector`` policy)
   when available in-process or via system Python, with a deterministic zero-dependency
   Prospector 13-purpose landmark fallback so every machine gets a compact map.
3. **World Model state** — probes ``AitherWorldModel`` (:8197) + ``AitherMicroScheduler``
   (:8150), seeds the initial host/storage/workspace observation into ``/domain/observe``
   when authenticated, and caches the snapshot atomically under ``$AITHER_HOME/cache/``.

Remote terminal backends (docker, modal, ssh, etc.) are skipped so host facts never leak
into sandboxed sessions. Toggle via ``agent.system_exploration`` in ``config.yaml`` or
``AITHER_SYSTEM_EXPLORATION=0``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from aither_cli._subprocess_compat import windows_hide_flags
from aither_constants import get_aither_home, is_container, is_wsl

logger = logging.getLogger(__name__)

# Keep in sync with agent/prompt_builder.py:_REMOTE_TERMINAL_BACKENDS.
_REMOTE_BACKENDS = frozenset({
    "docker", "modal", "daytona", "ssh", "managed_modal", "vercel_sandbox",
})

_DEFAULT_BUDGET = 24
_DEFAULT_TTL_S = 300.0
_DEFAULT_MAX_CHARS = 1650
_WAIT_TIMEOUT = 4.5

# Canonical 13 Prospector purpose rules (mirrored from AitherOS lib/agents/packs/prospector/builder.py).
_PURPOSE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("auth", "login", "oauth", "identity", "rbac", "permission", "session", "sso"), "auth"),
    (("route", "endpoint", "controller", "handler", "api", "rest", "graphql"), "api"),
    (("test", "spec", "__tests__", "e2e", "fixture"), "test"),
    (("config", "settings", "conf", "env"), "config"),
    (("model", "schema", "migration", "database", "db", "sql", "orm", "entity", "repository"), "data"),
    (("component", "view", "page", "frontend", "template", "widget", "screen"), "ui"),
    (("doc", "docs", "guide", "manual"), "docs"),
    (("service", "worker", "job", "daemon", "consumer", "queue"), "service"),
    (("cli", "script", "bin", "tool", "command"), "tooling"),
    (("middleware", "interceptor", "guard", "filter"), "middleware"),
    (("util", "helper", "common", "shared", "core", "lib"), "core"),
    (("style", "css", "asset", "static", "theme"), "assets"),
    (("hook", "context", "provider", "store", "state", "reducer"), "state"),
)

_EXCLUDE_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build",
    ".next", ".nuxt", "target", "vendor", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".idea", ".vscode", "coverage", ".turbo", ".cache", "site-packages", ".tox",
    "out", "out-local", "out-unstamped", ".output", ".svelte-kit", "htmlcov",
    ".AITHEROS", ".AITHERIUM", ".RESEARCH", ".agent", ".claude", "$RECYCLE.BIN",
    "System Volume Information", "Windows", "Program Files", "Program Files (x86)",
})

_CACHE_LOCK = threading.Lock()
_CACHED_SEEDS: dict[str, tuple[float, dict[str, Any]]] = {}
_WORKERS: dict[str, tuple[threading.Event, threading.Thread]] = {}
_GEN = 0
_WAIT_ALREADY_TIMED_OUT = False


def _plugin_backend_is_remote(backend: str) -> bool:
    if not backend or backend in _REMOTE_BACKENDS or backend == "local":
        return False
    try:
        from agent.terminal_env_registry import provider_flag
        return bool(provider_flag(backend, "is_remote", False))
    except Exception:
        return False


def _resolve_terminal_backend() -> str:
    try:
        from terminal_backends.terminal_scope import terminal_env
        return (terminal_env("TERMINAL_ENV") or "local").strip().lower()
    except Exception:
        return (os.environ.get("TERMINAL_ENV") or "local").strip().lower()


def _is_enabled() -> bool:
    raw = (os.environ.get("AITHER_SYSTEM_EXPLORATION") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    return True


def _decode_process_bytes(raw: bytes) -> str:
    """Decode subprocess bytes cleanly, handling Windows UTF-16LE output (e.g. ``wsl.exe``)."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or (len(raw) >= 2 and b"\x00" in raw[:64]):
        try:
            text = raw.decode("utf-16-le" if not raw.startswith(b"\xfe\xff") else "utf-16-be", errors="replace")
            return text.lstrip("\ufeff").replace("\x00", "").replace("\r", "").strip()
        except Exception:
            pass
    return raw.decode("utf-8", "replace").lstrip("\ufeff").replace("\x00", "").replace("\r", "").strip()


def _run_bounded(cmd: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
    """Run a short subprocess with temp-file capture (pipe-safe on Windows/WSL)."""
    try:
        with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
            try:
                proc = subprocess.run(
                    cmd,
                    stdout=out_f,
                    stderr=err_f,
                    stdin=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                    creationflags=windows_hide_flags(),
                )
            except subprocess.TimeoutExpired:
                return -1, "", "timeout"
            out_f.seek(0)
            err_f.seek(0)
            stdout = _decode_process_bytes(out_f.read())
            stderr = _decode_process_bytes(err_f.read())
            return proc.returncode, stdout, stderr
    except FileNotFoundError:
        return -1, "", "not found"
    except OSError as exc:
        return -1, "", f"oserror: {exc}"


def _read_os_release(path: str = "/etc/os-release") -> dict[str, str]:
    info: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return info
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        info[k.strip()] = v.strip().strip('"').strip("'")
    return info


def _parse_wsl_drvfs_mounts(mounts_path: str = "/proc/mounts") -> list[dict[str, str]]:
    """Return Windows host drives mounted via 9p/drvfs inside WSL2."""
    mounts: list[dict[str, str]] = []
    seen_letters: set[str] = set()
    mnt_symlink_target = ""
    try:
        if os.path.islink("/mnt"):
            mnt_symlink_target = os.readlink("/mnt")
    except OSError:
        pass
    try:
        text = Path(mounts_path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return mounts
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        src, target, fstype, opts = parts[0], parts[1], parts[2], parts[3]
        if fstype not in ("9p", "drvfs"):
            continue
        if "drvfs" not in opts and fstype != "drvfs":
            continue
        m = re.match(r"^([A-Za-z]):", src)
        if not m:
            continue
        letter = m.group(1).upper()
        if letter in seen_letters:
            continue
        seen_letters.add(letter)
        entry: dict[str, str] = {"letter": letter, "mount": target}
        if target.startswith("/var/mnt/") and mnt_symlink_target in ("var/mnt", "/var/mnt"):
            entry["alias"] = f"/mnt/{letter.lower()}"
        mounts.append(entry)
    mounts.sort(key=lambda d: d["letter"])
    return mounts


def _find_windows_exe(name: str, win_rel_candidates: tuple[str, ...]) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    sys_root = (os.environ.get("SystemRoot") or "").strip().rstrip("\\/")
    for rel in win_rel_candidates:
        if sys_root and rel.lower().startswith("windows/"):
            cand_sr = os.path.join(sys_root, rel[len("windows/"):])
            if os.path.isfile(cand_sr):
                return cand_sr
        for prefix in ("/mnt/c", "/var/mnt/c", "C:"):
            cand = f"{prefix}/{rel}"
            if os.path.isfile(cand):
                return cand
    return None


def _probe_windows_volumes() -> list[dict[str, Any]]:
    """Query Windows volumes joined with Get-Disk/Get-Partition (catches USB flash drives reporting Fixed)."""
    ps = _find_windows_exe(
        "powershell.exe",
        ("Windows/System32/WindowsPowerShell/v1.0/powershell.exe",),
    )
    if not ps:
        return []
    script = (
        "$dm=@{}; Get-Disk | ForEach-Object { $dm[$_.Number]=$_ }; "
        "$pm=@{}; Get-Partition | Where-Object { $_.DriveLetter } | "
        "ForEach-Object { $pm[[string]$_.DriveLetter]=$dm[$_.DiskNumber] }; "
        "Get-Volume | Where-Object { $_.DriveLetter } | ForEach-Object { "
        "$d=$pm[[string]$_.DriveLetter]; "
        "[pscustomobject]@{"
        "DriveLetter=[string]$_.DriveLetter;"
        "FileSystemLabel=[string]$_.FileSystemLabel;"
        "FileSystem=[string]$_.FileSystem;"
        "DriveType=[string]$_.DriveType;"
        "BusType=if($d){[string]$d.BusType}else{''};"
        "Model=if($d){[string]$d.FriendlyName}else{''};"
        "PartitionStyle=if($d){[string]$d.PartitionStyle}else{''};"
        "SizeGB=[math]::Round($_.Size/1GB,1);"
        "FreeGB=[math]::Round($_.SizeRemaining/1GB,1)}"
        " } | ConvertTo-Json -Compress"
    )
    rc, out, _ = _run_bounded([ps, "-NoProfile", "-NonInteractive", "-Command", script], timeout=4.0)
    if rc != 0 or not out:
        return []
    try:
        raw = json.loads(out)
    except json.JSONDecodeError:
        return []
    rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    volumes: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        letter = str(row.get("DriveLetter") or "").strip().upper()
        if not letter:
            continue
        volumes.append({
            "letter": letter,
            "label": str(row.get("FileSystemLabel") or "").strip(),
            "fs": str(row.get("FileSystem") or "").strip(),
            "drive_type": str(row.get("DriveType") or "").strip(),
            "bus_type": str(row.get("BusType") or "").strip(),
            "model": str(row.get("Model") or "").strip(),
            "partition_style": str(row.get("PartitionStyle") or "").strip(),
            "size_gb": row.get("SizeGB", 0),
            "free_gb": row.get("FreeGB", 0),
        })
    volumes.sort(key=lambda v: v["letter"])
    return volumes


def _parse_wsl_list_verbose(text: str) -> list[dict[str, Any]]:
    """Parse ``wsl.exe -l -v`` output into structured distro entries."""
    cleaned = text.lstrip("\ufeff").replace("\x00", "").replace("\r", "")
    rows: list[dict[str, Any]] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("NAME") and "STATE" in upper and "VERSION" in upper:
            continue
        is_default = line.startswith("*")
        if is_default:
            line = line[1:].strip()
        m = re.match(r"^(.+?)\s{2,}(\S+)\s+(\d+)\s*$", line)
        if m:
            rows.append({
                "name": m.group(1).strip(),
                "state": m.group(2).strip(),
                "version": int(m.group(3)),
                "default": is_default,
            })
        else:
            parts = line.split()
            if len(parts) >= 3 and parts[-1].isdigit():
                rows.append({
                    "name": " ".join(parts[:-2]).strip(),
                    "state": parts[-2].strip(),
                    "version": int(parts[-1]),
                    "default": is_default,
                })
            elif parts:
                rows.append({
                    "name": line,
                    "state": "",
                    "version": None,
                    "default": is_default,
                })
    return rows


def _probe_wsl_distros_detailed() -> list[dict[str, Any]]:
    """Query WSL2 distros with default/state/version metadata via ``wsl.exe -l -v``."""
    wsl_exe = _find_windows_exe("wsl.exe", ("Windows/System32/wsl.exe",))
    if not wsl_exe:
        return []
    rc, out, _ = _run_bounded([wsl_exe, "-l", "-v"], timeout=1.5)
    if rc == 0 and out:
        parsed = _parse_wsl_list_verbose(out)
        if parsed:
            return parsed
    rc, out, _ = _run_bounded([wsl_exe, "-l", "-q"], timeout=1.5)
    if rc != 0 or not out:
        return []
    cleaned = out.lstrip("\ufeff").replace("\x00", "").replace("\r", "")
    return [
        {"name": line.strip(), "state": "", "version": None, "default": False}
        for line in cleaned.splitlines()
        if line.strip()
    ]


def _probe_wsl_distros() -> list[str]:
    return [d["name"] for d in _probe_wsl_distros_detailed() if d.get("name")]


_DEFAULT_PROBE_WSL_DISTROS = _probe_wsl_distros


def _probe_linux_block_devices() -> list[dict[str, Any]]:
    if not shutil.which("lsblk"):
        return []
    rc, out, _ = _run_bounded(
        ["lsblk", "-J", "-o", "NAME,SIZE,FSTYPE,MOUNTPOINT,RM,TRAN,LABEL"],
        timeout=1.5,
    )
    if rc != 0 or not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    out_devs: list[dict[str, Any]] = []

    def _walk(nodes: list[dict[str, Any]], parent_tran: str = "", parent_rm: bool = False) -> None:
        for n in nodes:
            if not isinstance(n, dict):
                continue
            tran = str(n.get("tran") or parent_tran or "").strip().lower()
            rm = bool(n.get("rm")) or parent_rm
            mp = str(n.get("mountpoint") or "").strip()
            fs = str(n.get("fstype") or "").strip()
            if rm or tran == "usb" or (mp and not mp.startswith(("/boot", "/snap", "[SWAP]"))):
                out_devs.append({
                    "name": str(n.get("name") or ""),
                    "size": str(n.get("size") or ""),
                    "fs": fs,
                    "mount": mp,
                    "removable": rm or tran == "usb",
                    "transport": tran,
                    "label": str(n.get("label") or ""),
                })
            children = n.get("children")
            if isinstance(children, list):
                _walk(children, tran, rm)

    _walk(data.get("blockdevices") or [])
    return out_devs[:12]


def _probe_macos_volumes() -> list[str]:
    vol_dir = Path("/Volumes")
    if not vol_dir.is_dir():
        return []
    try:
        return sorted(p.name for p in vol_dir.iterdir() if not p.name.startswith("."))[:12]
    except OSError:
        return []


def _probe_gpu() -> list[str]:
    smi = shutil.which("nvidia-smi")
    if smi:
        rc, out, _ = _run_bounded(
            [smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            timeout=1.2,
        )
        if rc == 0 and out:
            return [line.strip() for line in out.splitlines() if line.strip()][:4]
    if os.path.exists("/dev/nvidia0"):
        return ["NVIDIA GPU (/dev/nvidia0)"]
    return []


def format_host_os_line() -> str:
    """Concise, accurate single-line host OS descriptor for ``_local_host_hints()``."""
    wsl = is_wsl()
    os_rel = _read_os_release() if sys.platform != "win32" else {}
    distro = (os.environ.get("WSL_DISTRO_NAME") or os_rel.get("NAME") or "").strip()
    pretty = (os_rel.get("PRETTY_NAME") or "").strip()

    if wsl:
        if distro and pretty and distro.lower() in pretty.lower():
            return f"WSL2 on Windows — distro: {pretty} (WSL_DISTRO_NAME={distro})"
        if distro:
            return f"WSL2 on Windows — distro: {distro}"
        if pretty:
            return f"WSL2 on Windows — {pretty}"
        return "WSL (Windows Subsystem for Linux)"

    if sys.platform == "win32":
        try:
            ver = "11" if sys.getwindowsversion().build >= 22000 else "10"  # type: ignore[attr-defined]
        except Exception:
            ver = platform.release()
        return f"Windows ({ver})"

    if sys.platform == "darwin":
        return f"macOS ({platform.mac_ver()[0] or platform.release()})"

    base = pretty or f"{platform.system()} ({platform.release()})"
    if is_container():
        return f"{base} [container]"
    return base


def probe_host_topology() -> dict[str, Any]:
    """Discover OS/distro, WSL2↔Windows bridge, storage volumes, and GPU."""
    wsl = is_wsl()
    container = is_container()
    os_rel = _read_os_release() if sys.platform != "win32" else {}
    wsl_distro = (os.environ.get("WSL_DISTRO_NAME") or "").strip()
    distro_name = wsl_distro or os_rel.get("NAME") or platform.system()
    pretty_name = os_rel.get("PRETTY_NAME") or format_host_os_line()

    drvfs_mounts = _parse_wsl_drvfs_mounts() if wsl else []
    win_volumes: list[dict[str, Any]] = []
    wsl_distros: list[str] = []
    wsl_distro_details: list[dict[str, Any]] = []
    linux_devices: list[dict[str, Any]] = []
    macos_volumes: list[str] = []

    gpus: list[str] = []
    if wsl or sys.platform == "win32":
        from concurrent.futures import ThreadPoolExecutor

        use_detailed_wsl = _probe_wsl_distros is _DEFAULT_PROBE_WSL_DISTROS
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="sys-topo") as pool:
            fut_vols = pool.submit(_probe_windows_volumes)
            fut_wsl = pool.submit(_probe_wsl_distros_detailed if use_detailed_wsl else _probe_wsl_distros)
            fut_gpu = pool.submit(_probe_gpu)
            win_volumes = fut_vols.result()
            if use_detailed_wsl:
                wsl_distro_details = fut_wsl.result()
                wsl_distros = [d["name"] for d in wsl_distro_details if d.get("name")]
            else:
                wsl_distros = fut_wsl.result()
                wsl_distro_details = [
                    {"name": name, "state": "", "version": None, "default": False}
                    for name in wsl_distros
                ]
            gpus = fut_gpu.result()
    elif sys.platform == "darwin":
        macos_volumes = _probe_macos_volumes()
        gpus = _probe_gpu()
    else:
        linux_devices = _probe_linux_block_devices()
        gpus = _probe_gpu()

    mounted_by_letter = {m["letter"]: m.get("alias") or m["mount"] for m in drvfs_mounts}
    for vol in win_volumes:
        letter = vol["letter"]
        bus_u = str(vol.get("bus_type") or "").upper()
        dtype_l = str(vol.get("drive_type") or "").lower()
        vol["is_usb"] = bus_u == "USB"
        vol["is_removable"] = bus_u == "USB" or dtype_l == "removable"
        if wsl:
            vol["wsl_mount"] = mounted_by_letter.get(letter, "")
            vol["mounted_in_wsl"] = bool(vol["wsl_mount"])

    wsl_default_distro = next(
        (d["name"] for d in wsl_distro_details if d.get("default")),
        next(
            (d["name"] for d in wsl_distro_details if str(d.get("state") or "").lower() == "running"),
            wsl_distros[0] if wsl_distros else "",
        ),
    )

    return {
        "hostname": socket.gethostname(),
        "platform": sys.platform,
        "arch": platform.machine(),
        "is_wsl": wsl,
        "is_container": container,
        "distro": distro_name,
        "pretty_os": pretty_name,
        "host_line": format_host_os_line(),
        "wsl_distro": wsl_distro,
        "wsl_distros": wsl_distros,
        "wsl_distro_details": wsl_distro_details,
        "wsl_default_distro": wsl_default_distro,
        "drvfs_mounts": drvfs_mounts,
        "windows_volumes": win_volumes,
        "linux_devices": linux_devices,
        "macos_volumes": macos_volumes,
        "gpus": gpus,
    }


def _purpose_for_dir(rel: str, filenames: list[str]) -> str:
    hay = (rel + " " + " ".join(filenames[:30])).lower()
    toks = set(re.split(r"[^a-z0-9_]+", hay))
    for keywords, purpose in _PURPOSE_RULES:
        if any(k in toks or k in hay for k in keywords):
            return purpose
    return "core"


def _goal_terms(goal: str) -> list[str]:
    stop = {"the", "and", "for", "with", "from", "where", "what", "which", "this", "that", "into"}
    toks = [t for t in re.split(r"[^a-z0-9]+", (goal or "").lower()) if len(t) >= 3 and t not in stop]
    return list(dict.fromkeys(toks))


def _is_huge_filesystem_root(root_abs: str) -> bool:
    norm = root_abs.replace("\\", "/").rstrip("/")
    if norm in ("", "/", "/mnt", "/var/mnt", "/Volumes"):
        return True
    if re.fullmatch(r"[A-Za-z]:", norm):
        return True
    if re.fullmatch(r"(/var)?/mnt/[a-zA-Z]", norm):
        return True
    return False


def _awpredict_explore_inproc(root_abs: str, budget: int, goal: str = "") -> Optional[dict[str, Any]]:
    """Run real awpredict.explorer.FsCartographer + HistogramEncoder + MapMemory in-process."""
    extra_paths = [
        os.environ.get("AITHER_AWPREDICT_PATH", "").strip(),
    ]
    aitheros_root = os.environ.get("AITHEROS_ROOT", "").strip()
    if aitheros_root:
        extra_paths.append(os.path.join(aitheros_root, "packages", "awpredict"))
    for cand in extra_paths:
        if cand and os.path.isdir(os.path.join(cand, "awpredict")) and cand not in sys.path:
            sys.path.append(cand)

    try:
        import numpy as np
        from awpredict.adapters.obs_adapter import StructuredAdapter
        from awpredict.explorer import FsCartographer, HistogramEncoder, observe_dir
        from awpredict.memory import MapMemory
    except Exception:
        return None

    terms = _goal_terms(goal)
    purposes = [p for _, p in _PURPOSE_RULES]
    info_cache: dict[str, dict[str, Any]] = {}

    def _read(path: str) -> dict[str, Any]:
        if path in info_cache:
            return info_cache[path]
        rel = os.path.relpath(path, root_abs).replace("\\", "/")
        files: list[str] = []
        try:
            with os.scandir(path) as it:
                for i, e in enumerate(it):
                    if i >= 120:
                        break
                    try:
                        if e.is_file():
                            files.append(e.name)
                    except OSError:
                        continue
        except OSError:
            pass
        purpose = _purpose_for_dir(rel, files)
        rel_l = rel.lower()
        file_l = " ".join(files[:40]).lower()
        hits = [t for t in terms if t in rel_l or t in file_l]
        relevance = min(1.0, len(hits) / max(1, len(terms))) if terms else 0.0
        rec = {"rel": rel, "purpose": purpose, "relevance": round(relevance, 3), "n_files": len(files)}
        info_cache[path] = rec
        return rec

    def _cond(path: str) -> list[float]:
        rec = _read(path)
        vec = [0.0] * 16
        p = rec["purpose"] if rec["purpose"] in purposes else "core"
        if p in purposes:
            vec[purposes.index(p)] = 1.0
        vec[14] = float(rec["relevance"]) if terms else 0.5
        return vec

    try:
        adapter = StructuredAdapter()
        enc = HistogramEncoder()
        # Fast calibration on root + immediate children (avoids expensive BFS on large trees).
        sample_dirs = [root_abs]
        try:
            with os.scandir(root_abs) as it:
                for e in sorted(it, key=lambda x: x.name):
                    if len(sample_dirs) >= 16:
                        break
                    if e.is_dir() and e.name not in _EXCLUDE_DIRS:
                        sample_dirs.append(e.path)
        except OSError:
            pass
        vecs = [
            z for z in (enc.encode(adapter.token_grid(observe_dir(d, max_entries=120))) for d in sample_dirs)
            if z is not None
        ]
        dists = [
            float(((vecs[i] - vecs[j]) ** 2).sum())
            for i in range(len(vecs))
            for j in range(i + 1, len(vecs))
        ]
        radius = float(np.percentile(dists, 20)) if dists else 0.05
        mem = MapMemory(match_radius=max(radius, 1e-4), ema=0.15)
        weights = (1.0, 24.0, 0.5) if terms else (1.0, 4.0, 0.5)
        carto = FsCartographer(enc, adapter, mem, cond_fn=_cond, prospect_weights=weights)
        res = carto.explore(root_abs, budget=budget, policy="prospector")
    except Exception as exc:
        logger.debug("in-process awpredict FsCartographer failed: %s", exc)
        return None

    by_purpose: dict[str, list[str]] = {}
    landmarks_out: list[dict[str, Any]] = []
    for path, lm_idx, _nov in res.get("visited") or []:
        rec = _read(path)
        rel = rec["rel"]
        by_purpose.setdefault(rec["purpose"], []).append(rel)
        landmarks_out.append({
            "dir": rel,
            "purpose": rec["purpose"],
            "landmark": int(lm_idx),
            "relevance": rec["relevance"],
            "files": rec["n_files"],
        })

    if terms:
        landmarks_out.sort(key=lambda x: (-x["relevance"], x["dir"]))
    return {
        "ok": True,
        "root": root_abs,
        "engine": "awpredict.FsCartographer[prospector]+HistogramEncoder",
        "n_visited": int(res.get("n_visited") or len(landmarks_out)),
        "n_landmarks": int(res.get("n_landmarks") or 0),
        "by_purpose": {k: len(v) for k, v in sorted(by_purpose.items(), key=lambda kv: -len(kv[1]))},
        "top_landmarks": landmarks_out[:8],
    }


def _awpredict_explore_subprocess(root_abs: str, budget: int, goal: str = "") -> Optional[dict[str, Any]]:
    """Bridge to system python3.11 when awsh's uv venv lacks numpy/awpredict."""
    py_bin = shutil.which("python3.11") or shutil.which("python3")
    if not py_bin:
        return None
    try:
        if os.path.realpath(py_bin) == os.path.realpath(sys.executable):
            return None
    except OSError:
        pass
    helper = (
        "import json, os, sys\n"
        "root, budget, goal = sys.argv[1], int(sys.argv[2]), sys.argv[3]\n"
        "for p in (os.environ.get('AITHER_AWPREDICT_PATH',''), "
        "(os.path.join(os.environ['AITHEROS_ROOT'], 'packages', 'awpredict') if os.environ.get('AITHEROS_ROOT') else '')):\n"
        "    if p and os.path.isdir(os.path.join(p, 'awpredict')) and p not in sys.path: sys.path.append(p)\n"
        "import numpy as np\n"
        "from awpredict.adapters.obs_adapter import StructuredAdapter\n"
        "from awpredict.explorer import FsCartographer, HistogramEncoder, observe_dir\n"
        "from awpredict.memory import MapMemory\n"
        "RULES = [('auth',('auth','login','oauth','identity','session')),('api',('route','endpoint','api','handler')),"
        "('test',('test','spec','e2e')),('config',('config','settings','conf','env')),"
        "('data',('model','schema','database','db','sql')),('ui',('component','view','page','frontend','ui','tui')),"
        "('docs',('doc','docs','guide')),('service',('service','worker','daemon','queue')),"
        "('tooling',('cli','script','bin','tool')),('core',('util','common','shared','core','lib'))]\n"
        "terms = [t for t in goal.lower().split() if len(t) >= 3]\n"
        "cache = {}\n"
        "def rd(p):\n"
        "    if p in cache: return cache[p]\n"
        "    rel = os.path.relpath(p, root).replace('\\\\','/')\n"
        "    files = []\n"
        "    try:\n"
        "        with os.scandir(p) as it:\n"
        "            for i, e in enumerate(it):\n"
        "                if i >= 100: break\n"
        "                if e.is_file(): files.append(e.name)\n"
        "    except OSError: pass\n"
        "    hay = (rel + ' ' + ' '.join(files[:25])).lower()\n"
        "    purp = next((n for n, kws in RULES if any(k in hay for k in kws)), 'core')\n"
        "    relv = min(1.0, sum(1 for t in terms if t in hay)/max(1,len(terms))) if terms else 0.0\n"
        "    cache[p] = {'rel': rel, 'purpose': purp, 'relevance': round(relv, 3), 'files': len(files)}\n"
        "    return cache[p]\n"
        "names = [n for n, _ in RULES]\n"
        "def cond(p):\n"
        "    r = rd(p); v = [0.0]*16\n"
        "    v[names.index(r['purpose']) if r['purpose'] in names else len(names)-1] = 1.0\n"
        "    v[14] = r['relevance'] if terms else 0.5\n"
        "    return v\n"
        "ad, enc = StructuredAdapter(), HistogramEncoder()\n"
        "mem = MapMemory(match_radius=0.05, ema=0.15)\n"
        "carto = FsCartographer(enc, ad, mem, cond_fn=cond, prospect_weights=(1.0, 24.0 if terms else 4.0, 0.5))\n"
        "res = carto.explore(root, budget=budget, policy='prospector')\n"
        "by_p, lms = {}, []\n"
        "for path, idx, _ in res['visited']:\n"
        "    r = rd(path); by_p[r['purpose']] = by_p.get(r['purpose'], 0) + 1\n"
        "    lms.append({'dir': r['rel'], 'purpose': r['purpose'], 'landmark': int(idx), 'relevance': r['relevance'], 'files': r['files']})\n"
        "if terms: lms.sort(key=lambda x: (-x['relevance'], x['dir']))\n"
        "print(json.dumps({'ok': True, 'root': root, 'engine': 'awpredict.FsCartographer[prospector]+HistogramEncoder(py311)', "
        "'n_visited': res['n_visited'], 'n_landmarks': res['n_landmarks'], 'by_purpose': by_p, 'top_landmarks': lms[:8]}))\n"
    )
    rc, out, _ = _run_bounded([py_bin, "-c", helper, root_abs, str(budget), goal], timeout=2.2)
    if rc != 0 or not out:
        return None
    try:
        data = json.loads(out.splitlines()[-1])
        return data if isinstance(data, dict) and data.get("ok") else None
    except json.JSONDecodeError:
        return None


def _prospector_builtin_explore(root_abs: str, budget: int, goal: str = "") -> dict[str, Any]:
    """Zero-dependency Prospector landmark scanner using the canonical 13 purpose rules."""
    terms = _goal_terms(goal)
    queue: list[tuple[int, str]] = [(0, root_abs)]
    seen = {root_abs}
    by_purpose: dict[str, int] = {}
    landmarks: list[dict[str, Any]] = []
    max_depth = 1 if _is_huge_filesystem_root(root_abs) else 3

    while queue and len(landmarks) < budget:
        depth, cur = queue.pop(0)
        rel = os.path.relpath(cur, root_abs).replace("\\", "/")
        files: list[str] = []
        subdirs: list[str] = []
        try:
            with os.scandir(cur) as it:
                for i, entry in enumerate(sorted(it, key=lambda x: x.name)):
                    if i >= 120:
                        break
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in _EXCLUDE_DIRS and not entry.name.startswith("."):
                                subdirs.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            files.append(entry.name)
                    except OSError:
                        continue
        except OSError:
            continue

        purpose = _purpose_for_dir(rel, files)
        by_purpose[purpose] = by_purpose.get(purpose, 0) + 1
        hay = (rel + " " + " ".join(files[:40])).lower()
        relv = min(1.0, sum(1 for t in terms if t in hay) / max(1, len(terms))) if terms else 0.0
        landmarks.append({
            "dir": rel,
            "purpose": purpose,
            "landmark": len(landmarks),
            "relevance": round(relv, 3),
            "files": len(files),
        })
        if depth < max_depth:
            for sd in subdirs[:16]:
                if sd not in seen:
                    seen.add(sd)
                    queue.append((depth + 1, sd))

    if terms:
        landmarks.sort(key=lambda x: (-x["relevance"], x["dir"]))
    return {
        "ok": True,
        "root": root_abs,
        "engine": "prospector-builtin-heuristic",
        "n_visited": len(landmarks),
        "n_landmarks": len(by_purpose),
        "by_purpose": dict(sorted(by_purpose.items(), key=lambda kv: -kv[1])),
        "top_landmarks": landmarks[:8],
    }


def _candidate_root_spellings(root_abs: str) -> list[str]:
    """Generate canonical POSIX/WSL/Windows spellings for Prospector sha256[:8] lookup."""
    raw = str(root_abs or "").strip()
    if not raw:
        return []
    candidates: list[str] = []

    def _add(val: str) -> None:
        v = val.strip()
        if v and v not in candidates:
            candidates.append(v)

    try:
        real = os.path.realpath(raw)
    except OSError:
        real = raw

    for base in (real, raw, real.rstrip("/\\"), raw.rstrip("/\\")):
        _add(base)
        # WSL /var/mnt/<x>/... <-> /mnt/<x>/... <-> <X>:\... <-> <X>:/...
        m_wsl = re.match(r"^/(?:var/)?mnt/([a-zA-Z])(?:/(.*))?$", base)
        if m_wsl:
            drv = m_wsl.group(1)
            rest = (m_wsl.group(2) or "").strip("/")
            _add(f"/var/mnt/{drv.lower()}/{rest}" if rest else f"/var/mnt/{drv.lower()}")
            _add(f"/mnt/{drv.lower()}/{rest}" if rest else f"/mnt/{drv.lower()}")
            win_rest = rest.replace("/", "\\")
            _add(f"{drv.upper()}:\\{win_rest}" if win_rest else f"{drv.upper()}:\\")
            _add(f"{drv.upper()}:/{rest}" if rest else f"{drv.upper()}:/")
            _add(f"{drv.lower()}:\\{win_rest}" if win_rest else f"{drv.lower()}:\\")
        # Windows <X>:\... or <X>:/... <-> WSL /var/mnt/<x>/... and /mnt/<x>/...
        m_win = re.match(r"^([a-zA-Z]):[\\/](.*)$", base)
        if m_win:
            drv = m_win.group(1)
            rest_posix = m_win.group(2).replace("\\", "/").strip("/")
            rest_win = rest_posix.replace("/", "\\")
            _add(f"{drv.upper()}:\\{rest_win}" if rest_win else f"{drv.upper()}:\\")
            _add(f"{drv.upper()}:/{rest_posix}" if rest_posix else f"{drv.upper()}:/")
            _add(f"/var/mnt/{drv.lower()}/{rest_posix}" if rest_posix else f"/var/mnt/{drv.lower()}")
            _add(f"/mnt/{drv.lower()}/{rest_posix}" if rest_posix else f"/mnt/{drv.lower()}")
    return candidates


def _prospector_snapshot_dirs() -> list[Path]:
    """Candidate Prospector snapshot directories ordered local-ext4-first (<5ms) before 9p/DrvFS."""
    tenant = "".join(
        c for c in (os.environ.get("AITHER_TENANT_ID") or "").strip() if c.isalnum() or c in "-_"
    )[:64]
    scopes = [s for s in ("_shared", tenant, "platform", "") if s is not None]
    seen_scopes: list[str] = []
    for s in scopes:
        if s not in seen_scopes:
            seen_scopes.append(s)

    bases: list[Path] = []
    aither_home = get_aither_home()
    bases.append(aither_home / "prospector")
    dot_aither = Path.home() / ".aither" / "prospector"
    if dot_aither != aither_home / "prospector":
        bases.append(dot_aither)
    data_dir = (os.environ.get("AITHER_DATA_DIR") or "").strip()
    if data_dir:
        bases.append(Path(data_dir) / "prospector")

    dirs: list[Path] = []
    seen: set[str] = set()
    for base in bases:
        for scope in seen_scopes:
            cand = (base / scope) if scope else base
            key = str(cand)
            if key not in seen:
                seen.add(key)
                dirs.append(cand)
    return dirs


def _load_prospector_landmark_snapshot(root_abs: str, goal: str = "") -> Optional[dict[str, Any]]:
    """Load a pre-built Prospector ``<sha8>_landmark_snapshot.json`` read-only in <5ms."""
    t0 = time.perf_counter()
    spellings = _candidate_root_spellings(root_abs)
    if not spellings:
        return None
    sha8s = list(dict.fromkeys(
        hashlib.sha256(s.encode("utf-8")).hexdigest()[:8] for s in spellings
    ))
    snap_path: Optional[Path] = None
    for snap_dir in _prospector_snapshot_dirs():
        if not snap_dir.is_dir():
            continue
        for sha8 in sha8s:
            cand = snap_dir / f"{sha8}_landmark_snapshot.json"
            if cand.is_file():
                snap_path = cand
                break
        if snap_path is not None:
            break
    if snap_path is None:
        return None

    try:
        data = json.loads(snap_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        logger.debug("Prospector snapshot read failed (%s): %s", snap_path, exc)
        return None
    if not isinstance(data, dict):
        return None
    raw_landmarks = data.get("landmarks")
    if not isinstance(raw_landmarks, list) or not raw_landmarks:
        return None

    terms = _goal_terms(goal)
    by_purpose: dict[str, int] = {}
    scored: list[dict[str, Any]] = []
    for idx, lm in enumerate(raw_landmarks):
        if not isinstance(lm, dict):
            continue
        rel = str(lm.get("id") or lm.get("name") or ".").replace("\\", "/")
        parts = [p for p in rel.split("/") if p]
        if any(p in _EXCLUDE_DIRS for p in parts):
            continue
        purpose = str(lm.get("purpose") or "core").strip() or "core"
        by_purpose[purpose] = by_purpose.get(purpose, 0) + 1
        files = lm.get("files") if isinstance(lm.get("files"), list) else []
        symbols = lm.get("symbols") if isinstance(lm.get("symbols"), list) else []
        rank = lm.get("rank")
        if terms:
            hay = (
                rel + " " + purpose + " "
                + " ".join(str(f) for f in files[:30]) + " "
                + " ".join(str(s) for s in symbols[:20])
            ).lower()
            hits = sum(1 for t in terms if t in hay)
            relv = min(1.0, hits / max(1, len(terms)))
        else:
            relv = 0.0
        scored.append({
            "dir": rel,
            "purpose": purpose,
            "landmark": int(rank) if isinstance(rank, int) else idx,
            "relevance": round(relv, 3),
            "files": len(files),
            "_rank": int(rank) if isinstance(rank, int) else 0,
        })

    if not scored:
        return None
    if terms:
        scored.sort(key=lambda x: (-x["relevance"], -x["_rank"], x["dir"]))
    else:
        scored.sort(key=lambda x: (-x["_rank"], x["dir"]))
    top_out = [{k: v for k, v in item.items() if k != "_rank"} for item in scored[:8]]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "ok": True,
        "root": root_abs,
        "engine": "prospector-snapshot",
        "snapshot_path": str(snap_path),
        "built_at": str(data.get("built_at") or ""),
        "load_ms": elapsed_ms,
        "n_visited": len(scored),
        "n_landmarks": int(data.get("n_landmarks") or len(scored)),
        "by_purpose": dict(sorted(by_purpose.items(), key=lambda kv: -kv[1])),
        "top_landmarks": top_out,
    }


def explore_workspace_prospector(
    root: Optional[str] = None,
    budget: int = _DEFAULT_BUDGET,
    goal: str = "",
) -> dict[str, Any]:
    """Explore *root* via Prospector snapshot (<5ms) or awpredict FsCartographer (bounded, never raises)."""
    target = os.path.abspath(root or os.getcwd())
    if not os.path.isdir(target):
        return {"ok": False, "root": target, "error": "not a directory"}

    eff_budget = max(4, min(int(budget), 120))
    if _is_huge_filesystem_root(target):
        # Never recursively crawl an entire drive or `/` at startup.
        return _prospector_builtin_explore(target, min(eff_budget, 12), goal=goal)

    snap = _load_prospector_landmark_snapshot(target, goal=goal)
    if snap is not None:
        return snap

    res = _awpredict_explore_inproc(target, eff_budget, goal=goal)
    if res is not None:
        return res
    res = _awpredict_explore_subprocess(target, eff_budget, goal=goal)
    if res is not None:
        return res
    return _prospector_builtin_explore(target, eff_budget, goal=goal)


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _ssl_context_for_url(url: str) -> Optional[ssl.SSLContext]:
    """Return an SSLContext for *url* (None for plain HTTP).

    Only strict loopback hostnames (127.0.0.1, localhost, ::1) relax TLS
    verification for local self-signed services. All other HTTPS URLs strictly
    verify certificates (honoring AITHER_CA_BUNDLE when set).
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ssl.create_default_context()
    if parsed.scheme.lower() != "https":
        return None
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host in _LOOPBACK_HOSTS:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    ca_bundle = (os.environ.get("AITHER_CA_BUNDLE") or "").strip()
    if ca_bundle and os.path.isfile(ca_bundle):
        return ssl.create_default_context(cafile=ca_bundle)
    return ssl.create_default_context()


def _http_json_probe(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: float = 0.8,
) -> Optional[dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"User-Agent": "awsh-system-explorer/1.0"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    ctx = _ssl_context_for_url(url)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if resp.status >= 400:
                return None
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def _resolve_world_model_url() -> str:
    env_url = (os.environ.get("AITHER_WORLD_MODEL_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")
    cfg_path = Path(os.path.expanduser("~/.aither/config.json"))
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict) and cfg.get("world_model_url"):
                return str(cfg["world_model_url"]).strip().rstrip("/")
        except Exception:
            pass
    return "https://127.0.0.1:8197"


_WM_TOKEN_ENV_FILES: tuple[str, ...] = (
    "/etc/aither/aitheros-world-model.env",
    "/etc/aither/aitheros-wm-gateway.env",
    "/etc/aither/aitheros-arc-playground.env",
)


def _read_dotenv_var(path: Path, key: str) -> str:
    """Read a single KEY=VALUE entry from an env file without logging or caching secrets."""
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""
    prefix = f"{key}="
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if not line.startswith(prefix):
            continue
        val = line[len(prefix):].strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        return val.strip()
    return ""


def _resolve_world_model_token() -> str:
    """Resolve ``AITHER_WM_INTERNAL_TOKEN`` from env or platform secret env files (never logged)."""
    env_tok = (os.environ.get("AITHER_WM_INTERNAL_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    candidates: list[Path] = [
        get_aither_home() / ".env",
        Path.home() / ".aither" / ".env",
        *(Path(p) for p in _WM_TOKEN_ENV_FILES),
    ]
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        tok = _read_dotenv_var(path, "AITHER_WM_INTERNAL_TOKEN")
        if tok:
            return tok
    return ""


def probe_and_seed_world_model(
    topology: dict[str, Any],
    workspace_map: dict[str, Any],
) -> dict[str, Any]:
    """Probe AitherWorldModel (:8197), SystemWorldModel (:8194), and MicroScheduler (:8150), and record boot observation."""
    wm_url = _resolve_world_model_url()
    wm_health = _http_json_probe(f"{wm_url}/health", timeout=0.8)
    router_health = _http_json_probe("https://127.0.0.1:8150/health", timeout=0.6)
    if router_health is None:
        router_health = _http_json_probe("http://127.0.0.1:8150/health", timeout=0.4)
    swm_pulse = _http_json_probe("https://127.0.0.1:8194/wm/system/pulse", timeout=0.4)

    wm_online = bool(isinstance(wm_health, dict) and (wm_health.get("ok") or wm_health.get("service")))
    seeded = False
    wm_token = _resolve_world_model_token()
    if wm_online and wm_token:
        obs_summary = (
            f"host={topology.get('host_line')}|arch={topology.get('arch')}|"
            f"vols={len(topology.get('windows_volumes') or [])}|"
            f"cwd={workspace_map.get('root', '')}"
        )
        next_summary = (
            f"engine={workspace_map.get('engine', '')}|"
            f"landmarks={workspace_map.get('n_landmarks', 0)}|"
            f"purposes={','.join(list((workspace_map.get('by_purpose') or {}).keys())[:5])}"
        )
        res = _http_json_probe(
            f"{wm_url}/domain/observe",
            method="POST",
            payload={
                "domain": "awsh_system_seed",
                "obs": obs_summary,
                "action": "session_boot_explore",
                "next_obs": next_summary,
                "reward": 1.0,
                "done": False,
            },
            headers={"X-WM-Token": wm_token},
            timeout=0.9,
        )
        seeded = bool(isinstance(res, dict) and (res.get("ok") or res.get("buffered")))

    swm_online = bool(isinstance(swm_pulse, dict) and (swm_pulse.get("learning") or swm_pulse.get("model")))
    return {
        "world_model_url": wm_url,
        "world_model_online": wm_online,
        "train_steps": wm_health.get("train_steps") if isinstance(wm_health, dict) else None,
        "seeded_to_wm": seeded,
        "router_online": bool(isinstance(router_health, dict) and router_health.get("status") == "healthy"),
        "swm_online": swm_online,
        "swm_observations": swm_pulse.get("observations") if isinstance(swm_pulse, dict) else None,
    }


def _disk_cache_path() -> Path:
    return get_aither_home() / "cache" / "system_world_seed.json"


def _load_disk_cache(cwd_key: str, ttl_s: float) -> Optional[dict[str, Any]]:
    path = _disk_cache_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return None
        entry = data.get(cwd_key)
        if not isinstance(entry, dict):
            return None
        ts = float(entry.get("ts") or 0.0)
        if time.time() - ts > ttl_s:
            return None
        return entry
    except Exception:
        return None


def _save_disk_cache(cwd_key: str, seed: dict[str, Any]) -> None:
    path = _disk_cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing: dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    existing = loaded
            except Exception:
                existing = {}
        existing[cwd_key] = seed
        # Keep the cache bounded to the 12 most recent workspaces.
        if len(existing) > 12:
            ordered = sorted(existing.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0.0), reverse=True)
            existing = dict(ordered[:12])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(existing, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        logger.debug("system_explorer disk cache write skipped: %s", exc)


def run_system_exploration(
    cwd: Optional[str] = None,
    budget: int = _DEFAULT_BUDGET,
    ttl_s: float = _DEFAULT_TTL_S,
    force: bool = False,
    goal: str = "",
) -> dict[str, Any]:
    """Run (or return cached) pre-work system exploration across topology, Prospector/awpredict, and WM."""
    cwd_abs = os.path.abspath(cwd or os.getcwd())
    cache_key = f"{cwd_abs}|{goal.strip()}"
    if not force:
        with _CACHE_LOCK:
            mem_hit = _CACHED_SEEDS.get(cache_key)
            if mem_hit and (time.time() - mem_hit[0]) <= ttl_s:
                return mem_hit[1]
        disk_hit = _load_disk_cache(cache_key, ttl_s)
        if disk_hit is not None:
            with _CACHE_LOCK:
                _CACHED_SEEDS[cache_key] = (float(disk_hit.get("ts") or time.time()), disk_hit)
            return disk_hit

    topology = probe_host_topology()
    workspace_map = explore_workspace_prospector(cwd_abs, budget=budget, goal=goal)
    world_model = probe_and_seed_world_model(topology, workspace_map)
    seed = {
        "ok": True,
        "ts": time.time(),
        "cwd": cwd_abs,
        "topology": topology,
        "workspace_map": workspace_map,
        "world_model": world_model,
    }
    with _CACHE_LOCK:
        _CACHED_SEEDS[cache_key] = (seed["ts"], seed)
    _save_disk_cache(cache_key, seed)
    return seed


def format_system_exploration_block(
    seed: dict[str, Any],
    max_chars: int = _DEFAULT_MAX_CHARS,
) -> str:
    """Format a compact, high-signal system-prompt seed block bounded to *max_chars*."""
    if not isinstance(seed, dict) or not seed.get("ok"):
        return ""
    topo = seed.get("topology") or {}
    wmap = seed.get("workspace_map") or {}
    wm = seed.get("world_model") or {}

    lines = ["## System Exploration Seed (World Model · awpredict · Prospector)"]

    # 1. Runtime & OS topology
    runtime_bits = [str(topo.get("host_line") or topo.get("pretty_os") or "unknown")]
    if topo.get("hostname"):
        runtime_bits.append(f"hostname={topo['hostname']}")
    if topo.get("arch"):
        runtime_bits.append(str(topo["arch"]))
    if topo.get("gpus"):
        runtime_bits.append("GPU=" + "; ".join(topo["gpus"][:2]))
    lines.append("- Runtime: " + " | ".join(runtime_bits))

    # 2. WSL distros (crucial on Windows & inside WSL2)
    distro_details = topo.get("wsl_distro_details") or []
    distros = topo.get("wsl_distros") or []
    if distro_details:
        rendered_distros: list[str] = []
        for d in distro_details[:6]:
            if not isinstance(d, dict) or not d.get("name"):
                continue
            tags: list[str] = []
            if d.get("default"):
                tags.append("default")
            if d.get("state"):
                tags.append(str(d["state"]))
            if d.get("version"):
                tags.append(f"WSL{d['version']}")
            rendered_distros.append(f"{d['name']} ({', '.join(tags)})" if tags else str(d["name"]))
        if rendered_distros:
            lines.append("- WSL distros: " + ", ".join(rendered_distros))
    elif distros:
        lines.append("- WSL distros: " + ", ".join(distros[:6]))

    if not topo.get("is_wsl") and topo.get("platform") == "win32":
        bridge_distro = topo.get("wsl_default_distro") or (distros[0] if distros else "")
        if bridge_distro:
            lines.append(
                f"- WSL2 bridge: default/active distro `{bridge_distro}` reachable via "
                f"`wsl -d {bridge_distro}` or `\\\\wsl.localhost\\{bridge_distro}`."
            )

    # 3. Storage & Volumes (explicitly highlights mounted vs unmounted/removable USB drives)
    win_vols = topo.get("windows_volumes") or []
    drvfs = topo.get("drvfs_mounts") or []
    if win_vols:
        vol_parts: list[str] = []
        unmounted_note = False
        for v in win_vols[:8]:
            lbl = f"'{v['label']}' " if v.get("label") else ""
            fs = v.get("fs") or "unformatted"
            bus = v.get("bus_type") or ""
            model = v.get("model") or ""
            pstyle = v.get("partition_style") or ""
            dtype = v.get("drive_type") or ""
            if bus.upper() == "USB":
                hw = f"USB{(' ' + repr(model)) if model else ''}{(' ' + pstyle) if pstyle else ''}"
            else:
                hw = dtype or bus
            sz = v.get("size_gb", 0)
            free = v.get("free_gb", 0)
            size_txt = f"{free}/{sz}GB free" if sz else "no media/0GB"
            if topo.get("is_wsl"):
                if v.get("mounted_in_wsl"):
                    where = f"mounted at {v['wsl_mount']}"
                else:
                    where = "NOT mounted in WSL"
                    unmounted_note = True
                vol_parts.append(f"{v['letter']}: ({lbl}{fs}, {hw}, {size_txt}, {where})")
            else:
                vol_parts.append(f"{v['letter']}: ({lbl}{fs}, {hw}, {size_txt})")
        lines.append("- Windows volumes: " + "; ".join(vol_parts))
        if topo.get("is_wsl") and unmounted_note:
            lines.append(
                "- Removable/unmounted drive tip: inside WSL2, unmounted Windows/USB volumes are NOT in `/mnt` "
                "until mounted (`mount -t drvfs <X>: /mnt/<x>`) or inspected via Windows PowerShell "
                "(`/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command 'Get-Disk; Get-Volume' < /dev/null`)."
            )
    elif drvfs:
        lines.append("- Mounted Windows drives: " + ", ".join(
            f"{m['letter']}: -> {m.get('alias') or m['mount']}" for m in drvfs[:8]
        ))
    elif topo.get("linux_devices"):
        dev_parts = []
        for d in topo["linux_devices"][:6]:
            tag = " [USB/removable]" if d.get("removable") else ""
            dev_parts.append(f"/dev/{d['name']} ({d.get('size','')}, {d.get('fs') or 'raw'}, {d.get('mount') or 'unmounted'}{tag})")
        lines.append("- Block devices: " + "; ".join(dev_parts))
    elif topo.get("macos_volumes"):
        lines.append("- macOS /Volumes: " + ", ".join(topo["macos_volumes"][:8]))

    # 4. Prospector / awpredict workspace map
    if wmap.get("ok"):
        purposes = wmap.get("by_purpose") or {}
        p_summary = ", ".join(f"{k}:{v}" for k, v in list(purposes.items())[:6])
        top_dirs = [lm["dir"] for lm in (wmap.get("top_landmarks") or []) if lm.get("dir") not in ("", ".")][:6]
        lines.append(
            f"- Prospector / awpredict map ({wmap.get('engine', 'prospector')}): "
            f"visited={wmap.get('n_visited', 0)}, landmarks={wmap.get('n_landmarks', 0)}"
            + (f", purposes=[{p_summary}]" if p_summary else "")
            + (f", key dirs=[{', '.join(top_dirs)}]" if top_dirs else "")
        )

    # 5. World Model & AitherOS stack
    wm_bits: list[str] = []
    if wm.get("world_model_online"):
        steps = wm.get("train_steps")
        s_txt = f"train_steps={steps}" if steps is not None else "online"
        seeded_txt = ", boot-seeded" if wm.get("seeded_to_wm") else ""
        wm_bits.append(f"AitherWorldModel={wm.get('world_model_url')} ({s_txt}{seeded_txt})")
    else:
        wm_bits.append("AitherWorldModel=offline (using local awpredict/Prospector)")
    if wm.get("router_online"):
        wm_bits.append("AitherMicroScheduler=:8150 healthy")
    if wm.get("swm_online"):
        obs = wm.get("swm_observations")
        wm_bits.append(f"SystemWorldModel=:8194 (obs={obs})" if obs is not None else "SystemWorldModel=:8194 online")
    lines.append("- World Model: " + "; ".join(wm_bits))

    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 3].rstrip() + "..."
    return text


def _worker_main(gen: int, cwd_abs: str, budget: int, ttl_s: float, done: threading.Event) -> None:
    try:
        seed = run_system_exploration(cwd=cwd_abs, budget=budget, ttl_s=ttl_s, force=False)
        with _CACHE_LOCK:
            if gen != _GEN:
                return
            _CACHED_SEEDS[f"{cwd_abs}|"] = (seed["ts"], seed)
    except Exception as exc:
        logger.debug("system_explorer background warm failed: %s", exc)
    finally:
        done.set()


def warm_system_exploration_async(
    cwd: Optional[str] = None,
    budget: int = _DEFAULT_BUDGET,
    ttl_s: float = _DEFAULT_TTL_S,
) -> None:
    """Kick off system exploration on a daemon thread so turn-1 prompt build is instant."""
    if not _is_enabled():
        return
    backend = _resolve_terminal_backend()
    if backend in _REMOTE_BACKENDS or _plugin_backend_is_remote(backend):
        return
    try:
        cwd_abs = os.path.abspath(cwd or os.getcwd())
    except OSError:
        return
    with _CACHE_LOCK:
        existing = _WORKERS.get(cwd_abs)
        if existing is not None and (existing[0].is_set() or existing[1].is_alive()):
            return
        done = threading.Event()
        t = threading.Thread(
            target=_worker_main,
            args=(_GEN, cwd_abs, budget, ttl_s, done),
            name="system-explorer-seed",
            daemon=True,
        )
        _WORKERS[cwd_abs] = (done, t)
        t.start()


def get_system_exploration_block(
    cwd: Optional[str] = None,
    budget: int = _DEFAULT_BUDGET,
    ttl_s: float = _DEFAULT_TTL_S,
    refresh: bool = False,
) -> str:
    """Return the formatted system exploration seed block ("" when disabled/remote/timed-out)."""
    global _WAIT_ALREADY_TIMED_OUT
    if not _is_enabled():
        return ""
    backend = _resolve_terminal_backend()
    if backend in _REMOTE_BACKENDS or _plugin_backend_is_remote(backend):
        return ""
    try:
        cwd_abs = os.path.abspath(cwd or os.getcwd())
    except OSError:
        return ""

    if refresh:
        try:
            seed = run_system_exploration(cwd=cwd_abs, budget=budget, ttl_s=ttl_s, force=True)
            return format_system_exploration_block(seed)
        except Exception:
            return ""

    cache_key = f"{cwd_abs}|"
    with _CACHE_LOCK:
        hit = _CACHED_SEEDS.get(cache_key)
        if hit and (time.time() - hit[0]) <= ttl_s:
            return format_system_exploration_block(hit[1])

    disk_hit = _load_disk_cache(cache_key, ttl_s)
    if disk_hit is not None:
        with _CACHE_LOCK:
            _CACHED_SEEDS[cache_key] = (float(disk_hit.get("ts") or time.time()), disk_hit)
        return format_system_exploration_block(disk_hit)

    warm_system_exploration_async(cwd=cwd_abs, budget=budget, ttl_s=ttl_s)
    with _CACHE_LOCK:
        entry = _WORKERS.get(cwd_abs)
    if entry is None:
        return ""
    done, _thread = entry
    wait_s = 0.05 if _WAIT_ALREADY_TIMED_OUT else _WAIT_TIMEOUT
    if not done.wait(timeout=wait_s):
        if not _WAIT_ALREADY_TIMED_OUT:
            _WAIT_ALREADY_TIMED_OUT = True
            logger.warning(
                "system_explorer did not finish within %.1fs; building prompt without seed block",
                _WAIT_TIMEOUT,
            )
        return ""
    with _CACHE_LOCK:
        hit = _CACHED_SEEDS.get(cache_key)
    return format_system_exploration_block(hit[1]) if hit else ""


def _reset_cache_for_tests() -> None:
    global _GEN, _WAIT_ALREADY_TIMED_OUT
    with _CACHE_LOCK:
        _CACHED_SEEDS.clear()
        _WORKERS.clear()
        _GEN += 1
        _WAIT_ALREADY_TIMED_OUT = False
