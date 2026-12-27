"""Unified AitherMesh provider pooling for ``/model`` and ``/fusion``.

When a live AitherMesh / Copilot Fusion Router (``:8150``) is running and pooling
local + enrolled AitherMesh nodes, Screen 1 of ``/model`` displays ONE unified
AitherMesh provider instead of spamming individual ``host:port`` rows.

Power users who want individual raw mesh node rows can opt in via ``config.yaml``::

    mesh:
      show_individual_nodes: true
"""

from __future__ import annotations

import json
import logging
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)


def show_individual_mesh_nodes(config: dict[str, Any] | None = None) -> bool:
    """Return True when ``config.yaml`` opts into showing individual raw mesh node rows."""
    cfg = config
    if cfg is None:
        try:
            from aither_cli.config import load_config_readonly

            cfg = load_config_readonly()
        except (ImportError, OSError, ValueError):
            return False
    if not isinstance(cfg, dict):
        return False
    mesh_cfg = cfg.get("mesh")
    if isinstance(mesh_cfg, dict):
        return bool(mesh_cfg.get("show_individual_nodes", False))
    return False


def has_unified_mesh_router(rows: list[dict[str, Any]], discovered: list[Any]) -> bool:
    """True when a live or configured ``:8150`` AitherMesh / Copilot Fusion Router is present."""
    for row in rows:
        if not isinstance(row, dict):
            continue
        url_l = str(row.get("api_url") or "").lower()
        name_l = str(row.get("name") or "").lower()
        slug_l = str(row.get("slug") or "").strip().lower()
        if ":8150" in url_l or "copilot fusion" in name_l or "copilot-fusion" in slug_l:
            return True
    return any(getattr(ep, "port", None) == 8150 for ep in discovered)


def should_skip_individual_mesh_endpoint(
    ep: Any,
    *,
    is_current: bool,
    router_present: bool,
    show_nodes: bool,
) -> bool:
    """True when a discovered mesh peer row should be absorbed into the unified AitherMesh router."""
    if not router_present or show_nodes or is_current:
        return False
    if getattr(ep, "port", None) == 8150:
        return False
    slug_l = str(getattr(ep, "slug", "") or "").lower()
    return getattr(ep, "scope", "") == "mesh" or slug_l.startswith("custom:mesh-")


def _extract_pooled_urls(health: dict[str, Any], pooled_list: list[dict[str, Any]]) -> set[str]:
    pooled_urls: set[str] = set()
    raw_urls = (
        [health.get("inference_upstream")]
        + list(health.get("aux_upstreams") or [])
        + [p.get("url") for p in pooled_list]
    )
    for raw_u in raw_urls:
        su = str(raw_u or "").strip().rstrip("/").lower()
        if not su:
            continue
        pooled_urls.add(su)
        if su.endswith("/v1"):
            pooled_urls.add(su.removesuffix("/v1"))
    return pooled_urls


def annotate_fusion_row_mesh_pool(row: dict[str, Any], *, skip_local_roster: bool) -> None:
    """Enrich a loopback ``:8150`` Fusion row with live AitherMesh node count and pooled URLs."""
    api_url = str(row.get("api_url") or "")
    if skip_local_roster or not api_url:
        return
    from aither_cli.aither_model_roster import _is_loopback_url, probe_loopback_health

    if not _is_loopback_url(api_url):
        return
    health = probe_loopback_health(api_url, timeout=1.5, force=True)
    if not isinstance(health, dict) or not health.get("ok"):
        return
    raw_pooled = health.get("pooled_upstreams")
    pooled_list = [p for p in raw_pooled if isinstance(p, dict)] if isinstance(raw_pooled, list) else []
    pooled_urls = _extract_pooled_urls(health, pooled_list)
    if not pooled_urls:
        return
    healthy_cnt = int(health.get("mesh_node_count") or sum(1 for p in pooled_list if p.get("healthy")) or 0)
    row["_pooled_mesh_urls"] = pooled_urls
    row["mesh_nodes"] = pooled_list
    row["mesh_node_count"] = healthy_cnt
    name = str(row.get("name") or "")
    if healthy_cnt >= 1 and "aithermesh" not in name.lower():
        node_word = "node" if healthy_cnt == 1 else "nodes"
        row["name"] = f"AitherMesh · Aither Copilot Fusion ({healthy_cnt} {node_word} · auto-routed)"


