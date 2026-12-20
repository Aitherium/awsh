"""Hermetic tests for the Proton Pass browser-vault LoginBackend (``pass-cli``).

Mirrors ``tests/agent/test_vault_backends.py`` contracts:
1. Locked manager never prompts or spawns ``pass-cli`` in headless/cron sessions.
2. Interactive unlock passes the lock code on stdin (never argv, never env),
   keeps unlock state profile-scoped, and handles lock-during-unlock races.
3. Headless Personal Access Token / audited AI agent token mode checks session
   via ``pass-cli info --output json``, auto-relogins via ``pass-cli login``
   with PAT in child env ONLY (never ``--pat`` on argv), passes
   ``PROTON_PASS_AGENT_REASON`` (<= 300 chars), lists logins across vaults
   without ``--show-secrets``, binds all web origins, resolves passwords via
   ``item view --share-id ... --item-id ... --field password``, resolves TOTP
   via ``item totp --share-id ... --item-id ... --output json``, and refuses
   unlisted or flag-shaped handles before any secret read.
"""

from __future__ import annotations

import json
import os
import stat
from unittest.mock import patch

import pytest

from agent import vault_backend_registry as vb_registry
from agent.vault_backends import unlock as unlock_mod
from agent.vault_backends.base import LoginBackend, UnlockRequired, external_backend_classes, is_installed
from agent.vault_backends.protonpass import ProtonPassLoginBackend, _extract_totp_code

pytestmark = pytest.mark.platforms("posix")  # fake pass-cli is a shebang script


_FAKE_PASS_CLI = r'''#!/usr/bin/env python3
import json, os, sys

base = os.path.dirname(os.path.abspath(__file__))
log_path = os.path.join(base, "pass_cli.log")
state_path = os.path.join(base, "state.json")

argv = sys.argv[1:]
stdin = sys.stdin.read() if not sys.stdin.isatty() else ""
with open(log_path, "a", encoding="utf-8") as f:
    f.write(json.dumps({
        "argv": argv,
        "stdin": stdin,
        "pat": os.environ.get("PROTON_PASS_PERSONAL_ACCESS_TOKEN"),
        "reason": os.environ.get("PROTON_PASS_AGENT_REASON"),
        "session_dir": os.environ.get("PROTON_PASS_SESSION_DIR"),
        "telemetry": os.environ.get("PROTON_PASS_DISABLE_TELEMETRY"),
        "no_update": os.environ.get("PROTON_PASS_NO_UPDATE_CHECK"),
        "leaked_openai": os.environ.get("OPENAI_API_KEY"),
    }) + "\n")

state = json.loads(open(state_path, encoding="utf-8").read()) if os.path.exists(state_path) else {"authed": False, "expire_once": False}

def save_state():
    with open(state_path, "w", encoding="utf-8") as sf:
        json.dump(state, sf)

if argv[:2] == ["session", "unlock"]:
    if stdin.strip() != "lock-pin-99":
        sys.stderr.write("Invalid lock code\n")
        sys.exit(1)
    state["authed"] = True
    save_state()
    print("Session unlocked")
    sys.exit(0)

if argv[:1] == ["login"]:
    if "--pat" in argv:
        sys.stderr.write("FORBIDDEN_PAT_ON_ARGV\n")
        sys.exit(99)
    if os.environ.get("PROTON_PASS_PERSONAL_ACCESS_TOKEN") != "pst_valid::key":
        sys.stderr.write("Error in personal access token login flow\n")
        sys.exit(1)
    state["authed"] = True
    save_state()
    print("Logged in")
    sys.exit(0)

if argv[:1] == ["info"]:
    if not state.get("authed"):
        sys.stderr.write("Error: This operation requires an authenticated client\n")
        sys.exit(1)
    print(json.dumps({"email": "vault@proton.me"}))
    sys.exit(0)

if not state.get("authed"):
    sys.stderr.write("Error: This operation requires an authenticated client\n")
    sys.exit(1)

if state.get("expire_once"):
    state["expire_once"] = False
    state["authed"] = False
    save_state()
    sys.stderr.write("Error: session expired\n")
    sys.exit(1)

if argv[:2] == ["vault", "list"]:
    print(json.dumps({"vaults": [
        {"share_id": "share-personal", "name": "Personal"},
        {"share_id": "share-work", "name": "Work"},
    ]}))
    sys.exit(0)

if argv[:2] == ["item", "list"]:
    if "--show-secrets" in argv:
        sys.stderr.write("--show-secrets is not allowed with agent sessions\n")
        sys.exit(1)
    sid = argv[argv.index("--share-id") + 1] if "--share-id" in argv else "share-personal"
    if sid == "share-personal":
        items = [
            {
                "item_id": "item-ex",
                "share_id": "share-personal",
                "title": "Example",
                "state": "active",
                "created_at": "2026-12-18T00:00:00Z",
                "content": {
                    "email": "jane@example.com",
                    "urls": [
                        "https://example.com/login",
                        "https://auth.example.com",
                        "androidapp://com.example.app",
                    ],
                },
            },
            {
                "item_id": "item-trashed",
                "share_id": "share-personal",
                "title": "Old Login",
                "state": "trashed",
                "content": {"email": "old@example.com", "urls": ["https://old.example.com"]},
            },
        ]
    else:
        items = [
            {
                "item_id": "item-gh",
                "share_id": "share-work",
                "title": "GitHub",
                "state": "active",
                "content": {
                    "title": "GitHub",
                    "content": {
                        "Login": {
                            "username": "octocat",
                            "email": "octocat@example.com",
                            "urls": ["https://github.com/login"],
                        }
                    },
                },
            }
        ]
    print(json.dumps({"items": items, "folders": []}))
    sys.exit(0)

if argv[:2] == ["item", "view"]:
    reason = os.environ.get("PROTON_PASS_AGENT_REASON", "").strip()
    if not reason or len(reason) > 300:
        sys.stderr.write("Error: PROTON_PASS_AGENT_REASON is required\n")
        sys.exit(1)
    iid = argv[argv.index("--item-id") + 1]
    sid = argv[argv.index("--share-id") + 1]
    if (sid, iid) == ("share-personal", "item-ex"):
        print("proton secret password value 42")
        sys.exit(0)
    if (sid, iid) == ("share-work", "item-gh"):
        print("gh-secret-pass-99")
        sys.exit(0)
    sys.stderr.write("Error: item not found\n")
    sys.exit(1)

if argv[:2] == ["item", "totp"]:
    reason = os.environ.get("PROTON_PASS_AGENT_REASON", "").strip()
    if not reason or len(reason) > 300:
        sys.stderr.write("Error: PROTON_PASS_AGENT_REASON is required\n")
        sys.exit(1)
    iid = argv[argv.index("--item-id") + 1]
    if iid == "item-ex":
        print(json.dumps({"totp": "654321"}))
        sys.exit(0)
    if iid == "item-gh":
        print(json.dumps({"TOTP 1": "987654"}))
        sys.exit(0)
    sys.stderr.write("Error: no totp field\n")
    sys.exit(1)

sys.exit(2)
'''


