"""Opt-in build-info.json & secret-scrubbed Diagnostic Bundle exporter (Action #092)."""

from __future__ import annotations

import json
import platform
import re
import time
from pathlib import Path
from typing import Any

from aither_constants import get_aither_home

_SECRET_PATTERNS = (
    re.compile(r"aither_(?:sk|pat)_[A-Za-z0-9_-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*[^\s,\"']+"),
)


def scrub_secrets(text: str) -> str:
    cleaned = text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned


def build_diagnostic_bundle(
    *,
    version: str = "4.6.9",
    commit: str = "unknown",
    extra_notes: str = "",
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Create a secret-scrubbed support diagnostic payload (strictly opt-in, local only)."""
    home = get_aither_home()
    payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "build_info": {
            "product": "awsh",
            "version": version,
            "commit": commit,
        },
        "host": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "profile_exists": home.is_dir(),
        "notes": scrub_secrets(extra_notes),
    }
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload
