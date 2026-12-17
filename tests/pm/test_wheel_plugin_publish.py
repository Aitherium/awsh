"""Wheel-install plugin publication (uv tool install / pip install / npx awsh).

When awsh / awsh-tui is installed from a wheel rather than a git checkout,
``pm.paths.repo_root()`` resolves to ``site-packages/`` which contains neither
``pyproject.toml`` nor ``uv.lock`` (only ``pm/uv.lock`` exists for PM's worker).
Plugin installation, enable/disable, and left-core startup auto-migration must
publish cleanly instead of failing with ``FileNotFoundError: .../site-packages/uv.lock``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from pm import install as pm_install
from pm import paths
from pm.package import InstallError
from pm.plugin_inputs import Selection, StagedUpdate


def _make_wheel_site(tmp_path: Path) -> Path:
    """Create a fake wheel site-packages/ tree with pm/uv.lock but NO root uv.lock or pyproject.toml."""
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    (site / "pm").mkdir(parents=True)
    (site / "pm" / "uv.lock").write_text("# pm runtime lock only\n", encoding="utf-8")
    (site / "pm" / "pyproject.toml").write_text("[project]\nname='pm'\nversion='0.1.0'\n", encoding="utf-8")
    # Fake wheel venv python binary
    py_bin = tmp_path / "venv" / "bin" / "python"
    py_bin.parent.mkdir(parents=True)
    py_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    py_bin.chmod(0o755)
    return site


def _make_staged_plugin(tmp_path: Path, name: str, deps: list[str] | None = None) -> Path:
    staged = tmp_path / "staged" / name
    staged.mkdir(parents=True)
    yaml_text = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        yaml_text += f"python_dependencies: {json.dumps(deps)}\n"
    (staged / "plugin.yaml").write_text(yaml_text, encoding="utf-8")
    (staged / "__init__.py").write_text(f'PLUGIN = "{name}"\n', encoding="utf-8")
    return staged


def test_is_wheel_package_distinguishes_wheel_from_checkout(tmp_path):
    site = _make_wheel_site(tmp_path)
    assert pm_install._is_wheel_package(site) is True

    # A checkout with pyproject.toml (even if uv.lock is missing) is NOT a wheel install
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text("[project]\nname='awsh'\n", encoding="utf-8")
    assert pm_install._is_wheel_package(checkout) is False


def test_wheel_staged_plugin_publishes_without_root_uv_lock(tmp_path, monkeypatch):
    site = _make_wheel_site(tmp_path)
    home = tmp_path / "hermes_home"
    (home / "plugins").mkdir(parents=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: [google]\n", encoding="utf-8")

    staged = _make_staged_plugin(tmp_path, "google")
    target = home / "plugins" / "google"

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(paths, "repo_root", lambda: site)

    pm_install.sync_venv(
        explicit=True,
        plugins=StagedUpdate({
            "staged": str(staged.resolve()),
            "target": str(target.absolute()),
            "old_metadata": {},
            "new_metadata": {"google": {"source": "google", "revision": "abc123"}},
            "target_digest": None,
        }),
    )

    assert (target / "plugin.yaml").is_file()
    assert (target / "__init__.py").read_text(encoding="utf-8") == 'PLUGIN = "google"\n'
    assert pm_install.venv_is_current(project_root=site) is True
    assert pm_install.drift() == {}


def test_wheel_plugin_selection_enables_zero_dep_plugin(tmp_path, monkeypatch):
    site = _make_wheel_site(tmp_path)
    home = tmp_path / "hermes_home"
    plugin_dir = home / "plugins" / "google"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.yaml").write_text("name: google\nversion: 1.0.0\n", encoding="utf-8")
    (home / "config.yaml").write_text("plugins:\n  enabled: []\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(paths, "repo_root", lambda: site)

    pm_install.sync_venv(
        explicit=True,
        plugins=Selection({
            "home": str(home),
            "enabled": ["google"],
            "disabled": [],
            "extra_dirs": [],
        }),
    )

    assert "google" in (home / "config.yaml").read_text(encoding="utf-8")


def test_wheel_plugin_with_unmet_dep_invokes_wheel_installer(tmp_path, monkeypatch):
    site = _make_wheel_site(tmp_path)
    home = tmp_path / "hermes_home"
    (home / "plugins").mkdir(parents=True)
    (home / "config.yaml").write_text("plugins:\n  enabled: [needs_pkg]\n", encoding="utf-8")

    staged = _make_staged_plugin(tmp_path, "needs_pkg", deps=["nonexistent-wheel-dep>=1.0"])
    target = home / "plugins" / "needs_pkg"

    installed_calls: list[tuple[Path, list[str]]] = []

    def _fake_install(target_site: Path, specs: list[str]) -> None:
        installed_calls.append((target_site, list(specs)))

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(paths, "repo_root", lambda: site)
    monkeypatch.setattr(pm_install, "_install_wheel_plugin_deps", _fake_install)

    pm_install.sync_venv(
        explicit=True,
        plugins=StagedUpdate({
            "staged": str(staged.resolve()),
            "target": str(target.absolute()),
            "old_metadata": {},
            "new_metadata": {"needs_pkg": {"source": "needs_pkg", "revision": "def456"}},
            "target_digest": None,
        }),
    )

    assert installed_calls == [(site, ["nonexistent-wheel-dep>=1.0"])]
    assert (target / "plugin.yaml").is_file()


def test_wheel_repair_returns_clear_error_not_enoent(tmp_path, monkeypatch):
    site = _make_wheel_site(tmp_path)
    home = tmp_path / "hermes_home"
    home.mkdir(parents=True)

    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(paths, "repo_root", lambda: site)

    with pytest.raises(InstallError) as exc:
        pm_install.sync_venv(repair=True)
    assert "wheel installer" in exc.value.cause
