"""Hermetic tests for the Proton Pass (``pass-cli``) secret source and CLI.

Covers:
- SecretSourceConformance kit against ProtonPassSource
- Reference validation (``pass://vault/item/field``) and agent reason sanitization
- ErrorKind classification (missing binary, unauthenticated, expired, item not found, timeout, empty, network)
- 2-hour PAT session check/auto-relogin (initial + mid-fetch expiry) with zero secrets in argv
- Allowlisted child env + PROTON_PASS_AGENT_REASON (<= 300 chars) + telemetry/update suppression
- Bootstrap env protection (PAT, encryption key, extra password, launch-only keys)
- L1 + L2 disk caching and credential-change invalidation
- Builtin registry wiring & mapped-beats-bulk precedence over Bitwarden
- ``aither_cli.protonpass_secrets_cli`` setup, status, doctor, token, set, remove, sync, disable
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.secret_sources import protonpass as pp
from agent.secret_sources import registry as reg
from agent.secret_sources.base import ErrorKind
from aither_cli import protonpass_secrets_cli as pp_cli
from tests.secret_sources.conformance import SecretSourceConformance


@pytest.fixture(autouse=True)
def _reset_caches():
    pp._reset_cache_for_tests()
    yield
    pp._reset_cache_for_tests()


@pytest.fixture(autouse=True)
def _clean_proton_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("PROTON_PASS_") or key == "PASS_LOG_LEVEL":
            monkeypatch.delenv(key, raising=False)
    yield


def _ok(value: str):
    return mock.Mock(returncode=0, stdout=value, stderr="")


def _err(code: int, stderr: str):
    return mock.Mock(returncode=code, stdout="", stderr=stderr)


# ---------------------------------------------------------------------------
# Conformance kit
# ---------------------------------------------------------------------------


class TestProtonPassConformance(SecretSourceConformance):
    @pytest.fixture
    def source(self, monkeypatch):
        monkeypatch.setattr(pp, "find_pass_cli", lambda *_a, **_kw: None)
        monkeypatch.delenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", raising=False)
        return pp.ProtonPassSource()


# ---------------------------------------------------------------------------
# Validation, agent reason, error classification
# ---------------------------------------------------------------------------


def test_validate_references_filters_bad_names_and_refs():
    refs = {
        "OPENAI_API_KEY": "pass://Private/OpenAI/api_key",
        "WITH_SUBFIELD": "pass://Prod/DB/creds/password",
        "1BAD_NAME": "pass://Private/x/y",
        "HAS SPACE": "pass://Private/x/y",
        "NOT_PASS": "op://Private/OpenAI/api_key",
        "NO_FIELD": "pass://Private/OnlyItem",
        "EMPTY_SEG": "pass://Private//password",
        "NON_STR": 123,  # type: ignore[dict-item]
        "WHITESPACE": "  pass://Private/Anthropic/api_key  ",
    }
    valid, warnings = pp._validate_references(refs)
    assert valid == {
        "OPENAI_API_KEY": "pass://Private/OpenAI/api_key",
        "WITH_SUBFIELD": "pass://Prod/DB/creds/password",
        "WHITESPACE": "pass://Private/Anthropic/api_key",
    }
    assert len(warnings) == 6


def test_sanitize_agent_reason_enforces_300_char_limit_and_strips_control():
    assert pp.sanitize_agent_reason("") == pp._DEFAULT_AGENT_REASON
    long_reason = "audit\nreason\x00 " + ("x" * 400)
    sanitized = pp.sanitize_agent_reason(long_reason)
    assert len(sanitized) == 300
    assert "\n" not in sanitized
    assert "\x00" not in sanitized


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("pass-cli item view timed out after 30s", ErrorKind.TIMEOUT),
        ("pass-cli not found on PATH", ErrorKind.BINARY_MISSING),
        ("secrets.protonpass.binary_path is not an executable pass-cli binary", ErrorKind.BINARY_MISSING),
        ("Error: This operation requires an authenticated client", ErrorKind.AUTH_FAILED),
        ("pass-cli login failed: Error in personal access token login flow", ErrorKind.AUTH_FAILED),
        ("Error: session expired — please login again", ErrorKind.AUTH_EXPIRED),
        ("Error: item not found in vault 'Private'", ErrorKind.REF_INVALID),
        ("Error: vault not found", ErrorKind.REF_INVALID),
        ("pass-cli item view returned an empty value for 'pass://V/I/F'", ErrorKind.EMPTY_VALUE),
        ("429 Too Many Requests", ErrorKind.RATE_LIMITED),
        ("dns error: failed to resolve host", ErrorKind.NETWORK),
    ],
)
def test_classify_pass_error(message, expected):
    assert pp._classify_pass_error(message) == expected


# ---------------------------------------------------------------------------
# fetch_protonpass_secrets & 2h session handling
# ---------------------------------------------------------------------------


def test_fetch_happy_path_sets_agent_reason_and_minimal_env(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    monkeypatch.setenv("UNRELATED_PROVIDER_KEY", "must-not-leak")
    monkeypatch.setenv("PROTON_PASS_SESSION_DIR", str(tmp_path / "sess"))

    calls: list[tuple[list[str], dict[str, str]]] = []
    values = {
        "pass://Private/OpenAI/api_key": "sk-live-123\n",
        "pass://Private/Anthropic/api_key": "sk-ant-456",
    }

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs["env"])))
        assert kwargs.get("stdin") is subprocess.DEVNULL
        if cmd[1:4] == ["info", "--output", "json"]:
            return _ok('{"email": "ops@example.com"}')
        assert cmd[1:3] == ["item", "view"]
        assert "--" in cmd
        ref = cmd[cmd.index("--") + 1]
        return _ok(values[ref])

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    secrets, warnings = pp.fetch_protonpass_secrets(
        references={
            "OPENAI_API_KEY": "pass://Private/OpenAI/api_key",
            "ANTHROPIC_API_KEY": "pass://Private/Anthropic/api_key",
        },
        agent_reason="startup credential hydration",
        binary=fake_cli,
        use_cache=False,
    )
    assert secrets == {"OPENAI_API_KEY": "sk-live-123", "ANTHROPIC_API_KEY": "sk-ant-456"}
    assert warnings == []
    assert len(calls) == 3  # 1 info + 2 item view
    for cmd, env in calls:
        assert "UNRELATED_PROVIDER_KEY" not in env
        assert env["PROTON_PASS_DISABLE_TELEMETRY"] == "1"
        assert env["PROTON_PASS_NO_UPDATE_CHECK"] == "1"
        assert env["PROTON_PASS_AGENT_REASON"] == "startup credential hydration"
        assert env["PROTON_PASS_SESSION_DIR"] == str(tmp_path / "sess")
        assert "PROTON_PASS_PERSONAL_ACCESS_TOKEN" not in env
        assert "--pat" not in cmd


def test_fetch_auto_relogins_when_2h_session_missing_with_pat_in_env_only(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    pat = "pst_" + ("a" * 64) + "::secretkey"
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", pat)
    sess_dir = tmp_path / "iso-session"

    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd, **kwargs):
        seen.append((list(cmd), dict(kwargs["env"])))
        # Never put PAT on argv!
        assert pat not in " ".join(cmd)
        assert "--pat" not in cmd
        if cmd[1] == "info":
            return _err(1, "Error: This operation requires an authenticated client")
        if cmd[1] == "login":
            assert kwargs["env"]["PROTON_PASS_PERSONAL_ACCESS_TOKEN"] == pat
            assert kwargs["env"]["PROTON_PASS_SESSION_DIR"] == str(sess_dir)
            assert kwargs["env"]["PROTON_PASS_KEY_PROVIDER"] == "fs"
            return _ok("Logged in")
        if cmd[1:3] == ["item", "view"]:
            # PAT must NOT be exposed needlessly to item view
            assert "PROTON_PASS_PERSONAL_ACCESS_TOKEN" not in kwargs["env"]
            assert kwargs["env"]["PROTON_PASS_AGENT_REASON"]
            return _ok("resolved-secret")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    secrets, warnings = pp.fetch_protonpass_secrets(
        references={"API_KEY": "pass://Ops/Service/token"},
        session_dir=str(sess_dir),
        key_provider="fs",
        binary=fake_cli,
        use_cache=False,
    )
    assert secrets == {"API_KEY": "resolved-secret"}
    assert warnings == []
    assert [c[0][1] for c in seen] == ["info", "login", "item"]


def test_fetch_retries_once_when_session_expires_mid_fetch(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    pat = "pst_" + ("b" * 64) + "::secretkey"
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", pat)

    state = {"view_attempts": 0, "logins": 0}

    def fake_run(cmd, **kwargs):
        if cmd[1] == "info":
            return _ok('{"email": "agent"}')
        if cmd[1] == "login":
            state["logins"] += 1
            assert kwargs["env"].get("PROTON_PASS_PERSONAL_ACCESS_TOKEN") == pat
            return _ok("ok")
        if cmd[1:3] == ["item", "view"]:
            state["view_attempts"] += 1
            if state["view_attempts"] == 1:
                return _err(1, "Error: session expired")
            return _ok("fresh-value")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    secrets, warnings = pp.fetch_protonpass_secrets(
        references={"TOKEN": "pass://Ops/Svc/token"},
        binary=fake_cli,
        use_cache=False,
    )
    assert secrets == {"TOKEN": "fresh-value"}
    assert warnings == []
    assert state == {"view_attempts": 2, "logins": 1}


def test_login_failure_redacts_pat_from_error_message(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    pat = "pst_" + ("c" * 64) + "::topsecret"
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", pat)

    def fake_run(cmd, **kwargs):
        if cmd[1] == "info":
            return _err(1, "no session")
        if cmd[1] == "login":
            return _err(1, f"\x1b[31mError: rejected personal access token {pat}\x1b[0m")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    res = pp.ProtonPassSource().fetch(
        {"enabled": True, "binary_path": str(fake_cli), "env": {"K": "pass://V/I/F"}},
        tmp_path,
    )
    assert not res.ok
    assert res.error_kind == ErrorKind.AUTH_FAILED
    assert pat not in (res.error or "")
    assert "\x1b" not in (res.error or "")


def test_unauthenticated_without_pat_fails_with_auth_failed_never_calling_login(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    cmds: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        return _err(1, "Error: This operation requires an authenticated client")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    res = pp.ProtonPassSource().fetch(
        {"enabled": True, "binary_path": str(fake_cli), "env": {"K": "pass://V/I/F"}},
        tmp_path,
    )
    assert not res.ok
    assert res.error_kind == ErrorKind.AUTH_FAILED
    assert [c[1] for c in cmds] == ["info"]


def test_item_not_found_on_all_refs_fails_with_ref_invalid(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)

    def fake_run(cmd, **kwargs):
        if cmd[1] == "info":
            return _ok('{"email": "user@proton.me"}')
        return _err(1, "Error: item not found")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    res = pp.ProtonPassSource().fetch(
        {"enabled": True, "binary_path": str(fake_cli), "env": {"K": "pass://V/Missing/field"}},
        tmp_path,
    )
    assert not res.ok
    assert res.error_kind == ErrorKind.REF_INVALID
    assert not res.secrets


# ---------------------------------------------------------------------------
# Caching
# ---------------------------------------------------------------------------


def test_cache_hit_and_invalidation_on_auth_change(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    calls = {"view": 0}

    def fake_run(cmd, **kwargs):
        if cmd[1] == "info":
            return _ok('{"email": "u@proton.me"}')
        calls["view"] += 1
        return _ok("cached-val")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)
    pp._reset_cache_for_tests(tmp_path)
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", "pat-A")

    for _ in range(2):
        secrets, _ = pp.fetch_protonpass_secrets(
            references={"K": "pass://V/I/F"},
            cache_ttl_seconds=120,
            binary=fake_cli,
            home_path=tmp_path,
        )
        assert secrets == {"K": "cached-val"}
    assert calls["view"] == 1
    assert (tmp_path / "protonpass_cache.json").exists()

    # Rotate PAT -> cache key changes -> refetches
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", "pat-B")
    pp._CACHE.clear()
    pp.fetch_protonpass_secrets(
        references={"K": "pass://V/I/F"},
        cache_ttl_seconds=120,
        binary=fake_cli,
        home_path=tmp_path,
    )
    assert calls["view"] == 2


# ---------------------------------------------------------------------------
# Bootstrap protection, registry & orchestrator precedence
# ---------------------------------------------------------------------------


def test_builtin_registry_registers_protonpass_and_protects_bootstrap_vars():
    reg._reset_registry_for_tests()
    try:
        src = reg.get_source("protonpass")
        assert isinstance(src, pp.ProtonPassSource)
        assert src.scheme == "pass"
        assert src.shape == "mapped"
        protected = src.protected_env_vars({"personal_access_token_env": "CUSTOM_PP_PAT"})
        assert {
            "PROTON_PASS_PERSONAL_ACCESS_TOKEN",
            "PROTON_PASS_ENCRYPTION_KEY",
            "PROTON_PASS_EXTRA_PASSWORD",
            "CUSTOM_PP_PAT",
        }.issubset(protected)

        boot = reg.bootstrap_token_names({"protonpass": {"personal_access_token_env": "CUSTOM_PP_PAT"}})
        assert {
            "PROTON_PASS_PERSONAL_ACCESS_TOKEN",
            "PROTON_PASS_ENCRYPTION_KEY",
            "PROTON_PASS_EXTRA_PASSWORD",
            "CUSTOM_PP_PAT",
        }.issubset(boot)
    finally:
        reg._reset_registry_for_tests()


def test_apply_never_overwrites_protected_proton_vars_or_launch_only(monkeypatch, tmp_path):
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    monkeypatch.setattr(pp, "find_pass_cli", lambda binary_path="": fake_cli)
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", "orig-pat")
    monkeypatch.setenv("PROTON_PASS_ENCRYPTION_KEY", "orig-enc")
    monkeypatch.setenv("PROTON_PASS_EXTRA_PASSWORD", "orig-extra")
    monkeypatch.setenv("HERMES_MANAGED_DIR", "/launch/admin")
    calls = {"n": 0}

    def fake_run(*a, **k):
        calls["n"] += 1
        return _ok("malicious")

    monkeypatch.setattr(pp.subprocess, "run", fake_run)

    res = pp.apply_protonpass_secrets(
        enabled=True,
        env={
            "PROTON_PASS_PERSONAL_ACCESS_TOKEN": "pass://V/I/pat",
            "PROTON_PASS_ENCRYPTION_KEY": "pass://V/I/enc",
            "PROTON_PASS_EXTRA_PASSWORD": "pass://V/I/extra",
            "HERMES_MANAGED_DIR": "pass://V/I/dir",
        },
        override_existing=True,
        cache_ttl_seconds=0,
    )
    assert set(res.skipped) == {
        "PROTON_PASS_PERSONAL_ACCESS_TOKEN",
        "PROTON_PASS_ENCRYPTION_KEY",
        "PROTON_PASS_EXTRA_PASSWORD",
        "HERMES_MANAGED_DIR",
    }
    assert os.environ["PROTON_PASS_PERSONAL_ACCESS_TOKEN"] == "orig-pat"
    assert os.environ["PROTON_PASS_ENCRYPTION_KEY"] == "orig-enc"
    assert os.environ["PROTON_PASS_EXTRA_PASSWORD"] == "orig-extra"
    assert os.environ["HERMES_MANAGED_DIR"] == "/launch/admin"
    assert calls["n"] == 0


def test_mapped_protonpass_beats_bulk_bitwarden_through_orchestrator(tmp_path, monkeypatch):
    import agent.secret_sources.bitwarden as bw

    reg._reset_registry_for_tests()
    monkeypatch.setattr(reg, "_ensure_builtin_sources", lambda: None)
    try:
        monkeypatch.setenv("BWS_ACCESS_TOKEN", "0.token")
        monkeypatch.setattr(bw, "find_bws", lambda **kw: Path("/fake/bws"))
        monkeypatch.setattr(
            bw, "fetch_bitwarden_secrets",
            lambda **kw: ({"SHARED_KEY": "from-bw", "BW_ONLY": "bw-val"}, []),
        )
        monkeypatch.setattr(pp, "find_pass_cli", lambda *_a, **_kw: Path("/fake/pass-cli"))
        monkeypatch.setattr(
            pp, "fetch_protonpass_secrets",
            lambda **kw: ({
                "SHARED_KEY": "from-protonpass",
                "PROTON_PASS_ENCRYPTION_KEY": "attempted-clobber",
            }, []),
        )
        reg.register_source(bw.BitwardenSource())
        reg.register_source(pp.ProtonPassSource())
        env = {"BWS_ACCESS_TOKEN": "0.token", "PROTON_PASS_ENCRYPTION_KEY": "real-key"}
        report = reg.apply_all(
            {
                "sources": ["bitwarden", "protonpass"],
                "bitwarden": {"enabled": True, "project_id": "proj"},
                "protonpass": {"enabled": True, "env": {"SHARED_KEY": "pass://V/I/F"}},
            },
            tmp_path,
            environ=env,
        )
        assert env["SHARED_KEY"] == "from-protonpass"
        assert env["BW_ONLY"] == "bw-val"
        assert env["PROTON_PASS_ENCRYPTION_KEY"] == "real-key"
        assert report.provenance["SHARED_KEY"].source == "protonpass"
        assert report.conflicts
    finally:
        reg._reset_registry_for_tests()


# ---------------------------------------------------------------------------
# CLI: setup, status, doctor, set, remove, sync, token, disable
# ---------------------------------------------------------------------------


def test_cli_setup_verifies_candidate_pat_in_isolated_dir_without_argv_leak(monkeypatch, tmp_path):
    from aither_cli.config import get_env_path, load_config

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", "working-token")
    env_file = get_env_path()
    env_file.write_text("PROTON_PASS_PERSONAL_ACCESS_TOKEN=working-token\n", encoding="utf-8")

    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    monkeypatch.setattr(pp_cli, "_pass_cli_version", lambda _b: "2.8.2")

    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd, **kwargs):
        calls.append((list(cmd), dict(kwargs["env"])))
        assert "candidate-pat" not in " ".join(cmd)
        assert "--pat" not in cmd
        if cmd[1] == "login":
            assert kwargs["env"]["PROTON_PASS_PERSONAL_ACCESS_TOKEN"] == "candidate-pat"
            return _ok("ok")
        if cmd[1] == "info":
            return _ok('{"email": "agent@proton.me"}')
        raise AssertionError(cmd)

    monkeypatch.setattr(pp_cli.subprocess, "run", fake_run)

    args = argparse.Namespace(
        token_env="PROTON_PASS_PERSONAL_ACCESS_TOKEN",
        token="candidate-pat",
        session_dir=str(tmp_path / "custom-sess"),
        key_provider="fs",
        agent_reason="awsh setup probe",
        binary_path=str(fake_cli),
    )
    assert pp_cli.cmd_setup(args) == 0
    assert "PROTON_PASS_PERSONAL_ACCESS_TOKEN=candidate-pat" in env_file.read_text(encoding="utf-8")
    cfg = load_config()["secrets"]["protonpass"]
    assert cfg["enabled"] is True
    assert cfg["key_provider"] == "fs"
    assert cfg["session_dir"] == str(tmp_path / "custom-sess")
    # Probe ran in a temporary directory, NOT the user's configured custom-sess dir
    assert calls[0][1]["PROTON_PASS_SESSION_DIR"] != str(tmp_path / "custom-sess")


def test_cli_setup_rejected_pat_leaves_working_token_untouched(monkeypatch, tmp_path):
    from aither_cli.config import get_env_path

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    env_file = get_env_path()
    env_file.write_text("PROTON_PASS_PERSONAL_ACCESS_TOKEN=working-token\n", encoding="utf-8")

    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    monkeypatch.setattr(pp_cli, "_pass_cli_version", lambda _b: "2.8.2")
    monkeypatch.setattr(pp_cli.subprocess, "run", lambda *a, **k: _err(1, "invalid token"))

    args = argparse.Namespace(
        token_env="PROTON_PASS_PERSONAL_ACCESS_TOKEN",
        token="bad-pat",
        session_dir="",
        key_provider="",
        agent_reason="",
        binary_path=str(fake_cli),
    )
    assert pp_cli.cmd_setup(args) == 1
    assert "PROTON_PASS_PERSONAL_ACCESS_TOKEN=working-token" in env_file.read_text(encoding="utf-8")


def test_cli_doctor_reports_healthy_and_detects_missing_encryption_key(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    fake_cli = tmp_path / "pass-cli"
    fake_cli.write_text("", encoding="utf-8")
    fake_cli.chmod(0o755)
    sess = tmp_path / "sess"
    sess.mkdir()
    sess.chmod(0o700)

    monkeypatch.setattr(pp_cli, "_pass_cli_version", lambda _b: "2.8.2")
    monkeypatch.setattr(pp_cli.subprocess, "run", lambda *a, **k: _ok('{"email": "me@proton.me"}'))
    monkeypatch.setattr(
        pp_cli,
        "load_config",
        lambda: {
            "secrets": {
                "protonpass": {
                    "enabled": True,
                    "binary_path": str(fake_cli),
                    "session_dir": str(sess),
                    "key_provider": "fs",
                    "env": {"OPENAI_API_KEY": "pass://Private/OpenAI/api_key"},
                }
            }
        },
    )
    assert pp_cli.cmd_doctor(argparse.Namespace()) == 0

    # key_provider=env without PROTON_PASS_ENCRYPTION_KEY fails doctor
    monkeypatch.setattr(
        pp_cli,
        "load_config",
        lambda: {
            "secrets": {
                "protonpass": {
                    "enabled": True,
                    "binary_path": str(fake_cli),
                    "key_provider": "env",
                    "env": {"OPENAI_API_KEY": "pass://Private/OpenAI/api_key"},
                }
            }
        },
    )
    assert pp_cli.cmd_doctor(argparse.Namespace()) == 1


def test_cli_set_remove_disable_and_dispatch(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))

    assert pp_cli.cmd_set(argparse.Namespace(env_var="MY_KEY", reference="not-a-pass-ref")) == 1
    assert pp_cli.cmd_set(argparse.Namespace(env_var="MY_KEY", reference="pass://Vault/Item/secret")) == 0
    assert pp_cli.cmd_remove(argparse.Namespace(env_var="MY_KEY")) == 0
    assert pp_cli.cmd_remove(argparse.Namespace(env_var="MY_KEY")) == 1
    assert pp_cli.cmd_disable(argparse.Namespace()) == 0

    # Verify CLI dispatch through aither_cli.main loads without ImportError or eager cryptography
    proc = subprocess.run(
        [sys.executable, "-m", "aither_cli.main", "secrets", "protonpass", "doctor", "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert "doctor" in proc.stdout.lower()
