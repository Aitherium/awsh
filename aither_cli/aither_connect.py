"""Native Aitherium Platform Gateway, AitherMesh, and On-Device connector (awsh v4).

Replaces raw IP/model guessing and upstream Hermes's standalone ``hermes-gateway.service``
with live Aitherium platform integration:

- Authenticates via ``adk login`` (RFC 8628 device flow -> ``~/.aither/auth.json``).
- Connects to the live Aitherium Platform Gateway (``https://gateway.aitherium.com/v1``)
  and fetches the REAL live accessible model catalog from ``/v1/models``.
- Separates Aitherium Cloud Gateway, AitherMesh Direct GPU, and true On-Device local
  runtimes so phone/CPU setups never get bogus 35B server defaults.
"""

from __future__ import annotations

import concurrent.futures
import errno
import http.client
import ipaddress
import json
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional


AITHERIUM_GATEWAY_URL = "https://gateway.aitherium.com/v1"
AITHERIUM_MCP_URL = "https://mcp.aitherium.com/mcp"
AITHERIUM_MCP_HEALTH_URL = "https://mcp.aitherium.com/health"
AITHERBITS_MODEL_ID = "aitherbits-4b-v2"
AITHERBITS_LABEL = "AitherBits-4B-v2 (2.40 GiB PTQ1_0 on-device CPU/Edge)"

_AITHERMESH_NET = ipaddress.ip_network("100.64.0.0/10")

AITHER_MESH_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("https://127.0.0.1:8150/v1", "Local Aither Router & Copilot Fusion (:8150 TLS)"),
    ("https://fusion.a30.services/v1", "Aither Copilot Fusion (fusion.a30.services)"),
    ("http://127.0.0.1:10000/v1", "Local RTX 5070 AitherZeal-35B (:10000)"),
    ("http://127.0.0.1:8126/v1", "Local RTX 5090 AitherZeal-35B (:8126)"),
)

ON_DEVICE_ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("http://127.0.0.1:10000/v1", "On-device awnix RTX 5070 AitherZeal (:10000)"),
    ("http://127.0.0.1:8126/v1", "On-device awzeal / AitherZeal (:8126)"),
    ("http://127.0.0.1:8080/v1", "On-device llama-server (:8080)"),
    ("http://127.0.0.1:11434/v1", "On-device Ollama (:11434)"),
)


def _is_internal_tls_host(hostname: str | None) -> bool:
    """True for loopback or AitherMesh CGNAT (100.64.0.0/10) hosts using internal TLS."""
    if not hostname:
        return False
    host = hostname.strip().lower().strip("[]")
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host) in _AITHERMESH_NET
    except ValueError:
        return False


