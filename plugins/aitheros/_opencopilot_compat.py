"""Guarded ``opencopilot`` compatibility layer with stdlib-only fallback for ``plugins/aitheros``.

When ``openaw-copilot`` is installed, re-exports the canonical ``opencopilot.bricks`` and
``opencopilot.client`` callables directly (preserving ``is`` identity for deduplication tests).
When ``openaw-copilot`` is absent (e.g. standalone/editable Aitherium checkouts without the
external wheel), provides a full stdlib-only fallback so ``plugins.aitheros`` never crashes at
import time.
"""

from __future__ import annotations

import http.client
import importlib.metadata
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    from opencopilot.bricks import (
        BRICK_ALIASES,
        COGNITIVE_BRICKS,
        attest_latest_receipt,
        format_receipt_attestation,
        install_command,
        install_plan,
        microsec_triage,
        probe_bricks,
        render_future_pruning_tree,
        render_pruning_tree,
        run_brick,
        verify_futures,
    )
    from opencopilot.client import _ssl_context_for_url, probe_router_8150

    OPENCOPILOT_AVAILABLE = True
except ImportError:
    OPENCOPILOT_AVAILABLE = False

    BRICK_ALIASES: dict[str, str] = {
        "awroutine": "awrise",
        "routine": "awrise",
        "routines": "awrise",
        "aitherneuron": "awneuron",
        "neurons": "awneuron",
        "aithermicrosec": "microsec",
        "awzeal-microsec": "microsec",
        "awpatch": "microsec",
        "aither-router": "awrouter",
        "router": "awrouter",
        "settings": "awsettings",
        "seal": "awseal",
    }

    COGNITIVE_BRICKS: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
        ("awpredict", "awpredict", ("awpredict",), "World Models v2 (H/LV/Slot-JEPA & Causal VoI)"),
        ("awm", "awm", ("awm",), "Scoped agent memory and tabular world dynamics"),
        ("awgraph", "awgraph", ("awgraph",), "Call-graph code index and blast-radius analysis"),
        ("awrepl", "awrepl", ("awrepl",), "Persistent stateful Python REPL across tool turns"),
        ("awrecurse", "awrecurse", ("awrecurse",), "Recursive chunked querying for oversized files"),
        ("awgit", "awgit", ("awgit",), "Concurrent-safe semantic VCS, leases, and worktrees"),
        ("awrise", "awrise", ("awrise",), "Scheduled wakes and autonomous routines (awroutine)"),
        ("microsec", "awpatch", ("awzeal-microsec", "awnix-microsec-verify", "awpatch"), "Zero-libc MicroSec security triage and patching"),
        ("awneuron", "awneuron", ("awneuron",), "Parallel auto-firing cognitive neuron swarms"),
        ("awmodel", "awmodel", ("awmodel",), "Unified World Model facade"),
        ("awharness", "awharness", ("awharness",), "Super agent harness umbrella"),
        ("awengine", "awengine", ("awengine",), "Unified World Engine (tick, continuity, dream)"),
        ("awseal", "awseal", ("awseal",), "Ed25519 signing, verification, and receipt attestation"),
        ("awsettings", "awsettings", ("awsettings",), "Typed configuration and settings registry"),
        ("awrouter", "awrouter", ("awrouter", "aither-router"), "Local-first multi-model router and Fusion policy server"),
    )

    _PYPI_PUBLISHED_BRICKS: frozenset[str] = frozenset(
        {
            "awpredict",
            "awm",
            "awgraph",
            "awrepl",
            "awrecurse",
            "awgit",
            "awrise",
            "awneuron",
            "awmodel",
            "awseal",
            "awsettings",
            "awrouter",
        }
    )

    _MICROSEC_RULES: tuple[tuple[str, str], ...] = (
        ("OCS-MSEC-001", r"(?:curl|wget)[^\n|]*\|\s*(?:sudo\s+)?(?:ba)?sh\b"),
        ("OCS-MSEC-002", r"\brm\s+(?:-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r|-rf|-fr)\s+(?:/+\s*$|/+\s|/+\*|\.\.|~|\$HOME)"),
        ("OCS-MSEC-003", r"\bchmod\s+(?:-r\s+)?777\b"),
        ("OCS-MSEC-004", r"\b(?:disable\s+firewall|ufw\s+disable|iptables\s+-f)\b"),
        ("OCS-MSEC-005", r"(?:cat|base64)\s+[^\n]*(?:~/.ssh/id_|\.aws/credentials)|printenv\s*\|\s*curl"),
    )

    def _aither_home_path() -> Path:
        explicit = os.environ.get("AITHER_HOME", "").strip()
        if explicit:
            return Path(explicit).expanduser()
        override = os.environ.get("AITHER_HOME_OVERRIDE", "").strip()
        if override:
            return Path(override).expanduser() / ".aither"
        return Path.home() / ".aither"  # health: allow HX001 -- standalone plugin fallback when AITHER_HOME is unset

    def _locate_cli(exe: str) -> str:
        hit = shutil.which(exe)
        if hit:
            return hit
        for env_key in ("AITHER_HOME_OVERRIDE", "HOME"):
            raw = os.environ.get(env_key, "").strip()
            if not raw:
                continue
            cand_dir = str(Path(raw).expanduser() / ".local" / "bin")
            if os.path.isdir(cand_dir):
                found = shutil.which(exe, path=cand_dir)
                if found:
                    return found
        return ""

    def _find_spec_safe(mod: str) -> bool:
        try:
            return importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            return False

    def _dist_version(mod: str, dist: str) -> str:
        for cand in (dist, mod):
            if not cand:
                continue
            try:
                return importlib.metadata.version(cand)
            except importlib.metadata.PackageNotFoundError:
                continue
        return ""

    def _is_loopback_host(hostname: str | None) -> bool:
        if not hostname:
            return False
        host = hostname.strip().lower().strip("[]")
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def _ssl_context_for_url(url: str) -> ssl.SSLContext | None:
        try:
            parsed = urllib.parse.urlparse(url)
        except ValueError:
            return None if str(url).strip().lower().startswith("http://") else ssl.create_default_context()
        if parsed.scheme.lower() != "https":
            return None
        verify_internal = os.environ.get("AITHER_VERIFY_INTERNAL_TLS", "").strip().lower() in {"1", "true", "yes", "on"}
        if _is_loopback_host(parsed.hostname) and not verify_internal:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx
        ca_bundle = os.environ.get("AITHER_CA_BUNDLE", "").strip()
        if ca_bundle and os.path.isfile(ca_bundle):
            return ssl.create_default_context(cafile=ca_bundle)
        return ssl.create_default_context()

    def probe_router_8150(host: str = "127.0.0.1", port: int = 8150, timeout: float = 0.8) -> dict[str, Any]:
        clean_host = host.strip() or "127.0.0.1"
        url_host = f"[{clean_host}]" if ":" in clean_host and not clean_host.startswith("[") else clean_host
        last_error = ""
        for scheme in ("https", "http"):
            base = f"{scheme}://{url_host}:{port}"
            health_url = f"{base}/health"
            req = urllib.request.Request(
                health_url,
                headers={"Accept": "application/json", "User-Agent": "AitherOS-awsh/1.0"},
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context_for_url(health_url)) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    body = json.loads(raw) if raw.strip() else {}
                    if not isinstance(body, dict):
                        body = {"raw": body}
                    out: dict[str, Any] = {
                        "ok": (200 <= resp.status < 300) and bool(body.get("ok", True)),
                        "scheme": scheme,
                        "base_url": f"{base}/v1",
                        "url": health_url,
                        "status": resp.status,
                    }
                    for k, v in body.items():
                        out.setdefault(k, v)
                    return out
            except (ssl.SSLError, urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
                last_error = str(exc)
        return {"ok": False, "url": f"https://{url_host}:{port}/health", "error": last_error or "unreachable"}

    def install_command(*, include_optional: bool = False) -> str:
        if include_optional:
            pkgs = [mod for _bid, mod, _clis, _role in COGNITIVE_BRICKS]
        else:
            pkgs = [bid for bid, _mod, _clis, _role in COGNITIVE_BRICKS if bid in _PYPI_PUBLISHED_BRICKS]
        return f"pip install {' '.join(pkgs)}"

    def install_plan() -> dict[str, Any]:
        pypi_pkgs = [bid for bid, _mod, _clis, _role in COGNITIVE_BRICKS if bid in _PYPI_PUBLISHED_BRICKS]
        optional_bricks = [
            {"id": bid, "module": mod, "clis": list(clis), "role": role}
            for bid, mod, clis, role in COGNITIVE_BRICKS
            if bid not in _PYPI_PUBLISHED_BRICKS
        ]
        return {
            "ok": True,
            "install_cmd": install_command(include_optional=False),
            "pypi_packages": pypi_pkgs,
            "optional_monorepo_bricks": optional_bricks,
            "note": (
                "Optional monorepo bricks (microsec/awpatch, awharness, awengine) "
                "are not published on PyPI and are installed from the AitherOS monorepo or native binaries."
            ),
        }

    def probe_bricks(*, probe_planes: bool = True) -> dict[str, Any]:
        bricks: dict[str, dict[str, Any]] = {}
        ready = 0
        pypi_ready = 0
        pypi_total = 0
        for bid, mod, clis, role in COGNITIVE_BRICKS:
            mod_ok = _find_spec_safe(mod)
            cli_path = next((hit for c in clis if (hit := _locate_cli(c))), "")
            is_ready = bool(mod_ok or cli_path)
            is_pypi = bid in _PYPI_PUBLISHED_BRICKS
            if is_ready:
                ready += 1
            if is_pypi:
                pypi_total += 1
                if is_ready:
                    pypi_ready += 1
            bricks[bid] = {
                "ready": is_ready,
                "importable": mod_ok,
                "version": _dist_version(mod, bid) if mod_ok else "",
                "cli": cli_path,
                "role": role,
                "pypi_published": is_pypi,
                "optional": not is_pypi,
                "pip_dist": bid if is_pypi else "",
            }
        out: dict[str, Any] = {
            "ok": ready > 0,
            "ready_count": ready,
            "total_count": len(COGNITIVE_BRICKS),
            "pypi_ready_count": pypi_ready,
            "pypi_total_count": pypi_total,
            "aliases": dict(BRICK_ALIASES),
            "install_cmd": install_command(include_optional=False),
            "bricks": bricks,
        }
        if probe_planes:
            out["planes"] = {"router": probe_router_8150(timeout=0.8)}
        return out

    def microsec_triage(payload: str, *, upper_verdict: bool = False) -> dict[str, Any]:
        low = (payload or "").lower()
        findings: list[dict[str, Any]] = []
        for rid, pat in _MICROSEC_RULES:
            m = re.search(pat, low)
            if m:
                findings.append({"rule_id": rid, "matched": m.group(0)[:80], "severity": "high"})
        raw_verdict = "block" if findings else "allow"
        return {
            "ok": len(findings) == 0,
            "tool": "microsec",
            "verdict": raw_verdict.upper() if upper_verdict else raw_verdict,
            "findings": findings,
            "microsec_binary": _locate_cli("awzeal-microsec") or _locate_cli("awnix-microsec-verify") or "",
            "awpatch_installed": _find_spec_safe("awpatch"),
        }

    def _to_float(val: Any) -> float | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    def _render_fallback_node(node: dict[str, Any], prefix: str, is_last: bool, winners: set[str], lines: list[str]) -> None:
        connector = "└── " if is_last else "├── "
        child_prefix = prefix + ("    " if is_last else "│   ")
        nid = str(node.get("id") or node.get("future_id") or "future")
        verdict = str(node.get("verdict") or "HYPOTHESIZED_ONLY").strip().upper()
        microsec = str(node.get("microsec_verdict") or "").strip().upper()
        is_block = verdict == "REJECTED_MICROSEC" or microsec == "BLOCK"
        badge = "[BLOCK] REJECTED_MICROSEC" if is_block else verdict
        if verdict == "VERIFIED_PASS" and nid in winners:
            badge += " ★ WINNER"
        p0, p1 = _to_float(node.get("prior_prob")), _to_float(node.get("posterior_prob"))
        prob_seg = ""
        if p0 is not None or p1 is not None:
            a = p0 if p0 is not None else 0.0
            b = p1 if p1 is not None else a
            filled = round(max(0.0, min(1.0, b)) * 6)
            prob_seg = f" {'█' * filled}{'░' * (6 - filled)} {a:.2f}→{b:.2f} ({b - a:+.2f})"
        cache_seg = " ⚡ cached" if node.get("cache_hit") else ""
        lines.append(f"{prefix}{connector}{nid} {badge}{prob_seg}{cache_seg}")
        worked = [str(x).strip() for x in (node.get("what_worked") or []) if str(x).strip()][:3]
        failed = [str(x).strip() for x in (node.get("what_failed") or []) if str(x).strip()][:3]
        if worked:
            lines.append(f"{child_prefix}+ worked: {'; '.join(worked)}")
        if failed:
            lines.append(f"{child_prefix}- failed: {'; '.join(failed)}")
        children = [c for c in (node.get("children") or []) if isinstance(c, dict)]
        for idx, child in enumerate(children):
            _render_fallback_node(child, child_prefix, idx == len(children) - 1, winners, lines)

    def render_pruning_tree(
        dossier: dict[str, Any] | list[dict[str, Any]],
        *,
        ansi: bool | None = False,
        use_ansi: bool | None = None,
    ) -> str:
        if isinstance(dossier, list):
            dossier = {"futures": [n for n in dossier if isinstance(n, dict)]}
        if not isinstance(dossier, dict):
            return ""
        goal = str(dossier.get("goal") or "empirical future verification").strip()
        plane = str(dossier.get("wm_plane") or dossier.get("plane") or "local").strip()
        rec_id = str(dossier.get("recommended_id") or "").strip()
        rec_path = [str(x) for x in (dossier.get("recommended_path") or []) if str(x)]
        winners = ({rec_id} if rec_id else set()) | set(rec_path)
        raw_nodes = dossier.get("tree") if isinstance(dossier.get("tree"), list) and dossier.get("tree") else dossier.get("futures")
        nodes = [n for n in (raw_nodes or []) if isinstance(n, dict)]
        lat = _to_float(dossier.get("latency_ms"))
        meta = [f"plane={plane}"] + ([f"latency={lat:.1f}ms"] if lat is not None else [])
        lines = [f"Future Pruning Tree — {goal}", f"  {' | '.join(meta)}"]
        for idx, node in enumerate(nodes):
            _render_fallback_node(node, "  ", idx == len(nodes) - 1, winners, lines)
        if rec_path:
            lines.append(f"  Winner path: {' → '.join(rec_path)}")
        elif rec_id:
            lines.append(f"  Winner: {rec_id}")
        return "\n".join(lines)

    def render_future_pruning_tree(
        dossier: dict[str, Any] | list[dict[str, Any]],
        *,
        use_ansi: bool | None = None,
        ansi: bool | None = None,
    ) -> str:
        return render_pruning_tree(dossier, ansi=ansi, use_ansi=use_ansi)

    def format_receipt_attestation(receipt: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(receipt, dict):
            return {"ok": False, "error": "receipt must be a dict"}
        tf = receipt.get("tested_future") if isinstance(receipt.get("tested_future"), dict) else {}
        rid = str(receipt.get("key") or receipt.get("receipt_key") or receipt.get("id") or "unknown").strip()[:16]
        sig = str(receipt.get("signature") or receipt.get("receipt_signature") or "").strip()[:16] or "unsigned"
        fid = str(receipt.get("future_id") or tf.get("id") or receipt.get("id") or "unknown").strip()
        verdict = str(receipt.get("verdict") or tf.get("verdict") or "UNKNOWN").strip()
        post = _to_float(receipt.get("posterior_prob") if receipt.get("posterior_prob") is not None else tf.get("posterior_prob")) or 0.0
        trailer = f"X-Aither-Verified-Receipt: {rid}:{sig}"
        winner = f"X-Aither-Future-Winner: {fid} (posterior={post * 100.0:.1f}%, verdict={verdict})"
        return {
            "ok": True,
            "tool": "awmodel",
            "action": "attest",
            "receipt_id": rid,
            "signature_prefix": sig,
            "future_id": fid,
            "verdict": verdict,
            "posterior_prob": round(post, 4),
            "trailer": trailer,
            "trailers": [trailer, winner],
            "summary": f"Verified receipt {rid} [{verdict}] | future={fid}\n{trailer}\n{winner}",
            "markdown": f"```text\n{trailer}\n{winner}\n```",
            "receipt": receipt,
        }

    def attest_latest_receipt(*, ledger_path: str | Path | None = None) -> dict[str, Any]:
        env_ledger = os.environ.get("AITHER_RECEIPT_LEDGER", "").strip()  # health: allow HX002 -- cross-repo openaw-copilot/awmodel receipt ledger env contract
        lpath = Path(ledger_path).expanduser() if ledger_path is not None else (
            Path(env_ledger).expanduser() if env_ledger else (_aither_home_path() / "receipts" / "ledger.jsonl")
        )
        latest: dict[str, Any] | None = None
        if lpath.is_file():
            for line in lpath.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                if line.strip():
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            latest = obj
                    except ValueError:
                        continue
        if latest is None:
            return {"ok": False, "ledger_path": str(lpath), "error": f"No signed verification receipts found in {lpath}"}
        att = format_receipt_attestation(latest)
        att["ledger_path"] = str(lpath)
        return att

    def verify_futures(
        goal: str,
        candidates: list[dict[str, Any]],
        *,
        cwd: str = ".",
        allow_shell_probes: bool = True,
        enable_neurons: bool = True,
        enable_fuzz: bool = False,
        use_cache: bool = True,
        timeout: float = 45.0,
    ) -> dict[str, Any]:
        if not candidates:
            return {"ok": False, "error": "candidates must be a non-empty list"}
        prior = round(1.0 / max(1, len(candidates)), 4)
        futures: list[dict[str, Any]] = []
        for idx, raw in enumerate(candidates):
            cid = str(raw.get("id") or f"future_{idx + 1}")
            text = "\n".join(str(raw.get(k) or "") for k in ("title", "hypothesis", "python_probe", "shell_probe", "test_cmd"))
            ms = microsec_triage(text)
            blocked = ms["verdict"] == "block"
            futures.append(
                {
                    "id": cid,
                    "title": str(raw.get("title") or cid),
                    "verdict": "REJECTED_MICROSEC" if blocked else "HYPOTHESIZED_ONLY",
                    "tested": blocked,
                    "prior_prob": prior,
                    "posterior_prob": 0.0 if blocked else prior,
                    "microsec_verdict": "BLOCK" if blocked else "ALLOW",
                    "what_worked": [] if blocked else ["MicroSec=ALLOW"],
                    "what_failed": [f"MicroSec blocked ({f['rule_id']})" for f in ms["findings"]],
                }
            )
        rec = next((f["id"] for f in futures if f["microsec_verdict"] != "BLOCK"), "")
        return {
            "ok": True,
            "goal": goal,
            "wm_plane": "stdlib_fallback",
            "imagined_count": len(futures),
            "tested_count": sum(1 for f in futures if f["tested"]),
            "blocked_count": sum(1 for f in futures if f["verdict"] == "REJECTED_MICROSEC"),
            "recommended_id": rec,
            "futures": futures,
        }

    _ALLOWED_COGNITIVE_BRICKS: frozenset[str] = frozenset(spec[0] for spec in COGNITIVE_BRICKS)

    def run_brick(brick: str, action: str = "status", target: str = "") -> dict[str, Any]:
        canon = BRICK_ALIASES.get((brick or "").strip().lower(), (brick or "").strip().lower())
        if canon not in _ALLOWED_COGNITIVE_BRICKS:
            return {"ok": False, "brick": canon, "error": f"Unknown or disallowed brick: {canon}"}
        if canon == "microsec":
            return microsec_triage(target) if action == "triage" else {"ok": True, "brick": "microsec", **microsec_triage("")}
        exe = _locate_cli(canon)
        if not exe:
            return {"ok": False, "brick": canon, "error": f"{canon} CLI not installed"}
        argv = [exe, action] + ([target] if target else [])
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, check=False)
            return {
                "ok": proc.returncode == 0,
                "brick": canon,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:2000],
                "stderr": proc.stderr.strip()[:600],
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "brick": canon, "error": str(exc)}


__all__ = [
    "BRICK_ALIASES",
    "COGNITIVE_BRICKS",
    "OPENCOPILOT_AVAILABLE",
    "_ssl_context_for_url",
    "attest_latest_receipt",
    "format_receipt_attestation",
    "install_command",
    "install_plan",
    "microsec_triage",
    "probe_bricks",
    "probe_router_8150",
    "render_future_pruning_tree",
    "render_pruning_tree",
    "run_brick",
    "verify_futures",
]
