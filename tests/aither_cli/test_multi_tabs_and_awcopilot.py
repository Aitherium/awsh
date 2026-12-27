"""Unit tests for in-session multi-tab bar, multi-session manager, and awcopilot bridge."""

from __future__ import annotations

import os
import queue
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from aither_cli import awcopilot_bridge as bridge
from aither_cli.cli_tabs import (
    TabSessionManager,
    get_tab_manager,
    handle_copilot_command,
    handle_sessions_command,
    handle_tab_command,
    tab_bar_fragments,
)
from aither_cli.commands import resolve_command


class _FakeDB:
    def __init__(self) -> None:
        self.sessions: dict[str, dict] = {}

    def create_session(self, session_id: str, **kwargs) -> None:
        self.sessions[session_id] = {"id": session_id, "title": kwargs.get("title", ""), **kwargs}

    def get_session(self, session_id: str) -> dict | None:
        return self.sessions.get(session_id)

    def set_session_title(self, session_id: str, title: str) -> None:
        self.sessions.setdefault(session_id, {"id": session_id})["title"] = title


class _FakeCLI:
    def __init__(self) -> None:
        self.session_id = "sess_001"
        self.model = "gemini-4-neon"
        self.conversation_history: list[dict] = []
        self._agent_running = False
        self._session_db = _FakeDB()
        self._session_db.create_session("sess_001", title="Main")
        self._cockpit_pinned_ids: list[str] = []
        self._pending_input: queue.Queue = queue.Queue()
        self._next_num = 2
        self.resumed_calls: list[str] = []
        self.agent = None

    def new_session(self, silent: bool = False, title: str | None = None) -> None:
        self.session_id = f"sess_{self._next_num:03d}"
        self._next_num += 1
        self.conversation_history = []
        self._session_db.create_session(self.session_id, title=title or "")

    def _handle_resume_command(self, cmd: str) -> None:
        target = cmd.split(None, 1)[1].strip()
        self.resumed_calls.append(target)
        self.session_id = target

    def _get_tui_terminal_width(self) -> int:
        return 140

    def _status_bar_display_width(self, text: str) -> int:
        return len(text)

    def _invalidate(self, min_interval: float = 0.0) -> None:
        pass


def test_commands_registry_exposes_tab_sessions_and_copilot() -> None:
    assert resolve_command("tab").name == "tab"
    assert resolve_command("tabs").name == "tab"
    assert resolve_command("sessions").name == "sessions"
    assert resolve_command("copilot").name == "copilot"
    assert resolve_command("awcopilot").name == "copilot"
    assert resolve_command("cockpit").name == "cockpit"


