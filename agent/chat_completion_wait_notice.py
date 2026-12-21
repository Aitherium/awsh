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
import urllib.request
from typing import Any, Optional
from urllib.parse import urlsplit

from agent.proxy_bypass import is_loopback_host

NEAR_DEADLINE_SECS = 15.0
LOCAL_HEALTH_PROBE_MIN_WAIT_SECS = 8.0
LOCAL_HEALTH_PROBE_INTERVAL_SECS = 2.0
LOCAL_HEALTH_PROBE_TIMEOUT_SECS = 0.4

_PROGRESS_CONTENT_FIELDS = ("content", "tool_calls", "reasoning_content", "reasoning", "refusal")
_PROGRESS_PAYLOAD_KEYS = ("done", "total", "pct", "tps", "pkv_hit", "phase")


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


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


def format_aither_progress(progress: Any) -> Optional[str]:
    """Format an ``aither_progress`` payload into a crisp single-line TUI status string.

    - Cached prefix + remaining prefill (``pkv_hit > 0`` and ``done < total``):
      ``cached {pkv_hit/1000:.1f}K · prefilling {done/1000:.1f}K/{total/1000:.1f}K ({pct:.0f}%)``
    - Cold or uncached prefill:
      ``prefilling {done/1000:.1f}K/{total/1000:.1f}K ({pct:.0f}%) · {tps:.0f} tok/s``
    """
    if not isinstance(progress, dict):
        return None
    done = _to_float(progress.get("done"))
    total = _to_float(progress.get("total"))
    pct = _to_float(progress.get("pct"))
    tps = _to_float(progress.get("tps"))
    pkv_hit = _to_float(progress.get("pkv_hit")) or 0.0

    if total is not None and total > 0 and done is not None:
        pct_val = pct if pct is not None else max(0.0, min(100.0, (done / total) * 100.0))
        pct_val = max(0.0, min(100.0, pct_val))
        if pkv_hit > 0 and done < total:
            return f"cached {pkv_hit / 1000:.1f}K · prefilling {done / 1000:.1f}K/{total / 1000:.1f}K ({pct_val:.0f}%)"
        base = f"prefilling {done / 1000:.1f}K/{total / 1000:.1f}K ({pct_val:.0f}%)"
        if tps is not None and tps > 0:
            return f"{base} · {tps:.0f} tok/s"
        return base
    if pct is not None:
        return f"prefilling ({max(0.0, min(100.0, pct)):.0f}%)"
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


def _loopback_health_url(base_url: str) -> Optional[str]:
    if not is_loopback_base_url(base_url):
        return None
    parts = urlsplit(str(base_url).strip())
    host = (parts.hostname or "").lower()
    netloc = parts.netloc
    if host == "localhost":
        # Avoid IPv6 ::1 connect latency on IPv4-bound local inference servers.
        netloc = f"127.0.0.1:{parts.port}" if parts.port is not None else "127.0.0.1"
    return f"{parts.scheme.lower()}://{netloc}/health"


def format_local_health_prefill(health: Any) -> Optional[str]:
    """Derive a live prefill status string from a loopback ``/health`` JSON payload, else None."""
    if not isinstance(health, dict):
        return None

    # 1. Explicit prefill_progress (dict or list of active slot progress dicts).
    pp = health.get("prefill_progress")
    if isinstance(pp, dict):
        formatted = format_aither_progress(pp)
        if formatted:
            return formatted
    elif isinstance(pp, list):
        candidates = [item for item in pp if isinstance(item, dict)]
        chosen = next(
            (item for item in candidates if (_to_float(item.get("total")) or 0) > 0),
            candidates[0] if candidates else None,
        )
        if chosen is not None:
            formatted = format_aither_progress(chosen)
            if formatted:
                return formatted

    # 2. Scheduler active prefilling entries (if server reports structured prefill dicts).
    scheduler = health.get("scheduler")
    if isinstance(scheduler, dict) and isinstance(scheduler.get("prefilling"), list):
        for entry in scheduler["prefilling"]:
            if not isinstance(entry, dict):
                continue
            normalized = dict(entry)
            if "done" not in normalized and "pos" in normalized:
                normalized["done"] = normalized.get("pos")
            if "total" not in normalized and "prompt_len" in normalized:
                normalized["total"] = normalized.get("prompt_len")
            if "tps" not in normalized and scheduler.get("last_prefill_tps") is not None:
                normalized["tps"] = scheduler.get("last_prefill_tps")
            formatted = format_aither_progress(normalized)
            if formatted:
                return formatted

    # 3. Fallback for loopback servers without explicit prefill_progress: active GPU KV pages.
    active_slots = _to_float(health.get("active_slots"))
    kv_pages_used = _to_float(health.get("kv_pages_used"))
    if active_slots is not None and active_slots > 0 and kv_pages_used is not None and kv_pages_used > 0:
        return f"prefilling ~{kv_pages_used * 64 / 1000:.1f}K tok (GPU active)"
    return None


def probe_local_prefill_status(
    base_url: Any, *, timeout: float = LOCAL_HEALTH_PROBE_TIMEOUT_SECS
) -> Optional[str]:
    """Fast fail-soft loopback ``GET <origin>/health`` probe for live prefill status.

    Never probes remote/cloud/LAN URLs; bypasses proxies and returns None on any error.
    """
    health_url = _loopback_health_url(str(base_url or ""))
    if not health_url:
        return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(health_url, timeout=timeout) as response:
            if getattr(response, "status", 200) != 200:
                return None
            raw = response.read(65536)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return format_local_health_prefill(data)
    except (OSError, ValueError, http.client.HTTPException, Exception):
        return None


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
