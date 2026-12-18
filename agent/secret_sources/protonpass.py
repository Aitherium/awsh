"""Proton Pass (``pass-cli``) secret source.

Users map env-var names to ``pass://vault/item/field`` references in
``secrets.protonpass.env``; each is resolved with ``pass-cli item view -- <ref>``
using either an existing authenticated ``pass-cli`` session or headless
Personal Access Token / audited AI agent token authentication via
``PROTON_PASS_PERSONAL_ACCESS_TOKEN``.

Security invariants:
- Secret values and PATs are NEVER passed on CLI argv (``pass-cli login`` reads
  ``PROTON_PASS_PERSONAL_ACCESS_TOKEN`` from an allowlisted child environment).
- ``PROTON_PASS_AGENT_REASON`` (<= 300 chars) is always set on audited item
  reads so AI agent tokens succeed with encrypted audit trails.
- PAT/agent sessions expire after 2 hours: ``pass-cli info --output json`` checks
  the session before fetching and automatically re-authenticates via
  ``pass-cli login`` when a PAT is available.
- Complete, error-free pulls are cached in-process and under
  ``<hermes_home>/protonpass_cache.json`` (values only; auth material is
  fingerprinted, never stored).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess  # tests monkeypatch ``pp.subprocess.run``; production goes through run_cli
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from agent.secret_sources._cache import CachedFetch, SecretCache, fingerprint as _fingerprint
from agent.secret_sources.base import (
    ErrorKind,
    FetchResult,
    SecretSource,
    build_minimal_provider_env,
    classify_cli_error,
    coerce_float,
    get_source_environment,
    is_valid_env_name,
    run_cli,
)
from agent.secret_sources.registry import overrides_existing
from hermes_constants import is_launch_only_env_key

logger = logging.getLogger(__name__)

_PASS_RUN_TIMEOUT = 30
_DEFAULT_TOKEN_ENV = "PROTON_PASS_PERSONAL_ACCESS_TOKEN"
_DEFAULT_AGENT_REASON = "awsh secret source startup fetch"
_MAX_AGENT_REASON_LEN = 300
_VALID_KEY_PROVIDERS = frozenset({"env", "fs", "keyring"})

# Bootstrap credentials that must NEVER be overwritten by any secret source or
# leaked into unrelated terminal children.
_PROTECTED_ENV_VARS = frozenset({
    "PROTON_PASS_PERSONAL_ACCESS_TOKEN",
    "PROTON_PASS_ENCRYPTION_KEY",
    "PROTON_PASS_EXTRA_PASSWORD",
    "PROTON_PASS_PASSWORD",
    "PROTON_PASS_TOTP",
})

# Minimal allowlisted child env (never the full post-dotenv os.environ, which
# holds every provider credential). PROTON_PASS_PERSONAL_ACCESS_TOKEN is only
# injected explicitly on `pass-cli login`, never ambiently forwarded to other
# subcommands.
_PASS_ENV_ALLOWLIST = (
    "PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SystemRoot",
    "TMPDIR", "TMP", "TEMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "PROTON_PASS_SESSION_DIR", "PROTON_PASS_KEY_PROVIDER", "PROTON_PASS_LINUX_KEYRING",
    "PROTON_PASS_ENCRYPTION_KEY", "PROTON_PASS_EXTRA_PASSWORD", "PROTON_PASS_EXTRA_PASSWORD_FILE",
    "PROTON_PASS_AGENT_REASON", "PASS_LOG_LEVEL",
    "PROTON_PASS_DISABLE_TELEMETRY", "PROTON_PASS_NO_UPDATE_CHECK",
)

# L1 key folds in str(home_path) so a HERMES_HOME switch inside one long-lived
# process (the gateway) can't return another profile's secrets. The disk key
# omits home because the file already lives in that home.
_CacheKey = tuple[str, str, str, str]  # (auth_fp, session_dir, home, refs_fp)
_DISK_CACHE_BASENAME = "protonpass_cache.json"


def _disk_key_str(cache_key: _CacheKey) -> str:
    auth_fp, session_dir, _home, refs_fp = cache_key
    return f"{auth_fp}|{session_dir}|{refs_fp}"


_STORE: SecretCache[_CacheKey] = SecretCache(_DISK_CACHE_BASENAME, key_serializer=_disk_key_str)
_CACHE = _STORE.memory  # tests flush L1 directly

_DOCS_URL = "https://developer.proton.me/pass-cli/reference"
_MISSING_BINARY_HINT = (
    f"Install the Proton Pass CLI (pass-cli: {_DOCS_URL}) "
    "or set secrets.protonpass.binary_path."
)

# Ordered classification rules — first match wins. Keep specific item/vault
# missing rules distinct from binary-missing so "item not found" never reports
# BINARY_MISSING.
_PASS_ERROR_RULES = (
    (ErrorKind.TIMEOUT, ("timed out",)),
    (ErrorKind.BINARY_MISSING, (
        "pass-cli not found", "not found on path", "not an executable", "failed to invoke",
    )),
    (ErrorKind.AUTH_EXPIRED, ("session expired", "token expired", "expired session")),
    (ErrorKind.AUTH_FAILED, (
        "requires an authenticated client", "there is no session", "no session",
        "not authenticated", "not logged in", "unauthorized", "invalid token",
        "personal access token", "authentication", "agent reason", "401", "403",
    )),
    (ErrorKind.REF_INVALID, (
        "item not found", "vault not found", "field not found", "share not found",
        "invalid uri", "invalid pass://", "no such item", "not found",
    )),
    (ErrorKind.EMPTY_VALUE, ("empty value",)),
    (ErrorKind.RATE_LIMITED, ("rate limit", "too many requests", "429")),
    (ErrorKind.NETWORK, ("network", "connection", "resolve host", "dns", "tls", "502", "503", "504")),
)

_SESSION_EXPIRED_MARKERS = (
    "requires an authenticated client",
    "there is no session",
    "no session",
    "session expired",
    "token expired",
    "not authenticated",
    "not logged in",
    "unauthorized",
    "401",
)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


def _classify_pass_error(message: str) -> ErrorKind:
    return classify_cli_error(message, _PASS_ERROR_RULES)


def _is_session_error(message: str) -> bool:
    lowered = (message or "").lower()
    return any(marker in lowered for marker in _SESSION_EXPIRED_MARKERS)


def sanitize_agent_reason(reason: str, *, default: str = _DEFAULT_AGENT_REASON) -> str:
    """Normalize a ``PROTON_PASS_AGENT_REASON`` value: single-line, non-empty, <= 300 chars."""
    cleaned = _CONTROL_RE.sub(" ", str(reason or "")).strip()
    if not cleaned:
        cleaned = default
    return cleaned[:_MAX_AGENT_REASON_LEN]


def _validate_references(references: Optional[dict[str, str]]) -> tuple[dict[str, str], list[str]]:
    """``(valid_refs, warnings)``: keep valid env names bound to stripped ``pass://vault/item/field`` refs."""
    valid: dict[str, str] = {}
    warnings: list[str] = []
    for name, ref in (references or {}).items():
        if not is_valid_env_name(name):
            warnings.append(f"Skipping {name!r}: not a valid env-var name")
        elif not isinstance(ref, str):
            warnings.append(f"Skipping {name!r}: reference is not a string")
        else:
            stripped = ref.strip()
            if not stripped.startswith("pass://"):
                warnings.append(f"Skipping {name!r}: {ref!r} is not a pass:// secret reference")
                continue
            body = stripped[len("pass://"):]
            parts = body.split("/")
            if len(parts) < 3 or any(not part.strip() for part in parts[:3]):
                warnings.append(
                    f"Skipping {name!r}: {ref!r} must have the form pass://<vault>/<item>/<field>"
                )
                continue
            valid[name] = stripped
    return valid, warnings


