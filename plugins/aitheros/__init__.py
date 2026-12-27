"""AitherOS thin-orchestrator plugin for Aither v1.0+ (stdlib-only).

Registers 5 low-token orchestration tools under toolset ``aitheros`` so Aither can
run as a fast, $0-cloud local dispatcher driving Aither, awdk, AitherOS Fusion,
Genesis, and Aitherium without dumping 60+ raw MCP schemas into local context.
"""

from __future__ import annotations

import ast
import importlib.util
import ipaddress
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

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
    run_brick,
    verify_futures,
)
from opencopilot.client import _ssl_context_for_url, probe_router_8150

_MESH_NET = ipaddress.ip_network("100.64.0.0/10")
_USER_AGENT = "AitherOS-awsh/1.0"
_PROBE_CACHE: dict[str, tuple[float, str]] = {}
_PROBE_TTL_S = 60.0


def _aither_home_dir() -> str:
    override = os.environ.get("AITHER_HOME_OVERRIDE", "").strip()
    if override:
        return os.path.join(os.path.expanduser(override), ".aither")
    return os.path.expanduser("~/.aither")


def _read_aither_json_cfg() -> dict[str, Any]:
    """Read ``~/.aither/config.json`` safely (stdlib-only)."""
    p = os.path.join(_aither_home_dir(), "config.json")
    if not os.path.isfile(p):
        return {}
    try:
        data = json.loads(open(p, encoding="utf-8-sig").read())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _read_shell_yaml_cfg() -> dict[str, str]:
    """Read ``~/.aither/shell.yaml`` key/value entries safely (stdlib-only)."""
    p = os.path.join(_aither_home_dir(), "shell.yaml")
    if not os.path.isfile(p):
        return {}
    out: dict[str, str] = {}
    try:
        for raw in open(p, encoding="utf-8-sig", errors="ignore"):
            stripped = raw.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            k, v = stripped.split(":", 1)
            out[k.strip()] = v.strip().strip("'\"")
    except Exception:
        return {}
    return out


def _valid_bearer_token(val: Any) -> str:
    tok = str(val or "").strip()
    if not tok or tok.startswith("aither_root_local"):
        return ""
    return tok


def _resolve_aither_bearer(
    env_keys: tuple[str, ...] = (
        "AITHER_AUTH_TOKEN",
        "AITHER_ACCESS_TOKEN",
        "AITHER_GATEWAY_TOKEN",
        "AITHER_API_KEY",
        "AITHER_LOCAL_TOKEN",
    ),
    *,
    include_gateway_token_file: bool = False,
) -> str:
    for k in env_keys:
        tok = _valid_bearer_token(os.environ.get(k, ""))
        if tok:
            return tok

    aither_dir = _aither_home_dir()
    sb_path = os.path.join(aither_dir, "session-bearer")
    if os.path.isfile(sb_path):
        try:
            tok = _valid_bearer_token(open(sb_path, encoding="utf-8-sig").read())
            if tok:
                return tok
        except Exception:
            pass

    auth_path = os.path.join(aither_dir, "auth.json")
    if os.path.isfile(auth_path):
        try:
            d = json.loads(open(auth_path, encoding="utf-8-sig").read())
            if isinstance(d, dict):
                profs = d.get("profiles") if isinstance(d.get("profiles"), dict) else {}
                active = d.get("active_profile")
                order: list[Any] = []
                if isinstance(active, str) and active != "local":
                    order.append(active)
                for k in ("access_token", "token", "gateway_token", "api_key", "bearer"):
                    tok = _valid_bearer_token(d.get(k))
                    if tok:
                        return tok
                order.extend([
                    "portal",
                    "cloud",
                    "local",
                    "api.aitherium.com",
                    "idp.aitherium.com",
                    "mcp.aitherium.com",
                    "gateway.aitherium.com",
                ])
                order.extend(list(profs.keys()))
                for pname in order:
                    pobj = profs.get(pname) if isinstance(pname, str) else None
                    if isinstance(pobj, dict):
                        for k in ("access_token", "token", "gateway_token", "api_key", "bearer"):
                            tok = _valid_bearer_token(pobj.get(k))
                            if tok:
                                return tok
        except Exception:
            pass

    cfg = _read_aither_json_cfg()
    for k in ("api_key", "access_token", "token"):
        tok = _valid_bearer_token(cfg.get(k))
        if tok:
            return tok

    if include_gateway_token_file:
        gw_tok_path = os.path.join(aither_dir, "gateway_token")
        if os.path.isfile(gw_tok_path):
            try:
                tok = _valid_bearer_token(open(gw_tok_path, encoding="utf-8-sig").read())
                if tok:
                    return tok
            except Exception:
                pass
    return ""


def _read_tui_plugin_cfg() -> dict[str, Any]:
    """Read plugins.aitheros.{gateway_url,mcp_url} from active awsh-tui config.yaml (stdlib-only)."""
    from plugins.aitheros._cfg_helpers import read_tui_plugin_cfg

    return read_tui_plugin_cfg()


def _cloud_auth_bearer() -> str:
    return _resolve_aither_bearer(
        ("AITHER_AUTH_TOKEN", "AITHER_ACCESS_TOKEN", "AITHER_GATEWAY_TOKEN", "AITHER_API_KEY", "AITHER_LOCAL_TOKEN"),
        include_gateway_token_file=False,
    )


def _probe_ok(url: str, timeout: float = 0.8) -> bool:
    try:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
        )
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context(url)) as resp:
            return resp.status == 200
    except Exception:
        return False


