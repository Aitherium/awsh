"""Standalone pure-awsh Google AI Plan OAuth 2.0 (Desktop PKCE + ES256 DPoP).

Used when ``adk.llm.google_ai_plan_auth`` is not installed in the active Python
environment so ``awsh auth add google-ai-ultra`` works out-of-the-box without
requiring a separate ``awdk`` installation.
"""

from __future__ import annotations

import asyncio
import base64
import email.utils
import hashlib
import hmac
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from aither_cli.aither_connect import _aither_dir, read_aither_config_json
from utils.files import atomic_write_text

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"

GOOGLE_AI_PLAN_REQUIRED_SCOPE = (
    "https://www.googleapis.com/auth/generative-language.peruserquota"
)
GOOGLE_AI_PLAN_SCOPES = f"openid email profile {GOOGLE_AI_PLAN_REQUIRED_SCOPE}"

CALLBACK_PATH = "/oauth2callback"
DEFAULT_LOGIN_TIMEOUT_S = 600.0
DEFAULT_TOKEN_TIMEOUT_S = 30.0
DEFAULT_EXPIRES_IN_S = 3599
ID_TOKEN_CLOCK_SKEW_S = 60.0

ENV_CLIENT_ID = "AITHER_GOOGLE_AI_PLAN_CLIENT_ID"
ENV_CLIENT_SECRET = "AITHER_GOOGLE_AI_PLAN_CLIENT_SECRET"
ENV_AUTH_PATH = "AITHER_GOOGLE_AI_PLAN_AUTH_PATH"
ENV_OAUTH_BASE_URL = "AITHER_GOOGLE_OAUTH_BASE_URL"

_AUTH_FILENAME = "google_ai_plan_auth.json"
_VALID_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})


class GoogleAIPlanConfigError(RuntimeError):
    """Raised when Google AI Plan OAuth client credentials are not configured."""


class GoogleAIPlanAuthError(RuntimeError):
    """Raised on OAuth login, token exchange, DPoP, or callback failures."""


def _oauth_base_url() -> str:
    return os.environ.get(ENV_OAUTH_BASE_URL, "").strip().rstrip("/")


def _authorize_url() -> str:
    base = _oauth_base_url()
    return f"{base}/o/oauth2/v2/auth" if base else GOOGLE_AUTHORIZE_URL


def _token_url() -> str:
    base = _oauth_base_url()
    return f"{base}/token" if base else GOOGLE_TOKEN_URL


def _revoke_url() -> str:
    base = _oauth_base_url()
    return f"{base}/revoke" if base else GOOGLE_REVOKE_URL


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    raw = text.encode("ascii")
    pad = (-len(raw)) % 4
    return base64.urlsafe_b64decode(raw + (b"=" * pad))