def test_tab_manager_lifecycle_new_switch_cycle_rename_close(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    cli = _FakeCLI()
    mgr = get_tab_manager(cli)
    assert len(mgr.tabs) == 1
    assert mgr.tabs[0].session_id == "sess_001"

    ok, msg = mgr.new_tab(title="Research")
    assert ok, msg
    assert len(mgr.tabs) == 2
    assert cli.session_id == "sess_002"
    assert mgr.active_index() == 1
    assert set(cli._cockpit_pinned_ids) >= {"sess_001", "sess_002"}

    # Switch back by 1-based tab number
    ok, msg = mgr.switch_tab(1)
    assert ok, msg
    assert cli.session_id == "sess_001"
    assert mgr.active_index() == 0

    # Cycle forward wraps cleanly
    ok, _ = mgr.cycle_tab(1)
    assert ok and cli.session_id == "sess_002"
    ok, _ = mgr.cycle_tab(1)
    assert ok and cli.session_id == "sess_001"

    # Rename active tab
    ok, _ = mgr.rename_active_tab("Infra Cutover")
    assert ok
    assert mgr.tabs[0].title == "Infra Cutover"
    assert cli._session_db.get_session("sess_001")["title"] == "Infra Cutover"

    # Switch by partial title
    ok, _ = mgr.switch_tab("research")
    assert ok and cli.session_id == "sess_002"

    # Close active tab switches to neighbor first
    ok, _ = mgr.close_tab()
    assert ok
    assert len(mgr.tabs) == 1
    assert cli.session_id == "sess_001"

    # Cannot close the last tab
    ok, msg = mgr.close_tab()
    assert not ok
    assert "last tab" in msg.lower()

    # Busy guard prevents mid-turn switch
    cli._agent_running = True
    ok, msg = mgr.new_tab()
    assert not ok
    assert "running" in msg.lower()


def test_tab_bar_fragments_render_tabs_and_copilot_pill(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    cli = _FakeCLI()
    mgr = get_tab_manager(cli)
    mgr.new_tab(title="Worker")

    snap = bridge.CopilotSnapshot(
        router_online=True,
        router_url="http://127.0.0.1:8150",
        preset="hybrid-deepseek-neon",
        exec_mode="chat",
        workflow_id="coding",
        saved_vs_copilot_usd=99.12,
        harness_online=True,
        harness_sessions=3,
    )
    with patch("aither_cli.cli_tabs.get_cached_copilot_snapshot", return_value=snap):
        frags = tab_bar_fragments(cli)

    joined = "".join(f[1] for f in frags)
    assert "1:Main" in joined
    assert "2:Worker" in joined
    assert "[+]" in joined
    assert "Hybrid" in joined
    assert "$99 saved" in joined
    assert "Ctrl+O cockpit (3)" in joined
    # Clickable handlers attached to tab chips, [+], copilot pill, and cockpit
    clickable = [f for f in frags if len(f) == 3 and callable(f[2])]
    assert len(clickable) >= 4


def test_awsh_session_publish_list_and_inbox_steering(tmp_path) -> None:
    p = bridge.publish_awsh_session(
        session_id="sess_live_42",
        title="Cutover Run",
        cwd=str(tmp_path),
        model="gemini-4-neon",
        status="busy",
        tabs=[{"index": 1, "id": "sess_live_42", "title": "Cutover Run", "active": True}],
        copilot_preset="hybrid-deepseek-neon",
        copilot_mode="chat",
        workflow_id="coding",
        pid=os.getpid(),
        aither_home=tmp_path,
    )
    assert p is not None and p.is_file()

    # Stale dead-PID session gets pruned
    bridge.publish_awsh_session(
        session_id="sess_dead_99",
        title="Ghost",
        pid=99999999,
        aither_home=tmp_path,
    )
    live = bridge.list_awsh_sessions(aither_home=tmp_path, prune_dead=True)
    assert [s["id"] for s in live] == ["sess_live_42"]
    assert live[0]["copilotPreset"] == "hybrid-deepseek-neon"

    # Steer via inbox + drain
    ok, _ = bridge.send_to_awsh_session("sess_live_42", "check blog cutover", sender="awcopilot", aither_home=tmp_path)
    assert ok
    msgs = bridge.drain_awsh_inbox("sess_live_42", aither_home=tmp_path)
    assert len(msgs) == 1
    assert msgs[0]["text"] == "check blog cutover"
    assert msgs[0]["sender"] == "awcopilot"
    # Second drain is empty
    assert bridge.drain_awsh_inbox("sess_live_42", aither_home=tmp_path) == []

    bridge.unpublish_awsh_session("sess_live_42", aither_home=tmp_path)
    assert bridge.list_awsh_sessions(aither_home=tmp_path) == []


def test_copilot_preset_mode_and_slash_commands(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    cli = _FakeCLI()

    ok, msg = bridge.set_copilot_exec_mode("codefix", aither_home=tmp_path)
    assert ok and "CodeFix" in msg

    with patch.object(bridge, "_router_request", return_value=(200, {"ok": True}, "http://127.0.0.1:8150")):
        ok, msg = bridge.set_copilot_preset("sovereign", aither_home=tmp_path)
        assert ok and "Sovereign $0" in msg

    with patch("aither_cli.cli_tabs.fetch_copilot_snapshot", return_value=bridge.CopilotSnapshot(
        router_online=True,
        router_url="http://127.0.0.1:8150",
        preset="sovereign",
        exec_mode="code_fix",
        workflow_id="coding",
        runs=24,
        saved_vs_copilot_usd=99.12,
        local_share_pct=100.0,
        ignis_pass_rate=91.7,
    )):
        handle_copilot_command(cli, "/copilot status")
    out = capsys.readouterr().out
    assert "Sovereign $0" in out
    assert "CodeFix" in out
    assert "$99.12 saved" in out

    handle_tab_command(cli, "/tab new Build")
    out = capsys.readouterr().out
    assert "Opened tab [2] Build" in out

    with patch("aither_cli.awdesk_bridge.fetch_unified_sessions", return_value=[]):
        handle_sessions_command(cli, "/sessions")
    out = capsys.readouterr().out
    assert "Multi-Session Manager" in out
    assert "Build" in out


def test_single_tab_keeps_tab_1_label_across_repeated_renders(monkeypatch):
    from types import SimpleNamespace
    from aither_cli.cli_tabs import get_tab_manager, tab_bar_fragments

    monkeypatch.setattr("aither_cli.cli_tabs.publish_awsh_session", lambda *a, **k: True)
    cli = SimpleNamespace(
        session_id="fresh-sess-1",
        model="gemini-4-hydrogen",
        _status_bar_visible=True,
        _modern_layout=True,
        _agent_running=False,
    )
    mgr = get_tab_manager(cli)
    frags = tab_bar_fragments(cli)
    text = "".join(str(frag[1]) for frag in frags if len(frag) >= 2)
    assert mgr.tabs[0].title == "Tab 1"
    assert "1:Tab 1" in text and "1:Tab 2" not in text


@pytest.mark.parametrize(
    "remote_url",
    [
        "https://api.example.com/v1/fusion/policy",
        "https://router.evil-test.example:8443/v1/fusion/policy",
        "HTTPS://api.example.com/v1/fusion/policy",
        "https://127.0.0.1.evil.example/v1/fusion/policy",
        "https://localhost.evil.com/v1/fusion/policy",
        "https://127.0.0.1.nip.io/v1/fusion/policy",
        "https://evil-localhost.com/v1/fusion/policy",
        "https://localhost./v1/fusion/policy",
        "https://127.0.0.1@evil.example/v1/fusion/policy",
        "https://100.64.0.1:8150/v1/fusion/policy",
        "https://192.168.1.10:8150/v1/fusion/policy",
        "https://[::ffff:127.0.0.1]:8150/v1/fusion/policy",
        "https://[::1]@evil.example:8150/v1/fusion/policy",
        "https://[invalid:8150/v1/fusion/policy",
        "https://",
    ],
)
def test_awcopilot_bridge_enforces_strict_tls_for_non_loopback_https(remote_url: str, monkeypatch) -> None:
    import ssl

    monkeypatch.delenv("AITHER_VERIFY_INTERNAL_TLS", raising=False)
    ctx = bridge._ssl_context_for_url(remote_url)
    assert ctx is not None
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    # Calling _ssl_context_for_loopback directly with a non-loopback or malformed URL also fails closed.
    ctx_direct = bridge._ssl_context_for_loopback(remote_url)
    assert ctx_direct.verify_mode == ssl.CERT_REQUIRED
    assert ctx_direct.check_hostname is True


def test_awcopilot_bridge_rejects_ipv4_mapped_ipv6_loopback() -> None:
    assert bridge._is_loopback_host("::ffff:127.0.0.1") is False
    assert bridge._is_loopback_host("[::ffff:127.0.0.1]") is False
    assert bridge._is_loopback_host("127.0.0.1") is True
    assert bridge._is_loopback_host("localhost") is True
    assert bridge._is_loopback_host("::1") is True
    assert bridge._is_loopback_host("[::1]") is True


@pytest.mark.parametrize(
    "router_url",
    [
        "https://localhost.evil.com",
        "https://[::ffff:127.0.0.1]:8150",
    ],
)
def test_awcopilot_bridge_router_request_passes_strict_tls_for_remote_url(
    router_url: str,
    monkeypatch,
) -> None:
    import ssl

    monkeypatch.delenv("AITHER_VERIFY_INTERNAL_TLS", raising=False)
    monkeypatch.setenv("AITHER_ROUTER_URL", router_url)
    monkeypatch.delenv("AWROUTER_URL", raising=False)

    observed: list[tuple[str, object]] = []

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return b'{"ok": true}'

    def _fake_urlopen(req, timeout=None, context=None):
        observed.append((req.full_url, context))
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        status, data, base = bridge._router_request("/v1/fusion/policy")

    assert status == 200
    assert data == {"ok": True}
    assert base == router_url
    assert len(observed) == 1
    ctx = observed[0][1]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


@pytest.mark.parametrize(
    "malformed_url",
    [
        "https://[::1]@evil.example:8150",
        "https://[invalid:8150",
    ],
)
def test_awcopilot_bridge_router_request_handles_malformed_ipv6_url_without_crash(
    malformed_url: str,
    monkeypatch,
) -> None:
    import ssl

    monkeypatch.delenv("AITHER_VERIFY_INTERNAL_TLS", raising=False)
    monkeypatch.setenv("AITHER_ROUTER_URL", malformed_url)
    monkeypatch.delenv("AWROUTER_URL", raising=False)

    observed: list[tuple[str, object]] = []

    def _fail_urlopen(req, timeout=None, context=None):
        observed.append((req.full_url, context))
        raise OSError("refused")

    with patch("urllib.request.urlopen", side_effect=_fail_urlopen):
        status, data, base = bridge._router_request("/v1/fusion/policy")

    assert (status, data, base) == (0, None, "")
    for seen_url, ctx in observed:
        if seen_url.startswith(malformed_url):
            assert isinstance(ctx, ssl.SSLContext)
            assert ctx.verify_mode == ssl.CERT_REQUIRED
            assert ctx.check_hostname is True


@pytest.mark.parametrize(
    "loopback_url",
    [
        "https://127.0.0.1:8150/v1/fusion/policy",
        "https://localhost:8150/v1/fusion/policy",
        "https://LOCALHOST:8150/v1/fusion/policy",
        "https://[::1]:8150/v1/fusion/policy",
    ],
)
def test_awcopilot_bridge_loopback_tls_and_strict_override(loopback_url: str, monkeypatch) -> None:
    import ssl

    monkeypatch.delenv("AITHER_VERIFY_INTERNAL_TLS", raising=False)
    ctx_relaxed = bridge._ssl_context_for_url(loopback_url)
    assert ctx_relaxed is not None
    assert ctx_relaxed.verify_mode == ssl.CERT_NONE
    assert ctx_relaxed.check_hostname is False

    monkeypatch.setenv("AITHER_VERIFY_INTERNAL_TLS", "1")
    ctx_strict = bridge._ssl_context_for_url(loopback_url)
    assert ctx_strict is not None
    assert ctx_strict.verify_mode == ssl.CERT_REQUIRED
    assert ctx_strict.check_hostname is True


def test_awcopilot_bridge_plain_http_passes_no_ssl_context() -> None:
    assert bridge._ssl_context_for_url("http://127.0.0.1:8150/v1/fusion/policy") is None
    assert bridge._ssl_context_for_url("http://api.example.com/v1/fusion/policy") is None


def test_awcopilot_preset_cycle_starts_with_byok_starter_and_wraps(tmp_path) -> None:
    import json

    assert bridge.COPILOT_PRESET_CYCLE[0] == "byok-starter"

    with patch.object(bridge, "_router_request", return_value=(0, None, "")):
        ok, nxt, msg = bridge.cycle_copilot_preset(current="unknown-preset", aither_home=tmp_path)
        assert ok, msg
        assert nxt == "byok-starter"

        runtime = json.loads((tmp_path / "copilot_runtime.json").read_text(encoding="utf-8"))
        assert runtime["fusion_preset"] == "byok-starter"

        cur = nxt
        visited = [cur]
        for _ in range(len(bridge.COPILOT_PRESET_CYCLE)):
            ok, cur, msg = bridge.cycle_copilot_preset(current=cur, aither_home=tmp_path)
            assert ok, msg
            visited.append(cur)

    assert visited[:-1] == list(bridge.COPILOT_PRESET_CYCLE)
    assert visited[-1] == "byok-starter"

