"""Proton Pass Login items as a vault backend (``pass-cli``).

Supports both:
- Headless Personal Access Token / audited AI agent token authentication via
  ``PROTON_PASS_PERSONAL_ACCESS_TOKEN`` (in child env only, never argv), with
  automatic 2-hour session check/re-login via ``pass-cli info`` + ``pass-cli login``.
- Interactive session-lock unlock via ``pass-cli session unlock`` with the lock
  code supplied on stdin (never argv, never env).

List: ``pass-cli vault list --output json`` (or configured vault/share_id) +
``pass-cli item list --share-id <id> --filter-type login --filter-state active --output json``
(metadata only, never ``--show-secrets``).
Resolve password: ``pass-cli item view --share-id <share> --item-id <id> --field password``.
Resolve TOTP: ``pass-cli item totp --share-id <share> --item-id <id> --output json``.
Every audited read sets ``PROTON_PASS_AGENT_REASON`` (<= 300 chars).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent.secret_sources.base import run_cli
from agent.secret_sources.protonpass import (
    _DEFAULT_TOKEN_ENV,
    _PASS_ENV_ALLOWLIST,
    _is_session_error,
    _scrub,
    find_pass_cli,
    sanitize_agent_reason,
)
from agent.vault_backends import unlock as _unlock
from agent.vault_backends.base import LoginBackend, UnlockRequired, run_with_stdin_secret
from agent.vault_backends.onepassword import _all_origins, _web_origins
from agent.vault_store import VaultItemMeta

logger = logging.getLogger(__name__)

_TIMEOUT = 30.0
_DEFAULT_VAULT_AGENT_REASON = "awsh browser credential vault lookup"
_SCOPED_SECRET_ENV_KEYS = frozenset({
    "PROTON_PASS_PERSONAL_ACCESS_TOKEN",
    "PROTON_PASS_ENCRYPTION_KEY",
    "PROTON_PASS_EXTRA_PASSWORD",
    "PROTON_PASS_EXTRA_PASSWORD_FILE",
})


class ProtonPassLoginBackend(LoginBackend):
    name = "protonpass"
    display_name = "Proton Pass"
    prefix = "protonpass:"
    needs_unlock = True

    def __init__(self, cfg: Optional[dict] = None):
        self.cfg = cfg or {}
        from agent.secret_scope import get_secret

        env_name = str(self.cfg.get("personal_access_token_env") or _DEFAULT_TOKEN_ENV)
        self._pat_token = get_secret(env_name, "") or ""
        # item_id -> share_id from the latest ``item list``
        self._item_shares: dict[str, str] = {}
        self._session_checked: bool = False

    # ── auth ────────────────────────────────────────────────────────────────

    def _pass_cli(self) -> Path:
        from aither_cli.profiles_run_elsewhere import run_elsewhere_refusal

        if (refused := run_elsewhere_refusal()) is not None:  # that backend writes binary_path
            raise RuntimeError(refused)
        cli = find_pass_cli(str(self.cfg.get("binary_path") or ""))
        if cli is None:
            raise RuntimeError(
                "Proton Pass CLI (pass-cli) not found — install it or set vault.protonpass.binary_path"
            )
        return cli

    def _env(self, *, include_token: bool = False, agent_reason: str = "") -> dict[str, str]:
        from agent.secret_scope import get_secret

        env = {
            k: os.environ[k]
            for k in _PASS_ENV_ALLOWLIST
            if k in os.environ and k not in _SCOPED_SECRET_ENV_KEYS
        }
        # Encryption key / extra password belong to the active profile's secret scope,
        # never leaked from a sibling profile's launch environment.
        for key in ("PROTON_PASS_ENCRYPTION_KEY", "PROTON_PASS_EXTRA_PASSWORD", "PROTON_PASS_EXTRA_PASSWORD_FILE"):
            if val := get_secret(key, ""):
                env[key] = val
        env["NO_COLOR"] = "1"
        env["PROTON_PASS_DISABLE_TELEMETRY"] = "1"
        env["PROTON_PASS_NO_UPDATE_CHECK"] = "1"

        session_dir = str(self.cfg.get("session_dir") or "").strip()
        if session_dir:
            env["PROTON_PASS_SESSION_DIR"] = session_dir
        key_provider = str(self.cfg.get("key_provider") or "").strip()
        if key_provider:
            env["PROTON_PASS_KEY_PROVIDER"] = key_provider

        reason = (
            agent_reason
            or str(self.cfg.get("agent_reason") or "").strip()
            or env.get("PROTON_PASS_AGENT_REASON", "")
        )
        env["PROTON_PASS_AGENT_REASON"] = sanitize_agent_reason(
            reason, default=_DEFAULT_VAULT_AGENT_REASON
        )

        if include_token and self._pat_token:
            env["PROTON_PASS_PERSONAL_ACCESS_TOKEN"] = self._pat_token
        return env

    def is_unlocked(self) -> bool:
        return bool(self._pat_token) or _unlock.is_unlocked(self.name)

    def unlock(self, master_password: str) -> None:
        """Unlock a locked ``pass-cli`` session with its lock code on stdin (never argv)."""
        generation = _unlock.begin_unlock(self.name)
        cli = self._pass_cli()
        env = self._env(include_token=False)
        proc = run_with_stdin_secret(
            [str(cli), "session", "unlock"],
            env=env,
            secret=master_password,
            timeout=_TIMEOUT,
            label="pass-cli",
        )
        if proc.returncode != 0:
            err = _scrub(proc.stderr or proc.stdout or "", redact_values=(master_password,))[:200]
            # If the user already has an unlocked interactive session with no session lock,
            # `pass-cli info --output json` succeeds directly.
            lowered = err.lower()
            if any(phrase in lowered for phrase in ("no lock", "not locked", "already unlocked")):
                probe = run_cli(
                    [str(cli), "info", "--output", "json"],
                    env=env,
                    timeout=_TIMEOUT,
                    label="pass-cli",
                    timeout_message="pass-cli info timed out",
                    stdin=subprocess.DEVNULL,
                )
                if probe.returncode == 0:
                    if not _unlock.store_session_token(self.name, "session-unlocked", generation):
                        raise RuntimeError("Proton Pass was locked while unlocking; try again")
                    self._session_checked = True
                    return
            raise RuntimeError(f"Proton Pass unlock failed: {err or 'unlock rejected'}")

        if not _unlock.store_session_token(self.name, "session-unlocked", generation):
            raise RuntimeError("Proton Pass was locked while unlocking; try again")
        self._session_checked = True

    def _login_pat(self) -> None:
        session_dir = str(self.cfg.get("session_dir") or "").strip()
        if session_dir:
            Path(session_dir).mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(session_dir, 0o700)
            except OSError:
                pass
        proc = run_cli(
            [str(self._pass_cli()), "login"],
            env=self._env(include_token=True),
            timeout=_TIMEOUT,
            label="pass-cli",
            timeout_message="pass-cli login timed out",
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            err = _scrub(proc.stderr or proc.stdout or "", redact_values=(self._pat_token,))[:200]
            raise RuntimeError(f"pass-cli login failed: {err or f'exited {proc.returncode}'}")
        self._session_checked = True

    def _ensure_pat_session(self) -> None:
        if not self._pat_token or self._session_checked:
            return
        proc = run_cli(
            [str(self._pass_cli()), "info", "--output", "json"],
            env=self._env(include_token=False),
            timeout=_TIMEOUT,
            label="pass-cli",
            timeout_message="pass-cli info timed out",
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            self._session_checked = True
            return
        self._login_pat()

    def _run(self, *args: str, agent_reason: str = "") -> str:
        if not self._pat_token and not _unlock.get_session_token(self.name):
            raise UnlockRequired(self)
        if self._pat_token:
            self._ensure_pat_session()

        cmd = [str(self._pass_cli()), *args]
        env = self._env(include_token=False, agent_reason=agent_reason)
        proc = run_cli(
            cmd,
            env=env,
            timeout=_TIMEOUT,
            label="pass-cli",
            timeout_message="pass-cli timed out",
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            err = _scrub(proc.stderr or "", redact_values=(self._pat_token,))
            if self._pat_token and _is_session_error(err):
                # PAT/agent sessions expire after 2 hours: re-login once and retry.
                self._login_pat()
                proc = run_cli(
                    cmd,
                    env=env,
                    timeout=_TIMEOUT,
                    label="pass-cli",
                    timeout_message="pass-cli timed out",
                    stdin=subprocess.DEVNULL,
                )
                if proc.returncode != 0:
                    err = _scrub(proc.stderr or "", redact_values=(self._pat_token,))
                    raise RuntimeError(f"pass-cli failed: {err[:200]}")
                return proc.stdout or ""
            if not self._pat_token and (
                _is_session_error(err)
                or any(w in err.lower() for w in ("locked", "unlock", "session"))
            ):
                _unlock.lock(self.name)
                self._session_checked = False
                raise UnlockRequired(self)
            raise RuntimeError(f"pass-cli failed: {err[:200]}")
        return proc.stdout or ""

    # ── backend contract ───────────────────────────────────────────────────

    def _vault_targets(self) -> list[tuple[str, str]]:
        """Return ``[(flag, value), ...]`` targeting configured vault/share or all accessible vaults."""
        share_id = str(self.cfg.get("share_id") or "").strip()
        if share_id:
            return [("--share-id", share_id)]
        vault_name = str(self.cfg.get("vault") or self.cfg.get("vault_name") or "").strip()
        if vault_name:
            return [("--vault-name", vault_name)]
        raw = json.loads(self._run("vault", "list", "--output", "json") or "{}")
        vaults = raw.get("vaults", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        targets: list[tuple[str, str]] = []
        for entry in vaults:
            if not isinstance(entry, dict):
                continue
            sid = str(entry.get("share_id") or entry.get("shareId") or entry.get("id") or "").strip()
            if sid:
                targets.append(("--share-id", sid))
            elif name := str(entry.get("name") or "").strip():
                targets.append(("--vault-name", name))
        return targets

    def list_items(self) -> list[VaultItemMeta]:
        if not self.is_unlocked():
            return []
        targets = self._vault_targets()
        out: list[VaultItemMeta] = []
        self._item_shares = {}
        seen_ids: set[str] = set()

        for flag, target_val in targets:
            raw_text = self._run(
                "item", "list", flag, target_val,
                "--filter-type", "login", "--filter-state", "active",
                "--output", "json",
            )
            payload = json.loads(raw_text or "{}")
            items = (
                payload.get("items", [])
                if isinstance(payload, dict)
                else (payload if isinstance(payload, list) else [])
            )
            default_share = target_val if flag == "--share-id" else ""
            for item in items:
                meta = self._parse_login_item(item, default_share=default_share)
                if meta is None:
                    continue
                item_id, share_id, vault_meta = meta
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
                self._item_shares[item_id] = share_id
                out.append(vault_meta)
        return out

    def _parse_login_item(
        self, item: Any, *, default_share: str = "",
    ) -> Optional[tuple[str, str, VaultItemMeta]]:
        if not isinstance(item, dict):
            return None
        state = item.get("state")
        if str(state or "").lower() == "trashed" or state == 2:
            return None

        item_id = str(item.get("item_id") or item.get("id") or "").strip()
        if not item_id:
            return None
        share_id = str(item.get("share_id") or item.get("shareId") or default_share or "").strip()

        content = item.get("content") if isinstance(item.get("content"), dict) else {}
        inner = content.get("content") if isinstance(content.get("content"), dict) else {}
        login = (
            inner.get("Login")
            or inner.get("login")
            or (content.get("Login") if isinstance(content.get("Login"), dict) else None)
            or (content.get("login") if isinstance(content.get("login"), dict) else None)
            or content
        )
        if not isinstance(login, dict):
            login = {}

        raw_urls = login.get("urls") or item.get("urls") or []
        urls = [str(u) for u in raw_urls if isinstance(u, str) and u.strip()]
        origins = _all_origins(urls)
        if not origins:
            return None

        username = str(
            login.get("username")
            or login.get("item_username")
            or item.get("item_username")
            or item.get("username")
            or ""
        ).strip()
        email = str(
            login.get("email")
            or login.get("item_email")
            or item.get("item_email")
            or item.get("email")
            or ""
        ).strip()

        if username:
            identifier_type, identifier = "username", username
        elif email:
            identifier_type, identifier = "email", email
        else:
            identifier_type, identifier = None, None

        title = str(item.get("title") or content.get("title") or origins[0]).strip() or origins[0]
        created_at = str(item.get("created_at") or item.get("create_time") or "")
        meta = VaultItemMeta(
            id=f"{self.prefix}{item_id}",
            kind="login",
            label=title,
            origin=origins[0],
            created_at=created_at,
            identifier_type=identifier_type,
            identifier=identifier,
            allowed_origins=_web_origins(origins),
        )
        return item_id, share_id, meta

    def get_meta(self, handle: str) -> Optional[VaultItemMeta]:
        return next((m for m in self.list_items() if m.id == handle), None)

    def _item_selector(self, handle: str) -> list[str]:
        """``pass-cli item view/totp`` selector for a previously listed login.
        Raises ``UnlockRequired`` while locked, and refuses any unlisted handle
        (or flag-shaped ID) before any secret read."""
        if not self.is_unlocked():
            raise UnlockRequired(self)
        if not handle.startswith(self.prefix):
            raise RuntimeError("Proton Pass login handle has wrong prefix")
        item_id = handle[len(self.prefix):]
        if not item_id or item_id.startswith("-"):
            raise RuntimeError("Proton Pass login not found; list logins again")
        if item_id not in self._item_shares:
            self.list_items()
        if item_id not in self._item_shares:
            raise RuntimeError("Proton Pass login not found; list logins again")
        share_id = self._item_shares[item_id]
        if share_id:
            return ["--share-id", share_id, "--item-id", item_id]
        vault_name = str(self.cfg.get("vault") or self.cfg.get("vault_name") or "").strip()
        if vault_name:
            return ["--vault-name", vault_name, "--item-id", item_id]
        return ["--item-id", item_id]

    def resolve_password(self, handle: str) -> str:
        selector = self._item_selector(handle)
        reason = str(self.cfg.get("agent_reason") or "").strip() or "awsh browser credential fill password lookup"
        return self._run(
            "item", "view", *selector, "--field", "password",
            agent_reason=reason,
        ).rstrip("\r\n")

    def resolve_otp(self, handle: str) -> Optional[str]:
        """Generate current TOTP code via ``pass-cli item totp --output json``."""
        try:
            selector = self._item_selector(handle)
            reason = str(self.cfg.get("agent_reason") or "").strip() or "awsh browser credential fill TOTP lookup"
            raw = self._run(
                "item", "totp", *selector, "--output", "json",
                agent_reason=reason,
            ).strip()
        except UnlockRequired:
            raise
        except Exception:
            return None
        return _extract_totp_code(raw)


def _extract_totp_code(raw: str) -> Optional[str]:
    """Parse ``pass-cli item totp --output json`` (``{"totp": "123456"}``) or raw digits."""
    if not raw:
        return None
    if raw.isdigit():
        return raw
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        # Prefer standard "totp" field if present, else first digit-only TOTP value.
        for key, val in data.items():
            if isinstance(key, str) and key.lower() == "totp" and isinstance(val, str):
                cleaned = val.strip()
                if cleaned.isdigit():
                    return cleaned
        for val in data.values():
            if isinstance(val, str):
                cleaned = val.strip()
                if cleaned.isdigit():
                    return cleaned
    return None
