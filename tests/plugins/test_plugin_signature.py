"""Behavior contract tests for fail-closed Ed25519 external plugin verification (#011)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from plugins.plugin_loader import load_plugin_module
from plugins.plugin_signature import SIGNATURE_FILE, plugin_tree_sha256


def _write_plugin(plugin_dir: Path, body: str = "LOADED = True\n") -> None:
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "__init__.py").write_text(body, encoding="utf-8")


def _sign_plugin(plugin_dir: Path, priv: Ed25519PrivateKey) -> None:
    digest = plugin_tree_sha256(plugin_dir).encode("ascii")
    (plugin_dir / SIGNATURE_FILE).write_text(priv.sign(digest).hex() + "\n", encoding="utf-8")


def _cleanup_module(module_name: str) -> None:
    for name in tuple(sys.modules):
        if name == module_name or name.startswith(f"{module_name}."):
            sys.modules.pop(name, None)


def test_unsigned_external_plugin_is_refused_fail_closed_on_stock_install(tmp_path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    marker = tmp_path / "executed.txt"
    plugin_dir = tmp_path / "plugins" / "unsigned_demo"
    _write_plugin(plugin_dir, f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned')\n")
    mod_name = "_aither_sig_test.unsigned_demo"
    try:
        mod = load_plugin_module(
            mod_name,
            plugin_dir,
            parents=(),
            logger=logging.getLogger(__name__),
            synthetic_namespace="_aither_sig_test",
        )
        assert mod is None
        assert not marker.exists(), "unsigned external plugin code must never execute"
    finally:
        _cleanup_module(mod_name)
        _cleanup_module("_aither_sig_test")


def test_signed_external_plugin_loads_and_tampered_plugin_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    priv = Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()
    (tmp_path / "config.yaml").write_text(
        f"plugins:\n  signing_public_key: '{pub_hex}'\n",
        encoding="utf-8",
    )

    plugin_dir = tmp_path / "plugins" / "signed_demo"
    _write_plugin(plugin_dir, "LOADED = 'verified'\n")
    _sign_plugin(plugin_dir, priv)

    mod_name = "_aither_sig_test.signed_demo"
    try:
        mod = load_plugin_module(
            mod_name,
            plugin_dir,
            parents=(),
            logger=logging.getLogger(__name__),
            synthetic_namespace="_aither_sig_test",
        )
        assert mod is not None and mod.LOADED == "verified"
    finally:
        _cleanup_module(mod_name)

    # Tampering any byte invalidates the signature EVEN if allow_unsigned: true is set
    (tmp_path / "config.yaml").write_text(
        f"plugins:\n  signing_public_key: '{pub_hex}'\n  allow_unsigned: true\n",
        encoding="utf-8",
    )
    (plugin_dir / "__init__.py").write_text("LOADED = 'tampered'\n", encoding="utf-8")
    mod_tampered = "_aither_sig_test.signed_demo_tampered"
    try:
        res = load_plugin_module(
            mod_tampered,
            plugin_dir,
            parents=(),
            logger=logging.getLogger(__name__),
            synthetic_namespace="_aither_sig_test",
        )
        assert res is None
    finally:
        _cleanup_module(mod_tampered)
        _cleanup_module("_aither_sig_test")


def test_allow_unsigned_config_permits_local_dev_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("AITHER_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text("plugins:\n  allow_unsigned: true\n", encoding="utf-8")
    plugin_dir = tmp_path / "plugins" / "local_dev_demo"
    _write_plugin(plugin_dir, "DEV_OK = True\n")
    mod_name = "_aither_sig_test.local_dev_demo"
    try:
        mod = load_plugin_module(
            mod_name,
            plugin_dir,
            parents=(),
            logger=logging.getLogger(__name__),
            synthetic_namespace="_aither_sig_test",
        )
        assert mod is not None and mod.DEV_OK is True
    finally:
        _cleanup_module(mod_name)
        _cleanup_module("_aither_sig_test")