def _fleet_peer_hosts() -> list[tuple[str, str]]:
    """Return [(node_id, host), ...] from local user-enrolled ~/.aither/fleet_nodes.json (empty on non-mesh customer machines)."""
    p = os.path.expanduser("~/.aither/fleet_nodes.json")
    if not os.path.isfile(p):
        return []
    try:
        data = json.loads(open(p, encoding="utf-8-sig").read())
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in (data.get("nodes") if isinstance(data, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            nid = str(item.get("id") or "").strip().lower()
            host = (urllib.parse.urlparse(str(item.get("url") or "")).hostname or "").strip()
            if host and host not in ("127.0.0.1", "localhost") and host not in seen:
                seen.add(host)
                out.append((nid, host))
        return out
    except Exception:
        return []


def _is_local_agent_daemon_url(url: str) -> bool:
    try:
        return urllib.parse.urlparse(url).port == 10001
    except ValueError:
        return False


def _gateway_root(url: str) -> str:
    """Normalize a gateway URL to its root origin (no trailing ``/mcp`` or ``/v1``)."""
    cleaned = str(url or "").strip().rstrip("/")
    while cleaned.lower().endswith("/mcp") or cleaned.lower().endswith("/v1"):
        if cleaned.lower().endswith("/mcp"):
            cleaned = cleaned[:-4].rstrip("/")
        elif cleaned.lower().endswith("/v1"):
            cleaned = cleaned[:-3].rstrip("/")
    return cleaned


def _gateway_mcp_endpoint(url: str) -> str:
    root = _gateway_root(url)
    return f"{root}/mcp" if root else ""


def _resolve_awzeal_url() -> str:
    env_u = os.environ.get("AITHER_AWZEAL_URL", "").strip()
    if env_u:
        return env_u.rstrip("/")
    now = time.monotonic()
    cached = _PROBE_CACHE.get("awzeal")
    if cached and (now - cached[0]) < _PROBE_TTL_S:
        return cached[1]
    cfg = _read_tui_plugin_cfg()
    cfg_json = _read_aither_json_cfg()
    cands: list[str] = ["http://127.0.0.1:10000", "http://127.0.0.1:8126"]
    for raw_u in (
        cfg.get("awzeal_url"),
        _strip_router_v1(cfg_json.get("local_inference_url") or ""),
        _strip_router_v1(cfg_json.get("inference_url") or ""),
    ):
        u = str(raw_u or "").strip().rstrip("/")
        if u and u not in cands:
            cands.append(u)
    mesh_host = os.environ.get("AITHER_MESH_ROUTER_HOST", "").strip()
    if mesh_host:
        u = f"http://{mesh_host}:8126"
        if u not in cands:
            cands.append(u)
    for nid, host in _fleet_peer_hosts():
        port = 8124 if "spark" in nid else 8126
        u = f"http://{host}:{port}"
        if u not in cands:
            cands.append(u)
    cfg_gw = _gateway_root(cfg.get("gateway_url") or cfg_json.get("gateway_api_url") or cfg_json.get("mcp_url") or "")
    for cloud_fb in (cfg_gw, "https://api.aitherium.com", "https://mcp.aitherium.com"):
        if cloud_fb and cloud_fb not in cands:
            cands.append(cloud_fb)
    for cand in cands:
        timeout = 2.0 if cand.startswith("https://") else 0.5
        if _probe_ok(f"{cand}/health", timeout=timeout):
            _PROBE_CACHE["awzeal"] = (now, cand)
            return cand
    return cfg_gw or "https://mcp.aitherium.com"


def _probe_router_host_8150(host: str, port: int = 8150, timeout: float = 0.6) -> str | None:
    res = probe_router_8150(host, port, timeout=timeout)
    if res.get("ok") and res.get("base_url"):
        return str(res["base_url"]).rstrip("/").removesuffix("/v1")
    return None


def _strip_router_v1(url: str) -> str:
    """Normalize a router root URL by stripping trailing slashes and any ``/v1`` suffix."""
    cleaned = str(url or "").strip().rstrip("/")
    if cleaned.lower().endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    return cleaned


def _resolve_router_url() -> str:
    env_u = _strip_router_v1(os.environ.get("AITHER_ROUTER_URL", ""))
    if env_u:
        return env_u
    now = time.monotonic()
    cached = _PROBE_CACHE.get("router")
    if cached and (now - cached[0]) < _PROBE_TTL_S:
        return cached[1]
    cfg = _read_tui_plugin_cfg()
    cfg_json = _read_aither_json_cfg()
    shell_cfg = _read_shell_yaml_cfg()

    local_root = _probe_router_host_8150("127.0.0.1", 8150, timeout=0.6)
    if local_root:
        _PROBE_CACHE["router"] = (now, local_root)
        return local_root

    cfg_router = _strip_router_v1(cfg.get("router_url") or "")
    if cfg_router:
        parsed_cfg = urllib.parse.urlparse(cfg_router)
        if parsed_cfg.hostname and parsed_cfg.scheme in ("http", "https"):
            try:
                from aither_cli.aither_connect import _is_internal_tls_host

                is_internal = _is_internal_tls_host(parsed_cfg.hostname)
            except Exception:
                is_internal = parsed_cfg.hostname in ("127.0.0.1", "localhost", "::1")
            if parsed_cfg.port == 8150 or is_internal:
                probe_port = parsed_cfg.port or (443 if parsed_cfg.scheme == "https" else 80)
                cfg_root = _probe_router_host_8150(parsed_cfg.hostname, probe_port, timeout=0.6)
                if cfg_root:
                    _PROBE_CACHE["router"] = (now, cfg_root)
                    return cfg_root
        if _probe_ok(f"{cfg_router}/health", timeout=0.8):
            _PROBE_CACHE["router"] = (now, cfg_router)
            return cfg_router

    mesh_host = os.environ.get("AITHER_MESH_ROUTER_HOST", "").strip()
    if mesh_host:
        mesh_root = _probe_router_host_8150(mesh_host, 8150, timeout=0.6)
        if mesh_root:
            _PROBE_CACHE["router"] = (now, mesh_root)
            return mesh_root

    for _nid, host in _fleet_peer_hosts():
        peer_root = _probe_router_host_8150(host, 8150, timeout=0.6)
        if peer_root:
            _PROBE_CACHE["router"] = (now, peer_root)
            return peer_root

    cfg_gw = _gateway_root(
        cfg.get("gateway_url")
        or cfg_json.get("gateway_inference_url")
        or cfg_json.get("mcp_url")
        or cfg_json.get("gateway_api_url")
        or shell_cfg.get("mcp_url")
        or ""
    )
    if not cfg_gw:
        api_cand = _gateway_root(cfg_json.get("api_url") or shell_cfg.get("api_url") or "")
        if api_cand and not _is_local_agent_daemon_url(api_cand):
            cfg_gw = api_cand
    cands: list[str] = []
    for cloud_fb in (cfg_gw, "https://api.aitherium.com", "https://mcp.aitherium.com"):
        if cloud_fb and cloud_fb not in cands:
            cands.append(cloud_fb)
    for cand in cands:
        if _probe_ok(f"{cand}/health", timeout=2.0):
            _PROBE_CACHE["router"] = (now, cand)
            return cand
    return cfg_gw or "https://mcp.aitherium.com"


def _is_mesh_host(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").strip().strip("[]")
    try:
        return ipaddress.ip_address(host) in _MESH_NET
    except ValueError:
        return False


def _resolve_gateway_url() -> str:
    """Resolve AitherMCPGateway URL: env override -> local :8182 -> config mcp_url -> mcp.aitherium.com -> local awnix-hub :10003."""
    env_u = (os.environ.get("AITHER_GATEWAY_URL") or os.environ.get("AITHER_MCP_GATEWAY_URL") or "").strip()
    if env_u:
        return _gateway_mcp_endpoint(env_u)
    now = time.monotonic()
    cached = _PROBE_CACHE.get("gateway")
    if cached and (now - cached[0]) < _PROBE_TTL_S:
        return cached[1]
    cfg = _read_tui_plugin_cfg()
    cfg_json = _read_aither_json_cfg()
    shell_cfg = _read_shell_yaml_cfg()

    configured_cands: list[str] = []
    for raw_u in (
        cfg.get("mcp_url"),
        cfg_json.get("mcp_url"),
        shell_cfg.get("mcp_url"),
        cfg_json.get("gateway_api_url"),
        cfg.get("gateway_url"),
        shell_cfg.get("api_url"),
        cfg_json.get("api_url"),
    ):
        ep = _gateway_mcp_endpoint(str(raw_u or ""))
        if ep and not _is_local_agent_daemon_url(ep) and ep not in configured_cands:
            configured_cands.append(ep)

    cands: list[str] = []
    if not os.environ.get("AITHER_HOME_OVERRIDE", "").strip():
        cands.append("http://127.0.0.1:8182/mcp")
    for ep in configured_cands:
        if ep not in cands:
            cands.append(ep)
    for fallback in ("https://mcp.aitherium.com/mcp", "http://127.0.0.1:10003/mcp"):
        if fallback not in cands:
            cands.append(fallback)
    for cand in cands:
        health_u = f"{_gateway_root(cand)}/health"
        timeout = 2.0 if cand.startswith("https://") else 0.6
        if _probe_ok(health_u, timeout=timeout):
            _PROBE_CACHE["gateway"] = (now, cand)
            return cand
    return (configured_cands[0] if configured_cands else "") or "https://mcp.aitherium.com/mcp"


def _resolve_awsh_url() -> str:
    env_u = os.environ.get("AITHER_AWSH_URL", "").strip()
    if env_u:
        return env_u.rstrip("/")
    cands = (
        ("http://127.0.0.1:8363", "http://127.0.0.1:8362")
        if os.name == "nt"
        else ("http://127.0.0.1:8362", "http://127.0.0.1:10002", "http://127.0.0.1:8363")
    )
    for cand in cands:
        try:
            req = urllib.request.Request(f"{cand}/health", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=0.5) as resp:
                if resp.status == 200:
                    return cand
        except Exception:
            continue
    return cands[0]


_ROUTER_URL = _resolve_router_url
_AWZEAL_URL = _resolve_awzeal_url
_AWSH_URL = _resolve_awsh_url
_GATEWAY_URL = _resolve_gateway_url


_ssl_context = _ssl_context_for_url


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    hdrs = {
        "Accept": "application/json, text/event-stream",
        "User-Agent": _USER_AGENT,
        "X-Priority": "critical",
        "X-Caller-Priority": "0",
    }
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context(url)) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return {"ok": True, "http_status": resp.status}
            # Support SSE-framed JSON-RPC responses from Streamable HTTP MCP
            if raw.startswith("data:") or "\ndata:" in raw:
                for line in reversed(raw.splitlines()):
                    if line.startswith("data:"):
                        body = line[5:].strip()
                        if body and body != "[DONE]":
                            return json.loads(body)
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        return {"ok": False, "http_status": exc.code, "error": body or str(exc), "url": url}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "url": url}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _handle_fusion(args: dict[str, Any], **_kwargs: Any) -> str:
    task = str(args.get("task") or "").strip()
    if not task:
        return _dumps({"ok": False, "error": "Missing required 'task'"})
    preset = str(args.get("preset") or "sovereign").strip().lower()
    if preset not in ("sovereign", "balanced", "max"):
        preset = "sovereign"
    mode = str(args.get("mode") or "code_edit").strip().lower()
    if mode in ("research", "writing", "legal_research", "legal"):
        try:
            from plugins.research import peer_harness
            res = peer_harness.run_fusion_peer_research(
                task,
                peers=int(args.get("peers") or 4),
                legal_mode=True if mode in ("legal_research", "legal") else (False if mode == "writing" else None),
                jurisdiction=str(args.get("jurisdiction") or ""),
                date=str(args.get("date") or ""),
                preset=preset,
                writing_style=str(args.get("writing_style") or ("legal_memo" if mode in ("legal_research", "legal") else ("essay" if mode == "writing" else "report"))),
            )
            return _dumps(res)
        except Exception as exc:
            return _dumps({"ok": False, "error": f"Fusion {mode} failed: {type(exc).__name__}: {exc}"})
    payload = {
        "task": task,
        "preset": preset,
        "mode": mode,
        "workspace_dir": str(args.get("workspace_dir") or os.getcwd()),
        "budget_seconds": float(args.get("budget_seconds") or 600),
    }
    if isinstance(args.get("cognitive_bricks"), list) and args["cognitive_bricks"]:
        payload["cognitive_bricks"] = [str(b) for b in args["cognitive_bricks"]]
    elif args.get("cognitive_bricks") is not False:
        payload["cognitive_bricks"] = [
            "awpredict",
            "awm",
            "awgraph",
            "awrepl",
            "awrecurse",
            "awgit",
            "awrise",
            "microsec",
            "awneuron",
        ]
    router_base = _ROUTER_URL()
    hdrs: dict[str, str] = {}
    if "fusion.a30.services" in router_base or "aitherium.com" in router_base:
        bt = _cloud_auth_bearer()
        if bt:
            hdrs["Authorization"] = f"Bearer {bt}"
    res = _http_json("POST", f"{router_base}/v1/fusion/run", payload=payload, headers=hdrs or None, timeout=180.0)
    if not res.get("ok", True) and res.get("http_status") == 500:
        # Clean fallback hint to awsh_solve when Fusion Center is unavailable
        res["fallback_hint"] = "Call aither_awsh(action='solve', prompt=...) or aither_awsh(action='spawn', harness='awdk', prompt=...)"
    return _dumps(res)


def _awsh_bearer() -> str:
    for env_k in ("AWSH_TOKEN", "AITHER_HARNESS_TOKEN", "AITHER_AWSH_TOKEN"):
        val = os.environ.get(env_k, "").strip()
        if val:
            return val
    for fname in ("harness_token", "awdesk-awcopilot-harness-token", "daemon-token"):
        p = os.path.expanduser(f"~/.aither/{fname}")
        try:
            if os.path.isfile(p):
                raw = open(p, encoding="utf-8-sig").read().strip()
                if raw:
                    return raw
        except Exception:
            continue
    return ""


def _probe_local_cognitive_bricks() -> dict[str, Any]:
    """Probe all 15 cognitive/stack/MicroSec bricks + live planes via canonical ``opencopilot.bricks``."""
    return probe_bricks(probe_planes=True)


def _synth_exc_from_http_error_msg(err: str) -> BaseException:
    low = err.lower()
    if "certificate_verify_failed" in low or "certificate verify failed" in low or "sslcertverificationerror" in low:
        return ssl.SSLCertVerificationError(err)
    if "connectionreseterror" in low or "connection reset by peer" in low or "errno 104" in low:
        return ConnectionResetError(err)
    if "brokenpipeerror" in low or "broken pipe" in low:
        return BrokenPipeError(err)
    if "eoferror" in low:
        return EOFError(err)
    if "sslerror" in low:
        return ssl.SSLError(err)
    return RuntimeError(err)


def _router_http_json(
    method: str,
    base_url: str,
    path: str,
    *,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    allow_scheme_fallback: bool = True,
) -> tuple[str, dict[str, Any]]:
    res = _http_json(method, f"{base_url}{path}", payload=payload, headers=headers, timeout=timeout)
    if allow_scheme_fallback and isinstance(res, dict) and res.get("ok") is False and not res.get("http_status"):
        err_msg = str(res.get("error") or "")
        if err_msg:
            try:
                from aither_cli.aither_connect import _alternate_scheme_url, _should_retry_alternate_scheme

                synth_exc = _synth_exc_from_http_error_msg(err_msg)
                if _should_retry_alternate_scheme(base_url, synth_exc, allow_downgrade=True):
                    alt_base = _alternate_scheme_url(base_url)
                    if alt_base:
                        alt_res = _http_json(
                            method, f"{alt_base}{path}", payload=payload, headers=headers, timeout=timeout
                        )
                        if isinstance(alt_res, dict) and (
                            alt_res.get("ok") is not False or alt_res.get("http_status") is not None
                        ):
                            return alt_base, alt_res
            except Exception:
                pass
    return base_url, res


def _handle_router(args: dict[str, Any], **_kwargs: Any) -> str:
    action = str(args.get("action") or "health").strip().lower()
    explicit_router = str(args.get("router_url") or "").strip().rstrip("/").removesuffix("/v1")
    base = explicit_router or _ROUTER_URL()
    use_fallback = bool(explicit_router or os.environ.get("AITHER_ROUTER_URL", "").strip())
    if action in ("bricks", "cognitive_stack", "cognitive-stack"):
        base, remote = _router_http_json(
            "GET", base, "/v1/fusion/cognitive-stack", timeout=3.0, allow_scheme_fallback=use_fallback
        )
        if remote.get("ok") and isinstance(remote.get("bricks"), dict):
            return _dumps(remote)
        return _dumps(_probe_local_cognitive_bricks())
    if action == "models":
        base, res = _router_http_json("GET", base, "/v1/models", timeout=10.0, allow_scheme_fallback=use_fallback)
        if isinstance(res.get("data"), list):
            models = []
            embeddings = []
            for m in res["data"]:
                mid = str(m.get("id") or "")
                am = m.get("aither") if isinstance(m, dict) else None
                if isinstance(am, dict):
                    if am.get("available") is False or am.get("parked") or am.get("alias_of"):
                        continue
                    if mid.startswith("or-"):
                        continue
                entry = {
                    "id": mid,
                    "owned_by": m.get("owned_by"),
                    "max_model_len": m.get("max_model_len"),
                }
                if "embed" in mid.lower() or (isinstance(am, dict) and str(am.get("role") or "").lower() == "embedding"):
                    embeddings.append(entry)
                else:
                    models.append(entry)
            return _dumps({
                "ok": True,
                "count": len(models),
                "models": models,
                "embedding_count": len(embeddings),
                "embeddings": embeddings,
            })
        return _dumps(res)
    if action == "posture":
        # Unified GPU-wide posture view: LLMs + Embeddings + Voice (Plane-1 Chatterbox) + Image/Video + TRT/3D + Leases + Render Collision Guard
        cfg = _read_tui_plugin_cfg()
        router_host = urllib.parse.urlparse(base).hostname or "127.0.0.1"
        gpu_host = router_host if router_host not in ("fusion.a30.services", "api.aitherium.com", "mcp.aitherium.com", "gateway.aitherium.com") else "127.0.0.1"
        plane1_base = os.environ.get("AITHER_AWZEAL_PLANE1_URL", f"http://{gpu_host}:8098").rstrip("/")
        compute_base = os.environ.get("AITHER_COMPUTE_URL", f"https://{gpu_host}:8168").rstrip("/")
        iris_base = os.environ.get("AITHER_IRIS_URL", f"https://{gpu_host}:8786").rstrip("/")
        remote_gpu_host = (
            os.environ.get("AITHER_REMOTE_GPU_HOST", "")  # health: allow HX002 -- cross-repo AitherOS remote GPU host override
            or os.environ.get("AITHER_SPARK_HOST", "")
            or str(cfg.get("remote_gpu_host") or cfg.get("spark_host") or "")
        ).strip()
        if not remote_gpu_host:
            for _nid, host in _fleet_peer_hosts():
                if host and host not in ("127.0.0.1", "localhost", "::1"):
                    remote_gpu_host = host
                    break

        base, models_raw = _router_http_json("GET", base, "/v1/models", timeout=5.0, allow_scheme_fallback=use_fallback)
        llms: list[str] = []
        embeds: list[str] = []
        if isinstance(models_raw, dict) and isinstance(models_raw.get("data"), list):
            for m in models_raw["data"]:
                mid = str(m.get("id") or "")
                am = m.get("aither") if isinstance(m, dict) else None
                if isinstance(am, dict) and (am.get("available") is False or am.get("parked") or am.get("alias_of")):
                    continue
                if mid.startswith("or-"):
                    continue
                if "embed" in mid.lower() or (isinstance(am, dict) and str(am.get("role") or "").lower() == "embedding"):
                    embeds.append(mid)
                else:
                    llms.append(mid)

        plane1 = _http_json("GET", f"{plane1_base}/v1/plane1/status", timeout=3.5)
        chatterbox = _http_json("GET", f"{plane1_base}/v1/chatterbox/status", timeout=3.5)
        compute = _http_json("GET", f"{compute_base}/gpu/lease/status", timeout=3.5)
        plane = _http_json("GET", f"{compute_base}/gpu/plane", timeout=3.5)
        iris = _http_json("GET", f"{iris_base}/status", timeout=4.0)
        remote_embed = _http_json("GET", f"http://{remote_gpu_host}:8229/health", timeout=2.0) if remote_gpu_host else {}
        remote_35b = _http_json("GET", f"http://{remote_gpu_host}:8124/health", timeout=2.0) if remote_gpu_host else {}

        posture_name = None
        units_map: dict[str, Any] = {}
        if isinstance(plane, dict) and isinstance(plane.get("state"), dict):
            posture_name = plane["state"].get("posture")
            units_map = plane["state"].get("units") if isinstance(plane["state"].get("units"), dict) else {}

        _raw_hosts = compute.get("hosts") if isinstance(compute, dict) else None
        hosts: dict[str, Any] = _raw_hosts if isinstance(_raw_hosts, dict) else {}
        local_host = (
            hosts.get("local-gpu")
            if isinstance(hosts.get("local-gpu"), dict)
            else (
                hosts.get("local")
                if isinstance(hosts.get("local"), dict)
                else next((v for k, v in hosts.items() if str(k).startswith("local") and isinstance(v, dict)), {})
            )
        )
        remote_host_info = (
            hosts.get("remote-gpu")
            if isinstance(hosts.get("remote-gpu"), dict)
            else (
                hosts.get(remote_gpu_host)
                if remote_gpu_host and isinstance(hosts.get(remote_gpu_host), dict)
                else next((v for k, v in hosts.items() if not str(k).startswith("local") and isinstance(v, dict)), {})
            )
        )
        pressure = local_host.get("pressure") if isinstance(local_host.get("pressure"), dict) else {}

        guard = iris.get("gpu_guard") if isinstance(iris, dict) and isinstance(iris.get("gpu_guard"), dict) else None
        carts = plane1.get("cartridges") if isinstance(plane1, dict) and isinstance(plane1.get("cartridges"), dict) else {}
        cart_summary = {
            k: {
                "loaded": bool(v.get("loaded")),
                "plan_tier": v.get("plan_tier"),
                "vram_mib": v.get("vram_mib", 0.0),
            }
            for k, v in carts.items()
            if isinstance(v, dict) and k in ("sana", "acestep", "kimodo", "a2f", "spatial", "rerank", "guard", "stems")
        }

        by_modality: dict[str, list[dict[str, Any]]] = {
            "LLM": [
                {"name": mid, "host": "fleet-router", "live": "active"} for mid in llms
            ],
            "Embeddings": [
                {
                    "name": "aither-code-embed (awzeal-embed-cuda)",
                    "host": f"remote-gpu ({remote_gpu_host}:8229)" if remote_gpu_host else "remote-gpu (unconfigured)",
                    "live": "active" if (isinstance(remote_embed, dict) and (remote_embed.get("ok") or remote_embed.get("status") == "ok")) else "unknown",
                    "vram_mib": remote_embed.get("vram_mb") if isinstance(remote_embed, dict) else None,
                },
                *[{"name": mid, "host": "fleet-router", "live": "active"} for mid in embeds],
            ],
            "Voice": [
                {
                    "name": "plane1:chatterbox-turbo",
                    "host": "local-gpu (aither-awzeal-plane1:8098)",
                    "live": "active" if (isinstance(chatterbox, dict) and chatterbox.get("ready")) else "inactive",
                    "loaded": bool(chatterbox.get("loaded")) if isinstance(chatterbox, dict) else False,
                    "vram_mib": chatterbox.get("vram_mb", 0.0) if isinstance(chatterbox, dict) else 0.0,
                    "voices_count": chatterbox.get("voices_count") if isinstance(chatterbox, dict) else 0,
                    "synth_count": chatterbox.get("synth_count") if isinstance(chatterbox, dict) else 0,
                }
            ],
            "Image/Video": [
                {"name": "plane1:sana-sprint", "host": "local-gpu", "live": "active" if carts.get("sana", {}).get("so_present") else "inactive", "loaded": bool(carts.get("sana", {}).get("loaded")), "vram_mib": carts.get("sana", {}).get("vram_mib", 0.0)},
                {"name": "aither-comfyui", "host": "local-gpu", "live": (units_map.get("aither-comfyui") or {}).get("live", "on_demand")},
                {"name": "aither-sana", "host": "local-gpu", "live": (units_map.get("aither-sana") or {}).get("live", "on_demand")},
                {"name": "aither-ltx-video", "host": "remote-gpu", "live": (units_map.get("aither-ltx-video") or {}).get("live", "on_demand")},
            ],
            "TRT/3D": [
                {
                    "name": "aither-awzeal-plane1",
                    "host": "local-gpu (:8098)",
                    "live": "active" if (isinstance(plane1, dict) and plane1.get("ok")) else "inactive",
                    "cartridges": plane1.get("cartridge_count") if isinstance(plane1, dict) else 0,
                    "vram_mib": plane1.get("total_vram_mib", 0.0) if isinstance(plane1, dict) else 0.0,
                    "key_cartridges": cart_summary,
                }
            ],
        }

        out: dict[str, Any] = {
            "ok": True,
            "posture": posture_name or "awzeal-fusion",
            "by_modality": by_modality,
            "local_gpu": {
                "total_mib": local_host.get("total_mb"),
                "free_mib": local_host.get("free_mb"),
                "leased_mib": local_host.get("leased_mb"),
                "active_leases": local_host.get("leases") or [],
                "host_commit_pct": pressure.get("commit_pct"),
                "host_commit_used_gb": round(float(pressure["commit_used_mb"]) / 1024.0, 1) if pressure.get("commit_used_mb") is not None else None,
                "host_commit_limit_gb": round(float(pressure["commit_limit_mb"]) / 1024.0, 1) if pressure.get("commit_limit_mb") is not None else None,
                "admitting": pressure.get("admitting"),
            },
            "remote_gpu": {
                "host": remote_gpu_host,
                "total_mib": remote_host_info.get("total_mb"),
                "free_mib": remote_host_info.get("free_mb"),
                "awzeal_35b_live": bool(isinstance(remote_35b, dict) and (remote_35b.get("ok") or remote_35b.get("status") == "ok")),
                "code_embed_live": bool(isinstance(remote_embed, dict) and (remote_embed.get("ok") or remote_embed.get("status") == "ok")),
                "code_embed_vram_mib": remote_embed.get("vram_mb") if isinstance(remote_embed, dict) else None,
            },
            "plane1_chatterbox": {
                k: chatterbox.get(k) for k in ("ready", "loaded", "vram_mb", "synth_count", "voices_count", "idle_unload_s")
            } if isinstance(chatterbox, dict) and chatterbox.get("ok") else None,
            "gpu_busy_unleased": bool(guard.get("gpu_busy_unleased")) if isinstance(guard, dict) else False,
            "render_guard": guard,
        }
        return _dumps(out)
    if action == "local_models":
        return _dumps(_http_json("GET", f"{_AWZEAL_URL()}/v1/models", timeout=8.0))
    if action == "policy":
        _, res = _router_http_json("GET", base, "/v1/fusion/policy", timeout=10.0, allow_scheme_fallback=use_fallback)
        return _dumps(res)
    if action == "usage":
        _, res = _router_http_json("GET", base, "/v1/fusion/usage", timeout=10.0, allow_scheme_fallback=use_fallback)
        return _dumps(res)
    _, res = _router_http_json("GET", base, "/health", timeout=8.0, allow_scheme_fallback=use_fallback)
    return _dumps(res)


def _handle_awsh(args: dict[str, Any], **_kwargs: Any) -> str:
    action = str(args.get("action") or "health").strip().lower()
    node_arg = str(args.get("node") or "").strip()
    explicit_awsh = str(args.get("awsh_url") or "").strip().rstrip("/")
    base = explicit_awsh or _AWSH_URL()
    tok = _awsh_bearer()
    if action in ("nodes", "sessions_all", "broadcast", "swarm_launch") or node_arg:
        try:
            from aither_cli import awdesk_bridge as _ab
            if action == "nodes":
                nodes = _ab.discover_fleet_nodes(force=True)
                return _dumps({
                    "ok": True,
                    "nodes": [
                        {"id": n.id, "label": n.label, "url": n.url, "kind": n.kind,
                         "online": n.online, "sessions": n.sessions, "harnesses": list(n.harnesses)}
                        for n in nodes
                    ],
                })
            if action == "sessions_all":
                return _dumps({"ok": True, "sessions": _ab.fetch_unified_sessions(limit=50, include_remote=True)})
            if action == "broadcast":
                text = str(args.get("prompt") or args.get("text") or "").strip()
                if not text:
                    return _dumps({"ok": False, "error": "prompt (or text) required for broadcast"})
                all_s = _ab.fetch_unified_sessions(limit=40, include_remote=True)
                live = [s for s in all_s if s.get("status") not in ("exited", "dead", "stopped", "failed")]
                sent, total, msg = _ab.broadcast_to_sessions(live, text)
                return _dumps({"ok": sent > 0, "sent": sent, "total": total, "message": msg})
            if action == "swarm_launch":
                goal = str(args.get("prompt") or args.get("goal") or "").strip()
                if not goal:
                    return _dumps({"ok": False, "error": "prompt (or goal) required for swarm_launch"})
                t_url, t_tok = base, tok
                if node_arg:
                    for n in _ab.discover_fleet_nodes():
                        if n.online and (n.id == node_arg or n.label.lower() == node_arg.lower()):
                            t_url, t_tok = n.url, n.token
                            break
                ok, msg = _ab.launch_fleet_swarm(goal, daemon_url=t_url, token=t_tok)
                return _dumps({"ok": ok, "message": msg, "target": t_url})
            if node_arg:
                for n in _ab.discover_fleet_nodes():
                    if n.online and (n.id == node_arg or n.label.lower() == node_arg.lower() or node_arg in n.url):
                        base, tok = n.url, n.token
                        break
        except Exception:
            pass
    hdrs = {"Authorization": f"Bearer {tok}"} if tok else None
    if action == "health":
        return _dumps(_http_json("GET", f"{base}/health", headers=hdrs, timeout=8.0))
    if action == "sessions":
        return _dumps(_http_json("GET", f"{base}/sessions", headers=hdrs, timeout=10.0))
    if action == "decisions":
        return _dumps(_http_json("GET", f"{base}/decisions", headers=hdrs, timeout=10.0))
    if action == "swarms":
        return _dumps(_http_json("GET", f"{base}/swarms", headers=hdrs, timeout=10.0))
    if action == "status":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for status"})
        return _dumps(_http_json("GET", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}", headers=hdrs, timeout=15.0))
    if action == "events":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for events"})
        after = int(args.get("after") or 0)
        limit = max(1, min(200, int(args.get("limit") or 50)))
        return _dumps(_http_json("GET", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/events?after={after}&limit={limit}", headers=hdrs, timeout=15.0))
    if action == "wait":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for wait"})
        until = urllib.parse.quote(str(args.get("until") or "idle"), safe="")
        wait_s = max(5, min(300, int(args.get("timeout") or 60)))
        return _dumps(_http_json("GET", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/wait?until={until}&timeout={wait_s}", headers=hdrs, timeout=float(wait_s + 15)))
    if action == "interrupt":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for interrupt"})
        return _dumps(_http_json("POST", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/interrupt", payload={}, headers=hdrs, timeout=15.0))
    if action == "end":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for end"})
        return _dumps(_http_json("DELETE", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}", headers=hdrs, timeout=20.0))
    if action == "spawn":
        payload: dict[str, Any] = {
            "harness": str(args.get("harness") or "awdk"),
            "cwd": str(args.get("cwd") or os.getcwd()),
        }
        prompt_text = str(args.get("prompt") or "").strip()
        if prompt_text:
            payload["prompt"] = prompt_text
        if args.get("model_profile"):
            payload["model_profile"] = str(args["model_profile"])
        res = _http_json("POST", f"{base}/sessions", payload=payload, headers=hdrs, timeout=30.0)
        # If the daemon started the session idle at turn 0 without consuming prompt, deliver it via /input
        sid = str(res.get("session_id") or res.get("id") or "").strip() if isinstance(res, dict) else ""
        if sid and prompt_text and res.get("turns", 0) == 0 and res.get("state") in ("idle", "ready", None):
            inp = _http_json("POST", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/input", payload={"text": prompt_text}, headers=hdrs, timeout=20.0)
            res["input_delivered"] = inp
        return _dumps(res)
    if action == "send":
        sid = str(args.get("session_id") or "").strip()
        if not sid:
            return _dumps({"ok": False, "error": "session_id required for send"})
        text = str(args.get("prompt") or args.get("text") or "").strip()
        if not text:
            return _dumps({"ok": False, "error": "prompt (or text) required for send"})
        return _dumps(_http_json("POST", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/input", payload={"text": text}, headers=hdrs, timeout=30.0))
    if action == "solve":
        prompt_text = str(args.get("prompt") or "").strip()
        if not prompt_text:
            return _dumps({"ok": False, "error": "prompt required for solve"})
        wait_s = max(10, min(600, int(args.get("timeout") or 90)))
        cwd_val = str(args.get("cwd") or os.getcwd())
        harness_val = str(args.get("harness") or "awdk")
        solve_payload: dict[str, Any] = {
            "prompt": prompt_text,
            "cwd": cwd_val,
            "harness": harness_val,
            "timeout": wait_s,
        }
        if args.get("model_profile"):
            solve_payload["model_profile"] = str(args["model_profile"])
        if args.get("verify_cmd"):
            solve_payload["verify_cmd"] = str(args["verify_cmd"])
        # Try native POST /solve on :8362 first; fall back to spawning an awdk session on older daemons (404/405/501).
        if not args.get("skip_direct_solve"):
            direct = _http_json(
                "POST",
                f"{base}/solve",
                payload=solve_payload,
                headers=hdrs,
                timeout=float(wait_s + 15),
            )
            if isinstance(direct, dict) and direct.get("http_status") not in (404, 405, 501):
                return _dumps(direct)
        spawn_payload: dict[str, Any] = {
            "harness": harness_val,
            "cwd": cwd_val,
            "prompt": prompt_text,
        }
        if args.get("model_profile"):
            spawn_payload["model_profile"] = str(args["model_profile"])
        sp = _http_json("POST", f"{base}/sessions", payload=spawn_payload, headers=hdrs, timeout=30.0)
        sid = str(sp.get("session_id") or sp.get("id") or "").strip() if isinstance(sp, dict) else ""
        if not sid:
            return _dumps(sp)
        if sp.get("turns", 0) == 0 and sp.get("state") in ("idle", "ready", None):
            _http_json("POST", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/input", payload={"text": prompt_text}, headers=hdrs, timeout=20.0)
        wait_res = _http_json("GET", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/wait?until=idle&timeout={wait_s}", headers=hdrs, timeout=float(wait_s + 15))
        ev_res = _http_json("GET", f"{base}/sessions/{urllib.parse.quote(sid, safe='')}/events?after=0&limit=50", headers=hdrs, timeout=15.0)
        return _dumps({
            "ok": True,
            "fallback": "spawn_awdk_session",
            "session_id": sid,
            "wait": wait_res,
            "events": ev_res,
        })
    return _dumps({"ok": False, "error": f"Unknown awsh action: {action}"})


def _gateway_bearer() -> str:
    return _resolve_aither_bearer(
        ("AITHER_GATEWAY_TOKEN", "AITHER_API_KEY", "AITHER_AUTH_TOKEN", "AITHER_ACCESS_TOKEN", "AITHER_LOCAL_TOKEN"),
        include_gateway_token_file=True,
    )


def _mcp_rpc(url: str, method: str, params: dict[str, Any], headers: dict[str, str] | None = None, timeout: float = 30.0) -> dict[str, Any]:
    """Streamable HTTP MCP JSON-RPC 2.0 call with automatic initialize -> Mcp-Session-Id handshake."""
    base_hdrs = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "User-Agent": _USER_AGENT,
    }
    if headers:
        base_hdrs.update(headers)
    init_body = json.dumps({
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "aither-aitheros", "version": "1.0.0"},
        },
    }).encode("utf-8")
    sess_id = ""
    try:
        req = urllib.request.Request(url, data=init_body, headers=base_hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=min(10.0, timeout), context=_ssl_context(url)) as resp:
            sess_id = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id") or ""
            resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        return {"ok": False, "http_status": exc.code, "error": body or str(exc), "url": url}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "url": url}

    call_hdrs = dict(base_hdrs)
    if sess_id:
        call_hdrs["Mcp-Session-Id"] = sess_id
    return _http_json("POST", url, payload={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=call_hdrs, timeout=timeout)


def _gateway_headers(url: str) -> dict[str, str]:
    hdrs: dict[str, str] = {"User-Agent": _USER_AGENT}
    if ":10003" in url:
        hub_p = os.path.expanduser("~/.aither/aw-hub/token")
        try:
            if os.path.isfile(hub_p):
                ht = open(hub_p, encoding="utf-8-sig").read().strip()
                if ht:
                    hdrs["X-Aw-Hub-Token"] = ht
                    return hdrs
        except Exception:
            pass
    tok = _gateway_bearer()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _with_auth_hint(res: dict[str, Any]) -> dict[str, Any]:
    if isinstance(res, dict) and res.get("http_status") in (401, 403):
        out = dict(res)
        out.setdefault("hint", "Authentication required or expired. Run 'awsh login' or 'adk login'.")
        return out
    return res


def _discover_local_toolpacks() -> list[dict[str, Any]]:
    try:
        from adk.tool_pack_loader import ToolPackLoader

        loader = ToolPackLoader(enforce_entitlements=False)
        manifests = loader.discover()
        return [
            {"id": m.id, "name": m.name, "description": (m.description or "")[:140]}
            for m in manifests.values()
            if not getattr(m, "deprecated", False)
        ]
    except Exception:
        return []


def _handle_gateway(args: dict[str, Any], **_kwargs: Any) -> str:
    action = str(args.get("action") or "find").strip().lower()
    url = _gateway_mcp_endpoint(_GATEWAY_URL())
    gw_root = _gateway_root(url)
    hdrs = _gateway_headers(url)
    if action == "health":
        health_url = f"{gw_root}/health"
        res = _http_json("GET", health_url, headers=hdrs, timeout=8.0)
        if isinstance(res, dict):
            res.setdefault("resolved_url", url)
        return _dumps(res)
    if action == "find":
        query = str(args.get("query") or "").strip().lower()
        limit = max(1, min(25, int(args.get("limit") or 12)))
        rpc = _mcp_rpc(url, "tools/list", {}, headers=hdrs, timeout=15.0)
        tools = ((rpc.get("result") or {}).get("tools") or []) if isinstance(rpc, dict) else []
        if not tools and isinstance(rpc, dict) and rpc.get("http_status") in (401, 403):
            return _dumps(_with_auth_hint(rpc))
        if not tools and query:
            q_enc = urllib.parse.quote(query)
            sr = _http_json("GET", f"{gw_root}/v1/tools/search?query={q_enc}&top_k={limit}", headers=hdrs, timeout=10.0)
            if isinstance(sr, dict) and sr.get("http_status") in (401, 403):
                return _dumps(_with_auth_hint(sr))
            rows = sr.get("results") if isinstance(sr, dict) and isinstance(sr.get("results"), list) else None
            if rows is not None:
                matches = [
                    {
                        "name": str(r.get("name") or ""),
                        "description": str(r.get("description") or "")[:140],
                        **({"score": r["score"]} if "score" in r else {}),
                    }
                    for r in rows[:limit]
                    if isinstance(r, dict) and r.get("name")
                ]
                return _dumps({"ok": True, "query": query, "total_tools": sr.get("count", len(matches)), "matches": matches, "via": "v1/tools/search"})
            if isinstance(rpc, dict) and rpc.get("ok") is False:
                return _dumps(_with_auth_hint(rpc))
        if not tools and isinstance(rpc, dict) and rpc.get("ok") is False:
            return _dumps(_with_auth_hint(rpc))
        tokens = [tok for tok in query.replace("_", " ").replace("-", " ").split() if tok]
        scored: list[tuple[int, dict[str, Any]]] = []
        for t in tools:
            name = str(t.get("name") or "")
            desc = str(t.get("description") or "")
            nl, dl = name.lower(), desc.lower()
            if not tokens:
                score = 1
            else:
                score = 0
                if query in nl:
                    score += 10
                elif query in dl:
                    score += 5
                for tok in tokens:
                    if tok in nl:
                        score += 3
                    elif tok in dl:
                        score += 1
            if score > 0:
                schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
                props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
                req_fields = schema.get("required") if isinstance(schema.get("required"), list) else []
                entry: dict[str, Any] = {"name": name, "description": desc[:140]}
                if props:
                    entry["params"] = list(props.keys())[:10]
                if req_fields:
                    entry["required"] = req_fields[:8]
                scored.append((score, entry))
        scored.sort(key=lambda item: (-item[0], item[1]["name"]))
        matched = [item[1] for item in scored[:limit]]
        return _dumps({"ok": True, "query": query, "total_tools": len(tools), "matches": matched})
    if action == "agents":
        res = _http_json("GET", f"{gw_root}/v1/agents", headers=hdrs, timeout=10.0)
        if isinstance(res, dict) and res.get("ok") is False:
            return _dumps(_with_auth_hint(res))
        agents = res.get("agents") if isinstance(res, dict) and isinstance(res.get("agents"), list) else []
        return _dumps({"ok": True, "gateway_url": gw_root, "count": len(agents), "agents": agents})
    if action == "skills":
        res = _http_json("GET", f"{gw_root}/v1/skills", headers=hdrs, timeout=10.0)
        if isinstance(res, dict) and res.get("ok") is False:
            return _dumps(_with_auth_hint(res))
        skills = res.get("skills") if isinstance(res, dict) and isinstance(res.get("skills"), list) else []
        q = str(args.get("query") or "").strip().lower()
        if q:
            skills = [
                s for s in skills
                if isinstance(s, dict) and (
                    q in str(s.get("name") or "").lower()
                    or q in str(s.get("category") or "").lower()
                    or any(q in str(t).lower() for t in (s.get("tags") or []))
                )
            ]
        return _dumps({"ok": True, "gateway_url": gw_root, "count": len(skills), "skills": skills})
    if action == "discover":
        mcp_info = _http_json("GET", f"{gw_root}/.well-known/mcp.json", headers=hdrs, timeout=8.0)
        if isinstance(mcp_info, dict) and mcp_info.get("ok") is False:
            reg_info = _http_json("GET", f"{gw_root}/.well-known/mcp-registry.json", headers=hdrs, timeout=8.0)
            if isinstance(reg_info, dict) and reg_info.get("ok") is not False:
                mcp_info = reg_info
        agents_res = _http_json("GET", f"{gw_root}/v1/agents", headers=hdrs, timeout=8.0)
        skills_res = _http_json("GET", f"{gw_root}/v1/skills", headers=hdrs, timeout=8.0)
        toolpacks = _discover_local_toolpacks()
        auth_blocked = any(
            isinstance(r, dict) and r.get("http_status") in (401, 403)
            for r in (mcp_info, agents_res, skills_res)
        )
        agents = agents_res.get("agents") if isinstance(agents_res, dict) and isinstance(agents_res.get("agents"), list) else []
        skills = skills_res.get("skills") if isinstance(skills_res, dict) and isinstance(skills_res.get("skills"), list) else []
        out: dict[str, Any] = {
            "ok": not auth_blocked and (
                (isinstance(mcp_info, dict) and mcp_info.get("ok") is not False)
                or bool(agents)
                or bool(skills)
                or bool(toolpacks)
            ),
            "gateway_url": gw_root,
            "mcp_url": url,
            "mcp_info": mcp_info,
            "agents": agents,
            "agent_count": len(agents),
            "skills": skills,
            "skill_count": len(skills),
            "toolpacks": toolpacks,
            "toolpack_count": len(toolpacks),
        }
        if auth_blocked:
            out["auth_required"] = True
            out["hint"] = "Authentication required or expired. Run 'awsh login' or 'adk login'."
        return _dumps(out)
    if action == "call":
        tool_name = str(args.get("tool") or "").strip()
        if not tool_name:
            return _dumps({"ok": False, "error": "Missing required 'tool' for gateway call"})
        tool_args = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
        rpc = _mcp_rpc(url, "tools/call", {"name": tool_name, "arguments": tool_args}, headers=hdrs, timeout=60.0)
        return _dumps(_with_auth_hint(rpc) if isinstance(rpc, dict) else rpc)
    return _dumps({"ok": False, "error": f"Unknown gateway action: {action}"})


_LIVE_AWZEAL_MODEL_CACHE: dict[str, tuple[float, str]] = {}


def _resolve_live_awzeal_model(awzeal_base: str, headers: dict[str, str] | None) -> str:
    """Query ``<awzeal_base>/v1/models`` (30s cache) instead of hardcoding an unavailable model."""
    now = time.monotonic()
    cached = _LIVE_AWZEAL_MODEL_CACHE.get(awzeal_base)
    if cached and (now - cached[0]) < 30.0 and cached[1]:
        return cached[1]
    res = _http_json("GET", f"{awzeal_base}/v1/models", headers=headers, timeout=2.0)
    data = res.get("data") if isinstance(res, dict) else None
    if isinstance(data, list):
        chosen = ""
        for item in data:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid or "embed" in mid.lower():
                continue
            am = item.get("aither")
            if isinstance(am, dict) and (am.get("available") is False or am.get("parked")):
                continue
            if mid.lower() != "default":
                chosen = mid
                break
            if not chosen:
                chosen = mid
        if chosen:
            _LIVE_AWZEAL_MODEL_CACHE[awzeal_base] = (now, chosen)
            return chosen
    return (os.environ.get("AITHER_LLM_MODEL") or "default").strip() or "default"


def _handle_ask(args: dict[str, Any], **_kwargs: Any) -> str:
    agent = str(args.get("agent") or "aither").strip().lower()
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return _dumps({"ok": False, "error": "Missing required 'prompt'"})
    # Route through local $0 awzeal-d (:10000 / :8126) with specialist persona framing
    personas = {
        "aither": "You are Aither, Prime Spirit & Executive Orchestrator of AitherOS. Be sharp, direct, concise, and factual.",
        "demi": "You are Demiurge, Code Architect of AitherOS. Give exact code, paths, and verification commands.",
        "atlas": "You are Atlas, Systems Planner of AitherOS. Return a concise ordered execution plan.",
        "lyra": "You are Lyra, Research Lead of AitherOS. Synthesize strictly grounded technical analysis.",
        "genesis": "You are GenesisAgent, Infrastructure Architect of AitherOS. Focus on services, containers, and live verification.",
    }
    sys_prompt = personas.get(agent, personas["aither"])
    awzeal_base = _AWZEAL_URL()
    ask_hdrs: dict[str, str] | None = None
    if awzeal_base.startswith("https://") and not any(h in awzeal_base for h in ("127.0.0.1", "localhost")):
        bt = _cloud_auth_bearer()
        if bt:
            ask_hdrs = {"Authorization": f"Bearer {bt}"}
    req_model = str(args.get("model") or "").strip() or _resolve_live_awzeal_model(awzeal_base, ask_hdrs)
    payload = {
        "model": req_model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": min(1024, max(64, int(args.get("max_tokens") or 384))),
        "temperature": 0.2,
        "priority": "interactive",
        "chat_template_kwargs": {"enable_thinking": False},
    }
    res = _http_json("POST", f"{awzeal_base}/v1/chat/completions", payload=payload, headers=ask_hdrs, timeout=45.0)
    if isinstance(res, dict) and res.get("choices"):
        msg = (res["choices"][0].get("message") or {})
        return _dumps({
            "ok": True,
            "agent": agent,
            "model": res.get("model", payload["model"]),
            "reply": str(msg.get("content") or "").strip(),
            "usage": res.get("usage") or {},
        })
    return _dumps(res)


def _locate_aw_binary(binary: str) -> str | None:
    exe = shutil.which(binary)
    if exe:
        return exe
    local_bin = os.path.normpath(os.path.join(_aither_home_dir(), "..", ".local", "bin"))
    if os.path.isdir(local_bin):
        try:
            hit = shutil.which(binary, path=local_bin)
            if hit:
                return hit
        except TypeError:
            pass
    return None


def _resolve_world_model_url(explicit: Any = "") -> str:
    raw = str(explicit or os.environ.get("AITHER_WM_FAST_URL") or "").strip().rstrip("/")
    if raw:
        return raw
    wm_json = os.path.join(_aither_home_dir(), "world-model.json")
    if os.path.isfile(wm_json):
        try:
            data = json.loads(open(wm_json, encoding="utf-8-sig").read())
            if isinstance(data, dict) and data.get("fast_url"):
                return str(data["fast_url"]).strip().rstrip("/")
        except Exception:
            pass
    cfg_json = _read_aither_json_cfg()
    if cfg_json.get("world_model_url"):
        return str(cfg_json["world_model_url"]).strip().rstrip("/")
    return "http://127.0.0.1:8129"


def _aw_cli_exec(
    binary: str,
    argv: list[str],
    *,
    cwd: str | None = None,
    timeout: float = 30.0,
    module_fallback: str | None = None,
) -> dict[str, Any]:
    """Execute a native ``aw*`` CLI (no shell) and return structured JSON output."""
    exe = _locate_aw_binary(binary)
    cmd: list[str]
    if exe:
        cmd = [exe, *argv]
    elif module_fallback and importlib.util.find_spec(module_fallback.split(".")[0]) is not None:
        cmd = [sys.executable, "-m", module_fallback, *argv]
    else:
        return {
            "ok": False,
            "tool": binary,
            "error": f"{binary!r} CLI is not installed on PATH",
            "hint": f"Install {binary} or ensure it is on PATH.",
        }
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd or None,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(2.0, min(180.0, float(timeout))),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "tool": binary, "error": f"{binary} timed out after {timeout}s", "exit_code": 124}
    except OSError as exc:
        return {"ok": False, "tool": binary, "error": f"{type(exc).__name__}: {exc}"}

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    parsed: Any = None
    if stdout and stdout[0] in "{[":
        try:
            parsed = json.loads(stdout)
        except ValueError:
            parsed = None
    out: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "tool": binary,
        "exit_code": proc.returncode,
    }
    if parsed is not None:
        out["data"] = parsed
    elif stdout:
        out["stdout"] = stdout[:12000]
    if stderr:
        out["stderr"] = stderr[:4000]
    return out


def _diagnose_paths_inproc(paths: list[str], cwd: str) -> dict[str, Any]:
    """Fast zero-subprocess syntax/AST/symbol diagnostics for one or more file paths."""
    try:
        from tools.file_operations_lint import diagnose_file_inproc
    except Exception:
        diagnose_file_inproc = None

    results: list[dict[str, Any]] = []
    all_ok = True
    for raw in paths:
        full = raw if os.path.isabs(raw) else os.path.join(cwd, raw)
        if diagnose_file_inproc is not None:
            item = diagnose_file_inproc(full)
        else:
            # Minimal stdlib fallback when running standalone without tools package
            try:
                src = open(full, "r", encoding="utf-8-sig", errors="surrogateescape").read()
                if full.endswith(".py"):
                    ast.parse(src.encode("utf-8", "surrogateescape"), filename=full)
                elif full.endswith(".json"):
                    json.loads(src)
                item = {"ok": True, "path": full}
            except Exception as exc:
                item = {"ok": False, "path": full, "error": f"{type(exc).__name__}: {exc}"}
        if not item.get("ok", True):
            all_ok = False
        results.append(item)
    return {"ok": all_ok, "tool": "awgraph", "action": "diagnose", "files": results}


def _parse_json_list_arg(raw: Any) -> list[Any] | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, list) and raw else None


_PROMOTE_VERIFY_KEYS: tuple[str, ...] = (
    "recommended_id",
    "blocked_count",
    "imagined_count",
    "tested_count",
    "pruned_low_voi",
    "futures",
    "goal",
)


def _aw_verify_futures(
    goal_str: str,
    candidates: list[Any],
    extra: dict[str, Any],
    *,
    cwd: str,
    timeout: float,
) -> dict[str, Any]:
    argv = [
        "verify",
        "--goal",
        goal_str,
        "--candidates-json",
        json.dumps(candidates),
        "--cwd",
        cwd,
        "--json",
    ]
    if extra.get("allow_shell_probes") is False:
        argv.append("--no-shell")
    if extra.get("enable_neurons") is False:
        argv.append("--no-neurons")
    if extra.get("enable_fuzz"):
        argv.append("--fuzz")
    if extra.get("use_cache") is False:
        argv.append("--no-cache")
    res = _aw_cli_exec("awmodel", argv, cwd=cwd, timeout=max(timeout, 30.0), module_fallback="awmodel.cli")
    if not res.get("ok") and "not installed" in str(res.get("error") or ""):
        dossier = verify_futures(
            goal_str,
            candidates,
            cwd=cwd,
            allow_shell_probes=extra.get("allow_shell_probes") is not False,
            enable_neurons=extra.get("enable_neurons") is not False,
            enable_fuzz=bool(extra.get("enable_fuzz")),
            use_cache=extra.get("use_cache") is not False,
            timeout=max(timeout, 30.0),
        )
        out: dict[str, Any] = {
            "ok": bool(dossier.get("ok", True)),
            "tool": "awmodel",
            "fallback": "opencopilot_verify_futures",
            "data": dossier,
            "pruning_tree": render_future_pruning_tree(dossier),
        }
        for key in _PROMOTE_VERIFY_KEYS:
            if key in dossier:
                out.setdefault(key, dossier[key])
        return out
    if isinstance(res.get("data"), dict):
        res["pruning_tree"] = render_future_pruning_tree(res["data"])
        for key in _PROMOTE_VERIFY_KEYS:
            if key in res["data"]:
                res.setdefault(key, res["data"][key])
    return res


def _aw_mcts_verify(
    goal_str: str,
    branches: list[Any],
    extra: dict[str, Any],
    *,
    cwd: str,
    timeout: float,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "goal": goal_str,
        "branches": branches,
        "top_k": int(extra.get("top_k") or 3),
        "max_depth": int(extra.get("max_depth") or 2),
        "cwd": cwd,
        "allow_shell_probes": extra.get("allow_shell_probes") is not False,
        "enable_neurons": extra.get("enable_neurons") is not False,
    }
    if extra.get("enable_fuzz"):
        payload["enable_fuzz"] = True
    if extra.get("use_cache") is False:
        payload["use_cache"] = False

    ops_base = str(extra.get("ops_url") or os.environ.get("AITHER_AWSH_URL") or "http://127.0.0.1:8362").strip().rstrip("/")
    router_base = _strip_router_v1(extra.get("router_url") or os.environ.get("AITHER_ROUTER_URL") or _ROUTER_URL())
    endpoints = (
        f"{ops_base}/ops/futures/mcts-verify",
        f"{router_base}/v1/fusion/futures/mcts-verify",
    )
    req_timeout = min(max(float(timeout), 5.0), 30.0)
    for url in endpoints:
        resp = _http_json("POST", url, payload=payload, timeout=req_timeout)
        if (
            isinstance(resp, dict)
            and resp.get("ok") is not False
            and not resp.get("error")
            and (resp.get("tree") is not None or resp.get("futures") is not None or resp.get("recommended_path") is not None)
        ):
            resp.setdefault("ok", True)
            resp["pruning_tree"] = render_future_pruning_tree(resp)
            return resp

    fb = _aw_verify_futures(goal_str, branches, extra, cwd=cwd, timeout=timeout)
    fb["fallback"] = "awmodel_verify"
    return fb


_format_awmodel_attestation = format_receipt_attestation


def _handle_aw(args: dict[str, Any], **_kwargs: Any) -> str:
    """Unified low-token bridge to the native AitherOS ``aw*`` toolchain."""
    tool = str(args.get("tool") or "").strip().lower()
    action = str(args.get("action") or "").strip().lower()
    target = str(args.get("target") or "").strip()
    raw_paths = args.get("paths")
    paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else []
    extra = args.get("args") if isinstance(args.get("args"), dict) else {}
    opts = {**args, **extra}
    cwd = str(opts.get("cwd") or os.getcwd())
    timeout = float(opts.get("timeout") or 30.0)

    if tool == "awgraph":
        act = action or "query"
        if act == "diagnose":
            diag_paths = list(paths)
            if target and target not in diag_paths:
                diag_paths.insert(0, target)
            if not diag_paths:
                return _dumps({"ok": False, "error": "Provide 'target' or 'paths' for awgraph diagnose"})
            return _dumps(_diagnose_paths_inproc(diag_paths, cwd))
        if act == "query":
            if not target:
                return _dumps({"ok": False, "error": "Provide 'target' query text for awgraph query"})
            argv = ["query", target, "--json", "--path", cwd]
            if extra.get("k") is not None:
                argv.extend(["-k", str(int(extra["k"]))])
            if extra.get("hints"):
                argv.extend(["--hints", str(extra["hints"])])
            if extra.get("local"):
                argv.append("--local")
            return _dumps(_aw_cli_exec("awgraph", argv, cwd=cwd, timeout=timeout, module_fallback="awgraph.cli"))
        if act in ("callers", "calls", "impact", "symbols"):
            if not target and act != "symbols":
                return _dumps({"ok": False, "error": f"Provide 'target' symbol name for awgraph {act}"})
            argv = [act] + ([target] if target else []) + ["--json", "--path", cwd]
            return _dumps(_aw_cli_exec("awgraph", argv, cwd=cwd, timeout=timeout, module_fallback="awgraph.cli"))
        if act == "stats":
            return _dumps(_aw_cli_exec("awgraph", ["stats", "--json", "--path", cwd], cwd=cwd, timeout=timeout, module_fallback="awgraph.cli"))
        if act == "index":
            return _dumps(_aw_cli_exec("awgraph", ["index", "--path", cwd], cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awgraph.cli"))
        return _dumps({"ok": False, "error": f"Unknown awgraph action: {act}"})

    if tool == "awgit":
        act = action or "state"
        if act in ("state", "status", "lease-check", "oplog"):
            return _dumps(_aw_cli_exec("awgit", [act], cwd=cwd, timeout=timeout, module_fallback="awgit.cli"))
        if act in ("lease", "lease-acquire", "lease-release", "lease-list"):
            if act == "lease-list" or (act == "lease" and not paths and not target):
                return _dumps(_aw_cli_exec("awgit", ["lease", "list"], cwd=cwd, timeout=timeout, module_fallback="awgit.cli"))
            sub = "release" if act == "lease-release" else str(extra.get("subaction") or "acquire")
            lease_targets = list(paths) + ([target] if target and target not in paths else [])
            if sub in ("acquire", "release", "heartbeat") and not lease_targets:
                return _dumps({"ok": False, "error": f"Provide 'paths' for awgit lease {sub}"})
            return _dumps(_aw_cli_exec("awgit", ["lease", sub, *lease_targets], cwd=cwd, timeout=timeout, module_fallback="awgit.cli"))
        if act == "blob-commit":
            commit_paths = list(paths)
            if not commit_paths:
                return _dumps({"ok": False, "error": "Provide non-empty 'paths' for awgit blob-commit"})
            msg = str(extra.get("message") or target or "").strip()
            if not msg:
                return _dumps({"ok": False, "error": "Provide commit message in 'target' or args.message"})
            argv = ["blob-commit", "-m", msg]
            if extra.get("base"):
                argv.extend(["--base", str(extra["base"])])
            if extra.get("branch"):
                argv.extend(["--branch", str(extra["branch"])])
            if extra.get("advance"):
                argv.append("--advance")
            if extra.get("advance_retries") is not None:
                argv.extend(["--advance-retries", str(int(extra["advance_retries"]))])
            if extra.get("push"):
                argv.append("--push")
            argv.extend(commit_paths)
            return _dumps(_aw_cli_exec("awgit", argv, cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awgit.cli"))
        if act == "diff":
            argv = ["diff"] + ([target] if target else []) + paths
            return _dumps(_aw_cli_exec("awgit", argv, cwd=cwd, timeout=timeout, module_fallback="awgit.cli"))
        if act in ("wt", "worktree"):
            sub = str(extra.get("subaction") or target or "list").strip()
            wt_argv = ["wt", sub] + ([str(extra["name"])] if extra.get("name") else [])
            return _dumps(_aw_cli_exec("awgit", wt_argv, cwd=cwd, timeout=timeout, module_fallback="awgit.cli"))
        return _dumps({"ok": False, "error": f"Unknown awgit action: {act}"})

    if tool == "awflow":
        act = action or "status"
        if act == "self-test":
            return _dumps(_aw_cli_exec("awflow", ["--self-test"], cwd=cwd, timeout=timeout, module_fallback="awflow"))
        if act == "status":
            spec = importlib.util.find_spec("awflow")
            journal_dir = os.path.expanduser(str(extra.get("journal_dir") or "~/.aither/awflow"))
            journals: list[str] = []
            if os.path.isdir(journal_dir):
                try:
                    journals = sorted(os.listdir(journal_dir))[-20:]
                except OSError:
                    journals = []
            return _dumps({
                "ok": spec is not None or shutil.which("awflow") is not None,
                "tool": "awflow",
                "installed": spec is not None or shutil.which("awflow") is not None,
                "cli": shutil.which("awflow") or "",
                "journal_dir": journal_dir,
                "recent_journals": journals,
            })
        if act == "run":
            if not target:
                return _dumps({"ok": False, "error": "Provide workflow script path in 'target' for awflow run"})
            script = target if os.path.isabs(target) else os.path.join(cwd, target)
            if not os.path.isfile(script):
                return _dumps({"ok": False, "error": f"Workflow script not found: {script}"})
            run_args = [str(a) for a in (extra.get("argv") or [])] if isinstance(extra.get("argv"), list) else []
            return _dumps(_aw_cli_exec(sys.executable, [script, *run_args], cwd=cwd, timeout=max(timeout, 120.0)))
        return _dumps({"ok": False, "error": f"Unknown awflow action: {act}"})

    if tool == "awgov":
        act = action or "check"
        if act == "self-test":
            return _dumps(_aw_cli_exec("awgov", ["--self-test"], cwd=cwd, timeout=timeout, module_fallback="awgov"))
        if act == "proposals":
            return _dumps(_aw_cli_exec("awgov", ["proposals"], cwd=cwd, timeout=timeout, module_fallback="awgov"))
        if act in ("check", "status"):
            argv = ["check"]
            tool_name = str(extra.get("tool_name") or target or "").strip()
            if tool_name:
                argv.append(tool_name)
            if isinstance(extra.get("tool_input"), dict):
                argv.extend(["--input", json.dumps(extra["tool_input"])])
            res = _aw_cli_exec("awgov", argv, cwd=cwd, timeout=timeout, module_fallback="awgov")
            if not res.get("ok") and "not installed" in str(res.get("error") or ""):
                res["action"] = act
            return _dumps(res)
        return _dumps({"ok": False, "error": f"Unknown awgov action: {act}"})

    if tool == "awwall":
        act = action or "check"
        policy_prefix = ["--policy-file", str(extra["policy_file"])] if extra.get("policy_file") else []
        if act in ("check", "explain"):
            if not target:
                return _dumps({"ok": False, "error": f"Provide host/URL in 'target' for awwall {act}"})
            return _dumps(_aw_cli_exec("awwall", [*policy_prefix, act, target], cwd=cwd, timeout=timeout, module_fallback="awwall.cli"))
        if act == "list":
            return _dumps(_aw_cli_exec("awwall", [*policy_prefix, "list"], cwd=cwd, timeout=timeout, module_fallback="awwall.cli"))
        if act == "emit":
            fmt = str(extra.get("format") or target or "json").strip()
            return _dumps(_aw_cli_exec("awwall", [*policy_prefix, "emit", fmt], cwd=cwd, timeout=timeout, module_fallback="awwall.cli"))
        return _dumps({"ok": False, "error": f"Unknown awwall action: {act}"})

    if tool == "awtoll":
        act = action or "scan"
        if act == "report":
            act = "scan"
        if act not in ("scan", "repeats", "check", "trend"):
            return _dumps({"ok": False, "error": f"Unknown awtoll action: {act}"})
        argv = [act]
        if target:
            argv.append(target)
        return _dumps(_aw_cli_exec("awtoll", argv, cwd=cwd, timeout=timeout, module_fallback="awtoll.cli"))

    if tool == "awrun":
        act = action or "queue"
        if act in ("queue", "ps", "capacity"):
            return _dumps(_aw_cli_exec("awrun", [act], cwd=cwd, timeout=timeout, module_fallback="awrun.cli"))
        if act in ("status", "cancel"):
            if not target:
                if act == "status":
                    return _dumps(_aw_cli_exec("awrun", ["queue"], cwd=cwd, timeout=timeout, module_fallback="awrun.cli"))
                return _dumps({"ok": False, "error": "Provide run_id in 'target' for awrun cancel"})
            return _dumps(_aw_cli_exec("awrun", [act, target], cwd=cwd, timeout=timeout, module_fallback="awrun.cli"))
        if act == "submit":
            kind = str(extra.get("kind") or "agent").strip()
            argv = ["submit", "--json", "--kind", kind]
            task_str = str(extra.get("task") or target or "").strip()
            if task_str:
                argv.extend(["--task", task_str])
            if extra.get("priority") is not None:
                argv.extend(["--priority", str(extra["priority"])])
            if paths:
                argv.extend(["--paths", *paths])
            return _dumps(_aw_cli_exec("awrun", argv, cwd=cwd, timeout=timeout, module_fallback="awrun.cli"))
        return _dumps({"ok": False, "error": f"Unknown awrun action: {act}"})

    if tool == "awseal":
        act = action or "verify"
        if act == "pubkey":
            return _dumps(_aw_cli_exec("awseal", ["pubkey"], cwd=cwd, timeout=timeout, module_fallback="awseal.cli"))
        if act == "verify":
            verify_target = target or cwd
            argv = ["verify", verify_target]
            if extra.get("key"):
                argv.extend(["--key", str(extra["key"])])
            return _dumps(_aw_cli_exec("awseal", argv, cwd=cwd, timeout=timeout, module_fallback="awseal.cli"))
        if act == "sign":
            sign_target = target or cwd
            argv = ["sign", sign_target]
            if extra.get("subject"):
                argv.extend(["--subject", str(extra["subject"])])
            return _dumps(_aw_cli_exec("awseal", argv, cwd=cwd, timeout=timeout, module_fallback="awseal.cli"))
        return _dumps({"ok": False, "error": f"Unknown awseal action: {act}"})

    if tool == "awdive":
        opts: dict[str, Any] = extra if isinstance(extra, dict) else {}
        act = (action or "status").strip().lower()
        dive_base = os.environ.get("AWDIVE_URL") or f"http://127.0.0.1:{os.environ.get('AWDIVE_PORT', '9452')}"
        dive_base = dive_base.rstrip("/")
        if act in ("health", "status", "integrations"):
            return _dumps(_http_json("GET", f"{dive_base}/{act}", timeout=10.0))
        if act == "observe":
            inc = "1" if opts.get("include_image", False) else "0"
            fresh = "1" if opts.get("fresh", False) else "0"
            max_el = int(opts.get("max_elements") or 40)
            return _dumps(
                _http_json(
                    "GET",
                    f"{dive_base}/observe?include_image={inc}&fresh={fresh}&max_elements={max_el}",
                    timeout=15.0,
                )
            )
        if act == "omnivision":
            if opts.get("push") or target:
                return _dumps(
                    _http_json(
                        "POST",
                        f"{dive_base}/omnivision",
                        payload={
                            "push": True,
                            "kind": str(opts.get("kind") or "observation"),
                            "summary": str(opts.get("summary") or target),
                        },
                        timeout=10.0,
                    )
                )
            lim = int(opts.get("limit") or 5)
            return _dumps(_http_json("GET", f"{dive_base}/omnivision?limit={lim}", timeout=10.0))
        if act in ("run", "guide", "background"):
            goal_str = str(opts.get("goal") or target or "").strip()
            if not goal_str:
                return _dumps({"ok": False, "error": f"Provide goal in 'target' for awdive {act}"})
            payload_d: dict[str, Any] = {"goal": goal_str}
            if opts.get("sandbox"):
                payload_d["sandbox"] = True
            if opts.get("dry_run"):
                payload_d["dry_run"] = True
            return _dumps(_http_json("POST", f"{dive_base}/{act}", payload=payload_d, timeout=30.0))
        if act == "annotate":
            shapes = opts.get("shapes")
            if shapes is None and target:
                try:
                    shapes = json.loads(target)
                except ValueError:
                    return _dumps({"ok": False, "error": "Provide shapes array in args.shapes or JSON in target"})
            if isinstance(shapes, dict):
                shapes = [shapes]
            if not isinstance(shapes, list):
                return _dumps({"ok": False, "error": "Provide shapes list in args.shapes for awdive annotate"})
            return _dumps(_http_json("POST", f"{dive_base}/annotate", payload={"shapes": shapes}, timeout=10.0))
        if act == "instant":
            cmd_str = str(opts.get("command") or target or "").strip()
            if not cmd_str:
                return _dumps({"ok": False, "error": "Provide command phrase in 'target' for awdive instant"})
            payload_i: dict[str, Any] = {"command": cmd_str}
            if opts.get("dry_run"):
                payload_i["dry_run"] = True
            return _dumps(_http_json("POST", f"{dive_base}/instant", payload=payload_i, timeout=10.0))
        if act == "swarm":
            goal_str = str(opts.get("goal") or target or "").strip()
            if not goal_str:
                return _dumps({"ok": False, "error": "Provide goal in 'target' for awdive swarm"})
            payload_s: dict[str, Any] = {
                "goal": goal_str,
                "route": str(opts.get("route") or "auto"),
            }
            if opts.get("spirit"):
                payload_s["spirit"] = str(opts["spirit"])
            if opts.get("mode"):
                payload_s["mode"] = str(opts["mode"])
            return _dumps(_http_json("POST", f"{dive_base}/swarm", payload=payload_s, timeout=45.0))
        if act in ("stop", "clear", "toggle", "show", "hide"):
            return _dumps(_http_json("POST", f"{dive_base}/{act}", payload={}, timeout=10.0))
        return _dumps({"ok": False, "error": f"Unknown awdive action: {act}"})

    if tool == "awpredict":
        act = (action or "status").strip().lower()
        wm_url = _resolve_world_model_url(extra.get("fast_url"))
        if act in ("status", "health"):
            return _dumps(_http_json("GET", f"{wm_url}/health", timeout=3.0))
        if act in ("rollout", "imagine"):
            payload_wm = {
                "state": extra.get("state") or [0.1, 0.2, 0.3, 0.4],
                "actions": extra.get("actions") or [[0.5, 0.0, 0.0, 0.0], [-0.5, 0.0, 0.0, 0.0]],
                "horizon": int(extra.get("horizon") or 4),
                "num_modes": int(extra.get("num_modes") or 4),
                "cvar_alpha": float(extra.get("cvar_alpha") or 0.25),
            }
            return _dumps(_http_json("POST", f"{wm_url}/v1/worldmodel/rollout", payload=payload_wm, timeout=5.0))
        if act == "engines":
            return _dumps(_aw_cli_exec("awpredict", ["engines"], cwd=cwd, timeout=timeout, module_fallback="awpredict.cli"))
        if act == "conforms":
            if not target:
                return _dumps({"ok": False, "error": "Provide 'module:Class' in target for awpredict conforms"})
            return _dumps(_aw_cli_exec("awpredict", ["conforms", target], cwd=cwd, timeout=timeout, module_fallback="awpredict.cli"))
        if act in ("verify", "verify_futures"):
            goal_str = str(opts.get("goal") or target or "").strip()
            candidates = _parse_json_list_arg(opts.get("candidates"))
            if not goal_str or not candidates:
                return _dumps({"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.candidates list for verify_futures"})
            return _dumps(_aw_verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout))
        if act in ("mcts_verify", "mcts-verify"):
            goal_str = str(opts.get("goal") or target or "").strip()
            branches = _parse_json_list_arg(opts.get("branches") or opts.get("candidates"))
            if not goal_str or not branches:
                return _dumps({"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.branches list for mcts_verify"})
            return _dumps(_aw_mcts_verify(goal_str, branches, opts, cwd=cwd, timeout=timeout))
        if act in ("explore", "system_seed", "seed"):
            from agent.system_explorer import (
                explore_workspace_prospector,
                format_system_exploration_block,
                run_system_exploration,
            )
            budget = int(extra.get("budget") or opts.get("budget") or 32)
            refresh = bool(extra.get("refresh") or opts.get("refresh") or extra.get("force"))
            if act in ("system_seed", "seed"):
                seed = run_system_exploration(cwd=cwd, budget=budget, force=refresh, goal=target or "")
                seed["summary"] = format_system_exploration_block(seed)
                return _dumps(seed)
            root_dir = str(extra.get("root") or (paths[0] if paths else "") or cwd).strip()
            return _dumps(explore_workspace_prospector(root=root_dir, budget=budget, goal=target or ""))
        return _dumps({"ok": False, "error": f"Unknown awpredict action: {act}"})

    if tool == "prospector":
        act = (action or "system_seed").strip().lower()
        from agent.system_explorer import (
            explore_workspace_prospector,
            format_system_exploration_block,
            probe_host_topology,
            run_system_exploration,
        )
        budget = int(extra.get("budget") or opts.get("budget") or 32)
        refresh = bool(extra.get("refresh") or opts.get("refresh") or extra.get("force"))
        if act in ("system_seed", "seed", "status"):
            seed = run_system_exploration(cwd=cwd, budget=budget, force=refresh, goal=target or "")
            seed["summary"] = format_system_exploration_block(seed)
            return _dumps(seed)
        if act in ("explore", "localize", "map"):
            root_dir = str(extra.get("root") or (paths[0] if paths else "") or cwd).strip()
            return _dumps(explore_workspace_prospector(root=root_dir, budget=budget, goal=target or ""))
        if act in ("host", "topology", "drives", "volumes"):
            return _dumps({"ok": True, "topology": probe_host_topology()})
        return _dumps({"ok": False, "error": f"Unknown prospector action: {act}. Use system_seed, explore, localize, topology, or status."})

    if tool == "awm":
        act = (action or "status").strip().lower()
        argv = [act]
        if target:
            argv.append(target)
        if extra.get("scope"):
            argv.extend(["--scope", str(extra["scope"])])
        if extra.get("limit") is not None:
            argv.extend(["--limit", str(int(extra["limit"]))])
        return _dumps(_aw_cli_exec("awm", argv, cwd=cwd, timeout=timeout, module_fallback="awm.cli"))

    if tool == "awrepl":
        act = (action or "run").strip().lower()
        if act in ("status", "reset"):
            return _dumps(_aw_cli_exec("awrepl", [act], cwd=cwd, timeout=timeout, module_fallback="awrepl.cli"))
        code = str(extra.get("code") or target or "").strip()
        if not code:
            return _dumps({"ok": False, "error": "Provide Python snippet in 'target' or args.code for awrepl"})
        return _dumps(_aw_cli_exec("awrepl", ["eval", code], cwd=cwd, timeout=timeout, module_fallback="awrepl.cli"))

    if tool == "awrecurse":
        act = (action or "ask").strip().lower()
        if act == "status":
            has_pkg = importlib.util.find_spec("awrecurse") is not None
            return _dumps({"ok": has_pkg or shutil.which("awrecurse") is not None, "tool": "awrecurse", "importable": has_pkg, "cli": shutil.which("awrecurse") or ""})
        file_path = str(extra.get("file") or (paths[0] if paths else "") or "").strip()
        query_str = str(extra.get("query") or target or "").strip()
        if not file_path or not query_str:
            return _dumps({"ok": False, "error": "Provide file in paths[0]/args.file and question in target/args.query"})
        return _dumps(_aw_cli_exec("awrecurse", ["ask", file_path, query_str], cwd=cwd, timeout=max(timeout, 60.0), module_fallback="awrecurse.cli"))

    if tool in ("awrise", "awroutine"):
        act = (action or "list").strip().lower()
        if act in ("list", "status", "verdict", "history"):
            argv = [act] + ([target] if target else [])
            return _dumps(_aw_cli_exec("awrise", argv, cwd=cwd, timeout=timeout, module_fallback="awrise.cli"))
        if act in ("enable", "disable", "run"):
            if not target:
                return _dumps({"ok": False, "error": f"Provide wake/routine name in 'target' for {tool} {act}"})
            return _dumps(_aw_cli_exec("awrise", [act, target], cwd=cwd, timeout=timeout, module_fallback="awrise.cli"))
        if act == "add":
            name = str(extra.get("name") or target or "").strip()
            cron = str(extra.get("cron") or "").strip()
            prompt_str = str(extra.get("prompt") or "").strip()
            if not name or not cron or not prompt_str:
                return _dumps({"ok": False, "error": "Provide name, args.cron, and args.prompt for awrise/awroutine add"})
            argv = ["add", name, "--cron", cron, "--executor", str(extra.get("executor") or "agent"), "--prompt", prompt_str]
            return _dumps(_aw_cli_exec("awrise", argv, cwd=cwd, timeout=timeout, module_fallback="awrise.cli"))
        return _dumps({"ok": False, "error": f"Unknown {tool} action: {act}"})

    if tool == "microsec":
        act = (action or "triage").strip().lower()
        if act == "status":
            bin_path = shutil.which("awzeal-microsec") or shutil.which("awnix-microsec-verify") or ""
            return _dumps({
                "ok": bool(bin_path or importlib.util.find_spec("awpatch") is not None),
                "tool": "microsec",
                "binary": bin_path,
                "awpatch_installed": importlib.util.find_spec("awpatch") is not None,
            })
        if act == "verify":
            exe = shutil.which("awnix-microsec-verify") or shutil.which("awzeal-microsec")
            if exe:
                return _dumps(_aw_cli_exec(exe, ["--json"], cwd=cwd, timeout=timeout))
            return _dumps({"ok": False, "error": "awnix-microsec-verify / awzeal-microsec binary not on PATH"})
        payload_ms = str(extra.get("payload") or target or "")
        return _dumps(microsec_triage(payload_ms, upper_verdict=True))

    if tool == "awneuron":
        act = (action or "fire").strip().lower()
        if act in ("list", "doctor"):
            return _dumps(_aw_cli_exec("awneuron", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awneuron.cli"))
        if act in ("fire", "swarm"):
            q = str(extra.get("query") or target or "status").strip()
            argv = ["fire", q, "--cwd", cwd, "--json"]
            if extra.get("only"):
                argv.extend(["--only", ",".join(extra["only"]) if isinstance(extra["only"], list) else str(extra["only"])])
            if extra.get("all"):
                argv.append("--all")
            return _dumps(_aw_cli_exec("awneuron", argv, cwd=cwd, timeout=timeout, module_fallback="awneuron.cli"))
        if act in ("evolve_rules", "evolve-rules"):
            try:
                from awneuron.rule_evolution import RuleEvolutionEngine

                engine_kwargs: dict[str, Any] = {}
                if extra.get("store_path"):
                    engine_kwargs["store_path"] = str(extra["store_path"])
                if extra.get("ledger_path"):
                    engine_kwargs["ledger_path"] = str(extra["ledger_path"])
                engine = RuleEvolutionEngine(**engine_kwargs)
                evolve_kwargs: dict[str, Any] = {}
                if extra.get("min_surprise") is not None:
                    evolve_kwargs["min_surprise"] = float(extra["min_surprise"])
                report = engine.evolve_from_ledger(**evolve_kwargs)
                if hasattr(report, "to_dict") and callable(report.to_dict):
                    out: dict[str, Any] = dict(report.to_dict())
                elif isinstance(report, dict):
                    out = dict(report)
                else:
                    out = {"result": report}
                out.setdefault("ok", True)
                out.setdefault("tool", "awneuron")
                out.setdefault("action", "evolve_rules")
                return _dumps(out)
            except Exception as exc:
                return _dumps(
                    {
                        "ok": False,
                        "tool": "awneuron",
                        "action": "evolve_rules",
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
        return _dumps({"ok": False, "error": f"Unknown awneuron action: {act}"})

    if tool == "awmodel":
        act = (action or "status").strip().lower()
        if act in ("status", "doctor"):
            return _dumps(_aw_cli_exec("awmodel", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli"))
        if act == "imagine":
            state_s = json.dumps(extra.get("state") or [0.1, 0.2, 0.3, 0.4])
            acts_s = json.dumps(extra.get("actions") or [[0.5, 0.0, 0.0, 0.0], [-0.5, 0.0, 0.0, 0.0]])
            return _dumps(_aw_cli_exec("awmodel", ["imagine", "--state", state_s, "--actions", acts_s, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli"))
        if act == "predict":
            act_name = str(extra.get("action_name") or target or "noop")
            state_json = json.dumps(extra.get("state_slots") or {})
            return _dumps(_aw_cli_exec("awmodel", ["predict", "--state-json", state_json, "--action", act_name, "--json"], cwd=cwd, timeout=timeout, module_fallback="awmodel.cli"))
        if act == "receipts":
            argv = ["receipts", "--json"]
            if extra.get("limit") is not None:
                argv.extend(["--limit", str(int(extra["limit"]))])
            return _dumps(_aw_cli_exec("awmodel", argv, cwd=cwd, timeout=timeout, module_fallback="awmodel.cli"))
        if act == "dream":
            wm_url = _resolve_world_model_url(extra.get("fast_url"))
            dream_payload: dict[str, Any] = {}
            if extra.get("epochs") is not None:
                dream_payload["epochs"] = int(extra["epochs"])
            if extra.get("min_surprise") is not None:
                dream_payload["min_surprise"] = float(extra["min_surprise"])
            return _dumps(
                _http_json(
                    "POST",
                    f"{wm_url}/v1/worldmodel/dream",
                    payload=dream_payload,
                    timeout=max(timeout, 15.0),
                )
            )
        if act == "federate":
            wm_url = _resolve_world_model_url(extra.get("fast_url"))
            fed_payload: dict[str, Any] = {}
            raw_peers = extra.get("peer_urls")
            if isinstance(raw_peers, str) and raw_peers.strip():
                fed_payload["peer_urls"] = [u.strip() for u in raw_peers.split(",") if u.strip()]
            elif isinstance(raw_peers, list):
                fed_payload["peer_urls"] = [str(u).strip() for u in raw_peers if str(u).strip()]
            elif target and target.startswith(("http://", "https://")):
                fed_payload["peer_urls"] = [target]
            if isinstance(extra.get("peers"), list):
                fed_payload["peers"] = extra["peers"]
            if extra.get("local_weight") is not None:
                fed_payload["local_weight"] = float(extra["local_weight"])
            return _dumps(
                _http_json(
                    "POST",
                    f"{wm_url}/v1/worldmodel/federate",
                    payload=fed_payload,
                    timeout=max(timeout, 15.0),
                )
            )
        if act == "attest":
            rec_res = _aw_cli_exec(
                "awmodel",
                ["receipts", "--limit", "1", "--json"],
                cwd=cwd,
                timeout=timeout,
                module_fallback="awmodel.cli",
            )
            if not rec_res.get("ok"):
                if "not installed" in str(rec_res.get("error") or ""):
                    return _dumps(attest_latest_receipt())
                return _dumps(
                    {
                        "ok": False,
                        "tool": "awmodel",
                        "action": "attest",
                        "error": rec_res.get("error") or rec_res.get("stderr") or "awmodel receipts failed",
                    }
                )
            data = rec_res.get("data")
            receipts = (
                data.get("receipts")
                if isinstance(data, dict) and isinstance(data.get("receipts"), list)
                else (data if isinstance(data, list) else [])
            )
            if not receipts or not isinstance(receipts[0], dict):
                return _dumps(
                    {
                        "ok": False,
                        "tool": "awmodel",
                        "action": "attest",
                        "error": "No signed verification receipts found in ledger",
                    }
                )
            return _dumps(_format_awmodel_attestation(receipts[0]))
        if act in ("verify", "verify_futures"):
            goal_str = str(opts.get("goal") or target or "").strip()
            candidates = _parse_json_list_arg(opts.get("candidates"))
            if not goal_str or not candidates:
                return _dumps({"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.candidates list for awmodel verify_futures"})
            return _dumps(_aw_verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout))
        if act in ("mcts_verify", "mcts-verify"):
            goal_str = str(opts.get("goal") or target or "").strip()
            branches = _parse_json_list_arg(opts.get("branches") or opts.get("candidates"))
            if not goal_str or not branches:
                return _dumps({"ok": False, "error": "Provide goal (target/args.goal) and non-empty args.branches list for awmodel mcts_verify"})
            return _dumps(_aw_mcts_verify(goal_str, branches, opts, cwd=cwd, timeout=timeout))
        if act in ("verify_pr", "verify-pr"):
            pr_target = str(
                target or extra.get("target") or extra.get("pr") or extra.get("diff") or ""
            ).strip()
            if not pr_target:
                return _dumps(
                    {
                        "ok": False,
                        "error": "Provide target (PR number, diff file, or git ref) for awmodel verify_pr",
                    }
                )
            argv = ["verify-pr", pr_target, "--cwd", cwd]
            if extra.get("repo"):
                argv.extend(["--repo", str(extra["repo"])])
            if extra.get("goal"):
                argv.extend(["--goal", str(extra["goal"])])
            if extra.get("enable_fuzz") or extra.get("fuzz"):
                argv.append("--fuzz")
            if extra.get("use_cache") is False or extra.get("no_cache"):
                argv.append("--no-cache")
            if extra.get("attest"):
                argv.append("--attest")
            argv.append("--json")
            res = _aw_cli_exec(
                "awmodel",
                argv,
                cwd=cwd,
                timeout=max(timeout, 30.0),
                module_fallback="awmodel.cli",
            )
            if isinstance(res.get("data"), dict) and isinstance(res["data"].get("futures"), list):
                res["pruning_tree"] = render_future_pruning_tree(res["data"])
            return _dumps(res)
        if act == "observatory":
            wm_url = _resolve_world_model_url(extra.get("fast_url"))
            cal_url = f"{wm_url}/v1/worldmodel/calibration"
            cal = _http_json("GET", cal_url, timeout=min(max(timeout, 2.0), 10.0))
            cal_ok = isinstance(cal, dict) and cal.get("ok") is not False and "error" not in cal
            return _dumps(
                {
                    "ok": cal_ok,
                    "tool": "awmodel",
                    "action": "observatory",
                    "observatory_url": f"{wm_url}/",
                    "url": f"{wm_url}/",
                    "calibration_url": cal_url,
                    "healthy": cal_ok,
                    "calibration": cal,
                }
            )
        return _dumps({"ok": False, "error": f"Unknown awmodel action: {act}"})

    if tool == "awharness":
        act = (action or "status").strip().lower()
        if act in ("parts", "status", "doctor"):
            return _dumps(_aw_cli_exec("awharness", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awharness.cli"))
        if act == "up":
            argv = ["up", "--json"] + (["--dry-run"] if extra.get("dry_run") else [])
            return _dumps(_aw_cli_exec("awharness", argv, cwd=cwd, timeout=max(timeout, 30.0), module_fallback="awharness.cli"))
        return _dumps({"ok": False, "error": f"Unknown awharness action: {act}"})

    if tool == "awengine":
        act = (action or "status").strip().lower()
        if act in ("status", "doctor"):
            return _dumps(_aw_cli_exec("awengine", [act, "--json"], cwd=cwd, timeout=timeout, module_fallback="awengine.cli"))
        if act == "tick":
            argv = ["tick", "--world", str(extra.get("world") or target or "default"), "--steps", str(int(extra.get("steps") or 1)), "--json"]
            return _dumps(_aw_cli_exec("awengine", argv, cwd=cwd, timeout=timeout, module_fallback="awengine.cli"))
        if act == "dream":
            q = str(extra.get("query") or target or "forecast system state")
            argv = ["dream", "--query", q, "--horizon", str(int(extra.get("horizon") or 4)), "--json"]
            return _dumps(_aw_cli_exec("awengine", argv, cwd=cwd, timeout=timeout, module_fallback="awengine.cli"))
        return _dumps({"ok": False, "error": f"Unknown awengine action: {act}"})

    if tool == "bricks":
        act = (action or "status").strip().lower()
        if act in ("status", "probe"):
            if "probe_planes" in opts:
                probe_planes = bool(opts["probe_planes"])
            else:
                probe_planes = not bool(opts.get("no_planes", False))
            return _dumps(probe_bricks(probe_planes=probe_planes))
        if act in ("install-plan", "install_plan"):
            plan = install_plan()
            if opts.get("include_optional"):
                plan["install_cmd_with_optional"] = install_command(include_optional=True)
            return _dumps(plan)
        if act == "triage":
            payload_ms = str(opts.get("payload") or target or "")
            return _dumps(microsec_triage(payload_ms, upper_verdict=True))
        if act in ("verify", "verify_futures"):
            goal_str = str(opts.get("goal") or target or "").strip()
            candidates = _parse_json_list_arg(opts.get("candidates"))
            if not goal_str or not candidates:
                return _dumps({"ok": False, "error": "Provide goal (target/args.goal) and non-empty candidates list for bricks verify"})
            return _dumps(_aw_verify_futures(goal_str, candidates, opts, cwd=cwd, timeout=timeout))
        if act == "run":
            brick = str(opts.get("brick") or target or "").strip()
            if not brick:
                return _dumps({"ok": False, "error": "Provide brick name in 'target' or args.brick for bricks run"})
            brick_action = str(opts.get("brick_action") or opts.get("subaction") or "status").strip()
            brick_target = str(opts.get("brick_target") or "").strip()
            return _dumps(run_brick(brick, action=brick_action, target=brick_target))
        return _dumps({"ok": False, "error": f"Unknown bricks action: {act}"})

    return _dumps({"ok": False, "error": f"Unknown aw* tool: {tool}. Expected one of awpredict, prospector, awm, awgraph, awrepl, awrecurse, awgit, awrise, awroutine, microsec, awneuron, awmodel, awharness, awengine, awflow, awgov, awwall, awtoll, awrun, awseal, awdive, bricks."})


_AW_STACK_TOOLS: list[tuple[str, str, dict[str, Any], Any]] = [
    (
        "aither_aw",
        "Run native AitherOS aw* cognitive, security & umbrella tools (awpredict, prospector, awm, awgraph, awrepl, awrecurse, awgit, awrise/awroutine, microsec, awneuron, awmodel, awharness, awengine, awflow, awgov, awwall, awtoll, awrun, awseal, awdive, bricks).",
        {
            "name": "aither_aw",
            "description": "Unified native AitherOS aw* stack: awpredict, prospector, awm, awgraph, awrepl, awrecurse, awgit, awrise/awroutine, microsec, awneuron, awmodel, awharness, awengine, awflow, awgov, awwall, awtoll, awrun, awseal, awdive, bricks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool": {
                        "type": "string",
                        "enum": [
                            "awpredict",
                            "prospector",
                            "awm",
                            "awgraph",
                            "awrepl",
                            "awrecurse",
                            "awgit",
                            "awrise",
                            "awroutine",
                            "microsec",
                            "awneuron",
                            "awmodel",
                            "awharness",
                            "awengine",
                            "awflow",
                            "awgov",
                            "awwall",
                            "awtoll",
                            "awrun",
                            "awseal",
                            "awdive",
                            "bricks",
                        ],
                    },
                    "action": {
                        "type": "string",
                        "description": "Sub-action (e.g. status/rollout/engines, recall, query/callers/impact, eval, ask, state/lease/wt, list/add/run, triage, fire, dream, verify_pr, observatory).",
                    },
                    "target": {"type": "string", "description": "Query, symbol, path, host, payload, or message."},
                    "paths": {"type": "array", "items": {"type": "string"}, "description": "File paths for diagnose, lease, commit, or recurse."},
                    "args": {"type": "object", "description": "Structured options (cwd, state, actions, cron, prompt, key, format)."},
                },
                "required": ["tool"],
            },
        },
        _handle_aw,
    ),
]


_TOOLS: list[tuple[str, str, dict[str, Any], Any]] = [
    (
        "aither_fusion",
        "Delegate a coding, refactor, build, or QA task to AitherOS Fusion ($0 local sovereign preset by default).",
        {
            "name": "aither_fusion",
            "description": "Delegate a coding, refactor, build, or QA task to AitherOS Fusion (default preset='sovereign', $0 local GPU + mesh peers + Ignis verifier).",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Clear engineering or QA task description."},
                    "preset": {"type": "string", "enum": ["sovereign", "balanced", "max"], "default": "sovereign"},
                    "mode": {"type": "string", "enum": ["code_edit", "qa", "clean_room", "research", "legal_research", "writing"], "default": "code_edit"},
                    "workspace_dir": {"type": "string", "description": "Target repo/workspace directory."},
                },
                "required": ["task"],
            },
        },
        _handle_fusion,
    ),
    (
        "aither_router",
        "Inspect Aither Router (:8150), local awzeal-d (:8126), and GPU-wide posture (LLMs, embeddings, Plane-1 Chatterbox/SANA/Kimodo, leases, and render collision guard).",
        {
            "name": "aither_router",
            "description": "Inspect Aither Router (:8150), local awzeal-d (:8126), or full GPU-wide model posture (action='posture': LLMs, embeddings, Plane-1 voice/SANA/Kimodo, active leases, and unleased CUDA collision guard).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["health", "models", "posture", "local_models", "policy", "usage", "bricks"], "default": "health"},
                },
            },
        },
        _handle_router,
    ),
    (
        "aither_awsh",
        "Control local and remote awsh fleet nodes (:8363/:8362/AitherMesh/Cloud): discover nodes, list unified sessions across all machines, spawn/steer/interrupt/end sessions locally or remotely, broadcast directives across sessions, launch swarms, and answer decision cards.",
        {
            "name": "aither_awsh",
            "description": "Control local & remote awsh fleet: health/nodes/sessions/sessions_all/decisions/swarms/swarm_launch/broadcast, spawn awdk/aither/claude/group harnesses on any node, send input (/input), wait for idle, read events, interrupt/end, or run bounded solve.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["health", "nodes", "sessions", "sessions_all", "decisions", "swarms", "swarm_launch", "broadcast", "spawn", "send", "status", "wait", "events", "interrupt", "end", "solve"],
                        "default": "health",
                    },
                    "node": {"type": "string", "description": "Optional target fleet node id or label (e.g. local, workstation, peer-gpu, cloud:<id>)"},
                    "harness": {"type": "string", "default": "awdk"},
                    "session_id": {"type": "string"},
                    "prompt": {"type": "string"},
                    "cwd": {"type": "string"},
                    "model_profile": {"type": "string"},
                    "verify_cmd": {"type": "string"},
                    "timeout": {"type": "integer", "default": 60},
                    "after": {"type": "integer", "default": 0},
                    "limit": {"type": "integer", "default": 50},
                },
                "required": ["action"],
            },
        },
        _handle_awsh,
    ),
    (
        "aither_gateway",
        "Discover and call ANY AitherOS, Genesis, Aitherium, fleet (fleet_runtime_status, fleet_unit_logs, fleet_runtime_action), awrise, awdesk, or tool-pack capability via AitherMCPGateway (:8182).",
        {
            "name": "aither_gateway",
            "description": "Discover (`action='find'`, `query='fleet logs'`, returns exact parameter names) or invoke (`action='call'`, `tool='fleet_unit_logs'`, `arguments={...}`) tools on AitherMCPGateway (:8182).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["health", "find", "call", "discover", "agents", "skills"], "default": "find"},
                    "query": {"type": "string", "description": "Space-separated keyword filter for action='find' (e.g. 'fleet logs', 'genesis', 'mail', 'deploy')."},
                    "tool": {"type": "string", "description": "Exact tool name for action='call' (e.g. 'fleet_runtime_status', 'fleet_unit_logs')."},
                    "arguments": {"type": "object", "description": "JSON arguments for action='call'."},
                    "limit": {"type": "integer", "default": 12},
                },
                "required": ["action"],
            },
        },
        _handle_gateway,
    ),
    (
        "aither_ask",
        "Ask a specialist AitherOS spirit (aither, demi, atlas, lyra, genesis) on $0 local AitherZeal-35B silicon.",
        {
            "name": "aither_ask",
            "description": "Ask a specialist AitherOS spirit (aither, demi, atlas, lyra, genesis) on $0 local AitherZeal-35B silicon.",
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "enum": ["aither", "demi", "atlas", "lyra", "genesis"], "default": "aither"},
                    "prompt": {"type": "string", "description": "Question or brief for the specialist spirit."},
                },
                "required": ["prompt"],
            },
        },
        _handle_ask,
    ),
]


def register(ctx: Any) -> None:
    """Register the 5 thin AitherOS orchestration tools (toolset ``aitheros``)
    plus the unified low-token ``aither_aw`` bridge (toolset ``aw_stack``)."""
    for name, desc, schema, handler in _TOOLS:
        ctx.register_tool(
            name=name,
            toolset="aitheros",
            schema=schema,
            handler=handler,
            description=desc,
        )
    for name, desc, schema, handler in _AW_STACK_TOOLS:
        ctx.register_tool(
            name=name,
            toolset="aw_stack",
            schema=schema,
            handler=handler,
            description=desc,
        )


__all__ = [
    "BRICK_ALIASES",
    "COGNITIVE_BRICKS",
    "register",
    "render_future_pruning_tree",
]
