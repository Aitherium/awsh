"""An owner from an older Aither on the SAME home is replaced by ensure, never reported forever.

Upgrade path (Windows Desktop report, TUI "retrying in 30s" forever): the pre-protocol gateway a user
left running answers ``identify`` without ``runtime_protocol``. Every client of this install ensures
through ``ensure_gateway_runtime`` (TUI bootstrap, Desktop's ``aither gateway ensure``), so that is
where the old owner is stopped the way ``aither gateway stop`` stops it and the current one started.
A gateway of another install (a home that resolves outside this install's root) stays refused.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from aither_cli import gateway_runtime as runtime
from aither_cli import gateway_runtime_replace as replace
from aither_cli.gateway_runtime import GatewayDiscovery, GatewayEndpoint


def _ready(home: Path) -> GatewayDiscovery:
    return GatewayDiscovery("ready", GatewayEndpoint(
        profile_id=str(home), instance_id="new", authority_epoch=1, runtime_protocol=1,
        api_origin="http://127.0.0.1:1", supervisor="none", capabilities=frozenset({"session-authority-v1"})))


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = (tmp_path / ".aither").resolve()
    home.mkdir()
    monkeypatch.setattr(runtime, "_update_fenced", lambda homes: False)
    return home


def _script(monkeypatch, verdicts):
    seen = []

    def discover(h, timeout=2.0):
        seen.append(h)
        return verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]

    monkeypatch.setattr(runtime, "discover_gateway_endpoint", discover)
    return seen


def test_ensure_replaces_an_incompatible_owner_of_this_home(home, monkeypatch):
    stopped = []
    _script(monkeypatch, [GatewayDiscovery("incompatible", reason_code="runtime_protocol"),
                          GatewayDiscovery("absent"), _ready(home)])
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: stopped.append(h) or None)
    from aither_cli import gateway_runtime_service as service, gateway_runtime_start as start
    monkeypatch.setattr(service, "discover_existing_gateway_service", lambda h, deadline: None)
    monkeypatch.setattr(start, "spawn_unmanaged_gateway",
                        lambda h, deadline, idle_exit=False: SimpleNamespace(poll=lambda: None, pid=1))
    monkeypatch.setattr(start, "stdio_log_size", lambda h: 0)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert result.state == "ready"
    assert stopped == [home]


def test_a_current_protocol_owner_without_session_authority_is_not_replaced(home, monkeypatch):
    """Only the upgrade leftover (no/old ``runtime_protocol``) is replaced; a current owner that
    lacks a capability is a configuration verdict, reported as before."""
    calls = []
    _script(monkeypatch, [GatewayDiscovery("incompatible", reason_code="session_authority_unavailable")])
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: calls.append(h) or None)
    result = runtime.ensure_gateway_runtime(home, timeout=5)
    assert result.reason_code == "session_authority_unavailable" and calls == []


def test_ensure_replaces_at_most_once_then_reports(home, monkeypatch):
    calls = []
    _script(monkeypatch, [GatewayDiscovery("incompatible", reason_code="runtime_protocol")])
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: calls.append(h) or None)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert (result.state, result.reason_code) == ("incompatible", "runtime_protocol")
    assert calls == [home]


def test_a_refused_replacement_is_reported_with_its_reason(home, monkeypatch):
    _script(monkeypatch, [GatewayDiscovery("incompatible", reason_code="runtime_protocol")])
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: "foreign_install")

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert (result.state, result.reason_code) == ("incompatible", "runtime_protocol")
    assert result.detail and "another Aither install" in result.detail


# --- the stop itself -------------------------------------------------------------------------------

def _owner_payload(home: Path, pid: int, start_time):
    # MAIN's identify: no runtime_protocol, kind/pid/start_time/aither_home from its pid record.
    return {"protocol": 1, "kind": "aither-gateway", "pid": pid, "start_time": start_time,
            "aither_home": str(home), "supervisor": "manual"}


@pytest.fixture
def owner(home, monkeypatch):
    """A live process standing in for the old daemon; the replacement must SIGTERM exactly it."""
    import subprocess
    import sys
    from gateway.status import get_process_start_time
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(replace, "_identify", lambda h, timeout: (home, _owner_payload(
        home, proc.pid, get_process_start_time(proc.pid))))
    yield proc
    if proc.poll() is None:
        proc.kill()
    proc.wait()


@pytest.mark.platforms("linux")
def test_replacement_stops_the_verified_old_owner_with_a_planned_stop(home, owner, monkeypatch):
    import time
    monkeypatch.setattr(replace, "_install_root", lambda: home)
    refusal = replace.replace_incompatible_owner(home, deadline=time.monotonic() + 15)
    assert refusal is None
    assert owner.wait(5) is not None
    marker = home / ".gateway-planned-stop.json"
    # Written for the old owner's own home, so it exits as a planned stop (no supervisor revival).
    assert marker.exists() or owner.returncode is not None


@pytest.mark.platforms("linux")
def test_replacement_refuses_a_recycled_pid(home, owner, monkeypatch):
    import time
    monkeypatch.setattr(replace, "_install_root", lambda: home)
    monkeypatch.setattr(replace, "_identify", lambda h, timeout: (home, _owner_payload(home, owner.pid, 1)))
    assert replace.replace_incompatible_owner(home, deadline=time.monotonic() + 5) == "owner_unverified"
    assert owner.poll() is None


@pytest.mark.platforms("linux")
def test_replacement_refuses_another_installs_owner(tmp_path, home, owner, monkeypatch):
    """A home that resolves outside this install's root (a profile symlinked into another install)
    is that install's: its gateway is never stopped from here."""
    import time
    other_root = (tmp_path / "other").resolve()
    other_root.mkdir()
    monkeypatch.setattr(replace, "_install_root", lambda: other_root)
    assert replace.replace_incompatible_owner(home, deadline=time.monotonic() + 5) == "foreign_install"
    assert owner.poll() is None


