"""Tests for Wave 2 Actions #088, #089, and #092 in awsh."""

from __future__ import annotations

import json
from pathlib import Path

from aither_cli.diagnostics import build_diagnostic_bundle, scrub_secrets
from plugins.brick_registry import discover_bricks
from skills.skill_validator import validate_skill_dir


def test_dynamic_brick_registry_loads_profile_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "bricks.json"
    manifest.write_text(
        json.dumps({"bricks": [{"name": "awcustom", "command": "awcustom", "version": "1.2.0"}]}),
        encoding="utf-8",
    )
    found = discover_bricks(manifest_path=manifest)
    assert "awcustom" in found
    assert found["awcustom"].version == "1.2.0"


def test_skill_validator_enforces_name_and_frontmatter(tmp_path: Path) -> None:
    good = tmp_path / "demo-skill"
    good.mkdir()
    (good / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo skill.\n---\nBody\n", encoding="utf-8")
    assert validate_skill_dir(good) == []

    bad = tmp_path / "wrong-dir"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: mismatch\n---\n", encoding="utf-8")
    errs = validate_skill_dir(bad)
    assert len(errs) == 2


def test_diagnostic_bundle_scrubs_secrets(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AITHER_HOME", str(tmp_path / "home"))
    out = tmp_path / "bundle.json"
    fake_tok = "aither_" + "sk_1234567890abcdef"
    bundle = build_diagnostic_bundle(
        version="4.6.9",
        commit="abc1234",
        extra_notes=f"token={fake_tok} ok",
        out_path=out,
    )
    assert out.is_file()
    assert fake_tok not in bundle["notes"]
    assert "[REDACTED]" in bundle["notes"]
    assert "[REDACTED]" in scrub_secrets("password=supersecretvalue")