def _compact_json(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def generate_dpop_jwk() -> dict[str, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    nums = private_key.private_numbers()
    pub = nums.public_numbers
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url_encode(pub.x.to_bytes(32, "big")),
        "y": _b64url_encode(pub.y.to_bytes(32, "big")),
        "d": _b64url_encode(nums.private_value.to_bytes(32, "big")),
    }


def validate_dpop_jwk(jwk: Any) -> dict[str, str]:
    if not isinstance(jwk, dict):
        raise GoogleAIPlanAuthError("DPoP key is missing or malformed.")
    required = ("kty", "crv", "x", "y", "d")
    for field in required:
        val = jwk.get(field)
        if not isinstance(val, str) or not val:
            raise GoogleAIPlanAuthError(f"DPoP JWK missing required field {field!r}.")
    if jwk["kty"] != "EC" or jwk["crv"] != "P-256":
        raise GoogleAIPlanAuthError("Unsupported DPoP JWK curve/type.")
    for coord in ("x", "y", "d"):
        raw = _b64url_decode(jwk[coord])
        if len(raw) != 32:
            raise GoogleAIPlanAuthError(f"DPoP JWK {coord!r} must be 32 bytes.")
    return {k: jwk[k] for k in required}


def public_jwk(jwk: dict[str, str]) -> dict[str, str]:
    validated = validate_dpop_jwk(jwk)
    return {
        "kty": validated["kty"],
        "crv": validated["crv"],
        "x": validated["x"],
        "y": validated["y"],
    }


def jwk_thumbprint(jwk: dict[str, str]) -> str:
    pub = public_jwk(jwk)
    canonical = json.dumps(
        {"crv": pub["crv"], "kty": pub["kty"], "x": pub["x"], "y": pub["y"]},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return _b64url_encode(hashlib.sha256(canonical).digest())


def _jwk_to_private_key(jwk: dict[str, str]) -> ec.EllipticCurvePrivateKey:
    validated = validate_dpop_jwk(jwk)
    x = int.from_bytes(_b64url_decode(validated["x"]), "big")
    y = int.from_bytes(_b64url_decode(validated["y"]), "big")
    d = int.from_bytes(_b64url_decode(validated["d"]), "big")
    pub_nums = ec.EllipticCurvePublicNumbers(x=x, y=y, curve=ec.SECP256R1())
    return ec.EllipticCurvePrivateNumbers(private_value=d, public_numbers=pub_nums).private_key()


def create_dpop_proof(
    jwk: dict[str, str],
    *,
    jti: str,
    htm: str = "POST",
    htu: str | None = None,
    iat: int | None = None,
    nonce: str | None = None,
) -> str:
    header = {
        "typ": "dpop+jwt",
        "alg": "ES256",
        "jwk": public_jwk(jwk),
    }
    payload: dict[str, Any] = {
        "jti": jti,
        "htm": htm,
        "htu": _token_url() if htu is None else htu,
        "iat": int(time.time()) if iat is None else int(iat),
    }
    if nonce:
        payload["nonce"] = nonce

    header_b64 = _b64url_encode(_compact_json(header))
    payload_b64 = _b64url_encode(_compact_json(payload))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    private_key = _jwk_to_private_key(jwk)
    der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"{header_b64}.{payload_b64}.{_b64url_encode(raw_sig)}"


def generate_pkce_pair() -> tuple[str, str]:
    verifier = _b64url_encode(secrets.token_bytes(32))
    challenge = _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def build_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    state: str,
    nonce: str,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GOOGLE_AI_PLAN_SCOPES,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "nonce": nonce,
    }
    return f"{_authorize_url()}?{urllib.parse.urlencode(params)}"


def validate_granted_scope(scope_str: str) -> None:
    granted = set((scope_str or "").split())
    if GOOGLE_AI_PLAN_REQUIRED_SCOPE not in granted:
        raise GoogleAIPlanAuthError(
            "Google sign-in did not grant the required scope "
            f"({GOOGLE_AI_PLAN_REQUIRED_SCOPE})."
        )


def validate_id_token(
    id_token: str,
    *,
    client_id: str,
    expected_nonce: str,
    now: float | None = None,
) -> dict[str, Any]:
    if not id_token or id_token.count(".") != 2:
        raise GoogleAIPlanAuthError("Token response missing valid OIDC id_token.")
    try:
        claims = json.loads(_b64url_decode(id_token.split(".")[1]).decode("utf-8"))
    except Exception as exc:
        raise GoogleAIPlanAuthError("Failed to decode OIDC id_token payload.") from exc
    if not isinstance(claims, dict):
        raise GoogleAIPlanAuthError("OIDC id_token payload is not a JSON object.")

    iss = claims.get("iss")
    if iss not in _VALID_ISSUERS:
        raise GoogleAIPlanAuthError(f"Unexpected OIDC id_token issuer: {iss!r}.")
    if claims.get("aud") != client_id:
        raise GoogleAIPlanAuthError("OIDC id_token audience does not match client_id.")
    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not hmac.compare_digest(nonce, expected_nonce):
        raise GoogleAIPlanAuthError("OIDC id_token nonce mismatch.")
    exp = claims.get("exp")
    check_now = time.time() if now is None else float(now)
    if not isinstance(exp, (int, float)) or float(exp) <= check_now - ID_TOKEN_CLOCK_SKEW_S:
        raise GoogleAIPlanAuthError("OIDC id_token is expired.")
    return claims


def resolve_oauth_client(
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
) -> tuple[str, str]:
    cid = (client_id or "").strip() or os.environ.get(ENV_CLIENT_ID, "").strip()
    csec = (client_secret or "").strip() or os.environ.get(ENV_CLIENT_SECRET, "").strip()
    if not cid:
        cfg = read_aither_config_json()
        cid = str(cfg.get("google_ai_plan_client_id") or "").strip()

    if not cid or not csec:
        missing = []
        if not cid:
            missing.append(ENV_CLIENT_ID)
        if not csec:
            missing.append(ENV_CLIENT_SECRET)
        raise GoogleAIPlanConfigError(
            f"Google AI Plan OAuth client is not configured (missing: {', '.join(missing)})."
        )
    return cid, csec


@dataclass
class GoogleAIPlanCredential:
    client_id: str
    access_token: str
    refresh_token: str
    expires_at: float
    scope: str
    dpop_jwk: dict[str, str]
    dpop_nonce: str = ""
    jwk_thumbprint: str = ""
    bound_at: str = ""
    version: int = 1
    provider: str = "google-ai-plan"
    email: str = ""

    def __post_init__(self) -> None:
        self.dpop_jwk = validate_dpop_jwk(self.dpop_jwk)
        if not self.jwk_thumbprint:
            self.jwk_thumbprint = jwk_thumbprint(self.dpop_jwk)
        if not self.bound_at:
            self.bound_at = datetime.now(UTC).isoformat()

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "provider": self.provider,
            "client_id": self.client_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": float(self.expires_at),
            "scope": self.scope,
            "dpop_jwk": validate_dpop_jwk(self.dpop_jwk),
            "dpop_nonce": self.dpop_nonce,
            "jwk_thumbprint": self.jwk_thumbprint or jwk_thumbprint(self.dpop_jwk),
            "bound_at": self.bound_at,
        }


