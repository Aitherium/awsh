"""A host that mirrors the served profile into AITHER_HOME must not flip launch-home identity.

Aither WebUI serves several profiles from one process and, for legacy readers, mirrors the active
turn's profile into ``os.environ["AITHER_HOME"]`` while also installing the context-local override.
Every "is this task routed / is this the launch home" decision that compared the override with the
live env var then saw the served home as the launch home: MCP connections were keyed by bare name
(shared across profiles), the launch residue was never stripped from the served profile's child env,
the launch profile's bridged allow-all grant was seeded into the served profile's secret scope, and
the served profile's ``terminal.*`` config was bridged into the shared process env.
``aither_constants.pin_process_aither_home`` gives such hosts one stable anchor for all of them.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import aither_constants
from aither_cli.profile_env import is_process_home
from agent.secret_scope import serves_routed_profile
from aither_cli.env_loader import _process_aither_home
from terminal_backends.local import _is_routed_home
from tools.mcp.models import _server_key


def _under(home, fn):
    """Run *fn* with *home* installed as the task's Aither-home override."""
    token = aither_constants.set_aither_home_override(home)
    try:
        return fn()
    finally:
        aither_constants.reset_aither_home_override(token)


# name -> "does this decision treat *home* as a routed (non-launch) profile?"
ROUTED = {
    "secret_scope.serves_routed_profile": lambda home: _under(home, serves_routed_profile),
    "profile_env.is_process_home": lambda home: not is_process_home(home),
    "environments.local._is_routed_home": lambda home: _is_routed_home(home),
    "env_loader._process_aither_home": lambda home: _process_aither_home().resolve() != Path(home).resolve(),
    "mcp_tool_scope._server_key": lambda home: _under(home, lambda: _server_key("atlassian")) != "atlassian",
}


@pytest.fixture
def homes(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    served = tmp_path / "profiles" / "served"
    launch.mkdir()
    served.mkdir(parents=True)
    monkeypatch.setenv("AITHER_HOME", str(launch))
    monkeypatch.setattr(aither_constants, "_PINNED_PROCESS_AITHER_HOME", None)
    return launch, served


@pytest.mark.parametrize("decision", sorted(ROUTED))
def test_pinned_launch_home_survives_a_mirrored_aither_home(homes, monkeypatch, decision):
    launch, served = homes
    routed = ROUTED[decision]
    aither_constants.pin_process_aither_home(launch)
    monkeypatch.setenv("AITHER_HOME", str(served))  # the host's per-turn mirror

    assert routed(served) is True
    assert routed(launch) is False
    # The served profile's MCP connection is its own, keyed by its home, not a bare shared name.
    assert _under(served, lambda: _server_key("atlassian")) == (aither_constants.aither_home_key(served), "atlassian")
    # Process-asset readers keep following the env var: only routing decisions use the pin.
    assert aither_constants.get_process_aither_home() == served
    assert aither_constants.get_routing_process_aither_home() == launch


@pytest.mark.parametrize("decision", sorted(ROUTED))
def test_unpinned_or_cleared_pin_keeps_aither_home_semantics(homes, monkeypatch, decision):
    launch, served = homes
    routed = ROUTED[decision]
    for _ in ("never pinned", "pinned then cleared"):
        monkeypatch.setenv("AITHER_HOME", str(launch))
        assert routed(served) is True
        assert routed(launch) is False
        monkeypatch.setenv("AITHER_HOME", str(served))  # mirrored: the env var IS the launch home
        assert routed(served) is False
        aither_constants.pin_process_aither_home(launch)
        aither_constants.pin_process_aither_home(None)
