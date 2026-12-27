"""Operator-facing wait notice for long provider silences (#92550).

The 30s heartbeat is gateway liveness, not a warning. Once a request has been
silent past the notice threshold this module decides WHAT the status line says
(neutral: which phase of the wait we are in, which watchdog would reconnect and
when) and WHETHER to rewrite it: once when the silence starts, again only when
the wait phase changes or a watchdog deadline is near. Watchdog thresholds and
retry policy live with the watchdogs; this is presentation only.
"""

import http.client
import json
import math
import os
import ssl
import urllib.request
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

from agent.proxy_bypass import is_loopback_host

NEAR_DEADLINE_SECS = 15.0
LOCAL_HEALTH_PROBE_MIN_WAIT_SECS = 1.5
LOCAL_HEALTH_PROBE_INTERVAL_SECS = 1.0
LOCAL_HEALTH_PROBE_TIMEOUT_SECS = 0.4

_PROGRESS_CONTENT_FIELDS = ("content", "tool_calls", "reasoning_content", "reasoning", "refusal")
_PROGRESS_PAYLOAD_KEYS = (
    "done",
    "pos",
    "total",
    "n_prompt",
    "prompt_len",
    "pct",
    "tps",
    "prefill_tps",
    "eta_s",
    "pkv_hit",
    "phase",
    "queued_total",
)
_PROGRESS_BAR_WIDTH = 10
_SSE_PREFILL_COMMENT_PREFIX = "aither-prefill"
_ROUTER_PREFILL_PORTS = (8150, 8151)
_DEFAULT_DIRECT_AWZEAL_HEALTH_URLS: tuple[tuple[str, str], ...] = (
    ("awzeal-local", "http://127.0.0.1:8126/health"),
)


def _resolve_direct_awzeal_health_urls() -> tuple[tuple[str, str], ...]:
    """Return loopback default plus any user-configured remote GPU health endpoints."""
    urls: list[tuple[str, str]] = list(_DEFAULT_DIRECT_AWZEAL_HEALTH_URLS)
    raw_list = (os.environ.get("AITHER_AWZEAL_HEALTH_URLS") or "").strip()  # health: allow HX002 -- cross-repo AitherOS GPU health endpoint override
    if raw_list:
        for idx, item in enumerate(raw_list.split(","), start=1):
            entry = item.strip()
            if not entry:
                continue
            if "=" in entry and not entry.startswith(("http://", "https://")):
                label, url = entry.split("=", 1)
                urls.append((label.strip() or f"awzeal-peer-{idx}", url.strip()))
            else:
                urls.append((f"awzeal-peer-{idx}", entry))
    remote_host = (
        os.environ.get("AITHER_REMOTE_GPU_HOST")  # health: allow HX002 -- cross-repo AitherOS remote GPU host override
        or os.environ.get("AITHER_SPARK_HOST")
        or ""
    ).strip()
    if remote_host:
        if remote_host.startswith(("http://", "https://")):
            peer_url = remote_host.rstrip("/")
            if not peer_url.endswith("/health"):
                peer_url = f"{peer_url}/health"
        else:
            host_port = remote_host if ":" in remote_host else f"{remote_host}:8124"
            peer_url = f"http://{host_port}/health"
        if all(existing_url != peer_url for _, existing_url in urls):
            urls.append(("awzeal-peer", peer_url))
    return tuple(urls)


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _progress_bar(pct: float, width: int = _PROGRESS_BAR_WIDTH) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = max(0, min(width, round(clamped / 100.0 * width)))
    return "[" + ("█" * filled) + ("░" * (width - filled)) + "]"


def _format_tok_compact(tokens: float) -> str:
    if tokens >= 100_000:
        return f"{round(tokens / 1000)}K"
    if tokens >= 1_000:
        return f"{tokens / 1000:.1f}K"
    return f"{max(0, round(tokens))}"


