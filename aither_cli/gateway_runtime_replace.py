"""Replace a gateway left running by an older Aither on this install's own home.

After an upgrade the old daemon keeps answering the home's control socket, but its ``identify`` has
no ``runtime_protocol`` (it predates the session-authority runtime). Every client of this version
ensures through :func:`aither_cli.gateway_runtime.ensure_gateway_runtime` (the TUI bootstrap,
Desktop's ``aither gateway ensure``, ``aither chat``), so ensure replaces that owner once, exactly as
``aither gateway stop`` would stop it (a planned-stop marker in the owner's home, then SIGTERM; a
bounded wait; a start-time-guarded force kill), and then starts the current one the normal way.

Refused, never stopped:
- a gateway that speaks a NEWER runtime protocol than this client (a downgrade must not kill it);
- a gateway of another install: its home resolves outside this install's root (a profile symlinked
  into another AITHER root), or the process serves another home than the socket that answered;
- anything whose ``identify`` cannot be pinned to one live process (pid/start time disagree, our
  own process, not a gateway).
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

# Graceful drain before the guarded force kill; an idle old gateway exits in well under a second.
_GRACEFUL_STOP_SECONDS = 10.0
_FORCED_STOP_SECONDS = 5.0

# One line each, short enough for the TUI's activity row after its "gateway incompatible: " prefix.
REFUSAL_DETAIL = {
    "owner_newer": "a newer Aither's gateway owns this profile; update Aither or run: aither gateway stop",
    "foreign_install": "another Aither install's gateway owns this profile; stop it there: aither gateway stop",
    "owner_unverified": "an older Aither gateway owns this profile and was not verified; run: aither gateway stop",
    "owner_busy": "an older gateway with active turns owns this profile; wait for turns to finish or run: aither gateway stop",
    "owner_did_not_exit": "an older Aither gateway owns this profile and did not stop; run: aither gateway stop",
    "owner_unreachable": "an older Aither gateway owns this profile; run: aither gateway stop",
}


def _install_root() -> Path:
    from aither_constants import get_default_aither_root
    return Path(get_default_aither_root()).resolve()


def _identify(home: Path, timeout: float) -> tuple[Path, dict] | None:
    """``(control_home, identify payload)`` of the process answering for *home*: its own socket, or
    the default multiplexer's for a served named profile (the same order discovery uses)."""
    from aither_cli.gateway_runtime_discovery import query_identify
    from aither_cli.gateway_runtime_multiplex import multiplexer_root_for
    for control in (home, multiplexer_root_for(home)):
        if control is None:
            continue
        try:
            return control, query_identify(control, timeout=timeout)
        except (FileNotFoundError, ConnectionRefusedError):
            continue
    return None


def _same(a: Any, b: Path) -> bool:
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(b.resolve()))
    except (OSError, TypeError, ValueError):
        return False


def _within_install(home: Path, root: Path) -> bool:
    home = home.resolve()
    return home == root or (home.parent == root / "profiles")


def _verified_owner(control: Path, payload: dict) -> tuple[int, Any] | str:
    from gateway.status import _ACCEPTED_GATEWAY_KINDS, _pid_exists, get_process_start_time, start_time_fingerprints_match
    protocol = payload.get("runtime_protocol")
    if type(protocol) is int and protocol > 1:
        return "owner_newer"
    owner_home = payload.get("aither_home") or payload.get("hermes_home")
    if not _within_install(control, _install_root()) or not _same(owner_home, control):
        return "foreign_install"
    pid, recorded = payload.get("pid"), payload.get("start_time")
    if (payload.get("kind") not in _ACCEPTED_GATEWAY_KINDS or type(pid) is not int or pid <= 1
            or pid in {os.getpid(), os.getppid()} or recorded is None or not _pid_exists(pid)):
        return "owner_unverified"
    current = get_process_start_time(pid)
    try:
        if current is None or not start_time_fingerprints_match(recorded, current):
            return "owner_unverified"
    except (TypeError, ValueError):
        return "owner_unverified"
    return pid, current


def _write_planned_stop(control: Path, pid: int, start_time: Any) -> None:
    """The marker ``aither gateway stop`` writes, in the OWNER's home (it reads its own), so the old
    gateway exits as a planned stop: clean exit, ``stopped`` persisted, no supervisor revival."""
    from gateway.status import _PLANNED_STOP_MARKER_FILENAME, _utc_now_iso, _write_marker
    _write_marker(control / _PLANNED_STOP_MARKER_FILENAME, {
        "target_pid": pid, "target_start_time": start_time,
        "stopper_pid": os.getpid(), "written_at": _utc_now_iso(),
    })


def _wait_gone(pid: int, seconds: float) -> bool:
    from gateway.status import _pid_exists
    end = time.monotonic() + max(seconds, 0.0)
    while _pid_exists(pid):
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)
    return True


def sessions_only_owner_replaceable(home: Path | None = None, pid: int | None = None) -> bool:
    """*home*'s gateway (*pid*, else the live one) runs ``--sessions-only`` and is idle, so a full start may
    end it. One with live work (a dashboard turn, a manual Run now), or one that cannot say, is left
    running, as ``gateway stop`` would not end it without asking: this says so and answers False."""
    from gateway.run_sessions_only import running_gateway_is_sessions_only
    from aither_constants import get_aither_home
    target = Path(home) if home is not None else Path(get_aither_home())
    if not running_gateway_is_sessions_only(target, pid):
        return False
    from aither_cli.gateway_runtime import _owner_has_live_work
    if _owner_has_live_work(target):
        print("ℹ The dashboard's sessions-only gateway has live work (a chat turn or a job), so it was left "
              "running. Start the full gateway once that work ends, or end it first: aither gateway stop")
        return False
    return True