def _auth_fingerprint(token_env: str, *, session_dir: str = "", key_provider: str = "") -> str:
    """SHA-256 prefix over everything ``pass-cli`` authenticates with, so an identity
    or session-dir switch never reuses stale cached values."""
    source_env = get_source_environment()
    eff_session_dir = session_dir or source_env.get("PROTON_PASS_SESSION_DIR", "")
    eff_key_provider = key_provider or source_env.get("PROTON_PASS_KEY_PROVIDER", "")
    parts = [
        f"token={source_env.get(token_env, '')}",
        f"session_dir={eff_session_dir}",
        f"key_provider={eff_key_provider}",
        f"enc_key={source_env.get('PROTON_PASS_ENCRYPTION_KEY', '')}",
    ]
    return _fingerprint("\n".join(parts))


def _refs_fingerprint(references: dict[str, str]) -> str:
    return _fingerprint("\n".join(f"{name}={references[name]}" for name in sorted(references)))


def find_pass_cli(binary_path: str = "") -> Optional[Path]:
    """Resolve a usable ``pass-cli`` binary, or None. A pinned ``binary_path`` is used
    verbatim — pinned-but-missing returns None rather than falling back to PATH."""
    if binary_path:
        candidate = Path(binary_path)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            return None
        return candidate
    found = shutil.which("pass-cli")
    return Path(found) if found else None