def _ssl_context_for_url(url: str) -> ssl.SSLContext | None:
    """Return an SSLContext suited to *url* (None for plain HTTP).

    Loopback (127.0.0.1 / localhost / ::1) and AitherMesh (100.64.0.0/10)
    endpoints serve internal AitherOS self-signed TLS certs, so cert
    verification is relaxed there unless ``AITHER_VERIFY_INTERNAL_TLS=1``.
    Public HTTPS hosts always use the system CA bundle.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        return None
    verify_internal = os.environ.get("AITHER_VERIFY_INTERNAL_TLS", "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    if not verify_internal and _is_internal_tls_host(parsed.hostname):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


def read_aither_auth_json(path: Path | None = None) -> dict[str, str]:
    """Read ``~/.aither/auth.json`` (never logs or prints secret tokens).

    Supports both flat ``{access_token, token, base_url}`` and multi-profile
    ``{active_profile, profiles: {name: {access_token, token, base_url}}}``.
    """
    auth_path = path if path is not None else (Path.home() / ".aither" / "auth.json")
    empty = {"token": "", "base_url": "", "profile": ""}
    if not auth_path.is_file():
        return empty
    try:
        data: Any = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty

    flat_tok = str(data.get("access_token") or data.get("token") or "").strip()
    if flat_tok:
        return {
            "token": flat_tok,
            "base_url": str(data.get("base_url") or data.get("api_url") or "").strip(),
            "profile": str(data.get("active_profile") or "default").strip(),
        }

    profiles = data.get("profiles")
    if isinstance(profiles, dict):
        active = str(data.get("active_profile") or "").strip()
        order = ([active] if active in profiles else []) + [
            k for k in ("idp.aitherium.com", "gateway.aitherium.com", "api.aitherium.com", "cloud", "local")
            if k in profiles
        ] + list(profiles.keys())
        seen: set[str] = set()
        for name in order:
            if name in seen:
                continue
            seen.add(name)
            prof = profiles.get(name)
            if not isinstance(prof, dict):
                continue
            tok = str(prof.get("access_token") or prof.get("token") or "").strip()
            if tok:
                return {
                    "token": tok,
                    "base_url": str(prof.get("base_url") or prof.get("api_url") or "").strip(),
                    "profile": name,
                }
    return empty


def check_aither_mcp_gateway(token: str = "", timeout: float = 4.0) -> dict[str, Any]:
    """Check ``https://mcp.aitherium.com/health`` and optional JSON-RPC ``initialize``."""
    info: dict[str, Any] = {"healthy": False, "url": AITHERIUM_MCP_URL, "backends": 0, "initialized": False}
    try:
        req = urllib.request.Request(AITHERIUM_MCP_HEALTH_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                info["healthy"] = data.get("status") == "healthy"
                info["backends"] = int((data.get("backends") or {}).get("checked", 0))
    except Exception:
        return info

    if token:
        try:
            body = json.dumps({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "aither-tui", "version": "4.3.0"},
                },
            }).encode("utf-8")
            req2 = urllib.request.Request(
                AITHERIUM_MCP_URL,
                data=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "User-Agent": "Mozilla/5.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=timeout) as resp2:
                info["initialized"] = 200 <= resp2.status < 300
        except Exception:
            pass
    return info


def configure_aither_mcp_servers(config: dict, token: str = "") -> list[str]:
    """Wire lean AitherOS plugin + remove bloated/broken unrouted MCP entries.

    Dumping raw 200-tool ``mcp.aitherium.com/mcp`` schemas into ``mcp_servers`` overflows
    context (~35k tokens on turn 1) and hangs startup on mobile devices. Instead, use the
    bundled 5-tool ``aitheros`` plugin (~900 tokens) backed by AitherMCPGateway + AitherOS
    Gateway, while keeping ``context_length`` honest and pruning legacy broken entries.
    """
    mcp_cfg = config.get("mcp_servers")
    if isinstance(mcp_cfg, dict):
        # Remove previously injected broken `--routed` stdio and unrouted 200-tool HTTP entry
        for stale in ("aitheros", "aitherium_mcp"):
            mcp_cfg.pop(stale, None)
        if not mcp_cfg:
            config.pop("mcp_servers", None)

    plugins_cfg = config.setdefault("plugins", {})
    if isinstance(plugins_cfg, dict):
        plugins_cfg["aitheros"] = {
            "enabled": True,
            "gateway_url": "https://gateway.aitherium.com",
            "mcp_url": AITHERIUM_MCP_URL,
        }

    # Keep first-turn prefill lean (<2k tokens) on mobile & local models
    disabled = list(config.get("disabled_toolsets") or [])
    if "skills" not in disabled:
        disabled.append("skills")
    config["disabled_toolsets"] = disabled

    return [
        "plugins.aitheros (5-tool lean orchestrator -> gateway.aitherium.com + mcp.aitherium.com)",
    ]


def setup_aither_mcp(config: dict) -> None:
    """Interactive Aitherium MCP Gateway & routed stdio setup (`aither setup mcp`)."""
    from aither_cli.config import save_config
    from aither_cli.setup import print_header, print_info, print_success, print_warning, prompt_yes_no

    print_header("Aitherium MCP Gateway & Tools")
    auth = read_aither_auth_json()
    if not auth["token"]:
        print_warning("No ~/.aither/auth.json session found — MCP gateway tools work best after `adk login`.")
        if prompt_yes_no("Run `adk login` now?", default=True):
            _run_adk_login_interactive()
            auth = read_aither_auth_json()

    probe = check_aither_mcp_gateway(token=auth["token"])
    if probe["healthy"]:
        extra = " · JSON-RPC initialize OK" if probe["initialized"] else ""
        print_success(f"AitherMCPGateway LIVE ({AITHERIUM_MCP_URL} · {probe['backends']} backends{extra}).")
    else:
        print_warning(f"Could not reach {AITHERIUM_MCP_HEALTH_URL} right now — wiring config anyway.")

    wired = configure_aither_mcp_servers(config, token=auth["token"])
    save_config(config)
    for item in wired:
        print_info(f"  + {item}")
    print_success("Aitherium MCP servers configured in ~/.aither/tui/config.yaml.")


def check_adk_harness_health(url: str = "http://127.0.0.1:8362/health", timeout: float = 1.2) -> bool:
    """Return True if the local ``adk-harness.service`` daemon responds 200."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


_TLS_MISMATCH_MARKERS: tuple[str, ...] = (
    "record layer failure",
    "wrong version number",
    "packet length too long",
    "http request",
    "http_request",
    "bad status line",
    "remote end closed connection",
    "eof occurred in violation of protocol",
    "unexpected_eof_while_reading",
    "handshake failure",
    "sslv3_alert",
    "tlsv1_alert",
    "tlsv1",
)

_CERT_VERIFY_MARKERS: tuple[str, ...] = (
    "certificate_verify_failed",
    "certificate verify failed",
    "self-signed certificate",
    "self signed certificate",
    "unable to get local issuer certificate",
    "hostname mismatch",
    "doesn't match",
)


def _iter_exc_chain(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException) and id(reason) not in seen:
            cur = reason
            continue
        cur = cur.__cause__ or cur.__context__


def _is_cert_verification_error(exc: BaseException) -> bool:
    """True when TLS failed certificate/hostname verification (never downgrade to HTTP)."""
    for cur in _iter_exc_chain(exc):
        if isinstance(cur, ssl.SSLCertVerificationError):
            return True
        msg = str(cur).lower()
        if any(marker in msg for marker in _CERT_VERIFY_MARKERS):
            return True
    return False


def _is_connection_reset_error(exc: BaseException) -> bool:
    """True when a peer reset/closed the connection (e.g. TLS listener rejecting plain HTTP)."""
    for cur in _iter_exc_chain(exc):
        if isinstance(cur, (ConnectionResetError, BrokenPipeError, EOFError)):
            return True
        if getattr(cur, "errno", None) in (errno.ECONNRESET, errno.EPIPE):
            return True
        msg = str(cur).lower()
        if (
            "connection reset by peer" in msg
            or "errno 104" in msg
            or "broken pipe" in msg
            or "connectionreseterror" in msg
            or "brokenpipeerror" in msg
            or "eoferror" in msg
        ):
            return True
    return False


def _is_timeout_error(exc: BaseException) -> bool:
    for cur in _iter_exc_chain(exc):
        if isinstance(cur, TimeoutError):
            return True
        msg = str(cur).lower()
        if "timed out" in msg or "timeout" in msg:
            return True
    return False


def _is_tls_scheme_mismatch(exc: BaseException) -> bool:
    """True when an HTTP/HTTPS request hit the opposite scheme (e.g. HTTPS to HTTP standby)."""
    if _is_cert_verification_error(exc):
        return False
    for cur in _iter_exc_chain(exc):
        if isinstance(cur, (ssl.SSLError, http.client.BadStatusLine, http.client.RemoteDisconnected)):
            return True
        msg = str(cur).lower()
        if any(marker in msg for marker in _TLS_MISMATCH_MARKERS):
            return True
    return False


def _alternate_scheme_url(base_url: str) -> str | None:
    """Swap ``https`` <-> ``http`` for HTTP/HTTPS endpoints with a valid hostname."""
    try:
        parsed = urllib.parse.urlparse(base_url.strip())
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    alt_scheme = "http" if scheme == "https" else "https"
    return urllib.parse.urlunparse(parsed._replace(scheme=alt_scheme))


_alternate_router_8150_url = _alternate_scheme_url


def _allows_https_downgrade(url: str) -> bool:
    """True when downgrading ``https -> http`` on a scheme mismatch is safe and intended."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if not host:
        return False
    if _is_internal_tls_host(host) or parsed.port == 8150:
        return True
    for env_k in ("AITHER_ROUTER_URL", "AWROUTER_URL", "AITHER_MICROSCHEDULER_URL", "AITHER_ROUTER_HOST"):
        raw = os.environ.get(env_k, "").strip()
        if not raw:
            continue
        if raw.startswith(("http://", "https://")):
            env_host = (urllib.parse.urlparse(raw).hostname or "").strip().lower().strip("[]")
            if env_host and env_host == host:
                return True
        elif raw.lower().strip("[]").split(":", 1)[0] == host:
            return True
    try:
        from aither_cli.local_discovery import _enrolled_mesh_peers

        for _slug, _lbl, peer_host in _enrolled_mesh_peers():
            if peer_host.strip().lower().strip("[]") == host:
                return True
    except Exception:
        pass
    return False


def _should_retry_alternate_scheme(
    url: str,
    exc: BaseException,
    *,
    allow_downgrade: bool | None = None,
) -> bool:
    """True when a failed HTTP/HTTPS request should retry the opposite scheme."""
    if _is_cert_verification_error(exc):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme == "http":
        return (
            _is_tls_scheme_mismatch(exc)
            or _is_connection_reset_error(exc)
            or (parsed.port == 8150 and _is_timeout_error(exc))
        )
    if scheme == "https":
        can_downgrade = _allows_https_downgrade(url) if allow_downgrade is None else allow_downgrade
        return bool(can_downgrade and _is_tls_scheme_mismatch(exc))
    return False


def _fetch_live_models_once(
    base_url: str,
    token: str = "",
    timeout: float = 5.0,
) -> tuple[str, list[tuple[str, str]], BaseException | None]:
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
    }
    parsed = urllib.parse.urlparse(base_url)
    if _is_internal_tls_host(parsed.hostname):
        headers["X-Priority"] = "critical"
        headers["X-Caller-Priority"] = "0"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    ssl_ctx = _ssl_context_for_url(base_url)
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/models", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_ctx) as resp:
            if not (200 <= resp.status < 300):
                return f"http_{resp.status}", [], None
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            raw_items = payload.get("data") if isinstance(payload, dict) else []
            out: list[tuple[str, str]] = []
            fallback_all: list[tuple[str, str]] = []
            if isinstance(raw_items, list):
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    mid = str(item.get("id") or "").strip()
                    if not mid:
                        continue
                    if item.get("accessible") is False:
                        continue
                    label = str(item.get("display_name") or mid).strip()
                    fallback_all.append((mid, label))
                    am = item.get("aither")
                    if isinstance(am, dict):
                        if am.get("available") is False or am.get("parked") or am.get("alias_of"):
                            continue
                    out.append((mid, label))
            return "live", (out or fallback_all), None
    except urllib.error.HTTPError as exc:
        return ("auth_required" if exc.code in (401, 403) else f"http_{exc.code}"), [], exc
    except Exception as exc:
        return "unreachable", [], exc


