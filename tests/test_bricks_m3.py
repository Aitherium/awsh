"""M3 tests for awsh bricks CLI, ~/.local/bin resolution without PATH, and 12 PyPI / 3 MONO alignment."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aither_cli import cognitive_cli


def test_which_cmd_finds_local_bin_when_path_omits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")

    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    adk_bin = local_bin / "adk"
    adk_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    adk_bin.chmod(0o755)

    found = cognitive_cli._which_cmd("adk")
    assert found == str(adk_bin)


def test_cmd_bricks_status_and_install_plan_m3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AITHER_HOME_OVERRIDE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")

    # Put awneuron in ~/.local/bin (not on PATH)
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    awneuron = local_bin / "awneuron"
    awneuron.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    awneuron.chmod(0o755)

    rc_json = cognitive_cli.cmd_bricks(SimpleNamespace(bricks_command="status", no_planes=True, json=True))
    assert rc_json == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total_count"] == 15
    assert report["pypi_total_count"] == 12
    assert report["bricks"]["awneuron"]["ready"] is True
    assert report["bricks"]["awneuron"]["pypi_published"] is True
    assert report["bricks"]["awmodel"]["pypi_published"] is True
    assert report["bricks"]["awharness"]["pypi_published"] is False

    # Text status output marks [MONO] monorepo/source-only and prints PyPI install when any PyPI brick is missing
    cognitive_cli._print_bricks_status(
        {
            "ready_count": 1,
            "total_count": 2,
            "pypi_ready_count": 0,
            "pypi_total_count": 1,
            "install_cmd": "pip install awseal",
            "bricks": {
                "awseal": {"ready": False, "pypi_published": True, "version": "", "cli": ""},
                "awharness": {"ready": False, "pypi_published": False, "version": "", "cli": ""},
            },
        }
    )
    out_text = capsys.readouterr().out
    assert "[MONO]" in out_text
    assert "monorepo/source-only" in out_text
    assert "PyPI install: pip install awseal" in out_text

    rc_plan = cognitive_cli.cmd_bricks(SimpleNamespace(bricks_command="install-plan", include_optional=False, json=True))
    assert rc_plan == 0
    plan = json.loads(capsys.readouterr().out)
    assert len(plan["pypi_packages"]) == 12
    assert "awneuron" in plan["pypi_packages"]
    assert "awmodel" in plan["pypi_packages"]
    assert {b["id"] for b in plan["optional_monorepo_bricks"]} == {"microsec", "awharness", "awengine"}
