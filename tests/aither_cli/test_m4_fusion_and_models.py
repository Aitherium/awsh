"""Isolated behavior tests for Milestone M4: Copilot Fusion, /fusion, context/aitherkvcache, and model catalogs."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest


class _StubHTTPServer:
    def __init__(self, handler_fn):
        self.requests: list[tuple[str, str, bytes]] = []
        self.request_headers: list[dict[str, str]] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parent.requests.append(("GET", self.path, b""))
                parent.request_headers.append({k.lower(): v for k, v in self.headers.items()})
                status, body = handler_fn("GET", self.path, b"")
                self._send(status, body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                parent.requests.append(("POST", self.path, raw))
                parent.request_headers.append({k.lower(): v for k, v in self.headers.items()})
                status, body = handler_fn("POST", self.path, raw)
                self._send(status, body)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length > 0 else b""
                parent.requests.append(("PUT", self.path, raw))
                parent.request_headers.append({k.lower(): v for k, v in self.headers.items()})
                status, body = handler_fn("PUT", self.path, raw)
                self._send(status, body)

            def _send(self, status: int, body: dict):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self._srv.server_port
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    tui_home = home / ".aither" / "tui"
    tui_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AITHER_HOME", raising=False)
    monkeypatch.delenv("AWSH_HOME", raising=False)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tui_home))
    for var in (
        "AITHER_AUTH_TOKEN",
        "AITHER_API_KEY",
        "DEEPSEEK_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_TOKEN",
        "OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "AITHER_OFFLINE",
        "AITHER_DISABLE_LOCAL_DISCOVERY",
        "AITHER_ROUTER_URL",
        "AWROUTER_URL",
        "AITHERIUM_GATEWAY_URL",
    ):
        monkeypatch.delenv(var, raising=False)
    return home, tui_home


# ---------------------------------------------------------------------------
# 1. Copilot Fusion 502 / unset-token automatic fallback
# ---------------------------------------------------------------------------


def test_copilot_fusion_falls_back_to_local_8150_when_token_unset(isolated_env, monkeypatch):
    from aither_cli import aither_connect as ac

    srv = _StubHTTPServer(
        lambda _m, path, _b: (
            (200, {"data": [{"id": "aither-fusion-balanced"}, {"id": "aitherzeal-35b-v2.1"}]})
            if path == "/v1/models"
            else (404, {})
        )
    )
    try:
        monkeypatch.setattr(ac, "LOCAL_FUSION_URL", srv.base_url)
        monkeypatch.setattr(ac, "LOCAL_FUSION_HTTP_URL", srv.base_url)
        monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)

        fb = ac.resolve_copilot_fusion_fallback(requested_model="aither-fusion-balanced")
        assert fb is not None
        assert fb["tier"] == "local-8150"
        assert fb["base_url"] == srv.base_url
        assert fb["model"] == "aither-fusion-balanced"

        eff_url, status, models = ac.probe_live_models_with_fallback(ac.FUSION_CLOUD_URL, token="", timeout=1.0)
        assert status == "live"
        assert eff_url == srv.base_url
        assert [m[0] for m in models] == ["aither-fusion-balanced", "aitherzeal-35b-v2.1"]
    finally:
        srv.close()


def test_copilot_fusion_502_falls_back_to_byok_deepseek_and_gemini(isolated_env, monkeypatch):
    from aither_cli import aither_connect as ac
    from aither_cli.runtime_provider import resolve_runtime_provider

    _home, tui_home = isolated_env
    # Force fusion.a30.services to return 502 and local :8150 to be unreachable
    monkeypatch.setattr(ac, "_probe_local_fusion_router", lambda **kw: (ac.LOCAL_FUSION_URL, "unreachable", []))
    monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)
    monkeypatch.setattr(
        ac,
        "_fetch_live_models_once",
        lambda url, **_kw: ("http_502", [], None) if "fusion.a30.services" in url else ("unreachable", [], None),
    )

    # Case A: DeepSeek BYOK key configured -> resolves to deepseek-v4-flash
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-fake-test")
    fb_ds = ac.resolve_copilot_fusion_fallback(requested_model="aither-fusion-balanced")
    assert fb_ds is not None
    assert fb_ds["provider"] == "deepseek"
    assert fb_ds["model"] == "deepseek-v4-flash"

    # Also test runtime_provider auto-fallback when custom fusion route lacks AITHER_AUTH_TOKEN
    cfg_path = tui_home / "config.yaml"
    cfg_path.write_text(
        "model:\n"
        "  provider: 'custom:Aither Copilot Fusion (Sovereign $0)'\n"
        "  base_url: 'https://fusion.a30.services/v1'\n"
        "  default: 'aither-fusion-balanced'\n"
        "custom_providers:\n"
        "  - name: 'Aither Copilot Fusion (Sovereign $0)'\n"
        "    base_url: 'https://fusion.a30.services/v1'\n"
        "    model: 'aither-fusion-balanced'\n",
        encoding="utf-8",
    )
    rt = resolve_runtime_provider(
        requested="custom:Aither Copilot Fusion (Sovereign $0)",
        explicit_base_url="https://fusion.a30.services/v1",
        target_model="aither-fusion-balanced",
    )
    assert rt["provider"] == "deepseek"
    assert rt["model"] == "deepseek-v4-flash"
    assert rt["api_key"] == "sk-ds-fake-test"

    # Case B: No DeepSeek, GEMINI_API_KEY configured -> resolves to gemini-4-neon
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-fake-gemini-key")
    fb_gem = ac.resolve_copilot_fusion_fallback(requested_model="aither-fusion-balanced")
    assert fb_gem is not None
    assert fb_gem["model"] == "gemini-4-neon"
    assert "generativelanguage.googleapis.com" in (fb_gem["base_url"] or "")


def test_copilot_fusion_falls_back_to_mcp_aitherium_when_no_local_or_byok(isolated_env, monkeypatch):
    from aither_cli import aither_connect as ac

    mcp_srv = _StubHTTPServer(
        lambda _m, path, _b: (
            (200, {"data": [{"id": "aitherbits-4b-v3-omni"}]})
            if path == "/v1/models"
            else (404, {})
        )
    )
    try:
        monkeypatch.setattr(ac, "_probe_local_fusion_router", lambda **kw: (ac.LOCAL_FUSION_URL, "unreachable", []))
        monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)
        monkeypatch.setattr(ac, "AITHERIUM_MCP_V1_URL", mcp_srv.base_url)

        fb = ac.resolve_copilot_fusion_fallback(requested_model="aitherbits-4b-v3-omni")
        assert fb is not None
        assert fb["tier"] == "aitherium-mcp"
        assert fb["base_url"] == mcp_srv.base_url
        assert fb["model"] == "aitherbits-4b-v3-omni"
    finally:
        mcp_srv.close()


def test_switch_model_and_reconcile_copilot_fusion_502(isolated_env, monkeypatch):
    from aither_cli import aither_connect as ac
    from aither_cli.model_switch import switch_model

    _home, tui_home = isolated_env
    monkeypatch.setenv("AITHER_AUTH_TOKEN", "tok-present-but-502")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-fallback")
    monkeypatch.setattr(ac, "_probe_local_fusion_router", lambda **kw: (ac.LOCAL_FUSION_URL, "unreachable", []))
    monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)
    monkeypatch.setattr(
        ac,
        "_fetch_live_models_once",
        lambda url, **_kw: ("http_502", [], None) if "fusion.a30.services" in url else ("unreachable", [], None),
    )

    from aither_cli.providers import custom_provider_slug

    custom_provs = [
        {
            "name": "Aither Copilot Fusion (Sovereign $0)",
            "base_url": "https://fusion.a30.services/v1",
            "model": "aither-fusion-balanced",
            "api_mode": "chat_completions",
        }
    ]
    res = switch_model(
        "aither-fusion-balanced",
        current_provider="custom",
        current_model="aither-fusion-balanced",
        explicit_provider=custom_provider_slug("Aither Copilot Fusion (Sovereign $0)"),
        custom_providers=custom_provs,
    )
    assert res.success is True
    assert res.target_provider == "deepseek"
    assert res.new_model == "deepseek-v4-flash"
    assert "unavailable" in res.warning_message.lower()

    # Reconcile stale fusion config in config.yaml
    (tui_home / "config.yaml").write_text(
        "model:\n"
        "  provider: custom\n"
        "  base_url: https://fusion.a30.services/v1\n"
        "  default: aither-fusion-balanced\n",
        encoding="utf-8",
    )
    rec = ac.reconcile_unavailable_default_model(quiet=True, allow_in_tests=True)
    assert rec is not None
    assert rec["reason"] == "fusion_fallback"
    assert rec["provider"] == "deepseek"
    assert rec["new_model"] == "deepseek-v4-flash"


def test_runtime_try_activate_fallback_from_fusion_502(isolated_env, monkeypatch):
    from aither_cli import aither_connect as ac
    from agent.chat_completion_helpers import try_activate_fallback

    monkeypatch.setattr(ac, "_probe_local_fusion_router", lambda **kw: (ac.LOCAL_FUSION_URL, "unreachable", []))
    monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-runtime-fb")

    seen_bound: list[tuple[str, str, dict]] = []

    def _fake_bind(agent, entry, fb_provider, fb_model):
        old = (agent.model, agent.provider)
        agent.provider = fb_provider
        agent.model = fb_model
        agent.base_url = entry.get("base_url") or "https://api.deepseek.com/v1"
        seen_bound.append((fb_provider, fb_model, dict(entry)))
        return old

    monkeypatch.setattr("agent.route_binding.bind_route_entry", _fake_bind)
    monkeypatch.setattr("agent.fallback_notice.announce_fallback_switch", lambda *_a, **_kw: None)
    monkeypatch.setattr("aither_cli.observability.shared_metrics_events.record_fallback", lambda **_kw: None)
    monkeypatch.setattr(
        "agent.native_compaction.resolve_native_compaction_capabilities",
        lambda **_kw: {},
    )

    agent = SimpleNamespace(
        provider="custom",
        base_url="https://fusion.a30.services/v1",
        model="aither-fusion-balanced",
        _fallback_chain=[],
        _fallback_index=0,
        _unavailable_fallback_keys=set(),
        _rate_limited_until=0.0,
        system_prompt="",
        _base_system_prompt="",
        runtime_capabilities={},
    )
    ok = try_activate_fallback(agent, reason="server_error")
    assert ok is True
    assert seen_bound and seen_bound[0][0] == "deepseek"
    assert agent.provider == "deepseek"
    assert agent.model == "deepseek-v4-flash"


# ---------------------------------------------------------------------------
# 2. /fusion slash command
# ---------------------------------------------------------------------------


def test_fusion_slash_command_registration_and_subcommands(isolated_env, monkeypatch):
    import cli as cli_mod
    from aither_cli.cli_fusion_command import run_fusion_command
    from aither_cli.commands import COMMAND_REGISTRY
    from aither_cli.config import load_config

    home, tui_home = isolated_env
    cmd_def = next((c for c in COMMAND_REGISTRY if c.name == "fusion"), None)
    assert cmd_def is not None
    assert cmd_def.cli_only is True
    assert cli_mod.AitherCLI._slash_handler("fusion") == ("_cmd_fusion", True)

    router_puts: list[tuple[str, dict]] = []
    router_srv = _StubHTTPServer(
        lambda m, path, raw: (
            (405, {"detail": "Method Not Allowed"})
            if m == "POST"
            else (
                (200, {"ok": True})
                if (m == "PUT" and path == "/v1/fusion/policy" and not router_puts.append((path, json.loads(raw))))
                else (404, {})
            )
        )
    )
    # Test /fusion preset + /fusion set + /fusion key + /fusion status masking
    monkeypatch.setattr("aither_cli.aither_connect._has_google_ai_ultra_oauth", lambda: False)
    try:
        out_key: list[str] = []
        res_key = run_fusion_command("key deepseek sk-super-secret-token-xyz", emit=out_key.append, sync_router=False)
        assert res_key["ok"] is True
        joined_key = "\n".join(out_key)
        assert "sk-super-secret-token-xyz" not in joined_key
        env_text = (tui_home / ".env").read_text(encoding="utf-8")
        assert "DEEPSEEK_API_KEY=sk-super-secret-token-xyz" in env_text
        assert (tui_home / ".env").stat().st_mode & 0o777 == 0o600
        pk_path = home / ".aither" / "provider_keys.json"
        assert json.loads(pk_path.read_text(encoding="utf-8"))["deepseek"] == "sk-super-secret-token-xyz"
        assert pk_path.stat().st_mode & 0o777 == 0o600

        out_preset: list[str] = []
        res_preset = run_fusion_command("preset hybrid-deepseek-neon", emit=out_preset.append, sync_router=False)
        assert res_preset["ok"] is True
        cfg = load_config()
        assert cfg["fusion"]["preset"] == "hybrid-deepseek-neon"

        out_set: list[str] = []
        res_set = run_fusion_command("set closer google:gemini-4-neon", emit=out_set.append, sync_router=False)
        assert res_set["ok"] is True
        cfg = load_config()
        assert cfg["fusion"]["tiers"]["closer"] == "google:gemini-4-neon"

        out_status: list[str] = []
        res_status = run_fusion_command("", emit=out_status.append, sync_router=False)
        assert res_status["ok"] is True
        status_text = "\n".join(out_status)
        assert "hybrid-deepseek-neon" in status_text
        assert "deepseek" in status_text
        assert "configured=yes" in status_text
        assert "sk-super-secret-token-xyz" not in status_text
        assert router_puts == []  # sync_router=False skipped HTTP
    finally:
        router_srv.close()


def test_fusion_sync_router_uses_put_flat_payload_and_user_agent(isolated_env, monkeypatch):
    from aither_cli.cli_fusion_command import run_fusion_command

    router_puts: list[tuple[str, dict]] = []

    def _handler(method: str, path: str, raw: bytes):
        if method == "POST":
            return 405, {"detail": "Method Not Allowed"}
        if method == "PUT" and path == "/v1/fusion/policy":
            payload = json.loads(raw.decode("utf-8"))
            router_puts.append((path, payload))
            return 200, {"ok": True}
        return 404, {}

    router_srv = _StubHTTPServer(_handler)
    monkeypatch.setenv("AWROUTER_URL", router_srv.base_url)
    monkeypatch.delenv("AITHER_ROUTER_URL", raising=False)
    try:
        res_preset = run_fusion_command("preset hybrid-deepseek-neon", emit=lambda _m: None, sync_router=True)
        assert res_preset["ok"] is True
        assert res_preset["router_synced"] is True
        assert len(router_puts) == 1
        path0, p0 = router_puts[0]
        assert path0 == "/v1/fusion/policy"
        assert "tiers" not in p0
        assert p0["preset"] == "hybrid-deepseek-neon"
        assert p0["apply_preset_defaults"] is True
        assert p0["allow_cloud_egress"] is True
        assert p0["tier0_fast_model"] == "aitherbits-4b-v3-omni"
        assert p0["tier0_fast_provider"] == "local"
        assert p0["tier0_architect_model"] == "deepseek-v4-flash"
        assert p0["tier0_architect_provider"] == "deepseek_direct"
        assert p0["tier1_builder_model"] == "deepseek-v4-flash"
        assert p0["tier1_builder_provider"] == "deepseek_direct"
        assert p0["tier2_closer_model"] == "gemini-4-neon"
        assert p0["tier2_provider"] == "google_ai_plan"
        assert router_srv.requests[0][0] == "PUT"
        assert router_srv.request_headers[0].get("user-agent") == "awsh-fusion/1.0.0"

        res_set = run_fusion_command("set closer google:gemini-4-neon", emit=lambda _m: None, sync_router=True)
        assert res_set["ok"] is True
        assert res_set["router_synced"] is True
        assert len(router_puts) == 2
        _, p1 = router_puts[1]
        assert "tiers" not in p1
        assert p1["tier2_closer_model"] == "gemini-4-neon"
        assert p1["tier2_provider"] == "google_direct"
        assert p1["allow_cloud_egress"] is True

        res_colon = run_fusion_command("set builder openrouter:deepseek/deepseek-v4-flash:free", emit=lambda _m: None, sync_router=True)
        assert res_colon["ok"] is True
        assert res_colon["router_synced"] is True
        _, p2 = router_puts[2]
        assert p2["tier1_builder_provider"] == "openrouter"
        assert p2["tier1_builder_model"] == "deepseek/deepseek-v4-flash:free"

        res_sov = run_fusion_command("preset sovereign", emit=lambda _m: None, sync_router=True)
        assert res_sov["ok"] is True
        assert res_sov["router_synced"] is True
        _, p3 = router_puts[3]
        assert "tiers" not in p3
        assert p3["preset"] == "sovereign"
        assert p3["allow_cloud_egress"] is False
        assert p3["tier0_fast_provider"] == "local"
        assert p3["tier0_architect_provider"] == "local"
        assert p3["tier1_builder_provider"] == "local"
        assert p3["tier2_provider"] == "local"

        res_fast = run_fusion_command("preset fast", emit=lambda _m: None, sync_router=True)
        assert res_fast["ok"] is True
        assert res_fast["router_synced"] is True
        _, p4 = router_puts[4]
        assert "tiers" not in p4
        assert p4["preset"] == "fast"
        assert p4["allow_cloud_egress"] is False
        assert p4["tier0_fast_provider"] == "local"
        assert p4["tier0_fast_model"] == "aitherbits-4b-v3-omni"
        assert p4["tier0_architect_provider"] == "local"
        assert p4["tier0_architect_model"] == "aitherbits-4b-v3-omni"
        assert p4["tier1_builder_provider"] == "local"
        assert p4["tier1_builder_model"] == "aitherbits-4b-v3-omni"
        assert p4["tier2_provider"] == "local"
        assert p4["tier2_closer_model"] == "aitherbits-4b-v3-omni"

        res_local_cpu = run_fusion_command("preset local-cpu", emit=lambda _m: None, sync_router=True)
        assert res_local_cpu["ok"] is True
        assert res_local_cpu["router_synced"] is True
        _, p5 = router_puts[5]
        assert p5["preset"] == "local-cpu"
        assert p5["allow_cloud_egress"] is False
        assert p5["tier0_fast_model"] == "aitherbits-4b-v3-omni"
        assert p5["tier0_architect_model"] == "aitherbits-4b-v3-omni"
        assert p5["tier1_builder_model"] == "aitherbits-4b-v3-omni"
        assert p5["tier2_closer_model"] == "aitherbits-4b-v3-omni"
    finally:
        router_srv.close()


def test_fusion_presets_parity_all_seven():
    from aither_cli.cli_fusion_command import FUSION_PRESETS, FUSION_TIERS, _build_router_policy_payload

    expected_presets = {
        "sovereign",
        "balanced",
        "max",
        "fast",
        "local-cpu",
        "hybrid-deepseek-neon",
        "cloud-byok",
        "byok-starter",
    }
    assert set(FUSION_PRESETS.keys()) == expected_presets
    for name, tiers in FUSION_PRESETS.items():
        assert tuple(tiers.keys()) == FUSION_TIERS
        payload = _build_router_policy_payload({"preset": name, "tiers": dict(tiers)})
        if name in ("sovereign", "fast", "local-cpu"):
            assert payload["allow_cloud_egress"] is False
        else:
            assert payload["allow_cloud_egress"] is True
        if name in ("byok-starter", "cloud-byok"):
            assert payload["require_local_gpu"] is False

    assert FUSION_PRESETS["fast"] == {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "local:aitherbits-4b-v3-omni",
        "builder": "local:aitherbits-4b-v3-omni",
        "closer": "local:aitherbits-4b-v3-omni",
    }
    assert FUSION_PRESETS["local-cpu"] == {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "local:aitherbits-4b-v3-omni",
        "builder": "local:aitherbits-4b-v3-omni",
        "closer": "local:aitherbits-4b-v3-omni",
    }


def test_aither_home_overrides_home_dot_aither(tmp_path, monkeypatch):
    from aither_cli import aither_connect as ac
    from aither_cli.cli_fusion_command import run_fusion_command

    real_home = tmp_path / "real_home"
    real_home.mkdir()
    custom_aither = tmp_path / "custom_aither"
    custom_aither.mkdir()
    tui_home = custom_aither / "tui"
    tui_home.mkdir()

    monkeypatch.setenv("HOME", str(real_home))
    monkeypatch.setenv("AITHER_HOME", str(custom_aither))
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("AITHER_TUI_HOME", str(tui_home))
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tui_home))
    for var in ("AITHER_AUTH_TOKEN", "AITHER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    assert ac._aither_dir() == custom_aither
    assert ac._aither_dir(tmp_path / "explicit") == tmp_path / "explicit"

    (custom_aither / "auth.json").write_text(json.dumps({"access_token": "tok-custom-home"}), encoding="utf-8")
    (custom_aither / "config.json").write_text(json.dumps({"tenant_id": "tn_custom"}), encoding="utf-8")
    (custom_aither / "session-bearer").write_text("bearer-custom-home\n", encoding="utf-8")

    assert ac.read_aither_auth_json()["token"] == "tok-custom-home"
    assert ac.read_aither_config_json()["tenant_id"] == "tn_custom"
    assert ac._discover_aither_bearer_token() == "bearer-custom-home"

    res = run_fusion_command("key openai sk-custom-aither-home-test", emit=lambda _m: None, sync_router=False)
    assert res["ok"] is True
    assert json.loads((custom_aither / "provider_keys.json").read_text(encoding="utf-8"))["openai"] == "sk-custom-aither-home-test"
    assert ac._read_provider_keys_json()["openai"] == "sk-custom-aither-home-test"
    assert not (real_home / ".aither").exists()


# ---------------------------------------------------------------------------
# 3. Context-window 8,192 fix & aitherkvcache recognition
# ---------------------------------------------------------------------------


def test_awzeal_context_window_and_aitherkvcache_from_health(isolated_env, monkeypatch):
    from agent import model_metadata as mm
    from aither_cli.cli_model_switch_mixin import _print_switch_summary
    from aither_cli.inventory import ConfigContext, _apply_capabilities, inject_live_local_rows
    from aither_cli.local_discovery import _ProbeCandidate, discover_live_local_endpoints
    from aither_cli.model_switch import ModelSwitchResult

    srv = _StubHTTPServer(
        lambda _m, path, _b: {
            "/v1/models": (
                200,
                {
                    "object": "list",
                    "data": [{"id": "aitherzeal-35b-v2.1", "owned_by": "aitherium-awzeal"}],
                },
            ),
            "/health": (
                200,
                {
                    "ok": True,
                    "runtime": "rust-awzeal-d",
                    "model": "aitherzeal-35b-v2.1",
                    "max_ctx": 131072,
                    "kv_quant": "tq2",
                    "kv_tokens_capacity": 131072,
                    "aitherkvcache": {"enabled": True, "kv_quant": "tq2"},
                    "gpu": {"gpu_name": "NVIDIA GeForce RTX 5090"},
                },
            ),
        }.get(path, (404, {}))
    )
    try:
        mm._endpoint_model_metadata_cache.clear()
        mm._endpoint_probe_path_cache.clear()
        ctx = mm.get_model_context_length("aitherzeal-35b-v2.1", base_url=srv.base_url, provider="custom")
        assert ctx == 131072
        kv_info = mm.get_endpoint_kv_cache_info(srv.base_url, "aitherzeal-35b-v2.1")
        assert kv_info["aitherkvcache"] is True
        assert kv_info["kv_quant"] == "tq2"

        cand = _ProbeCandidate(
            provider_key=f"local-awzeal-{srv.port}",
            label=f"Local · awzeal-d (:{srv.port})",
            scheme="http",
            host="127.0.0.1",
            port=srv.port,
            kind="awzeal",
            ssl_verify=True,
            scope="local",
        )
        eps = discover_live_local_endpoints(allow_in_tests=True, candidates=[cand])
        assert len(eps) == 1
        ep = eps[0]
        assert ep.context_length == 131072
        assert ep.aitherkvcache is True
        assert ep.kv_quant == "tq2"

        monkeypatch.setattr("aither_cli.local_discovery.discover_live_local_endpoints", lambda **_kw: eps)
        inv_ctx = ConfigContext(
            current_provider=ep.slug,
            current_model="aitherzeal-35b-v2.1",
            current_base_url=srv.base_url,
            user_providers={},
            custom_providers=[],
        )
        rows, added = inject_live_local_rows([], inv_ctx)
        assert len(added) == 1
        assert added[0]["context_length"] == 131072
        assert added[0]["aitherkvcache"] is True
        assert added[0]["kv_quant"] == "tq2"
        _apply_capabilities(rows, metadata_config={})
        caps = rows[0]["capabilities"]["aitherzeal-35b-v2.1"]
        assert caps["context_window"] == 131072
        assert caps["aitherkvcache"] is True
        assert caps["kv_quant"] == "tq2"

        printed: list[str] = []
        monkeypatch.setattr("cli._cprint", lambda msg="", **_kw: printed.append(str(msg)))
        fake_cli = SimpleNamespace(agent=None, base_url=srv.base_url, api_key="", model="aitherzeal-35b-v2.1")
        res = ModelSwitchResult(
            success=True,
            new_model="aitherzeal-35b-v2.1",
            target_provider=ep.slug,
            base_url=srv.base_url,
            provider_label=ep.name,
        )
        _print_switch_summary(
            fake_cli, res, "aitherbits-4b-v2", one_turn=False, strict_context=False, probe_key=""
        )
        joined = "\n".join(printed)
        assert "131,072" in joined
        assert "aitherkvcache tq2" in joined
    finally:
        srv.close()


def test_default_context_lengths_cover_all_5_aither_families_and_gemini4():
    from agent.model_metadata import get_model_context_length

    assert get_model_context_length("aitherbits-4b-v3-omni") == 262144
    assert get_model_context_length("aithercore-14b-mixed") == 262144
    assert get_model_context_length("aitherzeal-35b-v2.1") == 1048576
    assert get_model_context_length("aithergale-95b") == 1048576
    assert get_model_context_length("aitherapex-552b") == 1048576
    assert get_model_context_length("gemini-4-neon") == 1048576
    assert get_model_context_length("gemini-4-hydrogen") == 1048576


# ---------------------------------------------------------------------------
# 4. Local GGUF multi-dir scan, 5 Aither families, & current cloud catalogs
# ---------------------------------------------------------------------------


def test_local_gguf_scan_surfaces_all_dirs_and_filters_companions(isolated_env):
    from aither_cli.local_runtime import bootstrap as bs

    home, tui_home = isolated_env
    tui_models = tui_home.parent.parent / ".aither" / "tui" / "models"
    tui_models = bs.models_dir()
    tui_models.mkdir(parents=True, exist_ok=True)
    awnix_models = home / ".local" / "share" / "awnix" / "models"
    awnix_models.mkdir(parents=True, exist_ok=True)
    aither_models = home / ".aither" / "models"
    aither_models.mkdir(parents=True, exist_ok=True)
    gale_sub = awnix_models / "aithergale-95b"
    gale_sub.mkdir()

    (tui_models / "AitherBits-4B-v3-Omni.gguf").write_bytes(b"GGUF")
    (awnix_models / "AitherCore-14B-MixedV3.gguf").write_bytes(b"GGUF")
    (aither_models / "AitherZeal-35B-v2.1.gguf").write_bytes(b"GGUF")
    (gale_sub / "AitherGale-95B-MixedV3.gguf").write_bytes(b"GGUF")
    # Companions & aliases that must NOT be listed as servable LLMs
    (awnix_models / "mmproj-Qwen3.5-4B-BF16.gguf").write_bytes(b"MMPROJ")
    (awnix_models / "AitherOmni-4B.audioproj.gguf").write_bytes(b"AUDIO")
    (awnix_models / "current.gguf").write_bytes(b"SYMLINK")
    (awnix_models / "AitherCore-14B-lora.gguf").write_bytes(b"LORA")

    ids = set(bs.staged_model_ids())
    assert {
        "AitherBits-4B-v3-Omni",
        "AitherCore-14B-MixedV3",
        "AitherZeal-35B-v2.1",
        "AitherGale-95B-MixedV3",
    }.issubset(ids)
    assert not any("mmproj" in m.lower() or "audioproj" in m.lower() or "lora" in m.lower() or m.lower() == "current" for m in ids)


def test_catalog_and_picker_surface_5_aither_families_and_frontier_cloud(isolated_env, monkeypatch):
    from aither_cli.local_runtime.catalog import CATALOG
    from aither_cli.model_switch_providers import list_authenticated_providers
    from aither_cli.models_catalog_static import AITHER_MODEL_FAMILIES, _PROVIDER_MODELS

    catalog_ids = {e.id for e in CATALOG}
    for expected in (
        "aitherbits-4b-v3-omni",
        "aithercore-14b-mixed",
        "aitherzeal-35b-v2.1",
        "aithergale-95b-mixedv3",
        "aitherapex-552b",
    ):
        assert expected in catalog_ids

    assert {f["family"] for f in AITHER_MODEL_FAMILIES} == {
        "AitherBits",
        "AitherCore",
        "AitherZeal",
        "AitherGale",
        "AitherApex",
    }
    for mid in ("deepseek-v4-flash", "deepseek-flash", "deepseek-v4-pro"):
        assert mid in _PROVIDER_MODELS["deepseek"]
    for mid in ("gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-3.5-flash-lite"):
        assert mid in _PROVIDER_MODELS["gemini"]

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-test")
    monkeypatch.setattr("agent.models_dev.fetch_models_dev", dict)
    monkeypatch.setattr("aither_cli.aither_connect._has_google_ai_ultra_oauth", lambda: False)
    rows = list_authenticated_providers(
        current_provider="custom",
        current_base_url="https://fusion.a30.services/v1",
        custom_providers=[
            {
                "name": "Aither Copilot Fusion (Sovereign $0)",
                "base_url": "https://fusion.a30.services/v1",
                "model": "aither-fusion-balanced",
            }
        ],
        probe_custom_providers=False,
        max_models=50,
    )
    fusion_rows = [r for r in rows if "copilot fusion" in r["name"].lower()]
    assert len(fusion_rows) == 1
    assert "deepseek-v4-flash" in fusion_rows[0]["models"]


def test_expand_env_secret_ref_and_oneshot_502_failover_with_unset_token(isolated_env, monkeypatch, capsys):
    """Bug #4 regression: bare env:VAR expands cleanly, never emits Authorization: Bearer env:*, and fails over on 502."""
    from aither_cli import aither_connect as ac
    from aither_cli.oneshot_http import _should_omit_auth_header, run_direct_http_oneshot

    home, tui_home = isolated_env
    assert ac.expand_env_secret_ref("env:UNSET_TEST_VAR_XYZ") == ""
    assert ac.expand_env_secret_ref("${env:UNSET_TEST_VAR_XYZ}") == ""
    assert _should_omit_auth_header("env:AITHER_AUTH_TOKEN", "http://127.0.0.1:8150/v1") is True

    monkeypatch.setenv("TEST_EXPAND_SECRET_M4", "tok-expanded-123")
    assert ac.expand_env_secret_ref("env:TEST_EXPAND_SECRET_M4") == "tok-expanded-123"
    assert ac.expand_env_secret_ref("${env:TEST_EXPAND_SECRET_M4}") == "tok-expanded-123"

    srv_502 = _StubHTTPServer(lambda _m, _p, _b: (502, {"error": "Bad Gateway"}))
    srv_ok = _StubHTTPServer(
        lambda m, path, _b: (
            (200, {"data": [{"id": "aither-fusion-sovereign"}]})
            if (m == "GET" and path == "/v1/models")
            else (
                200,
                {
                    "id": "cmpl-ok",
                    "object": "chat.completion",
                    "model": "aither-fusion-sovereign",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "FAILOVER_UNIT_OK"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )
        )
    )
    try:
        (tui_home / "config.yaml").write_text(
            "model:\n"
            "  provider: custom\n"
            f"  base_url: {srv_502.base_url}\n"
            "  default: aither-fusion-sovereign\n"
            "  api_key: env:AITHER_AUTH_TOKEN\n"
            "custom_providers:\n"
            "  - name: Aither Copilot Fusion (Sovereign $0)\n"
            f"    base_url: {srv_502.base_url}\n"
            "    api_key: env:AITHER_AUTH_TOKEN\n"
            "    models:\n"
            "      - aither-fusion-sovereign\n",
            encoding="utf-8",
        )
        (home / ".aither" / "config.json").write_text(
            json.dumps({"inference_url": srv_ok.base_url, "router_url": srv_ok.base_url}),
            encoding="utf-8",
        )
        monkeypatch.setenv("AITHER_DISABLE_LOCAL_DISCOVERY", "1")
        monkeypatch.setenv("AITHER_ROUTER_URL", srv_ok.base_url.removesuffix("/v1"))
        monkeypatch.setattr(ac, "_has_google_ai_ultra_oauth", lambda: False)

        args = SimpleNamespace(
            oneshot="ping",
            query=None,
            q=None,
            prompt=None,
            provider=None,
            base_url=None,
            api_key=None,
            model=None,
            reasoning=None,
            usage_file=None,
            run_budget=5.0,
        )
        rc = run_direct_http_oneshot(args)
        out = capsys.readouterr().out
        assert rc == 0
        assert "FAILOVER_UNIT_OK" in out
        for hdrs in srv_502.request_headers:
            assert "env:AITHER_AUTH_TOKEN" not in hdrs.get("authorization", "")

        # Now point AITHER_ROUTER_URL + AITHERIUM_GATEWAY_URL at closed port and remove config.json -> fails non-zero
        (home / ".aither" / "config.json").unlink()
        monkeypatch.setenv("AITHER_ROUTER_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("AITHERIUM_GATEWAY_URL", "http://127.0.0.1:1/v1")
        rc_fail = run_direct_http_oneshot(args)
        assert rc_fail != 0
        for hdrs in srv_502.request_headers:
            assert "env:AITHER_AUTH_TOKEN" not in hdrs.get("authorization", "")
    finally:
        srv_502.close()
        srv_ok.close()