def probe_live_models_with_fallback(
    base_url: str,
    token: str = "",
    timeout: float = 5.0,
) -> tuple[str, str, list[tuple[str, str]]]:
    """Fetch ``/models`` and auto-negotiate ``https``/``http`` on internal :8150 standby mismatches.

    Returns ``(effective_base_url, status, models)``.
    """
    status, models, exc = _fetch_live_models_once(base_url, token=token, timeout=timeout)
    if status == "unreachable" and exc is not None and _should_retry_alternate_scheme(base_url, exc):
        alt_url = _alternate_scheme_url(base_url)
        if alt_url:
            alt_status, alt_models, _ = _fetch_live_models_once(alt_url, token=token, timeout=timeout)
            if alt_status != "unreachable":
                return alt_url, alt_status, alt_models
    return base_url, status, models


def fetch_live_models(
    base_url: str,
    token: str = "",
    timeout: float = 5.0,
) -> tuple[str, list[tuple[str, str]]]:
    """Fetch live accessible ``(model_id, display_name)`` pairs from ``<base_url>/models``.

    Returns ``(status, models)`` where status is ``"live"``, ``"auth_required"``,
    ``"http_<code>"``, or ``"unreachable"``. Supports internal self-signed TLS
    for loopback and AitherMesh (100.64.0.0/10) Aither Router endpoints, as well
    as plain-HTTP :8150 standby fallback.
    """
    _eff_url, status, models = probe_live_models_with_fallback(base_url, token=token, timeout=timeout)
    return status, models


def probe_endpoints(
    candidates: tuple[tuple[str, str], ...],
    token: str = "",
    timeout: float = 1.8,
) -> list[dict[str, Any]]:
    """Probe candidate OpenAI-compatible endpoints in parallel, preserving order."""
    if not candidates:
        return []
    if len(candidates) == 1:
        base_url, label = candidates[0]
        eff_url, status, models = probe_live_models_with_fallback(base_url, token=token, timeout=timeout)
        return [{"url": eff_url, "label": label, "status": status, "models": models}]

    def _one(entry: tuple[str, str]) -> dict[str, Any]:
        base_url, label = entry
        eff_url, status, models = probe_live_models_with_fallback(base_url, token=token, timeout=timeout)
        return {"url": eff_url, "label": label, "status": status, "models": models}

    max_workers = min(len(candidates), 6)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        return list(pool.map(_one, candidates))


_MESH_PEER_PORTS: tuple[tuple[str, int, str], ...] = (
    ("https", 8150, "Router TLS"),
    ("http", 8126, "AitherZeal"),
    ("http", 8124, "AitherZeal"),
)