def _format_eta(
    remaining_tokens: float, tps: float, *, eta_s: Optional[float] = None
) -> str:
    raw_secs: Optional[float] = None
    if eta_s is not None and eta_s > 0:
        raw_secs = eta_s
    elif remaining_tokens > 0 and tps > 0:
        raw_secs = remaining_tokens / tps
    if raw_secs is None:
        return ""
    secs = max(1, round(raw_secs))
    if secs < 60:
        return f"~{secs}s left"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"~{mins}m{rem:02d}s left"
    hrs, rem_mins = divmod(mins, 60)
    return f"~{hrs}h{rem_mins:02d}m left"


def _format_compact_ctx(n_ctx: int) -> str:
    if n_ctx >= 1_048_576 and n_ctx % 1_048_576 == 0:
        return f"{n_ctx // 1_048_576}M ctx"
    if n_ctx >= 1024 and n_ctx % 1024 == 0:
        return f"{n_ctx // 1024}K ctx"
    if n_ctx >= 1000:
        return f"{round(n_ctx / 1000)}K ctx"
    return f"{n_ctx} ctx"


def format_stream_dispatch_notice(
    model: str, est_tokens: int = 0, *, base_url: str = "", provider: str = ""
) -> str:
    """Immediate transparent status line emitted when a streaming attempt dispatches."""
    model_name = str(model or "model").strip() or "model"
    endpoint_label = ""
    raw_url = str(base_url or "").strip()
    if raw_url:
        try:
            parts = urlsplit(raw_url)
            host = (parts.hostname or "").strip().lower()
            port = parts.port
            if host and is_loopback_host(host):
                endpoint_label = f"local :{port}" if port else "local"
            elif host:
                endpoint_label = f"{host}:{port}" if port and port not in (80, 443) else host
        except ValueError:
            endpoint_label = ""
    if not endpoint_label and provider:
        endpoint_label = str(provider).strip()

    tok_part = ""
    if isinstance(est_tokens, (int, float)) and est_tokens > 0:
        tok_part = f"~{est_tokens / 1000:.1f}K tok" if est_tokens >= 1000 else f"~{int(est_tokens)} tok"

    suffix = f" ({endpoint_label})" if endpoint_label else ""
    if tok_part:
        return f"⚙ sending {tok_part} → {model_name}{suffix}"
    return f"⚙ sending → {model_name}{suffix}"


def extract_aither_progress(chunk: Any) -> Optional[dict[str, Any]]:
    """Extract an ``aither_progress`` dict from a progress-only SSE chunk, else None.

    Checks OpenAI SDK ``chunk.model_extra``, direct ``getattr(chunk, "aither_progress", None)``,
    and raw dict ``chunk.get("aither_progress")``. Returns None if the chunk carries substantive
    delta output (content/tool_calls/reasoning/refusal) or a terminal ``finish_reason``.
    """
    progress: Any = None
    extra = getattr(chunk, "model_extra", None)
    if isinstance(extra, dict) and "aither_progress" in extra:
        progress = extra.get("aither_progress")
    if progress is None:
        progress = getattr(chunk, "aither_progress", None)
    if progress is None and isinstance(chunk, dict):
        progress = chunk.get("aither_progress")
    if not isinstance(progress, dict) or not any(k in progress for k in _PROGRESS_PAYLOAD_KEYS):
        return None

    choices = chunk.get("choices") if isinstance(chunk, dict) else getattr(chunk, "choices", None)
    for choice in choices or []:
        finish = choice.get("finish_reason") if isinstance(choice, dict) else getattr(choice, "finish_reason", None)
        if finish:
            return None
        delta = choice.get("delta") if isinstance(choice, dict) else getattr(choice, "delta", None)
        if not delta:
            continue
        delta_extra = getattr(delta, "model_extra", None)
        for field in _PROGRESS_CONTENT_FIELDS:
            value = delta.get(field) if isinstance(delta, dict) else getattr(delta, field, None)
            if value is None and isinstance(delta_extra, dict):
                value = delta_extra.get(field)
            if value:
                return None
    return progress


