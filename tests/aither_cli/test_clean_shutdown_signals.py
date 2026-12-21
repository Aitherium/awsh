"""Tests for clean ^C / ^C^C shutdown without atexit tracebacks."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import cli as cli_mod
from aither_cli import cli_single_query as csq
from aither_cli import main as main_mod


@pytest.fixture
def _restore_signals():
    saved = {}
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            sig = getattr(signal, name)
            saved[sig] = signal.getsignal(sig)
    try:
        yield saved
    finally:
        for sig, prev in saved.items():
            if prev is not None:
                signal.signal(sig, prev)


# ---------------------------------------------------------------------------
# 1. Interactive cli.run() never installs single-query _signal_handler_q
# ---------------------------------------------------------------------------


def test_interactive_cli_main_does_not_install_single_query_signal_handlers(monkeypatch):
    install_calls = []
    run_calls = []

    fake_cli = SimpleNamespace(
        run=lambda: run_calls.append("run"),
        show_banner=lambda: None,
        show_tools=lambda: None,
        show_toolsets=lambda: None,
    )
    monkeypatch.setattr(cli_mod, "_install_single_query_signal_handlers", lambda c: install_calls.append(c))
    monkeypatch.setattr(cli_mod, "_build_cli_from_args", lambda *a, **kw: fake_cli)
    monkeypatch.setattr(cli_mod, "_start_worktree_setup", lambda *a, **kw: None)
    monkeypatch.setattr("aither_cli.process_identity.register_self", lambda *a, **kw: None)
    monkeypatch.setattr("aither_cli.shared_profile_warning.shared_profile_warning", lambda: None)

    cli_mod.main()

    assert run_calls == ["run"]
    assert install_calls == []


def test_seeded_interactive_query_does_not_install_single_query_signal_handlers(monkeypatch):
    install_calls = []
    run_calls = []
    fake_cli = SimpleNamespace(run=lambda: run_calls.append("run"))

    monkeypatch.setattr(cli_mod, "_should_seed_interactive", lambda *a, **kw: True)
    monkeypatch.setattr(cli_mod, "_collect_query_images", lambda q, img: (q, []))
    monkeypatch.setattr(cli_mod, "_install_single_query_signal_handlers", lambda c: install_calls.append(c))

    csq._run_single_query_mode(fake_cli, "hello", None, quiet=False, oneshot=False)

    assert run_calls == ["run"]
    assert install_calls == []


# ---------------------------------------------------------------------------
# 2. Single-query signal handler restores/disarms cleanly on exit
# ---------------------------------------------------------------------------


def test_single_query_signal_handler_installs_and_disarms_idempotently(_restore_signals):
    before_sigint = signal.getsignal(signal.SIGINT)
    fake_cli = SimpleNamespace(agent=None)

    disarm = csq._install_single_query_signal_handlers(fake_cli)
    assert callable(disarm)
    armed = signal.getsignal(signal.SIGINT)
    assert armed is not before_sigint
    assert getattr(armed, "__name__", "") == "_signal_handler_q"

    disarm()
    assert signal.getsignal(signal.SIGINT) is before_sigint
    # Idempotent second call
    disarm()
    assert signal.getsignal(signal.SIGINT) is before_sigint


def test_run_single_query_mode_disarms_signal_handlers_in_finally(monkeypatch):
    events: list[str] = []

    def _fake_install(_cli):
        events.append("install")
        return lambda: events.append("disarm")

    fake_cli = SimpleNamespace(
        _claim_active_session=lambda *a, **kw: False,
        _single_query_mode=False,
    )
    monkeypatch.setattr(cli_mod, "_should_seed_interactive", lambda *a, **kw: False)
    monkeypatch.setattr(cli_mod, "_install_single_query_signal_handlers", _fake_install)
    monkeypatch.setattr(cli_mod, "_finalize_single_query", lambda _c: events.append("finalize"))
    monkeypatch.setattr("aither_cli.quiet_single_query.exit_single_query", lambda code: (_ for _ in ()).throw(SystemExit(code)))

    with pytest.raises(SystemExit) as exc:
        csq._run_single_query_mode(fake_cli, "hi", None, quiet=True, oneshot=True)
    assert exc.value.code == 1
    assert events == ["install", "disarm", "finalize"]


# ---------------------------------------------------------------------------
# 3. _signal_handler_q finalization & re-entrancy hardening
# ---------------------------------------------------------------------------


def test_signal_handler_q_during_finalization_never_sleeps_or_raises_and_exits_on_second_sigint(
    monkeypatch, _restore_signals
):
    sleep_calls = []
    interrupt_calls = []
    exit_codes = []

    monkeypatch.setattr(csq.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(cli_mod, "_interrupt_agent_for_signal", lambda *a: interrupt_calls.append(a))
    monkeypatch.setattr(csq.sys, "is_finalizing", lambda: True)
    monkeypatch.setattr(csq.os, "_exit", lambda code: exit_codes.append(code))

    disarm = csq._install_single_query_signal_handlers(SimpleNamespace(agent=object()))
    handler = signal.getsignal(signal.SIGINT)
    try:
        # First SIGINT during atexit/finalization: ignored cleanly so fast teardown finishes.
        handler(signal.SIGINT, None)
        assert sleep_calls == []
        assert interrupt_calls == []
        assert exit_codes == []

        # Second SIGINT (^C^C) during finalization: clean os._exit(130), zero traceback.
        handler(signal.SIGINT, None)
        assert sleep_calls == []
        assert interrupt_calls == []
        assert exit_codes == [128 + int(signal.SIGINT)]
    finally:
        disarm()


def test_signal_handler_q_reentrancy_skips_nested_sleep_and_unwinds_cleanly(monkeypatch, _restore_signals):
    interrupt_count = [0]
    fake_cli = SimpleNamespace(agent=object())
    handler_ref: list = []

    def _reentrant_interrupt(agent, signum):
        interrupt_count[0] += 1
        if interrupt_count[0] == 1:
            # Simulate second ^C arriving while outer handler is inside grace sleep.
            try:
                handler_ref[0](signum, None)
            except KeyboardInterrupt:
                # Matches _interrupt_agent_for_signal swallowing BaseException during sleep.
                return

    monkeypatch.setattr(cli_mod, "_arm_exit_watchdog_on_shutdown_signal", lambda: None)
    monkeypatch.setattr(cli_mod, "_interrupt_agent_for_signal", _reentrant_interrupt)
    monkeypatch.delenv("AITHER_KANBAN_TASK", raising=False)

    disarm = csq._install_single_query_signal_handlers(fake_cli)
    handler = signal.getsignal(signal.SIGINT)
    handler_ref.append(handler)

    try:
        with pytest.raises(KeyboardInterrupt):
            handler(signal.SIGINT, None)
        # Re-entrant second SIGINT skipped calling _interrupt_agent_for_signal a second time!
        assert interrupt_count[0] == 1
    finally:
        disarm()


# ---------------------------------------------------------------------------
# 4. _interrupt_agent_for_signal swallows KeyboardInterrupt during sleep
# ---------------------------------------------------------------------------


def test_interrupt_agent_for_signal_swallows_keyboard_interrupt_in_sleep(monkeypatch):
    interrupted = []
    monkeypatch.setattr(csq, "request_hard_interrupt", lambda agent, reason: interrupted.append(reason))
    monkeypatch.setattr(cli_mod, "_float_env", lambda _name, default: 1.5)
    monkeypatch.setattr(csq.time, "sleep", lambda _s: (_ for _ in ()).throw(KeyboardInterrupt()))

    # Must NOT raise KeyboardInterrupt out of the signal handler!
    csq._interrupt_agent_for_signal(object(), signal.SIGINT)
    assert interrupted and "received signal" in interrupted[0]


# ---------------------------------------------------------------------------
# 5. Clean shutdown SIGINT guard & main() KeyboardInterrupt exit 130
# ---------------------------------------------------------------------------


def test_clean_shutdown_sigint_guard_ignores_first_and_exits_130_on_second(monkeypatch, _restore_signals):
    exits: list[int] = []
    monkeypatch.setattr(csq.os, "_exit", lambda code: exits.append(code))

    handler = csq.install_clean_shutdown_sigint_guard()
    assert handler is not None
    assert signal.getsignal(signal.SIGINT) is handler

    handler(signal.SIGINT, None)
    assert exits == []

    handler(signal.SIGINT, None)
    assert exits == [130]


def test_main_catches_uncaught_keyboard_interrupt_and_exits_130(monkeypatch, _restore_signals):
    guard_called = []
    monkeypatch.setattr(main_mod, "_main_entry", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(csq, "install_clean_shutdown_sigint_guard", lambda: guard_called.append(True))

    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 130
    assert guard_called == [True]


# ---------------------------------------------------------------------------
# 6. cron/scheduler._shutdown_parallel_pool handles KeyboardInterrupt cleanly
# ---------------------------------------------------------------------------


def test_shutdown_parallel_pool_catches_keyboard_interrupt_and_falls_back(monkeypatch):
    from cron import scheduler as sched

    calls: list[tuple[bool, bool]] = []
    pool = MagicMock()

    def _fake_shutdown(*, wait=True, cancel_futures=False):
        calls.append((wait, cancel_futures))
        if wait:
            raise KeyboardInterrupt()

    pool.shutdown.side_effect = _fake_shutdown
    monkeypatch.setattr(sched, "_parallel_pools", {"home-a": pool})
    monkeypatch.setattr(sched, "_parallel_pool_max_workers", {"home-a": 4})

    # Must NOT raise KeyboardInterrupt out of atexit hook!
    sched._shutdown_parallel_pool()

    assert calls == [(True, False), (False, True)]
    assert sched._parallel_pools == {}
    assert sched._parallel_pool_max_workers == {}


# ---------------------------------------------------------------------------
# 7. Subprocess smoke tests: ^C^C during atexit & aither clean exit
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGINT semantics")
def test_subprocess_double_sigint_during_atexit_produces_zero_traceback():
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    script = textwrap.dedent(
        f"""
        import atexit, sys, time
        sys.path.insert(0, {repo_root!r})
        from aither_cli.cli_single_query import install_clean_shutdown_sigint_guard
        from cron import scheduler as sched

        class _SlowPool:
            def shutdown(self, wait=True, cancel_futures=False):
                if wait:
                    time.sleep(5.0)

        sched._parallel_pools["test"] = _SlowPool()
        install_clean_shutdown_sigint_guard()
        atexit.register(lambda: print("EXIT_HOOK_START", flush=True))
        print("READY", flush=True)
        """
    )
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        assert line == "READY"
        # Wait briefly for interpreter to enter atexit (_SlowPool.shutdown), then send ^C^C.
        time.sleep(0.15)
        os.kill(proc.pid, signal.SIGINT)
        time.sleep(0.05)
        os.kill(proc.pid, signal.SIGINT)
        _stdout, stderr = proc.communicate(timeout=5)
        assert proc.returncode == 130
        assert "Traceback" not in stderr
        assert "Exception ignored in atexit" not in stderr
        assert "KeyboardInterrupt" not in stderr
    finally:
        if proc.poll() is None:
            proc.kill()


def test_subprocess_aither_version_clean_exit_zero_traceback():
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    proc = subprocess.run(
        [sys.executable, "-m", "aither_cli.main", "--version"],
        cwd=repo_root,
        env={**os.environ, "PYTHONPATH": repo_root},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0
    assert "Traceback" not in proc.stderr
    assert "Exception ignored in atexit" not in proc.stderr
