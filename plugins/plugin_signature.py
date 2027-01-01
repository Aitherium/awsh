"""Ed25519 signature verification for external user plugins loaded by ``plugin_loader``.

Bundled plugins shipped inside the Aither package tree load without a detached
signature. External user plugins (``synthetic_namespace`` set) fail closed unless
they carry a valid ``plugin.sig`` Ed25519 signature over ``plugin_tree_sha256()``
verified against the pinned Aitherium root key (or ``plugins.signing_public_key``),
or the operator explicitly enables ``plugins.allow_unsigned: true`` in config.yaml.
Present invalid or tampered signatures always fail closed.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Mapping, Optional

SIGNATURE_FILE = "plugin.sig"
SEAL_FILE = "awseal.json"
_SKIP_FILES = frozenset({SIGNATURE_FILE, SEAL_FILE, ".install-metadata.json"})
_SKIP_DIRS = frozenset({"__pycache__", ".git"})

# Aitherium pinned Ed25519 signing public key (override via plugins.signing_public_key).
DEFAULT_PLUGIN_PUBLIC_KEY_HEX = (
    "77b08e2aac48efe9287138c6d80b6e4c5c4b8f815f68236ccb40b09c8880bccb"
)


def _plugins_cfg(config: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
    if config is None:
        try:
            from aither_cli.config import load_config_readonly

            config = load_config_readonly() or {}
        except Exception:  # health: allow BLE001 -- unreadable config fails closed (default strict policy)
            return {}
    section = config.get("plugins") if isinstance(config, Mapping) else None
    return section if isinstance(section, Mapping) else {}


def plugin_tree_sha256(plugin_dir: Path) -> str:
    """Deterministic SHA-256 over all regular non-symlink files in *plugin_dir*."""
    digest = hashlib.sha256()
    entries: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(plugin_dir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        dp = Path(dirpath)
        for fname in sorted(filenames):
            if dp == plugin_dir and fname in _SKIP_FILES:
                continue
            if fname.endswith(".pyc"):
                continue
            fpath = dp / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            entries.append((fpath.relative_to(plugin_dir).as_posix(), fpath))
    entries.sort(key=lambda item: item[0])
    for rel, fpath in entries:
        digest.update(rel.encode("utf-8") + b"\x00")
        digest.update(fpath.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def verify_ed25519_tree(plugin_dir: Path, signature_hex: str, public_key_hex: str) -> bool:
    """Verify *signature_hex* over ``plugin_tree_sha256(plugin_dir)`` using Ed25519."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return False
    try:
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex.strip()))
        sig = bytes.fromhex(signature_hex.strip())
        pub.verify(sig, plugin_tree_sha256(plugin_dir).encode("ascii"))
        return True
    except (InvalidSignature, ValueError, OSError):
        return False


def signature_refusal(
    plugin_dir: Path,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> Optional[str]:
    """Return a refusal reason if *plugin_dir* fails Ed25519 verification, else None."""
    cfg = _plugins_cfg(config)
    pub_hex = str(cfg.get("signing_public_key") or DEFAULT_PLUGIN_PUBLIC_KEY_HEX).strip()
    allow_unsigned = cfg.get("allow_unsigned") is True

    sig_file = plugin_dir / SIGNATURE_FILE
    if sig_file.is_file():
        try:
            sig_hex = sig_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            return f"Refusing plugin {plugin_dir.name!r}: unreadable {SIGNATURE_FILE} ({exc})"
        if not verify_ed25519_tree(plugin_dir, sig_hex, pub_hex):
            return (
                f"Refusing plugin {plugin_dir.name!r}: Ed25519 signature verification failed "
                f"(tampered files or untrusted {SIGNATURE_FILE})"
            )
        return None

    if allow_unsigned:
        return None

    return (
        f"Refusing unsigned external plugin {plugin_dir.name!r}: missing {SIGNATURE_FILE} "
        f"(set plugins.allow_unsigned: true in config.yaml to allow unsigned local plugins)"
    )
