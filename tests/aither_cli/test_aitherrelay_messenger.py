"""Tests for AitherRelay AOL Messenger, Forums, DMs, and AitherChat in awsh TUI."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from aither_cli.aitherrelay_bridge import (
    AitherRelayClient,
    board_for_channel,
    load_aim_presence,
    normalize_channel,
    save_aim_presence,
    validate_id,
    validate_nick,
)
from aither_cli.cli_relay_messenger import (
    BuddyItem,
    RelayMessengerState,
    handle_aitherchat_command,
    handle_dm_command,
    handle_forum_command,
    handle_relay_command,
)
from aither_cli.commands import COMMAND_REGISTRY


class _MockRelayServer:
    """Real loopback HTTP server speaking the AitherRelay /v1 REST contract."""

    def __init__(self) -> None:
        self.channels = [
            {"name": "#general", "topic": "All hands", "here": 4},
            {"name": "#company", "topic": "Company room", "here": 3},
            {"name": "#agents", "topic": "AI staff", "here": 6},
        ]
        self.messages: dict[str, list[dict[str, Any]]] = {
            "#general": [{"nick": "alice", "content": "Morning team", "is_agent": False}],
            "#agents": [{"nick": "vera", "content": "Proposal drafted", "is_agent": True}],
        }
        self.dms: dict[str, list[dict[str, Any]]] = {
            "alice": [{"from_nick": "alice", "to_nick": "david", "content": "Can you approve Q4?", "is_agent": False}],
            "vera": [{"from_nick": "vera", "to_nick": "david", "content": "Deck ready for review", "is_agent": True}],
        }
        self.presence = {
            "users": [
                {"nick": "alice", "status": "online", "is_agent": False},
                {"nick": "bob", "status": "away", "is_agent": False},
                {"nick": "vera", "status": "online", "is_agent": True},
                {"nick": "prospero", "status": "online", "is_agent": True},
            ]
        }
        self.forum_categories = [
            {"id": "general", "name": "General", "description": "Announcements"},
            {"id": "ideas", "name": "Ideas", "description": "Workflow ideas"},
        ]
        self.forum_threads: dict[str, list[dict[str, Any]]] = {
            "general": [
                {"id": "t-1", "category_id": "general", "title": "Q4 Launch Plan", "author": "alice", "replies": 1}
            ],
            "ideas": [],
        }
        self.forum_posts: dict[str, list[dict[str, Any]]] = {
            "t-1": [
                {"id": "p-1", "thread_id": "t-1", "author": "alice", "content": "Ship sovereign desk.", "is_agent": False},
                {"id": "p-2", "thread_id": "t-1", "author": "vera", "content": "Docs synced!", "is_agent": True},
            ]
        }
        self.chat_calls: list[dict[str, Any]] = []
        self.last_presence_post: dict[str, Any] | None = None

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:
                path, _, _ = self.path.partition("?")
                if path == "/api/relay/v1/channels":
                    return self._send(200, {"channels": parent.channels})
                if path == "/api/relay/v1/presence":
                    return self._send(200, parent.presence)
                if path == "/api/relay/v1/dms/partners":
                    partners = [
                        {"nick": "alice", "online": True, "is_agent": False, "unread": 1},
                        {"nick": "vera", "online": True, "is_agent": True, "unread": 2},
                    ]
                    return self._send(200, {"partners": partners})
                if path.startswith("/api/relay/v1/dms/"):
                    partner = path.split("/")[-1]
                    return self._send(200, {"messages": parent.dms.get(partner, [])})
                if path.startswith("/api/relay/v1/channels/") and path.endswith("/messages"):
                    encoded = path.split("/")[5]
                    from urllib.parse import unquote
                    ch = unquote(encoded)
                    return self._send(200, {"messages": parent.messages.get(ch, [])})
                if path == "/api/relay/v1/forum/categories":
                    return self._send(200, {"categories": parent.forum_categories})
                if path.startswith("/api/relay/v1/forum/categories/") and path.endswith("/threads"):
                    cat = path.split("/")[6]
                    return self._send(200, {"threads": parent.forum_threads.get(cat, [])})
                if path.startswith("/api/relay/v1/forum/threads/"):
                    tid = path.split("/")[-1]
                    t = next((x for lst in parent.forum_threads.values() for x in lst if x["id"] == tid), {"id": tid, "title": tid})
                    return self._send(200, {"thread": t, "posts": parent.forum_posts.get(tid, [])})
                self._send(404, {"detail": f"not found: {path}"})

            def do_POST(self) -> None:
                path, _, _ = self.path.partition("?")
                body = self._read_json()
                if path == "/api/relay/v1/presence":
                    parent.last_presence_post = body
                    return self._send(200, {"ok": True})
                if path.startswith("/api/relay/v1/channels/") and path.endswith("/messages"):
                    from urllib.parse import unquote
                    ch = unquote(path.split("/")[5])
                    parent.messages.setdefault(ch, []).append(body)
                    return self._send(200, {"ok": True, "channel": ch})
                if path == "/api/relay/v1/dms":
                    target = body.get("to_nick", "")
                    parent.dms.setdefault(target, []).append({"from_nick": "david", **body})
                    return self._send(200, {"ok": True, "to_nick": target})
                if path == "/api/relay/v1/forum/threads":
                    cat = body["category_id"]
                    tid = f"t-{len(parent.forum_posts) + 1}"
                    thread = {"id": tid, "category_id": cat, "title": body["title"], "author": body["author"], "replies": 0}
                    parent.forum_threads.setdefault(cat, []).append(thread)
                    parent.forum_posts[tid] = [{"id": "p-init", "thread_id": tid, "author": body["author"], "content": body["content"], "is_agent": False}]
                    return self._send(200, {"id": tid, "thread": thread})
                if path.startswith("/api/relay/v1/forum/threads/") and path.endswith("/posts"):
                    tid = path.split("/")[6]
                    parent.forum_posts.setdefault(tid, []).append({"author": body["author"], "content": body["content"], "is_agent": False})
                    return self._send(200, {"ok": True})
                if path == "/v1/chat":
                    parent.chat_calls.append(body)
                    return self._send(200, {"reply": f"AitherChat heard: {body.get('message')}"})
                self._send(404, {"detail": f"not found: {path}"})

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def relay_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/relay/v1"

    @property
    def genesis_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def mock_relay():
    srv = _MockRelayServer()
    try:
        yield srv
    finally:
        srv.close()


def test_validation_guards() -> None:
    assert normalize_channel("general") == "#general"
    assert normalize_channel("#agents") == "#agents"
    assert validate_nick("@vera") == "vera"
    assert validate_id("t-1") == "t-1"
    assert board_for_channel("#awdk-forum") == "awdk"
    assert board_for_channel("#random-room") == "general"

    with pytest.raises(ValueError):
        normalize_channel("../evil")
    with pytest.raises(ValueError):
        validate_nick("alice/../../etc")
    with pytest.raises(ValueError):
        validate_id("../secret")


def test_aim_presence_persistence_and_sync(tmp_path: Path, mock_relay: _MockRelayServer) -> None:
    client = AitherRelayClient(base_url=mock_relay.relay_url, token="tok", nick="david", home=tmp_path)
    ok, saved = client.set_presence("away", "In client call")
    assert ok is True
    assert saved["status"] == "away"
    assert load_aim_presence(tmp_path)["away_message"] == "In client call"
    assert mock_relay.last_presence_post == {"nick": "david", "status": "away", "away_message": "In client call"}

    with pytest.raises(ValueError):
        save_aim_presence("invisible", home=tmp_path)


def test_buddy_snapshot_channels_dms_forums_and_aitherchat(
    tmp_path: Path, mock_relay: _MockRelayServer
) -> None:
    client = AitherRelayClient(
        base_url=mock_relay.relay_url,
        genesis_url=mock_relay.genesis_url,
        token="tok",
        nick="david",
        home=tmp_path,
    )

    state = RelayMessengerState(client)
    snap = state.refresh_buddies()
    assert snap.online is True
    assert [p["nick"] for p in snap.people] == ["alice", "bob"]
    assert {a["nick"] for a in snap.agents} == {"vera", "prospero"}
    assert any(b.kind == "aitherchat" for b in state.buddies)
    assert any(b.kind == "channel" and b.key == "#general" for b in state.buddies)
    assert any(b.kind == "dm" and b.key == "alice" for b in state.buddies)
    assert any(b.kind == "agent" and b.key == "vera" for b in state.buddies)
    assert any(b.kind == "forum" and b.key == "general" for b in state.buddies)

    # Channel send + read
    state.select_buddy(BuddyItem(kind="channel", key="#general", label="#general"))
    assert len(state.channel_messages) == 1
    ok, _ = state.submit_input("Hello from awsh!")
    assert ok is True
    assert mock_relay.messages["#general"][-1]["content"] == "Hello from awsh!"

    # Toggle Channel -> Forum board -> Create thread -> Reply -> Toggle back to Room Chat
    state.toggle_channel_forum()
    assert state.active_mode == "forum"
    assert state.active_target == "general"
    assert len(state.forum_threads) == 1
    ok, _ = state.submit_input("New SOP | Keep all data local.")
    assert ok is True
    assert len(mock_relay.forum_threads["general"]) == 2
    state.toggle_channel_forum()
    assert state.active_mode == "channel"
    assert state.active_target == "#general"

    # Human <-> Agent DM
    state.select_buddy(BuddyItem(kind="agent", key="vera", label="@vera [AI]", is_agent=True))
    assert state.active_mode == "dm"
    ok, _ = state.submit_input("Send the deck to #company")
    assert ok is True
    assert mock_relay.dms["vera"][-1]["content"] == "Send the deck to #company"

    # AitherChat
    state.select_buddy(BuddyItem(kind="aitherchat", key="aitherchat", label="AitherChat"))
    ok, reply = state.submit_input("Summarize our Q4 launch")
    assert ok is True
    assert "AitherChat heard" in reply

    # Cycle AIM status
    assert state.cycle_aim_status() == "away"
    assert "AWAY" in "\n".join(state.render_buddy_lines())


def test_slash_commands_registered_and_execute(
    tmp_path: Path, mock_relay: _MockRelayServer, capsys: pytest.CaptureFixture[str]
) -> None:
    names = {c.name for c in COMMAND_REGISTRY}
    assert {"relay", "dm", "forum", "aitherchat"}.issubset(names)
    relay_cmd = next(c for c in COMMAND_REGISTRY if c.name == "relay")
    assert "messenger" in relay_cmd.aliases
    assert "aim" in relay_cmd.aliases

    client = AitherRelayClient(
        base_url=mock_relay.relay_url,
        genesis_url=mock_relay.genesis_url,
        token="tok",
        nick="david",
        home=tmp_path,
    )

    handle_relay_command(None, "/relay status", client=client)
    handle_relay_command(None, "/relay send #general Shipping now", client=client)
    handle_dm_command(None, "/dm alice Approved!", client=client)
    handle_dm_command(None, "/dm vera Draft the memo", client=client)
    handle_forum_command(None, "/forum general", client=client)
    handle_forum_command(None, "/forum read t-1", client=client)
    handle_forum_command(None, "/forum reply t-1 Looks great!", client=client)
    handle_aitherchat_command(None, "/aitherchat Check my Q4 notes", client=client)

    out = capsys.readouterr().out
    assert "LIVE" in out
    assert "Sent to #general" in out
    assert "DM sent to @alice" in out
    assert "DM sent to @vera" in out
    assert "Q4 Launch Plan" in out
    assert "Replied to thread t-1" in out
    assert "AitherChat heard: Check my Q4 notes" in out
