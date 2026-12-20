"""Resolve AITHER_HOME for standalone skill scripts.

Skill scripts may run outside the Aither process (system Python, nix env,
CI) where ``aither_constants`` is not importable.  This module provides the
same ``get_aither_home()`` contract without requiring it on ``sys.path``.

When ``aither_constants`` IS available it is used directly so profile
resolution and any future enhancements are picked up automatically.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from aither_constants import get_aither_home
except (ModuleNotFoundError, ImportError):

    def get_aither_home() -> Path:
        """Return the Aither home directory (default: ``~/.aither``)."""
        val = os.environ.get("AITHER_HOME", "").strip()
        return Path(val) if val else Path.home() / ".aither"
