"""Tests for ``awsh_entry`` defense-in-depth against ``PYTHONPATH`` ``aither_cli.py`` shadowing."""

from __future__ import annotations

import os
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