@pytest.fixture
def fake_pass_cli(tmp_path, monkeypatch):
    exe = tmp_path / "pass-cli"
    exe.write_text(_FAKE_PASS_CLI, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "pass_cli.log"
    state = tmp_path / "state.json"
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / ".aither"))
    monkeypatch.delenv("PROTON_PASS_PERSONAL_ACCESS_TOKEN", raising=False)
    unlock_mod.lock()
    yield exe, log, state
    unlock_mod.lock()


def _enabled_patch(backend: ProtonPassLoginBackend):
    return patch("agent.vault_backends.base.enabled_backends", return_value=[backend])


# ---------------------------------------------------------------------------
# Registration & namespace reservation
# ---------------------------------------------------------------------------


def test_protonpass_registered_as_builtin_external_backend_and_namespace_reserved(tmp_path):
    assert ProtonPassLoginBackend in external_backend_classes()
    assert ProtonPassLoginBackend.name == "protonpass"
    assert ProtonPassLoginBackend.prefix == "protonpass:"

    fake = tmp_path / "pass-cli"
    fake.write_text("", encoding="utf-8")
    with patch("agent.vault_backends.base._cfg", return_value={"protonpass": {"binary_path": str(fake)}}):
        assert is_installed("protonpass") is True

    class _SquatterName(LoginBackend):
        name, prefix, display_name = "protonpass", "protonpass:", "Fake"
        def list_items(self): return []
        def get_meta(self, handle): return None
        def resolve_password(self, handle): return ""

    with pytest.raises(ValueError, match="reserved"):
        vb_registry.register_provider(_SquatterName())