def retire_sessions_only_owner(home: Path | None = None, pid: int | None = None, *, seconds: float = 20.0) -> bool:
    """A full start found *home*'s gateway (*pid*, else the live one) running ``--sessions-only`` (the
    dashboard's): end it through the planned stop so the full gateway takes over. True once it is gone;
    False when no such idle gateway runs or it would not stop (the caller then reports it as running)."""
    from aither_constants import get_aither_home
    target = Path(home) if home is not None else Path(get_aither_home())
    if not sessions_only_owner_replaceable(target, pid):
        return False
    print("↻ Replacing the dashboard's sessions-only gateway with the full gateway")
    return replace_incompatible_owner(target, deadline=time.monotonic() + seconds) is None


def replace_incompatible_owner(home: Path, *, deadline: float) -> str | None:
    """Stop the older-Aither gateway answering for *home*; None once it is gone, else a refusal code
    (see :data:`REFUSAL_DETAIL`). Never starts anything: the caller's ensure loop does that."""
    from gateway.status import terminate_pid
    budget = deadline - time.monotonic()
    if budget <= 0:
        return "owner_unreachable"
    try:
        found = _identify(home, timeout=min(2.0, budget))
    except (OSError, ValueError, TypeError):  # timeout, refused/denied peer, malformed reply
        return "owner_unreachable"
    if found is None:
        return None  # it is already gone: nothing to replace
    control, payload = found
    verdict = _verified_owner(control, payload)
    if isinstance(verdict, str):
        return verdict
    pid, start_time = verdict
    _write_planned_stop(control, pid, start_time)
    graceful = min(_GRACEFUL_STOP_SECONDS, max(deadline - time.monotonic() - _FORCED_STOP_SECONDS, 1.0))
    try:
        if os.name != "nt":
            # Windows has no SIGTERM for an asyncio loop: the marker watcher IS its graceful stop.
            terminate_pid(pid, expected_start_time=start_time)
        if _wait_gone(pid, graceful):
            return None
        terminate_pid(pid, force=True, expected_start_time=start_time)
    except ProcessLookupError:
        return None
    except (PermissionError, OSError):
        return "owner_did_not_exit" if not _wait_gone(pid, 0) else None
    return None if _wait_gone(pid, _FORCED_STOP_SECONDS) else "owner_did_not_exit"


def replace_unresponsive_owner(home: Path, *, deadline: float) -> str | None:
    """Terminate a wedged/hung local gateway daemon on *home* whose control socket timed out.

    Unlike :func:`replace_incompatible_owner`, this does not call ``_identify`` (which blocks or
    times out on a hung daemon). Instead it verifies the PID recorded in ``gateway.pid`` /
    ``gateway.lock`` against this install's home and live start time, writes the planned-stop
    marker, sends SIGTERM then SIGKILL if still wedged, and cleans up a stale ``gateway.sock``.
    Returns ``None`` when the hung owner is gone (or none was alive), else a refusal code.
    """
    from gateway.status import (
        _get_process_start_time,
        _live_pid_from_record,
        _read_json_file,
        _record_matches_live_gateway_pid,
        recorded_gateway_home_conflicts,
        terminate_pid,
    )

    resolved_home = home.resolve()
    if not _within_install(resolved_home, _install_root()):
        return "foreign_install"

    target_pid: int | None = None
    target_start: Any = None
    for fname in ("gateway.pid", "gateway.lock"):
        record = _read_json_file(resolved_home / fname, bare_pid_ok=True)
        if not isinstance(record, dict):
            continue
        if record.get("supervisor") == "external":
            return "owner_busy"
        pid = _live_pid_from_record(record)
        if pid is None or pid <= 1 or pid in {os.getpid(), os.getppid()}:
            continue
        recorded_start = record.get("start_time")
        live_start = _get_process_start_time(pid)
        if recorded_start is None or live_start is None or recorded_start != live_start:
            continue
        if recorded_gateway_home_conflicts(record, expected_home=resolved_home):
            continue
        if not _record_matches_live_gateway_pid(record, pid):
            continue
        target_pid = pid
        target_start = live_start
        break

    if target_pid is None:
        # No live verified gateway PID — remove any stale socket so a fresh gateway can bind cleanly.
        sock_path = resolved_home / "gateway.sock"
        try:
            if sock_path.exists() or sock_path.is_socket():
                sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    _write_planned_stop(resolved_home, target_pid, target_start)
    budget = max(0.5, deadline - time.monotonic())
    graceful = min(4.0, max(0.5, budget * 0.5))
    try:
        if os.name != "nt":
            terminate_pid(target_pid, expected_start_time=target_start)
        if not _wait_gone(target_pid, graceful):
            terminate_pid(target_pid, force=True, expected_start_time=target_start)
            if not _wait_gone(target_pid, min(3.0, max(0.5, deadline - time.monotonic()))):
                return "owner_did_not_exit"
    except ProcessLookupError:
        pass
    except (PermissionError, OSError):
        return "owner_did_not_exit" if not _wait_gone(target_pid, 0) else None

    try:
        (resolved_home / "gateway.sock").unlink(missing_ok=True)
    except OSError:
        pass
    return None