def _resolve_auth_path(auth_path: str | Path | None = None) -> Path:
    if auth_path is not None:
        return Path(auth_path)
    env_path = os.environ.get(ENV_AUTH_PATH, "").strip()
    if env_path:
        return Path(env_path)
    data_dir = os.environ.get("AITHER_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir).expanduser() / _AUTH_FILENAME
    return _aither_dir() / _AUTH_FILENAME


def parse_callback_url(raw_input: str, expected_state: str) -> str:
    text = (raw_input or "").strip()
    if not text:
        raise GoogleAIPlanAuthError("Empty OAuth callback input.")
    parsed = urllib.parse.urlparse(text)
    query = parsed.query if parsed.query else (text.lstrip("?") if "=" in text else "")
    params = urllib.parse.parse_qs(query, keep_blank_values=False)

    err = (params.get("error") or [""])[0]
    if err:
        desc = (params.get("error_description") or [""])[0]
        raise GoogleAIPlanAuthError(
            f"Google OAuth returned error {err!r}" + (f": {desc}" if desc else "")
        )
    state = (params.get("state") or [""])[0]
    if not state or not hmac.compare_digest(state, expected_state):
        raise GoogleAIPlanAuthError("OAuth callback state mismatch.")
    code = (params.get("code") or [""])[0]
    if not code:
        raise GoogleAIPlanAuthError("OAuth callback missing authorization code.")
    return code


class LoopbackOAuthServer:
    """Single-use HTTP callback server strictly bound to ``127.0.0.1:0``."""

    def __init__(self, expected_state: str) -> None:
        self.expected_state = expected_state
        self._event = threading.Event()
        self.code: str | None = None
        self.error: str | None = None

        parent = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != CALLBACK_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                try:
                    parent.code = parse_callback_url(self.path, parent.expected_state)
                    body = (
                        b"<!doctype html><html><body>"
                        b"<h2>AitherOS / awsh sign-in complete</h2>"
                        b"<p>You may close this tab and return to your terminal.</p>"
                        b"</body></html>"
                    )
                    self.send_response(200)
                except GoogleAIPlanAuthError as exc:
                    parent.error = str(exc)
                    body = (
                        b"<!doctype html><html><body>"
                        b"<h2>AitherOS / awsh sign-in failed</h2>"
                        b"<p>Return to your terminal for details.</p>"
                        b"</body></html>"
                    )
                    self.send_response(400)

                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                parent._event.set()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
        )

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"

    def start(self) -> None:
        self._thread.start()

    def wait(self, timeout_s: float) -> str | None:
        if not self._event.wait(timeout=timeout_s):
            return None
        if self.error:
            raise GoogleAIPlanAuthError(self.error)
        return self.code

    def close(self) -> None:
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass


def _parse_server_date_epoch(date_header: str | None) -> int | None:
    if not date_header:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(date_header)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except Exception:
        return None


def _parse_token_error(resp: httpx.Response) -> tuple[str, str]:
    try:
        body = resp.json()
        if isinstance(body, dict):
            return str(body.get("error", "") or ""), str(body.get("error_description", "") or "")
    except Exception:
        pass
    return "", resp.text[:300]


async def exchange_authorization_code(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
    expected_nonce: str,
    dpop_jwk: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout_s: float = DEFAULT_TOKEN_TIMEOUT_S,
) -> GoogleAIPlanCredential:
    jwk = validate_dpop_jwk(dpop_jwk) if dpop_jwk is not None else generate_dpop_jwk()
    token_url = _token_url()
    base_jti = _b64url_encode(hashlib.sha256(code.encode("utf-8")).digest())
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }

    nonce: str | None = None
    iat_override: int | None = None
    skew_retried = False
    resp: httpx.Response | None = None

    async with httpx.AsyncClient(timeout=timeout_s, transport=transport) as client:
        for attempt in range(3):
            jti = base_jti if attempt == 0 else _b64url_encode(secrets.token_bytes(24))
            proof = create_dpop_proof(
                jwk,
                jti=jti,
                htm="POST",
                htu=token_url,
                iat=iat_override,
                nonce=nonce,
            )
            headers = {
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "DPoP": proof,
            }
            resp = await client.post(token_url, data=form, headers=headers)
            if resp.status_code == 200:
                break
            err_code, err_desc = _parse_token_error(resp)
            if resp.status_code == 400 and err_code == "use_dpop_nonce" and attempt < 2:
                new_nonce = (resp.headers.get("dpop-nonce") or "").strip()
                if new_nonce:
                    nonce = new_nonce
                    continue
            if (
                resp.status_code == 400
                and err_code == "invalid_dpop_proof"
                and not skew_retried
                and attempt < 2
            ):
                server_epoch = _parse_server_date_epoch(resp.headers.get("date"))
                if server_epoch is not None:
                    iat_override = server_epoch
                    skew_retried = True
                    continue
            raise GoogleAIPlanAuthError(
                f"Google token exchange failed (HTTP {resp.status_code}"
                + (f", {err_code}" if err_code else "")
                + (f": {err_desc}" if err_desc else "")
                + ")."
            )

    assert resp is not None
    if resp.status_code != 200:
        err_code, err_desc = _parse_token_error(resp)
        raise GoogleAIPlanAuthError(
            f"Google token exchange failed (HTTP {resp.status_code}"
            + (f", {err_code}" if err_code else "")
            + (f": {err_desc}" if err_desc else "")
            + ")."
        )

    payload = resp.json()
    scope = str(payload.get("scope", "") or "")
    validate_granted_scope(scope)
    claims = validate_id_token(
        str(payload.get("id_token", "") or ""),
        client_id=client_id,
        expected_nonce=expected_nonce,
    )

    access_token = str(payload.get("access_token", "") or "")
    refresh_token = str(payload.get("refresh_token", "") or "")
    if not access_token or not refresh_token:
        raise GoogleAIPlanAuthError(
            "Google token exchange response missing access_token or refresh_token."
        )

    expires_in = int(payload.get("expires_in") or DEFAULT_EXPIRES_IN_S)
    return GoogleAIPlanCredential(
        client_id=client_id,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=time.time() + expires_in,
        scope=scope,
        dpop_jwk=jwk,
        dpop_nonce="",
        email=str(claims.get("email") or ""),
    )


