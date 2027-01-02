"""Contract tests for offline Ed25519 entitlement verification and AuthStore v2 (#023)."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from aither_cli.entitlement_verify import (
    AUTH_SCHEMA_VERSION,
    parse_pat_scopes,
    verify_entitlement_envelope,
    write_auth_store_v2,
)


def _sign_envelope(priv: Ed25519PrivateKey, claims: dict) -> str:
    raw = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = priv.sign(raw)
    p = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    s = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{p}.{s}"


def test_ed25519_entitlement_envelope_verifies_and_fails_closed():
    priv = Ed25519PrivateKey.generate()
    other = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
    now = datetime(2027, 1, 2, tzinfo=timezone.utc)

    assert verify_entitlement_envelope("", public_key_hex=pub_hex, now_utc=now).valid is False

    token = _sign_envelope(
        priv,
        {
            "sub": "usr_1",
            "tenant_id": "tnt_acme",
            "tier": "pro",
            "features": ["aither_pass", "cloud_sync"],
            "expires_at": "2028-01-01T00:00:00Z",
        },
    )
    ok = verify_entitlement_envelope(token, public_key_hex=pub_hex, now_utc=now)
    assert ok.valid is True
    assert ok.tier == "pro"
    assert ok.features == ("aither_pass", "cloud_sync")

    # Tampered payload fails closed
    _, sig_part = token.split(".")
    forged_p = base64.urlsafe_b64encode(b'{"tier":"enterprise"}').decode("ascii").rstrip("=")
    bad = verify_entitlement_envelope(f"{forged_p}.{sig_part}", public_key_hex=pub_hex, now_utc=now)
    assert bad.valid is False
    assert bad.reason == "invalid_signature"

    # Wrong key fails closed
    wrong = verify_entitlement_envelope(
        _sign_envelope(other, {"tier": "pro", "expires_at": "2028-01-01T00:00:00Z"}),
        public_key_hex=pub_hex,
        now_utc=now,
    )
    assert wrong.valid is False
    assert wrong.reason == "invalid_signature"

    # Expired fails closed
    exp = verify_entitlement_envelope(
        _sign_envelope(priv, {"tier": "pro", "expires_at": "2026-01-01T00:00:00Z"}),
        public_key_hex=pub_hex,
        now_utc=now,
    )
    assert exp.valid is False
    assert exp.reason == "expired"


def test_auth_store_v2_non_clobbering_merge_and_pat_scope_fail_closed(tmp_path: Path):
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "active_profile": "portal",
                "profiles": {"portal": {"access_token": "tok_portal", "endpoint": "https://idp.aitherium.com"}},
            }
        ),
        encoding="utf-8",
    )

    merged = write_auth_store_v2(
        auth_file,
        profile_name="awsh",
        profile_data={"access_token": "aither_pat_test", "scopes": ["read", "invalid_scope"]},
        entitlement_envelope="env.sig",
        set_active=False,
    )
    assert merged["version"] == AUTH_SCHEMA_VERSION
    assert merged["active_profile"] == "portal"
    assert merged["profiles"]["portal"]["access_token"] == "tok_portal"
    assert merged["profiles"]["awsh"]["scopes"] == ["read"]
    assert merged["entitlement_envelope"] == "env.sig"

    # Empty or unknown scopes fail closed to ("read",)
    assert parse_pat_scopes(None) == ("read",)
    assert parse_pat_scopes(["superadmin"]) == ("read",)
    assert parse_pat_scopes("read write") == ("read", "write")