def _scrub(text: str, *, redact_values: tuple[str, ...] = ()) -> str:
    """Strip ANSI escape sequences, drop any secret material, and trim."""
    from utils.text import strip_ansi

    cleaned = strip_ansi(text or "").replace("\x1b", "")
    for secret in redact_values:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned.strip()


def _pass_child_env(
    *,
    token_value: str = "",
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
    include_token: bool = False,
) -> dict[str, str]:
    """Minimal allowlisted child environment for ``pass-cli`` invocations."""
    source_env = get_source_environment()
    extra: dict[str, str] = {
        "PROTON_PASS_DISABLE_TELEMETRY": "1",
        "PROTON_PASS_NO_UPDATE_CHECK": "1",
    }
    if session_dir:
        extra["PROTON_PASS_SESSION_DIR"] = session_dir
    if key_provider:
        extra["PROTON_PASS_KEY_PROVIDER"] = key_provider
    reason = agent_reason or source_env.get("PROTON_PASS_AGENT_REASON", "")
    extra["PROTON_PASS_AGENT_REASON"] = sanitize_agent_reason(reason)
    if include_token and token_value:
        extra["PROTON_PASS_PERSONAL_ACCESS_TOKEN"] = token_value
    env = build_minimal_provider_env(source_env, allow_env=_PASS_ENV_ALLOWLIST, extra_env=extra)
    if not include_token:
        env.pop("PROTON_PASS_PERSONAL_ACCESS_TOKEN", None)
    return env