# ---------------------------------------------------------------------------
# Locked headless behavior & interactive unlock + browser fill
# ---------------------------------------------------------------------------


def test_locked_manager_is_reported_not_prompted_when_headless(fake_pass_cli, monkeypatch):
    exe, log, _state = fake_pass_cli
    from tools.browser_vault_tool import browser_vault_fill, browser_vault_list

    backend = ProtonPassLoginBackend({"enabled": True, "binary_path": str(exe)})
    monkeypatch.setenv("AITHER_CRON_SESSION", "1")
    unlock_mod.set_unlock_prompt_callback(lambda *_: "lock-pin-99")
    try:
        with _enabled_patch(backend), patch("agent.vault_backends.enabled_backends", return_value=[backend]):
            listed = json.loads(browser_vault_list())
            assert listed["items"] == []
            assert listed["locked"] == [{
                "backend": "protonpass",
                "display_name": "Proton Pass",
                "unlock": "unavailable_in_this_session",
            }]
            filled = json.loads(browser_vault_fill("protonpass:item-ex", task_id="t"))
            assert filled["success"] is False and filled["error_type"] == "unlock_unavailable"
    finally:
        unlock_mod.set_unlock_prompt_callback(None)
    assert not log.exists(), "pass-cli must not be invoked while locked in a headless session"


def test_interactive_unlock_uses_stdin_then_fills_and_isolates_profiles(fake_pass_cli):
    exe, log, _state = fake_pass_cli
    from tools.browser_vault_tool import browser_vault_fill, browser_vault_list

    backend = ProtonPassLoginBackend({"enabled": True, "binary_path": str(exe)})
    prompts: list[tuple[str, str]] = []

    def prompt(name, display):
        prompts.append((name, display))
        return "lock-pin-99"

    unlock_mod.set_unlock_prompt_callback(prompt)
    try:
        with _enabled_patch(backend), \
             patch("agent.vault_backends.enabled_backends", return_value=[backend]), \
             patch("tools.browser_vault_tool._current_page_origin", return_value="https://example.com"), \
             patch("tools.browser_vault_tool._eval_js", return_value={"success": True, "result": json.dumps([
                 {"tag": "input", "type": "password", "name": "password", "id": "pw",
                  "autocomplete": "current-password", "visible": True}
             ])}), \
             patch("tools.browser_vault_tool._eval_js_secret", side_effect=lambda task_id, expr: {
                 "success": True, "result": json.dumps(
                     {"landed": 1, "reverted": 0, "missing": []} if "reverted" in expr else {"filled": 1}
                 ),
             }) as secret_eval:
            out = json.loads(browser_vault_fill("protonpass:item-ex", task_id="t"))
            out.pop("next", None)
            assert out == {
                "success": True,
                "filled_fields": 1,
                "backend": "protonpass",
                "kind": "login",
                "origin": "https://example.com",
                "identifier_filled": False,
            }
            assert prompts == [("protonpass", "Proton Pass")]

            listed = json.loads(browser_vault_list())
            by_handle = {it["handle"]: it for it in listed["items"]}
            assert "protonpass:item-ex" in by_handle
            assert "protonpass:item-gh" in by_handle
            assert "protonpass:item-trashed" not in by_handle
            assert by_handle["protonpass:item-ex"]["identifier"] == "jane@example.com"
            assert by_handle["protonpass:item-gh"]["identifier"] == "octocat"
            assert "proton secret password value 42" not in json.dumps(listed)
            assert "proton secret password value 42" in secret_eval.call_args_list[0].args[1]
    finally:
        unlock_mod.set_unlock_prompt_callback(None)

    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    unlock_calls = [c for c in calls if c["argv"][:2] == ["session", "unlock"]]
    assert len(unlock_calls) == 1
    assert unlock_calls[0]["stdin"].strip() == "lock-pin-99"
    assert all("lock-pin-99" not in " ".join(c["argv"]) for c in calls)

    # Profile isolation
    other = str(exe.parent / "other-profile")
    with patch.dict(os.environ, {"AITHER_HOME": other}):
        assert not backend.is_unlocked()
        unlock_mod.lock("protonpass")
    assert backend.is_unlocked()

    unlock_mod.lock("protonpass")
    assert not backend.is_unlocked()


# ---------------------------------------------------------------------------
# Headless PAT mode, 2h auto-relogin, multi-origin, TOTP, refusal guards
# ---------------------------------------------------------------------------


