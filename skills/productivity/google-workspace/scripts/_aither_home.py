"""Resolve AITHER_HOME for standalone skill scripts.

Skill scripts may run outside the Aither process (e.g. system Python,
nix env, CI) where ``aither_constants`` is not importable.  This module
provides the same ``get_aither_home()`` and ``display_aither_home()``
contracts as ``aither_constants`` without requiring it on ``sys.path``.

When ``aither_constants`` IS available it is used directly so that any
future enhancements (profile resolution, Docker detection, etc.) are
picked up automatically.  The fallback path replicates the core logic
from ``aither_constants.py`` using only the stdlib.

All scripts under ``google-workspace/scripts/`` should import from here
instead of duplicating the ``AITHER_HOME = Path(os.getenv(...))`` pattern.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from aither_constants import display_aither_home
    from aither_constants import get_aither_home
except (ModuleNotFoundError, ImportError):

    def get_aither_home() -> Path:
        """Return the Aither home directory (default: ~/.aither).

        Mirrors ``aither_constants.get_aither_home()``."""
        val = os.environ.get("AITHER_HOME", "").strip()
        return Path(val) if val else Path.home() / ".aither"

    def display_aither_home() -> str:
        """Return a user-friendly ``~/``-shortened display string.

        Mirrors ``aither_constants.display_aither_home()``."""
        home = get_aither_home()
        try:
            return "~/" + home.relative_to(Path.home()).as_posix()
        except ValueError:
            return str(home)