def _normalize_progress_dict(
    raw: Any,
    *,
    fallback_tps: Optional[float] = None,
    fallback_backend: str = "",
    fallback_queued: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Normalize an ``aither_progress``, SSE ``: aither-prefill``, or ``/health`` slot dict."""
    if not isinstance(raw, dict):
        return None
    if not any(k in raw for k in _PROGRESS_PAYLOAD_KEYS):
        return None

    done = _to_float(raw.get("done") if raw.get("done") is not None else raw.get("pos"))
    total = _to_float(
        raw.get("total")
        if raw.get("total") is not None
        else (raw.get("n_prompt") if raw.get("n_prompt") is not None else raw.get("prompt_len"))
    )
    pct = _to_float(raw.get("pct"))
    tps = _to_float(raw.get("tps") if raw.get("tps") is not None else raw.get("prefill_tps"))
    if (tps is None or tps <= 0) and fallback_tps is not None and fallback_tps > 0:
        tps = fallback_tps
    eta_s = _to_float(raw.get("eta_s"))
    pkv_hit = _to_float(raw.get("pkv_hit")) or 0.0
    backend = str(raw.get("backend") or raw.get("served_on_display") or fallback_backend or "").strip()
    queued_raw = _to_float(raw.get("queued_total"))
    if queued_raw is None and fallback_queued is not None:
        queued_raw = float(fallback_queued)
    queued_total = max(0, int(queued_raw)) if queued_raw is not None and queued_raw > 0 else 0

    if done is not None and done < 0:
        done = 0.0
    if total is not None and total < 0:
        total = 0.0
    if total is not None and total > 0 and done is not None:
        if pct is None:
            pct = max(0.0, min(100.0, (done / total) * 100.0))
        else:
            pct = max(0.0, min(100.0, pct))
    elif pct is not None:
        pct = max(0.0, min(100.0, pct))

    out: dict[str, Any] = {
        "done": done,
        "total": total,
        "pct": pct,
        "tps": tps if (tps is not None and tps > 0) else None,
        "eta_s": eta_s if (eta_s is not None and eta_s >= 0) else None,
        "pkv_hit": max(0.0, pkv_hit),
        "backend": backend,
        "queued_total": queued_total,
    }
    if raw.get("priority") is not None and not isinstance(raw.get("priority"), bool):
        with_prio = _to_float(raw.get("priority"))
        if with_prio is not None:
            out["priority"] = int(with_prio)
    if raw.get("slot") is not None:
        out["slot"] = raw.get("slot")
    if raw.get("phase"):
        out["phase"] = str(raw.get("phase"))
    return out


def parse_aither_prefill_sse_line(line: Any) -> Optional[dict[str, Any]]:
    """Parse an SSE comment keepalive ``: aither-prefill {...}`` line into a normalized progress dict.

    Returns None for non-prefill comments, normal data/event lines, or malformed JSON.
    """
    if isinstance(line, (bytes, bytearray)):
        try:
            text = line.decode("utf-8", errors="replace")
        except Exception:
            return None
    elif isinstance(line, str):
        text = line
    else:
        return None
    stripped = text.strip()
    if not stripped.startswith(":"):
        return None
    body = stripped[1:].lstrip()
    if not body.startswith(_SSE_PREFILL_COMMENT_PREFIX):
        return None
    rest = body[len(_SSE_PREFILL_COMMENT_PREFIX):].lstrip()
    if not rest.startswith("{"):
        return None
    try:
        payload = json.loads(rest)
    except (ValueError, TypeError):
        return None
    return _normalize_progress_dict(payload)


def format_aither_progress(progress: Any) -> Optional[str]:
    """Format an ``aither_progress`` / ``aither-prefill`` payload into a crisp single-line TUI status string with bar + ETA.

    - Cached prefix + remaining prefill (``pkv_hit > 0`` and ``done < total``):
      ``cached 14.0K · prefilling 14.2K/14.8K (96%) [██████████] · 180 tok/s · ~3s left``
    - Cold or uncached prefill:
      ``prefilling 4.2K/14.8K (28%) [███░░░░░░░] · 180 tok/s · ~59s left``
    - Large prompts with backend label:
      ``prefilling 124K/296K (42%) [████░░░░░░] · 465 tok/s · ~6m10s left (awzeal-local)``
    - Omits tok/s when ``tps`` is missing/0, and omits ETA when ``tps`` is missing/0 or ``done >= total``.
    """
    norm = _normalize_progress_dict(progress)
    if norm is None:
        return None
    done = norm["done"]
    total = norm["total"]
    pct = norm["pct"]
    tps = norm["tps"]
    eta_s = norm["eta_s"]
    pkv_hit = norm["pkv_hit"]
    backend = norm["backend"]
    queued_total = norm["queued_total"]
    suffix = f" ({backend})" if backend else ""

    if total is not None and total > 0 and done is not None:
        pct_val = pct if pct is not None else max(0.0, min(100.0, (done / total) * 100.0))
        pct_val = max(0.0, min(100.0, pct_val))
        bar = _progress_bar(pct_val)
        done_s = _format_tok_compact(done)
        total_s = _format_tok_compact(total)
        if pkv_hit > 0 and done < total:
            head = f"cached {_format_tok_compact(pkv_hit)} · prefilling {done_s}/{total_s} ({pct_val:.0f}%) {bar}"
        else:
            head = f"prefilling {done_s}/{total_s} ({pct_val:.0f}%) {bar}"
        parts = [head]
        if tps is not None and tps > 0:
            parts.append(f"{tps:.0f} tok/s")
            if done < total:
                eta = _format_eta(total - done, tps, eta_s=eta_s)
                if eta:
                    parts.append(eta)
        elif done < total and eta_s is not None and eta_s > 0:
            eta = _format_eta(total - done, 0.0, eta_s=eta_s)
            if eta:
                parts.append(eta)
        return " · ".join(parts) + suffix
    if pct is not None:
        clamped = max(0.0, min(100.0, pct))
        return f"prefilling ({clamped:.0f}%) {_progress_bar(clamped)}{suffix}"
    if queued_total > 0:
        return f"queued ({queued_total} ahead){suffix}"
    return None


def _select_best_prefill_slot(
    slots: list[dict[str, Any]], *, est_tokens: int = 0
) -> Optional[dict[str, Any]]:
    valid = [s for s in slots if (s.get("total") or 0) > 0 or s.get("pct") is not None]
    if not valid:
        return None
    if len(valid) == 1:
        return valid[0]

    def _key(s: dict[str, Any]) -> tuple[Any, ...]:
        total = float(s.get("total") or 0.0)
        done = float(s.get("done") or 0.0)
        prio = int(s["priority"]) if "priority" in s else 99
        has_total = 0 if total > 0 else 1
        if est_tokens > 0 and total > 0:
            return (has_total, abs(total - float(est_tokens)), prio, 0 if done > 0 else 1, -total)
        return (has_total, prio, 0 if done > 0 else 1, -total)

    return min(valid, key=_key)


def _loopback_ssl_context(url: str) -> Optional[ssl.SSLContext]:
    """Unverified TLS context strictly for loopback HTTPS (e.g. local self-signed :8150)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or not is_loopback_host(parts.hostname):
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http_get_json(url: str, *, timeout: float) -> Optional[dict[str, Any]]:
    handlers: list[Any] = [urllib.request.ProxyHandler({})]
    ssl_ctx = _loopback_ssl_context(url)
    if ssl_ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(url, timeout=timeout) as response:
            if getattr(response, "status", 200) != 200:
                return None
            raw = response.read(65536)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, http.client.HTTPException, Exception):
        return None


