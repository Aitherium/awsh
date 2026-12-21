"""Unified AitherMesh provider pooling for ``/model`` and ``/fusion``.

When a live AitherMesh / Copilot Fusion Router (``:8150``) is running and pooling
local + enrolled AitherMesh nodes, Screen 1 of ``/model`` displays ONE unified
AitherMesh provider instead of spamming individual ``host:port`` rows.

Power users who want individual raw mesh node rows can opt in via ``config.yaml``::

    mesh:
      show_individual_nodes: true
"""

from __future__ import annotations

import logging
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
