"""Regression tests for M3 awsh onboarding & provisioning remediations (AWSH-02 through AWSH-10)."""

from __future__ import annotations

import argparse
import http.server
import inspect
import json
import re
import shutil
import socketserver
import subprocess
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.markers import Marker

REPO_ROOT = Path(__file__).resolve().parents[2]


def _isolate_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    tui_home = home / ".aither" / "tui"
    tui_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AITHER_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_PREWARM_DAEMON", "0")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


# ---------------------------------------------------------------------------
# AWSH-02: Canonical cloud gateway, reachability validation, Contract §1 auth lookup
# ---------------------------------------------------------------------------


def test_aitherium_gateway_default_is_canonical_api() -> None:
    from aither_cli.aither_connect import (
        AITHERIUM_API_URL,
        AITHERIUM_GATEWAY_URL,
        AUTH_PROFILE_LOOKUP_ORDER,
        configure_aither_mcp_servers,
    )

    assert AITHERIUM_API_URL == "https://api.aitherium.com"
    assert AITHERIUM_GATEWAY_URL == "https://api.aitherium.com/v1"
    assert "gateway.aitherium.com" not in AITHERIUM_GATEWAY_URL
    assert AUTH_PROFILE_LOOKUP_ORDER[:3] == ("portal", "cloud", "local")

    cfg: dict = {}
    wired = configure_aither_mcp_servers(cfg, token="tok_test")
    assert cfg["plugins"]["aitheros"]["gateway_url"] == "https://api.aitherium.com"
    assert any("api.aitherium.com" in w for w in wired)
    assert not any("gateway.aitherium.com" in w for w in wired)


def test_auth_json_profile_lookup_order_contract_s1(tmp_path: Path) -> None:
    from aither_cli.aither_connect import read_aither_auth_json

    auth_file = tmp_path / "auth.json"

    # 1. Explicit active_profile wins
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "active_profile": "cloud",
                "profiles": {
                    "idp.aitherium.com": {"access_token": "tok_idp"},
                    "local": {"access_token": "tok_local"},
                    "cloud": {"access_token": "tok_cloud"},
                    "portal": {"access_token": "tok_portal"},
                },
            }
        ),
        encoding="utf-8",
    )
    res = read_aither_auth_json(auth_file)
    assert res["profile"] == "cloud" and res["token"] == "tok_cloud"

    # 2. Without active_profile -> portal beats cloud, local, and URL-keyed profiles
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {
                    "idp.aitherium.com": {"access_token": "tok_idp"},
                    "local": {"access_token": "tok_local"},
                    "cloud": {"access_token": "tok_cloud"},
                    "portal": {"access_token": "tok_portal"},
                },
            }
        ),
        encoding="utf-8",
    )
    res = read_aither_auth_json(auth_file)
    assert res["profile"] == "portal" and res["token"] == "tok_portal"

    # 3. Without portal -> cloud beats local and URL-keyed profiles
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {
                    "idp.aitherium.com": {"access_token": "tok_idp"},
                    "local": {"access_token": "tok_local"},
                    "cloud": {"access_token": "tok_cloud"},
                },
            }
        ),
        encoding="utf-8",
    )
    res = read_aither_auth_json(auth_file)
    assert res["profile"] == "cloud" and res["token"] == "tok_cloud"

    # 4. Without portal/cloud -> local beats URL-keyed profiles
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {
                    "idp.aitherium.com": {"access_token": "tok_idp"},
                    "api.aitherium.com": {"access_token": "tok_api"},
                    "local": {"access_token": "tok_local"},
                },
            }
        ),
        encoding="utf-8",
    )
    res = read_aither_auth_json(auth_file)
    assert res["profile"] == "local" and res["token"] == "tok_local"

    # 5. Only api.aitherium.com -> picks api.aitherium.com
    auth_file.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": {
                    "api.aitherium.com": {"access_token": "tok_api"},
                },
            }
        ),
        encoding="utf-8",
    )
    res = read_aither_auth_json(auth_file)
    assert res["profile"] == "api.aitherium.com" and res["token"] == "tok_api"


def test_apply_aither_connection_blocks_unreachable_before_writing_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import aither_cli.aither_connect as ac

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.delenv("AITHER_SKIP_ENDPOINT_VALIDATION", raising=False)
    monkeypatch.setattr(
        ac,
        "validate_endpoint_reachability",
        lambda base_url, **_kw: (False, "http_530", base_url),
    )
    saved_cfg: list[dict] = []
    saved_env: list[tuple[str, str]] = []
    monkeypatch.setattr("aither_cli.config.save_config", lambda c: saved_cfg.append(dict(c)))
    monkeypatch.setattr("aither_cli.config.save_env_value", lambda k, v: saved_env.append((k, v)))
    monkeypatch.setattr(ac, "_stop_stale_local_daemon", lambda: None)

    with pytest.raises(ac.EndpointUnreachableError) as exc_info:
        ac.apply_aither_connection(
            {},
            base_url="https://dead.example.invalid/v1",
            model_id="aitherzeal-35b",
            api_key="tok",
        )
    assert exc_info.value.status == "http_530"
    assert not saved_cfg, "config.yaml must not be written when endpoint is unreachable"
    assert not saved_env, ".env must not be written when endpoint is unreachable"