def is_loopback_base_url(base_url: Any) -> bool:
    """True strictly for HTTP(S) loopback origins (127.0.0.1 / localhost / ::1)."""
    raw = str(base_url or "").strip()
    if not raw:
        return False
    try:
        parts = urlsplit(raw)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return False
    return is_loopback_host(parts.hostname)


def _origin_for_loopback(base_url: str) -> Optional[tuple[str, Optional[int]]]:
    if not is_loopback_base_url(base_url):
        return None
    parts = urlsplit(str(base_url).strip())
    host = (parts.hostname or "").lower()
    netloc = parts.netloc
    port = parts.port
    if host == "localhost":
        # Avoid IPv6 ::1 connect latency on IPv4-bound local inference servers.
        netloc = f"127.0.0.1:{port}" if port is not None else "127.0.0.1"
    return f"{parts.scheme.lower()}://{netloc}", port


def _loopback_health_url(base_url: str) -> Optional[str]:
    origin_info = _origin_for_loopback(base_url)
    if origin_info is None:
        return None
    return f"{origin_info[0]}/health"


def extract_local_health_prefill_progress(
    health: Any, *, est_tokens: int = 0, backend: str = ""
) -> Optional[dict[str, Any]]:
    """Extract the best structured prefill progress dict from ``/v1/prefill/status`` or ``/health``."""
    if not isinstance(health, dict):
        return None

    # 0. Router `/v1/prefill/status` aggregated payload (`prefilling` list + optional `primary`).
    if isinstance(health.get("prefilling"), list) or isinstance(health.get("primary"), dict):
        queued_agg = _to_float(health.get("queued_total"))
        queued_int = int(queued_agg) if queued_agg is not None and queued_agg > 0 else 0
        candidates: list[dict[str, Any]] = []
        raw_list = health.get("prefilling")
        if isinstance(raw_list, list):
            for entry in raw_list:
                norm = _normalize_progress_dict(
                    entry, fallback_backend=backend, fallback_queued=queued_int
                )
                if norm is not None:
                    candidates.append(norm)
        best = _select_best_prefill_slot(candidates, est_tokens=est_tokens)
        if best is not None:
            return best
        if isinstance(health.get("primary"), dict):
            norm = _normalize_progress_dict(
                health["primary"], fallback_backend=backend, fallback_queued=queued_int
            )
            if norm is not None:
                return norm
        if queued_int > 0:
            return _normalize_progress_dict(
                {"queued_total": queued_int, "backend": backend}
            )
        return None

    # 1. Explicit prefill_progress (dict or list of active slot progress dicts).
    pp = health.get("prefill_progress")
    if isinstance(pp, dict):
        norm = _normalize_progress_dict(pp, fallback_backend=backend)
        if norm is not None and format_aither_progress(norm):
            return norm
    elif isinstance(pp, list):
        candidates = []
        for item in pp:
            norm = _normalize_progress_dict(item, fallback_backend=backend)
            if norm is not None:
                candidates.append(norm)
        best = _select_best_prefill_slot(candidates, est_tokens=est_tokens)
        if best is not None and format_aither_progress(best):
            return best

    # 2. Scheduler active prefilling entries (`awzeal-d` `/health`: `n_prompt`/`prompt_len`, `pos`, `last_prefill_tps`).
    scheduler = health.get("scheduler")
    if isinstance(scheduler, dict) and isinstance(scheduler.get("prefilling"), list):
        fallback_tps = _to_float(scheduler.get("last_prefill_tps"))
        queued_f = _to_float(scheduler.get("queued_total"))
        fallback_queued = int(queued_f) if queued_f is not None and queued_f > 0 else None
        candidates = []
        for entry in scheduler["prefilling"]:
            norm = _normalize_progress_dict(
                entry,
                fallback_tps=fallback_tps,
                fallback_backend=backend,
                fallback_queued=fallback_queued,
            )
            if norm is not None:
                candidates.append(norm)
        best = _select_best_prefill_slot(candidates, est_tokens=est_tokens)
        if best is not None and format_aither_progress(best):
            return best

    return None