def _normalize_host_endpoint(raw: str, *, scheme: str, default_port: int) -> str:
    """Turn a host, host:port, or full URL into an OpenAI-compatible ``.../v1`` endpoint."""
    val = raw.strip().rstrip("/")
    if val.startswith(("http://", "https://")):
        return val if val.endswith("/v1") else f"{val}/v1"
    tail = val.rsplit("]", 1)[-1] if val.startswith("[") else val
    host_port = val if ":" in tail else f"{val}:{default_port}"
    return f"{scheme}://{host_port}/v1"


def _mesh_probe_candidates() -> tuple[tuple[str, str], ...]:
    """Build local + dynamically enrolled AitherMesh & env-override probe candidates."""
    candidates: list[tuple[str, str]] = list(AITHER_MESH_ENDPOINTS)
    seen: set[str] = {url for url, _ in candidates}

    def _add(url: str, label: str) -> None:
        if url not in seen:
            seen.add(url)
            candidates.append((url, label))

    router_host = os.environ.get("AITHER_ROUTER_HOST", "").strip()
    if router_host:
        router_url = _normalize_host_endpoint(router_host, scheme="https", default_port=8150)
        _add(router_url, f"AitherMesh Router & Copilot Fusion ({router_host}:8150 TLS)")

    spark_host = os.environ.get("AITHER_SPARK_HOST", "").strip()
    if spark_host:
        spark_url = _normalize_host_endpoint(spark_host, scheme="http", default_port=8124)
        _add(spark_url, f"DGX Spark AitherZeal-35B ({spark_host}:8124)")

    try:
        from aither_cli.local_discovery import _enrolled_mesh_peers
        peers = _enrolled_mesh_peers()
    except (ImportError, OSError, ValueError):
        peers = []
    for _slug, peer_label, host in peers:
        for scheme, port, role in _MESH_PEER_PORTS:
            _add(f"{scheme}://{host}:{port}/v1", f"AitherMesh · {peer_label} {role} ({host}:{port})")

    return tuple(candidates)


def probe_aither_local_and_mesh(
    token: str = "",
    timeout: float = 1.8,
) -> list[dict[str, Any]]:
    """Auto-probe local & enrolled AitherMesh Router (:8150 TLS) and GPU endpoints."""
    return probe_endpoints(_mesh_probe_candidates(), token=token, timeout=timeout)


def _run_adk_login_interactive() -> bool:
    """Launch ``adk login`` (RFC 8628 device flow) so the user authenticates cleanly."""
    adk_bin = shutil.which("adk")
    if not adk_bin:
        return False
    try:
        proc = subprocess.run([adk_bin, "login"], check=False)
        return proc.returncode == 0
    except OSError:
        return False


def _choose_model_from_live_list(
    models: list[tuple[str, str]],
    fallback_default: str,
) -> str:
    from aither_cli.setup import prompt, prompt_choice

    if not models:
        return (prompt("Model ID", fallback_default) or fallback_default).strip()
    labels = [
        f"{mid}  —  {disp}" if disp and disp != mid else mid
        for mid, disp in models
    ]
    labels.append("Enter custom model ID")
    pick = prompt_choice("Select a live model:", labels, 0)
    if pick < len(models):
        return models[pick][0]
    return (prompt("Model ID", fallback_default) or fallback_default).strip()


def _pick_detected_local_or_mesh(auth_token: str) -> tuple[str, str, str, int | None] | None:
    """Auto-detect running local or enrolled AitherMesh servers and let the user pick one."""
    from aither_cli.local_discovery import discover_live_local_endpoints
    from aither_cli.setup import print_warning, prompt, prompt_choice

    discovered = discover_live_local_endpoints(refresh=True)
    if discovered:
        ep_labels = [
            f"{ep.name} — {len(ep.models)} model(s) ({', '.join(ep.models[:3])})"
            for ep in discovered
        ]
        ep_pick = 0 if len(discovered) == 1 else prompt_choice("Select a detected AI server:", ep_labels, 0)
        ep = discovered[ep_pick]
        model_id = _choose_model_from_live_list([(m, m) for m in ep.models], ep.models[0])
        return ep.slug, ep.base_url, model_id, ep.context_length

    probes = probe_aither_local_and_mesh(token=auth_token, timeout=2.0)
    live = [p for p in probes if p["status"] == "live"]
    if live:
        ep_labels = [f"{p['label']} — LIVE ({len(p['models'])} models)" for p in live]
        ep_pick = 0 if len(live) == 1 else prompt_choice("Select a detected AI server:", ep_labels, 0)
        chosen = live[ep_pick]
        model_id = _choose_model_from_live_list(chosen["models"], AUTO_CONNECT_DEFAULT_MODEL)
        return "custom", chosen["url"], model_id, None

    print_warning("No running local AI server was found (checked Ollama, LM Studio, llama-server, awzeal-d, Aither Router).")
    base_url = (prompt("Server OpenAI-compatible URL", "http://127.0.0.1:11434/v1") or "http://127.0.0.1:11434/v1").strip()
    base_url, _, models = probe_live_models_with_fallback(base_url, token=auth_token, timeout=3.0)
    model_id = _choose_model_from_live_list(models, AUTO_CONNECT_DEFAULT_MODEL)
    return "custom", base_url, model_id, None


