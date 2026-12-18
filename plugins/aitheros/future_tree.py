"""Stdlib-only ANSI/Unicode Branch Pruning Tree renderer for empirical futures."""

from __future__ import annotations

import os
from typing import Any

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_CYAN = "\033[36m"
_MAGENTA = "\033[35m"


def _paint(text: str, *codes: str, use_ansi: bool) -> str:
    if not use_ansi or not codes:
        return text
    return f"{''.join(codes)}{text}{_RESET}"


def _prob_bar(prob: float, width: int = 6) -> str:
    clamped = max(0.0, min(1.0, float(prob)))
    filled = int(round(clamped * width))
    return ("█" * filled) + ("░" * (width - filled))


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _short_items(items: Any, limit: int = 3, max_chars: int = 120) -> list[str]:
    if not isinstance(items, (list, tuple)):
        return []
    out: list[str] = []
    for raw in items[:limit]:
        s = str(raw).strip()
        if not s:
            continue
        if len(s) > max_chars:
            s = s[: max_chars - 1] + "…"
        out.append(s)
    return out


def _render_node(
    node: dict[str, Any],
    *,
    prefix: str,
    is_last: bool,
    recommended_ids: set[str],
    use_ansi: bool,
    lines: list[str],
) -> None:
    connector = "└── " if is_last else "├── "
    child_prefix = prefix + ("    " if is_last else "│   ")

    nid = str(node.get("id") or node.get("future_id") or "future")
    title = str(node.get("title") or "").strip()
    verdict = str(node.get("verdict") or "HYPOTHESIZED_ONLY").strip().upper()
    microsec = str(node.get("microsec_verdict") or "").strip().upper()
    is_blocked = verdict == "REJECTED_MICROSEC" or microsec == "BLOCK"
    is_pruned_voi = verdict == "PRUNED_LOW_VOI"
    is_pass = verdict == "VERIFIED_PASS"
    is_failed = verdict in ("TESTED_FAILED", "FAILED", "ERROR")
    is_winner = nid in recommended_ids and not is_blocked and not is_pruned_voi

    if is_blocked:
        badge = _paint("[BLOCK]", _BOLD, _RED, use_ansi=use_ansi) + " " + _paint("REJECTED_MICROSEC", _RED, use_ansi=use_ansi)
    elif is_pruned_voi:
        badge = _paint("PRUNED_LOW_VOI", _DIM, _YELLOW, use_ansi=use_ansi)
    elif is_pass:
        badge = _paint("VERIFIED_PASS", _BOLD, _GREEN, use_ansi=use_ansi)
        if is_winner:
            badge += " " + _paint("★ WINNER", _BOLD, _GREEN, use_ansi=use_ansi)
    elif is_failed:
        badge = _paint("TESTED_FAILED", _YELLOW, use_ansi=use_ansi)
    else:
        badge = _paint(verdict, _CYAN, use_ansi=use_ansi)

    prior = _to_float(node.get("prior_prob"))
    posterior = _to_float(node.get("posterior_prob"))
    voi = _to_float(node.get("voi_score") if node.get("voi_score") is not None else node.get("voi"))

    prob_seg = ""
    if prior is not None or posterior is not None:
        p0 = prior if prior is not None else 0.0
        p1 = posterior if posterior is not None else p0
        bar = _prob_bar(p1, width=6)
        delta = p1 - p0
        bar_color = _GREEN if is_pass else (_RED if is_blocked else (_DIM if is_pruned_voi else _CYAN))
        prob_seg = f" {_paint(bar, bar_color, use_ansi=use_ansi)} {p0:.2f}→{p1:.2f} ({delta:+.2f})"
    if voi is not None:
        prob_seg += f" voi={voi:.2f}"

    cache_seg = ""
    if node.get("cache_hit"):
        cache_seg = " " + _paint("⚡ cached", _BOLD, _MAGENTA, use_ansi=use_ansi)

    label = _paint(nid, _BOLD, use_ansi=use_ansi)
    if title and title != nid:
        label += f" ({title[:60]})"

    lines.append(f"{prefix}{connector}{label} {badge}{prob_seg}{cache_seg}")

    worked = _short_items(node.get("what_worked"))
    failed = _short_items(node.get("what_failed"))
    if worked:
        w_text = "; ".join(worked)
        lines.append(f"{child_prefix}{_paint('+', _GREEN, use_ansi=use_ansi)} worked: {w_text}")
    if failed:
        f_text = "; ".join(failed)
        lines.append(f"{child_prefix}{_paint('-', _RED, use_ansi=use_ansi)} failed: {f_text}")

    children = node.get("children")
    if isinstance(children, list) and children:
        dict_children = [c for c in children if isinstance(c, dict)]
        for idx, child in enumerate(dict_children):
            _render_node(
                child,
                prefix=child_prefix,
                is_last=idx == len(dict_children) - 1,
                recommended_ids=recommended_ids,
                use_ansi=use_ansi,
                lines=lines,
            )


