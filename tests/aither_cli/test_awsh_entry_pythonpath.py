"""Tests for ``awsh_entry`` defense-in-depth against ``PYTHONPATH`` ``aither_cli.py`` shadowing."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_strip_shadowing_sys_path_removes_standalone_aither_cli_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import awsh_entry

    shadow_dir = tmp_path / "shadow_repo"
    shadow_dir.mkdir()
    (shadow_dir / "aither_cli.py").write_text("raise RuntimeError('shadowed')\n", encoding="utf-8")

    unrelated_dir = tmp_path / "unrelated_lib"
    unrelated_dir.mkdir()
    (unrelated_dir / "helper_mod.py").write_text("X = 1\n", encoding="utf-8")

    fake_sys_path = [str(shadow_dir), str(unrelated_dir), str(REPO_ROOT)]
    monkeypatch.setattr(sys, "path", list(fake_sys_path))

    # Simulate a pre-loaded non-package aither_cli module getting evicted.
    fake_mod = types.ModuleType("aither_cli")
    saved_mod = sys.modules.get("aither_cli")
    monkeypatch.setitem(sys.modules, "aither_cli", fake_mod)

    awsh_entry._strip_shadowing_sys_path()

    assert str(shadow_dir) not in sys.path
    assert str(unrelated_dir) in sys.path
    assert os.path.realpath(sys.path[0]) == os.path.realpath(str(REPO_ROOT))
    assert "aither_cli" not in sys.modules

    if saved_mod is not None:
        monkeypatch.setitem(sys.modules, "aither_cli", saved_mod)


def test_awsh_entry_main_pops_npm_launcher_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    """awsh_entry.main() clears AWSH_NPM_LAUNCHER_DEPTH before delegating to aither_cli.main."""
    import awsh_entry

    seen_in_cli_main: list[str | None] = []

    def _fake_cli_main() -> int:
        seen_in_cli_main.append(os.environ.get("AWSH_NPM_LAUNCHER_DEPTH"))
        return 0

    fake_pkg = types.ModuleType("aither_cli")
    fake_pkg.__path__ = [str(REPO_ROOT / "aither_cli")]  # type: ignore[attr-defined]
    fake_main_mod = types.ModuleType("aither_cli.main")
    fake_main_mod.main = _fake_cli_main  # type: ignore[attr-defined]

    monkeypatch.setenv("AWSH_NPM_LAUNCHER_DEPTH", "1")
    monkeypatch.setitem(sys.modules, "aither_cli", fake_pkg)
    monkeypatch.setitem(sys.modules, "aither_cli.main", fake_main_mod)

    rc = awsh_entry.main()

    assert rc == 0
    assert seen_in_cli_main == [None]
    assert "AWSH_NPM_LAUNCHER_DEPTH" not in os.environ


def test_awsh_entry_subprocess_survives_shadowing_pythonpath(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "monorepo_like"
    shadow_dir.mkdir()
    (shadow_dir / "aither_cli.py").write_text(
        "raise RuntimeError('should never be imported by awsh_entry')\n",
        encoding="utf-8",
    )

    fake_home = tmp_path / "home"
    fake_home.mkdir()

    env = os.environ.copy()
    env["PYTHONPATH"] = str(shadow_dir)
    env["HOME"] = str(fake_home)

    for script in (REPO_ROOT / "awsh_entry.py", REPO_ROOT / "awsh"):
        proc = subprocess.run(
            [sys.executable, str(script), "--version"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"{script.name} failed: {proc.stdout}\n{proc.stderr}"
        assert proc.stdout.strip(), f"{script.name} printed empty --version output"


def test_awsh_entry_subprocess_clears_depth_for_nested_invocation(tmp_path: Path) -> None:
    """Real subprocess verifies AWSH_NPM_LAUNCHER_DEPTH is cleared so nested awsh calls succeed."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["AWSH_NPM_LAUNCHER_DEPTH"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT)

    # 1. Run real awsh_entry.main() with AWSH_NPM_LAUNCHER_DEPTH=1, confirm it is
    #    removed from os.environ (both on fast-path --version and after returning),
    #    and run a nested child subprocess inheriting os.environ.
    node_bin = shutil.which("node")
    launcher_mjs = REPO_ROOT / "packages" / "awsh-npm" / "bin" / "awsh.mjs"
    nested_cmd: list[str]

    if node_bin and os.name != "nt" and launcher_mjs.is_file():
        bin_dir = tmp_path / "native-bin"
        bin_dir.mkdir()
        native_wrapper = bin_dir / "aither"
        native_wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{REPO_ROOT / "awsh_entry.py"}" "$@"\n',
            encoding="utf-8",
        )
        native_wrapper.chmod(native_wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env["AITHER_BIN_DIR"] = str(bin_dir)
        nested_cmd = [node_bin, str(launcher_mjs), "--version"]

        # Sanity check: direct shim invocation with AWSH_NPM_LAUNCHER_DEPTH=1 still aborts.
        abort_proc = subprocess.run(
            nested_cmd,
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert abort_proc.returncode == 1, f"Expected shim loop guard to abort: {abort_proc.stderr}"
        assert "AWSH_NPM_LAUNCHER_DEPTH" in abort_proc.stderr
    else:
        nested_cmd = [sys.executable, str(REPO_ROOT / "awsh_entry.py"), "--version"]

    probe_code = (
        "import json, os, subprocess, sys, awsh_entry\n"
        "assert os.environ.get('AWSH_NPM_LAUNCHER_DEPTH') == '1'\n"
        "nested_cmd = json.loads(os.environ['TEST_NESTED_CMD'])\n"
        "sys.argv = ['awsh', '--version']\n"
        "try:\n"
        "    awsh_entry.main()\n"
        "except SystemExit as exc:\n"
        "    assert exc.code in (0, None), f'unexpected exit: {exc.code}'\n"
        "assert 'AWSH_NPM_LAUNCHER_DEPTH' not in os.environ, 'depth env var leaked'\n"
        "nested = subprocess.run(nested_cmd, capture_output=True, text=True, check=False)\n"
        "assert nested.returncode == 0, f'nested failed ({nested.returncode}): {nested.stdout}\\n{nested.stderr}'\n"
        "assert nested.stdout.strip(), 'nested produced empty output'\n"
    )
    env["TEST_NESTED_CMD"] = json.dumps(nested_cmd)

    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"subprocess probe failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