def _is_headless() -> bool:
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return True
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return True
    return False


async def login_google_ai_plan(
    *,
    auth_path: str | Path | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    no_browser: bool = False,
    timeout_s: float = DEFAULT_LOGIN_TIMEOUT_S,
    out: Callable[[str], None] = print,
    paste_reader: Callable[[], str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GoogleAIPlanCredential:
    """Run Desktop PKCE + ES256 DPoP OAuth login with loopback + paste capture."""
    cid, csec = resolve_oauth_client(client_id=client_id, client_secret=client_secret)
    target_path = _resolve_auth_path(auth_path)
    code_verifier, code_challenge = generate_pkce_pair()
    state = _b64url_encode(secrets.token_bytes(32))
    nonce = _b64url_encode(secrets.token_bytes(32))
    dpop_jwk = generate_dpop_jwk()

    server = LoopbackOAuthServer(expected_state=state)
    server.start()
    try:
        auth_url = build_authorize_url(
            client_id=cid,
            redirect_uri=server.redirect_uri,
            code_challenge=code_challenge,
            state=state,
            nonce=nonce,
        )
        out("Open this URL in your browser to sign in with Google AI Plan:")
        out(f"  {auth_url}")
        try:
            sys.stdout.flush()
        except Exception:
            pass
        if not no_browser and not _is_headless():
            try:
                from aither_cli.auth_device_flow import _hydrate_linux_display_env
                _hydrate_linux_display_env()
                webbrowser.open(auth_url)
            except Exception:
                pass

        code: str | None = None
        if no_browser or _is_headless() or paste_reader is not None:
            out("Waiting for loopback callback, or paste the final redirect URL and press Enter:")
            try:
                sys.stdout.flush()
            except Exception:
                pass
            pasted_holder: dict[str, Any] = {}
            paste_done = threading.Event()

            def _read_paste() -> None:
                try:
                    reader = paste_reader or (lambda: input())
                    line = reader()
                    if line and line.strip():
                        pasted_holder["raw"] = line.strip()
                except Exception:
                    pass
                finally:
                    paste_done.set()

            threading.Thread(target=_read_paste, daemon=True).start()

            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                if server._event.wait(timeout=0.2):
                    if server.error:
                        raise GoogleAIPlanAuthError(server.error)
                    code = server.code
                    break
                if paste_done.is_set() and "raw" in pasted_holder:
                    code = parse_callback_url(pasted_holder["raw"], state)
                    break
        else:
            code = await asyncio.to_thread(server.wait, timeout_s)

        if not code:
            raise GoogleAIPlanAuthError(
                f"Timed out after {int(timeout_s)}s waiting for Google OAuth callback."
            )
    finally:
        server.close()

    cred = await exchange_authorization_code(
        code=code,
        code_verifier=code_verifier,
        redirect_uri=server.redirect_uri,
        client_id=cid,
        client_secret=csec,
        expected_nonce=nonce,
        dpop_jwk=dpop_jwk,
        transport=transport,
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(target_path, json.dumps(cred.to_dict(), indent=2) + "\n", mode=0o600)
    return cred
