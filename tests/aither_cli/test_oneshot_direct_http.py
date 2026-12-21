"""Tests for M2 Feature #3: fast direct-HTTP one-shot, CLI flag precedence, and prompt validation."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest


class _MockOpenAIServer:
    """In-process OpenAI-compatible HTTP server supporting JSON and SSE streaming."""

    def __init__(self, *, reply: str = "OK", stream_mode: bool = False, status_code: int = 200) -> None:
        self.reply = reply
        self.stream_mode = stream_mode
        self.status_code = status_code
        self.requests: list[dict] = []
        self.headers_seen: list[dict[str, str]] = []

        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path.rstrip("/") in ("/v1/models", "/models"):
                    payload = {"object": "list", "data": [{"id": "mock-model-1", "object": "model"}]}
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body_raw = self.rfile.read(length).decode("utf-8", errors="replace")
                outer.requests.append(json.loads(body_raw) if body_raw else {})
                outer.headers_seen.append({k.lower(): v for k, v in self.headers.items()})

                if outer.status_code != 200:
                    err = json.dumps({"error": {"message": "upstream failure"}}).encode("utf-8")
                    self.send_response(outer.status_code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return

                req_stream = bool(outer.requests[-1].get("stream"))
                if outer.stream_mode or req_stream:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    chunks = [outer.reply[i : i + 2] for i in range(0, len(outer.reply), 2)] or [""]
                    for part in chunks:
                        line = f"data: {json.dumps({'choices': [{'delta': {'content': part}}]})}\n\n"
                        self.wfile.write(line.encode("utf-8"))
                    usage_evt = f"data: {json.dumps({'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}})}\n\n"
                    self.wfile.write(usage_evt.encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    return

                payload = {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": outer.reply}}],
                    "usage": {"prompt_tokens": 6, "completion_tokens": 3, "total_tokens": 9},
                }
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


def _isolated_env(home: Path, aither_home: Path) -> dict[str, str]:
    root = Path(__file__).resolve().parents[2]
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AITHER_", "AITHER", "AWSH_", "HERMES_", "OPENAI_", "OPENROUTER_", "ANTHROPIC_"))
    }
    env.update(
        HOME=str(aither_home),
        USERPROFILE=str(aither_home),
        AITHER_TUI_HOME=str(home),
        PYTHONPATH=str(root),
        PYTHONUNBUFFERED="1",
        AITHER_TEST_ISOLATION="1",
    )
    return env


def test_top_level_and_chat_oneshot_direct_http_no_config_mutation(tmp_path):
    """Both `awsh chat --oneshot` (with -q or positional) and `awsh -z` use direct HTTP,
    respect --base-url/--provider/--model/--api-key, and never write `:10000` into config.yaml."""
    home = tmp_path / "tui_home"
    aither_home = tmp_path / "user_home"
    home.mkdir()
    aither_home.mkdir()
    env = _isolated_env(home, aither_home)

    with _MockOpenAIServer(reply="DIRECT_OK") as srv:
        cases = [
            ["chat", "--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m", "-q", "ping", "--oneshot"],
            ["chat", "--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m", "--oneshot", "ping positional"],
            ["--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m", "--api-key", "secret-123", "-z", "ping z"],
            ["-z", "ping z2", "--base-url", srv.base_url, "-m", "mock-m"],
        ]
        for idx, argv in enumerate(cases):
            proc = subprocess.run(
                [sys.executable, "-m", "aither_cli.main", *argv],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert proc.returncode == 0, f"case {idx} failed: rc={proc.returncode}\nout={proc.stdout!r}\nerr={proc.stderr!r}"
            assert proc.stdout.strip() == "DIRECT_OK"
            if "-z" in argv:
                assert proc.stderr == "", f"-z must keep stderr empty on success: {proc.stderr!r}"

        assert not (home / "config.yaml").exists(), "explicit direct-HTTP oneshot must not create config.yaml"
        assert len(srv.requests) == 4
        assert srv.requests[0]["model"] == "mock-m"
        assert srv.requests[1]["messages"][0]["content"] == "ping positional"
        assert srv.headers_seen[2].get("authorization") == "Bearer secret-123"
        assert srv.headers_seen[0].get("user-agent") == "AitherOS-awsh/1.0"


def test_direct_http_oneshot_sse_streaming_and_usage_file(tmp_path, monkeypatch, capsys):
    home = tmp_path / "tui"
    home.mkdir()
    (home / "config.yaml").write_text("streaming:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.setenv("AITHER_TEST_ISOLATION", "1")
    usage_path = tmp_path / "usage.json"

    from aither_cli.oneshot_http import run_direct_http_oneshot

    with _MockOpenAIServer(reply="STREAM_HELLO", stream_mode=True) as srv:
        args = SimpleNamespace(
            oneshot="stream test",
            oneshot_exit=False,
            base_url=srv.base_url,
            api_key=None,
            provider="custom",
            model=None,
            usage_file=str(usage_path),
            output_format="text",
        )
        rc = run_direct_http_oneshot(args)

    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == "STREAM_HELLO\n"
    assert captured.err == ""
    assert srv.requests[-1]["stream"] is True
    assert srv.requests[-1]["model"] == "mock-model-1"  # auto-probed from /v1/models
    usage = json.loads(usage_path.read_text(encoding="utf-8"))
    assert usage["completed"] is True
    assert usage["failed"] is False
    assert usage["total_tokens"] == 7


def test_oneshot_missing_or_empty_prompt_fails_fast_exit_2(tmp_path):
    home = tmp_path / "tui"
    aither_home = tmp_path / "user"
    home.mkdir()
    aither_home.mkdir()
    env = _isolated_env(home, aither_home)

    for argv in (
        ["chat", "--oneshot"],
        ["-z", ""],
        ["-z", "   "],
        ["chat", "-q", "first", "second", "--oneshot"],
    ):
        proc = subprocess.run(
            [sys.executable, "-m", "aither_cli.main", *argv],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 2, f"{argv!r} -> rc={proc.returncode}, out={proc.stdout!r}, err={proc.stderr!r}"
        assert proc.stderr.strip(), f"{argv!r} must explain error on stderr"


def test_cli_py_main_oneshot_without_query_exits_2_instead_of_running_repl(monkeypatch, capsys):
    import cli as cli_mod

    fake_cli = SimpleNamespace(
        show_banner=lambda: None,
        show_tools=lambda: None,
        show_toolsets=lambda: None,
        run=lambda: pytest.fail("cli.run() must never be entered on --oneshot without prompt"),
    )
    monkeypatch.setattr(cli_mod, "_build_cli_from_args", lambda *_a, **_k: fake_cli)
    monkeypatch.setattr(cli_mod, "_start_worktree_setup", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_mod, "_install_single_query_signal_handlers", lambda *_a, **_k: None)
    monkeypatch.setattr("aither_cli.process_identity.register_self", lambda *_a, **_k: None)
    monkeypatch.setattr("aither_cli.shared_profile_warning.shared_profile_warning", lambda: "")

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main(oneshot=True)
    assert excinfo.value.code == 2
    assert "--oneshot requires" in capsys.readouterr().err


def test_display_interface_tui_never_hijacks_oneshot(tmp_path, monkeypatch):
    import aither_cli.main as main_mod
    from aither_cli.main_tui_launch import _resolve_use_tui

    home = tmp_path / "tui"
    home.mkdir()
    (home / "config.yaml").write_text("display:\n  interface: tui\n", encoding="utf-8")
    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.setenv("AITHER_TUI", "1")
    monkeypatch.setattr(main_mod, "_EARLY_INTERFACE_CACHE", None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)

    assert main_mod._wants_tui_early(["chat", "--oneshot", "-q", "hi"]) is False
    assert main_mod._wants_tui_early(["-z", "hi"]) is False
    assert _resolve_use_tui(SimpleNamespace(cli=False, tui=False, tui_native=False, oneshot_exit=True)) is False
    assert _resolve_use_tui(SimpleNamespace(cli=False, tui=False, tui_native=False, oneshot="hi")) is False


def test_zero_touch_config_json_skips_stale_inference_url_and_uses_live_gateway(tmp_path, monkeypatch, capsys):
    import socket
    from aither_cli.oneshot_http import run_direct_http_oneshot

    user_home = tmp_path / "user"
    tui_home = tmp_path / "tui"
    (user_home / ".aither").mkdir(parents=True)
    tui_home.mkdir()

    # Reserve an unused port to simulate stale inference_url (:8209 offline).
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]

    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("AWSH_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_TEST_ISOLATION", "1")

    with _MockOpenAIServer(reply="GATEWAY_FALLBACK_OK") as srv:
        (user_home / ".aither" / "config.json").write_text(
            json.dumps({
                "inference_url": f"http://127.0.0.1:{dead_port}/v1",
                "gateway_inference_url": srv.base_url,
                "api_key": "cfg-key-999",
            }),
            encoding="utf-8",
        )
        args = SimpleNamespace(
            oneshot="hello gateway",
            oneshot_exit=False,
            base_url=None,
            api_key=None,
            provider=None,
            model=None,
            usage_file=None,
            output_format="text",
        )
        rc = run_direct_http_oneshot(args)

    assert rc == 0
    assert capsys.readouterr().out == "GATEWAY_FALLBACK_OK\n"
    assert srv.headers_seen[-1].get("authorization") == "Bearer cfg-key-999"


def test_oneshot_error_and_empty_reply_exit_codes(tmp_path, monkeypatch, capsys):
    from aither_cli.oneshot_http import run_direct_http_oneshot

    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.setenv("AITHER_TEST_ISOLATION", "1")
    usage_err = tmp_path / "err_usage.json"

    with _MockOpenAIServer(reply="", status_code=500) as srv_err:
        rc = run_direct_http_oneshot(SimpleNamespace(
            oneshot="hi", oneshot_exit=False, base_url=srv_err.base_url, api_key=None,
            provider="custom", model="m", usage_file=str(usage_err), output_format="text",
        ))
    assert rc == 2
    assert json.loads(usage_err.read_text())["failed"] is True
    assert "500" in capsys.readouterr().err

    with _MockOpenAIServer(reply="   ", status_code=200) as srv_empty:
        rc2 = run_direct_http_oneshot(SimpleNamespace(
            oneshot="hi", oneshot_exit=False, base_url=srv_empty.base_url, api_key=None,
            provider="custom", model="m", usage_file=None, output_format="text",
        ))
    assert rc2 == 1
    assert "empty response" in capsys.readouterr().err


def test_ready_gateway_retains_control_when_no_cli_override(tmp_path, monkeypatch):
    from aither_cli import oneshot_http

    (tmp_path / "gateway.sock").write_text("", encoding="utf-8")
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.setattr(
        "aither_cli.gateway_runtime.discover_gateway_endpoint",
        lambda *_a, **_k: SimpleNamespace(state="ready"),
    )

    no_override = SimpleNamespace(oneshot="hi", oneshot_exit=False, base_url=None, api_key=None, provider=None)
    assert oneshot_http.should_use_direct_http_oneshot(no_override) is False

    with_override = SimpleNamespace(oneshot="hi", oneshot_exit=False, base_url="http://127.0.0.1:8200/v1", api_key=None, provider="custom")
    assert oneshot_http.should_use_direct_http_oneshot(with_override) is True


def test_top_level_base_url_and_api_key_parser_propagation():
    from aither_cli._parser import _VALUE_FLAGS_FALLBACK, build_top_level_parser, top_level_value_flag_sets

    assert "--base-url" in _VALUE_FLAGS_FALLBACK
    assert "--api-key" in _VALUE_FLAGS_FALLBACK
    req, _opt = top_level_value_flag_sets()
    assert "--base-url" in req and "--api-key" in req

    parser, _, _ = build_top_level_parser()
    args = parser.parse_args(["--base-url", "http://127.0.0.1:8200/v1", "--api-key", "k1", "-m", "m1", "-z", "hello"])
    assert args.base_url == "http://127.0.0.1:8200/v1"
    assert args.api_key == "k1"
    assert args.model == "m1"
    assert args.oneshot == "hello"

    args2 = parser.parse_args(["--base-url", "http://127.0.0.1:8200/v1", "chat", "--oneshot", "hi"])
    assert args2.base_url == "http://127.0.0.1:8200/v1"
    assert args2.oneshot_exit is True
    assert args2.prompt == "hi"

    usage_out = Path("/tmp/dummy_usage.json")
    args3 = parser.parse_args(["chat", "--provider", "custom", "--base-url", "http://127.0.0.1:8200/v1", "-q", "hi", "--oneshot", "--usage-file", str(usage_out)])
    assert args3.usage_file == str(usage_out)


def test_nontty_chat_q_and_quiet_q_without_oneshot_use_direct_http_and_usage_file(tmp_path):
    """Non-TTY `chat -q` and `chat -Q -q` without `--oneshot`, plus `chat ... --usage-file`."""
    home = tmp_path / "tui_home"
    aither_home = tmp_path / "user_home"
    home.mkdir()
    aither_home.mkdir()
    env = _isolated_env(home, aither_home)
    usage_path = tmp_path / "chat_usage.json"

    with _MockOpenAIServer(reply="IMPLICIT_OK") as srv:
        cases = [
            ["chat", "--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m", "-q", "hi nontty"],
            ["chat", "--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m", "-Q", "-q", "hello quiet"],
            [
                "chat", "--provider", "custom", "--base-url", srv.base_url, "-m", "mock-m",
                "-q", "with usage", "--oneshot", "--usage-file", str(usage_path),
            ],
        ]
        for idx, argv in enumerate(cases):
            proc = subprocess.run(
                [sys.executable, "-m", "aither_cli.main", *argv],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            assert proc.returncode == 0, f"case {idx} failed: rc={proc.returncode}\nout={proc.stdout!r}\nerr={proc.stderr!r}"
            assert proc.stdout.strip() == "IMPLICIT_OK"

        assert len(srv.requests) == 3
        assert not (home / "config.yaml").exists()

    usage_data = json.loads(usage_path.read_text(encoding="utf-8"))
    assert usage_data["completed"] is True
    assert usage_data["model"] == "mock-m"


def test_implicit_oneshot_routing_guards_synthetic_stub_and_configured_profile(tmp_path, monkeypatch):
    import types
    from aither_cli import oneshot_http

    home = tmp_path / "tui"
    home.mkdir()
    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)

    # Configured user profile without explicit CLI route yields to classic/gateway loop.
    (home / "config.yaml").write_text("model:\n  provider: custom\n  base_url: http://127.0.0.1:8000/v1\n", encoding="utf-8")
    no_route_q = SimpleNamespace(oneshot=None, oneshot_exit=False, query="hello", quiet=False, base_url=None, api_key=None, provider=None)
    assert oneshot_http.should_use_direct_http_oneshot(no_route_q) is False

    # Explicit CLI route overrides configured profile for non-TTY -q and -Q -q.
    explicit_q = SimpleNamespace(oneshot=None, oneshot_exit=False, query="hello", quiet=False, base_url="http://127.0.0.1:8000/v1", api_key=None, provider="custom")
    assert oneshot_http.should_use_direct_http_oneshot(explicit_q) is True

    # Unconfigured home + synthetic cli stub yields to classic stub (test_classic_cli_routing).
    (home / "config.yaml").unlink()
    stub_cli = types.ModuleType("cli")
    monkeypatch.setitem(sys.modules, "cli", stub_cli)
    assert oneshot_http.should_use_direct_http_oneshot(no_route_q) is False

    # Real cli module (with __file__) + unconfigured home uses direct HTTP on non-TTY -q.
    real_cli = types.ModuleType("cli")
    real_cli.__file__ = str(tmp_path / "cli.py")
    monkeypatch.setitem(sys.modules, "cli", real_cli)
    assert oneshot_http.should_use_direct_http_oneshot(no_route_q) is True


def test_should_use_direct_http_oneshot_stream_json_guard(tmp_path, monkeypatch):
    from aither_cli import oneshot_http

    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("AWSH_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tmp_path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)

    # `chat -q hello --format stream-json` without --oneshot or explicit route stays on gateway path.
    no_route = SimpleNamespace(
        oneshot=None,
        oneshot_exit=False,
        query="hello",
        quiet=True,
        base_url=None,
        api_key=None,
        provider=None,
        output_format="stream-json",
    )
    assert oneshot_http.should_use_direct_http_oneshot(no_route) is False

    # Explicit --oneshot or explicit --base-url routes to direct HTTP even with stream-json.
    with_oneshot = SimpleNamespace(**{**vars(no_route), "oneshot_exit": True})
    with_route = SimpleNamespace(**{**vars(no_route), "base_url": "http://127.0.0.1:8200/v1"})
    assert oneshot_http.should_use_direct_http_oneshot(with_oneshot) is True
    assert oneshot_http.should_use_direct_http_oneshot(with_route) is True


def test_oneshot_stream_json_direct_http_sse_and_error(tmp_path):
    home = tmp_path / "tui_home"
    aither_home = tmp_path / "user_home"
    home.mkdir()
    aither_home.mkdir()
    env = _isolated_env(home, aither_home)

    with _MockOpenAIServer(reply="STREAM_JSON_OK", stream_mode=True) as srv:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "aither_cli.main",
                "chat",
                "--oneshot",
                "--format",
                "stream-json",
                "-q",
                "ping",
                "--base-url",
                srv.base_url,
                "-m",
                "mock-m",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc.returncode == 0, f"rc={proc.returncode} out={proc.stdout!r} err={proc.stderr!r}"
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        assert events[0]["type"] == "system" and events[0]["subtype"] == "init"
        assert "".join(e["text"] for e in events if e["type"] == "text") == "STREAM_JSON_OK"
        assert events[-1]["type"] == "result" and events[-1]["exit_code"] == 0
        assert events[-1]["text"] == "STREAM_JSON_OK"

    with _MockOpenAIServer(reply="", status_code=503) as srv_err:
        proc_err = subprocess.run(
            [
                sys.executable,
                "-m",
                "aither_cli.main",
                "chat",
                "--oneshot",
                "--format",
                "stream-json",
                "-q",
                "ping",
                "--base-url",
                srv_err.base_url,
                "-m",
                "mock-m",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert proc_err.returncode == 1
        err_events = [json.loads(line) for line in proc_err.stdout.splitlines() if line.strip()]
        assert err_events[0]["type"] == "system"
        assert err_events[-1]["type"] == "result" and err_events[-1]["exit_code"] == 1
        assert "503" in err_events[-1].get("error", "")


def test_oneshot_origin_matched_bearer_fallback_and_corrupt_json_resilience(tmp_path):
    home = tmp_path / "tui_home"
    aither_home = tmp_path / "user_home"
    home.mkdir()
    aither_home.mkdir()
    env = _isolated_env(home, aither_home)
    secret_tok = "tok_unit_origin_secret_42"

    with _MockOpenAIServer(reply="ORIGIN_OK") as srv_aither, _MockOpenAIServer(reply="TP_OK") as srv_other:
        dot_aither = aither_home / ".aither"
        dot_aither.mkdir(parents=True, exist_ok=True)
        (dot_aither / "auth.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "active_profile": "127.0.0.1::tnt_unit",
                    "profiles": {
                        "127.0.0.1::tnt_unit": {
                            "access_token": secret_tok,
                            "api_url": srv_aither.base_url.removesuffix("/v1"),
                            "gateway_inference_url": srv_aither.base_url,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        (dot_aither / "config.json").write_text(
            json.dumps(
                {
                    "api_key": secret_tok,
                    "inference_url": srv_aither.base_url,
                    "gateway_inference_url": srv_aither.base_url,
                }
            ),
            encoding="utf-8",
        )
        (home / "config.yaml").write_text(
            f"model:\n  provider: custom\n  base_url: {srv_aither.base_url}\n  default: aither-orchestrator\n",
            encoding="utf-8",
        )

        # 1. tui/config.yaml without api_key receives Bearer token
        p1 = subprocess.run(
            [sys.executable, "-m", "aither_cli.main", "chat", "--oneshot", "-q", "hi", "-m", "aither-orchestrator"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert p1.returncode == 0, p1.stderr + p1.stdout
        assert srv_aither.headers_seen[-1].get("authorization") == f"Bearer {secret_tok}"

        # 2. Explicit --base-url matching configured origin receives Bearer token
        p2 = subprocess.run(
            [
                sys.executable,
                "-m",
                "aither_cli.main",
                "chat",
                "--oneshot",
                "-q",
                "hi",
                "--base-url",
                srv_aither.base_url,
                "-m",
                "aither-orchestrator",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert p2.returncode == 0, p2.stderr + p2.stdout
        assert srv_aither.headers_seen[-1].get("authorization") == f"Bearer {secret_tok}"

        # 3. Unrelated --base-url (different port) NEVER receives Bearer token
        p3 = subprocess.run(
            [
                sys.executable,
                "-m",
                "aither_cli.main",
                "chat",
                "--oneshot",
                "-q",
                "hi",
                "--base-url",
                srv_other.base_url,
                "-m",
                "other-m",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert p3.returncode == 0, p3.stderr + p3.stdout
        assert secret_tok not in srv_other.headers_seen[-1].get("authorization", "")

        # 4. Corrupt auth.json & config.json do not crash with JSONDecodeError
        (dot_aither / "auth.json").write_text("{bad", encoding="utf-8")
        (dot_aither / "config.json").write_text("[1,2]", encoding="utf-8")
        p4 = subprocess.run(
            [
                sys.executable,
                "-m",
                "aither_cli.main",
                "chat",
                "--oneshot",
                "-q",
                "hi",
                "--base-url",
                srv_other.base_url,
                "-m",
                "other-m",
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert p4.returncode == 0, p4.stderr + p4.stdout
        assert "Traceback" not in p4.stderr