def format_local_health_prefill(
    health: Any, *, est_tokens: int = 0, backend: str = ""
) -> Optional[str]:
    """Derive a live prefill status string from a loopback ``/health`` or ``/v1/prefill/status`` payload, else None."""
    if not isinstance(health, dict):
        return None

    # 1-2. Structured prefill progress (`/v1/prefill/status`, `prefill_progress`, `scheduler.prefilling`).
    prog = extract_local_health_prefill_progress(health, est_tokens=est_tokens, backend=backend)
    if prog is not None:
        formatted = format_aither_progress(prog)
        if formatted:
            return formatted

    # 3. Fallback for loopback GPU servers without explicit prefill_progress: active GPU KV pages.
    active_slots = _to_float(health.get("active_slots"))
    kv_pages_used = _to_float(health.get("kv_pages_used"))
    if active_slots is not None and active_slots > 0 and kv_pages_used is not None and kv_pages_used > 0:
        return f"prefilling ~{kv_pages_used * 64 / 1000:.1f}K tok (GPU active)"

    # 4. Fallback for awzeal-bonsai-c / CPU local servers reporting compute.slots_active > 0.
    compute = health.get("compute") if isinstance(health.get("compute"), dict) else {}
    cpu_slots = _to_float(compute.get("slots_active"))
    if cpu_slots is None:
        cpu_slots = _to_float(health.get("slots_active"))
    engine = str(health.get("engine") or "").strip().lower()
    if cpu_slots is None and active_slots is not None and active_slots > 0 and ("bonsai-c" in engine or "cpu" in engine):
        cpu_slots = active_slots
    if cpu_slots is not None and cpu_slots > 0:
        aitherkvcache = health.get("aitherkvcache")
        kv_backend = (
            str(aitherkvcache.get("backend") or "").strip().lower()
            if isinstance(aitherkvcache, dict)
            else ""
        )
        device = (
            kv_backend
            or str(compute.get("backend") or compute.get("device") or health.get("backend") or "cpu").strip().lower()
            or "cpu"
        )
        model = str(health.get("model") or "").strip()
        n_ctx = _to_float(health.get("n_ctx"))
        if n_ctx is None:
            n_ctx = _to_float(health.get("max_ctx"))
        if n_ctx is None:
            n_ctx = _to_float(compute.get("n_ctx"))
        if device in {"cuda", "gpu", "rocm", "metal", "vulkan"}:
            raw_gpu = str(
                compute.get("gpu_name")
                or health.get("gpu_name")
                or health.get("device_name")
                or ""
            ).strip()
            short_gpu = raw_gpu
            for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon "):
                if short_gpu.lower().startswith(prefix.lower()):
                    short_gpu = short_gpu[len(prefix):].strip()
            for suffix in (" Laptop GPU", " Notebook GPU", " GPU"):
                if short_gpu.lower().endswith(suffix.lower()):
                    short_gpu = short_gpu[:-len(suffix)].strip()
            gpu_details: list[str] = [short_gpu or "CUDA"]
            if model:
                gpu_details.append(model)
            if n_ctx is not None and n_ctx > 0:
                gpu_details.append(_format_compact_ctx(int(n_ctx)))
            return f"prefilling on GPU ({' · '.join(gpu_details)})"
        threads = _to_float(health.get("threads"))
        if threads is None:
            threads = _to_float(compute.get("threads"))
        details: list[str] = []
        if threads is not None and threads > 0:
            details.append(f"{int(threads)}t")
        if model:
            details.append(model)
        if n_ctx is not None and n_ctx > 0:
            details.append(_format_compact_ctx(int(n_ctx)))
        if details:
            return f"prefilling on {device} ({' · '.join(details)})"
        return f"prefilling on {device}"
    return None


