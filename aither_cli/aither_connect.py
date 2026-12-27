"""Native Aitherium Platform Gateway, AitherMesh, and On-Device connector (awsh v4).

Replaces raw IP/model guessing and upstream Aither's standalone ``aither-gateway.service``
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
import re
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
AITHERIUM_MCP_V1_URL = "https://mcp.aitherium.com/v1"
AITHERIUM_MCP_URL = "https://mcp.aitherium.com/mcp"
AITHERIUM_MCP_HEALTH_URL = "https://mcp.aitherium.com/health"
FUSION_CLOUD_URL = "https://fusion.a30.services/v1"
LOCAL_FUSION_URL = "https://127.0.0.1:8150/v1"
LOCAL_FUSION_HTTP_URL = "http://127.0.0.1:8150/v1"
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


def is_offline_mode() -> bool:
    """True when ``AITHER_OFFLINE`` requests strictly local-only operation."""
    return (os.environ.get("AITHER_OFFLINE") or "").strip().lower() in ("1", "true", "yes", "on")


def is_local_only_turn() -> bool:
    """True during a single local-only CLI turn or when background remote fetches are disabled."""
    for var in ("AITHER_LOCAL_ONLY_TURN", "AITHER_NO_BACKGROUND_FETCH"):
        if (os.environ.get(var) or "").strip().lower() in ("1", "true", "yes", "on"):
            return True
    return False


def should_suppress_background_catalog_fetches(*, base_url: str | None = None) -> bool:
    """True when background remote catalog/update/model-list HTTP fetches must be skipped."""
    if is_offline_mode() or is_local_only_turn():
        return True
    if base_url and is_local_or_private_url(base_url):
        return True
    return False


def active_config_uses_local_endpoint() -> bool:
    """True when the active saved inference URL in ``tui/config.yaml`` or ``~/.aither/config.json`` is local/private."""
    try:
        from aither_cli.config import load_config_readonly

        cfg = load_config_readonly() or {}
        model_cfg = cfg.get("model") if isinstance(cfg, dict) else None
        if isinstance(model_cfg, dict):
            base = str(model_cfg.get("base_url") or "").strip()
            if base:
                if is_local_or_private_url(base):
                    return True
                # If tui/config.yaml has a stale hosted URL, still check config.json below.
                if not is_hosted_aitherium_url(base):
                    return False
            prov = str(model_cfg.get("provider") or "").strip().lower()
            if prov in ("llamacpp", "ollama", "lmstudio", "local"):
                return True
    except Exception:
        pass
    try:
        cfg_json = read_aither_config_json()
        for key in ("inference_url", "local_inference_url"):
            val = str(cfg_json.get(key) or "").strip()
            if val:
                return is_local_or_private_url(val)
    except Exception:
        pass
    return False


def is_loopback_url(url: str | None) -> bool:
    """True strictly for loopback HTTP(S) URLs (``127.0.0.1``, ``localhost``, ``::1``)."""
    raw = str(url or "").strip()
    if not raw:
        return False
    host = (urllib.parse.urlparse(raw).hostname or "").strip().lower().strip("[]")
    if host in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        return bool(ipaddress.ip_address(host).is_loopback)
    except ValueError:
        return False


def refresh_loopback_model_if_mismatched(
    base_url: str,
    saved_model: str,
    *,
    api_key: str = "",
    timeout: float = 1.0,
) -> str:
    """On a local loopback OpenAI-compatible server, verify *saved_model* against live ``/v1/models``.

    If the live server answers 200 with a non-empty model list and *saved_model* is missing or not
    served by that instance, return the live server's first available model ID instead of letting
    downstream requests fail or hang on a stale model name.
    """
    cleaned_saved = str(saved_model or "").strip()
    if not is_loopback_url(base_url):
        return cleaned_saved
    cleaned_base = str(base_url or "").strip().rstrip("/")
    if cleaned_base.endswith("/chat/completions"):
        cleaned_base = cleaned_base[: -len("/chat/completions")].rstrip("/")
    parsed = urllib.parse.urlparse(cleaned_base)
    path = (parsed.path or "").rstrip("/")
    models_url = f"{cleaned_base}/v1/models" if path in ("", "/") else f"{cleaned_base}/models"

    headers = {
        "User-Agent": "AitherOS-awsh/1.0",
        "Accept": "application/json",
        "X-Priority": "critical",
        "X-Caller-Priority": "0",
    }
    tok = str(api_key or "").strip()
    if tok and tok.lower() not in {"no-key-required", "aither-local", "not-needed", "lm-studio", "ollama"}:
        if not (tok.lower().startswith("env:") or (tok.startswith("${") and tok.endswith("}"))):
            headers["Authorization"] = f"Bearer {tok}"

    ctx = _ssl_context_for_url(models_url)
    try:
        req = urllib.request.Request(models_url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            if not (200 <= resp.status < 300):
                return cleaned_saved
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return cleaned_saved

    raw_items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        return cleaned_saved

    preferred: list[str] = []
    fallback: list[str] = []
    all_ids: list[str] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid or item.get("accessible") is False:
            continue
        am = item.get("aither")
        if isinstance(am, dict) and (am.get("available") is False or am.get("parked") or am.get("alias_of")):
            continue
        all_ids.append(mid)
        fallback.append(mid)
        if mid.lower() != "default":
            preferred.append(mid)

    live_ids = preferred or fallback
    if not live_ids:
        return cleaned_saved
    if cleaned_saved and cleaned_saved.lower() in {m.lower() for m in all_ids}:
        return cleaned_saved
    return live_ids[0]


def is_local_or_private_url(url: str | None) -> bool:
    """True when *url* targets loopback, RFC1918/LAN private IP, link-local, AitherMesh CGNAT, or ``.local``/``.internal``."""
    raw = str(url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").strip().lower().strip("[]")
    if not host:
        return False
    if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0") or host.endswith((".local", ".internal", ".lan")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip in _AITHERMESH_NET)
    except ValueError:
        return False


def is_hosted_aitherium_url(url: str | None) -> bool:
    """True when *url* targets a hosted public Aitherium inference endpoint (e.g. ``mcp.aitherium.com``)."""
    raw = str(url or "").strip()
    if not raw:
        return False
    host = (urllib.parse.urlparse(raw).hostname or "").strip().lower().rstrip(".")
    return host in {
        "mcp.aitherium.com",
        "gateway.aitherium.com",
        "api.aitherium.com",
        "fusion.a30.services",
    }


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


def _aither_dir(aither_dir: Path | None = None) -> Path:
    """Resolve the Aither state directory (``$AITHER_HOME`` or ``~/.aither``)."""
    if aither_dir is not None:
        return aither_dir
    raw = (os.environ.get("AITHER_HOME") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        if p.name == "tui" and p.parent.name == ".aither":
            return p.parent
        return p
    return Path.home() / ".aither"


def read_aither_auth_json(path: Path | None = None) -> dict[str, str]:
    """Read ``~/.aither/auth.json`` (never logs or prints secret tokens).

    Supports both flat ``{access_token, token, base_url}`` and multi-profile
    ``{active_profile, profiles: {name: {access_token, token, base_url}}}``.
    """
    auth_path = path if path is not None else (_aither_dir() / "auth.json")
    empty = {"token": "", "base_url": "", "profile": ""}
    if not auth_path.is_file():
        return empty
    try:
        data: Any = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty

    raw_flat_tok = data.get("access_token") if isinstance(data.get("access_token"), str) else data.get("token")
    flat_tok = raw_flat_tok.strip() if isinstance(raw_flat_tok, str) else ""
    if flat_tok:
        raw_base = (
            data.get("base_url")
            or data.get("api_url")
            or data.get("gateway_inference_url")
            or data.get("inference_url")
            or data.get("identity_url")
            or ""
        )
        raw_prof = data.get("active_profile")
        return {
            "token": flat_tok,
            "base_url": raw_base.strip() if isinstance(raw_base, str) else "",
            "profile": raw_prof.strip() if isinstance(raw_prof, str) and raw_prof.strip() else "default",
        }

    profiles = data.get("profiles")
    if isinstance(profiles, dict):
        active_raw = data.get("active_profile")
        active = active_raw.strip() if isinstance(active_raw, str) else ""
        order = ([active] if active in profiles else []) + [
            k for k in ("idp.aitherium.com", "gateway.aitherium.com", "api.aitherium.com", "cloud", "local")
            if k in profiles
        ] + list(profiles.keys())
        seen: set[str] = set()
        for name in order:
            if name in seen or not isinstance(name, str):
                continue
            seen.add(name)
            prof = profiles.get(name)
            if not isinstance(prof, dict):
                continue
            raw_tok = prof.get("access_token") if isinstance(prof.get("access_token"), str) else prof.get("token")
            tok = raw_tok.strip() if isinstance(raw_tok, str) else ""
            if tok:
                raw_base = (
                    prof.get("base_url")
                    or prof.get("api_url")
                    or prof.get("gateway_inference_url")
                    or prof.get("inference_url")
                    or prof.get("genesis_url")
                    or prof.get("endpoint")
                    or prof.get("issuer")
                    or prof.get("identity_url")
                    or ""
                )
                return {
                    "token": tok,
                    "base_url": raw_base.strip() if isinstance(raw_base, str) else "",
                    "profile": name,
                }
    return empty


def read_aither_configured_origins(aither_dir: Path | None = None) -> list[str]:
    """Return all configured Aither endpoint URLs from ``config.json`` and ``auth.json``."""
    base_dir = _aither_dir(aither_dir)
    urls: list[str] = []

    def _add(val: Any) -> None:
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned not in urls:
                urls.append(cleaned)

    cfg = read_aither_config_json(base_dir / "config.json")
    for key in (
        "inference_url",
        "gateway_inference_url",
        "local_inference_url",
        "api_url",
        "identity_url",
        "mcp_url",
    ):
        _add(cfg.get(key))
    failovers = cfg.get("failover_inference_urls")
    if isinstance(failovers, list):
        for item in failovers:
            _add(item)

    auth_path = base_dir / "auth.json"
    if auth_path.is_file():
        try:
            auth_raw: Any = json.loads(auth_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            auth_raw = None
        if isinstance(auth_raw, dict):
            for key in (
                "base_url",
                "api_url",
                "gateway_inference_url",
                "inference_url",
                "identity_url",
                "genesis_url",
                "endpoint",
                "issuer",
                "mcp_url",
            ):
                _add(auth_raw.get(key))
            profiles = auth_raw.get("profiles")
            if isinstance(profiles, dict):
                active = auth_raw.get("active_profile")
                ordered_keys = ([active] if isinstance(active, str) and active in profiles else []) + list(profiles.keys())
                for pname in ordered_keys:
                    prof = profiles.get(pname)
                    if not isinstance(prof, dict):
                        continue
                    for key in (
                        "base_url",
                        "api_url",
                        "gateway_inference_url",
                        "inference_url",
                        "identity_url",
                        "genesis_url",
                        "endpoint",
                        "issuer",
                        "mcp_url",
                    ):
                        _add(prof.get(key))
    return urls


def read_aither_config_json(path: Path | None = None) -> dict[str, Any]:
    """Read ``~/.aither/config.json`` safely (never logs or prints secrets)."""
    cfg_path = path if path is not None else (_aither_dir() / "config.json")
    if not cfg_path.is_file():
        return {}
    try:
        data: Any = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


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


def is_fusion_cloud_url(base_url: str | None) -> bool:
    """True when *base_url* targets the cloud Copilot Fusion endpoint (``fusion.a30.services``)."""
    raw = str(base_url or "").strip()
    if not raw:
        return False
    host = (urllib.parse.urlparse(raw).hostname or "").strip().lower()
    return host == "fusion.a30.services"


def is_copilot_fusion_route(
    provider: str | None = None,
    base_url: str | None = None,
    *,
    model: str | None = None,
    config: dict[str, Any] | None = None,
) -> bool:
    """True when a provider label, base URL, model, or config entry denotes ``Aither Copilot Fusion``."""
    if is_fusion_cloud_url(base_url):
        return True
    pl = str(provider or "").strip().lower()
    if "copilot fusion" in pl or "fusion.a30.services" in pl:
        return True
    ml = str(model or "").strip().lower()
    if ml.startswith("aither-fusion"):
        return True
    bu = str(base_url or "").strip().rstrip("/").lower()
    if bu and isinstance(config, dict):
        for cp in (config.get("custom_providers") or []):
            if not isinstance(cp, dict):
                continue
            cp_url = str(cp.get("base_url") or "").strip().rstrip("/").lower()
            cp_name = str(cp.get("name") or "").strip().lower()
            if cp_url == bu and ("copilot fusion" in cp_name or "fusion.a30.services" in cp_name):
                return True
        provs = config.get("providers")
        if isinstance(provs, dict):
            for p_name, p_entry in provs.items():
                if not isinstance(p_entry, dict):
                    continue
                p_url = str(p_entry.get("base_url") or "").strip().rstrip("/").lower()
                label = f"{p_name} {p_entry.get('name') or ''}".strip().lower()
                if p_url == bu and ("copilot fusion" in label or "fusion.a30.services" in label):
                    return True
    return False


_ENV_BRACE_REF_RE = re.compile(r"^\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}$")


def expand_env_secret_ref(value: Any) -> str:
    """Expand ``env:VAR``, ``${env:VAR}``, or ``${VAR}`` credential references.

    Returns ``""`` when the referenced variable is unset/empty — never returns
    a literal ``env:...`` or ``${...}`` placeholder string.
    """
    raw = value.strip() if isinstance(value, str) else ""
    if not raw:
        return ""
    var_name = ""
    if raw[:4].lower() == "env:":
        var_name = raw[4:].strip()
    else:
        m = _ENV_BRACE_REF_RE.fullmatch(raw)
        if m:
            var_name = m.group(1).strip()
    if not var_name:
        return raw
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", var_name):
        return ""
    try:
        from agent.secret_scope import get_secret_str

        val = get_secret_str(var_name, "").strip()
        if val:
            return val
    except Exception:
        pass
    val = (os.environ.get(var_name) or "").strip()
    if val:
        return val
    try:
        val = (_get_aither_env_map().get(var_name) or "").strip()
        if val:
            return val
    except Exception:
        pass
    return ""


def _normalize_v1_url(raw: str) -> str:
    cleaned = str(raw or "").strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    path = (parsed.path or "").rstrip("/")
    if path in ("", "/"):
        return f"{cleaned}/v1"
    return cleaned


def _read_dotenv_vars(env_path: Path) -> dict[str, str]:
    """Parse ``KEY=VALUE`` pairs from a ``.env`` file without mutating ``os.environ``."""
    out: dict[str, str] = {}
    if not env_path.is_file():
        return out
    try:
        for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in {"'", '"'}:
                v = v[1:-1]
            if k and v:
                out[k] = v
    except OSError:
        pass
    return out


def _read_provider_keys_json(path: Path | None = None) -> dict[str, str]:
    """Read ``~/.aither/provider_keys.json`` safely (never prints secrets)."""
    pk_path = path if path is not None else (_aither_dir() / "provider_keys.json")
    if not pk_path.is_file():
        return {}
    try:
        data = json.loads(pk_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in data.items():
        if isinstance(v, str) and v.strip():
            out[str(k).strip().lower()] = v.strip()
        elif isinstance(v, dict):
            tok = str(v.get("api_key") or v.get("key") or v.get("token") or "").strip()
            if tok:
                out[str(k).strip().lower()] = tok
    return out


def _get_aither_env_map() -> dict[str, str]:
    try:
        from aither_cli.config import get_aither_home
        env_path = Path(get_aither_home()) / ".env"
    except Exception:
        env_path = _aither_dir() / "tui" / ".env"
    return _read_dotenv_vars(env_path)


def _discover_aither_bearer_token() -> str:
    """Resolve an Aither auth token from env, ``.env``, ``session-bearer``, ``auth.json``, or ``provider_keys.json``."""
    env_map = _get_aither_env_map()
    for var in ("AITHER_AUTH_TOKEN", "AITHER_API_KEY"):
        val = (os.environ.get(var) or env_map.get(var) or "").strip()
        if val:
            return val
    bearer_path = _aither_dir() / "session-bearer"
    if bearer_path.is_file():
        try:
            tok = bearer_path.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        except OSError:
            pass
    auth_tok = str(read_aither_auth_json().get("token") or "").strip()
    if auth_tok:
        return auth_tok
    pkeys = _read_provider_keys_json()
    return str(pkeys.get("aither") or pkeys.get("aitherium") or "").strip()


def _has_google_ai_ultra_oauth() -> bool:
    """True when a non-empty ``google-ai-ultra`` OAuth credential pool exists."""
    try:
        from agent.credential_pool import load_pool
        pool = load_pool("google-ai-ultra")
        if pool and any(pool.credentials):
            return True
    except Exception:
        pass
    try:
        from aither_cli.config import get_aither_home
        pool_dir = Path(get_aither_home())
    except Exception:
        pool_dir = _aither_dir() / "tui"
    for rel_path in (
        Path("credentials") / "google_accounts.json",
        Path("google_ai_ultra_oauth.json"),
        Path("google-ai-ultra.json"),
    ):
        p = pool_dir / rel_path
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    accts = data.get("accounts")
                    if isinstance(accts, (list, dict)) and len(accts) > 0:
                        return True
                    if accts is None and bool(data):
                        return True
                elif isinstance(data, list) and len(data) > 0:
                    return True
            except (OSError, ValueError):
                pass
    return False


def _discover_fusion_secrets() -> dict[str, tuple[str, str]]:
    """Return ``{provider_slug: (secret_or_marker, source_label)}`` for Fusion providers (internal only)."""
    env_map = _get_aither_env_map()
    pkeys = _read_provider_keys_json()
    found: dict[str, tuple[str, str]] = {}

    def _pick_env_or_json(slug: str, env_vars: tuple[str, ...], json_keys: tuple[str, ...]) -> None:
        for ev in env_vars:
            val = (os.environ.get(ev) or "").strip()
            if val:
                found[slug] = (val, f"env:{ev}")
                return
        for ev in env_vars:
            val = (env_map.get(ev) or "").strip()
            if val:
                found[slug] = (val, f".env:{ev}")
                return
        for jk in json_keys:
            val = (pkeys.get(jk) or "").strip()
            if val:
                found[slug] = (val, f"provider_keys.json:{jk}")
                return

    aither_tok = _discover_aither_bearer_token()
    if aither_tok:
        found["aither"] = (aither_tok, "aither-auth")
    _pick_env_or_json("deepseek", ("DEEPSEEK_API_KEY",), ("deepseek",))
    if _has_google_ai_ultra_oauth():
        found["google-ai-ultra"] = ("oauth-pool", "oauth:google-ai-ultra")
    _pick_env_or_json("google", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), ("google", "gemini"))
    _pick_env_or_json("anthropic", ("ANTHROPIC_API_KEY", "ANTHROPIC_TOKEN"), ("anthropic", "claude"))
    _pick_env_or_json("openai", ("OPENAI_API_KEY",), ("openai", "openai-api"))
    _pick_env_or_json("openrouter", ("OPENROUTER_API_KEY",), ("openrouter",))
    return found


def get_fusion_provider_status() -> dict[str, dict[str, Any]]:
    """Return masked configuration booleans + source names (never raw tokens) for ``/fusion``."""
    secrets = _discover_fusion_secrets()
    all_keys = ("aither", "deepseek", "google-ai-ultra", "google", "anthropic", "openai", "openrouter")
    status: dict[str, dict[str, Any]] = {}
    for slug in all_keys:
        if slug in secrets:
            _val, src = secrets[slug]
            status[slug] = {"configured": True, "source": src}
        else:
            status[slug] = {"configured": False, "source": ""}
    return status


def _probe_local_fusion_router(token: str = "", timeout: float = 1.0) -> tuple[str, str, list[tuple[str, str]]]:
    """Probe local Aither Router (:8150) over HTTPS then HTTP (respecting AITHER_ROUTER_URL / AWROUTER_URL)."""
    env_candidates: list[str] = []
    for env_k in ("AITHER_ROUTER_URL", "AWROUTER_URL"):
        raw = (os.environ.get(env_k) or "").strip()
        if raw:
            norm = _normalize_v1_url(raw)
            if norm and norm not in env_candidates:
                env_candidates.append(norm)
    if env_candidates:
        for cand in env_candidates:
            status, models, exc = _fetch_live_models_once(cand, token=token, timeout=timeout)
            if status == "live":
                return cand, status, models
            if exc is not None and _should_retry_alternate_scheme(cand, exc):
                alt = _alternate_scheme_url(cand)
                if alt:
                    st2, m2, _ = _fetch_live_models_once(alt, token=token, timeout=timeout)
                    if st2 == "live":
                        return alt, st2, m2
        return env_candidates[0], "unreachable", []

    if (os.environ.get("AITHER_DISABLE_LOCAL_DISCOVERY") or "").strip().lower() in ("1", "true", "yes", "on"):
        return LOCAL_FUSION_URL, "unreachable", []

    for cand in (LOCAL_FUSION_URL, LOCAL_FUSION_HTTP_URL):
        status, models, _exc = _fetch_live_models_once(cand, token=token, timeout=timeout)
        if status == "live":
            return cand, status, models
    return LOCAL_FUSION_URL, "unreachable", []


def _choose_fallback_model_for_provider(
    provider: str,
    requested_model: str,
    fusion_cfg: dict[str, Any] | None = None,
) -> str:
    """Pick an executable model ID for a Fusion fallback provider."""
    req = str(requested_model or "").strip()
    req_low = req.lower()
    # Respect explicit Fusion tier binding if the tier points to this provider
    if isinstance(fusion_cfg, dict):
        tiers = fusion_cfg.get("tiers")
        if isinstance(tiers, dict):
            for tier_name in ("fast", "builder", "architect", "closer"):
                val = str(tiers.get(tier_name) or "").strip()
                if ":" in val:
                    t_prov, t_mod = val.split(":", 1)
                    if t_prov.strip().lower() == provider and t_mod.strip():
                        return t_mod.strip()

    if provider == "deepseek":
        if "deepseek" in req_low and not req_low.startswith("deepseek/"):
            return req
        return "deepseek-v4-flash"
    if provider in ("google-ai-ultra", "google", "gemini"):
        if "gemini" in req_low and not req_low.startswith("google/"):
            return req
        return "gemini-4-neon"
    if provider == "anthropic":
        if "claude" in req_low and not req_low.startswith("anthropic/"):
            return req
        return "claude-sonnet-4-6"
    if provider == "openai":
        if (req_low.startswith(("gpt-", "o1", "o3", "o4", "codex")) or "codex" in req_low) and "/" not in req_low:
            return req
        return "gpt-5.4"
    if provider == "openrouter":
        if "/" in req:
            return req
        return "deepseek/deepseek-v4-flash"
    return req or "aither-fusion-balanced"


def resolve_copilot_fusion_fallback(
    *,
    requested_model: str = "",
    config: dict[str, Any] | None = None,
    timeout: float = 1.2,
    skip_local_8150: bool = False,
    skip_mcp_probe: bool = False,
    exclude_urls: tuple[str, ...] | set[str] | list[str] | None = None,
) -> dict[str, Any] | None:
    """Resolve an automatic fallback when ``fusion.a30.services`` returns 502 or lacks ``AITHER_AUTH_TOKEN``.

    Fallback order:
      1. Healthy local Aither Router ``:8150`` (``AITHER_ROUTER_URL`` / ``https://127.0.0.1:8150/v1``)
         and configured ``~/.aither/config.json`` inference/router URLs,
      2. Configured Fusion BYOK / OAuth tier (``deepseek`` -> ``deepseek-v4-flash``,
         ``google-ai-ultra`` OAuth / ``GEMINI_API_KEY`` -> ``gemini-4-neon``,
         ``anthropic``, ``openai``, ``openrouter``),
      3. ``AITHERIUM_GATEWAY_URL`` / ``https://mcp.aitherium.com/v1`` when Aitherium-authenticated
         or reachable for free-floor models (skipped when ``AITHER_OFFLINE=1``).
    """
    if config is None:
        try:
            from aither_cli.config import load_config
            config = load_config() or {}
        except Exception:
            config = {}
    fusion_cfg = config.get("fusion") if isinstance(config.get("fusion"), dict) else {}
    secrets = _discover_fusion_secrets()
    aither_tok = secrets.get("aither", ("", ""))[0]
    excluded = {
        _normalize_v1_url(u).rstrip("/").lower()
        for u in (exclude_urls or ())
        if str(u or "").strip()
    }

    # 1. Local :8150 Aither Router (honoring AITHER_ROUTER_URL / AWROUTER_URL)
    if not skip_local_8150:
        eff_8150, st_8150, models_8150 = _probe_local_fusion_router(token=aither_tok, timeout=timeout)
        if st_8150 == "live" and _normalize_v1_url(eff_8150).rstrip("/").lower() not in excluded:
            live_ids = [m[0] for m in models_8150 if m and m[0]]
            chosen_model = (
                requested_model
                if requested_model and (not live_ids or requested_model in live_ids or requested_model.startswith("aither-fusion"))
                else (live_ids[0] if live_ids else "aither-fusion-balanced")
            )
            return {
                "provider": "custom",
                "base_url": eff_8150,
                "api_key": aither_tok or "aither-local",
                "api_mode": "chat_completions",
                "model": chosen_model,
                "tier": "local-8150",
                "reason": f"Local Aither Router ({eff_8150})",
                "models": live_ids,
            }

        # 1b. Configured ~/.aither/config.json inference/router URLs
        offline_now = is_offline_mode()
        cfg_json = read_aither_config_json()
        cfg_urls: list[str] = []
        for k in ("router_url", "inference_url", "local_inference_url", "gateway_inference_url"):
            raw_u = str(cfg_json.get(k) or "").strip()
            if not raw_u:
                continue
            norm_u = _normalize_v1_url(raw_u)
            if offline_now and not is_local_or_private_url(norm_u):
                continue
            if norm_u and norm_u.rstrip("/").lower() not in excluded and not is_fusion_cloud_url(norm_u):
                if norm_u not in cfg_urls:
                    cfg_urls.append(norm_u)
        for cand_u in cfg_urls:
            st_c, models_c, _ = _fetch_live_models_once(cand_u, token=aither_tok, timeout=timeout)
            if st_c == "live":
                live_ids = [m[0] for m in models_c if m and m[0]]
                chosen_model = (
                    requested_model
                    if requested_model and (not live_ids or requested_model in live_ids or requested_model.startswith("aither-fusion"))
                    else (live_ids[0] if live_ids else str(cfg_json.get("inference_model") or "aither-fusion-balanced"))
                )
                return {
                    "provider": "custom",
                    "base_url": cand_u,
                    "api_key": aither_tok or "aither-local",
                    "api_mode": "chat_completions",
                    "model": chosen_model,
                    "tier": "aither-config",
                    "reason": f"Configured Aither endpoint ({cand_u})",
                    "models": live_ids,
                }

    # Under AITHER_OFFLINE=1, never fall back to any cloud BYOK provider or public gateway.
    offline = is_offline_mode()
    if offline:
        return None

    # 2. Configured Fusion BYOK / OAuth tiers
    if "deepseek" in secrets:
        ds_key = secrets["deepseek"][0]
        ds_model = _choose_fallback_model_for_provider("deepseek", requested_model, fusion_cfg)
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": ds_key,
            "api_mode": "chat_completions",
            "model": ds_model,
            "tier": "byok-deepseek",
            "reason": f"DeepSeek BYOK ({ds_model})",
        }

    if "google-ai-ultra" in secrets:
        g_model = _choose_fallback_model_for_provider("google-ai-ultra", requested_model, fusion_cfg)
        return {
            "provider": "google-ai-ultra",
            "base_url": None,
            "api_key": "",
            "api_mode": None,
            "model": g_model,
            "tier": "oauth-google-ai-ultra",
            "reason": f"Google AI Ultra OAuth ({g_model})",
            "uses_credential_pool": True,
        }

    if "google" in secrets:
        gem_key = secrets["google"][0]
        gem_model = _choose_fallback_model_for_provider("google", requested_model, fusion_cfg)
        return {
            "provider": "custom",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
            "api_key": gem_key,
            "api_mode": "chat_completions",
            "model": gem_model,
            "tier": "byok-google",
            "reason": f"Gemini BYOK ({gem_model})",
        }

    if "anthropic" in secrets:
        ant_key = secrets["anthropic"][0]
        ant_model = _choose_fallback_model_for_provider("anthropic", requested_model, fusion_cfg)
        return {
            "provider": "anthropic",
            "base_url": "https://api.anthropic.com",
            "api_key": ant_key,
            "api_mode": None,
            "model": ant_model,
            "tier": "byok-anthropic",
            "reason": f"Anthropic BYOK ({ant_model})",
        }

    if "openai" in secrets:
        oa_key = secrets["openai"][0]
        oa_model = _choose_fallback_model_for_provider("openai", requested_model, fusion_cfg)
        return {
            "provider": "openai-api",
            "base_url": "https://api.openai.com/v1",
            "api_key": oa_key,
            "api_mode": "chat_completions",
            "model": oa_model,
            "tier": "byok-openai",
            "reason": f"OpenAI BYOK ({oa_model})",
        }

    if "openrouter" in secrets:
        or_key = secrets["openrouter"][0]
        or_model = _choose_fallback_model_for_provider("openrouter", requested_model, fusion_cfg)
        return {
            "provider": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "api_key": or_key,
            "api_mode": "chat_completions",
            "model": or_model,
            "tier": "byok-openrouter",
            "reason": f"OpenRouter BYOK ({or_model})",
        }

    # 3. AITHERIUM_GATEWAY_URL or https://mcp.aitherium.com/v1 (Aitherium-authenticated or free-floor model)
    offline = (os.environ.get("AITHER_OFFLINE") or "").strip().lower() in ("1", "true", "yes", "on")
    explicit_gw = (os.environ.get("AITHERIUM_GATEWAY_URL") or "").strip()
    disable_local = (os.environ.get("AITHER_DISABLE_LOCAL_DISCOVERY") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )
    target_gw_url = _normalize_v1_url(explicit_gw) if explicit_gw else AITHERIUM_MCP_V1_URL
    if offline and not _is_internal_tls_host(urllib.parse.urlparse(target_gw_url).hostname):
        return None
    if target_gw_url.rstrip("/").lower() in excluded:
        return None
    if not skip_mcp_probe:
        mcp_status, mcp_models, _ = _fetch_live_models_once(target_gw_url, token=aither_tok, timeout=timeout)
        if mcp_status == "live":
            live_ids = [m[0] for m in mcp_models if m and m[0]]
            chosen = (
                requested_model
                if requested_model and (not live_ids or requested_model in live_ids)
                else (live_ids[0] if live_ids else "aitherbits-4b-v3-omni")
            )
            return {
                "provider": "custom",
                "base_url": target_gw_url,
                "api_key": aither_tok or "aither-free",
                "api_mode": "chat_completions",
                "model": chosen,
                "tier": "aitherium-mcp",
                "reason": f"Aitherium Gateway ({target_gw_url})",
                "models": live_ids,
            }
        if explicit_gw and (disable_local or not aither_tok or mcp_status == "unreachable"):
            return None
    if aither_tok and not explicit_gw and not disable_local:
        return {
            "provider": "custom",
            "base_url": target_gw_url,
            "api_key": aither_tok,
            "api_mode": "chat_completions",
            "model": requested_model or "aither-fusion-balanced",
            "tier": "aitherium-mcp",
            "reason": f"Aitherium Gateway ({target_gw_url})",
        }
    return None


def probe_live_models_with_fallback(
    base_url: str,
    token: str = "",
    timeout: float = 5.0,
    *,
    allow_fusion_fallback: bool = True,
) -> tuple[str, str, list[tuple[str, str]]]:
    """Fetch ``/models`` and auto-negotiate ``https``/``http`` on internal :8150 standby mismatches,
    plus local ``:8150`` / ``mcp.aitherium.com/v1`` failover when ``fusion.a30.services`` returns 502/503 or lacks a token.

    Returns ``(effective_base_url, status, models)``.
    """
    if is_offline_mode() and not is_local_or_private_url(base_url):
        return base_url, "unreachable", []
    eff_token = (token or "").strip()
    if is_fusion_cloud_url(base_url):
        if not eff_token:
            eff_token = _discover_aither_bearer_token()
        if allow_fusion_fallback and not eff_token:
            eff_8150, st_8150, models_8150 = _probe_local_fusion_router(token="", timeout=min(timeout, 1.5))
            if st_8150 == "live":
                return eff_8150, st_8150, models_8150
            if not is_offline_mode():
                mcp_st, mcp_models, _ = _fetch_live_models_once(AITHERIUM_MCP_V1_URL, token="", timeout=min(timeout, 2.0))
                if mcp_st == "live":
                    return AITHERIUM_MCP_V1_URL, mcp_st, mcp_models

    status, models, exc = _fetch_live_models_once(base_url, token=eff_token, timeout=timeout)
    if status == "unreachable" and exc is not None and _should_retry_alternate_scheme(base_url, exc):
        alt_url = _alternate_scheme_url(base_url)
        if alt_url:
            alt_status, alt_models, _ = _fetch_live_models_once(alt_url, token=eff_token, timeout=timeout)
            if alt_status != "unreachable":
                return alt_url, alt_status, alt_models

    if (
        allow_fusion_fallback
        and is_fusion_cloud_url(base_url)
        and status in ("auth_required", "unreachable", "http_502", "http_503", "http_504")
    ):
        eff_8150, st_8150, models_8150 = _probe_local_fusion_router(token=eff_token, timeout=min(timeout, 1.5))
        if st_8150 == "live":
            return eff_8150, st_8150, models_8150
        if not is_offline_mode():
            mcp_st, mcp_models, _ = _fetch_live_models_once(AITHERIUM_MCP_V1_URL, token=eff_token, timeout=min(timeout, 2.0))
            if mcp_st == "live":
                return AITHERIUM_MCP_V1_URL, mcp_st, mcp_models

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
    from aither_cli.model_setup_flows_local import _model_flow_local, awzeal_local_available, local_models_available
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
        if awzeal_local_available() or local_models_available():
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
        from aither_cli.config import get_aither_home
        home = get_aither_home()
    except Exception:
        home = _aither_dir() / "tui"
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
        from aither_cli.config import get_aither_home
        cache_path = Path(get_aither_home()) / "provider_models_cache.json"
    except Exception:
        cache_path = _aither_dir() / "tui" / "provider_models_cache.json"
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
        os.environ.get("AITHER_TEST_ISOLATION") == "1" or os.environ.get("PYTEST_CURRENT_TEST")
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

    is_fusion = is_copilot_fusion_route(cur_provider, cur_base_url)
    is_custom_local_mesh = (
        is_fusion
        or _is_local_or_mesh_url(cur_base_url)
        or cur_provider.lower().startswith(("custom:local-", "custom:mesh-"))
    )
    if not is_custom_local_mesh:
        return None

    probe_url = cur_base_url or (FUSION_CLOUD_URL if is_fusion else "")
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
    probe_token = _discover_aither_bearer_token() if is_fusion else ""
    if is_fusion and not probe_token:
        eff_url, status, live_pairs = probe_url, "auth_required", []
    else:
        eff_url, status, live_pairs = probe_live_models_with_fallback(
            probe_url,
            token=probe_token,
            timeout=0.8 if is_loopback else 1.2,
            allow_fusion_fallback=False,
        )
    live_ids = [m[0] for m in live_pairs if m and m[0] and m[0].lower() != "default"] or [
        m[0] for m in live_pairs if m and m[0]
    ]

    if is_fusion and status != "live":
        fb = resolve_copilot_fusion_fallback(requested_model=cur_model, config=config)
        if fb:
            new_block: dict[str, Any] = {
                "provider": fb["provider"],
                "default": fb["model"],
            }
            if fb.get("base_url"):
                new_block["base_url"] = fb["base_url"]
            if fb.get("api_mode"):
                new_block["api_mode"] = fb["api_mode"]
            config["model"] = new_block
            try:
                save_config(config)
            except (OSError, ValueError):
                return None
            _evict_provider_models_cache_for_url(probe_url)
            if not quiet:
                sys.stderr.write(
                    f"\033[36m◈ Aither\033[0m \033[2m— '{probe_url}' unavailable ({status}); "
                    f"routed Copilot Fusion to {fb['reason']}. Use /fusion or /model to change.\033[0m\n"
                )
                sys.stderr.flush()
            return {
                "reason": "fusion_fallback",
                "old_provider": cur_provider,
                "old_model": cur_model,
                "old_base_url": probe_url,
                "provider": fb["provider"],
                "new_model": fb["model"],
                "base_url": fb.get("base_url") or "",
                "tier": fb.get("tier") or "",
            }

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
    return bool(
        os.environ.get("AITHER_TEST_ISOLATION")
        or os.environ.get("HERMES_TEST_ISOLATION")
        or os.environ.get("PYTEST_CURRENT_TEST")
    )


def _shared_config_candidates(path: Path | None, *, allow_in_tests: bool) -> list[Path]:
    import contextlib
    if path is not None:
        return [path]
    candidates: list[Path] = []
    with contextlib.suppress(ImportError, OSError, ValueError):
        from aither_constants import get_aither_home
        home_dir = Path(get_aither_home())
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
    raw_url = str(
        data.get("inference_url") or data.get("local_inference_url") or data.get("base_url") or ""
    ).strip().rstrip("/")
    if raw_url and not raw_url.lower().startswith(("http://", "https://")):
        raw_url = ""
    model = str(data.get("default_model") or data.get("inference_model") or data.get("model") or "").strip()
    backend = str(data.get("default_backend") or data.get("setup_backend") or "").strip()
    return {"inference_url": raw_url, "default_model": model, "default_backend": backend}


def _config_has_stale_hosted_default(model_cfg: Any) -> bool:
    """True when ``tui/config.yaml`` holds an installer/bootstrap hosted default URL."""
    if not isinstance(model_cfg, dict):
        return False
    base = str(model_cfg.get("base_url") or "").strip()
    return bool(base and is_hosted_aitherium_url(base))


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
    offline = is_offline_mode()
    auth = read_aither_auth_json()
    has_auth_token = bool(auth.get("token")) and not offline
    shared = read_aither_shared_config()
    if offline and shared.get("inference_url") and not is_local_or_private_url(shared["inference_url"]):
        shared = {"inference_url": "", "default_model": "", "default_backend": ""}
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
    existing_model_cfg = config.get("model")
    if _config_has_explicit_model(existing_model_cfg):
        # If tui/config.yaml holds a stale hosted default (e.g. mcp.aitherium.com) while
        # ~/.aither/config.json was updated to a local endpoint, sync tui/config.yaml to
        # the local endpoint so editing config.json takes effect across all paths.
        if (
            shared_pick is not None
            and is_local_or_private_url(shared_pick[1])
            and _config_has_stale_hosted_default(existing_model_cfg)
        ):
            pass
        else:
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
        if offline:
            return False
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
    if has_auth_token and not offline:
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


AITHERIUM_IDENTITY_URL = "https://idp.aitherium.com"
AITHERIUM_API_URL = "https://api.aitherium.com"
AITHERIUM_APP_URL = "https://app.aitherium.com"
_AWSH_HTTP_UA = "AitherOS-awsh/1.0"


class AitheriumAuthError(RuntimeError):
    """Raised when Aitherium RFC 8628 device-flow authentication fails."""


def _build_aither_ssl_context(
    url: str,
    *,
    ca_bundle: str | None = None,
    insecure: bool = False,
) -> ssl.SSLContext | None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        return None
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if ca_bundle:
        return ssl.create_default_context(cafile=ca_bundle)
    return _ssl_context_for_url(url)


def _is_aitherium_host(url: str) -> bool:
    host = (urllib.parse.urlparse(str(url or "").strip()).hostname or "").lower().rstrip(".")
    return host == "aitherium.com" or host.endswith(".aitherium.com")


def _resolve_aitherium_urls(
    *,
    identity_url: str | None = None,
    portal_url: str | None = None,
) -> tuple[str, str]:
    cfg = read_aither_config_json()
    clean_portal = (portal_url or "").strip().rstrip("/")
    clean_idp = (identity_url or os.environ.get("AITHERIDENTITY_URL") or "").strip().rstrip("/")
    if not clean_idp:
        if clean_portal and not _is_aitherium_host(clean_portal):
            clean_idp = clean_portal
        else:
            clean_idp = str(cfg.get("identity_url") or AITHERIUM_IDENTITY_URL).strip().rstrip("/")
    effective_portal = (
        clean_portal
        or (os.environ.get("AITHER_PORTAL_URL") or "").strip().rstrip("/")
        or str(cfg.get("gateway_api_url") or cfg.get("api_url") or "").strip().rstrip("/")
        or (AITHERIUM_API_URL if _is_aitherium_host(clean_idp) else clean_idp)
    )
    return clean_idp, effective_portal


def _post_json_aither(
    url: str,
    payload: dict[str, Any],
    *,
    timeout: float = 15.0,
    ca_bundle: str | None = None,
    insecure: bool = False,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _AWSH_HTTP_UA,
        },
        method="POST",
    )
    ctx = _build_aither_ssl_context(url, ca_bundle=ca_bundle, insecure=insecure)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            return resp.status, (data if isinstance(data, dict) else {})
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except OSError:
            pass
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError:
            data = {"detail": raw.strip()}
        return exc.code, (data if isinstance(data, dict) else {})


def login_aitherium_device_flow(
    identity_url: str | None = None,
    *,
    portal_url: str | None = None,
    client_id: str | None = None,
    scope: str | None = None,
    no_browser: bool = False,
    timeout: float = 15.0,
    ca_bundle: str | None = None,
    insecure: bool = False,
    max_wait: float | None = None,
) -> dict[str, Any]:
    """Run RFC 8628 device-code authentication against AitherIdentity."""
    import time
    import webbrowser

    eff_idp, eff_portal = _resolve_aitherium_urls(identity_url=identity_url, portal_url=portal_url)
    eff_scopes = (scope or "whoami chat packs:read").strip()
    eff_client = (client_id or "awsh").strip() or "awsh"
    http_timeout = max(0.5, float(timeout or 15.0))

    try:
        status, code_data = _post_json_aither(
            f"{eff_idp}/auth/device/code",
            {"client_name": eff_client, "scopes": eff_scopes},
            timeout=http_timeout,
            ca_bundle=ca_bundle,
            insecure=insecure,
        )
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        raise AitheriumAuthError(f"Cannot reach AitherIdentity at {eff_idp}: {exc}") from exc

    if status < 200 or status >= 300:
        detail = code_data.get("detail") or code_data.get("error_description") or code_data.get("error") or f"HTTP {status}"
        raise AitheriumAuthError(f"Device authorization request failed ({detail}).")

    device_code = str(code_data.get("device_code") or "").strip()
    user_code = str(code_data.get("user_code") or "").strip()
    verification_uri = str(
        code_data.get("verification_uri_complete") or code_data.get("verification_uri") or ""
    ).strip()
    if not device_code or not user_code:
        raise AitheriumAuthError("Device authorization response missing device_code or user_code.")

    interval = max(0.02, float(code_data.get("interval") if code_data.get("interval") is not None else 2.0))
    expires_in = max(0.5, float(code_data.get("expires_in") if code_data.get("expires_in") is not None else 300.0))
    wait_budget = min(expires_in, float(max_wait)) if max_wait is not None else expires_in

    print()
    print(f"  Your code: {user_code}")
    if verification_uri:
        print(f"  Browser:   {verification_uri}")
    if _is_aitherium_host(eff_idp):
        print(f"  App link:  {AITHERIUM_APP_URL}/auth/device?code={user_code}")
    print()

    if not no_browser and verification_uri:
        try:
            from aither_cli.auth_device_flow import _can_open_graphical_browser
            can_open = _can_open_graphical_browser()
        except Exception:
            can_open = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or sys.platform == "darwin")
        if can_open:
            try:
                webbrowser.open(verification_uri)
            except Exception:
                pass

    print("  Waiting for approval...", flush=True)
    deadline = time.monotonic() + wait_budget
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
        try:
            tok_status, tok_data = _post_json_aither(
                f"{eff_idp}/auth/device/token",
                {"device_code": device_code},
                timeout=min(http_timeout, max(0.5, deadline - time.monotonic() + 0.5)),
                ca_bundle=ca_bundle,
                insecure=insecure,
            )
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            continue

        if 200 <= tok_status < 300:
            if tok_data.get("access_token"):
                print("  Approved!", flush=True)
                return {
                    **tok_data,
                    "identity_url": eff_idp,
                    "portal_url": eff_portal,
                }
            err_code = str(tok_data.get("status") or tok_data.get("error") or "").strip()
            if err_code in ("authorization_pending", "slow_down", ""):
                if err_code == "slow_down":
                    interval = min(interval + 1.0, 10.0)
                continue
            raise AitheriumAuthError(f"Aitherium sign-in failed: {err_code}.")

        detail = str(tok_data.get("detail") or tok_data.get("error") or "").strip()
        if detail in ("authorization_pending", "slow_down"):
            if detail == "slow_down":
                interval = min(interval + 1.0, 10.0)
            continue
        if detail == "expired_token":
            raise AitheriumAuthError("Device code expired. Run `awsh login` again.")
        if detail == "invalid_device_code":
            raise AitheriumAuthError("Invalid device code. Run `awsh login` again.")
        if detail == "access_denied":
            raise AitheriumAuthError("Device sign-in was denied.")
        if detail == "tenant_mismatch" or tok_status == 403:
            raise AitheriumAuthError("Tenant mismatch or access forbidden during device sign-in.")
        if tok_status >= 500:
            raise AitheriumAuthError(f"AitherIdentity returned HTTP {tok_status}: {detail or 'server error'}.")
        raise AitheriumAuthError(f"Aitherium sign-in failed ({detail or f'HTTP {tok_status}'}).")

    raise AitheriumAuthError("Timed out waiting for Aitherium device approval. Run `awsh login` again.")


def _ensure_adk_importable() -> bool:
    """Discover a sibling ``uv tool`` ``awdk`` installation matching this Python minor version."""
    if os.environ.get("AWSH_SKIP_ADK_DISCOVERY", "").strip() == "1":
        return False
    if "adk" in sys.modules or "adk.llm.google_ai_plan_auth" in sys.modules:
        return False

    import importlib.util
    import site

    try:
        if importlib.util.find_spec("adk") is not None:
            return True
    except (ImportError, ValueError):
        pass

    py_tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates: list[Path] = []
    adk_bin = shutil.which("adk")
    if adk_bin:
        try:
            candidates.append(Path(adk_bin).resolve().parent.parent / "lib" / py_tag / "site-packages")
        except OSError:
            pass
    candidates.append(Path.home() / ".local" / "share" / "uv" / "tools" / "awdk" / "lib" / py_tag / "site-packages")

    seen: set[Path] = set()
    for sp in candidates:
        try:
            resolved = sp.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        has_adk = (
            (resolved / "adk").is_dir()
            or any(resolved.glob("*awdk*.pth"))
            or any(resolved.glob("*adk*.pth"))
        )
        if not has_adk:
            continue
        site.addsitedir(str(resolved))
        try:
            if importlib.util.find_spec("adk") is not None:
                return True
        except (ImportError, ValueError):
            pass
    return False


def _run_awaitable_sync(value: Any) -> Any:
    """Execute an awaitable synchronously from either sync or async-loop contexts."""
    import asyncio
    import inspect

    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            return asyncio.run(value)
        except BaseException:
            if hasattr(value, "close"):
                try:
                    value.close()
                except Exception:
                    pass
            raise
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        try:
            return pool.submit(asyncio.run, value).result()
        except BaseException:
            if hasattr(value, "close"):
                try:
                    value.close()
                except Exception:
                    pass
            raise


def persist_aitherium_login(
    identity_url: str,
    result: dict[str, Any],
    *,
    portal_url: str | None = None,
    inference_url: str | None = None,
    aither_dir: Path | None = None,
) -> Path:
    """Persist unified ``~/.aither/{auth,config}.json``, ``session-bearer``, and ``shell.yaml``."""
    from datetime import UTC, datetime

    token = str(result.get("access_token") or result.get("token") or "").strip()
    if not token:
        raise AitheriumAuthError("Aitherium login response did not include an access_token.")

    base_dir = _aither_dir(aither_dir)
    base_dir.mkdir(parents=True, exist_ok=True)

    eff_idp = identity_url.strip().rstrip("/")
    eff_portal = (portal_url or result.get("portal_url") or "").strip().rstrip("/")
    if _is_aitherium_host(eff_idp):
        api_url = eff_portal or AITHERIUM_API_URL
        mcp_url = AITHERIUM_MCP_URL
        gateway_inf_url = "https://mcp.aitherium.com/v1"
    else:
        api_url = eff_portal or eff_idp
        mcp_url = f"{api_url}/mcp"
        gateway_inf_url = f"{api_url}/v1"

    user_obj = dict(result.get("user") or {}) if isinstance(result.get("user"), dict) else {}
    tenant_id = str(user_obj.get("tenant_id") or user_obj.get("tenant_slug") or "default").strip() or "default"
    tenant_slug = str(user_obj.get("tenant_slug") or tenant_id).strip() or tenant_id
    host = (urllib.parse.urlparse(eff_idp).hostname or "idp.aitherium.com").strip()
    prof_key = f"{host}::{tenant_id}"

    # 1. ~/.aither/auth.json (0600)
    auth_path = base_dir / "auth.json"
    existing_auth: dict[str, Any] = {}
    if auth_path.is_file():
        try:
            loaded = json.loads(auth_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_auth = loaded
        except (OSError, ValueError):
            existing_auth = {}
    profiles = existing_auth.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
    issued_at = datetime.now(UTC).isoformat()
    profiles[prof_key] = {
        "genesis_url": api_url,
        "endpoint": eff_idp,
        "issuer": eff_idp,
        "token_type": str(result.get("token_type") or "session"),
        "kind": "session",
        "access_token": token,
        "issued_at": issued_at,
        "expires_at": str(result.get("expires_at") or ""),
        "tenant_id": tenant_id,
        "tenant_slug": tenant_slug,
        "account_tier": str(result.get("account_tier") or ""),
        "account_tier_label": str(result.get("account_tier_label") or ""),
        "user": user_obj,
        "scopes": result.get("scopes") if isinstance(result.get("scopes"), list) else [],
    }
    auth_payload = {
        **existing_auth,
        "version": 1,
        "active_profile": prof_key,
        "active_tenant_id": tenant_id,
        "profiles": profiles,
    }
    from utils.files import atomic_write_text

    atomic_write_text(auth_path, json.dumps(auth_payload, indent=2) + "\n", mode=0o600)

    # 2. ~/.aither/session-bearer (0600)
    bearer_path = base_dir / "session-bearer"
    atomic_write_text(bearer_path, token + "\n", mode=0o600)

    # 3. ~/.aither/config.json (preserve non-aitherium local inference_url)
    cfg_path = base_dir / "config.json"
    cfg_data = read_aither_config_json(cfg_path)
    existing_inf = str(cfg_data.get("inference_url") or "").strip()
    keep_local_inf = bool(existing_inf) and not _is_aitherium_host(existing_inf) and not inference_url
    cfg_data.update({
        "api_key": token,
        "tenant_id": tenant_id,
        "tenant_slug": tenant_slug,
        "username": str(user_obj.get("username") or user_obj.get("display_name") or "").strip(),
        "email": str(user_obj.get("email") or "").strip(),
        "scopes": result.get("scopes") if isinstance(result.get("scopes"), list) else cfg_data.get("scopes", []),
        "account_tier": str(result.get("account_tier") or cfg_data.get("account_tier") or ""),
        "api_url": api_url,
        "mcp_url": mcp_url,
        "identity_url": eff_idp,
        "gateway_inference_url": inference_url.strip().rstrip("/") if inference_url else gateway_inf_url,
    })
    if not keep_local_inf:
        cfg_data["inference_url"] = cfg_data["gateway_inference_url"]
    atomic_write_text(cfg_path, json.dumps(cfg_data, indent=2) + "\n", mode=0o600)

    # 4. ~/.aither/shell.yaml
    shell_path = base_dir / "shell.yaml"
    shell_existing: dict[str, str] = {}
    if shell_path.is_file():
        try:
            for line in shell_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or ":" not in line:
                    continue
                k, _, v = line.partition(":")
                shell_existing[k.strip()] = v.strip()
        except OSError:
            pass
    shell_existing.update({
        "api_url": api_url,
        "mcp_url": mcp_url,
        "identity_url": eff_idp,
    })
    atomic_write_text(
        shell_path,
        "\n".join(f"{k}: {v}" for k, v in shell_existing.items()) + "\n",
    )
    return auth_path


def sync_aitherium_settings(
    token: str,
    *,
    portal_url: str | None = None,
    timeout: float = 15.0,
    ca_bundle: str | None = None,
    insecure: bool = False,
    aither_dir: Path | None = None,
) -> dict[str, Any]:
    """Pull ``/api/settings/preferences`` and sync into ``~/.aither/tui/config.yaml`` + ``adk``."""
    try:
        try:
            from adk.sync.settings import SettingsSyncClient
        except ImportError:
            if _ensure_adk_importable():
                from adk.sync.settings import SettingsSyncClient
            else:
                raise
        client = SettingsSyncClient(portal_url=portal_url, auth_token=token, timeout_seconds=timeout)
        _run_awaitable_sync(client.pull_and_apply())
    except Exception:
        pass
    try:
        try:
            from adk.sync.secrets import SecretsSync
        except ImportError:
            if _ensure_adk_importable():
                from adk.sync.secrets import SecretsSync
            else:
                raise
        try:
            secrets_client = SecretsSync(
                api_key=token,
                **({"gateway_url": portal_url} if portal_url else {}),
            )
        except TypeError:
            secrets_client = SecretsSync(api_key=token)
        _run_awaitable_sync(secrets_client.sync())
    except Exception:
        pass

    cfg_json = read_aither_config_json((aither_dir / "config.json") if aither_dir is not None else None)
    eff_portal = (
        (portal_url or "").strip().rstrip("/")
        or str(cfg_json.get("gateway_api_url") or cfg_json.get("api_url") or "").strip().rstrip("/")
        or AITHERIUM_API_URL
    )
    prefs: dict[str, Any] = {}
    fetched = False
    if token and eff_portal:
        url = f"{eff_portal}/api/settings/preferences"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": _AWSH_HTTP_UA,
            },
            method="GET",
        )
        ctx = _build_aither_ssl_context(url, ca_bundle=ca_bundle, insecure=insecure)
        try:
            with urllib.request.urlopen(req, timeout=max(0.5, float(timeout or 15.0)), context=ctx) as resp:
                if 200 <= resp.status < 300:
                    body = json.loads(resp.read().decode("utf-8", errors="replace"))
                    if isinstance(body, dict) and isinstance(body.get("preferences"), dict):
                        prefs = body["preferences"]
                        fetched = True
        except Exception:
            pass

    adk_prefs = prefs.get("adk") if isinstance(prefs.get("adk"), dict) else {}
    awsh_prefs = prefs.get("awsh") if isinstance(prefs.get("awsh"), dict) else {}

    # Mirror adk preferences into ~/.aither/config.json if present
    if adk_prefs:
        cfg_path = _aither_dir(aither_dir) / "config.json"
        try:
            cur_json = read_aither_config_json(cfg_path)
            llm_block = adk_prefs.get("llm") if isinstance(adk_prefs.get("llm"), dict) else {}
            if llm_block.get("provider"):
                cur_json["llm_provider"] = llm_block["provider"]
            if llm_block.get("model"):
                cur_json["inference_model"] = llm_block["model"]
            if isinstance(adk_prefs.get("packs"), list):
                cur_json["required_packs"] = adk_prefs["packs"]
            from utils.files import atomic_write_text

            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(cfg_path, json.dumps(cur_json, indent=2) + "\n", mode=0o600)
        except OSError:
            pass

    # Merge into ~/.aither/tui/config.yaml ($AITHER_HOME/config.yaml)
    try:
        from aither_cli.config import load_config, save_config
        tui_cfg = load_config()
        if not isinstance(tui_cfg, dict):
            tui_cfg = {}

        llm_block = adk_prefs.get("llm") if isinstance(adk_prefs.get("llm"), dict) else {}
        synced_model = (
            awsh_prefs.get("model")
            if isinstance(awsh_prefs.get("model"), str)
            else (
                (awsh_prefs.get("model") or {}).get("default")
                if isinstance(awsh_prefs.get("model"), dict)
                else llm_block.get("model")
            )
        )
        synced_model = str(synced_model or "").strip()
        if synced_model:
            cur_model = tui_cfg.get("model")
            if isinstance(cur_model, dict):
                cur_model["default"] = synced_model
                if isinstance(awsh_prefs.get("model"), dict) and awsh_prefs["model"].get("base_url"):
                    cur_model["base_url"] = awsh_prefs["model"]["base_url"]
                if isinstance(awsh_prefs.get("model"), dict) and awsh_prefs["model"].get("provider"):
                    cur_model["provider"] = awsh_prefs["model"]["provider"]
            else:
                gw_url = str(cfg_json.get("gateway_inference_url") or "https://mcp.aitherium.com/v1").strip()
                tui_cfg["model"] = {
                    "provider": "custom",
                    "base_url": gw_url,
                    "default": synced_model,
                }

        skills_cfg = tui_cfg.get("skills")
        if not isinstance(skills_cfg, dict):
            skills_cfg = tui_cfg["skills"] = {}
        if isinstance(awsh_prefs.get("skills"), dict):
            skills_cfg.update(awsh_prefs["skills"])
        else:
            skills_cfg.setdefault("index_mode", "lazy")

        for section in ("display", "agent"):
            if isinstance(awsh_prefs.get(section), dict):
                sec = tui_cfg.get(section)
                if not isinstance(sec, dict):
                    sec = tui_cfg[section] = {}
                for k, v in awsh_prefs[section].items():
                    if not isinstance(v, (dict, list)) and "key" not in k.lower() and "token" not in k.lower():
                        sec[k] = v

        configure_aither_mcp_servers(tui_cfg, token=token)
        save_config(tui_cfg)
    except Exception:
        pass

    return {"ok": True, "fetched": fetched}


def login_and_sync_aitherium(
    *,
    portal_url: str | None = None,
    inference_url: str | None = None,
    identity_url: str | None = None,
    client_id: str | None = None,
    scope: str | None = None,
    api_key: str | None = None,
    no_browser: bool = False,
    timeout: float = 15.0,
    ca_bundle: str | None = None,
    insecure: bool = False,
    no_sync: bool = False,
    aither_dir: Path | None = None,
) -> dict[str, Any]:
    """Run RFC 8628 device flow (or persist ``api_key``), save ``~/.aither/`` state, and sync settings."""
    clean_api_key = (api_key or "").strip()
    if clean_api_key:
        eff_idp, eff_portal = _resolve_aitherium_urls(identity_url=identity_url, portal_url=portal_url)
        result: dict[str, Any] = {
            "access_token": clean_api_key,
            "token_type": "api_key",
            "identity_url": eff_idp,
            "portal_url": eff_portal,
            "user": {},
        }
    else:
        result = login_aitherium_device_flow(
            identity_url=identity_url,
            portal_url=portal_url,
            client_id=client_id,
            scope=scope,
            no_browser=no_browser,
            timeout=timeout,
            ca_bundle=ca_bundle,
            insecure=insecure,
        )
        eff_idp = str(result.get("identity_url") or AITHERIUM_IDENTITY_URL)
        eff_portal = str(result.get("portal_url") or portal_url or "")
    auth_path = persist_aitherium_login(
        eff_idp,
        result,
        portal_url=eff_portal,
        inference_url=inference_url,
        aither_dir=aither_dir,
    )
    token = str(result.get("access_token") or result.get("token") or "").strip()
    sync_info: dict[str, Any] = {"ok": True, "skipped": True}
    if not no_sync and token:
        sync_info = sync_aitherium_settings(
            token,
            portal_url=eff_portal or None,
            timeout=timeout,
            ca_bundle=ca_bundle,
            insecure=insecure,
            aither_dir=aither_dir,
        )
    return {
        "auth_path": str(auth_path),
        "identity_url": eff_idp,
        "portal_url": eff_portal,
        "user": result.get("user") or {},
        "sync": sync_info,
    }


def logout_aitherium(aither_dir: Path | None = None) -> bool:
    """Clear stored Aitherium platform session files under ``~/.aither/``."""
    base_dir = _aither_dir(aither_dir)
    changed = False
    bearer_path = base_dir / "session-bearer"
    if bearer_path.exists():
        try:
            bearer_path.unlink()
            changed = True
        except OSError:
            pass
    auth_path = base_dir / "auth.json"
    if auth_path.is_file():
        try:
            data = json.loads(auth_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                active = data.pop("active_profile", None)
                data.pop("active_tenant_id", None)
                if active and isinstance(data.get("profiles"), dict):
                    data["profiles"].pop(active, None)
                from utils.files import atomic_write_text

                atomic_write_text(auth_path, json.dumps(data, indent=2) + "\n", mode=0o600)
                changed = True
        except (OSError, ValueError):
            pass
    return changed