def setup_aither_connect(config: dict) -> None:
    """Interactive plain-English setup for Aitherium Cloud, detected local/mesh servers, or managed local download."""
    from aither_cli.model_setup_flows_local import _model_flow_local, local_models_available
    from aither_cli.setup import (
        print_header,
        print_info,
        print_success,
        print_warning,
        prompt,
        prompt_choice,
        prompt_yes_no,
    )

    print_header("Connect Aither")
    print_info(
        "Sign in with Aitherium for cloud models, connect to a local AI already\n"
        "running on this computer (Ollama, LM Studio, local GPU), or download a\n"
        "free local AI model automatically."
    )

    if check_adk_harness_health():
        print_success("Local Aither harness is running on http://127.0.0.1:8362.")

    mode_pick = prompt_choice(
        "Where should Aither run your AI?",
        [
            "Sign in with Aitherium (cloud models + your devices — opens browser)",
            "Use a local or network AI server (auto-detects Ollama, LM Studio, local GPUs)",
            "Download & run a free local AI on this computer (no account needed)",
            "Enter a custom server URL (OpenAI-compatible)",
        ],
        0,
    )

    provider = "custom"
    context_length: int | None = None

    if mode_pick == 0:
        auth = read_aither_auth_json()
        status, models = fetch_live_models(AITHERIUM_GATEWAY_URL, token=auth["token"], timeout=6.0)
        if not auth["token"] or status == "auth_required":
            print_info("Sign in with your browser to connect your Aitherium account.")
            if prompt_yes_no("Open Aitherium sign-in now?", default=True):
                _run_adk_login_interactive()
                auth = read_aither_auth_json()
                status, models = fetch_live_models(AITHERIUM_GATEWAY_URL, token=auth["token"], timeout=6.0)

        if status == "live" and models:
            print_success(f"Signed in to Aitherium ({len(models)} models available).")
            model_id = _choose_model_from_live_list(models, models[0][0])
        else:
            print_warning(
                f"Aitherium cloud gateway could not be reached right now ({status}). "
                f"Using default '{AITHERBITS_MODEL_ID}' — you can switch anytime with /model."
            )
            model_id = _choose_model_from_live_list(
                [("aitherzeal-35b", "AitherZeal-35B (flagship)"), (AITHERBITS_MODEL_ID, AITHERBITS_LABEL)],
                AITHERBITS_MODEL_ID,
            )
        base_url = AITHERIUM_GATEWAY_URL
        api_key = auth["token"] or "aither-free"

    elif mode_pick == 1:
        auth = read_aither_auth_json()
        picked = _pick_detected_local_or_mesh(auth["token"])
        if picked is None:
            return
        provider, base_url, model_id, context_length = picked
        api_key = auth["token"] or "no-key-required"

    elif mode_pick == 2:
        if local_models_available():
            _model_flow_local(config)
            return
        probes = probe_endpoints(ON_DEVICE_ENDPOINTS, timeout=1.5)
        live = [p for p in probes if p["status"] == "live"]
        if not live:
            print_warning(
                "No local AI server is running on this computer yet. "
                "Install Ollama (https://ollama.com) or LM Studio, or sign in with Aitherium."
            )
            if prompt_yes_no("Go back and pick another option?", default=True):
                setup_aither_connect(config)
                return
            base_url = (prompt("Local server URL", "http://127.0.0.1:11434/v1") or "http://127.0.0.1:11434/v1").strip()
            model_id = (prompt("Model name", AITHERBITS_MODEL_ID) or AITHERBITS_MODEL_ID).strip()
        else:
            ep_labels = [f"{p['label']} — LIVE ({len(p['models'])} models)" for p in live]
            ep_pick = 0 if len(live) == 1 else prompt_choice("Select a local AI runtime:", ep_labels, 0)
            chosen = live[ep_pick]
            base_url = chosen["url"]
            model_id = _choose_model_from_live_list(chosen["models"], AITHERBITS_MODEL_ID)
        api_key = "no-key-required"

    else:
        base_url = (prompt("Custom OpenAI-compatible URL", AITHERIUM_GATEWAY_URL) or AITHERIUM_GATEWAY_URL).strip()
        api_key = (prompt("API key (leave blank if local / not needed)", "", password=True) or "no-key-required").strip()
        _, models = fetch_live_models(
            base_url,
            token="" if api_key in ("aither-local", "no-key-required") else api_key,
            timeout=4.0,
        )
        model_id = _choose_model_from_live_list(models, AUTO_CONNECT_DEFAULT_MODEL)

    wired_mcp = apply_aither_connection(
        config,
        base_url=base_url,
        model_id=model_id,
        api_key=api_key,
        provider=provider,
        context_length=context_length,
    )
    print_success(f"Connected Aither -> {base_url} (model: {model_id}).")
    if wired_mcp:
        print_success(f"Connected tools: {', '.join(wired_mcp)}")


def apply_aither_connection(
    config: dict,
    *,
    base_url: str,
    model_id: str,
    api_key: str,
    provider: str = "custom",
    context_length: int | None = None,
) -> list[str]:
    """Persist an Aither Router / Local GPU / Aitherium Gateway connection cleanly."""
    from aither_cli.config import save_config, save_env_value

    resolved_ctx = context_length or (65536 if "35b" in model_id or "coding" in model_id else 32768)
    config["model"] = {
        "provider": provider or "custom",
        "base_url": base_url,
        "default": model_id,
        "context_length": resolved_ctx,
    }
    skills_cfg = config.get("skills")
    if not isinstance(skills_cfg, dict):
        skills_cfg = config["skills"] = {}
    skills_cfg["index_mode"] = "lazy"
    # Keep Turn-1 prompt lean (~2k tokens instead of 8.8k+ from unused toolsets)
    # while keeping terminal, file, web, memory, and lean plugins.aitheros active.
    disabled = list(config.get("disabled_toolsets") or [])
    for ts in LEAN_DISABLED_TOOLSETS:
        if ts not in disabled:
            disabled.append(ts)
    config["disabled_toolsets"] = disabled
    auth_now = read_aither_auth_json()
    wired_mcp = configure_aither_mcp_servers(config, token=auth_now["token"])
    save_config(config)
    save_env_value("OPENAI_BASE_URL", base_url)
    save_env_value("OPENAI_API_KEY", api_key)
    save_env_value("AITHER_GATEWAY_URL", "https://gateway.aitherium.com")
    save_env_value("AITHER_MCP_URL", AITHERIUM_MCP_URL)
    if auth_now["token"]:
        save_env_value("AITHER_AUTH_TOKEN", auth_now["token"])
    # Stop any stale auto-started local session daemon so the next `aither` launch
    # immediately boots with the newly saved model, gateway URL, and lean toolsets.
    _stop_stale_local_daemon()
    return wired_mcp


def run_aither_connect_wizard(config: dict | None = None) -> None:
    """Entry point invoked by first-run interactive setup."""
    from aither_cli.config import load_config

    cfg = config if isinstance(config, dict) else (load_config() or {})
    setup_aither_connect(cfg)