def _probe_direct_awzeal_backends(
    urls: Sequence[tuple[str, str]], *, timeout: float, est_tokens: int = 0
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    candidates: list[dict[str, Any]] = []
    fallback_text: Optional[str] = None
    for backend_name, health_url in urls:
        data = _http_get_json(health_url, timeout=timeout)
        if not isinstance(data, dict):
            continue
        prog = extract_local_health_prefill_progress(
            data, est_tokens=est_tokens, backend=backend_name
        )
        if prog is not None:
            candidates.append(prog)
        elif fallback_text is None:
            fallback_text = format_local_health_prefill(data, est_tokens=est_tokens, backend=backend_name)
    best = _select_best_prefill_slot(candidates, est_tokens=est_tokens)
    if best is not None:
        return format_aither_progress(best), best
    return fallback_text, None


def probe_local_prefill_progress(
    base_url: Any,
    *,
    timeout: float = LOCAL_HEALTH_PROBE_TIMEOUT_SECS,
    est_tokens: int = 0,
    fallback_health_urls: Optional[Sequence[tuple[str, str]]] = None,
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Fast fail-soft loopback probe returning ``(formatted_status, structured_progress_or_None)``.

    - Strictly loopback-only for ``base_url`` (never probes cloud/remote origins).
    - Against Aither Router (``:8150`` / ``:8151`` or ``service == "AitherMicroScheduler"``):
      polls ``GET <origin>/v1/prefill/status`` first, falling back to direct ``awzeal-d``
      ``/health`` endpoints (``127.0.0.1:8126`` local GPU and any user-configured
      ``AITHER_AWZEAL_HEALTH_URLS`` / ``AITHER_REMOTE_GPU_HOST`` peers).
    - Against direct local servers (``:10000``, ``:8126``, etc.): probes ``GET <origin>/health``.
    """
    origin_info = _origin_for_loopback(str(base_url or ""))
    if origin_info is None:
        return None, None
    origin, port = origin_info
    qs = f"?est_tokens={int(est_tokens)}" if est_tokens > 0 else ""

    if port in _ROUTER_PREFILL_PORTS:
        status_data = _http_get_json(f"{origin}/v1/prefill/status{qs}", timeout=timeout)
        if isinstance(status_data, dict):
            prog = extract_local_health_prefill_progress(status_data, est_tokens=est_tokens)
            if prog is not None:
                formatted = format_aither_progress(prog)
                if formatted:
                    return formatted, prog
        direct_urls = (
            fallback_health_urls
            if fallback_health_urls is not None
            else _resolve_direct_awzeal_health_urls()
        )
        return _probe_direct_awzeal_backends(direct_urls, timeout=timeout, est_tokens=est_tokens)

    # Non-router loopback target: probe `/health` directly first (1 RTT, preserves direct server contracts).
    health_data = _http_get_json(f"{origin}/health", timeout=timeout)
    if not isinstance(health_data, dict):
        return None, None
    prog = extract_local_health_prefill_progress(health_data, est_tokens=est_tokens)
    if prog is not None:
        formatted = format_aither_progress(prog)
        if formatted:
            return formatted, prog
    formatted = format_local_health_prefill(health_data, est_tokens=est_tokens)
    if formatted:
        return formatted, None

    # Router running on a custom loopback port (identified via /health service field).
    if str(health_data.get("service") or "").strip() == "AitherMicroScheduler":
        status_data = _http_get_json(f"{origin}/v1/prefill/status{qs}", timeout=timeout)
        if isinstance(status_data, dict):
            prog = extract_local_health_prefill_progress(status_data, est_tokens=est_tokens)
            if prog is not None:
                formatted = format_aither_progress(prog)
                if formatted:
                    return formatted, prog
        direct_urls = (
            fallback_health_urls
            if fallback_health_urls is not None
            else _resolve_direct_awzeal_health_urls()
        )
        return _probe_direct_awzeal_backends(direct_urls, timeout=timeout, est_tokens=est_tokens)

    return None, None


def probe_local_prefill_status(
    base_url: Any,
    *,
    timeout: float = LOCAL_HEALTH_PROBE_TIMEOUT_SECS,
    est_tokens: int = 0,
    fallback_health_urls: Optional[Sequence[tuple[str, str]]] = None,
) -> Optional[str]:
    """Fast fail-soft loopback probe for live prefill status text.

    Never probes remote/cloud/LAN base URLs; bypasses proxies and returns None on any error.
    """
    formatted, _ = probe_local_prefill_progress(
        base_url,
        timeout=timeout,
        est_tokens=est_tokens,
        fallback_health_urls=fallback_health_urls,
    )
    return formatted


def _near_deadline(watchdog: Optional[tuple[str, float]]) -> bool:
    return watchdog is not None and watchdog[1] <= NEAR_DEADLINE_SECS


_PHASE_TEXT = {
    # Codex Responses (non-stream request path)
    "first_event": "{n}s waiting for the first provider event",
    "reconnect": "{n}s waiting for the first provider event after reconnect",
    "pre_progress": "provider stream open; {n}s without substantive model progress",
    "post_event": "provider stream active; {n}s without stream events",
    # Chat-completions streaming path
    "first_chunk": "{n}s waiting for the first stream chunk",
    "post_chunk": "stream open; {n}s without stream output",
}


def wait_notice_text(
    model: str,
    silence_secs: float,
    phase: str,
    watchdog: Optional[tuple[str, float]] = None,
    *,
    base_url: Optional[str] = None,
) -> str:
    """One neutral status line. ``watchdog`` is ``(label, seconds_until_it_fires)``."""
    lead = "still waiting on" if _near_deadline(watchdog) else "waiting on"
    detail: Optional[str] = None
    if (
        phase in ("first_chunk", "first_event")
        and silence_secs >= LOCAL_HEALTH_PROBE_MIN_WAIT_SECS
        and is_loopback_base_url(base_url)
    ):
        detail = probe_local_prefill_status(base_url, timeout=LOCAL_HEALTH_PROBE_TIMEOUT_SECS)
    if not detail:
        detail = _PHASE_TEXT[phase].format(n=int(silence_secs))
    text = f"⏳ {lead} {model} — {detail}"
    if watchdog is not None:
        label, remaining = watchdog
        text += f" (auto-reconnect: {label} watchdog in {max(0, int(remaining))}s)"
    return text


def codex_watchdog_deadline(*, stale_timeout: float, ttfb_enabled: bool, ttfb_timeout: float,
    last_event_ts: Optional[float], last_progress_ts: Optional[float],
    retry_started_ts: Optional[float], call_start: float, idle_enabled: bool,
    idle_timeout: float, idle_requires_progress: bool, elapsed: float,
    progress_timeout: float = 0.0) -> Optional[tuple[str, float]]:
    """Earliest enabled Codex watchdog as ``(label, seconds_until_it_fires)``; None when
    none applies (disabled/infinite, or its deadline already passed)."""
    deadlines: list[tuple[str, float]] = []
    if math.isfinite(stale_timeout):
        deadlines.append(("wall-clock stale", stale_timeout))
    attempt_offset = max(0.0, retry_started_ts - call_start) if retry_started_ts is not None else 0.0
    if last_event_ts is None:
        if ttfb_enabled and math.isfinite(ttfb_timeout):
            deadlines.append(("TTFB", attempt_offset + ttfb_timeout))
    elif progress_timeout > 0 and last_progress_ts is None:
        deadlines.append(("first progress", attempt_offset + progress_timeout))
    elif (not idle_requires_progress or last_progress_ts is not None) and idle_enabled and math.isfinite(idle_timeout):
        deadlines.append(("stream idle", max(0.0, last_event_ts - call_start) + idle_timeout))
    if not deadlines:
        return None
    label, deadline = min(deadlines, key=lambda d: d[1])
    if deadline <= elapsed:
        return None
    return label, deadline - elapsed


class WaitNoticeState:
    """Per-request memory of what the status line currently shows.

    ``should_emit`` is True for the first notice of a silence, for a phase or
    watchdog change, and once when the applicable deadline comes within
    ``NEAR_DEADLINE_SECS``; every other heartbeat only touches liveness.
    ``reset`` when activity resumes so the next silence gets a fresh notice.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.phase: Optional[str] = None
        self.watchdog_label: Optional[str] = None
        self.near_shown = False

    def should_emit(self, phase: str, watchdog: Optional[tuple[str, float]]) -> bool:
        label = watchdog[0] if watchdog is not None else None
        near = _near_deadline(watchdog)
        emit = self.phase != phase or self.watchdog_label != label or (near and not self.near_shown)
        self.phase, self.watchdog_label = phase, label
        if near:
            self.near_shown = True
        return emit
