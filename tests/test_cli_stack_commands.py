"""Tests for cross-platform AitherOS stack slash commands in awsh."""
from __future__ import annotations

from aither_cli import cli_stack_commands as sc
from aither_cli.commands import resolve_command


def test_stack_commands_registered_and_aliased():
    assert resolve_command("avatar").name == "avatar"
    assert resolve_command("awavatar").name == "avatar"
    assert resolve_command("ask").name == "ask"
    assert resolve_command("decisions").name == "ask"
    assert resolve_command("decide").name == "decide"
    assert resolve_command("rise").name == "rise"
    assert resolve_command("routine").name == "rise"
    assert resolve_command("routines").name == "rise"
    assert resolve_command("wakes").name == "rise"
    assert resolve_command("settings").name == "settings"
    assert resolve_command("rails").name == "rails"


def test_rails_falls_back_to_cross_platform_awdesk_commands(monkeypatch):
    calls: list[tuple[str, str, dict | None]] = []

    def fake_http(method, url, body=None, timeout=2.0):
        calls.append((method, url, body))
        if ":9446" in url:
            return False, {"error": "connection refused"}
        if url.endswith("/commands/run"):
            return True, {"ok": True}
        return False, {}

    out: list[str] = []
    monkeypatch.setattr(sc, "_http_json", fake_http)
    monkeypatch.setattr(sc, "_say", lambda *lines: out.extend(lines))

    sc.handle_rails_command(None, "/rails right float")
    assert any(u.endswith("/commands/run") and b == {"id": "layout.detach-pane", "args": {"pane": "panel"}} for _, u, b in calls)
    assert any("layout.detach-pane" in line for line in out)


def test_browser_obscura_and_open_work_via_awdesk(monkeypatch):
    out: list[str] = []

    def fake_http(method, url, body=None, timeout=2.0):
        if url.endswith("/obscura/status"):
            return True, {"reachable": True, "url": "http://127.0.0.1:3000", "toolsCount": 38, "tabs": []}
        if url.endswith("/browser/open"):
            return True, {"ok": True}
        return False, {}

    monkeypatch.setattr(sc, "_http_json", fake_http)
    monkeypatch.setattr(sc, "_say", lambda *lines: out.extend(lines))

    assert sc.handle_browser_stack_command(None, "/browser obscura") is True
    assert any("tools=38" in line for line in out)
    out.clear()
    assert sc.handle_browser_stack_command(None, "/browser open https://aitherium.com") is True
    assert any("opened https://aitherium.com" in line for line in out)
    assert sc.handle_browser_stack_command(None, "/browser status") is False