def test_apply_aither_connection_persists_when_reachable_or_opted_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import aither_cli.aither_connect as ac

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.delenv("AITHER_SKIP_ENDPOINT_VALIDATION", raising=False)
    monkeypatch.setattr(ac, "_stop_stale_local_daemon", lambda: None)

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.endswith("/models"):
                body = json.dumps({"object": "list", "data": [{"id": "local-test-model"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_args):
            pass

    class _TCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _TCPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        saved_env: dict[str, str] = {}
        saved_cfg: dict = {}
        monkeypatch.setattr("aither_cli.config.save_config", lambda c: saved_cfg.update(c))
        monkeypatch.setattr("aither_cli.config.save_env_value", lambda k, v: saved_env.__setitem__(k, v))

        url = f"http://127.0.0.1:{port}/v1"
        ac.apply_aither_connection(
            {},
            base_url=url,
            model_id="local-test-model",
            api_key="aither-local",
            probe_timeout=2.0,
        )
        assert saved_env["OPENAI_BASE_URL"] == url
        assert saved_env["AITHER_GATEWAY_URL"] == "https://api.aitherium.com"
        assert "gateway.aitherium.com" not in saved_env["AITHER_GATEWAY_URL"]
        assert saved_cfg["model"]["base_url"] == url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # Offline opt-out via AITHER_SKIP_ENDPOINT_VALIDATION=1 or allow_unreachable=True
    saved_env_opt: dict[str, str] = {}
    monkeypatch.setattr("aither_cli.config.save_config", lambda _c: None)
    monkeypatch.setattr("aither_cli.config.save_env_value", lambda k, v: saved_env_opt.__setitem__(k, v))
    monkeypatch.setattr(
        ac,
        "validate_endpoint_reachability",
        lambda *_a, **_kw: pytest.fail("should not probe when skipped"),
    )

    ac.apply_aither_connection(
        {},
        base_url="http://127.0.0.1:9/v1",
        model_id="m",
        api_key="k",
        allow_unreachable=True,
    )
    assert saved_env_opt["OPENAI_BASE_URL"] == "http://127.0.0.1:9/v1"

    saved_env_opt.clear()
    monkeypatch.setenv("AITHER_SKIP_ENDPOINT_VALIDATION", "1")
    ac.apply_aither_connection(
        {},
        base_url="http://127.0.0.1:9/v1",
        model_id="m",
        api_key="k",
    )
    assert saved_env_opt["OPENAI_BASE_URL"] == "http://127.0.0.1:9/v1"


# ---------------------------------------------------------------------------
# AWSH-04: Forward --base-url and --api-key cleanly into TUI launch
# ---------------------------------------------------------------------------


def test_tui_forwards_base_url_and_api_key_and_still_refuses_reasoning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.gateway_runtime_attach as gra
    import aither_cli.main as main_mod

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.setenv("AITHER_PREWARM_DAEMON", "0")
    prewarm_calls: list[Path] = []
    monkeypatch.setattr(gra, "prewarm_gateway", lambda home, **_kw: prewarm_calls.append(Path(home)))
    launched: list[dict] = []
    monkeypatch.setattr(main_mod, "_launch_tui", lambda *a, **kw: launched.append(kw))
    monkeypatch.setattr(main_mod, "_apply_copilot_workflow_startup", lambda _a: None)
    monkeypatch.setattr(main_mod, "_pin_kanban_board_env", lambda: None)
    monkeypatch.setattr(main_mod, "_start_chat_background_prefetch", lambda: None)
    monkeypatch.setattr(main_mod, "_confirm_startup_expensive_model_override", lambda _a: None)
    monkeypatch.setattr("aither_cli.observability.shared_metrics_consent.offer_consent_before_chat", lambda _a: None)

    main_mod.cmd_chat(
        argparse.Namespace(
            tui=True,
            base_url="http://127.0.0.1:8080/v1",
            api_key="sk-test",
            model="local-m",
        )
    )
    assert len(launched) == 1
    assert launched[0]["base_url"] == "http://127.0.0.1:8080/v1"
    assert launched[0]["api_key"] == "sk-test"
    assert len(prewarm_calls) == 1
    assert prewarm_calls[0].resolve() == (tmp_path / "home" / ".aither" / "tui").resolve()

    with pytest.raises(SystemExit) as refused:
        main_mod.cmd_chat(argparse.Namespace(tui=True, reasoning="high"))
    assert refused.value.code == 2
    assert "--reasoning" in capsys.readouterr().err


def test_prewarm_gateway_disabled_env_never_spawns_thread_or_daemon(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import aither_cli.gateway_runtime_attach as gra
    import aither_cli.main as main_mod

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.setenv("AITHER_PREWARM_DAEMON", "0")
    monkeypatch.setattr(gra, "_PREWARM_THREAD", None)
    monkeypatch.setattr(
        "aither_cli.gateway_runtime.ensure_gateway_runtime",
        lambda *_a, **_kw: pytest.fail("ensure_gateway_runtime must not run when AITHER_PREWARM_DAEMON=0"),
    )
    monkeypatch.setattr(main_mod, "_launch_tui", lambda *_a, **_kw: None)
    monkeypatch.setattr(main_mod, "_apply_copilot_workflow_startup", lambda _a: None)
    monkeypatch.setattr(main_mod, "_pin_kanban_board_env", lambda: None)
    monkeypatch.setattr(main_mod, "_start_chat_background_prefetch", lambda: None)
    monkeypatch.setattr(main_mod, "_confirm_startup_expensive_model_override", lambda _a: None)
    monkeypatch.setattr("aither_cli.observability.shared_metrics_consent.offer_consent_before_chat", lambda _a: None)

    main_mod.cmd_chat(
        argparse.Namespace(
            tui=True,
            base_url="http://127.0.0.1:8080/v1",
            api_key="sk-test",
            model="local-m",
        )
    )
    assert gra._PREWARM_THREAD is None, (
        "prewarm_gateway must not start a background daemon thread when AITHER_PREWARM_DAEMON=0"
    )


def test_launch_tui_exports_base_url_and_api_key_and_scrubs_stale_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.main_tui_launch as mtl

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.setenv("AITHER_TUI_BASE_URL", "http://stale.invalid/v1")
    monkeypatch.setenv("AITHER_TUI_API_KEY", "sk-stale-secret")

    captured_envs: list[dict[str, str]] = []

    monkeypatch.setattr(mtl, "_make_tui_argv", lambda *_a, **_kw: (["node", "entry.js"], tmp_path))
    monkeypatch.setattr(mtl, "_run_tui", lambda _argv, _cwd, env, _notices: captured_envs.append(dict(env)) or 0)
    monkeypatch.setattr("aither_cli.shared_session_attach.configure_tui_attachment", lambda *_a, **_kw: None)
    monkeypatch.setattr("aither_cli.config.apply_terminal_config_to_env", lambda **_kw: None)
    monkeypatch.setattr(mtl, "_apply_tui_python_env", lambda _env: None)
    monkeypatch.setattr("aither_cli.gateway_chat.shell_client_env", lambda: {"PATH": "/usr/bin"})
    monkeypatch.setattr("aither_cli.terminal_notify.osc7577_token", lambda: None)

    # 1. Explicit base_url + api_key exported cleanly and api_key NOT in AITHER_TUI_CLIENT_ENV
    with pytest.raises(SystemExit) as ex1:
        mtl._launch_tui(base_url="http://127.0.0.1:8080/v1", api_key="sk-launch")
    assert ex1.value.code == 0
    env1 = captured_envs[-1]
    assert env1["AITHER_TUI_BASE_URL"] == "http://127.0.0.1:8080/v1"
    assert env1["OPENAI_BASE_URL"] == "http://127.0.0.1:8080/v1"
    assert env1["AITHER_TUI_API_KEY"] == "sk-launch"
    assert env1["OPENAI_API_KEY"] == "sk-launch"
    assert "sk-launch" not in env1["AITHER_TUI_CLIENT_ENV"]

    # 2. Launch without base_url/api_key scrubs stale inherited AITHER_TUI_BASE_URL/API_KEY
    with pytest.raises(SystemExit) as ex2:
        mtl._launch_tui()
    assert ex2.value.code == 0
    env2 = captured_envs[-1]
    assert "AITHER_TUI_BASE_URL" not in env2
    assert "AITHER_TUI_API_KEY" not in env2

    # 3. Malformed base_url exits 2 before spawning Node
    before_count = len(captured_envs)
    with pytest.raises(SystemExit) as ex3:
        mtl._launch_tui(base_url="ftp://bad.example/v1")
    assert ex3.value.code == 2
    assert len(captured_envs) == before_count
    assert "Invalid --base-url" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad_base_url",
    [
        "",
        "   ",
        "http://127.0.0.1:99999/v1",
        "http://127.0.0.1:0/v1",
        "http://127.0.0.1:badport/v1",
        "http://[::1/v1",
        "http://127.0.0.1:8000/v1\nX-Inject: 1",
        "http://127.0.0.1:8000/v1\n",
        "http://127.0.0.1:8000/v1\r\n",
        "http://127.0.0.1:8000/v1 extra",
        "http://127.0.0.1:8000/v1?",
        "http://127.0.0.1:8000/v1#",
    ],
)
def test_launch_tui_rejects_empty_invalid_port_and_injected_base_url(
    bad_base_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import aither_cli.main_tui_launch as mtl

    _isolate_home(monkeypatch, tmp_path)
    spawned: list[object] = []
    monkeypatch.setattr(mtl, "_make_tui_argv", lambda *_a, **_kw: spawned.append("argv") or (["node", "entry.js"], tmp_path))
    monkeypatch.setattr(mtl, "_run_tui", lambda *_a, **_kw: spawned.append("run") or 0)

    with pytest.raises(SystemExit) as exc:
        mtl._launch_tui(base_url=bad_base_url)
    assert exc.value.code == 2
    assert spawned == [], f"Node launcher must not be invoked for invalid base_url={bad_base_url!r}"
    assert "Invalid --base-url" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad_api_key",
    [
        "",
        "   ",
        "sk-secret-token\nX-Inject: 1",
        "sk-secret-token\r\n",
        "sk-secret-token\x00",
    ],
)
def test_launch_tui_rejects_empty_or_control_char_api_key_without_echoing_secret(
    bad_api_key: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import aither_cli.main_tui_launch as mtl

    _isolate_home(monkeypatch, tmp_path)
    spawned: list[object] = []
    monkeypatch.setattr(mtl, "_make_tui_argv", lambda *_a, **_kw: spawned.append("argv") or (["node", "entry.js"], tmp_path))
    monkeypatch.setattr(mtl, "_run_tui", lambda *_a, **_kw: spawned.append("run") or 0)

    with pytest.raises(SystemExit) as exc:
        mtl._launch_tui(base_url="http://127.0.0.1:8080/v1", api_key=bad_api_key)
    assert exc.value.code == 2
    assert spawned == []
    err = capsys.readouterr().err
    assert "Invalid --api-key" in err
    assert "sk-secret-token" not in err


def test_validate_tui_base_url_and_api_key_accept_valid_inputs() -> None:
    import aither_cli.main_tui_launch as mtl

    assert mtl._validate_tui_base_url("  http://127.0.0.1:8000/v1  ") == "http://127.0.0.1:8000/v1"
    assert mtl._validate_tui_base_url("https://api.aitherium.com/v1") == "https://api.aitherium.com/v1"
    assert mtl._validate_tui_base_url("http://[::1]:8000/v1") == "http://[::1]:8000/v1"
    assert mtl._validate_tui_base_url("http://127.0.0.1:65535/v1") == "http://127.0.0.1:65535/v1"
    assert mtl._validate_tui_api_key("  sk-valid-123  ") == "sk-valid-123"


# ---------------------------------------------------------------------------
# AWSH-07: Google provider UX & Nous Portal branding cleanup
# ---------------------------------------------------------------------------


def test_auth_add_google_with_api_key_saves_gemini_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.auth_commands as acmd

    _isolate_home(monkeypatch, tmp_path)
    saved: dict[str, str] = {}
    monkeypatch.setattr("aither_cli.config.save_env_value", lambda k, v: saved.__setitem__(k, v))
    monkeypatch.setattr(acmd, "dispatch_plugin_auth", lambda *_a, **_kw: False)

    acmd.auth_add_command(
        argparse.Namespace(provider="google", api_key="AIza-test-123", auth_type=None)
    )
    assert saved.get("GEMINI_API_KEY") == "AIza-test-123"
    out = capsys.readouterr().out
    assert "GEMINI_API_KEY" in out
    assert "hermes" not in out.lower()


def test_auth_logout_google_without_plugin_gives_actionable_guidance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.auth_commands as acmd

    _isolate_home(monkeypatch, tmp_path)
    monkeypatch.setattr(acmd, "dispatch_plugin_auth", lambda *_a, **_kw: False)

    acmd.auth_logout_command(argparse.Namespace(provider="google-ai-ultra", sub=None))
    out = capsys.readouterr().out
    assert "Unknown provider" not in out
    assert "awsh plugins install google" in out


def test_auth_parser_help_mentions_aitherium_and_google_and_no_nous_only_portal() -> None:
    from aither_cli.subcommands.auth import build_auth_parser

    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="cmd")
    build_auth_parser(subs, cmd_auth=lambda _a: None)

    auth_action = next(iter(subs._name_parser_map["auth"]._subparsers._group_actions))
    add_help = auth_action.choices["add"].format_help()
    assert "aitherium" in add_help
    assert "google-ai-ultra" in add_help
    assert "Nous portal base URL" not in add_help
    assert "Nous inference base URL" not in add_help


def test_setup_quick_default_power_no_keyerror_and_portal_branding_clarified(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.setup_quick as sq

    _isolate_home(monkeypatch, tmp_path)
    sig = inspect.signature(sq._run_first_time_quick_setup)
    assert sig.parameters["power"].default == "aither"

    called: list[str] = []
    monkeypatch.setitem(sq._POWER_FLOWS, "aither", lambda _cfg: called.append("aither"))
    monkeypatch.setattr("aither_cli.setup._apply_default_agent_settings", lambda _cfg: None)
    monkeypatch.setattr("aither_cli.setup.save_config", lambda _cfg: None)
    monkeypatch.setattr(sq, "_print_first_run_primer", lambda _cfg: None)

    sq._run_first_time_quick_setup({}, tmp_path, False)
    assert called == ["aither"]

    # Backwards-compat "portal" does not KeyError
    portal_called: list[str] = []
    monkeypatch.setattr(sq, "_quick_setup_nous_portal", lambda _cfg: portal_called.append("portal"))
    sq._run_first_time_quick_setup({}, tmp_path, False, power="portal")
    assert portal_called == ["portal"]

    # Portal one-shot copy clarifies optional third-party provider & points to aither setup connect
    monkeypatch.setattr(sq, "_run_nous_flow", lambda *_a, **_kw: False)
    sq._run_portal_one_shot({})
    out = capsys.readouterr().out
    assert "optional" in out.lower()
    assert "aither setup connect" in out
    assert "Sign in to Nous Portal" not in (REPO_ROOT / "aither_cli" / "setup_quick.py").read_text(encoding="utf-8")


def test_cli_render_narrow_banner_has_no_nous_research(monkeypatch: pytest.MonkeyPatch) -> None:
    from aither_cli.cli_render import _build_compact_banner

    monkeypatch.setenv("AITHER_FAST_STARTUP_BANNER", "1")
    monkeypatch.setattr(shutil, "get_terminal_size", lambda *_a, **_kw: SimpleNamespace(columns=24, lines=24))
    banner = _build_compact_banner()
    assert "NOUS AITHER" not in banner
    assert "Nous Research" not in banner
    assert "AitherOS" in banner


# ---------------------------------------------------------------------------
# AWSH-08: Pack slugs (opencopilot-dev) & install-before-enable (mode-*)
# ---------------------------------------------------------------------------


def test_mode_quickstart_commands_install_before_enable() -> None:
    from aither_cli.mode_cmd import TASK_ENGINEERING_MODES, normalize_pack_slug

    assert normalize_pack_slug("opencopilot.dev") == "opencopilot-dev"
    assert normalize_pack_slug("mode.engineering-team") == "mode-engineering-team"
    assert normalize_pack_slug("opencopilot-dev") == "opencopilot-dev"

    for mode_id, spec in TASK_ENGINEERING_MODES.items():
        pack = spec["pack"]
        qs = " ".join(spec["quickstart_commands"])
        assert f"adk pack install {pack} && adk pack enable {pack}" in qs, mode_id
        assert "RTX 5090" not in spec["description"], mode_id


def test_ensure_mode_pack_enabled_installs_before_enabling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import aither_cli.mode_cmd as mc

    _isolate_home(monkeypatch, tmp_path)

    # 1. Missing adk binary returns structured fallback without crashing
    monkeypatch.setattr(mc.shutil, "which", lambda _cmd: None)
    missing = mc.ensure_mode_pack_enabled("mode.engineering-team")
    assert missing["ok"] is False
    assert missing["adk_available"] is False
    assert missing["pack"] == "mode-engineering-team"
    assert "adk pack install mode-engineering-team && adk pack enable mode-engineering-team" in missing["command"]

    # 2. Present adk binary installs BEFORE enabling
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(mc.shutil, "which", lambda _cmd: "/usr/local/bin/adk")
    monkeypatch.setattr(mc.subprocess, "run", fake_run)
    res = mc.ensure_mode_pack_enabled("mode-engineering-team")
    assert res["ok"] is True
    assert res["installed"] is True
    assert res["enabled"] is True
    assert calls == [
        ["/usr/local/bin/adk", "pack", "install", "mode-engineering-team"],
        ["/usr/local/bin/adk", "pack", "enable", "mode-engineering-team"],
    ]


def test_mode_use_apply_pack_flag_wired(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import aither_cli.mode_cmd as mc
    from aither_cli.subcommands.mode import build_mode_parser

    _isolate_home(monkeypatch, tmp_path)
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="cmd")
    build_mode_parser(subs, cmd_mode=mc.cmd_mode)

    args = parser.parse_args(["mode", "use", "engineering-team", "--apply-pack", "--json"])
    assert args.apply_pack is True

    pack_calls: list[str] = []
    monkeypatch.setattr(
        mc,
        "ensure_mode_pack_enabled",
        lambda slug, **_kw: (
            pack_calls.append(slug)
            or {"ok": True, "pack": slug, "installed": True, "enabled": True, "adk_available": True, "error": ""}
        ),
    )
    rc = mc.cmd_mode(args)
    assert rc == 0
    assert pack_calls == ["mode-engineering-team"]
    payload = json.loads(capsys.readouterr().out)
    assert payload["pack_status"]["enabled"] is True


# ---------------------------------------------------------------------------
# AWSH-09: Purge owner infrastructure leaks (Contract §5)
# ---------------------------------------------------------------------------


def test_wait_notice_defaults_loopback_only_and_env_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent.chat_completion_wait_notice as wn

    monkeypatch.delenv("AITHER_AWZEAL_HEALTH_URLS", raising=False)
    monkeypatch.delenv("AITHER_REMOTE_GPU_HOST", raising=False)
    monkeypatch.delenv("AITHER_SPARK_HOST", raising=False)

    for label, url in wn._DEFAULT_DIRECT_AWZEAL_HEALTH_URLS:
        assert "127.0.0.1" in url
        assert "100.64.0." not in url
        assert "5090" not in label
        assert "spark" not in label.lower()

    resolved_default = wn._resolve_direct_awzeal_health_urls()
    assert len(resolved_default) == 1
    assert resolved_default[0][1] == "http://127.0.0.1:8126/health"

    monkeypatch.setenv("AITHER_REMOTE_GPU_HOST", "198.51.100.10")
    monkeypatch.setenv("AITHER_AWZEAL_HEALTH_URLS", "peer=http://198.51.100.11:8124/health")
    resolved_opt = dict(wn._resolve_direct_awzeal_health_urls())
    assert resolved_opt["peer"] == "http://198.51.100.11:8124/health"
    assert resolved_opt["awzeal-peer"] == "http://198.51.100.10:8124/health"


def test_wesyn_tenant_detection_never_hardcodes_customer_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import socket
    import plugins.wesyn as wesyn_mod

    home = _isolate_home(monkeypatch, tmp_path)
    monkeypatch.delenv("WESYN_TENANT", raising=False)
    monkeypatch.setattr(socket, "gethostname", lambda: "garg-laptop")

    assert wesyn_mod._detect_default_tenant() == ""

    ws = home / ".aither" / "workspace.json"
    ws.parent.mkdir(parents=True, exist_ok=True)
    ws.write_text(json.dumps({"slug": "gargbot", "brand": "garg"}), encoding="utf-8")
    assert wesyn_mod._detect_default_tenant() == ""

    ws.write_text(json.dumps({"tenant_id": "tnt_acme"}), encoding="utf-8")
    assert wesyn_mod._detect_default_tenant() == "tnt_acme"

    monkeypatch.setenv("WESYN_TENANT", "tnt_env_override")
    assert wesyn_mod._detect_default_tenant() == "tnt_env_override"


def test_aitheros_posture_and_cli_have_no_owner_hardware_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import plugins.aitheros as aitheros_mod
    from aither_cli.skin_engine import load_skin

    monkeypatch.delenv("AITHER_REMOTE_GPU_HOST", raising=False)
    monkeypatch.delenv("AITHER_SPARK_HOST", raising=False)
    monkeypatch.setattr(aitheros_mod, "_resolve_router_url", lambda: "http://127.0.0.1:8150")
    monkeypatch.setattr(aitheros_mod, "_read_tui_plugin_cfg", dict)
    monkeypatch.setattr(aitheros_mod, "_fleet_peer_hosts", list)
    monkeypatch.setattr(
        aitheros_mod,
        "_router_http_json",
        lambda _m, base, _p, **_kw: (base, {"data": [{"id": "aitherzeal-35b"}]}),
    )
    monkeypatch.setattr(aitheros_mod, "_http_json", lambda *_a, **_kw: {})

    raw = aitheros_mod._handle_router({"action": "posture"})
    data = json.loads(raw)
    assert "local_gpu" in data
    assert "remote_gpu" in data
    for forbidden in ("rtx5090", "RTX 5090", "dgx-spark", "dgx_spark"):
        assert forbidden not in raw

    assert load_skin("wesyn").name == "wesyn"
    skin_src = (REPO_ROOT / "aither_cli" / "skin_engine.py").read_text(encoding="utf-8")
    assert "GargBot" not in skin_src
    assert "gargbot" not in skin_src.lower()


def test_zero_owner_infra_leaks_in_runtime_sources() -> None:
    runtime_files = [
        "agent/chat_completion_wait_notice.py",
        "agent/system_explorer.py",
        "plugins/wesyn/__init__.py",
        "plugins/wesyn/_tools.py",
        "plugins/aitheros/__init__.py",
        "aither_cli/cli_commands_mixin.py",
        "aither_cli/aither_connect.py",
        "aither_cli/main.py",
        "aither_cli/mode_cmd.py",
        "aither_cli/skin_engine.py",
        "aither_cli/aithercore_docker_setup.py",
        "aither_cli/main_provider_setup.py",
        "README.md",
        "docs/TUI_QUICKSTART.md",
    ]
    forbidden_tokens = (
        "100.64.0.1",
        "192.168.0.33",
        "192.168.1.112",
        "192.168.1.121",
        "dgx-spark",
        "awzeal-spark",
        "RTX 5070",
        "RTX 5090",
        "tnt_garg",
        "GargBot",
        "AitherOS-Fresh",
        "D:\\aitheros-ui",
        "D:\\AitherOS-Data",
        "aither_secret.py",
    )
    for rel in runtime_files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            assert tok not in text, f"Forbidden owner-infra token {tok!r} found in {rel}"


# ---------------------------------------------------------------------------
# AWSH-03, AWSH-05, AWSH-06, AWSH-10: Packaging, Docs, Links, License & PATH
# ---------------------------------------------------------------------------


def test_pyproject_uv_environments_matches_requires_python() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["requires-python"] == ">=3.11,<3.15"
    envs = data["tool"]["uv"]["environments"]
    assert envs, "tool.uv.environments must be non-empty"
    markers = [Marker(expr) for expr in envs]
    # numpy==2.5.4 requires Python >=3.12, so uv lock environments cover 3.12–3.14 on desktop/server OSes
    for ver in ("3.12", "3.13", "3.14"):
        assert any(m.evaluate({"python_version": ver}) for m in markers), f"Python {ver} rejected by tool.uv.environments"
    for ver in ("3.10", "3.15"):
        assert not any(m.evaluate({"python_version": ver}) for m in markers), f"Python {ver} should not match"
    conflicts = data["tool"]["uv"].get("conflicts", [])
    assert [{"extra": "kittentts"}, {"extra": "neutts"}] in conflicts

    activation_sh = (REPO_ROOT / "scripts" / "_activation.sh").read_text(encoding="utf-8")
    assert "/tui/tools" in activation_sh

    pyver_file = REPO_ROOT / ".python-version"
    if pyver_file.exists():
        assert pyver_file.read_text(encoding="utf-8").strip() != "3.14"


def test_readme_onboarding_contracts() -> None:
    text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "a30.sh/awsh | sh && aither" not in text
    assert "$HOME/.local/bin" in text
    assert "awsh --lite" not in text
    assert "pip install awsh" in text and "awsh-tui" in text
    assert "Aitherium/awsh-tui/issues" not in text
    assert "Aitherium/awsh/issues" in text
    assert "./setup-aither.sh" in text and "source ./activate" in text
    assert "v4.6.7" in text
    assert "MIT License" in text
    assert "BUSL-1.1" not in text and "BSL-1.1" not in text
    for leak in ("DGX Spark", "RTX 5090", "RTX 5070", "100.64.0.1", "tnt_garg"):
        assert leak not in text


def test_docs_no_stale_v3_or_dead_links() -> None:
    doc_files = [
        "docs/installation.md",
        "docs/quickstart.md",
        "docs/TUI_QUICKSTART.md",
        "docs/configuration.md",
        "docs/api-reference.md",
        "docs/troubleshooting.md",
        "packages/awsh-npm/README.md",
    ]
    for rel in doc_files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "BUSL-1.1" not in text and "BSL-1.1" not in text, rel
        assert "gateway.aitherium.com" not in text, rel
        assert "aitherium.com/marketplace" not in text, rel
        assert "Aitherium/awsh-tui/issues" not in text, rel
        assert "awdk/releases/download/shell-v1." not in text, rel
        assert "aither-shell-linux-x64" not in text, rel

    install_doc = (REPO_ROOT / "docs/installation.md").read_text(encoding="utf-8")
    assert "awsh-tui" in install_doc
    assert "pip install awsh" in install_doc
    assert "MIT" in install_doc
    assert "$HOME/.local/bin" in install_doc

    tui_doc = (REPO_ROOT / "docs/TUI_QUICKSTART.md").read_text(encoding="utf-8")
    assert "opencopilot-dev" in tui_doc
    assert "opencopilot.dev Dev Env Pack" not in tui_doc
    assert "awsh plugins install google --enable" in tui_doc
    for leak in ("DGX Spark", "RTX 5090", "RTX 5070"):
        assert leak not in tui_doc


def test_debug_cli_uses_active_issues_url() -> None:
    text = (REPO_ROOT / "aither_cli/debug.py").read_text(encoding="utf-8")
    assert "Aitherium/awsh-tui/issues" not in text
    assert "https://github.com/Aitherium/awsh/issues" in text


def test_localized_readmes_and_contributing_use_active_issues_url() -> None:
    files = [
        "CONTRIBUTING.md",
        "CONTRIBUTING.es.md",
        "README.es.md",
        "README.zh-CN.md",
        "README.ur-pk.md",
        "apps/desktop/README.md",
        "apps/desktop/src/components/send-diagnostics-dialog.tsx",
    ]
    for rel in files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "Aitherium/awsh-tui/issues" not in text, rel


def test_workflows_check_wesyn_skin_and_have_no_garg_or_owner_infra_leaks() -> None:
    pypi_wf = (REPO_ROOT / ".github/workflows/pypi-publish.yml").read_text(encoding="utf-8")
    assert "load_skin('wesyn').name == 'wesyn'" in pypi_wf
    assert "load_skin('garg')" not in pypi_wf
    assert 'load_skin("garg")' not in pypi_wf

    workflow_dir = REPO_ROOT / ".github/workflows"
    forbidden = (
        "load_skin('garg')",
        'load_skin("garg")',
        "GargBot",
        "tnt_garg",
        "Aitherium/awsh-tui",
        "gateway.aitherium.com",
        "100.64.0.",
        "dgx-spark",
        "DGX Spark",
        "RTX 5090",
        "RTX 5070",
    )
    for wf in sorted(workflow_dir.glob("*.yml")):
        text = wf.read_text(encoding="utf-8")
        for tok in forbidden:
            assert tok not in text, f"Forbidden token {tok!r} in {wf.name}"

    docker_setup_text = (REPO_ROOT / "aither_cli/aithercore_docker_setup.py").read_text(encoding="utf-8")
    assert "DGX Spark" not in docker_setup_text


def test_github_templates_use_active_awsh_repo() -> None:
    templates = [
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE/setup_help.yml",
        ".github/PULL_REQUEST_TEMPLATE.md",
    ]
    for rel in templates:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "Aitherium/awsh-tui" not in text, f"Archived repo reference found in {rel}"
        assert "Aitherium/awsh" in text, f"Active repo link missing in {rel}"


def test_contributing_docs_match_python_range_and_active_repo() -> None:
    for rel in ("CONTRIBUTING.md", "CONTRIBUTING.es.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert ">=3.14,<3.15" not in text, f"Stale Python range in {rel}"
        assert ">=3.11,<3.15" in text, f"Canonical Python range missing in {rel}"
        assert "Aitherium/awsh-tui" not in text, f"Archived repo reference in {rel}"

    contributing_en = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "gh search issues --repo Aitherium/awsh " in contributing_en
    assert "gh search prs --repo Aitherium/awsh " in contributing_en


def test_apps_docs_content_has_no_generic_archived_issues_links() -> None:
    content_root = REPO_ROOT / "apps" / "docs" / "content"
    generic_re = re.compile(r"Aitherium/awsh-tui/issues(?!/\d)")
    numbered_re = re.compile(r"Aitherium/awsh-tui/issues/\d+")

    generic_hits: list[str] = []
    numbered_count = 0
    for path in sorted(content_root.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        for lineno, line in enumerate(text.splitlines(), 1):
            if generic_re.search(line):
                generic_hits.append(f"{rel}:{lineno}")
            numbered_count += len(numbered_re.findall(line))

    assert not generic_hits, f"Generic archived Aitherium/awsh-tui/issues links found: {generic_hits}"
    assert numbered_count >= 31, "Historical numbered Aitherium/awsh-tui/issues/<N> references must be preserved"


def test_persist_login_upgrades_legacy_flat_auth_without_stale_shadowing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T5-C1-06(a): Upgrading a legacy flat auth.json must purge stale top-level tokens and prefer profiles."""
    import aither_cli.aither_connect as ac

    aither_dir = tmp_path / "aither_home"
    aither_dir.mkdir(parents=True)
    monkeypatch.setenv("AITHER_HOME", str(aither_dir))

    # 1. Seed a legacy flat auth.json
    auth_path = aither_dir / "auth.json"
    auth_path.write_text(
        json.dumps({"access_token": "OLD_EXPIRED_TOKEN", "token": "OLD_TOK", "base_url": "https://old.example"}),
        encoding="utf-8",
    )

    # 2. Even before upgrade, if both profiles and legacy flat exist, profiles win
    mixed_path = tmp_path / "mixed_auth.json"
    mixed_path.write_text(
        json.dumps({
            "version": 1,
            "access_token": "STALE_FLAT",
            "active_profile": "portal",
            "profiles": {"portal": {"access_token": "FRESH_PROFILE_TOK", "base_url": "https://api.aitherium.com"}},
        }),
        encoding="utf-8",
    )
    mixed = ac.read_aither_auth_json(mixed_path)
    assert mixed["token"] == "FRESH_PROFILE_TOK"
    assert mixed["profile"] == "portal"

    # 3. Fresh login via persist_aitherium_login must purge legacy top-level keys and return the new token
    ac.persist_aitherium_login(
        "https://idp.aitherium.com",
        {"access_token": "NEW_VALID_TOKEN_999", "user": {"tenant_id": "t1", "username": "alice"}},
        aither_dir=aither_dir,
    )
    written = json.loads(auth_path.read_text(encoding="utf-8"))
    assert "access_token" not in written
    assert "token" not in written
    assert "base_url" not in written
    assert written["version"] == 1

    loaded = ac.read_aither_auth_json(auth_path)
    assert loaded["token"] == "NEW_VALID_TOKEN_999"
    assert loaded["base_url"] == "https://api.aitherium.com"


def test_awdesk_bridge_cloud_auth_token_reads_v1_profiles_and_aither_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T5-C1-06(b): awdesk_bridge._cloud_auth_token must honor AITHER_HOME and canonical v1 profiles."""
    import aither_cli.awdesk_bridge as bridge

    aither_dir = tmp_path / "custom_aither"
    aither_dir.mkdir(parents=True)
    (aither_dir / "auth.json").write_text(
        json.dumps({
            "version": 1,
            "active_profile": "portal",
            "profiles": {
                "portal": {
                    "access_token": "fresh_portal_tok_123",
                    "base_url": "https://api.aitherium.com",
                }
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("AITHER_HOME", str(aither_dir))
    monkeypatch.delenv("AITHER_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("AITHER_ACCESS_TOKEN", raising=False)

    assert bridge._cloud_auth_token() == "fresh_portal_tok_123"


def test_t5_c3_02_skills_hub_honors_aither_home_and_v1_profile_priority(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T5-C3-02: skills_hub must honor AITHER_HOME, prefer v1 profiles over legacy flat keys, and persist_aitherium_login must scrub api_key/bearer."""
    import aither_cli.aither_connect as ac
    import aither_cli.skills_hub as sh

    for env_key in (
        "AITHER_HOME_OVERRIDE",
        "AITHER_AUTH_TOKEN",
        "AITHER_ACCESS_TOKEN",
        "AITHER_GATEWAY_TOKEN",
        "AITHER_API_KEY",
        "AITHER_GATEWAY_URL",
        "AITHER_MCP_GATEWAY_URL",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # 1. AITHER_HOME (both direct and .aither/tui) resolves auth.json bearer & gateway URL
    aither_home = tmp_path / "isolated" / ".aither"
    tui_home = aither_home / "tui"
    tui_home.mkdir(parents=True)
    (aither_home / "auth.json").write_text(
        json.dumps({
            "version": 1,
            "active_profile": "portal",
            "profiles": {
                "portal": {
                    "access_token": "CANONICAL_PORTAL_TOK_T5",
                    "mcp_url": "https://skills.aitherium.example/mcp",
                }
            },
        }),
        encoding="utf-8",
    )

    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    assert sh._aither_platform_home() == aither_home
    assert sh._resolve_platform_bearer() == "CANONICAL_PORTAL_TOK_T5"
    assert sh._resolve_platform_gateway_url() == "https://skills.aitherium.example"

    monkeypatch.setenv("AITHER_HOME", str(tui_home))
    assert sh._aither_platform_home() == aither_home
    assert sh._resolve_platform_bearer() == "CANONICAL_PORTAL_TOK_T5"

    # 2. v1 profiles[active_profile] takes precedence over stale top-level access_token/api_key/bearer
    (aither_home / "auth.json").write_text(
        json.dumps({
            "version": 1,
            "access_token": "STALE_TOP_ACCESS",
            "api_key": "STALE_TOP_API_KEY",
            "bearer": "STALE_TOP_BEARER",
            "active_profile": "portal",
            "profiles": {
                "portal": {
                    "access_token": "FRESH_V1_PROFILE_TOK_777",
                }
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("AITHER_HOME", str(aither_home))
    assert sh._resolve_platform_bearer() == "FRESH_V1_PROFILE_TOK_777"

    # 3. persist_aitherium_login strips legacy api_key and bearer keys along with access_token/token/base_url
    upgrade_dir = tmp_path / "upgrade_home"
    upgrade_dir.mkdir(parents=True)
    upgrade_auth = upgrade_dir / "auth.json"
    upgrade_auth.write_text(
        json.dumps({
            "access_token": "OLD_ACCESS",
            "token": "OLD_TOKEN",
            "api_key": "OLD_API_KEY",
            "bearer": "OLD_BEARER",
            "base_url": "https://old.example",
        }),
        encoding="utf-8",
    )
    ac.persist_aitherium_login(
        "https://idp.aitherium.com",
        {"access_token": "UPGRADED_PORTAL_TOK_888", "user": {"tenant_id": "t2", "username": "bob"}},
        aither_dir=upgrade_dir,
    )
    written = json.loads(upgrade_auth.read_text(encoding="utf-8"))
    for stale_key in ("access_token", "token", "api_key", "bearer", "base_url"):
        assert stale_key not in written, f"stale legacy key {stale_key!r} survived persist_aitherium_login"
    # Even if session-bearer is absent, skills_hub resolves the upgraded v1 token
    (upgrade_dir / "session-bearer").unlink(missing_ok=True)
    monkeypatch.setenv("AITHER_HOME", str(upgrade_dir))
    assert sh._resolve_platform_bearer() == "UPGRADED_PORTAL_TOK_888"


def test_t5_c7_03_mesh_picker_pool_rejects_prefix_spoofed_remote_tls_bypass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T5-C7-03: probe_live_fusion_router_health must enforce strict TLS for spoofed remote hostnames."""
    import io
    import ssl
    import urllib.request
    import aither_cli.mesh_picker_pool as mpp

    monkeypatch.delenv("AITHER_CA_BUNDLE", raising=False)

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    for bad_url in (
        "https://localhost.attacker.example/v1",
        "https://127.0.0.1.nip.io/v1",
        "https://[::ffff:127.0.0.1]:8150/v1",
    ):
        captured: dict[str, object] = {}

        def _fake_urlopen(req, timeout=None, context=None):
            captured["url"] = req.full_url
            captured["context"] = context
            return _FakeResp(b'{"ok": true}')

        monkeypatch.setenv("AITHER_ROUTER_URL", bad_url)
        monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
        res = mpp.probe_live_fusion_router_health()
        assert res == {"ok": True}
        ctx = captured["context"]
        assert ctx is None or (ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True), (
            f"remote/spoofed {bad_url!r} bypassed TLS verification: {ctx}"
        )

    # Genuine loopback still relaxes for local self-signed router
    captured_loop: dict[str, object] = {}

    def _fake_urlopen_loop(req, timeout=None, context=None):
        captured_loop["context"] = context
        return _FakeResp(b'{"ok": true}')

    monkeypatch.setenv("AITHER_ROUTER_URL", "https://127.0.0.1:8150/v1")
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen_loop)
    assert mpp.probe_live_fusion_router_health() == {"ok": True}
    ctx_loop = captured_loop["context"]
    assert isinstance(ctx_loop, ssl.SSLContext)
    assert ctx_loop.verify_mode == ssl.CERT_NONE


def test_t5_c7_03_system_explorer_and_peer_harness_enforce_strict_remote_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T5-C7-03 (+ sibling): system_explorer._http_json_probe and peer_harness._ssl_ctx must enforce strict TLS on remote/spoofed URLs."""
    import io
    import ssl
    import urllib.request
    import agent.system_explorer as se
    import plugins.research.peer_harness as ph

    monkeypatch.delenv("AITHER_CA_BUNDLE", raising=False)

    class _FakeResp(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    for bad_url in (
        "https://localhost.attacker.example/api/state",
        "https://127.0.0.1.nip.io/api/state",
        "https://[::ffff:127.0.0.1]:8197/api/state",
    ):
        captured: dict[str, object] = {}

        def _fake_urlopen(req, timeout=None, context=None):
            captured["context"] = context
            return _FakeResp(b'{"ok": true}')

        monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
        res = se._http_json_probe(bad_url, headers={"Authorization": "Bearer tok"})
        assert res == {"ok": True}
        ctx = captured["context"]
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is True

    # Genuine loopback relaxes in system_explorer
    captured_loop: dict[str, object] = {}

    def _fake_urlopen_loop(req, timeout=None, context=None):
        captured_loop["context"] = context
        return _FakeResp(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen_loop)
    assert se._http_json_probe("https://127.0.0.1:8197/api/state") == {"ok": True}
    assert captured_loop["context"].verify_mode == ssl.CERT_NONE

    # Sibling: peer_harness._ssl_ctx must not match prefix-spoofed 100.* domains or non-CGNAT IPs
    for bad_peer in (
        "https://100.attacker.example/v1",
        "https://100.1.2.3/v1",
        "https://localhost.attacker.example/v1",
        "https://[::ffff:100.64.0.10]:8150/v1",
    ):
        ctx_peer = ph._ssl_ctx(bad_peer)
        assert isinstance(ctx_peer, ssl.SSLContext)
        assert ctx_peer.verify_mode == ssl.CERT_REQUIRED, f"peer_harness bypassed TLS for {bad_peer}"
        assert ctx_peer.check_hostname is True

    assert ph._ssl_ctx("https://100.64.0.10:8150/v1").verify_mode == ssl.CERT_NONE
    assert ph._ssl_ctx("https://127.0.0.1:8150/v1").verify_mode == ssl.CERT_NONE



