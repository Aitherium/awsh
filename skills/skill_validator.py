"""Standards-compliant `<name>/SKILL.md` frontmatter validator (Action #089)."""

from __future__ import annotations

import re
from pathlib import Path

_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_NAME_RE = re.compile(r"^name:\s*([A-Za-z0-9][A-Za-z0-9._-]{0,63})\s*$", re.MULTILINE)
_DESC_RE = re.compile(r"^description:\s*(.+?)\s*$", re.MULTILINE)


def validate_skill_dir(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"{skill_dir.name}: missing SKILL.md"]
    text = skill_md.read_text(encoding="utf-8", errors="replace")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return [f"{skill_dir.name}: missing YAML frontmatter block"]
    fm = m.group(1)
    nm = _NAME_RE.search(fm)
    if not nm:
        errors.append(f"{skill_dir.name}: frontmatter missing valid 'name'")
    elif nm.group(1) != skill_dir.name:
        errors.append(f"{skill_dir.name}: frontmatter name {nm.group(1)!r} != directory name")
    if not _DESC_RE.search(fm):
        errors.append(f"{skill_dir.name}: frontmatter missing 'description'")
    return errors