def _stop_stale_local_daemon() -> None:
    """Terminate any idle auto-started local session daemon after config changes."""
    import os
    import signal
    try:
        from aither_cli.config import get_hermes_home
        home = get_hermes_home()
    except Exception:
        home = Path.home() / ".aither" / "tui"
    pid_file = home / "gateway.pid"
    if pid_file.is_file():
        try:
            raw = pid_file.read_text(encoding="utf-8").strip()
            pid = int(json.loads(raw).get("pid", 0)) if raw.startswith("{") else int(raw)
            if pid > 1 and pid != os.getpid():
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    for stale in (home / "gateway.sock", pid_file):
        try:
            if stale.exists():
                stale.unlink()
        except OSError:
            pass


AUTO_CONNECT_DEFAULT_MODEL = AITHERBITS_MODEL_ID
LEAN_DISABLED_TOOLSETS = ("skills", "rl", "browser", "vision", "tts", "image_generation", "cronjob", "honcho")
_RECONCILE_CLOUD_PROVIDERS = (
    "google-ai-ultra",
    "anthropic",
    "openai-codex",
    "nous",
    "deepseek",
    "openrouter",
    "google",
    "openai-api",
    "xai",
)


def _is_local_or_mesh_url(url: str) -> bool:
    host = (urllib.parse.urlparse(str(url or "").strip()).hostname or "").strip().lower().strip("[]")
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host) in _AITHERMESH_NET
    except ValueError:
        return False


def _is_auxiliary_npc_endpoint(ep) -> bool:
    """True for small local game-NPC / sidecar servers (e.g. xybrid-local 350M-1B) that should
    not outrank an already-authenticated primary coding/chat provider."""
    name_low = str(getattr(ep, "name", "") or "").lower()
    if "xybrid" in name_low:
        return True
    models = tuple(getattr(ep, "models", ()) or ())
    if models and all(("npc" in m.lower() or "350m" in m.lower()) for m in models):
        return True
    return False


def _evict_provider_models_cache_for_url(base_url: str) -> None:
    """Remove stale cached model lists for *base_url* from provider_models_cache.json."""
    target = str(base_url or "").strip().rstrip("/").lower()
    if not target:
        return
    try:
        from aither_cli.config import get_hermes_home
        cache_path = Path(get_hermes_home()) / "provider_models_cache.json"
    except Exception:
        cache_path = Path.home() / ".aither" / "tui" / "provider_models_cache.json"
    if not cache_path.is_file():
        return
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        prefix = f"custom:{target}"
        drop_keys = [k for k in data if str(k).lower().startswith(prefix)]
        if drop_keys:
            for k in drop_keys:
                data.pop(k, None)
            cache_path.write_text(json.dumps(data), encoding="utf-8")
    except (OSError, ValueError):
        pass


def _refresh_custom_provider_entry(config: dict, base_url: str, live_ids: list[str]) -> bool:
    """Keep matching ``custom_providers`` entries aligned with live ``/v1/models``."""
    target = str(base_url or "").strip().rstrip("/").lower()
    cprovs = config.get("custom_providers")
    if not target or not isinstance(cprovs, list) or not live_ids:
        return False
    live_lower = {m.lower() for m in live_ids}
    primary = live_ids[0]
    changed = False
    for entry in cprovs:
        if not isinstance(entry, dict):
            continue
        ebase = str(entry.get("base_url") or "").strip().rstrip("/").lower()
        if ebase != target:
            continue
        cur_m = str(entry.get("model") or "").strip()
        if cur_m and cur_m.lower() not in live_lower:
            entry["model"] = primary
            changed = True
        models_val = entry.get("models")
        if isinstance(models_val, dict):
            stale_keys = [k for k in models_val if str(k).lower() not in live_lower]
            if stale_keys or primary not in models_val:
                entry["models"] = {mid: {} for mid in live_ids}
                changed = True
        elif isinstance(models_val, list):
            if any(str(k).lower() not in live_lower for k in models_val) or primary not in models_val:
                entry["models"] = list(live_ids)
                changed = True
    return changed


def _pick_first_authenticated_provider() -> Optional[tuple[str, str]]:
    """Return ``(provider, default_model)`` for the first already-authenticated non-local provider."""
    try:
        from aither_cli.runtime_provider import resolve_runtime_provider
        from aither_cli.models import get_default_model_for_provider
    except Exception:
        return None
    for cand_prov in _RECONCILE_CLOUD_PROVIDERS:
        try:
            rt = resolve_runtime_provider(requested=cand_prov)
        except Exception:
            continue
        if not isinstance(rt, dict):
            continue
        has_creds = bool(rt.get("api_key") or rt.get("credential_pool"))
        if not has_creds:
            continue
        cand_model = str(rt.get("model") or get_default_model_for_provider(cand_prov) or "").strip()
        if cand_model:
            return cand_prov, cand_model
    return None


