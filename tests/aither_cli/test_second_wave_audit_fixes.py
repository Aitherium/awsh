"""Regression tests for Second Wave audit findings in Aitherium/awsh (v4.6.8).

Covers:
  - P0-4: No silent cloud failover to mcp.aitherium.com when a local endpoint is configured & down;
          AITHER_OFFLINE=1 enforced across oneshot, runtime_provider, and aither_connect;
          stale hosted tui/config.yaml overridden/synced when config.json points to a local server.
  - P2-5: Explicitly saved local inference_url in config.json beats generic port discovery.
  - P1-3 / B4: Tool-needing prompts bypass zero-tool direct HTTP oneshot; filesystem-root writes
               like `/path3.txt` are refused; relative writes anchor to CWD; unresolved failed
               file mutations return non-zero exit codes in oneshot & chat -q.
  - P1-6 / C5: `uv tool` installs are detected cleanly (not "managed by unknown"), dry-run reports
               `uv tool uninstall` + shell rc + caches + data, and full uninstall runs
               `uv tool uninstall` and cleans AITHER_* shell rc lines & symlinks.
  - P1-9 / C2: Small-context (<= 8K) models bound compaction timeouts/tokens, fall back cleanly
               to compact deterministic summaries, and never hit infinite "would grow" refusals.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import threading
from types import SimpleNamespace

import pytest


class _StubModelServer:
    """Minimal loopback OpenAI-compatible server for tests."""

    def __init__(self, model_id: str = "stub-local-model", reply: str = "LOCAL_OK") -> None:
        self.model_id = model_id
        self.reply = reply
        self.hits: list[str] = []
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                outer.hits.append(f"GET {self.path}")
                if self.path.rstrip("/") in ("/v1/models", "/models"):
                    body = json.dumps({"object": "list", "data": [{"id": outer.model_id}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                outer.hits.append(f"POST {self.path}")
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                body = json.dumps({
                    "id": "cmpl-1",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": outer.reply}}],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._srv.server_port}/v1"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._srv.shutdown()
        self._srv.server_close()
        self._thread.join(timeout=2)


def _unused_loopback_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _base_oneshot_args(**overrides) -> SimpleNamespace:
    defaults = dict(
        oneshot="say hi",
        oneshot_exit=False,
        query=None,
        q=None,
        prompt=None,
        quiet=False,
        base_url=None,
        api_key=None,
        provider=None,
        model=None,
        usage_file=None,
        output_format="text",
        allow_cloud_fallback=False,
        yolo=False,
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# P0-4 & P2-5: Privacy, AITHER_OFFLINE=1, saved local priority, config sync
# ---------------------------------------------------------------------------


def test_p0_4_dead_local_config_fails_closed_without_touching_mcp_aitherium(tmp_path, monkeypatch):
    from aither_cli import oneshot_http

    user_home = tmp_path / "home"
    tui_home = user_home / ".aither" / "tui"
    tui_home.mkdir(parents=True)
    dead_url = f"http://127.0.0.1:{_unused_loopback_port()}/v1"
    (user_home / ".aither" / "config.json").write_text(
        json.dumps({"inference_url": dead_url, "default_model": "bonsai-local"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.setenv("AITHER_HOME", str(tui_home))
    monkeypatch.delenv("AITHER_OFFLINE", raising=False)
    monkeypatch.delenv("AITHER_TEST_ISOLATION", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("AITHER_ALLOW_CLOUD_FALLBACK", raising=False)

    probed_urls: list[str] = []

    def _spy_probe(url: str, api_key: str = "", timeout: float = 1.5):
        probed_urls.append(url)
        return False, []

    monkeypatch.setattr(oneshot_http, "_probe_models", _spy_probe)

    with pytest.raises(oneshot_http.OneshotDirectError) as excinfo:
        oneshot_http.resolve_oneshot_http_target(_base_oneshot_args())

    msg = str(excinfo.value)
    assert dead_url in msg
    assert "--allow-cloud-fallback" in msg
    assert not any("mcp.aitherium.com" in u for u in probed_urls), f"Leaked probe to cloud: {probed_urls}"


def test_p0_4_aither_offline_blocks_untouched_hosted_config_json_and_yaml(tmp_path, monkeypatch):
    from aither_cli import oneshot_http
    from aither_cli.auth import AuthError
    from aither_cli.runtime_provider import resolve_runtime_provider

    user_home = tmp_path / "home"
    tui_home = user_home / ".aither" / "tui"
    tui_home.mkdir(parents=True)
    (user_home / ".aither" / "config.json").write_text(
        json.dumps({"inference_url": "https://mcp.aitherium.com/v1"}),
        encoding="utf-8",
    )
    (tui_home / "config.yaml").write_text(
        "model:\n  provider: custom\n  base_url: https://mcp.aitherium.com/v1\n  default: aitherbits-4b-v2\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Path, "home", lambda: user_home)
    monkeypatch.setenv("AITHER_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_OFFLINE", "1")
    monkeypatch.setenv("AITHER_TEST_ISOLATION", "1")

    probed_urls: list[str] = []
    monkeypatch.setattr(oneshot_http, "_probe_models", lambda u, **kw: (probed_urls.append(u) or False, []))

    # 1. Direct oneshot must refuse hosted config.json + config.yaml under AITHER_OFFLINE=1
    with pytest.raises(oneshot_http.OneshotDirectError) as excinfo:
        oneshot_http.resolve_oneshot_http_target(_base_oneshot_args())
    assert "AITHER_OFFLINE=1" in str(excinfo.value)
    assert not any("mcp.aitherium.com" in u for u in probed_urls)

    # 2. Explicit --base-url to public host must also be refused under AITHER_OFFLINE=1
    with pytest.raises(oneshot_http.OneshotDirectError) as excinfo2:
        oneshot_http.resolve_oneshot_http_target(_base_oneshot_args(base_url="https://mcp.aitherium.com/v1"))
    assert "AITHER_OFFLINE=1" in str(excinfo2.value)

    # 3. Gateway/session runtime_provider must also refuse hosted config.yaml under AITHER_OFFLINE=1
    with pytest.raises(AuthError) as excinfo3:
        resolve_runtime_provider(requested="custom")
    assert excinfo3.value.code == "offline_mode_blocked"


def test_p2_5_saved_local_inference_url_wins_over_port_scan(tmp_path, monkeypatch):
    from aither_cli import oneshot_http

    user_home = tmp_path / "home"
    tui_home = user_home / ".aither" / "tui"
    tui_home.mkdir(parents=True)

    with _StubModelServer(model_id="saved-18501-model") as saved_srv:
        (user_home / ".aither" / "config.json").write_text(
            json.dumps({"inference_url": saved_srv.base_url}),
            encoding="utf-8",
        )
        monkeypatch.setattr(Path, "home", lambda: user_home)
        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.delenv("AITHER_TEST_ISOLATION", raising=False)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.delenv("AITHER_OFFLINE", raising=False)

        # Even if generic port discovery claims :8090 is live, saved_srv MUST win!
        fake_8090 = SimpleNamespace(
            slug="llamacpp",
            base_url="http://127.0.0.1:8090/v1",
            models=["wrong-8090-model"],
        )
        monkeypatch.setattr(
            "aither_cli.local_discovery.discover_live_local_endpoints",
            lambda **kw: [fake_8090],
        )

        target = oneshot_http.resolve_oneshot_http_target(_base_oneshot_args())
        assert target is not None
        assert target["base_url"] == saved_srv.base_url
        assert target["model"] == "saved-18501-model"


def test_p0_4_config_json_local_overrides_stale_hosted_tui_config_yaml(tmp_path, monkeypatch):
    from aither_cli import oneshot_http
    from aither_cli.aither_connect import auto_connect_from_aither_auth
    from aither_cli.runtime_provider import resolve_runtime_provider

    user_home = tmp_path / "home"
    tui_home = user_home / ".aither" / "tui"
    tui_home.mkdir(parents=True)

    # Simulate installer/first-turn leaving hosted URL in tui/config.yaml, then user edits config.json
    (tui_home / "config.yaml").write_text(
        "model:\n  provider: custom\n  base_url: https://mcp.aitherium.com/v1\n  default: aitherbits-4b-v2\n",
        encoding="utf-8",
    )

    with _StubModelServer(model_id="local-bonsai-2b") as local_srv:
        (user_home / ".aither" / "config.json").write_text(
            json.dumps({"inference_url": local_srv.base_url, "default_model": "local-bonsai-2b"}),
            encoding="utf-8",
        )
        monkeypatch.setattr(Path, "home", lambda: user_home)
        monkeypatch.setenv("AITHER_HOME", str(tui_home))
        monkeypatch.setenv("AITHER_TEST_ISOLATION", "1")
        monkeypatch.delenv("AITHER_OFFLINE", raising=False)

        # 1. Oneshot routes to local_srv instead of stale mcp.aitherium.com
        target = oneshot_http.resolve_oneshot_http_target(_base_oneshot_args())
        assert target is not None
        assert target["base_url"] == local_srv.base_url

        # 2. Gateway runtime_provider also routes to local_srv
        rt = resolve_runtime_provider(requested="custom")
        assert rt["base_url"] == local_srv.base_url

        # 3. auto_connect_from_aither_auth syncs tui/config.yaml to local_srv
        monkeypatch.setattr("aither_cli.local_discovery.discover_live_local_endpoints", lambda **kw: [])
        assert auto_connect_from_aither_auth(quiet=True) is True
        updated_yaml = (tui_home / "config.yaml").read_text(encoding="utf-8")
        assert local_srv.base_url in updated_yaml
        assert "mcp.aitherium.com" not in updated_yaml


# ---------------------------------------------------------------------------
# P1-3 / B4: Honest tool turns, relative paths, root-write guard, exit codes
# ---------------------------------------------------------------------------


def test_p1_3_direct_http_oneshot_never_hijacks_file_or_shell_prompts(tmp_path, monkeypatch):
    from aither_cli import oneshot_http

    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.setattr(oneshot_http, "_ready_gateway_exists", lambda: False)

    # File/shell prompts MUST NOT go to zero-tool direct HTTP
    for prompt in (
        "Create a file named out1.txt with content hello",
        "Write hello world to notes.md in the current directory",
        "Run git status",
        "Use execute_code to print 2+2",
    ):
        args = _base_oneshot_args(oneshot=prompt, base_url="http://127.0.0.1:8090/v1")
        assert oneshot_http.should_use_direct_http_oneshot(args) is False, f"should route to agent loop: {prompt!r}"

    # --yolo explicitly asks for tool execution approval bypass -> never direct HTTP
    assert oneshot_http.should_use_direct_http_oneshot(
        _base_oneshot_args(oneshot="say hi", base_url="http://127.0.0.1:8090/v1", yolo=True)
    ) is False

    # Plain Q&A still uses fast direct HTTP
    assert oneshot_http.should_use_direct_http_oneshot(
        _base_oneshot_args(oneshot="say hi", base_url="http://127.0.0.1:8090/v1")
    ) is True


def test_b4_refuses_posix_filesystem_root_writes_and_anchors_relative_to_cwd(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX root-write guard test")

    from tools.file_tools_write_guards import _check_sensitive_path
    from terminal_backends.workspace_paths import _resolve_path_for_task

    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    monkeypatch.delenv("TERMINAL_CWD", raising=False)

    # Leading-slash typo targeting POSIX `/` must be refused with a helpful relative suggestion
    err = _check_sensitive_path("/path3.txt", task_id="test-b4-root")
    assert err is not None
    assert "filesystem root" in err
    assert "path3.txt" in err

    # Relative path resolves cleanly inside CWD and is allowed
    resolved = _resolve_path_for_task("path3.txt", task_id="test-b4-root")
    assert resolved == (work_dir / "path3.txt").resolve()
    assert _check_sensitive_path("path3.txt", task_id="test-b4-root") is None

    # Normal paths under /tmp/... are NOT blocked by the root guard
    tmp_file = work_dir / "nested.txt"
    assert _check_sensitive_path(str(tmp_file), task_id="test-b4-root") is None


def test_b4_failed_file_mutations_produce_nonzero_exit_codes():
    from aither_cli.oneshot import _oneshot_exit_code
    from aither_cli.turn_exit import turn_exit_code
    from agent.turn_explainers import TurnExplainersMixin

    failed_result = {
        "completed": True,
        "failed": False,
        "interrupted": False,
        "failed_file_mutations": ["/ts2.txt"],
    }
    assert _oneshot_exit_code("File created at /ts2.txt", failed_result) == 2
    assert turn_exit_code(failed_result, kanban_worker=False) == 1

    # Self-correction: failed `/ts2.txt` cleared once `ts2.txt` lands in CWD
    class _Dummy(TurnExplainersMixin):
        pass

    agent = _Dummy()
    agent._turn_failed_file_mutations = {}
    agent._turn_file_mutation_paths = set()
    agent._checkpoint_mgr = None
    agent._record_file_mutation_result(
        "write_file", {"path": "/ts2.txt"}, json.dumps({"error": "Refusing to write directly to filesystem root"}), True
    )
    assert "/ts2.txt" in agent._turn_failed_file_mutations

    agent._record_file_mutation_result(
        "write_file",
        {"path": "ts2.txt"},
        json.dumps({"bytes_written": 5, "resolved_path": "/tmp/work/ts2.txt", "files_modified": ["/tmp/work/ts2.txt"]}),
        False,
    )
    assert agent._turn_failed_file_mutations == {}


# ---------------------------------------------------------------------------
# P1-6 / C5: Complete uv tool detection and uninstall
# ---------------------------------------------------------------------------


def test_p1_6_uv_tool_install_detected_and_uninstalled_cleanly(tmp_path, monkeypatch, capsys):
    from aither_cli import steward, uninstall as un

    fake_home = tmp_path / "home"
    uv_pkg_root = fake_home / ".local" / "share" / "uv" / "tools" / "awsh-tui" / "lib" / "python3.13" / "site-packages"
    uv_pkg_root.mkdir(parents=True)
    aither_home = fake_home / ".aither" / "tui"
    aither_home.mkdir(parents=True)
    (aither_home / "config.yaml").write_text("_config_version: 12\n", encoding="utf-8")
    cache_dir = fake_home / ".cache" / "aither"
    cache_dir.mkdir(parents=True)
    (cache_dir / "junk.txt").write_text("x", encoding="utf-8")
    bashrc = fake_home / ".bashrc"
    bashrc.write_text(
        "# normal line\nexport FOO=bar\n# Aither installer\nexport PATH=\"$HOME/.aither/bin:$PATH\"\nexport AITHER_HOME=\"$HOME/.aither/tui\"\nexport AITHER_OFFLINE=1\n",
        encoding="utf-8",
    )
    local_bin = fake_home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    uv_bin_target = fake_home / ".local" / "share" / "uv" / "tools" / "awsh-tui" / "bin" / "awsh"
    awsh_link = local_bin / "awsh"
    awsh_link.symlink_to(uv_bin_target)  # dangling symlink pointing into uv tool

    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setattr(un, "get_project_root", lambda: uv_pkg_root)
    monkeypatch.setattr(un, "get_aither_home", lambda: aither_home)
    monkeypatch.setattr(un, "uninstall_gateway_service", lambda: False)
    import aither_cli.gui_uninstall as gu
    monkeypatch.setattr(gu, "desktop_userdata_dir", lambda: tmp_path / "no-userdata")
    monkeypatch.setattr(gu, "uninstall_gui", lambda *_a, **_k: False)

    # 1. Classification is STEWARD_UV, never "unknown", and code_removal_refusal allows uninstall
    assert steward.detect_uv_tool_install(uv_pkg_root) == "awsh-tui"
    assert steward.sealed_steward(uv_pkg_root) == steward.STEWARD_UV
    assert un.code_removal_refusal() is None

    # 2. Dry-run succeeds without SystemExit(1) and accurately reports uv tool uninstall + rc + cache + data
    un.run_uninstall(SimpleNamespace(yes=False, full=True, dry_run=True))
    dry_out = capsys.readouterr().out
    assert "uv tool uninstall awsh-tui" in dry_out
    assert str(bashrc) in dry_out
    assert str(cache_dir) in dry_out
    assert str(aither_home) in dry_out
    assert "managed by unknown" not in dry_out

    # 3. Full uninstall runs `uv tool uninstall awsh-tui`, cleans .bashrc AITHER_* lines, symlinks, cache, and home
    uv_calls: list[list[str]] = []
    monkeypatch.setattr(un, "_find_uv_binary", lambda: "/usr/bin/uv")
    monkeypatch.setattr(
        un.subprocess,
        "run",
        lambda cmd, **kw: (uv_calls.append(list(cmd)) or SimpleNamespace(returncode=0, stdout="", stderr="")),
    )

    un.run_uninstall(SimpleNamespace(yes=True, full=True, dry_run=False))
    assert any(cmd == ["/usr/bin/uv", "tool", "uninstall", "awsh-tui"] for cmd in uv_calls)
    assert not aither_home.exists()
    assert not cache_dir.exists()
    assert not awsh_link.is_symlink()
    rc_after = bashrc.read_text(encoding="utf-8")
    assert "export FOO=bar" in rc_after
    assert "AITHER_HOME" not in rc_after
    assert "AITHER_OFFLINE" not in rc_after
    assert ".aither/bin" not in rc_after


# ---------------------------------------------------------------------------
# P1-9 / C2: 8K context compaction resilience
# ---------------------------------------------------------------------------


def test_p1_9_small_context_bounds_timeouts_and_salvages_without_refusal(monkeypatch):
    from agent.context_compressor import ContextCompressor, salvage_grown_transcript
    from agent.conversation_compression_deadline import resolve_context_compression_timeouts
    from agent.model_metadata import estimate_messages_tokens_rough

    # 1. Small 8K context gets bounded timeouts (not 300s / 600s)
    idle, ceiling = resolve_context_compression_timeouts({}, context_length=8192)
    assert idle <= 60.0
    assert ceiling <= 90.0

    # 2. _call_summary_llm passes bounded timeout, max_tokens, and enable_thinking=False for local 8K models
    captured_kwargs: dict = {}

    def _fake_call_llm(**kwargs):
        captured_kwargs.update(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="## Goal\nCompact summary."), finish_reason="stop")]
        )

    monkeypatch.setattr("agent.context_compressor.call_llm", _fake_call_llm)
    comp = ContextCompressor(
        model="bonsai-local",
        config_context_length=8192,
        base_url="http://127.0.0.1:8090/v1",
        provider="custom",
        quiet_mode=True,
    )
    out = comp._call_summary_llm([{"role": "system", "content": "sys"}, {"role": "user", "content": "turns"}], 0.0)
    assert "Compact summary" in out
    assert captured_kwargs["timeout"] <= 45.0
    assert captured_kwargs["max_tokens"] <= 768
    assert captured_kwargs["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False

    # 3. Non-auth summary failure on 8K falls back to deterministic summary instead of aborting
    comp._last_summary_empty_content_failure = True
    assert comp._abort_on_summary_failure({}, 4, None) is False

    # 4. Oversized candidate that would previously trigger "Compression refused" is deterministically
    #    trimmed strictly under budget while preserving the code word from turn 1 and latest user turn!
    original = [
        {"role": "system", "content": "You are a concise assistant."},
        {"role": "user", "content": "Remember the secret codeword: FALCON-9421."},
        {"role": "assistant", "content": "Acknowledged. " + ("detail " * 600)},
        {"role": "user", "content": "Turn 2 filler: " + ("alpha " * 600)},
        {"role": "assistant", "content": "Reply 2: " + ("beta " * 600)},
        {"role": "user", "content": "Turn 3 filler: " + ("gamma " * 600)},
        {"role": "assistant", "content": "Reply 3: " + ("delta " * 600)},
        {"role": "user", "content": "What was the secret codeword?"},
    ]
    orig_tokens = estimate_messages_tokens_rough(original)
    # Candidate is larger than original (simulating bloated LLM summary + tail)
    bloated_candidate = list(original) + [
        {"role": "user", "content": "[CONTEXT COMPACTION SUMMARY]\n" + ("bloated summary " * 800)}
    ]
    salvaged = salvage_grown_transcript(original, bloated_candidate, budget=orig_tokens)
    assert salvaged is not None
    assert estimate_messages_tokens_rough(salvaged) < orig_tokens
    combined_text = "\n".join(str(m.get("content") or "") for m in salvaged)
    assert "FALCON-9421" in combined_text
    assert "What was the secret codeword?" in combined_text