def render_future_pruning_tree(dossier: dict[str, Any], *, use_ansi: bool | None = None) -> str:
    """Render an empirical futures dossier or MCTS pruning tree as an ANSI/Unicode tree."""
    if not isinstance(dossier, dict):
        return ""
    ansi = (not bool(os.environ.get("NO_COLOR"))) if use_ansi is None else bool(use_ansi)

    goal = str(dossier.get("goal") or "empirical future verification").strip()
    plane = str(dossier.get("wm_plane") or dossier.get("plane") or "local").strip()
    latency = _to_float(dossier.get("latency_ms"))
    rec_id = str(dossier.get("recommended_id") or "").strip()
    rec_path_raw = dossier.get("recommended_path")
    rec_path = [str(x) for x in rec_path_raw] if isinstance(rec_path_raw, list) else []

    recommended_ids: set[str] = set()
    if rec_id:
        recommended_ids.add(rec_id)
    for item in rec_path:
        if item:
            recommended_ids.add(item)

    nodes_raw = dossier.get("tree") if isinstance(dossier.get("tree"), list) and dossier.get("tree") else dossier.get("futures")
    nodes = [n for n in (nodes_raw or []) if isinstance(n, dict)]

    meta_parts = [f"plane={plane}"]
    if latency is not None:
        meta_parts.append(f"latency={latency:.1f}ms")
    imagined = dossier.get("total_imagined") if dossier.get("total_imagined") is not None else dossier.get("imagined_count", len(nodes))
    tested = dossier.get("empirically_tested") if dossier.get("empirically_tested") is not None else dossier.get("tested_count")
    blocked = dossier.get("pruned_microsec") if dossier.get("pruned_microsec") is not None else dossier.get("blocked_count")
    pruned_voi = dossier.get("pruned_low_voi")
    meta_parts.append(f"imagined={imagined}")
    if tested is not None:
        meta_parts.append(f"tested={tested}")
    if blocked:
        meta_parts.append(f"blocked={blocked}")
    if pruned_voi:
        meta_parts.append(f"pruned_voi={pruned_voi}")

    header_badge = ""
    if dossier.get("cache_hit") or any(bool(n.get("cache_hit")) for n in nodes):
        header_badge = " " + _paint("⚡ cached", _BOLD, _MAGENTA, use_ansi=ansi)

    lines: list[str] = [
        f"{_paint('Future Pruning Tree', _BOLD, _CYAN, use_ansi=ansi)} — {goal}{header_badge}",
        _paint("  " + " | ".join(meta_parts), _DIM, use_ansi=ansi),
    ]

    for idx, node in enumerate(nodes):
        _render_node(
            node,
            prefix="  ",
            is_last=idx == len(nodes) - 1,
            recommended_ids=recommended_ids,
            use_ansi=ansi,
            lines=lines,
        )

    if rec_path:
        path_s = " → ".join(rec_path)
        lines.append(f"  {_paint('Winner path:', _BOLD, _GREEN, use_ansi=ansi)} {path_s}")
    elif rec_id:
        lines.append(f"  {_paint('Winner:', _BOLD, _GREEN, use_ansi=ansi)} {rec_id}")

    return "\n".join(lines)