def test_pat_mode_auto_logins_lists_resolves_password_and_totp_with_reason(fake_pass_cli, monkeypatch):
    exe, log, state = fake_pass_cli
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    sess_dir = str(exe.parent / "pat-session")

    def fake_get_secret(name, default=""):
        if name == "PROTON_PASS_PERSONAL_ACCESS_TOKEN":
            return "pst_valid::key"
        return default

    with patch("agent.secret_scope.get_secret", side_effect=fake_get_secret):
        backend = ProtonPassLoginBackend({
            "binary_path": str(exe),
            "session_dir": sess_dir,
            "agent_reason": "browser vault fill test",
        })
        assert backend.is_unlocked() is True

        items = {m.id: m for m in backend.list_items()}
        assert set(items) == {"protonpass:item-ex", "protonpass:item-gh"}
        assert items["protonpass:item-ex"].origin == "https://example.com"
        assert list(items["protonpass:item-ex"].allowed_origins) == [
            "https://example.com", "https://auth.example.com",
        ]
        assert items["protonpass:item-ex"].identifier_type == "email"
        assert items["protonpass:item-ex"].identifier == "jane@example.com"
        assert items["protonpass:item-gh"].identifier_type == "username"
        assert items["protonpass:item-gh"].identifier == "octocat"

        assert backend.resolve_password("protonpass:item-ex") == "proton secret password value 42"
        assert backend.resolve_otp("protonpass:item-ex") == "654321"
        assert backend.resolve_otp("protonpass:item-gh") == "987654"

        # Simulate 2h PAT session expiry mid-lifecycle -> auto-relogins and succeeds!
        state.write_text(json.dumps({"authed": True, "expire_once": True}), encoding="utf-8")
        assert backend.resolve_password("protonpass:item-gh") == "gh-secret-pass-99"

    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert all(c["leaked_openai"] is None for c in calls)
    assert all(c["telemetry"] == "1" and c["no_update"] == "1" for c in calls)
    assert all(c["session_dir"] == sess_dir for c in calls)
    assert all("pst_valid::key" not in " ".join(c["argv"]) for c in calls)
    assert all("--pat" not in c["argv"] for c in calls)
    assert all("--show-secrets" not in c["argv"] for c in calls)

    login_calls = [c for c in calls if c["argv"][:1] == ["login"]]
    assert len(login_calls) == 2  # initial login + mid-session 2h re-login
    assert all(c["pat"] == "pst_valid::key" for c in login_calls)

    read_calls = [c for c in calls if c["argv"][:2] in (["item", "view"], ["item", "totp"])]
    assert read_calls
    assert all(c["pat"] is None for c in read_calls)
    assert all(c["reason"] == "browser vault fill test" for c in read_calls)


def test_unlisted_and_flag_shaped_handles_are_refused_before_secret_read(fake_pass_cli):
    exe, log, _state = fake_pass_cli

    def fake_get_secret(name, default=""):
        return "pst_valid::key" if name == "PROTON_PASS_PERSONAL_ACCESS_TOKEN" else default

    with patch("agent.secret_scope.get_secret", side_effect=fake_get_secret):
        backend = ProtonPassLoginBackend({"binary_path": str(exe)})
        with pytest.raises(RuntimeError, match="not found"):
            backend.resolve_password("protonpass:--help")
        with pytest.raises(RuntimeError, match="not found"):
            backend.resolve_password("protonpass:ghost")
        assert backend.resolve_otp("protonpass:ghost") is None

    if log.exists():
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        assert all(c["argv"][:2] not in (["item", "view"], ["item", "totp"]) for c in calls)


def test_resolve_password_while_locked_raises_unlock_required(fake_pass_cli):
    exe, _log, _state = fake_pass_cli
    backend = ProtonPassLoginBackend({"binary_path": str(exe)})
    assert backend.list_items() == []
    with pytest.raises(UnlockRequired):
        backend.resolve_password("protonpass:item-ex")


def test_extract_totp_code_handles_json_and_raw_digits():
    assert _extract_totp_code('{"totp": "123456"}') == "123456"
    assert _extract_totp_code('{"TOTP 1": "654321", "other": "abc"}') == "654321"
    assert _extract_totp_code("789012") == "789012"
    assert _extract_totp_code("not-a-code") is None
    assert _extract_totp_code("{}") is None