def collapse_pooled_mesh_rows(rows: list[dict[str, Any]]) -> None:
    """In-place removal of non-current raw mesh/pooled rows absorbed by a live ``:8150`` router."""
    pooled_by_router: set[str] = set()
    for row in rows:
        if isinstance(row, dict) and row.get("_pooled_mesh_urls"):
            pooled_by_router.update(row.pop("_pooled_mesh_urls"))
    if not pooled_by_router or show_individual_mesh_nodes():
        return
    kept: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("is_current") or row.get("fusion_presets"):
            kept.append(row)
            continue
        r_slug = str(row.get("slug") or "").strip().lower()
        r_url = str(row.get("api_url") or "").strip().rstrip("/").lower()
        r_root = r_url.removesuffix("/v1")
        if r_slug.startswith("custom:mesh-") or r_slug == "llamacpp":
            continue
        if r_url and (r_url in pooled_by_router or r_root in pooled_by_router):
            continue
        kept.append(row)
    rows[:] = kept


def format_live_mesh_pool_lines(router_url: str = "http://127.0.0.1:8150") -> list[str]:
    """Return formatted ``/fusion`` status lines describing the live AitherMesh node pool."""
    try:
        from aither_cli.aither_model_roster import probe_loopback_health

        health = probe_loopback_health(router_url, timeout=1.5, force=True)
    except (ImportError, OSError, ValueError) as exc:
        logger.debug("Skipping live AitherMesh pool probe: %s", exc)
        return []
    if not isinstance(health, dict):
        return []
    raw_pooled = health.get("pooled_upstreams")
    if not isinstance(raw_pooled, list) or not raw_pooled:
        return []
    live_n = int(health.get("mesh_node_count") or 0)
    lines = [f"AitherMesh pool (:8150 · {live_n} live · auto-routed with failover):"]
    for nd in raw_pooled:
        if not isinstance(nd, dict):
            continue
        st_chip = "online" if nd.get("healthy") else "offline"
        lbl = str(nd.get("label") or "node")
        url = str(nd.get("url") or "")
        slots = f"{nd.get('free_slots', 0)}/{nd.get('slots_total', 0)} slots" if nd.get("slots_total") else ""
        lat = f"{nd.get('latency_ms', 0):.0f}ms" if nd.get("healthy") else ""
        models_preview = ", ".join(list(nd.get("models") or [])[:2])
        meta_bits = " · ".join(b for b in (st_chip, slots, lat, models_preview) if b)
        lines.append(f"  - {lbl:<16}: {url}  [{meta_bits}]")
    return lines


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _ssl_context_for_url(url: str) -> ssl.SSLContext | None:
    """Return an SSLContext for *url* (None for plain HTTP).

    Only strict loopback hostnames (127.0.0.1, localhost, ::1) relax TLS
    verification for local self-signed routers. All other HTTPS URLs strictly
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


def probe_live_fusion_router_health(timeout: float = 1.5) -> dict[str, Any]:
    """Fast loopback read of ``:8150/health`` (cached in router memory, ~5ms) for live models + exact max_ctx."""
    env_url = (os.environ.get("AITHER_ROUTER_URL") or "").strip().rstrip("/")
    if os.environ.get("PYTEST_CURRENT_TEST") and not env_url:
        return {}
    candidates = [env_url.removesuffix("/v1")] if env_url else ["https://127.0.0.1:8150", "http://127.0.0.1:8150"]
    for base in candidates:
        ctx = _ssl_context_for_url(base)
        try:
            req = urllib.request.Request(f"{base}/health", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(payload, dict):
                return payload
        except (OSError, urllib.error.URLError, ValueError, TypeError) as exc:
            logger.debug("Live Fusion %s/health probe skipped: %s", base, exc)
    return {}


def _load_saved_fusion_tiers() -> tuple[str, dict[str, str]]:
    try:
        from aither_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
    except (ImportError, OSError, ValueError, TypeError) as exc:
        logger.debug("Unable to read saved fusion tiers: %s", exc)
        return "", {}
    fcfg = cfg.get("fusion") if isinstance(cfg, dict) else None
    if not isinstance(fcfg, dict):
        return "", {}
    preset = str(fcfg.get("preset") or "").strip().lower()
    raw_tiers = fcfg.get("tiers")
    tiers = {str(k): str(v) for k, v in raw_tiers.items() if v} if isinstance(raw_tiers, dict) else {}
    return preset, tiers


def _fusion_preset_models_summary(
    mid: str,
    preset_name: str,
    saved_preset: str,
    saved_tiers: dict[str, str],
    cloud_flags: dict[str, Any],
) -> str:
    if saved_preset and preset_name == saved_preset and saved_tiers:
        tier_models = list(dict.fromkeys(v.split(":", 1)[-1] for v in saved_tiers.values() if v))
        return " + ".join(tier_models[:4])
    defaults = {
        "aither-fusion": "aitherzeal-35b-engineer-mixed · auto-routed",
        "aither-fusion-standard": "aitherzeal-35b-engineer-mixed · auto-routed",
        "aither-fusion-sovereign": "aitherbits-4b + aitherzeal-35b-engineer-mixed + aitherapex-284b",
        "aither-fusion-balanced": "aitherzeal-35b-engineer-mixed + deepseek-flash / gemini-4-neon",
        "aither-fusion-max": "deepseek-flash + claude-opus-5-5 + gemini-4-hydrogen",
        "aither-fusion-fast": "aitherbits-4b-v3-omni",
        "aither-fusion-hybrid-deepseek": (
            "aitherbits-4b + deepseek-flash"
            if cloud_flags.get("deepseek")
            else "aitherbits-4b + deepseek-v4-flash-ptq1"
        ),
    }
    return defaults.get(mid, "aitherbits-4b + gemini-4-neon")


def build_live_copilot_fusion_picker_models(
    *,
    preset_specs: tuple[tuple[str, str, str], ...],
    configure_action: str,
    readiness_fn: Any,
    format_ctx_short_fn: Any,
    format_loaded_entry_fn: Any,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Build Aither Copilot Fusion picker rows enriched with live ``:8150/health`` models and context limits."""
    try:
        from aither_cli.aither_connect import get_fusion_provider_status

        statuses = get_fusion_provider_status()
    except (ImportError, OSError, ValueError, TypeError) as exc:
        logger.debug("Fusion provider status lookup skipped: %s", exc)
        statuses = {}

    health = probe_live_fusion_router_health()
    pooled_upstreams = [u for u in (health.get("pooled_upstreams") or []) if isinstance(u, dict) and u.get("healthy")]
    cloud_flags = health.get("cloud_providers") if isinstance(health.get("cloud_providers"), dict) else {}
    has_1m_closer = any(bool(cloud_flags.get(k)) for k in ("deepseek", "google_ultra_oauth", "gemini", "openrouter"))
    max_local_ctx = max((int(u.get("max_ctx") or 0) for u in pooled_upstreams), default=262144) or 262144

    live_model_ctx: dict[str, int] = {}
    for u in pooled_upstreams:
        u_ctx = int(u.get("max_ctx") or 0)
        for m in u.get("models") or ():
            mid_s = str(m or "").strip()
            if mid_s and mid_s != "default" and u_ctx > live_model_ctx.get(mid_s, 0):
                live_model_ctx[mid_s] = u_ctx

    saved_preset, saved_tiers = _load_saved_fusion_tiers()
    entries: list[str] = []
    meta: dict[str, dict[str, Any]] = {}
    for mid, preset_name, _badge in preset_specs:
        if mid == "aither-fusion-fast":
            ctx_len = 262144
        else:
            # All non-fast virtual Fusion aliases are backed by 1M AitherZeal-35B / 1M closers.
            ctx_len = max(1048576, max_local_ctx) if (has_1m_closer or not pooled_upstreams or max_local_ctx >= 1048576) else max_local_ctx
        ctx_tag = format_ctx_short_fn(ctx_len) or "1M"
        models_summary = _fusion_preset_models_summary(mid, preset_name, saved_preset, saved_tiers, cloud_flags)
        ready_override = (
            mid in ("aither-fusion", "aither-fusion-standard", "aither-fusion-sovereign", "aither-fusion-balanced", "aither-fusion-fast")
            or (mid == "aither-fusion-hybrid-deepseek" and (cloud_flags.get("deepseek") or "deepseek-v4-flash-ptq1" in live_model_ctx))
            or (mid in ("aither-fusion-hybrid-neon", "aither-fusion-max") and has_1m_closer)
        )
        readiness = "✓ ready" if ready_override else readiness_fn(preset_name, statuses, model_id=mid)
        full_badge = f"{ctx_tag} · {models_summary} · {readiness}" if readiness else f"{ctx_tag} · {models_summary}"
        label = f"{mid}  [{full_badge}]"
        entries.append(label)
        info = {
            "id": mid,
            "fusion_preset": preset_name,
            "context_length": ctx_len,
            "kv_quant": "tq2",
            "aitherkvcache": True,
            "reasoning": True,
            "status": "fusion_preset",
        }
        meta[label] = info
        meta[mid] = info

    seen_ids = set(meta.keys())
    for raw_mid, ctx_val in live_model_ctx.items():
        if raw_mid in seen_ids:
            continue
        label = format_loaded_entry_fn(raw_mid, ctx=ctx_val or None)
        entries.append(label)
        info = {"id": raw_mid, "context_length": ctx_val or 131072, "reasoning": True, "status": "loaded"}
        meta[label] = info
        meta[raw_mid] = info
        seen_ids.add(raw_mid)

    entries.append(configure_action)
    meta[configure_action] = {
        "id": configure_action,
        "is_action": True,
        "action": "fusion_configure",
        "reasoning": False,
        "fast": False,
        "status": "action",
    }
    return entries, meta
