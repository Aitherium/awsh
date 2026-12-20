"""M3 tests for post-auth discovery across plugins.aitheros, cognitive_cli, and skills_hub."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from aither_cli import cognitive_cli, skills_hub
import plugins.aitheros as aitheros_plugin


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    aitheros_plugin._PROBE_CACHE.clear()
    yield
    aitheros_plugin._PROBE_CACHE.clear()


def _clear_bearer_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "AITHER_AUTH_TOKEN",
        "AITHER_ACCESS_TOKEN",
        "AITHER_GATEWAY_TOKEN",
        "AITHER_API_KEY",
        "AITHER_LOCAL_TOKEN",
        "AITHER_GATEWAY_URL",
        "AITHER_MCP_GATEWAY_URL",
        "AITHER_ROUTER_URL",
        "AWROUTER_URL",
        "AITHER_AWZEAL_URL",
        "AITHER_WM_FAST_URL",
    ):
        monkeypatch.delenv(k, raising=False)


def test_bearer_resolution_across_auth_session_bearer_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_bearer_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    aither = tmp_path / ".aither"
    aither.mkdir(parents=True)

    # 1. config.json api_key
    (aither / "config.json").write_text(json.dumps({"api_key": "tok_cfg_1"}), encoding="utf-8")
    assert aitheros_plugin._cloud_auth_bearer() == "tok_cfg_1"
    assert aitheros_plugin._gateway_bearer() == "tok_cfg_1"
    assert cognitive_cli._fusion_headers(SimpleNamespace())["Authorization"] == "Bearer tok_cfg_1"

    # 2. auth.json nested profile overrides config.json
    (aither / "auth.json").write_text(
        json.dumps(
            {
                "version": 1,
                "active_profile": "idp.aitherium.com::tnt_demo",
                "profiles": {
                    "idp.aitherium.com::tnt_demo": {
                        "access_token": "tok_prof_2",
                        "kind": "session",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert aitheros_plugin._cloud_auth_bearer() == "tok_prof_2"
    assert cognitive_cli._fusion_headers(SimpleNamespace())["Authorization"] == "Bearer tok_prof_2"

    # 3. session-bearer overrides auth.json, and aither_root_local is rejected
    (aither / "session-bearer").write_text("aither_root_local_ignored\n", encoding="utf-8")
    assert aitheros_plugin._cloud_auth_bearer() == "tok_prof_2"
    (aither / "session-bearer").write_text("tok_sb_3\n", encoding="utf-8")
    assert aitheros_plugin._gateway_bearer() == "tok_sb_3"
    assert cognitive_cli._fusion_headers(SimpleNamespace())["Authorization"] == "Bearer tok_sb_3"


def test_gateway_router_and_wm_urls_read_config_json_and_shell_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_bearer_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    aither = tmp_path / ".aither"
    aither.mkdir(parents=True)

    # shell.yaml mcp_url without /mcp suffix + config.json skipping :10001
    (aither / "shell.yaml").write_text("mcp_url: https://gw.example.test\n", encoding="utf-8")
    (aither / "config.json").write_text(
        json.dumps(
            {
                "api_url": "http://127.0.0.1:10001",
                "mcp_url": "https://gw.example.test",
                "gateway_inference_url": "https://gw.example.test/v1",
                "world_model_url": "https://127.0.0.1:8197",
            }
        ),
        encoding="utf-8",
    )
    with mock.patch.object(aitheros_plugin, "_probe_ok", return_value=False):
        with mock.patch.object(aitheros_plugin, "_probe_router_host_8150", return_value=None):
            assert aitheros_plugin._resolve_gateway_url() == "https://gw.example.test/mcp"
            assert aitheros_plugin._resolve_router_url() == "https://gw.example.test"
            assert aitheros_plugin._resolve_awzeal_url() == "https://gw.example.test"
            assert "fusion.a30.services" not in aitheros_plugin._resolve_router_url()

    assert cognitive_cli._resolve_router_root() == "https://gw.example.test"
    assert aitheros_plugin._resolve_world_model_url() == "https://127.0.0.1:8197"


def test_gateway_discover_agents_skills_and_find_401_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_bearer_env(monkeypatch)
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    aither = tmp_path / ".aither"
    aither.mkdir(parents=True)
    (aither / "session-bearer").write_text("tok_gw_live", encoding="utf-8")

    # Keep aither_gateway tool schema under 1400 bytes
    gw_tool = next(t for t in aitheros_plugin._TOOLS if t[0] == "aither_gateway")
    assert len(json.dumps(gw_tool[2])) < 1400

    seen_paths: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def do_GET(self) -> None:
            seen_paths.append(self.path)
            auth = self.headers.get("Authorization")
            if auth != "Bearer tok_gw_live":
                raw = json.dumps({"error": "Missing bearer token"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if self.path == "/health":
                body = {"ok": True, "status": "healthy"}
            elif self.path == "/.well-known/mcp.json":
                body = {"name": "AitherMCPGateway", "tools": {"total": 2}}
            elif self.path == "/v1/agents":
                body = {"agents": [{"name": "Atlas", "key": "atlas", "role": "planner"}], "count": 1}
            elif self.path == "/v1/skills":
                body = {
                    "skills": [
                        {"name": "aither-start", "skill_id": "aither-start", "category": "onboarding", "tags": ["setup"]}
                    ],
                    "count": 1,
                }
            elif self.path == "/v1/skills/aither-start":
                body = {"name": "aither-start", "skill_id": "aither-start", "instructions": "# Start\nRun adk."}
            elif self.path.startswith("/v1/tools/search"):
                body = {"query": "git", "count": 1, "results": [{"name": "awgit_commit", "description": "Safe commit"}]}
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            seen_paths.append(f"POST:{self.path}")
            auth = self.headers.get("Authorization")
            if auth != "Bearer tok_gw_live":
                raw = json.dumps({"error": "Missing bearer token"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            length = int(self.headers.get("Content-Length") or 0)
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            if req_body.get("method") == "initialize":
                body = {"jsonrpc": "2.0", "id": 0, "result": {}}
            else:
                # Empty tools/list so find falls back to GET /v1/tools/search
                body = {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "sess-1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # Provide URL without /mcp suffix to verify normalization
        monkeypatch.setenv("AITHER_GATEWAY_URL", f"http://127.0.0.1:{srv.server_port}")

        disc = json.loads(aitheros_plugin._handle_gateway({"action": "discover"}))
        assert disc["ok"] is True
        assert disc["mcp_url"] == f"http://127.0.0.1:{srv.server_port}/mcp"
        assert disc["agent_count"] == 1
        assert disc["skill_count"] == 1

        agents = json.loads(aitheros_plugin._handle_gateway({"action": "agents"}))
        assert agents["ok"] is True and agents["agents"][0]["key"] == "atlas"

        skills = json.loads(aitheros_plugin._handle_gateway({"action": "skills", "query": "start"}))
        assert skills["ok"] is True and skills["count"] == 1

        found = json.loads(aitheros_plugin._handle_gateway({"action": "find", "query": "git"}))
        assert found["ok"] is True and found["matches"][0]["name"] == "awgit_commit"
        assert all("/mcp/v1" not in p for p in seen_paths)

        # Also test skills_hub _AitherPlatformSkillSource
        src = skills_hub._AitherPlatformSkillSource()
        assert src.source_id() == "aitherium"
        assert any(isinstance(s, skills_hub._AitherPlatformSkillSource) for s in skills_hub._sources())
        hits = src.search("start", limit=5)
        assert len(hits) == 1 and hits[0].identifier == "aitherium/aither-start"
        meta = src.inspect("aitherium/aither-start")
        assert meta is not None and meta.name == "aither-start"
        bundle = src.fetch("aitherium/aither-start")
        assert bundle is not None and "Run adk." in bundle.files["SKILL.md"]

        # 401 surfaces actionable login hint
        (aither / "session-bearer").write_text("wrong_token", encoding="utf-8")
        unauth = json.loads(aitheros_plugin._handle_gateway({"action": "find", "query": "git"}))
        assert unauth["ok"] is False and "awsh login" in unauth["hint"]
        assert src.search("start") == []
        assert src.inspect("aither-start") is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_aw_cli_exec_finds_local_bin_when_path_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")

    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    exe = local_bin / "awdemo"
    exe.write_text("#!/bin/sh\necho '{\"ok\": true}'\n", encoding="utf-8")
    exe.chmod(0o755)

    res = aitheros_plugin._aw_cli_exec("awdemo", [])
    assert res["ok"] is True
    assert res["data"] == {"ok": True}