def reconcile_unavailable_default_model(
    *,
    quiet: bool = False,
    allow_in_tests: bool = False,
) -> Optional[dict]:
    """Self-heal a stale local/mesh ``model.default`` that is unreachable or no longer served.

    Only inspects local loopback and AitherMesh (100.64.0.0/10) custom routes — never touches
    explicitly configured cloud providers. Opt out with ``AITHER_AUTO_RECONCILE_MODEL=0``.
    """
    if os.environ.get("AITHER_AUTO_RECONCILE_MODEL", "").strip().lower() in {"0", "false", "no", "off"}:
        return None
    if not allow_in_tests and (
        os.environ.get("HERMES_TEST_ISOLATION") == "1" or os.environ.get("PYTEST_CURRENT_TEST")
    ):
        return None
    try:
        from aither_cli.config import load_config, save_config
        config = load_config() or {}
    except (ImportError, OSError, ValueError):
        return None

    model_cfg = config.get("model")
    if not isinstance(model_cfg, dict):
        return None
    cur_provider = str(model_cfg.get("provider") or "").strip()
    cur_base_url = str(model_cfg.get("base_url") or "").strip()
    cur_model = str(model_cfg.get("default") or "").strip()

    is_custom_local_mesh = (
        _is_local_or_mesh_url(cur_base_url)
        or cur_provider.lower().startswith(("custom:local-", "custom:mesh-"))
    )
    if not is_custom_local_mesh:
        return None

    probe_url = cur_base_url
    if not probe_url and cur_provider:
        try:
            from aither_cli.local_discovery import resolve_discovered_endpoint
            dep = resolve_discovered_endpoint(cur_provider)
            if dep is not None:
                probe_url = dep.base_url
        except Exception:
            pass
    if not probe_url:
        return None

    is_loopback = (urllib.parse.urlparse(probe_url).hostname or "").strip().lower() in {"127.0.0.1", "localhost", "::1"}
    eff_url, status, live_pairs = probe_live_models_with_fallback(
        probe_url, token="", timeout=0.8 if is_loopback else 1.2
    )
    live_ids = [m[0] for m in live_pairs if m and m[0] and m[0].lower() != "default"] or [
        m[0] for m in live_pairs if m and m[0]
    ]

    # Case 1: Configured local/mesh endpoint IS reachable and serving models.
    if status == "live" and live_ids:
        live_lower = {m.lower() for m in live_ids}
        cprov_changed = _refresh_custom_provider_entry(config, eff_url, live_ids)
        if cur_model and cur_model.lower() in live_lower:
            if cprov_changed:
                try:
                    save_config(config)
                except (OSError, ValueError):
                    pass
                _evict_provider_models_cache_for_url(eff_url)
            return None
        new_model = live_ids[0]
        model_cfg["default"] = new_model
        model_cfg["base_url"] = eff_url
        try:
            save_config(config)
        except (OSError, ValueError):
            return None
        _evict_provider_models_cache_for_url(eff_url)
        _stop_stale_local_daemon()
        if not quiet:
            sys.stderr.write(
                f"\033[36m◈ Aither\033[0m \033[2m— '{cur_model or '(unset)'}' is not served on {eff_url}; "
                f"switched default to live '{new_model}'. Use /model to change.\033[0m\n"
            )
            sys.stderr.flush()
        return {
            "reason": "model_unavailable_on_endpoint",
            "old_model": cur_model,
            "new_model": new_model,
            "provider": cur_provider,
            "base_url": eff_url,
        }

    # Case 2: Configured local/mesh endpoint is unreachable or serving 0 models.
    try:
        from aither_cli.local_discovery import discover_live_local_endpoints
        discovered = [
            ep for ep in discover_live_local_endpoints(refresh=True, include_mesh=True, allow_in_tests=allow_in_tests)
            if ep.models
        ]
    except Exception:
        discovered = []

    primary_eps = [ep for ep in discovered if not _is_auxiliary_npc_endpoint(ep)]
    aux_eps = [ep for ep in discovered if _is_auxiliary_npc_endpoint(ep)]

    new_provider = ""
    new_base_url: Optional[str] = None
    new_model = ""
    new_ctx: Optional[int] = None
    display_target = ""

    if primary_eps:
        ep = primary_eps[0]
        new_provider = ep.slug
        new_base_url = ep.base_url
        new_model = ep.models[0]
        new_ctx = ep.context_length
        display_target = ep.name
        _refresh_custom_provider_entry(config, ep.base_url, list(ep.models))
    else:
        auth_pick = _pick_first_authenticated_provider()
        if auth_pick is not None:
            new_provider, new_model = auth_pick
            display_target = new_provider
        else:
            auth = read_aither_auth_json()
            if auth.get("token"):
                gw_status, gw_models = fetch_live_models(
                    AITHERIUM_GATEWAY_URL, token=auth["token"], timeout=2.5
                )
                if gw_status == "live" and gw_models:
                    new_provider = "custom"
                    new_base_url = AITHERIUM_GATEWAY_URL
                    new_model = gw_models[0][0]
                    display_target = AITHERIUM_GATEWAY_URL
            if not new_model and aux_eps:
                ep = aux_eps[0]
                new_provider = ep.slug
                new_base_url = ep.base_url
                new_model = ep.models[0]
                new_ctx = ep.context_length
                display_target = ep.name

    if not new_provider or not new_model:
        return None

    new_block: dict = {
        "provider": new_provider,
        "default": new_model,
    }
    if new_base_url:
        new_block["base_url"] = new_base_url
        new_block["api_mode"] = "chat_completions"
    if new_ctx:
        new_block["context_length"] = new_ctx
    config["model"] = new_block
    try:
        save_config(config)
    except (OSError, ValueError):
        return None
    _evict_provider_models_cache_for_url(probe_url)
    _stop_stale_local_daemon()
    if not quiet:
        sys.stderr.write(
            f"\033[36m◈ Aither\033[0m \033[2m— '{cur_model or cur_provider}' ({probe_url}) is offline; "
            f"switched default to {display_target} ({new_model}). Use /model to change.\033[0m\n"
        )
        sys.stderr.flush()
    return {
        "reason": "endpoint_unreachable",
        "old_provider": cur_provider,
        "old_model": cur_model,
        "old_base_url": probe_url,
        "provider": new_provider,
        "new_model": new_model,
        "base_url": new_base_url or "",
    }


def _in_test_isolation() -> bool:
    return bool(os.environ.get("HERMES_TEST_ISOLATION") or os.environ.get("PYTEST_CURRENT_TEST"))


def _shared_config_candidates(path: Path | None, *, allow_in_tests: bool) -> list[Path]:
    import contextlib
    if path is not None:
        return [path]
    candidates: list[Path] = []
    with contextlib.suppress(ImportError, OSError, ValueError):
        from hermes_constants import get_hermes_home
        home_dir = Path(get_hermes_home())
        if home_dir.parent.name == ".aither":
            candidates.append(home_dir.parent / "config.json")
    user_home = Path.home()
    if allow_in_tests or not _in_test_isolation():
        candidates.append(user_home / ".aither" / "config.json")
    else:
        # Honor monkeypatched Path.home() or redirected HOME in isolated tests without reading the host home.
        with contextlib.suppress(ImportError, KeyError, OSError):
            import pwd
            real_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
            if user_home.resolve() != real_home:
                candidates.append(user_home / ".aither" / "config.json")
    return candidates