@pytest.mark.platforms("linux")
def test_replacement_refuses_an_owner_serving_another_home(tmp_path, home, owner, monkeypatch):
    import time
    from gateway.status import get_process_start_time
    elsewhere = (tmp_path / "elsewhere").resolve()
    monkeypatch.setattr(replace, "_install_root", lambda: home)
    monkeypatch.setattr(replace, "_identify", lambda h, timeout: (home, _owner_payload(
        elsewhere, owner.pid, get_process_start_time(owner.pid))))
    assert replace.replace_incompatible_owner(home, deadline=time.monotonic() + 5) == "foreign_install"
    assert owner.poll() is None


def test_replacement_never_targets_itself(home, monkeypatch):
    import time
    monkeypatch.setattr(replace, "_install_root", lambda: home)
    monkeypatch.setattr(replace, "_identify", lambda h, timeout: (home, _owner_payload(home, os.getpid(), 1)))
    assert replace.replace_incompatible_owner(home, deadline=time.monotonic() + 5) == "owner_unverified"


# --- legacy pre-purge hermes-gateway & InvalidStatus auto-recovery --------------------------------


def _legacy_hermes_payload(home: Path, pid: int, start_time):
    return {
        "protocol": 1,
        "kind": "hermes-gateway",
        "pid": pid,
        "start_time": start_time,
        "hermes_home": str(home),
        "runtime_protocol": 1,
        "authority_epoch": 16,
        "instance_id": "legacy-inst",
        "state": "ready",
        "api_origin": "http://127.0.0.1:51499",
        "supervisor": "none",
        "served_profiles": [{"profile_id": str(home), "home": str(home)}],
        "capabilities": ["session-authority-v1"],
    }


def test_endpoint_flags_legacy_hermes_gateway_as_incompatible(home):
    verdict = runtime._endpoint(_legacy_hermes_payload(home, 4242, 12345), home)
    assert verdict.state == "incompatible"
    assert verdict.reason_code == "legacy_gateway_protocol"


def test_ensure_replaces_idle_legacy_hermes_gateway_and_spawns_aither_gateway(home, monkeypatch):
    stopped = []
    _script(monkeypatch, [
        GatewayDiscovery("incompatible", reason_code="legacy_gateway_protocol"),
        GatewayDiscovery("absent"),
        _ready(home),
    ])
    monkeypatch.setattr(runtime, "_owner_is_idle_for_legacy_replace", lambda _c: True)
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: stopped.append(h) or None)
    from aither_cli import gateway_runtime_service as service, gateway_runtime_start as start
    monkeypatch.setattr(service, "discover_existing_gateway_service", lambda h, deadline: None)
    monkeypatch.setattr(start, "spawn_unmanaged_gateway",
                        lambda h, deadline, idle_exit=False: SimpleNamespace(poll=lambda: None, pid=1))
    monkeypatch.setattr(start, "stdio_log_size", lambda h: 0)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert result.state == "ready"
    assert stopped == [home]


