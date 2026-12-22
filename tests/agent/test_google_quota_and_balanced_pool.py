"""Tests for Google AI Ultra Cloud Code Assist quota polling and balanced pool ranking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow, fetch_account_usage
from agent.account_usage_cache import _identity_id_for, has_account_usage, remember_account_usage
from agent.account_usage_google import _project_memo, parse_google_quota_payloads
from agent.credential_pool import (
    AUTH_TYPE_OAUTH,
    CredentialPool,
    PooledCredential,
    STRATEGY_BALANCED,
    SUPPORTED_POOL_STRATEGIES,
)


def test_parse_google_quota_payloads_5h_and_weekly():
    now = datetime(2026, 12, 21, 16, 0, tzinfo=UTC)
    payload = {
        "groups": [
            {
                "displayName": "Gemini",
                "buckets": [
                    {
                        "bucketId": "gemini-5h",
                        "remainingFraction": 0.72,
                        "resetTime": (now + timedelta(hours=3)).isoformat(),
                    },
                    {
                        "bucketId": "gemini-weekly",
                        "remainingFraction": 0.45,
                        "resetTime": (now + timedelta(days=4)).isoformat(),
                    },
                ],
            },
            {
                "displayName": "Claude/GPT",
                "buckets": [
                    {
                        "bucketId": "3p-5h",
                        "remainingPercent": 88.0,
                        "resetTime": (now + timedelta(hours=2)).isoformat(),
                    }
                ],
            },
        ]
    }
    slots = parse_google_quota_payloads([payload], now=now)
    assert round(slots[("Gemini", "5h")][0], 1) == 72.0
    assert round(slots[("Gemini", "weekly")][0], 1) == 45.0
    assert round(slots[("Claude/GPT", "5h")][0], 1) == 88.0


def test_fetch_google_ultra_account_usage_via_registry():
    assert has_account_usage("google-ai-ultra") is True
    _project_memo.clear()

    now = datetime.now(UTC)
    load_resp = MagicMock(status_code=200)
    load_resp.json.return_value = {
        "cloudaicompanionProject": {"id": "proj-123"},
        "paidTier": {"id": "g1-ultra-tier"},
    }
    quota_resp = MagicMock(status_code=200)
    quota_resp.json.return_value = {
        "buckets": [
            {
                "bucketId": "gemini-5h",
                "remainingFraction": 0.80,
                "resetTime": (now + timedelta(hours=2)).isoformat(),
            },
            {
                "bucketId": "gemini-weekly",
                "remainingFraction": 0.60,
                "resetTime": (now + timedelta(days=3)).isoformat(),
            },
        ]
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.post.side_effect = [load_resp, quota_resp]

    with patch("agent.account_usage_google.httpx.Client", return_value=mock_client):
        snap = fetch_account_usage("google-ai-ultra", api_key="ya29.test-token")

    assert snap is not None
    assert snap.provider == "google-ai-ultra"
    assert snap.plan == "Google AI Ultra"
    assert snap.usage_window is True
    labels = {w.label: round(w.used_percent or 0.0, 1) for w in snap.windows}
    assert labels["Gemini 5h"] == 20.0
    assert labels["Gemini weekly"] == 40.0


def test_balanced_strategy_picks_highest_remaining_quota():
    assert STRATEGY_BALANCED in SUPPORTED_POOL_STRATEGIES

    a1 = PooledCredential(
        provider="google-ai-ultra",
        id="acct1",
        label="low@example.com",
        auth_type=AUTH_TYPE_OAUTH,
        priority=0,
        source="manual",
        access_token="ya29.low-quota-token",
    )
    a2 = PooledCredential(
        provider="google-ai-ultra",
        id="acct2",
        label="high@example.com",
        auth_type=AUTH_TYPE_OAUTH,
        priority=1,
        source="manual",
        access_token="ya29.high-quota-token",
    )

    now = datetime.now(UTC)
    remember_account_usage(
        "google-ai-ultra",
        AccountUsageSnapshot(
            provider="google-ai-ultra",
            source="cloudcode",
            fetched_at=now,
            windows=(AccountUsageWindow(label="Gemini 5h", used_percent=85.0, scope="account"),),
        ),
        identity_id=_identity_id_for("google-ai-ultra", a1),
    )
    remember_account_usage(
        "google-ai-ultra",
        AccountUsageSnapshot(
            provider="google-ai-ultra",
            source="cloudcode",
            fetched_at=now,
            windows=(AccountUsageWindow(label="Gemini 5h", used_percent=10.0, scope="account"),),
        ),
        identity_id=_identity_id_for("google-ai-ultra", a2),
    )

    pool = CredentialPool("google-ai-ultra", [a1, a2])
    pool._strategy = STRATEGY_BALANCED
    picked = pool.choose()
    assert picked is not None
    assert picked.id == "acct2"