def _login_with_pat(
    binary: Path,
    *,
    token_value: str,
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
) -> None:
    """Authenticate ``pass-cli`` non-interactively via ``PROTON_PASS_PERSONAL_ACCESS_TOKEN``
    in the child env (NEVER via ``--pat`` on argv)."""
    if session_dir:
        Path(session_dir).mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(session_dir, 0o700)
        except OSError:
            pass
    cmd = [str(binary), "login"]
    env = _pass_child_env(
        token_value=token_value,
        session_dir=session_dir,
        key_provider=key_provider,
        agent_reason=agent_reason,
        include_token=True,
    )
    proc = run_cli(
        cmd,
        env=env,
        timeout=_PASS_RUN_TIMEOUT,
        label="pass-cli",
        timeout_message=f"pass-cli login timed out after {_PASS_RUN_TIMEOUT}s",
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        err = _scrub(proc.stderr or proc.stdout or "", redact_values=(token_value,))[:240]
        if err:
            raise RuntimeError(f"pass-cli login failed: {err}")
        raise RuntimeError(f"pass-cli login exited {proc.returncode}")


def _ensure_session(
    binary: Path,
    *,
    token_value: str = "",
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
) -> None:
    """Verify an active ``pass-cli`` session via ``pass-cli info --output json``.
    If absent/expired (e.g. after the 2h PAT TTL) and ``token_value`` is available,
    automatically re-authenticate with ``pass-cli login``."""
    cmd = [str(binary), "info", "--output", "json"]
    env = _pass_child_env(
        session_dir=session_dir,
        key_provider=key_provider,
        agent_reason=agent_reason,
        include_token=False,
    )
    proc = run_cli(
        cmd,
        env=env,
        timeout=_PASS_RUN_TIMEOUT,
        label="pass-cli",
        timeout_message=f"pass-cli info timed out after {_PASS_RUN_TIMEOUT}s",
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode == 0:
        return
    if token_value:
        _login_with_pat(
            binary,
            token_value=token_value,
            session_dir=session_dir,
            key_provider=key_provider,
            agent_reason=agent_reason,
        )
        return
    err = _scrub(proc.stderr or proc.stdout or "")[:240]
    if err:
        raise RuntimeError(f"pass-cli is not authenticated: {err}")
    raise RuntimeError(f"pass-cli info exited {proc.returncode}")


def _run_pass_view(
    binary: Path,
    reference: str,
    *,
    token_value: str = "",
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
) -> str:
    """Resolve one ``pass://`` reference via ``pass-cli item view -- <ref>``;
    retries once after re-login if a 2h PAT session expires mid-fetch."""
    cmd = [str(binary), "item", "view", "--", reference]
    env = _pass_child_env(
        session_dir=session_dir,
        key_provider=key_provider,
        agent_reason=agent_reason,
        include_token=False,
    )
    proc = run_cli(
        cmd,
        env=env,
        timeout=_PASS_RUN_TIMEOUT,
        label="pass-cli",
        timeout_message=f"pass-cli item view timed out after {_PASS_RUN_TIMEOUT}s for {reference!r}",
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        err = _scrub(proc.stderr or "", redact_values=(token_value,))[:240]
        if token_value and _is_session_error(err):
            _login_with_pat(
                binary,
                token_value=token_value,
                session_dir=session_dir,
                key_provider=key_provider,
                agent_reason=agent_reason,
            )
            proc = run_cli(
                cmd,
                env=env,
                timeout=_PASS_RUN_TIMEOUT,
                label="pass-cli",
                timeout_message=f"pass-cli item view timed out after {_PASS_RUN_TIMEOUT}s for {reference!r}",
                stdin=subprocess.DEVNULL,
            )
            if proc.returncode != 0:
                err = _scrub(proc.stderr or "", redact_values=(token_value,))[:240]
                if err:
                    raise RuntimeError(f"pass-cli item view failed for {reference!r}: {err}")
                raise RuntimeError(f"pass-cli item view exited {proc.returncode} for {reference!r}")
        else:
            if err:
                raise RuntimeError(f"pass-cli item view failed for {reference!r}: {err}")
            raise RuntimeError(f"pass-cli item view exited {proc.returncode} for {reference!r}")

    value = (proc.stdout or "").rstrip("\r\n")
    if not value.strip():
        raise RuntimeError(f"pass-cli item view returned an empty value for {reference!r}")
    return value


def fetch_protonpass_secrets(
    *,
    references: dict[str, str],
    token_env: str = _DEFAULT_TOKEN_ENV,
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
    binary: Optional[Path] = None,
    binary_path: str = "",
    use_cache: bool = True,
    cache_ttl_seconds: float = 300,
    home_path: Optional[Path] = None,
) -> tuple[dict[str, str], list[str]]:
    """Resolve ``references`` (name -> ``pass://...``) to ``(secrets, warnings)``.

    Raises ``RuntimeError`` when ``pass-cli`` is missing or session
    authentication fails; per-ref view errors become warnings. Only a complete,
    error-free pull is cached.
    """
    valid, warnings = _validate_references(references)
    if not valid:
        return {}, warnings

    source_env = get_source_environment()
    token_value = source_env.get(token_env, "").strip()
    eff_session_dir = (session_dir or "").strip()
    eff_key_provider = (key_provider or "").strip()
    if eff_key_provider and eff_key_provider not in _VALID_KEY_PROVIDERS:
        raise RuntimeError(
            f"secrets.protonpass.key_provider {eff_key_provider!r} must be one of: "
            f"{', '.join(sorted(_VALID_KEY_PROVIDERS))}"
        )

    cache_key: _CacheKey = (
        _auth_fingerprint(token_env, session_dir=eff_session_dir, key_provider=eff_key_provider),
        eff_session_dir,
        str(home_path) if home_path is not None else "",
        _refs_fingerprint(valid),
    )

    if use_cache:
        cached = _STORE.lookup(cache_key, cache_ttl_seconds, home_path)
        if cached is not None:
            return dict(cached.secrets), warnings

    cli = binary or find_pass_cli(binary_path)
    if cli is None:
        raise RuntimeError(
            f"pass-cli not found.  Install the Proton Pass CLI ({_DOCS_URL}) or set "
            "secrets.protonpass.binary_path to its absolute location."
        )

    _ensure_session(
        cli,
        token_value=token_value,
        session_dir=eff_session_dir,
        key_provider=eff_key_provider,
        agent_reason=agent_reason,
    )

    secrets: dict[str, str] = {}
    read_errors = 0
    for name in sorted(valid):
        try:
            secrets[name] = _run_pass_view(
                cli,
                valid[name],
                token_value=token_value,
                session_dir=eff_session_dir,
                key_provider=eff_key_provider,
                agent_reason=agent_reason,
            )
        except RuntimeError as exc:
            warnings.append(str(exc))
            read_errors += 1

    if use_cache and not read_errors and secrets:
        _STORE.store(
            cache_key,
            CachedFetch(secrets=dict(secrets), fetched_at=time.time()),
            cache_ttl_seconds,
            home_path,
        )

    return secrets, warnings


def _missing_binary_error(binary_path: str) -> str:
    if binary_path:
        return f"secrets.protonpass.binary_path ({binary_path!r}) is not an executable pass-cli binary."
    return (
        "secrets.protonpass.enabled is true but pass-cli was not found on PATH.  Install it "
        f"({_DOCS_URL}) or set secrets.protonpass.binary_path."
    )


def skip_reason(name: str, *, token_env: str, override_existing: bool, preserve: frozenset) -> str:
    """Why ``name`` is never applied, decided before any ``pass-cli`` call; ``""`` when it would be."""
    if name == token_env or name in _PROTECTED_ENV_VARS:
        return "protected auth var"
    if is_launch_only_env_key(name):
        return "launch-only"
    if os.environ.get(name) and not overrides_existing(name, override_existing, preserve):
        return "already set"
    return ""


def apply_protonpass_secrets(
    *,
    enabled: bool,
    env: Optional[dict[str, str]] = None,
    personal_access_token_env: str = _DEFAULT_TOKEN_ENV,
    session_dir: str = "",
    key_provider: str = "",
    agent_reason: str = "",
    binary_path: str = "",
    override_existing: bool = True,
    cache_ttl_seconds: float = 300,
    home_path: Optional[Path] = None,
    preserve: frozenset = frozenset(),
) -> FetchResult:
    """Resolve configured ``pass://`` references and set them on ``os.environ``
    (``aither secrets protonpass sync --apply``). Never raises."""
    result = FetchResult()
    if not enabled:
        return result

    valid, warnings = _validate_references(env)
    result.warnings.extend(warnings)

    def _guarded(name: str) -> bool:
        return bool(skip_reason(
            name,
            token_env=personal_access_token_env,
            override_existing=override_existing,
            preserve=preserve,
        ))

    result.skipped.extend(n for n in valid if _guarded(n))
    refs_to_fetch = {n: ref for n, ref in valid.items() if not _guarded(n)}
    if not refs_to_fetch:
        return result

    binary = find_pass_cli(binary_path)
    result.binary_path = binary
    if binary is None:
        return result.fail(_missing_binary_error(binary_path), ErrorKind.BINARY_MISSING)

    try:
        secrets, fetch_warnings = fetch_protonpass_secrets(
            references=refs_to_fetch,
            token_env=personal_access_token_env,
            session_dir=session_dir,
            key_provider=key_provider,
            agent_reason=agent_reason,
            binary=binary,
            cache_ttl_seconds=cache_ttl_seconds,
            home_path=home_path,
        )
    except RuntimeError as exc:
        return result.fail(str(exc), _classify_pass_error(str(exc)))

    result.secrets = secrets
    result.warnings.extend(fetch_warnings)
    for name, value in secrets.items():
        if _guarded(name):
            if name not in result.skipped:
                result.skipped.append(name)
            continue
        os.environ[name] = value
        result.applied.append(name)
    return result


class ProtonPassSource(SecretSource):
    """Proton Pass as a registered **mapped** source (explicit per-var
    ``pass://vault/item/field`` bindings, so its claims outrank bulk sources)."""

    name = "protonpass"
    label = "Proton Pass"
    shape = "mapped"
    scheme = "pass"
    token_env_key = "personal_access_token_env"
    default_token_env = _DEFAULT_TOKEN_ENV
    # Class-level extra bootstrap credentials read by registry.bootstrap_token_names()
    # without invoking any per-instance method.
    extra_protected_env_vars = (
        "PROTON_PASS_ENCRYPTION_KEY",
        "PROTON_PASS_EXTRA_PASSWORD",
    )
    override_existing_default = True
    _AUTH_HINT = (
        "Run `aither secrets protonpass token` to store a Personal Access Token "
        "({token_env}), or `pass-cli login` for an interactive session."
    )
    remediation_hints = {
        ErrorKind.AUTH_FAILED: _AUTH_HINT,
        ErrorKind.AUTH_EXPIRED: _AUTH_HINT,
        ErrorKind.BINARY_MISSING: _MISSING_BINARY_HINT,
    }

    def protected_env_vars(self, cfg: dict) -> frozenset[str]:
        """Protect PAT, local encryption key, and extra password from ever being overwritten."""
        vars_set = set(_PROTECTED_ENV_VARS)
        token_var = self.token_env(cfg)
        if token_var:
            vars_set.add(token_var)
        return frozenset(vars_set)

    def config_schema(self) -> dict:
        return {
            "enabled": {"description": "Master switch", "default": False},
            "env": {"description": "Map of ENV_VAR -> pass://vault/item/field reference", "default": {}},
            "personal_access_token_env": {
                "description": "Env var holding the Proton Pass Personal Access Token (unset = interactive session)",
                "default": _DEFAULT_TOKEN_ENV,
            },
            "session_dir": {
                "description": "Custom PROTON_PASS_SESSION_DIR (empty = pass-cli default or env)",
                "default": "",
            },
            "key_provider": {
                "description": "PROTON_PASS_KEY_PROVIDER: env | fs | keyring (empty = pass-cli default or env)",
                "default": "",
            },
            "agent_reason": {
                "description": "Audit reason passed as PROTON_PASS_AGENT_REASON (<= 300 chars)",
                "default": _DEFAULT_AGENT_REASON,
            },
            "binary_path": {"description": "Pin the pass-cli binary (empty = resolve via PATH)", "default": ""},
            "cache_ttl_seconds": {"description": "Disk+memory cache TTL; 0 disables", "default": 300},
            "override_existing": {"description": "Resolved values overwrite .env/shell values", "default": True},
        }

    def fetch(self, cfg: dict, home_path: Path) -> FetchResult:
        cfg = cfg if isinstance(cfg, dict) else {}
        result = FetchResult()

        env_map = cfg.get("env")
        valid, warnings = _validate_references(env_map if isinstance(env_map, dict) else None)
        result.warnings.extend(warnings)
        if not valid:
            if not warnings:
                result.fail(
                    "secrets.protonpass.enabled is true but the env: map is empty.  "
                    "Add ENV_VAR: pass://vault/item/field entries.",
                    ErrorKind.NOT_CONFIGURED,
                )
            return result

        binary_path = str(cfg.get("binary_path") or "")
        binary = find_pass_cli(binary_path)
        result.binary_path = binary
        if binary is None:
            return result.fail(_missing_binary_error(binary_path), ErrorKind.BINARY_MISSING)

        try:
            secrets, fetch_warnings = fetch_protonpass_secrets(
                references=valid,
                token_env=self.token_env(cfg),
                session_dir=str(cfg.get("session_dir") or "").strip(),
                key_provider=str(cfg.get("key_provider") or "").strip(),
                agent_reason=str(cfg.get("agent_reason") or "").strip(),
                binary=binary,
                cache_ttl_seconds=coerce_float(cfg.get("cache_ttl_seconds", 300), 300.0),
                home_path=home_path,
            )
        except RuntimeError as exc:
            return result.fail(str(exc), _classify_pass_error(str(exc)))

        result.secrets = secrets
        result.warnings.extend(fetch_warnings)
        if not secrets and fetch_warnings:
            return result.fail(fetch_warnings[0], _classify_pass_error(fetch_warnings[0]))
        return result


def clear_caches(home_path: Optional[Path] = None) -> None:
    """Drop in-process AND disk caches (e.g. after a PAT rotation)."""
    _STORE.clear(home_path)


_reset_cache_for_tests = clear_caches