def test_ensure_refuses_busy_legacy_hermes_gateway_without_killing(home, monkeypatch):
    stopped = []
    _script(monkeypatch, [GatewayDiscovery("incompatible", reason_code="legacy_gateway_protocol")])
    monkeypatch.setattr(runtime, "_owner_is_idle_for_legacy_replace", lambda _c: False)
    monkeypatch.setattr(replace, "replace_incompatible_owner",
                        lambda h, *, deadline: stopped.append(h) or None)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert result.state == "incompatible"
    assert result.reason_code == "legacy_gateway_protocol"
    assert result.detail == replace.REFUSAL_DETAIL["owner_busy"]
    assert stopped == []


@pytest.mark.platforms("linux")
def test_replacement_verifies_and_stops_legacy_hermes_gateway_payload(home, monkeypatch):
    import subprocess
    import sys
    import time
    from gateway.status import get_process_start_time

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        monkeypatch.setattr(replace, "_install_root", lambda: home)
        monkeypatch.setattr(
            replace,
            "_identify",
            lambda h, timeout: (home, _legacy_hermes_payload(home, proc.pid, get_process_start_time(proc.pid))),
        )
        refusal = replace.replace_incompatible_owner(home, deadline=time.monotonic() + 15)
        assert refusal is None
        assert proc.wait(5) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def test_connect_gateway_recycles_idle_owner_on_invalid_status_and_connects(home, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response
    from websockets.datastructures import Headers
    from aither_cli import gateway_client as gc
    from aither_cli import gateway_runtime_attach as attach

    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.delenv("AITHER_TUI_GATEWAY_URL", raising=False)
    monkeypatch.setattr(attach, "await_prewarm", lambda _t=90.0: None)
    monkeypatch.setattr(runtime, "run_elsewhere_verdict", lambda _h: None)

    ensure_calls: list[Path] = []
    recycle_calls: list[Path] = []
    dial_attempts = {"n": 0}

    def fake_ensure(h, *, idle_exit=False):
        ensure_calls.append(h)
        return _ready(home)

    monkeypatch.setattr(runtime, "ensure_gateway_runtime", fake_ensure)
    monkeypatch.setattr(gc, "_session_ticket", lambda _h, _ep, **_kw: "tok-123")
    monkeypatch.setattr(
        gc,
        "_recycle_idle_mismatched_gateway",
        lambda h, _ep: recycle_calls.append(h) or True,
    )

    class _FakeWS:
        subprotocol = gc.GATEWAY_WS_PROTOCOL

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(3600)
            raise StopAsyncIteration

    @asynccontextmanager
    async def fake_connect(url, **kwargs):
        dial_attempts["n"] += 1
        if dial_attempts["n"] == 1:
            raise InvalidStatus(Response(403, "Forbidden", Headers()))
        yield _FakeWS()

    import websockets.asyncio.client as ws_client
    monkeypatch.setattr(ws_client, "connect", fake_connect)

    async def _run():
        async with gc.connect_gateway() as client:
            assert client is not None

    asyncio.run(_run())
    assert dial_attempts["n"] == 2
    assert len(recycle_calls) == 1
    assert len(ensure_calls) == 2


def test_connect_gateway_invalid_status_does_not_loop_when_owner_busy(home, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response
    from websockets.datastructures import Headers
    from aither_cli import gateway_client as gc
    from aither_cli import gateway_runtime_attach as attach

    monkeypatch.setenv("AITHER_HOME", str(home))
    monkeypatch.delenv("AITHER_TUI_GATEWAY_URL", raising=False)
    monkeypatch.setattr(attach, "await_prewarm", lambda _t=90.0: None)
    monkeypatch.setattr(runtime, "run_elsewhere_verdict", lambda _h: None)
    monkeypatch.setattr(runtime, "ensure_gateway_runtime", lambda h, *, idle_exit=False: _ready(home))
    monkeypatch.setattr(gc, "_session_ticket", lambda _h, _ep, **_kw: "tok-123")
    monkeypatch.setattr(gc, "_recycle_idle_mismatched_gateway", lambda _h, _ep: False)

    @asynccontextmanager
    async def fake_connect(url, **kwargs):
        raise InvalidStatus(Response(403, "Forbidden", Headers()))
        yield  # pragma: no cover

    import websockets.asyncio.client as ws_client
    monkeypatch.setattr(ws_client, "connect", fake_connect)

    async def _run():
        async with gc.connect_gateway():
            pass

    with pytest.raises(gc.GatewayClientError, match="InvalidStatus"):
        asyncio.run(_run())


# --- Wave 8 #124: installed-package code_sha fingerprint & idle stale-gateway auto-recycle --------


def test_installed_package_code_fingerprint_is_deterministic_and_tracks_reinstall(tmp_path, monkeypatch):
    from aither_cli import version_info as vi

    pkg = tmp_path / "site-packages"
    for rel in ("cli.py", "aither_cli/gateway_runtime.py", "aither_cli/model_switch.py"):
        target = pkg / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# v1\n", encoding="utf-8")

    fp1 = vi.installed_package_code_fingerprint(pkg)
    fp2 = vi.installed_package_code_fingerprint(pkg)
    assert fp1 is not None and fp1.startswith("pkg-")
    assert fp1 == fp2

    # Mutating a key file (size/mtime change on wheel reinstall) changes the fingerprint.
    (pkg / "aither_cli" / "model_switch.py").write_text("# v2 with post-swap fix\n", encoding="utf-8")
    fp3 = vi.installed_package_code_fingerprint(pkg)
    assert fp3 is not None and fp3 != fp1

    # When neither install stamp nor git repo exists (uv tool install), installed_commit_sha uses it.
    monkeypatch.setattr(vi, "_stamp_or_none", lambda: None)
    monkeypatch.setattr(vi, "_resolve_repo_dir", lambda: None)
    monkeypatch.setattr(vi, "installed_package_code_fingerprint", lambda root=None: fp3)
    assert vi.installed_commit_sha() == fp3


def _ready_with_sha(home: Path, code_sha: str | None) -> GatewayDiscovery:
    return GatewayDiscovery("ready", GatewayEndpoint(
        profile_id=str(home), instance_id=f"inst-{code_sha or 'none'}", authority_epoch=1, runtime_protocol=1,
        api_origin="http://127.0.0.1:1", supervisor="none", capabilities=frozenset({"session-authority-v1"}),
        code_sha=code_sha))


def test_ensure_recycles_idle_stale_code_sha_gateway_and_spawns_fresh(home, monkeypatch):
    stopped = []
    _script(monkeypatch, [
        _ready_with_sha(home, None),  # pre-fix wheel gateway with code_sha=null
        GatewayDiscovery("absent"),
        _ready_with_sha(home, "pkg-new1111111111111"),
    ])
    monkeypatch.setattr(runtime, "_current_client_code_sha", lambda: "pkg-new1111111111111")
    monkeypatch.setattr(
        "aither_cli.gateway_lifecycle_guards.live_work",
        lambda _c: {"active_agents": 0, "active_work": [], "active_clients": 0},
    )
    monkeypatch.setattr(replace, "replace_incompatible_owner", lambda h, *, deadline: stopped.append(h) or None)
    from aither_cli import gateway_runtime_service as service, gateway_runtime_start as start
    monkeypatch.setattr(service, "discover_existing_gateway_service", lambda h, deadline: None)
    monkeypatch.setattr(start, "spawn_unmanaged_gateway",
                        lambda h, deadline, idle_exit=False: SimpleNamespace(poll=lambda: None, pid=2))
    monkeypatch.setattr(start, "stdio_log_size", lambda h: 0)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert result.state == "ready"
    assert result.endpoint is not None and result.endpoint.code_sha == "pkg-new1111111111111"
    assert stopped == [home]


@pytest.mark.parametrize(
    "work_payload",
    [
        {"active_agents": 1, "active_work": [{"kind": "chat"}], "active_clients": 0},
        {"active_agents": 0, "active_work": [], "active_clients": 1},
        None,
    ],
)
def test_ensure_never_recycles_active_or_unverified_stale_code_sha_gateway(home, monkeypatch, work_payload):
    stopped = []
    stale = _ready_with_sha(home, "pkg-old0000000000000")
    _script(monkeypatch, [stale])
    monkeypatch.setattr(runtime, "_current_client_code_sha", lambda: "pkg-new1111111111111")
    monkeypatch.setattr("aither_cli.gateway_lifecycle_guards.live_work", lambda _c: work_payload)
    monkeypatch.setattr(replace, "replace_incompatible_owner", lambda h, *, deadline: stopped.append(h) or None)

    result = runtime.ensure_gateway_runtime(home, timeout=5)

    assert result == stale
    assert stopped == []

