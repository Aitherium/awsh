"""Tests for M2 Feature #4: google-ai-ultra auth/fallback, Aitherium RFC 8628 login/sync, and exit codes."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading
import time
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest


class _MockAitheriumServer:
    """Local HTTP server mocking AitherIdentity RFC 8628 + /api/settings/preferences."""

    def __init__(self, *, token_mode: str = "ok") -> None:
        self.token_mode = token_mode
        self.user_agents: list[str] = []
        self.polls = 0
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_POST(self):
                outer.user_agents.append(self.headers.get("User-Agent", ""))
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                if self.path == "/auth/device/code":
                    raw = json.dumps({
                        "device_code": "dc-123",
                        "user_code": "ABCD-1234",
                        "verification_uri": f"{outer.base_url}/auth/device",
                        "verification_uri_complete": f"{outer.base_url}/auth/device?code=ABCD-1234",
                        "interval": 0.02,
                        "expires_in": 10,
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path == "/auth/device/token":
                    outer.polls += 1
                    if outer.token_mode == "expired":
                        raw = json.dumps({"detail": "expired_token"}).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    if outer.token_mode == "denied":
                        raw = json.dumps({"detail": "access_denied"}).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    if outer.polls == 1:
                        raw = json.dumps({"detail": "authorization_pending"}).encode("utf-8")
                        self.send_response(400)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(raw)))
                        self.end_headers()
                        self.wfile.write(raw)
                        return
                    raw = json.dumps({
                        "access_token": "tok_aither_live_789",
                        "token_type": "Bearer",
                        "expires_at": "2099-01-01T00:00:00Z",
                        "scopes": ["whoami", "chat", "packs:read"],
                        "account_tier": "pro",
                        "account_tier_label": "Pro",
                        "user": {
                            "id": "u-1",
                            "username": "devuser",
                            "email": "dev@aitherium.com",
                            "tenant_id": "t-acme",
                            "tenant_slug": "acme",
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self.send_response(404)
                self.end_headers()

            def do_GET(self):
                outer.user_agents.append(self.headers.get("User-Agent", ""))
                if self.path == "/api/settings/preferences":
                    assert self.headers.get("Authorization") == "Bearer tok_aither_live_789"
                    raw = json.dumps({
                        "preferences": {
                            "adk": {
                                "llm": {"provider": "aitherium", "model": "aitherzeal-35b"},
                                "packs": ["core-tools"],
                            },
                            "awsh": {
                                "model": "aitherzeal-35b",
                                "skills": {"index_mode": "lazy"},
                            },
                        }
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def test_google_ai_ultra_auto_provisions_plugin_and_dispatches(tmp_path, monkeypatch):
    from aither_cli import auth_commands
    import aither_cli.main as main_mod

    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    events: list[str] = []

    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: events.append("ensure") or True)
    monkeypatch.setattr("aither_cli.auth_plugin_providers.sync_plugin_provider_registry", lambda: events.append("sync") or 1)

    def fake_dispatch(action, args, provider):
        events.append(f"dispatch:{action}:{provider}")
        # First pass (before plugin install) returns False; second pass returns True.
        return "ensure" in events

    monkeypatch.setattr(auth_commands, "dispatch_plugin_auth", fake_dispatch)
    auth_commands.auth_add_command(SimpleNamespace(provider="google-ai-ultra"))
    assert "ensure" in events
    assert events.index("ensure") < events.index("sync", events.index("ensure"))
    assert [e for e in events if e != "sync"] == [
        "dispatch:add:google-ai-ultra",
        "ensure",
        "dispatch:add:google-ai-ultra",
    ]


def test_google_ai_ultra_falls_back_to_adk_google_ai_plan_and_mirrors_pool(tmp_path, monkeypatch, capsys):
    from agent.credential_pool import load_pool
    from aither_cli import auth_commands
    import aither_cli.main as main_mod

    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: False)
    monkeypatch.setattr(auth_commands, "dispatch_plugin_auth", lambda *_a, **_k: False)

    fake_adk = ModuleType("adk")
    fake_llm = ModuleType("adk.llm")
    fake_gap = ModuleType("adk.llm.google_ai_plan_auth")

    async def fake_login_google_ai_plan(**kwargs):
        assert kwargs["no_browser"] is True
        return SimpleNamespace(
            access_token="gap-access-tok",
            refresh_token="gap-refresh-tok",
            expires_at=time.time() + 3600,
            email="ultra@example.com",
        )

    fake_gap.login_google_ai_plan = fake_login_google_ai_plan
    monkeypatch.setitem(sys.modules, "adk", fake_adk)
    monkeypatch.setitem(sys.modules, "adk.llm", fake_llm)
    monkeypatch.setitem(sys.modules, "adk.llm.google_ai_plan_auth", fake_gap)

    auth_commands.auth_add_command(SimpleNamespace(provider="google-ai-plan", no_browser=True, timeout=5.0))
    out = capsys.readouterr().out
    assert "Added google-ai-ultra OAuth credential" in out
    entries = load_pool("google-ai-ultra").entries()
    assert len(entries) == 1
    assert entries[0].access_token == "gap-access-tok"
    assert entries[0].refresh_token == "gap-refresh-tok"
    assert entries[0].label == "ultra@example.com"


def test_google_ai_ultra_fails_nonzero_with_awsh_guidance_when_unavailable(tmp_path, monkeypatch):
    from aither_cli import auth_commands
    import aither_cli.main as main_mod

    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: False)
    monkeypatch.setattr(auth_commands, "dispatch_plugin_auth", lambda *_a, **_k: False)
    monkeypatch.setitem(sys.modules, "adk.llm.google_ai_plan_auth", None)

    with pytest.raises(SystemExit) as excinfo:
        auth_commands.auth_add_command(SimpleNamespace(provider="google-ai-ultra", no_browser=True))
    msg = str(excinfo.value)
    assert excinfo.value.code != 0
    assert "awsh plugins install google" in msg
    assert "hermes" not in msg.lower()


def test_pkce_plugin_no_browser_piped_stdin_fallback_and_awsh_branding(tmp_path, monkeypatch, capsys):
    from aither_cli import auth_oauth_pkce_plugin as pkce
    from tests.aither_cli.test_auth_oauth_pkce_plugin import FakeIdP

    monkeypatch.setenv("AITHER_HOME", str(tmp_path / "aither"))
    monkeypatch.setattr("aither_cli.auth_device_flow._can_open_graphical_browser", lambda: False)
    monkeypatch.setattr(pkce, "_stdin_supports_poll", lambda: False)

    idp = FakeIdP().start()
    try:
        import httpx

        orig_print = print
        pipe_lines: list[str] = []
        ready = threading.Event()

        def intercept_print(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            if f"{idp.base}/authorize?" in text:
                for line in text.splitlines():
                    stripped = line.strip()
                    if stripped.startswith(f"{idp.base}/authorize?"):
                        resp = httpx.get(stripped, follow_redirects=False, timeout=5.0)
                        pipe_lines.append(resp.headers["location"] + "\n")
                        ready.set()
            return orig_print(*args, **kwargs)

        monkeypatch.setattr("builtins.print", intercept_print)

        class _WaitingPipe:
            closed = False

            def isatty(self):
                return False

            def readline(self):
                assert ready.wait(timeout=5.0)
                return pipe_lines.pop(0) if pipe_lines else ""

        monkeypatch.setattr(sys, "stdin", _WaitingPipe())
        cfg = pkce.OAuthPKCEConfig(
            client_id="piped-cid",
            authorize_url=f"{idp.base}/authorize",
            token_url=f"{idp.base}/token",
            scopes=("openid",),
            redirect_path="/oauth2callback",
            timeout_seconds=5.0,
            allow_manual_callback_paste=True,
        )
        tokens = pkce.login("google-ai-ultra", cfg, open_browser=False)
        assert tokens["access_token"].startswith("at-")
        out = capsys.readouterr().out
        assert "authorize awsh" in out.lower()
        assert "hermes" not in out.lower()
    finally:
        idp.stop()


def test_awsh_login_and_auth_add_aitherium_persist_unified_files_and_sync(tmp_path, monkeypatch, capsys):
    import aither_yaml as yaml
    from aither_cli import auth as auth_mod
    from aither_cli import auth_commands

    user_home = tmp_path / "user"
    tui_home = tmp_path / "tui"
    (user_home / ".aither").mkdir(parents=True)
    tui_home.mkdir()
    # Pre-seed a local inference_url that must NOT be clobbered by login.
    (user_home / ".aither" / "config.json").write_text(
        json.dumps({"inference_url": "http://127.0.0.1:8200/v1"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))

    with _MockAitheriumServer(token_mode="ok") as srv:
        rc = auth_mod.login_command(SimpleNamespace(
            provider=None,
            portal_url=srv.base_url,
            inference_url=None,
            client_id="awsh",
            scope=None,
            no_browser=True,
            timeout=5.0,
            ca_bundle=None,
            insecure=False,
            no_sync=False,
        ))
        assert rc == 0
        assert all("Python-urllib" not in ua for ua in srv.user_agents)

    auth_json_path = user_home / ".aither" / "auth.json"
    bearer_path = user_home / ".aither" / "session-bearer"
    cfg_json_path = user_home / ".aither" / "config.json"
    shell_yaml_path = user_home / ".aither" / "shell.yaml"
    tui_cfg_path = tui_home / "config.yaml"

    assert stat.S_IMODE(auth_json_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(bearer_path.stat().st_mode) == 0o600
    assert bearer_path.read_text(encoding="utf-8").strip() == "tok_aither_live_789"

    auth_data = json.loads(auth_json_path.read_text(encoding="utf-8"))
    assert auth_data["version"] == 1
    prof = auth_data["profiles"][auth_data["active_profile"]]
    assert prof["access_token"] == "tok_aither_live_789"
    assert prof["tenant_slug"] == "acme"

    cfg_data = json.loads(cfg_json_path.read_text(encoding="utf-8"))
    assert cfg_data["inference_url"] == "http://127.0.0.1:8200/v1"  # local preserved
    assert cfg_data["gateway_inference_url"] == f"{srv.base_url}/v1"
    assert cfg_data["api_key"] == "tok_aither_live_789"

    shell_text = shell_yaml_path.read_text(encoding="utf-8")
    assert f"api_url: {srv.base_url}" in shell_text

    tui_cfg = yaml.safe_load(tui_cfg_path.read_text(encoding="utf-8"))
    assert tui_cfg["model"]["default"] == "aitherzeal-35b"
    assert tui_cfg["skills"]["index_mode"] == "lazy"
    assert tui_cfg["plugins"]["aitheros"]["enabled"] is True

    # Now test `awsh auth add aitherium` against a fresh server too.
    with _MockAitheriumServer(token_mode="ok") as srv2:
        auth_commands.auth_add_command(SimpleNamespace(
            provider="aitherium",
            portal_url=srv2.base_url,
            inference_url=None,
            client_id=None,
            scope=None,
            no_browser=True,
            timeout=5.0,
            ca_bundle=None,
            insecure=False,
            no_sync=True,
        ))
        assert "Signed in to Aitherium" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["expired", "denied"])
def test_awsh_login_failure_exits_nonzero(tmp_path, monkeypatch, mode):
    from aither_cli import auth as auth_mod

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / "tui"))

    with _MockAitheriumServer(token_mode=mode) as srv:
        with pytest.raises(SystemExit) as excinfo:
            auth_mod.login_command(SimpleNamespace(
                provider=None, portal_url=srv.base_url, inference_url=None, client_id=None,
                scope=None, no_browser=True, timeout=2.0, ca_bundle=None, insecure=False, no_sync=True,
            ))
        assert excinfo.value.code == 1


def test_cli_exit_codes_for_auth_and_login_failures(tmp_path):
    root = Path(__file__).resolve().parents[2]
    home = tmp_path / "tui"
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HERMES_", "AITHER"))
    }
    env.update(HOME=str(tmp_path), AITHER_HOME=str(home), AITHER_TUI_HOME=str(home), PYTHONPATH=str(root))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]

    for argv in (
        ["auth", "add", "nonexistent-provider-xyz"],
        ["auth", "nonexistent-action"],
        ["auth", "add"],
        ["login", "--bad-flag"],
        ["login", "--portal-url", f"http://127.0.0.1:{dead_port}", "--timeout", "1", "--no-browser"],
    ):
        proc = subprocess.run(
            [sys.executable, "-m", "aither_cli.main", *argv],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert proc.returncode != 0, f"{argv!r} unexpectedly exited 0: out={proc.stdout!r} err={proc.stderr!r}"
        assert "hermes plugins install" not in (proc.stdout + proc.stderr)


def test_forward_command_propagates_nonzero_int_and_slash_login_checks_adk_rc(monkeypatch):
    import aither_cli.main as main_mod
    from aither_cli import cli_commands_mixin as mix_mod

    monkeypatch.setattr(sys, "argv", ["awsh", "auth", "status"])
    monkeypatch.setattr(main_mod, "_prepare_agent_startup", lambda _args: None)
    monkeypatch.setattr("aither_cli.auth_commands.auth_command", lambda _args: 7)
    with pytest.raises(SystemExit) as excinfo:
        main_mod.main()
    assert excinfo.value.code == 7

    printed: list[str] = []
    cli = SimpleNamespace()
    cli._handle_login_command = mix_mod.CLICommandsMixin._handle_login_command.__get__(cli)
    monkeypatch.setattr(mix_mod, "_cp", lambda *lines: printed.extend(lines))
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/adk" if name == "adk" else None)
    monkeypatch.setattr("subprocess.run", lambda *_a, **_k: SimpleNamespace(returncode=2))

    cli._handle_login_command("/login aitherium")
    assert any("exited with code 2" in line for line in printed), printed


def test_ensure_google_provider_plugin_kills_pg_and_skips_retry_on_timeout(monkeypatch):
    import subprocess as sp
    import aither_cli.main as main_mod

    monkeypatch.delenv("AWSH_SKIP_PLUGIN_INSTALL", raising=False)
    spawned: list[tuple[list[str], dict]] = []
    killed_pgs: list[tuple[int, int]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.wait_calls = 0

        def wait(self, timeout=None):
            self.wait_calls += 1
            if self.wait_calls == 1:
                raise sp.TimeoutExpired(cmd="plugins install", timeout=timeout or 1.0)
            return -9

        def kill(self):
            return None

    def fake_popen(cmd, **kwargs):
        spawned.append((cmd, kwargs))
        return _FakeProc(pid=43210)

    monkeypatch.setattr(sp, "Popen", fake_popen)
    if os.name != "nt":
        monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed_pgs.append((pgid, sig)))

    ok = main_mod._ensure_google_provider_plugin(timeout=1.0, quiet=True)
    assert ok is False
    assert len(spawned) == 1, f"must not retry _GOOGLE_PLUGIN_GIT_URL after timeout: {spawned}"
    if os.name != "nt":
        assert spawned[0][1].get("start_new_session") is True
        assert len(killed_pgs) == 1 and killed_pgs[0][0] == 43210


def test_try_install_and_dispatch_google_plugin_forwards_bounded_timeout(monkeypatch):
    from aither_cli import auth_commands
    import aither_cli.main as main_mod

    seen_timeouts: list[float] = []
    monkeypatch.setattr(
        main_mod,
        "_ensure_google_provider_plugin",
        lambda *, timeout=30.0, **_k: seen_timeouts.append(timeout) or False,
    )
    auth_commands._try_install_and_dispatch_google_plugin(
        SimpleNamespace(timeout=2.0), "google-ai-ultra", "google-ai-ultra"
    )
    auth_commands._try_install_and_dispatch_google_plugin(
        SimpleNamespace(timeout=120.0), "google-ai-ultra", "google-ai-ultra"
    )
    assert seen_timeouts == [2.0, 30.0]


def test_sync_aitherium_settings_awaits_settings_and_secrets_sync_without_warnings(tmp_path, monkeypatch):
    import asyncio
    import warnings
    from aither_cli import aither_connect

    user_home = tmp_path / "user"
    tui_home = tmp_path / "tui"
    (user_home / ".aither").mkdir(parents=True)
    tui_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))

    awaited: list[str] = []

    class _FakeSettingsSyncClient:
        def __init__(self, *, portal_url=None, auth_token="", timeout_seconds=15.0):
            awaited.append(f"settings_init:{portal_url}:{auth_token}")

        async def pull_and_apply(self):
            await asyncio.sleep(0)
            awaited.append("settings_awaited")

    class _FakeSecretsSync:
        def __init__(self, api_key="", gateway_url=""):
            awaited.append(f"secrets_init:{api_key}:{gateway_url}")

        async def sync(self):
            await asyncio.sleep(0)
            awaited.append("secrets_awaited")
            return {"OPENAI_API_KEY": "ok"}

    fake_adk = ModuleType("adk")
    fake_sync = ModuleType("adk.sync")
    fake_settings = ModuleType("adk.sync.settings")
    fake_secrets = ModuleType("adk.sync.secrets")
    fake_settings.SettingsSyncClient = _FakeSettingsSyncClient
    fake_secrets.SecretsSync = _FakeSecretsSync
    monkeypatch.setitem(sys.modules, "adk", fake_adk)
    monkeypatch.setitem(sys.modules, "adk.sync", fake_sync)
    monkeypatch.setitem(sys.modules, "adk.sync.settings", fake_settings)
    monkeypatch.setitem(sys.modules, "adk.sync.secrets", fake_secrets)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        with _MockAitheriumServer(token_mode="ok") as srv:
            res = aither_connect.sync_aitherium_settings("tok_aither_live_789", portal_url=srv.base_url)
            assert res["ok"] is True and res["fetched"] is True

            async def _inside_loop():
                return aither_connect.sync_aitherium_settings("tok_aither_live_789", portal_url=srv.base_url)

            res2 = asyncio.run(_inside_loop())
            assert res2["ok"] is True

    runtime_warnings = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert not runtime_warnings, [str(w.message) for w in runtime_warnings]
    assert awaited.count("settings_awaited") == 2
    assert awaited.count("secrets_awaited") == 2


def test_slash_login_command_variants_and_isolation(monkeypatch):
    from aither_cli import cli_commands_mixin as mix_mod
    import aither_cli.main as main_mod

    printed: list[str] = []
    cli = SimpleNamespace()
    cli._handle_login_command = mix_mod.CLICommandsMixin._handle_login_command.__get__(cli)
    monkeypatch.setattr(mix_mod, "_cp", lambda *lines: printed.extend(lines))

    # 1. /login google when plugin install fails passes AWSH_SKIP_PLUGIN_INSTALL=1.
    sp_calls: list[tuple[list[str], dict]] = []
    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: False)
    monkeypatch.setattr("aither_cli.auth_plugin_providers.canonical_registry_rows", list)
    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: sp_calls.append((cmd, kw)) or SimpleNamespace(returncode=0))
    cli._handle_login_command("/login google")
    assert sp_calls[0][0][-3:] == ["auth", "add", "google-ai-ultra"]
    assert sp_calls[0][1]["env"]["AWSH_SKIP_PLUGIN_INSTALL"] == "1"

    # 2. /login google --no-browser when plugin install succeeds forwards --no-browser without skip env.
    sp_calls.clear()
    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: True)
    cli._handle_login_command("/login google --no-browser")
    assert sp_calls[0][0][-4:] == ["auth", "add", "google-ai-ultra", "--no-browser"]
    assert "env" not in sp_calls[0][1]

    # 3. /login codex and /login claude
    sp_calls.clear()
    cli._handle_login_command("/login codex")
    cli._handle_login_command("/login claude")
    assert sp_calls[0][0][-3:] == ["auth", "add", "openai-codex"]
    assert sp_calls[1][0][-3:] == ["auth", "add", "anthropic"]

    # 4. /login aitherium when adk login succeeds (rc=0) but sync_aitherium_settings raises:
    #    must NOT print "adk login failed" or fall back to duplicate login_and_sync_aitherium().
    printed.clear()
    fallback_calls: list[dict] = []
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/adk" if name == "adk" else None)
    monkeypatch.setattr("subprocess.run", lambda *_a, **_k: SimpleNamespace(returncode=0))
    monkeypatch.setattr("aither_cli.aither_connect.read_aither_auth_json", lambda: {"token": "tok-1"})
    monkeypatch.setattr("aither_cli.aither_connect.sync_aitherium_settings", lambda _tok: (_ for _ in ()).throw(RuntimeError("sync boom")))
    monkeypatch.setattr("aither_cli.aither_connect.login_and_sync_aitherium", lambda **kw: fallback_calls.append(kw) or {})
    cli._handle_login_command("/login aitherium")
    assert not fallback_calls
    assert any("sync warning" in line for line in printed), printed
    assert not any("adk login` failed" in line for line in printed), printed

    # 5. /login aither --no-browser calls login_and_sync_aitherium(no_browser=True) directly.
    printed.clear()
    fallback_calls.clear()
    monkeypatch.setattr(
        "aither_cli.aither_connect.login_and_sync_aitherium",
        lambda **kw: fallback_calls.append(kw) or {"user": {"email": "u@aitherium.com"}},
    )
    cli._handle_login_command("/login aither --no-browser")
    assert fallback_calls == [{"no_browser": True}]
    assert any("u@aitherium.com" in line for line in printed)

    # 6. /login unknown target
    printed.clear()
    cli._handle_login_command("/login unknown-target")
    assert any("Unknown login target" in line for line in printed)


def test_ensure_adk_importable_discovers_sibling_tool_and_respects_skip_env(tmp_path, monkeypatch):
    import importlib.util
    import site
    from aither_cli import aither_connect

    py_tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    sp_dir = tmp_path / ".local" / "share" / "uv" / "tools" / "awdk" / "lib" / py_tag / "site-packages"
    (sp_dir / "adk").mkdir(parents=True)
    (sp_dir / "adk" / "__init__.py").write_text("", encoding="utf-8")

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("shutil.which", lambda _name: None)
    monkeypatch.delitem(sys.modules, "adk", raising=False)
    monkeypatch.delitem(sys.modules, "adk.llm.google_ai_plan_auth", raising=False)
    added: list[str] = []
    monkeypatch.setattr(site, "addsitedir", lambda p: added.append(p))

    monkeypatch.setenv("AWSH_SKIP_ADK_DISCOVERY", "1")
    assert aither_connect._ensure_adk_importable() is False
    assert added == []

    monkeypatch.delenv("AWSH_SKIP_ADK_DISCOVERY", raising=False)
    calls = {"spec": 0}

    def fake_find_spec(name):
        if name == "adk":
            calls["spec"] += 1
            return object() if added else None
        return None

    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    assert aither_connect._ensure_adk_importable() is True
    assert added == [str(sp_dir.resolve())]


def test_auth_add_aitherium_api_key_skips_device_flow_and_shows_in_auth_list(tmp_path, monkeypatch, capsys):
    from aither_cli import auth_commands

    user_home = tmp_path / "user"
    tui_home = tmp_path / "tui"
    user_home.mkdir()
    tui_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("AWSH_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))

    with _MockAitheriumServer() as srv:
        # Poison /auth/device/code if anything calls it by mistake
        monkeypatch.setattr(
            "aither_cli.aither_connect.login_aitherium_device_flow",
            lambda **_k: (_ for _ in ()).throw(AssertionError("device flow must not be invoked")),
        )
        auth_commands.auth_add_command(
            SimpleNamespace(
                provider="aitherium",
                api_key="tok_aither_live_789",
                portal_url=srv.base_url,
                timeout=5.0,
            )
        )
        out = capsys.readouterr().out
        assert "Signed in to Aitherium" in out

        auth_file = user_home / ".aither" / "auth.json"
        assert stat.S_IMODE(auth_file.stat().st_mode) == 0o600
        auth_data = json.loads(auth_file.read_text(encoding="utf-8"))
        assert auth_data["profiles"][auth_data["active_profile"]]["access_token"] == "tok_aither_live_789"

        auth_commands.auth_list_command(SimpleNamespace(provider=None))
        list_out = capsys.readouterr().out
        assert "aitherium" in list_out.lower()


def test_google_ai_ultra_standalone_awsh_fallback_without_adk(tmp_path, monkeypatch, capsys):
    import base64
    import hashlib
    from agent.credential_pool import load_pool
    from aither_cli import auth_commands
    import aither_cli.main as main_mod

    user_home = tmp_path / "user"
    tui_home = tmp_path / "tui"
    user_home.mkdir()
    tui_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("AWSH_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.setenv("AWSH_SKIP_ADK_DISCOVERY", "1")
    monkeypatch.setattr(main_mod, "_ensure_google_provider_plugin", lambda **_k: False)
    monkeypatch.setattr(auth_commands, "dispatch_plugin_auth", lambda *_a, **_k: False)
    monkeypatch.delitem(sys.modules, "adk", raising=False)
    monkeypatch.delitem(sys.modules, "adk.llm", raising=False)
    monkeypatch.delitem(sys.modules, "adk.llm.google_ai_plan_auth", raising=False)

    import builtins
    real_import = builtins.__import__

    def no_adk_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "adk" or name.startswith("adk."):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", no_adk_import)

    issued_codes: dict[str, dict] = {}
    dpop_headers: list[str] = []

    class _OAuthHandler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8")
            form = parse_qs(body)
            dpop_headers.append(self.headers.get("DPoP", ""))
            code = form["code"][0]
            rec = issued_codes.pop(code)
            expected_ch = base64.urlsafe_b64encode(
                hashlib.sha256(form["code_verifier"][0].encode("ascii")).digest()
            ).rstrip(b"=").decode("ascii")
            assert expected_ch == rec["challenge"]
            hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).rstrip(b"=").decode()
            pay = base64.urlsafe_b64encode(json.dumps({
                "iss": "https://accounts.google.com",
                "aud": "cid-standalone",
                "nonce": rec["nonce"],
                "exp": int(time.time()) + 3600,
                "email": "standalone@example.com",
            }).encode()).rstrip(b"=").decode()
            raw = json.dumps({
                "access_token": "ya29.standalone",
                "refresh_token": "1//standalone-ref",
                "expires_in": 3600,
                "scope": "openid email profile https://www.googleapis.com/auth/generative-language.peruserquota",
                "id_token": f"{hdr}.{pay}.sig",
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _OAuthHandler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    try:
        base_url = f"http://127.0.0.1:{srv.server_port}"
        monkeypatch.setenv("AITHER_GOOGLE_OAUTH_BASE_URL", base_url)
        monkeypatch.setenv("AITHER_GOOGLE_AI_PLAN_CLIENT_ID", "cid-standalone")
        monkeypatch.setenv("AITHER_GOOGLE_AI_PLAN_CLIENT_SECRET", "csec-standalone")

        import httpx
        orig_print = print

        def deliver_on_auth_url(*args, **kwargs):
            text = " ".join(str(a) for a in args)
            if f"{base_url}/o/oauth2/v2/auth?" in text:
                auth_url = text.strip()
                qs = parse_qs(urlparse(auth_url).query)
                code = "code-standalone-1"
                issued_codes[code] = {
                    "challenge": qs["code_challenge"][0],
                    "nonce": qs["nonce"][0],
                }
                cb = f"{qs['redirect_uri'][0]}?code={code}&state={qs['state'][0]}"
                threading.Thread(target=lambda: httpx.get(cb, timeout=5.0), daemon=True).start()
            return orig_print(*args, **kwargs)

        monkeypatch.setattr("builtins.print", deliver_on_auth_url)
        auth_commands.auth_add_command(SimpleNamespace(provider="google-ai-ultra", no_browser=True, timeout=10.0))

        plan_file = user_home / ".aither" / "google_ai_plan_auth.json"
        assert plan_file.is_file()
        assert stat.S_IMODE(plan_file.stat().st_mode) == 0o600
        assert dpop_headers and dpop_headers[0].count(".") == 2
        entries = load_pool("google-ai-ultra").entries()
        assert len(entries) == 1
        assert entries[0].access_token == "ya29.standalone"
        assert entries[0].label == "standalone@example.com"
    finally:
        srv.shutdown()
        srv.server_close()
        srv_thread.join(timeout=2)