def read_aither_shared_config(path: Path | None = None, *, allow_in_tests: bool = False) -> dict[str, str]:
    """Read ``~/.aither/config.json`` written by ``adk`` (e.g. ``adk bonsai-local``).

    Returns normalized ``{"inference_url", "default_model", "default_backend"}``
    (empty strings when missing, unreadable, or lacking a valid HTTP(S) URL).
    """
    empty = {"inference_url": "", "default_model": "", "default_backend": ""}
    cfg_path = next((p for p in _shared_config_candidates(path, allow_in_tests=allow_in_tests) if p.is_file()), None)
    if cfg_path is None:
        return empty
    try:
        data: Any = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    raw_url = str(data.get("inference_url") or data.get("base_url") or "").strip().rstrip("/")
    if raw_url and not raw_url.lower().startswith(("http://", "https://")):
        raw_url = ""
    model = str(data.get("default_model") or data.get("inference_model") or data.get("model") or "").strip()
    backend = str(data.get("default_backend") or data.get("setup_backend") or "").strip()
    return {"inference_url": raw_url, "default_model": model, "default_backend": backend}


def _config_has_explicit_model(model_cfg: Any) -> bool:
    if isinstance(model_cfg, str):
        return bool(model_cfg.strip())
    if not isinstance(model_cfg, dict):
        return False
    prov = str(model_cfg.get("provider") or "").strip().lower()
    base = str(model_cfg.get("base_url") or "").strip()
    default_m = str(model_cfg.get("default") or model_cfg.get("model") or "").strip()
    return bool(base or default_m or (prov and prov != "auto"))


def _shared_config_choice(shared: dict[str, str], local_live: list[Any]) -> Optional[tuple[str, str, str, Optional[int], str]]:
    url = shared.get("inference_url", "")
    if not url:
        return None
    norm = url.rstrip("/").lower()
    matched = next((ep for ep in local_live if ep.base_url.rstrip("/").lower() == norm), None)
    model_id = shared.get("default_model", "")
    if matched is not None:
        chosen_model = model_id or (matched.models[0] if matched.models else "")
        return matched.slug, matched.base_url, chosen_model, matched.context_length, matched.name
    if not model_id:
        status, live_models = fetch_live_models(url, timeout=1.5)
        if status == "live" and live_models:
            model_id = live_models[0][0]
    backend = shared.get("default_backend") or "aither-shared"
    return "custom", url, model_id, None, f"{backend} ({url})"


def auto_connect_from_aither_auth(*, quiet: bool = False) -> bool:
    """Zero-touch first run: connects a fresh Aither TUI home automatically.

    Checks ``~/.aither/config.json`` (written by ``adk bonsai-local`` / ``adk backend set``),
    then any already-running local AI server on ``127.0.0.1`` (Ollama, LM Studio,
    ``llama-server``, ``awzeal-d``, AitherCore, AitherNode, local bridge), then a
    signed-in ``~/.aither/auth.json`` (``adk login``) for the Aitherium Gateway.
    Opt out with ``AITHER_AUTO_CONNECT=0``. Returns True when it configured the home.
    """
    if os.environ.get("AITHER_AUTO_CONNECT", "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    auth = read_aither_auth_json()
    has_auth_token = bool(auth.get("token"))
    shared = read_aither_shared_config()
    try:
        from aither_cli.local_discovery import discover_live_local_endpoints
        local_live = discover_live_local_endpoints(include_mesh=False)
    except (ImportError, OSError, ValueError):
        local_live = []
    first_local = next((ep for ep in local_live if ep.models), None)
    shared_pick = _shared_config_choice(shared, local_live)
    if shared_pick is None and first_local is None and not has_auth_token:
        return False
    try:
        from aither_cli.config import load_config, save_config
        config = load_config() or {}
    except (ImportError, OSError, ValueError):
        return False
    if _config_has_explicit_model(config.get("model")):
        return False  # already configured — never overwrite a user's choice

    ctx_len: Optional[int] = None
    if shared_pick is not None:
        chosen_provider, chosen_url, model_id, ctx_len, display_target = shared_pick
    elif first_local is not None:
        chosen_provider = first_local.slug
        chosen_url = first_local.base_url
        model_id = first_local.models[0]
        ctx_len = first_local.context_length
        display_target = first_local.name
    else:
        chosen_provider = "custom"
        chosen_url = AITHERIUM_GATEWAY_URL
        env_model = (os.environ.get("AITHER_DEFAULT_MODEL") or "").strip()
        if env_model:
            model_id = env_model
        else:
            gw_status, gw_models = fetch_live_models(
                AITHERIUM_GATEWAY_URL, token=auth["token"], timeout=3.0
            )
            model_id = gw_models[0][0] if (gw_status == "live" and gw_models) else AUTO_CONNECT_DEFAULT_MODEL
        ctx_len = 65536 if "35b" in model_id or "coding" in model_id else 32768
        display_target = chosen_url

    model_block: dict[str, Any] = {
        "provider": chosen_provider,
        "base_url": chosen_url,
        "default": model_id,
    }
    if ctx_len:
        model_block["context_length"] = ctx_len
    config["model"] = model_block
    skills_cfg = config.get("skills")
    if not isinstance(skills_cfg, dict):
        skills_cfg = config["skills"] = {}
    skills_cfg.setdefault("index_mode", "lazy")
    disabled = list(config.get("disabled_toolsets") or [])
    disabled.extend(ts for ts in LEAN_DISABLED_TOOLSETS if ts not in disabled)
    config["disabled_toolsets"] = disabled
    if has_auth_token:
        configure_aither_mcp_servers(config, token=auth["token"])
    try:
        save_config(config)
    except (OSError, ValueError):
        return False
    if not quiet:
        sys.stderr.write(
            f"\033[36m◈ Aither\033[0m \033[2m— ready with {display_target} "
            f"({model_id}). Switch anytime with /model\033[0m\n"
        )
        sys.stderr.flush()
    return True
