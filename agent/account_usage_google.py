"""Google AI Ultra / Cloud Code Assist (`v1internal:`) quota usage fetcher.

Clean-room adaptation of the Cloud Code Assist quota protocol (`loadCodeAssist`,
`retrieveUserQuotaSummary`, `retrieveUserQuota`, `fetchAvailableModels`) inspired by
``pathscale/agy-swap-rs`` (MIT OR Apache-2.0).

Feeds ``/usage``, the TUI model picker per-account gauges (``account_usage_cache``),
and quota-aware ``balanced`` pool selection (``credential_pool_selection``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

DEFAULT_CLOUD_CODE_API = "https://daily-cloudcode-pa.googleapis.com/v1internal:"
PROJECT_MEMO_TTL_S = 15 * 60.0
FIVE_HOUR_MAX_HORIZON_S = 5 * 3600 + 600
HTTP_TIMEOUT_S = 10.0

_TIER_NAMES = {
    "free-tier": "Free",
    "g1-pro-tier": "Google AI Pro",
    "g1-ultra-tier": "Google AI Ultra",
    "g1-ultra-lite-tier": "Google AI Ultra Lite",
}

_project_lock = threading.Lock()
# token_fp -> (project_id, plan_tier, cached_at_mono)
_project_memo: dict[str, tuple[str, Optional[str], float]] = {}


def _cloud_base_url(base_url: Optional[str] = None) -> str:
    if base_url and "googleapis.com" in base_url:
        return base_url.strip()
    for var in ("AITHER_GOOGLE_QUOTA_API_URL", "AGY_SWAP_CLOUD_CODE_URL", "AGY_SWAP_QUOTA_API_URL"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return DEFAULT_CLOUD_CODE_API


def _method_url(base: str, method: str) -> str:
    trimmed = base.strip()
    if trimmed.endswith(":"):
        return f"{trimmed}{method}"
    if trimmed.endswith("/v1internal"):
        return f"{trimmed}:{method}"
    return f"{trimmed.rstrip('/')}/v1internal:{method}"


def _token_fp(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _extract_project(raw: Any) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        return str(raw.get("id") or "").strip()
    return ""


def _extract_plan_tier(info: dict[str, Any]) -> Optional[str]:
    for key in ("paidTier", "currentTier"):
        tier = info.get(key)
        if isinstance(tier, dict):
            tid = str(tier.get("id") or "").strip()
            name = str(tier.get("name") or "").strip()
            if tid in _TIER_NAMES:
                return _TIER_NAMES[tid]
            if name:
                return name
            if tid:
                return tid
    plan_info = info.get("planInfo")
    if isinstance(plan_info, dict):
        plan_type = str(plan_info.get("planType") or "").strip()
        if plan_type:
            return plan_type
    return None


def _parse_reset_dt(bucket: dict[str, Any]) -> Optional[datetime]:
    raw = bucket.get("resetTime") or bucket.get("reset_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _extract_remaining_pct(bucket: dict[str, Any], *, default_zero: bool = False) -> Optional[float]:
    frac = bucket.get("remainingFraction")
    if frac is None:
        frac = bucket.get("remaining_fraction")
    if isinstance(frac, (int, float)) and not isinstance(frac, bool):
        return max(0.0, min(1.0, float(frac))) * 100.0
    pct = bucket.get("remainingPercent")
    if pct is None:
        pct = bucket.get("remaining_pct")
    if isinstance(pct, (int, float)) and not isinstance(pct, bool):
        return max(0.0, min(100.0, float(pct)))
    if bucket.get("exhausted") is True or default_zero:
        return 0.0
    return None


def _classify_pool(bucket_id: str, group_name: str) -> Optional[str]:
    bid = (bucket_id or "").strip().lower()
    if bid:
        if "argon" in bid:
            return "Argon"
        if bid == "gemini" or bid.startswith("gemini-"):
            return "Gemini"
        if any(bid.startswith(p) for p in ("3p-", "claude-", "gpt-", "anthropic-", "openai-", "third_party", "third-party")) or bid == "claude_gpt":
            return "Claude/GPT"
    g = (group_name or "").strip().lower()
    if "argon" in g:
        return "Argon"
    if "gemini" in g:
        return "Gemini"
    if any(k in g for k in ("claude", "gpt", "third")):
        return "Claude/GPT"
    return None


def _classify_window(raw_window: str, bucket_id: str, reset_at: Optional[datetime], now: datetime) -> str:
    w = (raw_window or "").strip().lower()
    if w in ("5h", "5hr", "5_hour", "5-hour", "five_hour", "short", "hourly", "daily"):
        return "5h"
    if w in ("weekly", "7d", "1w", "week", "long", "monthly"):
        return "weekly"
    bid = (bucket_id or "").strip().lower()
    if bid.endswith(("-5h", "-5hr", "-short")):
        return "5h"
    if bid.endswith(("-weekly", "-7d", "-1w")):
        return "weekly"
    if reset_at is not None:
        delta = (reset_at - now).total_seconds()
        return "5h" if delta <= FIVE_HOUR_MAX_HORIZON_S else "weekly"
    return "5h"


def _merge_bucket(
    slots: dict[tuple[str, str], tuple[float, Optional[datetime]]],
    pool_name: str,
    win_kind: str,
    remaining_pct: float,
    reset_at: Optional[datetime],
    now: datetime,
) -> None:
    key = (pool_name, win_kind)
    cur = slots.get(key)
    if cur is None:
        slots[key] = (remaining_pct, reset_at)
        return
    cur_pct, cur_reset = cur
    cur_exp = cur_reset is not None and cur_reset <= now
    cand_exp = reset_at is not None and reset_at <= now
    if cur_exp and not cand_exp:
        slots[key] = (remaining_pct, reset_at)
    elif not cur_exp and cand_exp:
        return
    elif remaining_pct < cur_pct or (abs(remaining_pct - cur_pct) < 1e-9 and reset_at and (cur_reset is None or reset_at > cur_reset)):
        slots[key] = (remaining_pct, reset_at)


def parse_google_quota_payloads(
    payloads: list[dict[str, Any]],
    *,
    models_payload: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> dict[tuple[str, str], tuple[float, Optional[datetime]]]:
    """Parse ``retrieveUserQuotaSummary`` / ``retrieveUserQuota`` / ``fetchAvailableModels`` JSON."""
    ref_now = now or datetime.now(UTC)
    slots: dict[tuple[str, str], tuple[float, Optional[datetime]]] = {}

    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for group in payload.get("groups") or ():
            if not isinstance(group, dict):
                continue
            gname = str(group.get("displayName") or group.get("name") or group.get("id") or "")
            group_pool: Optional[str] = None
            for bucket in group.get("buckets") or ():
                if not isinstance(bucket, dict) or bucket.get("disabled") is True:
                    continue
                bid = str(bucket.get("bucketId") or bucket.get("modelId") or bucket.get("id") or "")
                raw_win = str(bucket.get("window") or "")
                if group_pool is None:
                    group_pool = _classify_pool(bid, gname)
                pct = _extract_remaining_pct(bucket)
                if pct is None:
                    continue
                target = _classify_pool(bid, gname) or group_pool
                if not target:
                    continue
                reset_at = _parse_reset_dt(bucket)
                win_kind = _classify_window(raw_win, bid, reset_at, ref_now)
                _merge_bucket(slots, target, win_kind, pct, reset_at, ref_now)

        for bucket in payload.get("buckets") or ():
            if not isinstance(bucket, dict) or bucket.get("disabled") is True:
                continue
            bid = str(bucket.get("bucketId") or bucket.get("modelId") or bucket.get("id") or "")
            raw_win = str(bucket.get("window") or "")
            gname = str(bucket.get("displayName") or "")
            pct = _extract_remaining_pct(bucket)
            if pct is None:
                continue
            target = _classify_pool(bid, gname)
            if not target:
                continue
            reset_at = _parse_reset_dt(bucket)
            win_kind = _classify_window(raw_win, bid, reset_at, ref_now)
            _merge_bucket(slots, target, win_kind, pct, reset_at, ref_now)

    if isinstance(models_payload, dict) and isinstance(models_payload.get("models"), dict):
        had_gemini = any(k[0] == "Gemini" for k in slots)
        had_claude = any(k[0] == "Claude/GPT" for k in slots)
        for model_id, entry in models_payload["models"].items():
            if not isinstance(entry, dict) or not isinstance(entry.get("quotaInfo"), dict):
                continue
            info = entry["quotaInfo"]
            reset_at = _parse_reset_dt(info)
            if reset_at is None:
                continue
            pct = _extract_remaining_pct(info, default_zero=True)
            if pct is None:
                continue
            target = _classify_pool(str(model_id), "")
            if not target:
                continue
            if (target == "Gemini" and had_gemini) or (target == "Claude/GPT" and had_claude):
                continue
            win_kind = _classify_window("", str(model_id), reset_at, ref_now)
            _merge_bucket(slots, target, win_kind, pct, reset_at, ref_now)

    return slots


def _resolve_google_access_token(api_key: Optional[str]) -> Optional[str]:
    if api_key and api_key.strip():
        return api_key.strip()
    try:
        from agent.credential_pool import load_pool

        pool = load_pool("google-ai-ultra")
        entry = pool.choose() or next(iter(pool.entries()), None)
        if entry is not None:
            tok = str(getattr(entry, "runtime_api_key", "") or getattr(entry, "access_token", "") or "").strip()
            if tok:
                return tok
    except Exception:
        logger.debug("google-ai-ultra pool lookup failed during usage fetch", exc_info=True)
    return None


def _cloud_post(client: httpx.Client, base: str, method: str, token: str, payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    url = _method_url(base, method)
    resp = client.post(
        url,
        json=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "aither-awsh/1.0",
        },
        timeout=HTTP_TIMEOUT_S,
    )
    if resp.status_code in (404, 501):
        return None
    resp.raise_for_status()
    data = resp.json()
    return data if isinstance(data, dict) else None


def _read_google_accounts_summary() -> tuple[Optional[str], list[str]]:
    """Read active and all signed-in Google account emails from ``$AITHER_HOME/credentials/google_accounts.json``.

    Never reads or returns OAuth tokens or DPoP private keys.
    """
    try:
        from aither_constants import get_aither_home

        store_path = Path(get_aither_home()) / "credentials" / "google_accounts.json"
        if not store_path.is_file():
            return None, []
        data = json.loads(store_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, []
        active_sub = str(data.get("active_sub") or data.get("active_account_sub") or "").strip()
        raw_accounts = data.get("accounts")
        if not isinstance(raw_accounts, dict):
            return None, []
        active_email: Optional[str] = None
        all_emails: list[str] = []
        for sub, rec in raw_accounts.items():
            if not isinstance(rec, dict):
                continue
            email = str(rec.get("email") or "").strip()
            if not email:
                continue
            if str(sub) == active_sub or str(rec.get("sub") or "") == active_sub:
                active_email = email
                all_emails.insert(0, f"{email} (active)")
            else:
                all_emails.append(email)
        return active_email, all_emails
    except Exception:
        logger.debug("Could not read google_accounts.json summary", exc_info=True)
        return None, []


def _fetch_agy_swap_quota_windows(active_email: Optional[str]) -> tuple[Optional[str], list[Any]]:
    """Query ``agy-swap-rs limits --json`` when installed and populated, matching *active_email*."""
    from agent.account_usage import AccountUsageWindow

    exe = shutil.which("agy-swap-rs")
    if not exe:
        cand = Path.home() / ".cargo" / "bin" / "agy-swap-rs"
        exe = str(cand) if cand.is_file() else None
    if not exe:
        return None, []
    try:
        proc = subprocess.run(
            [exe, "limits", "--json"],
            capture_output=True,
            text=True,
            timeout=6.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None, []
        envelope = json.loads(proc.stdout)
        data = envelope.get("data") if isinstance(envelope, dict) else None
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, list) or not accounts:
            return None, []
        target = None
        if active_email:
            low = active_email.strip().lower()
            target = next((a for a in accounts if isinstance(a, dict) and str(a.get("email") or "").strip().lower() == low), None)
        if target is None:
            target = next((a for a in accounts if isinstance(a, dict) and a.get("active")), None) or accounts[0]
        if not isinstance(target, dict):
            return None, []
        quota = target.get("quota")
        if not isinstance(quota, dict):
            return None, []
        plan = str(quota.get("plan_tier") or "").strip() or None
        windows: list[AccountUsageWindow] = []
        for pool_key, label_prefix, scope in (("gemini", "Gemini", "account"), ("claude_gpt", "Claude/GPT", "model")):
            pool_obj = quota.get(pool_key)
            if not isinstance(pool_obj, dict):
                continue
            for win_key, win_label in (("five_hour", "5h"), ("weekly", "weekly")):
                win_obj = pool_obj.get(win_key)
                if not isinstance(win_obj, dict):
                    continue
                rem = win_obj.get("remaining_pct")
                if not isinstance(rem, (int, float)) or isinstance(rem, bool):
                    continue
                reset_unix = win_obj.get("reset_at_unix")
                reset_at = (
                    datetime.fromtimestamp(int(reset_unix), tz=UTC)
                    if isinstance(reset_unix, (int, float)) and int(reset_unix) > 0
                    else None
                )
                windows.append(AccountUsageWindow(
                    label=f"{label_prefix} {win_label}",
                    used_percent=max(0.0, min(100.0, 100.0 - float(rem))),
                    reset_at=reset_at,
                    scope=scope,
                ))
        return plan, windows
    except Exception:
        logger.debug("agy-swap-rs limits --json probe failed", exc_info=True)
        return None, []


def fetch_google_ultra_account_usage(
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    *,
    read_only: bool = False,
) -> Optional[Any]:
    """Fetch Google AI Ultra active account + Cloud Code Assist / ``agy-swap-rs`` quota windows."""
    from agent.account_usage import AccountUsageWindow, _snapshot

    del read_only  # Quota reads never mutate or rotate stored OAuth credentials.
    active_email, all_emails = _read_google_accounts_summary()
    token = _resolve_google_access_token(api_key)

    details: list[str] = []
    if active_email:
        details.append(f"Active account: {active_email}")
    if len(all_emails) > 1:
        details.append(f"Signed-in accounts ({len(all_emails)}): {', '.join(all_emails)}")
    elif all_emails and not active_email:
        details.append(f"Signed-in account: {all_emails[0]}")

    plan_tier: Optional[str] = None
    windows: list[AccountUsageWindow] = []
    fp = _token_fp(token) if token else ""
    source = "google_accounts"

    if token:
        base = _cloud_base_url(base_url)
        now_mono = time.monotonic()
        project_id = ""
        with _project_lock:
            cached = _project_memo.get(fp)
            if cached and (now_mono - cached[2]) < PROJECT_MEMO_TTL_S:
                project_id, plan_tier, _ = cached

        try:
            with httpx.Client() as client:
                if not project_id:
                    info = _cloud_post(client, base, "loadCodeAssist", token, {"metadata": {"ideType": "ANTIGRAVITY"}})
                    if info:
                        project_id = _extract_project(info.get("cloudaicompanionProject"))
                        plan_tier = _extract_plan_tier(info)
                        if project_id:
                            with _project_lock:
                                _project_memo[fp] = (project_id, plan_tier, now_mono)

                if project_id:
                    proj_body = {"project": project_id}
                    payloads: list[dict[str, Any]] = []
                    summary = _cloud_post(client, base, "retrieveUserQuotaSummary", token, proj_body)
                    if summary:
                        payloads.append(summary)

                    slots = parse_google_quota_payloads(payloads)
                    if not any(k[0] == "Gemini" for k in slots):
                        flat = _cloud_post(client, base, "retrieveUserQuota", token, proj_body)
                        if flat:
                            payloads.append(flat)
                            slots = parse_google_quota_payloads(payloads)

                    if not any(k[0] == "Gemini" for k in slots):
                        models_payload = _cloud_post(client, base, "fetchAvailableModels", token, proj_body)
                        if models_payload:
                            slots = parse_google_quota_payloads(payloads, models_payload=models_payload)

                    if slots:
                        source = "cloudcode"
                        order = [
                            ("Gemini", "5h"),
                            ("Gemini", "weekly"),
                            ("Claude/GPT", "5h"),
                            ("Claude/GPT", "weekly"),
                            ("Argon", "5h"),
                            ("Argon", "weekly"),
                        ]
                        ordered_keys = [k for k in order if k in slots] + [k for k in sorted(slots) if k not in order]
                        for pool_name, win_kind in ordered_keys:
                            remaining_pct, reset_at = slots[(pool_name, win_kind)]
                            used_pct = max(0.0, min(100.0, 100.0 - remaining_pct))
                            scope = "account" if pool_name == "Gemini" else "model"
                            windows.append(AccountUsageWindow(
                                label=f"{pool_name} {win_kind}",
                                used_percent=used_pct,
                                reset_at=reset_at,
                                scope=scope,
                            ))
        except httpx.HTTPStatusError as exc:
            # Per-user-quota tokens (generative-language.peruserquota) cannot call Cloud Code Assist;
            # fall through cleanly to agy-swap-rs + google_accounts.json summary.
            if exc.response.status_code not in (401, 403):
                logger.debug("Cloud Code Assist quota call failed: HTTP %s", exc.response.status_code)
        except Exception:
            logger.debug("Cloud Code Assist quota call failed", exc_info=True)

    if not windows:
        agy_plan, agy_windows = _fetch_agy_swap_quota_windows(active_email)
        if agy_windows:
            windows = agy_windows
            plan_tier = plan_tier or agy_plan
            source = "agy-swap-rs"

    if not windows and not details:
        return None

    if not windows and details:
        details.append("Quota meters: run `agy-swap-rs import-current` (or `agy-swap-rs add`) for live 5h/weekly bars")

    return _snapshot(
        "google-ai-ultra",
        source,
        windows,
        details,
        title="Google AI Ultra limits",
        plan=plan_tier or "Google AI Ultra",
        identity=(f"google:{active_email.lower()}" if active_email else (f"fp:{fp}" if fp else None)),
        usage_window=bool(windows),
    )
