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


def test_new_unified_stack_commands_registered_and_render(monkeypatch):
    for name in (
        "attention", "alerts", "awlert", "work", "runs", "expeditions",
        "notebooks", "anb", "audit", "awdit", "twins", "deployments",
        "kno", "awkno", "replay", "anb-replay",
    ):
        assert resolve_command(name) is not None

    out: list[str] = []
    def fake_http(method, url, body=None, timeout=2.5):
        if url.endswith("/api/stack/attention"):
            return True, {"ok": True, "count": 2, "decision_count": 1, "failing_wakes": 1,
                          "lease": {"primary_surface": "awcopilot", "compact_left_rail": True},
                          "awdecide": {"summary": {"resolved": 37, "pending": 2, "brier": 0.2986}},
                          "awlert": {"awdit_ok": True, "awdit_records": 1},
                          "items": [{"source": "awask", "kind": "credential", "title": "Token", "fingerprint": "abc"}]}
        if url.endswith("/api/stack/work"):
            return True, {"ok": True, "count": 1, "failing_wakes": 1, "awrun": {"queued": 0, "running": 0, "suspended": 0},
                          "awflow_count": 0, "awrise_count": 7,
                          "items": [{"kind": "awrise", "title": "backup", "status": "failing 1x"}]}
        if url.endswith("/api/stack/notebooks"):
            return True, {"ok": True, "index_readable": True, "notebooks": [{"notebook": "nb_1", "title": "Run 1", "created": "2026-12-22"}]}
        if url.endswith("/api/stack/audit"):
            return True, {"ok": True, "awdit_ok": True, "awdit_records": 3, "awseal_pubkey": "ba82470335cbe56a", "recent": []}
        if url.endswith("/api/stack/twins"):
            return True, {"ok": True, "deployments": [], "genesis_twins": [{"id": "tw-1", "name": "aither", "status": "active"}], "active_workspace": {"name": "Aitherium", "tenant_id": "tnt_aitherium"}}
        if url.endswith("/api/stack/kno"):
            return True, {"ok": True, "output": "awrun — priority queue"}
        if url.endswith("/api/stack/notebooks/replay"):
            return True, {"ok": True, "mode": "local-awrun", "run_id": "r-rep1"}
        return False, {}

    monkeypatch.setattr(sc, "_http_json", fake_http)
    monkeypatch.setattr(sc, "_say", lambda *lines: out.extend(lines))

    sc.handle_attention_command(None, "/attention")
    assert any("Brier Ledger: resolved=37" in l for l in out)
    out.clear()
    sc.handle_work_command(None, "/work")
    assert any("awrise=7" in l for l in out)
    out.clear()
    sc.handle_notebooks_command(None, "/notebooks")
    assert any("nb_1" in l for l in out)
    out.clear()
    sc.handle_audit_command(None, "/audit")
    assert any("awdit_ok=True" in l for l in out)
    out.clear()
    sc.handle_twins_command(None, "/twins")
    assert any("Aitherium" in l for l in out)
    assert any("[genesis] aither" in l for l in out)
    out.clear()
    sc.handle_kno_command(None, "/kno awrun")
    assert any("awrun" in l for l in out)
    out.clear()
    sc.handle_replay_command(None, "/replay nb_1")
    assert any("r-rep1" in l for l in out)
