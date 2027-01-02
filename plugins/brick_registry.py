"""Dynamic brick registry decoupling awsh from hardcoded brick allowlists (Action #088)."""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import json
from dataclasses import dataclass
from pathlib import Path

from aither_constants import get_aither_home

ENTRY_POINT_GROUP = "aither.bricks"


@dataclass(frozen=True)
class BrickDescriptor:
    name: str
    command: str
    source: str
    version: str = "0.0.0"


def discover_bricks(manifest_path: Path | None = None) -> dict[str, BrickDescriptor]:
    """Discover bricks dynamically from Python entry points and profile manifest."""
    bricks: dict[str, BrickDescriptor] = {}

    eps = importlib_metadata.entry_points()
    selected = eps.select(group=ENTRY_POINT_GROUP) if hasattr(eps, "select") else eps.get(ENTRY_POINT_GROUP, [])
    for ep in selected:
        bricks[ep.name] = BrickDescriptor(
            name=ep.name,
            command=ep.name,
            source=f"entrypoint:{ep.value}",
        )

    mpath = manifest_path or (get_aither_home() / "bricks.json")
    if mpath.is_file():
        data = json.loads(mpath.read_text(encoding="utf-8"))
        for rec in data.get("bricks", []):
            name = str(rec.get("name") or "").strip()
            if not name:
                continue
            bricks[name] = BrickDescriptor(
                name=name,
                command=str(rec.get("command") or name),
                source=f"manifest:{mpath.name}",
                version=str(rec.get("version") or "0.0.0"),
            )
    return bricks
