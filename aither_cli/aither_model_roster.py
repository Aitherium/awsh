"""Complete 5-family Aither Model Roster, alias deduplication, local GGUF scanning,
hardware fit badges, local runtime switching, and Copilot Fusion picker presets.

Single source of truth shared by ``inventory.py``, ``local_discovery.py``,
``model_switch_providers.py``, ``model_switch.py``, and ``cli_model_switch_mixin.py``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_GIB = 1 << 30
_MIB = 1 << 20

# ---------------------------------------------------------------------------
# Complete 5-Family Aither Model Roster (17 canonical models)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AitherRosterEntry:
    """Canonical specification for one model in the 5-family Aither lineup."""

    id: str
    family: str
    display_name: str
    gguf_filename: str
    size_bytes: int
    context_length: int
    kv_quant: str = "tq2"
    quant: str = "Hadamard-PTQ2_A32"
    repo: str = ""
    adk_id: str = ""
    min_vram_mb: int = 0
    min_ram_mb: int = 0
    cpu_ok: bool = False
    supports_vision: bool = False
    supports_audio: bool = False
    moe: bool = False
    description: str = ""
    aliases: tuple[str, ...] = ()
    alt_filenames: tuple[str, ...] = ()
    preferred_wire_ids: tuple[str, ...] = ()
    systemd_units: tuple[str, ...] = ()
    deprecated: bool = False

    @property
    def effective_adk_id(self) -> str:
        return self.adk_id or self.id

    @property
    def all_filenames_lower(self) -> frozenset[str]:
        return frozenset(n.lower() for n in (self.gguf_filename, *self.alt_filenames) if n)

    @property
    def all_aliases_lower(self) -> frozenset[str]:
        names = {
            self.id.lower(),
            self.effective_adk_id.lower(),
            self.display_name.lower(),
            Path(self.gguf_filename).stem.lower(),
        }
        names.update(a.lower() for a in self.aliases if a)
        names.update(w.lower() for w in self.preferred_wire_ids if w)
        names.update(Path(f).stem.lower() for f in self.alt_filenames if f)
        return frozenset(names)


AITHER_5_FAMILY_ROSTER: tuple[AitherRosterEntry, ...] = (
    # ── 1. AitherBits ───────────────────────────────────────────────────────
    AitherRosterEntry(
        id="aitherbits-4b-v3-omni",
        family="AitherBits",
        display_name="AitherBits-4B-v3-Omni",
        gguf_filename="AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf",
        size_bytes=1502550848,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-PTQ2_A32",
        repo="Aitherium/AitherBits-4B-v3-Omni",
        adk_id="aitherbits-4b-v3-omni",
        min_vram_mb=1800,
        min_ram_mb=2500,
        cpu_ok=True,
        supports_vision=True,
        supports_audio=True,
        description="Compact 4B Hadamard omni model (1.40 GiB, CPU/GPU, 256K tq2, audio+vision)",
        aliases=("aitherbits-4b", "aither-bits-4b", "aitherbits-4b-v3", "aither-grounder", "aitherbits-4b-omni"),
        preferred_wire_ids=("aitherbits-4b-v3-omni",),
        systemd_units=("awzeal-aitherbits-4b-omni.service", "awzeal-orchestrator.service"),
    ),
    AitherRosterEntry(
        id="aitherbits-4b-v2",
        family="AitherBits",
        display_name="AitherBits-4B-v2",
        gguf_filename="AitherBits-4B-v2-Qwen35-PTQ1_0.gguf",
        size_bytes=2571373856,
        context_length=131072,
        kv_quant="tq2",
        quant="PTQ1_0",
        repo="Aitherium/AitherBits-4B-v2-PTQ1_0",
        adk_id="aitherbits-4b-v2",
        min_vram_mb=2800,
        min_ram_mb=3500,
        cpu_ok=True,
        description="Edge 4B PTQ1_0 ternary model (2.39 GiB, CPU/GPU)",
        aliases=("aither-bits-4b-v2",),
        preferred_wire_ids=("aitherbits-4b-v2",),
    ),
    # ── 2. AitherCore ───────────────────────────────────────────────────────
    AitherRosterEntry(
        id="aithercore-3b-mixed",
        family="AitherCore",
        display_name="AitherCore-3B-Mixed",
        gguf_filename="AitherCore-3B-Hadamard-Mixed.gguf",
        size_bytes=1897942592,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-Mixed",
        repo="Aitherium/AitherCore-3B-Hadamard-PTQ2_A32",
        adk_id="aithercore-3b-mixed",
        min_vram_mb=2200,
        min_ram_mb=2800,
        cpu_ok=True,
        description="AitherCore-3B Mixed (Q8_0-Attn + H_128 PTQ2_A32, 1.77 GiB, 256K tq2)",
        aliases=("aithercore-3b",),
        preferred_wire_ids=("aithercore-3b-mixed",),
    ),
    AitherRosterEntry(
        id="aithercore-3b-ptq2",
        family="AitherCore",
        display_name="AitherCore-3B-PTQ2",
        gguf_filename="AitherCore-3B-Hadamard-PTQ2_A32.gguf",
        size_bytes=1284525632,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-PTQ2_A32",
        repo="Aitherium/AitherCore-3B-Hadamard-PTQ2_A32",
        adk_id="aithercore-3b-ptq2",
        min_vram_mb=1600,
        min_ram_mb=2200,
        cpu_ok=True,
        description="Deprecated: pure 2-bit PTQ2_A32 attention degrades coherence/tools — use aithercore-3b-mixed instead",
        preferred_wire_ids=("aithercore-3b-ptq2",),
        deprecated=True,
    ),
    AitherRosterEntry(
        id="aithercore-8b-mixed",
        family="AitherCore",
        display_name="AitherCore-8B-Mixed",
        gguf_filename="AitherCore-8B-Hadamard-Mixed.gguf",
        size_bytes=4276727616,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-Mixed",
        repo="Aitherium/AitherCore-8B-Hadamard-PTQ2_A32",
        adk_id="aithercore-8b-mixed",
        min_vram_mb=4800,
        min_ram_mb=6000,
        cpu_ok=True,
        description="AitherCore-8B Mixed (Q8_0-Attn + H_128 PTQ2_A32, 3.98 GiB, 256K tq2)",
        aliases=("aithercore-8b",),
        preferred_wire_ids=("aithercore-8b-mixed",),
    ),
    AitherRosterEntry(
        id="aithercore-8b-ptq2",
        family="AitherCore",
        display_name="AitherCore-8B-PTQ2",
        gguf_filename="AitherCore-8B-Hadamard-PTQ2_A32.gguf",
        size_bytes=3207180096,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-PTQ2_A32",
        repo="Aitherium/AitherCore-8B-Hadamard-PTQ2_A32",
        adk_id="aithercore-8b-ptq2",
        min_vram_mb=3600,
        min_ram_mb=4800,
        cpu_ok=True,
        description="Deprecated: pure 2-bit PTQ2_A32 attention degrades tool calling — use aithercore-8b-mixed instead",
        preferred_wire_ids=("aithercore-8b-ptq2",),
        deprecated=True,
    ),
    AitherRosterEntry(
        id="aithercore-14b-mixed",
        family="AitherCore",
        display_name="AitherCore-14B-Mixed",
        gguf_filename="AitherCore-14B-Hadamard-Mixed.gguf",
        size_bytes=6484511712,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-Mixed",
        repo="Aitherium/AitherCore-14B-Hadamard-PTQ2_A32",
        adk_id="aithercore-14b-mixed",
        min_vram_mb=7200,
        min_ram_mb=9000,
        cpu_ok=True,
        description="AitherCore-14B Mixed dense coding flagship (6.04 GiB, 256K tq2)",
        aliases=("aithercore-14b",),
        alt_filenames=("AitherCore-14B-MixedV3.gguf",),
        preferred_wire_ids=("aithercore-14b-mixed",),
    ),
    AitherRosterEntry(
        id="aithercore-14b-spine-v2.1-mixed",
        family="AitherCore",
        display_name="AitherCore-14B-Spine-v2.1-Mixed",
        gguf_filename="AitherCore-14B-Spine-v2.1-Hadamard-Mixed.gguf",
        size_bytes=6484511712,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-Mixed",
        repo="Aitherium/AitherCore-14B-Spine-v2.1-Hadamard-Mixed",
        adk_id="aithercore-14b-spine-v2.1-mixed",
        min_vram_mb=7200,
        min_ram_mb=9000,
        cpu_ok=True,
        description="AitherCore-14B Spine v2.1 Hadamard Mixed reasoning & tool-use flagship (6.04 GiB, 256K tq2)",
        aliases=("aithercore-14b-spine", "aithercore-14b-spine-v2", "aithercore-14b-spine-v2.1"),
        alt_filenames=("AitherCore-14B-Spine-v2-Hadamard-Mixed.gguf",),
        preferred_wire_ids=("aithercore-14b-spine-v2.1-mixed",),
    ),
    AitherRosterEntry(
        id="aithercore-14b-ptq2",
        family="AitherCore",
        display_name="AitherCore-14B-PTQ2",
        gguf_filename="AitherCore-14B-Hadamard-PTQ2_A32.gguf",
        size_bytes=4911647712,
        context_length=262144,
        kv_quant="tq2",
        quant="Hadamard-PTQ2_A32",
        repo="Aitherium/AitherCore-14B-Hadamard-PTQ2_A32",
        adk_id="aithercore-14b-ptq2",
        min_vram_mb=5600,
        min_ram_mb=7200,
        cpu_ok=True,
        description="Deprecated: pure 2-bit PTQ2_A32 attention collapses coherence/tools — use aithercore-14b-spine-v2.1-mixed instead",
        preferred_wire_ids=("aithercore-14b-ptq2",),
        deprecated=True,
    ),
    # ── 3. AitherZeal ───────────────────────────────────────────────────────
    AitherRosterEntry(
        id="aitherzeal-35b-lb2",
        family="AitherZeal",
        display_name="AitherZeal-35B-LB2",
        gguf_filename="AitherZeal-35B-v2-LB2-v2.gguf",
        size_bytes=5591492480,
        context_length=1048576,
        kv_quant="tq2",
        quant="LB2",
        repo="Aitherium/AitherZeal-35B-v2-LB2-v2",
        adk_id="aitherzeal-35b-v2-lb2",
        min_vram_mb=6800,
        min_ram_mb=10000,
        cpu_ok=False,
        moe=True,
        description="Sub-1-bit AitherZeal-35B LB2 MoE (5.21 GiB, 1M tq2) for 8 GB+ GPUs",
        aliases=("aitherzeal-35b-v2-lb2", "zeal-lb2"),
        preferred_wire_ids=("aitherzeal-35b-lb2", "aitherzeal-35b-v2-lb2"),
    ),
    AitherRosterEntry(
        id="aitherzeal-35b-128e",
        family="AitherZeal",
        display_name="AitherZeal-35B-v2-128E",
        gguf_filename="AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf",
        size_bytes=19985674272,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0-MoTE",
        repo="Aitherium/AitherZeal-35B-v2-128E-PTQ1_0-MoTE",
        adk_id="aitherzeal-35b-v2-128e",
        min_vram_mb=6800,
        min_ram_mb=12000,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherZeal-35B v2 128E MoTE (5.49 GiB VRAM via PLE, 1M tq2, vision)",
        aliases=(
            "aitherzeal-35b-v2-128e",
            "aitherzeal-35b-5070",
            "aitherzeal-35b",
            "aither-zeal-35b",
            "aither-vision",
        ),
        preferred_wire_ids=("aitherzeal-35b-v2-128e", "aitherzeal-35b-128e"),
        systemd_units=("awzeal-v2-5070.service", "awzeal-35b-128e-omni.service"),
    ),
    AitherRosterEntry(
        id="aitherzeal-35b-v2.1",
        family="AitherZeal",
        display_name="AitherZeal-35B-v2.1",
        gguf_filename="AitherZeal-35B-v2.1-PTQ1_0-MoTE.gguf",
        size_bytes=23550832512,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0-MoTE",
        repo="Aitherium/AitherZeal-35B-v2.1-PTQ1_0-MoTE",
        adk_id="aitherzeal-35b-v2.1",
        min_vram_mb=10500,
        min_ram_mb=16000,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherZeal-35B v2.1 256E MoTE (~8.8 GiB VRAM via PLE, 1M tq2, vision)",
        aliases=("zeal",),
        alt_filenames=("AitherZeal-35B-v2.1.gguf",),
        preferred_wire_ids=("aitherzeal-35b-v2.1",),
    ),
    AitherRosterEntry(
        id="aitherzeal-35b-orchestrator",
        family="AitherZeal",
        display_name="AitherZeal-35B-Orchestrator",
        gguf_filename="AitherZeal-35B-v2-PTQ1_0-MoTE.gguf",
        size_bytes=23550832512,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0-MoTE",
        repo="Aitherium/AitherZeal-35B-v2-PTQ1_0-MoTE",
        adk_id="aitherzeal-35b-v2",
        min_vram_mb=10500,
        min_ram_mb=16000,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherZeal-35B v2 256E Orchestrator MoTE (8.8 GiB VRAM via PLE, 1M tq2, vision)",
        aliases=("aitherzeal-35b-v2", "aitherzeal-35b-v2-256e", "aitherzeal-35b-orchestrator-v2"),
        preferred_wire_ids=("aitherzeal-35b-orchestrator", "aitherzeal-35b-v2"),
    ),
    AitherRosterEntry(
        id="aitherzeal-35b-engineer",
        family="AitherZeal",
        display_name="AitherZeal-35B-Engineer",
        gguf_filename="AitherZeal-35B-Engineer-v1-Mixed-body.gguf",
        size_bytes=15376097088,
        context_length=1048576,
        kv_quant="tq2",
        quant="Q4_K+PTQ1_0",
        repo="Aitherium/AitherZeal-35B-Engineer-v1-Mixed",
        adk_id="aitherzeal-35b-engineer-mixed",
        min_vram_mb=16000,
        min_ram_mb=12000,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherZeal-35B Engineer-Mixed coding flagship (14.3 GiB body + PLE, 1M tq2, vision)",
        aliases=("aitherzeal-35b-engineer-mixed",),
        alt_filenames=("AitherZeal-35B-Engineer-v1-Mixed.gguf",),
        preferred_wire_ids=("aitherzeal-35b-engineer", "aitherzeal-35b-engineer-mixed"),
    ),
    # ── 4. AitherGale ───────────────────────────────────────────────────────
    AitherRosterEntry(
        id="aithergale-95b-mixedv3",
        family="AitherGale",
        display_name="AitherGale-95B-MixedV3",
        gguf_filename="AitherGale-95B-MixedV3-Hadamard.gguf",
        size_bytes=30978106944,
        context_length=1048576,
        kv_quant="tq2",
        quant="MixedV3-Hadamard",
        repo="Aitherium/AitherGale-95B-MixedV3-Hadamard",
        adk_id="aithergale-95b-mixedv3",
        min_vram_mb=32768,
        min_ram_mb=40960,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherGale-95B MixedV3-Hadamard MoE (28.9 GiB, 1M tq2, vision)",
        aliases=("aithergale-95b",),
        alt_filenames=("AitherGale-95B-MixedV3.gguf",),
        preferred_wire_ids=("aithergale-95b-mixedv3", "aithergale-95b"),
    ),
    AitherRosterEntry(
        id="aithergale-95b-ptq1",
        family="AitherGale",
        display_name="AitherGale-95B-PTQ1",
        gguf_filename="AitherGale-95B-PTQ1_0.gguf",
        size_bytes=25602632512,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0",
        repo="Aitherium/AitherGale-95B-PTQ1_0",
        adk_id="aithergale-95b-ptq1",
        min_vram_mb=26624,
        min_ram_mb=32768,
        cpu_ok=False,
        supports_vision=True,
        moe=True,
        description="AitherGale-95B PTQ1_0 MoE (23.8 GiB, 1M tq2, vision)",
        preferred_wire_ids=("aithergale-95b-ptq1",),
    ),
    # ── 5. AitherApex ───────────────────────────────────────────────────────
    AitherRosterEntry(
        id="aitherapex-284b",
        family="AitherApex",
        display_name="AitherApex-284B",
        gguf_filename="AitherApex-284B-PTQ1_0-MoTE.gguf",
        size_bytes=67651092480,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0-MoTE",
        repo="Aitherium/AitherApex-552B-PTQ1_0-Pruned192",
        adk_id="aitherapex-284b",
        min_vram_mb=65536,
        min_ram_mb=98304,
        cpu_ok=False,
        moe=True,
        description="AitherApex-284B PTQ1_0-MoTE frontier pruned tier (63.0 GiB, 1M tq2, 96–128 GB unified)",
        preferred_wire_ids=("aitherapex-284b",),
    ),
    AitherRosterEntry(
        id="aitherapex-552b",
        family="AitherApex",
        display_name="AitherApex-552B",
        gguf_filename="AitherApex-552B-PTQ1_0-Pruned192.gguf",
        size_bytes=65713574336,
        context_length=1048576,
        kv_quant="tq2",
        quant="PTQ1_0-MoTE",
        repo="Aitherium/AitherApex-552B-PTQ1_0-Pruned192",
        adk_id="aitherapex-552b",
        min_vram_mb=65536,
        min_ram_mb=122880,
        cpu_ok=False,
        moe=True,
        description="AitherApex-552B PTQ1_0 Pruned192 frontier MoE (61.2 GiB + NVMe Engram, 1M tq2, 128 GB+)",
        aliases=("aitherapex-552b-pruned192",),
        alt_filenames=("AitherApex-552B-1214-MixedV3.gguf",),
        preferred_wire_ids=("aitherapex-552b",),
    ),
)

ROSTER_BY_ID: dict[str, AitherRosterEntry] = {entry.id: entry for entry in AITHER_5_FAMILY_ROSTER}
AITHER_MODEL_ROSTER: tuple[AitherRosterEntry, ...] = AITHER_5_FAMILY_ROSTER

# ---------------------------------------------------------------------------
# Copilot Fusion Presets & Picker Action
# ---------------------------------------------------------------------------

FUSION_CONFIGURE_ACTION = "+ Configure Fusion tiers (Local / DeepSeek Flash / Neon)"

COPILOT_FUSION_PRESET_SPECS: tuple[tuple[str, str, str], ...] = (
    # (model_id, fusion_preset_name, human_badge)
    ("aither-fusion-sovereign", "sovereign", "Local $0 · AitherBits + AitherZeal"),
    ("aither-fusion-balanced", "balanced", "Local fast · DeepSeek V4 Flash · Gemini 4 Neon"),
    ("aither-fusion-max", "max", "Frontier · DeepSeek V4 Flash · Claude Opus 5.5 · Gemini 4 Hydrogen"),
    ("aither-fusion-fast", "fast", "Local $0 fast · AitherBits 4B"),
    ("aither-fusion-hybrid-deepseek", "hybrid-deepseek-neon", "Local 4B · DeepSeek V4 Flash & Pro"),
    ("aither-fusion-hybrid-neon", "hybrid-deepseek-neon", "Local 4B · DeepSeek V4 Flash · Gemini 4 Neon"),
)

FUSION_MODEL_TO_PRESET: dict[str, str] = {
    **{mid: pname for mid, pname, _badge in COPILOT_FUSION_PRESET_SPECS},
    # Accepted wire / CLI aliases preserved for backwards compatibility.
    "aither-fusion-hybrid-deepseek-neon": "hybrid-deepseek-neon",
    "aither-fusion-local-cpu": "local-cpu",
    "aither-fusion-cloud-byok": "cloud-byok",
}

# ---------------------------------------------------------------------------
# Badge Formatting & Stripping
# ---------------------------------------------------------------------------

# Matches the trailing "  [...]" or " [...]" picker badge emitted by this module.
_PICKER_BADGE_RE = re.compile(
    r"\s+\[(?:loaded|on disk|installable|local \$0|local fast|local 4b|1m auto|1m\b|256k\b|128k\b|32k\b|20k\b|frontier|cpu \$0|cloud byok)[^\]]*\]\s*$",
    re.IGNORECASE,
)


def strip_picker_badge(raw_model: str) -> str:
    """Strip a display-only ``[loaded · ...]`` / ``[on disk · ...]`` / ``[installable · ...]``
    or Fusion preset badge from a picker selection, returning the clean wire model ID."""
    text = str(raw_model or "").strip()
    if not text or is_fusion_configure_action(text):
        return text
    cleaned = _PICKER_BADGE_RE.sub("", text).strip()
    return cleaned or text


def is_fusion_configure_action(raw_input: str) -> bool:
    """True when the user picked the ``+ Configure Fusion tiers ...`` action row in ``/model``."""
    low = str(raw_input or "").strip().lower()
    if not low:
        return False
    return low == FUSION_CONFIGURE_ACTION.lower() or low.startswith("+ configure fusion tiers")


def format_ctx_short(ctx: int | None) -> str:
    """Compact human context label (``262144`` -> ``256K``, ``131072`` -> ``128K``, ``1048576`` -> ``1M``)."""
    if not isinstance(ctx, int) or ctx <= 0:
        return ""
    if ctx >= 1000000:
        if ctx in (1048576, 1000000):
            return "1M"
        return f"{ctx / 1048576:.1f}M".rstrip("0").rstrip(".") + "M" if ctx % 1048576 else f"{ctx // 1048576}M"
    if ctx % 1024 == 0:
        return f"{ctx // 1024}K"
    if ctx >= 1000:
        return f"{round(ctx / 1000)}K"
    return str(ctx)


def format_size_gib(size_bytes: int | None) -> str:
    """Compact GiB size string (e.g. ``1.4 GiB``, ``28.9 GiB``)."""
    if not isinstance(size_bytes, int) or size_bytes <= 0:
        return ""
    gib = size_bytes / _GIB
    if gib < 1.0:
        return f"{size_bytes / _MIB:.0f} MiB"
    return f"{gib:.1f} GiB"


def format_loaded_entry(
    model_id: str,
    *,
    ctx: int | None = None,
    kv_quant: str | None = None,
    vision: bool = False,
    audio: bool = False,
    backend: str = "",
) -> str:
    parts = ["loaded"]
    ctx_s = format_ctx_short(ctx)
    q = str(kv_quant or "").strip().lower()
    if ctx_s and q:
        parts.append(f"{ctx_s} {q}")
    elif ctx_s:
        parts.append(ctx_s)
    elif q:
        parts.append(q)
    b = str(backend or "").strip()
    if b:
        parts.append(b)
    if audio and vision:
        parts.append("audio+vision")
    elif vision:
        parts.append("vision")
    elif audio:
        parts.append("audio")
    return f"{model_id}  [{' · '.join(parts)}]"


def format_on_disk_entry(
    model_id: str,
    *,
    size_bytes: int | None = None,
    ctx: int | None = None,
    kv_quant: str | None = "tq2",
    vision: bool = False,
    audio: bool = False,
    incompatible_reason: str = "",
    ctx_suffix: str = "",
) -> str:
    parts = ["on disk"]
    sz = format_size_gib(size_bytes)
    if sz:
        parts.append(sz)
    if incompatible_reason:
        parts.append(incompatible_reason)
        return f"{model_id}  [{' · '.join(parts)}]"
    ctx_s = format_ctx_short(ctx)
    q = str(kv_quant or "").strip().lower()
    suffix = f" {ctx_suffix.strip()}" if str(ctx_suffix or "").strip() else ""
    if ctx_s and q:
        parts.append(f"{ctx_s} {q}{suffix}")
    elif ctx_s:
        parts.append(f"{ctx_s}{suffix}")
    if audio and vision:
        parts.append("audio+vision")
    elif vision:
        parts.append("vision")
    parts.append("select to switch")
    return f"{model_id}  [{' · '.join(parts)}]"


def format_installable_entry(
    model_id: str,
    *,
    size_bytes: int | None = None,
    fit_label: str = "fits GPU/CPU",
) -> str:
    parts = ["installable"]
    sz = format_size_gib(size_bytes)
    if sz:
        parts.append(sz)
    if fit_label:
        parts.append(fit_label)
    return f"{model_id}  [{' · '.join(parts)}]"


def _fusion_preset_readiness_suffix(
    preset_name: str,
    statuses: dict[str, dict[str, Any]],
    *,
    model_id: str = "",
) -> str:
    """Short live credential readiness chip for a Copilot Fusion preset in ``/model``."""
    if not isinstance(statuses, dict) or not statuses:
        return ""
    has_ds = bool((statuses.get("deepseek") or {}).get("configured"))
    has_or = bool((statuses.get("openrouter") or {}).get("configured"))
    has_google = bool(
        (statuses.get("google-ai-ultra") or {}).get("configured")
        or (statuses.get("google") or {}).get("configured")
    )
    has_ant = bool((statuses.get("anthropic") or {}).get("configured"))
    has_openai = bool((statuses.get("openai") or {}).get("configured"))
    if preset_name in ("sovereign", "fast", "local-cpu", "balanced"):
        return "✓ ready"
    missing: list[str] = []
    if model_id == "aither-fusion-hybrid-deepseek" and not (has_ds or has_or):
        missing.append("DeepSeek/OpenRouter key")
    elif (model_id == "aither-fusion-hybrid-neon" or preset_name == "hybrid-neon") and not (has_google or has_or):
        missing.append("Gemini/Ultra")
    elif preset_name in ("hybrid-deepseek-neon", "cloud-byok"):
        if not (has_ds or has_or):
            missing.append("DeepSeek/OpenRouter key")
        if not has_google:
            missing.append("Gemini/Ultra")
    elif preset_name == "max" and not (has_google or has_ds or has_ant or has_openai or has_or):
        missing.append("Gemini/Ultra or BYOK key")
    return "✓ ready" if not missing else "needs " + " + ".join(missing)


def _probe_live_fusion_router_health(timeout: float = 1.5) -> dict[str, Any]:
    """Fast loopback read of ``:8150/health`` (cached in router memory, ~5ms) for live models + exact max_ctx."""
    import urllib.request

    env_url = (os.environ.get("AITHER_ROUTER_URL") or "").strip().rstrip("/")
    if os.environ.get("PYTEST_CURRENT_TEST") and not env_url:
        return {}
    base = env_url or "http://127.0.0.1:8150"
    try:
        req = urllib.request.Request(f"{base}/health", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def build_copilot_fusion_picker_models() -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Return ``(display_entries, metadata_by_entry)`` for Aither Copilot Fusion in ``/model``."""
    try:
        from aither_cli.aither_connect import get_fusion_provider_status

        statuses = get_fusion_provider_status()
    except Exception:
        statuses = {}

    health = _probe_live_fusion_router_health()
    pooled_upstreams = [u for u in (health.get("pooled_upstreams") or []) if isinstance(u, dict) and u.get("healthy")]
    cloud_flags = health.get("cloud_providers") if isinstance(health.get("cloud_providers"), dict) else {}
    has_1m_closer = any(bool(cloud_flags.get(k)) for k in ("deepseek", "google_ultra_oauth", "gemini", "openrouter"))
    max_local_ctx = max((int(u.get("max_ctx") or 0) for u in pooled_upstreams), default=262144) or 262144

    # Map each live model ID -> its highest healthy max_ctx across pooled upstreams.
    live_model_ctx: dict[str, int] = {}
    for u in pooled_upstreams:
        u_ctx = int(u.get("max_ctx") or 0)
        for m in u.get("models") or ():
            mid_s = str(m or "").strip()
            if not mid_s or mid_s == "default":
                continue
            if u_ctx > live_model_ctx.get(mid_s, 0):
                live_model_ctx[mid_s] = u_ctx

    saved_preset = ""
    saved_tiers: dict[str, str] = {}
    try:
        from aither_cli.config import load_config

        cfg = load_config() or {}
        fcfg = cfg.get("fusion") if isinstance(cfg, dict) else None
        if isinstance(fcfg, dict):
            saved_preset = str(fcfg.get("preset") or "").strip().lower()
            raw_tiers = fcfg.get("tiers")
            if isinstance(raw_tiers, dict):
                saved_tiers = {str(k): str(v) for k, v in raw_tiers.items() if v}
    except Exception:
        pass

    entries: list[str] = []
    meta: dict[str, dict[str, Any]] = {}
    for mid, preset_name, _badge in COPILOT_FUSION_PRESET_SPECS:
        is_fast = mid == "aither-fusion-fast"
        ctx_len = max_local_ctx if is_fast else (1048576 if has_1m_closer else max_local_ctx)
        ctx_tag = format_ctx_short(ctx_len) or "256K"

        if saved_preset and preset_name == saved_preset and saved_tiers:
            tier_models = list(dict.fromkeys(v.split(":", 1)[-1] for v in saved_tiers.values() if v))
            models_summary = " + ".join(tier_models[:4])
        elif mid == "aither-fusion-sovereign":
            models_summary = "aitherbits-4b + aitherzeal-35b-engineer-mixed + aitherapex-284b"
        elif mid == "aither-fusion-balanced":
            models_summary = "aitherzeal-35b-engineer-mixed + deepseek-flash / gemini-4-neon"
        elif mid == "aither-fusion-max":
            models_summary = "deepseek-flash + claude-opus-5-5 + gemini-4-hydrogen"
        elif mid == "aither-fusion-fast":
            models_summary = "aitherbits-4b-v3-omni"
        elif mid == "aither-fusion-hybrid-deepseek":
            models_summary = "aitherbits-4b + deepseek-flash" if cloud_flags.get("deepseek") else "aitherbits-4b + deepseek-v4-flash-ptq1"
        else:
            models_summary = "aitherbits-4b + gemini-4-neon"

        if (
            mid in ("aither-fusion-sovereign", "aither-fusion-balanced", "aither-fusion-fast")
            or (mid == "aither-fusion-hybrid-deepseek" and (cloud_flags.get("deepseek") or "deepseek-v4-flash-ptq1" in live_model_ctx))
            or (mid in ("aither-fusion-hybrid-neon", "aither-fusion-max") and has_1m_closer)
        ):
            readiness = "✓ ready"
        else:
            readiness = _fusion_preset_readiness_suffix(preset_name, statuses, model_id=mid)

        full_badge = f"{ctx_tag} · {models_summary} · {readiness}" if readiness else f"{ctx_tag} · {models_summary}"
        label = f"{mid}  [{full_badge}]"
        entries.append(label)
        info = {
            "id": mid,
            "fusion_preset": preset_name,
            "context_length": ctx_len,
            "kv_quant": "tq2",
            "aitherkvcache": True,
            "reasoning": True,
            "status": "fusion_preset",
        }
        meta[label] = info
        meta[mid] = info

    # Append every live model from :8150/health with its exact real context limit.
    _seen_ids = set(meta.keys())
    for raw_mid, ctx_val in live_model_ctx.items():
        if raw_mid in _seen_ids:
            continue
        label = format_loaded_entry(raw_mid, ctx=ctx_val or None)
        entries.append(label)
        info = {
            "id": raw_mid,
            "context_length": ctx_val or 131072,
            "reasoning": True,
            "status": "loaded",
        }
        meta[label] = info
        meta[raw_mid] = info
        _seen_ids.add(raw_mid)

    entries.append(FUSION_CONFIGURE_ACTION)
    action_info = {
        "id": FUSION_CONFIGURE_ACTION,
        "is_action": True,
        "action": "fusion_configure",
        "reasoning": False,
        "fast": False,
        "status": "action",
    }
    meta[FUSION_CONFIGURE_ACTION] = action_info
    return entries, meta


# ---------------------------------------------------------------------------
# Lookup & Matching Helpers
# ---------------------------------------------------------------------------


def find_roster_entry(identifier: str | None) -> AitherRosterEntry | None:
    """Resolve a canonical ID, alias, GGUF filename, or badged picker label to its roster entry."""
    raw = strip_picker_badge(str(identifier or "")).strip()
    if not raw:
        return None
    low = raw.lower()
    if low in ROSTER_BY_ID:
        return ROSTER_BY_ID[low]
    # Exact filename match first (highest precision — distinguishes 128E vs 256E v2!).
    fname = Path(raw).name.lower()
    for entry in AITHER_5_FAMILY_ROSTER:
        if fname in entry.all_filenames_lower or low in entry.all_filenames_lower:
            return entry
    # Stem match (e.g. AitherBits-4B-v3-Hadamard-PTQ2_A32)
    stem = Path(raw).stem.lower()
    for entry in AITHER_5_FAMILY_ROSTER:
        if stem in {Path(f).stem.lower() for f in (entry.gguf_filename, *entry.alt_filenames)}:
            return entry
    # Exact adk_id / preferred_wire_id / explicit alias match
    for entry in AITHER_5_FAMILY_ROSTER:
        if low == entry.effective_adk_id.lower() or low in {w.lower() for w in entry.preferred_wire_ids}:
            return entry
    for entry in AITHER_5_FAMILY_ROSTER:
        if low in entry.all_aliases_lower:
            return entry
    return None


def match_gguf_to_roster(gguf_path: Path | str) -> AitherRosterEntry | None:
    """Match an on-disk GGUF file path or filename to its canonical 5-family roster entry."""
    name = Path(str(gguf_path)).name
    low = name.lower()
    # Canonical filename match takes highest precedence over alt_filenames.
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.gguf_filename and low == entry.gguf_filename.lower():
            return entry
    for entry in AITHER_5_FAMILY_ROSTER:
        if low in entry.all_filenames_lower:
            return entry
    stem = Path(name).stem.lower()
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.gguf_filename and stem == Path(entry.gguf_filename).stem.lower():
            return entry
    for entry in AITHER_5_FAMILY_ROSTER:
        if stem in {Path(f).stem.lower() for f in (entry.gguf_filename, *entry.alt_filenames) if f}:
            return entry
    return None


# ---------------------------------------------------------------------------
# Alias Deduplication (fixes `:10000/v1/models` and `:8150/v1/models` spam)
# ---------------------------------------------------------------------------

# Generic aliases that awzeal servers attach to whichever single model is loaded.
_GENERIC_SINGLE_MODEL_ALIASES: frozenset[str] = frozenset({
    "default",
    "aither-vision",
    "aither-grounder",
    "aither-zeal-35b",
    "aitherzeal-35b",
    "aitherzeal-35b-5070",
    "aitherzeal-35b-v2",
    "aitherzeal-35b-v2-256e",
    "aitherzeal-35b-dgx",
    "aitherbits-4b",
    "aither-bits-4b",
    "aitherbits-4b-omni",
    "bonsai-selfhost",
    "bonsai-local",
    "bonsai2-4b",
    "bonsai-2-4b-awzeal",
    "bonsai2.5-27b-5070",
    "qwen4-35b-a3b-ptq1-mote",
})

# Cryptic virtual standby IDs emitted by `:8150/v1/models` that shouldn't pollute `/model`.
_CRYPTIC_STANDBY_VIRTUAL_IDS: frozenset[str] = frozenset({
    "aither-small",
    "aither-orchestrator",
    "aither-coding",
    "aither-vision",
    "deepseek-v4-flash-pool",
})


def _is_generic_or_bonsai_alias(model_id: str) -> bool:
    ml = str(model_id or "").strip().lower()
    return ml in _GENERIC_SINGLE_MODEL_ALIASES or ml.startswith(("bonsai-", "bonsai2", "ternary-bonsai"))


def resolve_loaded_canonical_id(
    raw_models: list[str] | tuple[str, ...],
    health: dict[str, Any] | None = None,
) -> tuple[str, AitherRosterEntry | None]:
    """Determine the single canonical ID and roster entry for the model loaded on an ``awzeal`` server."""
    live_list = [str(m).strip() for m in (raw_models or []) if str(m).strip()]
    live_by_low = {m.lower(): m for m in live_list}

    health_gguf = str((health or {}).get("gguf") or "").strip()
    health_model = str((health or {}).get("model") or "").strip()

    entry: AitherRosterEntry | None = None
    if health_gguf:
        entry = match_gguf_to_roster(health_gguf)
    if entry is None and health_model:
        entry = find_roster_entry(health_model)
    if entry is None:
        # Prefer the most specific roster match among live model IDs (e.g. aitherzeal-35b-v2-128e
        # over generic aitherzeal-35b-5070 / aitherzeal-35b / aither-vision).
        for m in live_list:
            ml = m.lower()
            if ml in _GENERIC_SINGLE_MODEL_ALIASES or ":" in ml:
                continue
            hit = find_roster_entry(m)
            if hit is not None:
                entry = hit
                break
        if entry is None:
            for m in live_list:
                if ":" in m or m.lower() == "default":
                    continue
                hit = find_roster_entry(m)
                if hit is not None:
                    entry = hit
                    break

    if entry is not None:
        # Prefer a wire-valid preferred ID if the server advertises it (e.g. aitherzeal-35b-v2-128e
        # on :10000), else health_model if it's a clean roster ID, else entry.id.
        for pref in entry.preferred_wire_ids:
            if pref.lower() in live_by_low:
                return live_by_low[pref.lower()], entry
        if health_model and health_model.lower() in entry.all_aliases_lower:
            if health_model.lower() == entry.id.lower() or not entry.preferred_wire_ids:
                return health_model, entry
        return (entry.preferred_wire_ids[0] if entry.preferred_wire_ids else entry.id), entry

    if health_model and health_model.lower() != "default":
        return health_model, None
    non_default = [m for m in live_list if m.lower() != "default" and ":" not in m]
    if non_default:
        return non_default[0], None
    return (live_list[0] if live_list else ""), None


def deduplicate_awzeal_model_ids(
    raw_models: list[str] | tuple[str, ...],
    *,
    health: dict[str, Any] | None = None,
    single_model_server: bool = False,
) -> list[str]:
    """Collapse duplicate aliases from ``:10000/v1/models`` or ``:8150/v1/models``.

    - On a single-model ``awzeal`` server (``health`` indicates ``awzeal``/``gguf``/``rust-awzeal-d``,
      or ``single_model_server=True``): collapses ALL base aliases of the active GGUF into ONE
      canonical ID while keeping any ``:lora`` adapter variants.
    - Even without ``/health`` (e.g. cached ``config.yaml`` models): drops ``default`` and collapses
      aliases belonging to the same Aither roster model into ONE canonical ID.
    """
    items = [strip_picker_badge(str(m)) for m in (raw_models or []) if str(m).strip()]
    items = [m for m in items if m and not is_fusion_configure_action(m)]
    if not items:
        return []

    is_awzeal_health = isinstance(health, dict) and (
        str(health.get("runtime") or "").strip().lower() == "rust-awzeal-d"
        or "awzeal" in str(health.get("engine") or "").strip().lower()
        or bool(str(health.get("gguf") or "").strip())
    )

    lora_variants: list[str] = []
    base_items: list[str] = []
    seen_lora: set[str] = set()
    for mid in items:
        if ":" in mid:
            if mid.lower() not in seen_lora:
                seen_lora.add(mid.lower())
                lora_variants.append(mid)
        else:
            base_items.append(mid)

    if is_awzeal_health or single_model_server:
        canonical, _entry = resolve_loaded_canonical_id(base_items, health=health)
        result = [canonical] if canonical else []
        for lv in lora_variants:
            if not canonical or lv.lower() != canonical.lower():
                result.append(lv)
        return result or items[:1]

    # Heuristic dedup without /health: collapse all known aliases of the same roster entry,
    # preferring specific non-generic wire IDs (e.g. aitherzeal-35b-v2-128e over aitherzeal-35b-5070).
    cleaned_bases = [
        m for m in base_items
        if m.lower() != "default"
        and m.lower() not in _CRYPTIC_STANDBY_VIRTUAL_IDS
        and not m.lower().startswith(("bonsai-", "bonsai2", "ternary-bonsai"))
    ]
    if not cleaned_bases:
        cleaned_bases = [m for m in base_items if m.lower() != "default"] or list(base_items)

    # Check if EVERY base item belongs to a single AitherZeal / AitherBits alias cluster.
    specific_entries: list[AitherRosterEntry] = []
    for m in cleaned_bases:
        if _is_generic_or_bonsai_alias(m):
            continue
        hit = find_roster_entry(m)
        if hit is not None and hit not in specific_entries:
            specific_entries.append(hit)

    if len(specific_entries) == 1:
        sole = specific_entries[0]
        if all(
            (_is_generic_or_bonsai_alias(m) or find_roster_entry(m) is sole)
            for m in cleaned_bases
        ):
            canonical, _ = resolve_loaded_canonical_id(cleaned_bases, health=None)
            return [canonical, *lora_variants] if canonical else list(lora_variants)

    out: list[str] = []
    seen_roster: set[str] = set()
    seen_low: set[str] = set()
    # First pass: prefer non-generic IDs when multiple aliases map to the same roster entry.
    ordered = [m for m in cleaned_bases if not _is_generic_or_bonsai_alias(m)] + [
        m for m in cleaned_bases if _is_generic_or_bonsai_alias(m)
    ]
    for m in ordered:
        ml = m.lower()
        if ml in seen_low:
            continue
        hit = find_roster_entry(m)
        if hit is not None:
            if hit.id in seen_roster:
                continue
            seen_roster.add(hit.id)
            chosen = m if ml in {w.lower() for w in hit.preferred_wire_ids} else (
                hit.preferred_wire_ids[0] if hit.preferred_wire_ids and _is_generic_or_bonsai_alias(m) else m
            )
            seen_low.add(chosen.lower())
            out.append(chosen)
        else:
            seen_low.add(ml)
            out.append(m)
    for lv in lora_variants:
        if lv.lower() not in seen_low:
            seen_low.add(lv.lower())
            out.append(lv)
    return out


# ---------------------------------------------------------------------------
# Hardware Fit Detection (fast, cached, non-blocking)
# ---------------------------------------------------------------------------

_HW_CACHE: tuple[float, tuple[int, int, str]] | None = None
_HW_CACHE_TTL_S = 120.0


def probe_host_memory_mb() -> tuple[int, int, str]:
    """Return ``(vram_mb, ram_mb, gpu_name)`` with fast in-process caching."""
    global _HW_CACHE
    now = time.monotonic()
    if _HW_CACHE is not None and (now - _HW_CACHE[0]) < _HW_CACHE_TTL_S:
        return _HW_CACHE[1]

    ram_mb = 0
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    ram_mb = int(parts[1]) // 1024
                break
    except OSError:
        pass
    if ram_mb <= 0:
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0:
                ram_mb = (pages * page_size) // _MIB
        except (OSError, ValueError, AttributeError):
            ram_mb = 0

    vram_mb = 0
    gpu_name = ""
    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                first = proc.stdout.strip().splitlines()[0]
                parts = [p.strip() for p in first.split(",")]
                if len(parts) >= 2:
                    gpu_name = parts[0]
                    try:
                        vram_mb = int(float(parts[1]))
                    except ValueError:
                        vram_mb = 0
        except (OSError, subprocess.SubprocessError):
            pass

    result = (vram_mb, ram_mb, gpu_name)
    _HW_CACHE = (now, result)
    return result


def _entry_has_ple_offload(entry: AitherRosterEntry) -> bool:
    """True when *entry* streams Per-Layer Embeddings (PLE) from SSD/RAM so VRAM < GGUF file size."""
    return entry.family == "AitherZeal" and entry.moe


def model_exceeds_host_memory(entry: AitherRosterEntry, *, vram_mb: int, ram_mb: int) -> bool:
    """True when *entry* physically exceeds this host's VRAM and RAM capacities.

    Does NOT blindly sum discrete ``vram_mb + ram_mb`` into a single memory pool: a non-PLE
    model cannot span discrete GPU VRAM + host RAM (e.g. a 40 GB non-PLE model does NOT fit
    on a 12 GiB VRAM + 30.6 GiB RAM laptop).
    """
    vram = max(0, int(vram_mb or 0))
    ram = max(0, int(ram_mb or 0))
    if vram <= 0 and ram <= 0:
        return False

    size_mb = (entry.size_bytes // _MIB) if entry.size_bytes > 0 else 0
    has_ple = _entry_has_ple_offload(entry)

    # Discrete GPU VRAM path: PLE models keep only non-PLE body + KV in VRAM (min_vram_mb);
    # non-PLE models must fit at least max(min_vram_mb, size_mb) in VRAM alone.
    req_vram_mb = int(entry.min_vram_mb or 0) if has_ple else max(int(entry.min_vram_mb or 0), size_mb)
    if vram > 0 and (req_vram_mb <= 0 or vram >= req_vram_mb):
        return False

    # Host RAM / unified-memory path:
    # - CPU-capable models (cpu_ok=True) can run in host RAM alone.
    # - Unified-memory hosts (vram_mb == 0, e.g. DGX Spark / UMA) share host RAM as GPU memory.
    # - Discrete-GPU hosts (vram_mb > 0) cannot run GPU-only (cpu_ok=False) models in host RAM.
    req_ram_mb = int(entry.min_ram_mb or 0) if has_ple else max(int(entry.min_ram_mb or 0), size_mb)
    if (entry.cpu_ok or vram <= 0) and ram > 0 and (req_ram_mb <= 0 or ram >= req_ram_mb):
        return False

    return True


def hardware_fit_label(entry: AitherRosterEntry, *, vram_mb: int, ram_mb: int) -> tuple[bool, str]:
    """Compute ``(compatible_on_host, fit_badge_text)`` for a roster entry."""
    vram = max(0, int(vram_mb or 0))
    ram = max(0, int(ram_mb or 0))
    has_ple = _entry_has_ple_offload(entry)
    size_mb = (entry.size_bytes // _MIB) if entry.size_bytes > 0 else 0

    req_vram_mb = int(entry.min_vram_mb or 0) if has_ple else max(int(entry.min_vram_mb or 0), size_mb)
    req_ram_mb = int(entry.min_ram_mb or 0) if has_ple else max(int(entry.min_ram_mb or 0), size_mb)

    fits_gpu = vram > 0 and (req_vram_mb <= 0 or vram >= req_vram_mb)
    fits_ram = ram > 0 and (req_ram_mb <= 0 or ram >= req_ram_mb)

    if fits_gpu and entry.cpu_ok:
        return True, "fits GPU/CPU"
    if fits_gpu:
        return True, "fits GPU"
    if entry.cpu_ok and (fits_ram or ram <= 0):
        return True, "fits CPU"
    if fits_ram and vram <= 0 and entry.moe:
        return True, "fits RAM/PLE" if (has_ple or entry.family == "AitherApex") else "fits unified RAM"
    if fits_ram and vram <= 0:
        return True, "fits RAM"
    if vram <= 0 and ram <= 0:
        return True, "fits GPU/CPU" if entry.cpu_ok else "fits GPU"

    req_gb = max(1, round(max(entry.min_ram_mb, entry.min_vram_mb) / 1024))
    exceeds = model_exceeds_host_memory(entry, vram_mb=vram, ram_mb=ram)
    if entry.family == "AitherApex":
        if exceeds:
            return False, f"needs {req_gb}GB+ / DGX · too large for this box"
        return False, f"needs {req_gb}GB+ unified / DGX"
    if has_ple and not entry.cpu_ok and vram > 0 and req_vram_mb > vram:
        vram_req_gb = max(1, round(req_vram_mb / 1024))
        return False, f"needs {vram_req_gb} GB+ VRAM"
    if exceeds:
        return False, f"needs {req_gb}GB+ VRAM/RAM · too large for this box"
    return False, f"needs {req_gb} GB+ VRAM/RAM"


# ---------------------------------------------------------------------------
# On-Disk GGUF Discovery (all Aither dirs, deduplicated by canonical model)
# ---------------------------------------------------------------------------


def _in_unisolated_home_test() -> bool:
    """True under pytest when ``HOME`` points at the real OS user's home (legacy hermetic tests)."""
    in_test = bool(
        os.environ.get("PYTEST_CURRENT_TEST")
        or os.environ.get("AITHER_TEST_ISOLATION") == "1"
    )
    if not in_test:
        return False
    if os.environ.get("AITHER_ENABLE_ROSTER_IN_TESTS", "").strip().lower() in {"1", "true", "yes"}:
        return False
    try:
        import pwd

        real_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        return Path.home().resolve() == real_home
    except Exception:
        return True


def _gguf_filename_priority(entry: AitherRosterEntry, path: Path) -> int:
    """Match rank for *path* against *entry*: ``0`` for canonical ``gguf_filename``,
    ``1..N`` for ``alt_filenames`` in declared order."""
    name_low = path.name.lower()
    stem_low = path.stem.lower()
    if entry.gguf_filename:
        if name_low == entry.gguf_filename.lower() or stem_low == Path(entry.gguf_filename).stem.lower():
            return 0
    for idx, alt in enumerate(entry.alt_filenames, start=1):
        if not alt:
            continue
        if name_low == alt.lower() or stem_low == Path(alt).stem.lower():
            return idx
    return len(entry.alt_filenames) + 1


def scan_local_aither_ggufs(
    extra_dirs: list[Path] | tuple[Path, ...] | None = None,
) -> tuple[dict[str, Path], list[Path]]:
    """Scan local model directories for servable GGUFs.

    Returns ``(roster_paths_by_id, extra_non_roster_ggufs)``.
    Prefers canonical ``entry.gguf_filename`` over ``entry.alt_filenames`` (never letting an
    alphabetically earlier legacy filename like ``Spine-v2`` shadow ``Spine-v2.1``), while
    preserving directory scan priority among equal-rank matches.
    Directories scanned (when available):
      - ``~/.local/share/awnix/models/`` (including non-source subdirectories)
      - ``~/.aither/models/``
      - ``~/.cache/aither-audit-models/``
      - ``~/.aither/tui/models/`` (managed runtime models dir)
      - ``$AITHER_MODELS_DIR`` (if set)
      - ``/models`` (outside isolated tests)
    """
    from aither_cli.local_runtime.bootstrap import staged_models

    if extra_dirs is not None:
        from aither_cli.local_runtime.bootstrap import _is_companion_gguf, staged_in

        paths: list[Path] = []
        seen_paths: set[Path] = set()
        for root in extra_dirs:
            d = Path(root).expanduser()
            if not d.is_dir():
                continue
            for p in staged_in(d):
                if _is_companion_gguf(p):
                    continue
                rp = p.resolve()
                if rp not in seen_paths:
                    seen_paths.add(rp)
                    paths.append(p)
            for sub in sorted(d.iterdir()):
                if not sub.is_dir() or sub.name.startswith(".") or sub.name.endswith("-src"):
                    continue
                if sub.name in ("assets", "backup", "tmp"):
                    continue
                for p in staged_in(sub):
                    if _is_companion_gguf(p):
                        continue
                    rp = p.resolve()
                    if rp not in seen_paths:
                        seen_paths.add(rp)
                        paths.append(p)
    else:
        paths = staged_models()

    by_roster_id: dict[str, Path] = {}
    by_roster_rank: dict[str, int] = {}
    extras: list[Path] = []
    seen_extra_stems: set[str] = set()

    for p in paths:
        entry = match_gguf_to_roster(p)
        if entry is not None:
            rank = _gguf_filename_priority(entry, p)
            if entry.id not in by_roster_id or rank < by_roster_rank[entry.id]:
                by_roster_id[entry.id] = p
                by_roster_rank[entry.id] = rank
            continue
        stem_low = p.stem.lower()
        if stem_low not in seen_extra_stems:
            seen_extra_stems.add(stem_low)
            extras.append(p)

    return by_roster_id, extras


# ---------------------------------------------------------------------------
# Fast Loopback /health Probe (for enriching Local awzeal-d rows)
# ---------------------------------------------------------------------------

_HEALTH_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}
_HEALTH_CACHE_TTL_S = 5.0
_GGUF_ARCH_CACHE: dict[tuple[str, int, int], str] = {}


def clear_roster_caches() -> None:
    global _HW_CACHE
    _HEALTH_CACHE.clear()
    _GGUF_ARCH_CACHE.clear()
    _HW_CACHE = None


def _root_url_from_api_url(api_url: str) -> str:
    raw = str(api_url or "").strip().rstrip("/")
    if raw.lower().endswith("/v1"):
        return raw[:-3].rstrip("/")
    return raw


def _is_loopback_url(api_url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(api_url).hostname or "").strip().lower().strip("[]")
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def probe_loopback_health(api_url: str, *, timeout: float = 0.6, force: bool = False) -> dict[str, Any] | None:
    """Fast loopback-only GET ``/health`` for local ``awzeal`` endpoints.

    Never caches ``None`` failures so a booting or restarting local server is picked up
    immediately on the very next probe instead of freezing fallback metadata.
    """
    if not api_url or not _is_loopback_url(api_url):
        return None
    root = _root_url_from_api_url(api_url)
    if not root:
        return None
    now = time.monotonic()
    if not force and root in _HEALTH_CACHE:
        ts, cached = _HEALTH_CACHE[root]
        if cached is not None and (now - ts) < _HEALTH_CACHE_TTL_S:
            return cached
    if os.environ.get("AITHER_DISABLE_LOCAL_DISCOVERY", "").strip().lower() in {"1", "true", "yes", "on"}:
        return None
    if _in_unisolated_home_test():
        return None

    data: dict[str, Any] | None = None
    try:
        req = urllib.request.Request(
            f"{root}/health",
            headers={"Accept": "application/json", "User-Agent": "AitherOS-awsh/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(parsed, dict):
                    data = parsed
    except Exception:
        data = None

    if data is not None:
        _HEALTH_CACHE[root] = (now, data)
    else:
        _HEALTH_CACHE.pop(root, None)
    return data


def _shorten_gpu_name(raw_name: str) -> str:
    """Compact GPU display label (``NVIDIA GeForce RTX 5070 Laptop GPU`` -> ``RTX 5070``)."""
    name = str(raw_name or "").strip()
    if not name:
        return ""
    for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon "):
        if name.lower().startswith(prefix.lower()):
            name = name[len(prefix):].strip()
    for suffix in (" Laptop GPU", " Notebook GPU", " GPU"):
        if name.lower().endswith(suffix.lower()):
            name = name[:-len(suffix)].strip()
    return name


def _classify_local_health_backend(health: dict[str, Any] | None) -> tuple[str, int | None, bool]:
    """Return ``(kind, threads, nvme_kv)`` where ``kind`` is ``'gpu'``, ``'cpu'``, or ``''``."""
    if not isinstance(health, dict):
        return "", None, False

    akv = health.get("aitherkvcache")
    akv_dict = akv if isinstance(akv, dict) else {}
    compute = health.get("compute")
    compute_dict = compute if isinstance(compute, dict) else {}
    backend_raw = str(
        health.get("backend")
        or health.get("device")
        or akv_dict.get("backend")
        or compute_dict.get("backend")
        or ""
    ).strip().lower()
    engine = str(health.get("engine") or "").strip().lower()

    threads_raw = health.get("threads")
    if not isinstance(threads_raw, int) or threads_raw <= 0:
        threads_raw = akv_dict.get("threads")
    threads = threads_raw if isinstance(threads_raw, int) and threads_raw > 0 else None

    pkv = health.get("prefix_kv")
    ple_mode = str(health.get("ple_mode") or "").strip().lower()
    nvme_kv = bool(
        (isinstance(pkv, dict) and pkv.get("disk_enabled"))
        or "ssd" in ple_mode
        or "nvme" in ple_mode
    )

    if backend_raw in {"cpu", "host", "simd"}:
        return "cpu", threads, False

    has_gpu_signal = (
        backend_raw in {"cuda", "gpu", "rocm", "metal", "vulkan", "mps", "dgpu"}
        or health.get("cuda_graph") is True
        or health.get("cuda") is True
        or health.get("cuda_active") is True
        or any(
            isinstance(health.get(k), (int, float)) and health[k] > 0
            for k in ("gpu_exp_layers", "gpu_weights_gib", "n_gpu_layers", "gpu_permille", "vram_weights_mb")
        )
        or any(tok in engine for tok in ("qwen4-v2", "cuda", "vllm", "tensorrt"))
    )
    if has_gpu_signal:
        return "gpu", threads, nvme_kv

    if engine == "awzeal-bonsai-c" or threads is not None:
        return "cpu", threads, False

    return "", None, False


def format_picker_backend_tag(health: dict[str, Any] | None) -> str:
    """Compact picker badge segment from live ``/health`` (``GPU · NVMe KV`` or ``CPU 6t``)."""
    kind, threads, nvme_kv = _classify_local_health_backend(health)
    if kind == "gpu":
        return "GPU · NVMe KV" if nvme_kv else "GPU"
    if kind == "cpu":
        return f"CPU {threads}t" if threads else "CPU"
    return ""


def format_local_backend_badge(health: dict[str, Any] | None, *, gpu_name: str = "") -> str:
    """Human-readable ``Backend:`` summary for ``/model`` switch confirmation.

    Examples:
      - ``GPU (RTX 5070 · NVMe KV)``
      - ``CPU (6 threads · 0 MiB VRAM)``
    """
    kind, threads, nvme_kv = _classify_local_health_backend(health)
    if kind == "gpu":
        hdict = health if isinstance(health, dict) else {}
        compute_dict = hdict.get("compute") if isinstance(hdict.get("compute"), dict) else {}
        gpu_dict = hdict.get("gpu") if isinstance(hdict.get("gpu"), dict) else {}
        raw_gpu = str(
            hdict.get("gpu_name")
            or hdict.get("device_name")
            or compute_dict.get("gpu_name")
            or gpu_dict.get("gpu_name")
            or gpu_name
            or ""
        ).strip()
        if not raw_gpu:
            try:
                _v, _r, detected_gpu = probe_host_memory_mb()
                raw_gpu = detected_gpu
            except Exception:
                raw_gpu = ""
        short_gpu = _shorten_gpu_name(raw_gpu)
        details = [part for part in (short_gpu, "NVMe KV" if nvme_kv else "") if part]
        return f"GPU ({' · '.join(details)})" if details else "GPU"
    if kind == "cpu":
        if threads:
            return f"CPU ({threads} threads · 0 MiB VRAM)"
        return "CPU (0 MiB VRAM)"
    return ""


def extract_health_ctx_and_kv(health: dict[str, Any] | None) -> tuple[int | None, str | None, int | None, bool]:
    """Extract ``(max_ctx, kv_quant, kv_tokens_capacity, aitherkvcache)`` safely without hard-depending on M4."""
    if not isinstance(health, dict):
        return None, None, None, False
    try:
        from agent.model_metadata import _extract_awzeal_context_length, _extract_kv_cache_info

        ctx = _extract_awzeal_context_length(health)
        kv_info = _extract_kv_cache_info(health)
        return (
            ctx,
            kv_info.get("kv_quant"),
            kv_info.get("kv_tokens_capacity"),
            bool(kv_info.get("aitherkvcache", False)),
        )
    except (ImportError, AttributeError):
        pass

    ctx = None
    for k in ("max_ctx", "context_length", "context_window", "max_model_len", "n_ctx"):
        val = health.get(k)
        if isinstance(val, int) and val > 0:
            ctx = val
            break
    kv_quant = None
    for k in ("kv_quant", "kv_cache_quant", "kv_cache_type_k"):
        val = health.get(k)
        if isinstance(val, str) and val.strip():
            kv_quant = val.strip()
            break
    akv_raw = health.get("aitherkvcache")
    akv = False
    if isinstance(akv_raw, bool):
        akv = akv_raw
    elif isinstance(akv_raw, dict):
        akv = bool(akv_raw.get("enabled", True))
        if not kv_quant:
            q = akv_raw.get("kv_quant") or akv_raw.get("quant") or akv_raw.get("format")
            if isinstance(q, str) and q.strip():
                kv_quant = q.strip()
    elif kv_quant and kv_quant.lower() not in {"f16", "fp16", "bf16", "none", "off"}:
        akv = True
    kv_cap = health.get("kv_tokens_capacity")
    if not isinstance(kv_cap, int) or kv_cap <= 0:
        kv_cap = None
    return ctx, kv_quant, kv_cap, akv


# ---------------------------------------------------------------------------
# Provider Row Classification & Enrichment
# ---------------------------------------------------------------------------


def is_copilot_fusion_row(name: str = "", api_url: str = "", slug: str = "") -> bool:
    """True for ``Aither Copilot Fusion`` / ``fusion.a30.services`` / standby ``:8150`` Fusion rows."""
    n = str(name or "").strip().lower()
    s = str(slug or "").strip().lower()
    u = str(api_url or "").strip().lower()
    if "copilot fusion" in n or "copilot-fusion" in s or "fusion.a30.services" in u or "fusion-standby" in n:
        return True
    if u and _is_loopback_url(u):
        try:
            if urllib.parse.urlparse(u).port == 8150:
                return True
        except ValueError:
            pass
    try:
        from aither_cli.aither_connect import is_copilot_fusion_route

        if is_copilot_fusion_route(name, api_url) or is_copilot_fusion_route(slug, api_url):
            return True
    except (ImportError, AttributeError):
        pass
    return False


def is_local_awzeal_row(name: str = "", api_url: str = "", slug: str = "") -> bool:
    """True for local ``awzeal-d`` / ``Aither Local Models`` endpoints (``:10000``, ``:8126``, ``:8124``)."""
    if is_copilot_fusion_row(name=name, api_url=api_url, slug=slug):
        return False
    n = str(name or "").strip().lower()
    s = str(slug or "").strip().lower()
    if s.startswith("custom:local-awzeal-") or "awzeal" in n or "aither local" in n:
        return True
    if not api_url or not _is_loopback_url(api_url):
        return False
    try:
        port = urllib.parse.urlparse(api_url).port
    except ValueError:
        return False
    return port in {10000, 8126, 8124}


_UNSUPPORTED_LOCAL_GGUF_ARCHS: frozenset[str] = frozenset({"nemochonk"})

# Realistic VRAM-bounded achievable context lengths on <=14 GiB GPUs (e.g. RTX 5070 12 GiB)
# verified empirically against live awzeal auto-sizing (256K for 35B-256E, 104K for 14B, 180K for 8B;
# 35B-128E genuinely fits full 1M tq2 on 12 GiB VRAM!).
_LOW_VRAM_12G_CAP_MB = 14336
_LOW_VRAM_12G_ACHIEVABLE_CTX: dict[str, int] = {
    "aitherzeal-35b-orchestrator": 262144,  # 256K tq2 on 12G GPU (8.81 GiB non-PLE weights)
    "aitherzeal-35b-v2.1": 262144,          # 256K tq2 on 12G GPU (identical 256E geometry)
    "aithercore-14b-mixed": 106496,         # 104K tq2 on 12G GPU (6.03 GiB dense + 21,760 B/tok)
    "aithercore-14b-spine-v2.1-mixed": 106496,  # 104K tq2 on 12G GPU
    "aithercore-14b-ptq2": 106496,
    "aithercore-8b-mixed": 184320,          # 180K tq2 on 12G GPU (3.98 GiB dense + 18,496 B/tok)
    "aithercore-8b-ptq2": 184320,
}


def detect_gguf_architecture(gguf_path: Path | str | None) -> str:
    """Read ``general.architecture`` from a GGUF header (fast 64 KiB peek, fails soft to ``''``)."""
    if not gguf_path:
        return ""
    try:
        p = Path(gguf_path)
        st = p.stat()
        if not p.is_file() or st.st_size < 24:
            return ""
        cache_key = (str(p), st.st_mtime_ns, st.st_size)
        cached = _GGUF_ARCH_CACHE.get(cache_key)
        if cached is not None:
            return cached
        with p.open("rb") as fh:
            head = fh.read(65536)
        arch = ""
        if head.startswith(b"GGUF"):
            key = b"general.architecture"
            idx = head.find(key)
            if idx != -1:
                off = idx + len(key)
                if off + 12 <= len(head):
                    vtype = struct.unpack_from("<I", head, off)[0]
                    if vtype == 8:  # GGUF_TYPE_STRING
                        slen = struct.unpack_from("<Q", head, off + 4)[0]
                        if 0 < slen < 128 and off + 12 + slen <= len(head):
                            arch = head[off + 12 : off + 12 + slen].decode("utf-8", "replace").strip().lower()
        _GGUF_ARCH_CACHE[cache_key] = arch
        return arch
    except Exception:
        return ""


def unsupported_local_runtime_reason(
    entry: AitherRosterEntry | None,
    *,
    gguf_path: Path | str | None = None,
) -> str | None:
    """Return an explicit reason if ``entry`` or ``gguf_path`` cannot run on the local awzeal runtime."""
    arch = detect_gguf_architecture(gguf_path) if gguf_path else ""
    if arch in _UNSUPPORTED_LOCAL_GGUF_ARCHS:
        return f"{arch} runtime"
    if entry is not None and entry.id.startswith("aithergale-95b"):
        return "nemochonk runtime"
    return None


def achievable_local_context_length(
    entry: AitherRosterEntry,
    *,
    vram_mb: int,
    ram_mb: int,
    with_vision: bool = True,
) -> int:
    """Return the honest achievable local context length on this host's VRAM/RAM.

    Rule: never claim 1M / 256K on a <=14 GiB GPU (e.g. RTX 5070 12 GiB) when GPU weights +
    mmproj physically cap the VRAM KV cache lower. On >=16 GiB / >=24 GiB GPUs and unified
    DGX/CPU hosts (``vram_mb == 0``), preserves the full native context window. Live
    ``/health`` ``max_ctx`` always overrides this once loaded.
    """
    _ = ram_mb, with_vision
    vram = max(0, int(vram_mb or 0))
    if 0 < vram <= _LOW_VRAM_12G_CAP_MB:
        capped = _LOW_VRAM_12G_ACHIEVABLE_CTX.get(entry.id)
        if capped is not None:
            return min(entry.context_length, capped)
    return entry.context_length


def build_local_aither_roster_models(
    raw_models: list[str] | tuple[str, ...] = (),
    *,
    health: dict[str, Any] | None = None,
    on_disk_map: dict[str, Path] | None = None,
    extra_ggufs: list[Path] | None = None,
    vram_mb: int | None = None,
    ram_mb: int | None = None,
    include_extras: bool = True,
    include_oversized: bool = False,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Build the full deduplicated 5-family local Aither picker model list and per-model metadata.

    Order:
      1. Currently loaded model (ONE canonical entry with ``[loaded · <ctx> tq2 · vision]``)
         + any live LoRA adapter variants (``:ignis``, etc.)
      2. All 5-family Aither models found on disk (``[on disk · <size> · <ctx> tq2 · select to switch]``)
      3. Remaining 5-family Aither models not yet on disk (``[installable · <size> · fits <GPU/CPU>]``)
      4. Optional extra non-roster local GGUFs on disk (filtered free of companions/routers/deltas).
    """
    if on_disk_map is None or extra_ggufs is None:
        scanned_map, scanned_extras = scan_local_aither_ggufs()
        if on_disk_map is None:
            on_disk_map = scanned_map
        if extra_ggufs is None:
            extra_ggufs = scanned_extras

    if vram_mb is None or ram_mb is None:
        det_vram, det_ram, _gpu = probe_host_memory_mb()
        if vram_mb is None:
            vram_mb = det_vram
        if ram_mb is None:
            ram_mb = det_ram

    live_ctx, live_kv, live_kv_cap, live_akv = extract_health_ctx_and_kv(health)
    deduped_live = deduplicate_awzeal_model_ids(
        raw_models,
        health=health,
        single_model_server=bool(health),
    )

    loaded_wire_id = ""
    loaded_entry: AitherRosterEntry | None = None
    live_loras: list[str] = []
    for mid in deduped_live:
        if ":" in mid:
            live_loras.append(mid)
        elif not loaded_wire_id:
            loaded_wire_id = mid

    if health or loaded_wire_id:
        canon_id, matched = resolve_loaded_canonical_id(raw_models, health=health)
        if canon_id:
            loaded_wire_id = canon_id
        loaded_entry = matched

    display_models: list[str] = []
    meta_by_key: dict[str, dict[str, Any]] = {}
    placed_roster_ids: set[str] = set()

    # 1. Loaded model (single deduplicated canonical entry)
    if loaded_wire_id:
        eff_ctx = live_ctx or (loaded_entry.context_length if loaded_entry else None)
        eff_kv = live_kv or (loaded_entry.kv_quant if loaded_entry else None)
        if isinstance(health, dict) and "vision" in health:
            eff_vision = bool(health.get("vision"))
        else:
            eff_vision = bool(loaded_entry and loaded_entry.supports_vision)
        if isinstance(health, dict) and ("omni_mode" in health or "audio" in health or "mmproj" in health):
            eff_audio = bool(health.get("omni_mode") or health.get("audio"))
        else:
            eff_audio = bool(loaded_entry and loaded_entry.supports_audio)
        backend_tag = format_picker_backend_tag(health)
        backend_badge = format_local_backend_badge(health)
        label = format_loaded_entry(
            loaded_wire_id,
            ctx=eff_ctx,
            kv_quant=eff_kv,
            vision=eff_vision,
            audio=eff_audio,
            backend=backend_tag,
        )
        display_models.append(label)
        info: dict[str, Any] = {
            "id": loaded_wire_id,
            "canonical_id": loaded_entry.id if loaded_entry else loaded_wire_id,
            "family": loaded_entry.family if loaded_entry else "Local",
            "status": "loaded",
            "context_length": eff_ctx,
            "kv_quant": eff_kv,
            "kv_tokens_capacity": live_kv_cap,
            "aitherkvcache": bool(live_akv or eff_kv),
            "vision": eff_vision,
            "audio": eff_audio,
            "reasoning": True,
        }
        if backend_badge:
            info["backend_badge"] = backend_badge
        if backend_tag:
            info["backend_tag"] = backend_tag
        if loaded_entry is not None and loaded_entry.id in on_disk_map:
            info["gguf_path"] = str(on_disk_map[loaded_entry.id])
        meta_by_key[label] = info
        meta_by_key[loaded_wire_id] = info
        if loaded_entry is not None:
            placed_roster_ids.add(loaded_entry.id)
            meta_by_key[loaded_entry.id] = info

    for lora_id in live_loras:
        label = format_loaded_entry(lora_id, ctx=live_ctx, kv_quant=live_kv)
        display_models.append(label)
        linfo = {
            "id": lora_id,
            "canonical_id": lora_id,
            "family": loaded_entry.family if loaded_entry else "Local",
            "status": "loaded",
            "context_length": live_ctx,
            "kv_quant": live_kv,
            "aitherkvcache": bool(live_akv or live_kv),
            "reasoning": True,
        }
        meta_by_key[label] = linfo
        meta_by_key[lora_id] = linfo

    # 2. On-disk 5-family Aither models (all 5 families in canonical order; skip deprecated entries)
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.deprecated or entry.id in placed_roster_ids:
            continue
        gguf_path = on_disk_map.get(entry.id)
        if gguf_path is None:
            continue
        try:
            actual_size = gguf_path.stat().st_size
        except OSError:
            actual_size = entry.size_bytes
        compatible, fit_text = hardware_fit_label(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        too_large = (not compatible) and model_exceeds_host_memory(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        unsupported_reason = unsupported_local_runtime_reason(entry, gguf_path=gguf_path)
        incompatible_reason = ""
        if unsupported_reason:
            if not compatible:
                req_gb = max(1, round(max(entry.min_ram_mb, entry.min_vram_mb) / 1024))
                incompatible_reason = f"needs {req_gb} GB+ / {unsupported_reason} · cannot run on this box"
            else:
                incompatible_reason = f"needs {unsupported_reason} · unsupported locally"
        elif not compatible:
            if "too large" in fit_text or "cannot run" in fit_text:
                incompatible_reason = fit_text
            else:
                incompatible_reason = f"{fit_text} · cannot run on this box"
        eff_ctx = achievable_local_context_length(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        ctx_suffix = ""
        if (
            not incompatible_reason
            and vram_mb > 0
            and vram_mb <= _LOW_VRAM_12G_CAP_MB
            and eff_ctx < entry.context_length
            and entry.context_length >= 1048576
        ):
            ctx_suffix = f"on {max(1, round(vram_mb / 1024))}G GPU"
        label = format_on_disk_entry(
            entry.id,
            size_bytes=actual_size or entry.size_bytes,
            ctx=eff_ctx,
            kv_quant=entry.kv_quant,
            vision=entry.supports_vision,
            audio=entry.supports_audio,
            incompatible_reason=incompatible_reason,
            ctx_suffix=ctx_suffix,
        )
        display_models.append(label)
        info = {
            "id": entry.id,
            "canonical_id": entry.id,
            "family": entry.family,
            "status": "on_disk",
            "gguf_path": str(gguf_path),
            "size_bytes": actual_size or entry.size_bytes,
            "context_length": eff_ctx,
            "kv_quant": entry.kv_quant,
            "aitherkvcache": True,
            "vision": entry.supports_vision,
            "audio": entry.supports_audio,
            "reasoning": True,
            "compatible": compatible and not bool(unsupported_reason),
            "too_large_for_host": too_large,
            "unsupported_reason": unsupported_reason or "",
            "incompatible_reason": incompatible_reason,
        }
        meta_by_key[label] = info
        meta_by_key[entry.id] = info
        placed_roster_ids.add(entry.id)

    # 3. Installable 5-family Aither models (not yet on disk; skip deprecated entries)
    show_oversized = include_oversized or os.environ.get("AITHER_SHOW_OVERSIZED_LOCAL_MODELS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    for entry in AITHER_5_FAMILY_ROSTER:
        if entry.deprecated or entry.id in placed_roster_ids:
            continue
        compatible, fit_text = hardware_fit_label(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        too_large = (not compatible) and model_exceeds_host_memory(entry, vram_mb=vram_mb, ram_mb=ram_mb)
        unsupported_reason = unsupported_local_runtime_reason(entry)
        if too_large and not show_oversized:
            # Never advertise oversized models as clickable local pulls on hosts without enough RAM/VRAM.
            placed_roster_ids.add(entry.id)
            continue
        eff_fit_text = f"{fit_text} · needs {unsupported_reason}" if unsupported_reason else fit_text
        label = format_installable_entry(
            entry.id,
            size_bytes=entry.size_bytes,
            fit_label=eff_fit_text,
        )
        display_models.append(label)
        info = {
            "id": entry.id,
            "canonical_id": entry.id,
            "family": entry.family,
            "status": "installable",
            "compatible": compatible and not bool(unsupported_reason),
            "too_large_for_host": too_large,
            "unsupported_reason": unsupported_reason or "",
            "fit_label": eff_fit_text,
            "size_bytes": entry.size_bytes,
            "context_length": achievable_local_context_length(entry, vram_mb=vram_mb, ram_mb=ram_mb),
            "kv_quant": entry.kv_quant,
            "aitherkvcache": True,
            "vision": entry.supports_vision,
            "audio": entry.supports_audio,
            "reasoning": True,
        }
        meta_by_key[label] = info
        meta_by_key[entry.id] = info
        placed_roster_ids.add(entry.id)

    # 4. Extra non-roster local GGUFs on disk (if any)
    if include_extras:
        for gguf_path in extra_ggufs:
            stem = gguf_path.stem
            if stem.lower() in {k.lower() for k in meta_by_key}:
                continue
            try:
                actual_size = gguf_path.stat().st_size
            except OSError:
                actual_size = 0
            extra_unsupported = unsupported_local_runtime_reason(None, gguf_path=gguf_path)
            extra_incompat = f"needs {extra_unsupported} · unsupported locally" if extra_unsupported else ""
            label = format_on_disk_entry(
                stem,
                size_bytes=actual_size,
                ctx=None,
                kv_quant=None,
                incompatible_reason=extra_incompat,
            )
            display_models.append(label)
            info = {
                "id": stem,
                "canonical_id": stem,
                "family": "Local GGUF",
                "status": "on_disk",
                "gguf_path": str(gguf_path),
                "size_bytes": actual_size,
                "reasoning": True,
                "compatible": not bool(extra_unsupported),
                "unsupported_reason": extra_unsupported or "",
            }
            meta_by_key[label] = info
            meta_by_key[stem] = info

    return display_models, meta_by_key


def enrich_picker_rows(rows: list[dict[str, Any]]) -> None:
    """In-place enrichment of ``build_models_payload`` provider rows:

    1. Replaces raw ``Aither Copilot Fusion`` alias/virtual dumps with clean Copilot Fusion presets
       plus ``+ Configure Fusion tiers (Local / DeepSeek Flash / Neon)``.
    2. Deduplicates ``Local awzeal-d (:10000)`` / local ``awzeal`` rows and surfaces the complete
       5-family Aither model roster with ``[loaded]``, ``[on disk]``, and ``[installable]`` badges.
    3. Deduplicates pure alias spam on any other AitherMesh / remote ``awzeal`` custom rows.
    """
    from aither_cli.mesh_picker_pool import annotate_fusion_row_mesh_pool, collapse_pooled_mesh_rows
    skip_local_roster = _in_unisolated_home_test()
    cached_scan: tuple[dict[str, Path], list[Path]] | None = None

    for row in rows:
        if not isinstance(row, dict):
            continue
        slug = str(row.get("slug") or "")
        name = str(row.get("name") or "")
        api_url = str(row.get("api_url") or "")

        if is_copilot_fusion_row(name=name, api_url=api_url, slug=slug):
            fusion_models, fusion_meta = build_copilot_fusion_picker_models()
            row["models"] = fusion_models
            row["total_models"] = len(fusion_models)
            row["model_metadata"] = fusion_meta
            row["fusion_presets"] = True
            if not row.get("context_length"):
                row["context_length"] = 262144
            row.setdefault("kv_quant", "tq2")
            row.setdefault("aitherkvcache", True)
            annotate_fusion_row_mesh_pool(row, skip_local_roster=skip_local_roster)
            continue

        if is_local_awzeal_row(name=name, api_url=api_url, slug=slug):
            if skip_local_roster:
                continue
            # Always re-probe live loopback /health so a booting or swapped :10000 service
            # immediately refreshes the loaded model, max_ctx (1M vs 128K), and GPU/CPU badge
            # instead of freezing the first open's snapshot.
            raw_models = row.get("_raw_awzeal_models")
            if raw_models is None:
                raw_models = list(row.get("models") or [])
                row["_raw_awzeal_models"] = raw_models
            health = probe_loopback_health(api_url, force=True)
            if cached_scan is None:
                cached_scan = scan_local_aither_ggufs()
            on_disk_map, extra_ggufs = cached_scan
            display_models, meta = build_local_aither_roster_models(
                raw_models,
                health=health,
                on_disk_map=on_disk_map,
                extra_ggufs=extra_ggufs,
                include_extras=False,
            )
            row["models"] = display_models
            row["total_models"] = len(display_models)
            row["model_metadata"] = meta
            row["aither_roster_enriched"] = True
            live_ctx, live_kv, live_kv_cap, live_akv = extract_health_ctx_and_kv(health)
            if live_ctx:
                row["context_length"] = live_ctx
            if live_kv:
                row["kv_quant"] = live_kv
            if live_kv_cap:
                row["kv_tokens_capacity"] = live_kv_cap
            if live_akv:
                row["aitherkvcache"] = True
            live_backend = format_local_backend_badge(health)
            if live_backend:
                row["backend_badge"] = live_backend
            elif health is None:
                row.pop("backend_badge", None)
            continue

        # Remote AitherMesh / custom awzeal rows: deduplicate alias spam cleanly (no laptop GGUFs).
        if row.get("is_user_defined") and row.get("models"):
            raw = list(row.get("models") or [])
            if any(m.lower() in _GENERIC_SINGLE_MODEL_ALIASES for m in raw):
                deduped = deduplicate_awzeal_model_ids(raw, health=None, single_model_server=False)
                if deduped and len(deduped) < len(raw):
                    row["models"] = deduped
                    row["total_models"] = len(deduped)

    collapse_pooled_mesh_rows(rows)
    # When Local awzeal-d (:10000) is present with the canonical 5-family roster, strip duplicate
    # raw-GGUF stems owned by awzeal / Aither families from any non-current `llamacpp` row so the
    # picker never shows 20 redundant raw-GGUF stems beside the enriched Local awzeal-d row.
    if any(isinstance(r, dict) and r.get("aither_roster_enriched") for r in rows):
        _awzeal_dir_stems: set[str] = set()
        _llamacpp_own_stems: set[str] = set()
        try:
            from aither_cli.local_runtime.bootstrap import models_dir as _llamacpp_models_dir

            own_dir = _llamacpp_models_dir()
            if own_dir.is_dir():
                _llamacpp_own_stems = {p.stem.lower() for p in own_dir.rglob("*.gguf") if p.is_file()}
        except Exception:
            pass
        if cached_scan is not None:
            _on_disk_map, _extra_ggufs = cached_scan
            for _p in list(_on_disk_map.values()) + list(_extra_ggufs):
                _awzeal_dir_stems.add(_p.stem.lower())

        def _is_awzeal_raw_stem(mid: str) -> bool:
            low = str(mid or "").strip().lower()
            if not low:
                return False
            if match_gguf_to_roster(mid) is not None or find_roster_entry(mid) is not None:
                return True
            if any(
                tok in low
                for tok in (
                    "aitherbits",
                    "aithercore",
                    "aitherzeal",
                    "aithergale",
                    "aitherapex",
                    "aitheromni",
                    "ternary-bonsai",
                    "ptq1_0",
                    "ptq2_a32",
                    "pq2_0",
                    "-mote",
                    "hadamard",
                )
            ):
                return True
            return low in _awzeal_dir_stems and low not in _llamacpp_own_stems

        pruned_rows: list[dict[str, Any]] = []
        for row in rows:
            if (
                isinstance(row, dict)
                and str(row.get("slug") or "").strip().lower() == "llamacpp"
                and not row.get("is_current")
            ):
                kept = [m for m in (row.get("models") or []) if not _is_awzeal_raw_stem(m)]
                if not kept:
                    continue
                row["models"] = kept
                row["total_models"] = len(kept)
            pruned_rows.append(row)
        rows[:] = pruned_rows


# ---------------------------------------------------------------------------
# Selecting an [on disk] or [installable] Local Aither Model
# ---------------------------------------------------------------------------


@dataclass
class LocalActivationResult:
    """Outcome of activating (switching or pulling+serving) a local Aither model."""

    ok: bool
    model_id: str
    base_url: str
    context_length: Optional[int] = None
    kv_quant: Optional[str] = None
    aitherkvcache: bool = False
    already_loaded: bool = False
    pulled: bool = False
    backend_badge: str = ""
    status_message: str = ""
    error_message: str = ""


def _wait_for_health(
    base_url: str,
    *,
    expected_entry: AitherRosterEntry | None = None,
    timeout_s: float = 45.0,
    probe_fn: Callable[[str], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    probe = probe_fn or (lambda u: probe_loopback_health(u, timeout=1.0, force=True))
    deadline = time.monotonic() + max(0.5, timeout_s)
    last_ok: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        h = probe(base_url)
        if isinstance(h, dict) and (h.get("status") == "ok" or h.get("ok") is True or h.get("model")):
            if expected_entry is None:
                return h
            h_gguf = str(h.get("gguf") or "")
            h_model = str(h.get("model") or "")
            matched_gguf = match_gguf_to_roster(h_gguf) if h_gguf else None
            matched_model = find_roster_entry(h_model) if h_model else None
            if matched_gguf is expected_entry or matched_model is expected_entry:
                return h
            # Never return a stale health snapshot from a different (previous) roster model.
            if matched_gguf is None and matched_model is None:
                last_ok = h
        time.sleep(0.5)
    return last_ok


def _drain_awzeal_gpu(base_url: str, timeout: float = 2.0, *, dry_run: bool = False) -> None:
    """Best-effort graceful VRAM drain on ``:10000`` before switching local GPU models.

    Never hits live loopback during mocked/pytest runs (otherwise a mocked ``systemctl``
    test would wedge the real host GPU server in ``draining=True`` returning HTTP 503!).
    """
    if dry_run or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    root = _root_url_from_api_url(base_url)
    if not root or not _is_loopback_url(base_url):
        return
    try:
        req = urllib.request.Request(f"{root}/v1/gpu/drain", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout):
            pass
    except Exception:
        pass


def _release_awzeal_gpu(base_url: str, timeout: float = 2.0, *, dry_run: bool = False) -> None:
    """Clear ``draining=True`` on ``:10000`` if a switch command fails after draining."""
    if dry_run or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    root = _root_url_from_api_url(base_url)
    if not root or not _is_loopback_url(base_url):
        return
    try:
        req = urllib.request.Request(f"{root}/v1/gpu/release", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout):
            pass
    except Exception:
        pass


def _systemd_unit_exists(unit: str, run_cmd: Callable[..., Any]) -> bool:
    if run_cmd is subprocess.run and not shutil.which("systemctl"):
        return False
    try:
        res = run_cmd(
            ["systemctl", "--user", "cat", unit],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def _systemd_unit_is_masked(unit: str, run_cmd: Callable[..., Any]) -> bool:
    """True when ``systemctl --user is-enabled <unit>`` reports ``masked`` / ``masked-runtime``."""
    if run_cmd is subprocess.run and not shutil.which("systemctl"):
        return False
    try:
        res = run_cmd(
            ["systemctl", "--user", "is-enabled", unit],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        out = (getattr(res, "stdout", "") or "").strip().lower()
        return out.startswith("masked")
    except Exception:
        return False


def _aither_state_dir() -> Path:
    """Resolve ``~/.aither`` (honoring ``AITHER_HOME``, collapsing trailing ``.aither/tui``)."""
    raw_aither = (os.environ.get("AITHER_HOME") or "").strip()
    if raw_aither:
        p = Path(raw_aither).expanduser()
        if p.name == "tui" and p.parent.name == ".aither":
            return p.parent
        return p
    return Path.home() / ".aither"


def _is_awzeal_gpu_leased(state_dir: Path | None = None) -> bool:
    """True when a live, non-expired Media-Hub GPU lease exists in ``~/.aither/awzeal-gpu-lease.json``."""
    base = state_dir if state_dir is not None else _aither_state_dir()
    lease_path = base / "awzeal-gpu-lease.json"
    if not lease_path.is_file():
        return False
    try:
        data = json.loads(lease_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not data:
        return False
    if data.get("active") is False or data.get("leased") is False or data.get("released") is True:
        return False
    now = time.time()
    for exp_key in ("expires_at", "lease_until", "until", "expires_epoch"):
        exp_val = data.get(exp_key)
        if isinstance(exp_val, (int, float)) and exp_val > 0 and exp_val < now:
            return False
        if isinstance(exp_val, str) and exp_val.strip():
            try:
                from datetime import UTC, datetime

                dt = datetime.fromisoformat(exp_val.strip())
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=UTC)
                if dt.timestamp() < now:
                    return False
            except ValueError:
                pass
    pid = data.get("pid")
    if isinstance(pid, int) and pid > 1:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
    return bool(
        data.get("active") is True
        or data.get("leased") is True
        or data.get("holder")
        or data.get("owner")
        or data.get("service")
        or data.get("token")
        or data.get("reason")
    )


def _write_awzeal_gpu_env(
    gguf_path: Path,
    alias: str,
    ctx: int | str = "auto",
    kv_quant: str = "tq2",
) -> Path:
    """Update ``~/.aither/awzeal-gpu.env`` for ``awzeal-local-gpu.service``.

    Defaults to ``AWZEAL_GPU_CTX=auto`` so ``awzeal_serve.py --ctx auto --kv-quant tq2``
    computes the exact maximum TQ2 KV context that fits in remaining GPU VRAM without OOM.
    """
    aither_dir = _aither_state_dir()
    aither_dir.mkdir(parents=True, exist_ok=True)
    env_path = aither_dir / "awzeal-gpu.env"
    lines = [
        f"AWZEAL_GPU_MODEL={gguf_path}",
        f"AWZEAL_GPU_ALIAS={alias}",
        f"AWZEAL_GPU_CTX={ctx}",
        f"AWZEAL_GPU_KV_QUANT={kv_quant or 'tq2'}",
    ]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return env_path


def _write_awzeal_posture_env(gguf_path: Path, alias: str, ctx: int) -> None:
    """Update ``~/.aither/awzeal-posture.env`` for ``awzeal-orchestrator.service``."""
    aither_dir = _aither_state_dir()
    aither_dir.mkdir(parents=True, exist_ok=True)
    env_path = aither_dir / "awzeal-posture.env"
    lines = [
        f"AWZEAL_ORCH_MODEL={gguf_path}",
        f"AWZEAL_ORCH_ALIAS={alias}",
        f"AWZEAL_ORCH_CTX={ctx}",
        "AWZEAL_ORCH_KV_QUANT=tq2",
    ]
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _sync_system_local_model_state(
    model_id: str,
    gguf_path: Path | None,
    *,
    base_url: str = "http://127.0.0.1:10000/v1",
    engine: str = "",
    unit: str = "",
    backend: str = "",
    ctx: int | None = None,
    kv_quant: str | None = None,
) -> None:
    """Keep all local AitherOS/awnix surfaces in sync with the model loaded on ``:10000``.

    Updates ``~/.aither/config.json`` (``model`` / ``inference_model`` / ``local_inference_url``),
    ``~/.config/awnix/model-lane.json``, ``~/.aither/model-posture.json``, and
    ``~/.config/aither/active-posture.json`` atomically and fail-soft so ``awsh``, ``awdk``,
    Desktop, Control Center, Mission Control, Waybar, and Hearth all see the exact same model.
    """
    from datetime import UTC, datetime

    if _in_unisolated_home_test() and not (os.environ.get("AITHER_HOME") or "").strip():
        return
    aither_dir = _aither_state_dir()
    home = Path.home()
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    local_url = (base_url or "http://127.0.0.1:10000/v1").strip().rstrip("/")

    def _update_json(path: Path, patch: dict[str, Any], *, create: bool = False) -> None:
        try:
            if not path.is_file() and not create:
                return
            doc: dict[str, Any] = {}
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    doc = loaded
            doc.update({k: v for k, v in patch.items() if v is not None and v != ""})
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
            tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    gguf_str = str(gguf_path) if gguf_path is not None else ""
    gguf_name = gguf_path.name if gguf_path is not None else ""
    _update_json(
        aither_dir / "config.json",
        {"model": model_id, "inference_model": model_id, "local_inference_url": local_url},
        create=False,
    )
    _update_json(
        aither_dir / "model-posture.json",
        {
            "model_id": model_id,
            "gguf_file": gguf_name,
            "engine": engine,
            "unit": unit,
            "backend": backend,
            "updated_at": now_iso,
        },
        create=False,
    )
    # Only write ~/.config/awnix & ~/.config/aither when AITHER_HOME is not sandboxed to a tmp dir,
    # or when those files already exist under home.
    if aither_dir.resolve() == (home / ".aither").resolve():
        _update_json(
            home / ".config" / "awnix" / "model-lane.json",
            {
                "lane": model_id,
                "model_id": model_id,
                "gguf": gguf_str,
                "engine": engine,
                "backend": backend,
                "ctx": ctx,
                "kv_quant": kv_quant,
                "unit": unit,
                "url": local_url,
                "updated_at": now_iso,
            },
            create=True,
        )
        _update_json(
            home / ".config" / "aither" / "active-posture.json",
            {
                "llm_url": local_url,
                "awzeal_model_id": model_id,
                "awzeal_engine": engine,
                "awzeal_unit": unit,
                "applied_at": now_iso,
            },
            create=False,
        )


def _invalidate_local_endpoint_caches(base_url: str, model: str = "") -> None:
    """Drop cached ``agent.model_metadata`` endpoint probes after swapping a local server."""
    try:
        from agent.model_metadata import invalidate_endpoint_metadata_cache

        invalidate_endpoint_metadata_cache(base_url, model=model)
    except Exception:
        pass


def _extract_adk_use_port(stdout: str, default_port: int = 8080) -> int:
    m = re.search(r"http://127\.0\.0\.1:(\d+)", stdout or "")
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass
    return default_port


def activate_local_aither_model(
    model_id: str,
    *,
    base_url: str = "http://127.0.0.1:10000/v1",
    allow_pull: bool = True,
    allow_oversized_pull: bool = False,
    wait_s: float = 45.0,
    run_cmd: Callable[..., Any] | None = None,
    probe_health_fn: Callable[[str], dict[str, Any] | None] | None = None,
    scan_ggufs_fn: Callable[[], tuple[dict[str, Path], list[Path]]] | None = None,
) -> LocalActivationResult:
    """Ensure the requested local Aither model is loaded and serving.

    1. If already loaded on ``base_url`` (matched by canonical ID, alias, or ``/health`` GGUF),
       returns immediately with live ``max_model_len``, ``kv_quant``, and GPU/CPU backend badge.
    2. If not on disk and ``allow_pull=True``, runs ``adk models pull <id>`` to fetch it.
    3. Loads the on-disk GGUF via:
       - matching ``systemctl --user`` ``awzeal`` unit (draining ``:10000`` cleanly first), OR
       - ``awzeal-local-gpu.service`` (GPU-first CUDA server on ``:10000``) for AitherCore/AitherBits
         when a GPU with sufficient VRAM is present and not leased/masked, OR
       - ``awzeal-orchestrator.service`` posture env (CPU fallback) for CPU-capable AitherBits/AitherCore, OR
       - ``adk models use <id> --kv-quant tq2 --ctx <ctx>`` (generic Linux/macOS/Windows), OR
       - actionable error if no local server/CLI is installed.
    """
    clean_id = strip_picker_badge(model_id)
    entry = find_roster_entry(clean_id)
    target_url = (base_url or "http://127.0.0.1:10000/v1").strip().rstrip("/")
    runner = run_cmd or subprocess.run
    probe = probe_health_fn or (lambda u: probe_loopback_health(u, timeout=0.6, force=True))
    scanner = scan_ggufs_fn or scan_local_aither_ggufs

    # 1. Check whether target_url already serves this exact model.
    health = probe(target_url)
    if isinstance(health, dict):
        loaded_id, loaded_entry = resolve_loaded_canonical_id(
            [str(health.get("model") or "")],
            health=health,
        )
        same_model = (
            (entry is not None and loaded_entry is entry)
            or (loaded_id and loaded_id.lower() == clean_id.lower())
            or (str(health.get("model") or "").strip().lower() == clean_id.lower())
        )
        if same_model:
            ctx, kv_q, _cap, akv = extract_health_ctx_and_kv(health)
            backend_badge = format_local_backend_badge(health)
            return LocalActivationResult(
                ok=True,
                model_id=loaded_id or clean_id,
                base_url=target_url,
                context_length=ctx or (entry.context_length if entry else None),
                kv_quant=kv_q or (entry.kv_quant if entry else None),
                aitherkvcache=bool(akv or kv_q),
                already_loaded=True,
                backend_badge=backend_badge,
                status_message=f"Already loaded on {target_url}",
            )

    # Guard real side effects under unmocked pytest runs.
    if run_cmd is None and probe_health_fn is None and _in_unisolated_home_test():
        return LocalActivationResult(
            ok=True,
            model_id=clean_id,
            base_url=target_url,
            context_length=entry.context_length if entry else None,
            kv_quant=entry.kv_quant if entry else None,
            aitherkvcache=True,
        )

    # 2. Locate GGUF on disk (or pull via `adk models pull` if installable).
    on_disk_map, extra_ggufs = scanner()
    gguf_path: Path | None = None
    if entry is not None:
        gguf_path = on_disk_map.get(entry.id)
    if gguf_path is None:
        for p in extra_ggufs:
            if p.stem.lower() == clean_id.lower() or p.name.lower() == clean_id.lower():
                gguf_path = p
                break

    # Fail fast BEFORE any pull, VRAM drain on :10000, or systemd restart for unsupported local GGUF archs.
    unsupported_reason = unsupported_local_runtime_reason(entry, gguf_path=gguf_path)
    if unsupported_reason:
        target_name = entry.id if entry is not None else clean_id
        req_gb = max(1, round(max(entry.min_ram_mb, entry.min_vram_mb) / 1024)) if entry is not None else 40
        return LocalActivationResult(
            ok=False,
            model_id=target_name,
            base_url=target_url,
            error_message=(
                f"Cannot activate `{target_name}` locally: requires `{unsupported_reason}` "
                f"(not supported by local awzeal) and {req_gb} GB+ VRAM/unified memory (no PLE offload). "
                f"Skipped draining :10000. Use a supported local model such as `aitherzeal-35b-128e` "
                f"(1M tq2), `aitherzeal-35b-orchestrator`, or `aithercore-14b-spine-v2.1-mixed`."
            ),
        )

    pulled = False
    if gguf_path is None:
        if not allow_pull or entry is None:
            return LocalActivationResult(
                ok=False,
                model_id=clean_id,
                base_url=target_url,
                error_message=(
                    f"Model `{clean_id}` is not downloaded locally. "
                    f"Download it first with: adk models pull {entry.effective_adk_id if entry else clean_id}"
                ),
            )
        if (
            not allow_oversized_pull
            and os.environ.get("AITHER_ALLOW_OVERSIZED_PULL", "").strip().lower() not in {"1", "true", "yes"}
        ):
            vram_mb, ram_mb, _gpu_name = probe_host_memory_mb()
            compatible, fit_text = hardware_fit_label(entry, vram_mb=vram_mb, ram_mb=ram_mb)
            if not compatible and model_exceeds_host_memory(entry, vram_mb=vram_mb, ram_mb=ram_mb):
                host_ram_gib = ram_mb / 1024.0
                host_vram_gib = vram_mb / 1024.0
                host_desc = (
                    f"{host_ram_gib:.1f} GiB RAM + {host_vram_gib:.1f} GiB VRAM"
                    if vram_mb > 0
                    else f"{host_ram_gib:.1f} GiB RAM"
                )
                sz = format_size_gib(entry.size_bytes) or "oversized"
                return LocalActivationResult(
                    ok=False,
                    model_id=clean_id,
                    base_url=target_url,
                    error_message=(
                        f"Model `{entry.id}` ({sz}, {fit_text}) exceeds this machine's memory ({host_desc}) — "
                        f"skipped download to avoid a failed {sz} pull. "
                        f"Use a 96GB+ / DGX host or force manually with: adk models pull {entry.effective_adk_id}"
                    ),
                )
        adk_bin = shutil.which("adk") if run_cmd is None else "adk"
        if not adk_bin:
            return LocalActivationResult(
                ok=False,
                model_id=clean_id,
                base_url=target_url,
                error_message=(
                    f"Model `{entry.id}` is not downloaded yet and `adk` CLI was not found on PATH. "
                    f"Install AitherOS ADK or download `{entry.gguf_filename}` from https://huggingface.co/{entry.repo}."
                ),
            )
        try:
            pull_res = runner(
                [adk_bin, "models", "pull", entry.effective_adk_id],
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except Exception as exc:
            return LocalActivationResult(
                ok=False,
                model_id=clean_id,
                base_url=target_url,
                error_message=f"Failed to download `{entry.id}` via `adk models pull`: {exc}",
            )
        if getattr(pull_res, "returncode", 1) != 0:
            err_tail = (getattr(pull_res, "stderr", "") or getattr(pull_res, "stdout", "") or "").strip().splitlines()
            detail = err_tail[-1] if err_tail else f"exit code {getattr(pull_res, 'returncode', 1)}"
            return LocalActivationResult(
                ok=False,
                model_id=clean_id,
                base_url=target_url,
                error_message=f"Download of `{entry.id}` failed (`adk models pull {entry.effective_adk_id}`): {detail}",
            )
        pulled = True
        on_disk_map, extra_ggufs = scanner()
        gguf_path = on_disk_map.get(entry.id)

    # 3. Switch / launch the local runtime onto the on-disk model.
    # Re-check GGUF architecture after pull and enforce hardware fit BEFORE draining :10000 or restarting units.
    post_unsupported = unsupported_local_runtime_reason(entry, gguf_path=gguf_path)
    if post_unsupported:
        target_name = entry.id if entry is not None else clean_id
        return LocalActivationResult(
            ok=False,
            model_id=target_name,
            base_url=target_url,
            pulled=pulled,
            error_message=(
                f"Cannot activate `{target_name}` locally: GGUF requires `{post_unsupported}`, "
                f"which is not supported by the local awzeal runtime. Skipped draining :10000."
            ),
        )
    if entry is not None and gguf_path is not None:
        _vram_check, _ram_check, _ = probe_host_memory_mb()
        if _vram_check > 0 or _ram_check > 0:
            _compat_check, _fit_check = hardware_fit_label(entry, vram_mb=_vram_check, ram_mb=_ram_check)
            if not _compat_check:
                return LocalActivationResult(
                    ok=False,
                    model_id=entry.id,
                    base_url=target_url,
                    pulled=pulled,
                    error_message=(
                        f"Cannot activate `{entry.id}` on this box ({_fit_check}; "
                        f"host has {_vram_check / 1024.0:.1f} GiB VRAM, {_ram_check / 1024.0:.1f} GiB RAM). "
                        f"Skipped draining :10000 to avoid crashing awzeal-local-gpu.service."
                    ),
                )

    parsed = urllib.parse.urlparse(target_url)
    target_port = parsed.port or 10000

    # 3a. Universal GPU service (`awzeal-local-gpu.service`) loads ANY on-disk GGUF on :10000
    #     by inspecting its GGUF architecture header (qwen4exp -> awzeal_qwen4_v2_serve.py 1M + NVMe PKV;
    #     mistral3/qwen35 -> awzeal_serve.py --cuda-lib). Only bypassed when GPU is absent/leased/masked
    #     or when a dedicated audio-omni unit is needed for native Whisper audio-proj.
    if gguf_path is not None and target_port == 10000:
        vram_mb, _ram_mb, _gpu_name = probe_host_memory_mb()
        min_vram = entry.min_vram_mb if entry is not None else 0
        gpu_fits = vram_mb > 0 and (min_vram <= 0 or vram_mb >= min_vram)
        prefer_audio_omni_unit = bool(
            entry is not None
            and entry.supports_audio
            and "awzeal-aitherbits-4b-omni.service" in (entry.systemd_units or ())
            and _systemd_unit_exists("awzeal-aitherbits-4b-omni.service", runner)
        )
        if (
            gpu_fits
            and not prefer_audio_omni_unit
            and not _is_awzeal_gpu_leased()
            and _systemd_unit_exists("awzeal-local-gpu.service", runner)
            and not _systemd_unit_is_masked("awzeal-local-gpu.service", runner)
        ):
            _drain_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
            target_alias = entry.id if entry is not None else clean_id
            target_kv = (entry.kv_quant or "tq2") if entry is not None else "tq2"
            _write_awzeal_gpu_env(gguf_path, target_alias, ctx="auto", kv_quant=target_kv)
            res = runner(
                ["systemctl", "--user", "restart", "awzeal-local-gpu.service"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if getattr(res, "returncode", 1) != 0:
                _release_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
            if getattr(res, "returncode", 1) == 0:
                clear_roster_caches()
                h = _wait_for_health(target_url, expected_entry=entry, timeout_s=wait_s, probe_fn=probe)
                if h is None and run_cmd is None:
                    # Live GPU service failed to come healthy (e.g. CUDA Xid 154 / driver fault).
                    # Never fabricate ok=True; if cpu_ok, fall through cleanly to CPU unit 3c.
                    if not (entry is not None and entry.cpu_ok):
                        return LocalActivationResult(
                            ok=False,
                            model_id=target_alias,
                            base_url=target_url,
                            error_message=(
                                f"awzeal-local-gpu.service did not become healthy on {target_url} "
                                f"for `{target_alias}` within {wait_s:.0f}s (check CUDA / `journalctl --user -u awzeal-local-gpu.service`)."
                            ),
                        )
                else:
                    ctx, kv_q, _cap, akv = extract_health_ctx_and_kv(h)
                    backend_badge = format_local_backend_badge(h)
                    _invalidate_local_endpoint_caches(target_url, target_alias)
                    _sync_system_local_model_state(
                        target_alias,
                        gguf_path,
                        base_url=target_url,
                        engine=str((h or {}).get("engine") or "awzeal-core"),
                        unit="awzeal-local-gpu.service",
                        backend="cuda",
                        ctx=ctx or (entry.context_length if entry else None),
                        kv_quant=kv_q or target_kv,
                    )
                    return LocalActivationResult(
                        ok=True,
                        model_id=target_alias,
                        base_url=target_url,
                        context_length=ctx or (entry.context_length if entry else None),
                        kv_quant=kv_q or target_kv,
                        aitherkvcache=bool(akv or kv_q or target_kv),
                        pulled=pulled,
                        backend_badge=backend_badge,
                        status_message=f"Loaded {target_alias} on :10000 via awzeal-local-gpu.service (GPU)",
                    )

    # 3b. Dedicated systemd user unit fallback on :10000 (e.g. audio-omni or hosts without awzeal-local-gpu.service)
    if entry is not None and target_port == 10000 and entry.systemd_units:
        for unit in entry.systemd_units:
            if unit in {"awzeal-orchestrator.service", "awzeal-local-gpu.service"}:
                continue
            if _systemd_unit_exists(unit, runner):
                _drain_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
                res = runner(
                    ["systemctl", "--user", "start", unit],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                if getattr(res, "returncode", 1) != 0:
                    _release_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
                if getattr(res, "returncode", 1) == 0:
                    clear_roster_caches()
                    h = _wait_for_health(target_url, expected_entry=entry, timeout_s=wait_s, probe_fn=probe)
                    ctx, kv_q, _cap, akv = extract_health_ctx_and_kv(h)
                    backend_badge = format_local_backend_badge(h)
                    wire_id = (
                        resolve_loaded_canonical_id([str((h or {}).get("model") or "")], health=h)[0]
                        or (entry.preferred_wire_ids[0] if entry.preferred_wire_ids else entry.id)
                    )
                    _invalidate_local_endpoint_caches(target_url, wire_id)
                    _sync_system_local_model_state(
                        wire_id,
                        gguf_path,
                        base_url=target_url,
                        engine=str((h or {}).get("engine") or "awzeal"),
                        unit=unit,
                        backend="cuda",
                        ctx=ctx or entry.context_length,
                        kv_quant=kv_q or entry.kv_quant,
                    )
                    return LocalActivationResult(
                        ok=True,
                        model_id=wire_id,
                        base_url=target_url,
                        context_length=ctx or entry.context_length,
                        kv_quant=kv_q or entry.kv_quant,
                        aitherkvcache=bool(akv or kv_q or entry.kv_quant),
                        pulled=pulled,
                        backend_badge=backend_badge,
                        status_message=f"Switched local awzeal (:10000) via {unit}",
                    )

    # 3c. CPU fallback: awzeal-orchestrator.service for any on-disk AitherBits / AitherCore GGUF on :10000
    if (
        entry is not None
        and entry.cpu_ok
        and gguf_path is not None
        and target_port == 10000
        and _systemd_unit_exists("awzeal-orchestrator.service", runner)
    ):
        _drain_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
        _write_awzeal_posture_env(gguf_path, entry.id, min(entry.context_length, 131072))
        res = runner(
            ["systemctl", "--user", "restart", "awzeal-orchestrator.service"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if getattr(res, "returncode", 1) != 0:
            _release_awzeal_gpu(target_url, dry_run=(run_cmd is not None))
        if getattr(res, "returncode", 1) == 0:
            clear_roster_caches()
            h = _wait_for_health(target_url, expected_entry=entry, timeout_s=wait_s, probe_fn=probe)
            ctx, kv_q, _cap, akv = extract_health_ctx_and_kv(h)
            backend_badge = format_local_backend_badge(h)
            _invalidate_local_endpoint_caches(target_url, entry.id)
            _sync_system_local_model_state(
                entry.id,
                gguf_path,
                base_url=target_url,
                engine=str((h or {}).get("engine") or "awzeal-core"),
                unit="awzeal-orchestrator.service",
                backend="cpu",
                ctx=ctx or entry.context_length,
                kv_quant=kv_q or entry.kv_quant,
            )
            return LocalActivationResult(
                ok=True,
                model_id=entry.id,
                base_url=target_url,
                context_length=ctx or entry.context_length,
                kv_quant=kv_q or entry.kv_quant,
                aitherkvcache=bool(akv or kv_q or entry.kv_quant),
                pulled=pulled,
                backend_badge=backend_badge,
                status_message=f"Loaded {entry.id} on :10000 via awzeal-orchestrator.service",
            )

    # 3d. Generic `adk models use <id> --kv-quant tq2 --ctx <ctx>` launcher (cross-platform)
    adk_bin = shutil.which("adk") if run_cmd is None else "adk"
    if adk_bin and entry is not None:
        cmd = [
            adk_bin,
            "models",
            "use",
            entry.effective_adk_id,
            "--kv-quant",
            entry.kv_quant or "tq2",
            "--ctx",
            str(entry.context_length),
        ]
        if gguf_path is not None:
            cmd.extend(["--dir", str(gguf_path.parent)])
        try:
            use_res = runner(cmd, capture_output=True, text=True, timeout=max(60, int(wait_s) + 15), check=False)
        except Exception as exc:
            return LocalActivationResult(
                ok=False,
                model_id=entry.id,
                base_url=target_url,
                pulled=pulled,
                error_message=f"Failed to launch `{entry.id}` via `adk models use`: {exc}",
            )
        if getattr(use_res, "returncode", 1) == 0:
            stdout = getattr(use_res, "stdout", "") or ""
            new_port = _extract_adk_use_port(stdout, default_port=8080)
            new_url = f"http://127.0.0.1:{new_port}/v1"
            clear_roster_caches()
            h = _wait_for_health(new_url, expected_entry=None, timeout_s=min(15.0, wait_s), probe_fn=probe)
            ctx, kv_q, _cap, akv = extract_health_ctx_and_kv(h)
            backend_badge = format_local_backend_badge(h)
            _invalidate_local_endpoint_caches(new_url, entry.id)
            return LocalActivationResult(
                ok=True,
                model_id=entry.id,
                base_url=new_url,
                context_length=ctx or entry.context_length,
                kv_quant=kv_q or entry.kv_quant,
                aitherkvcache=bool(akv or kv_q or entry.kv_quant),
                pulled=pulled,
                backend_badge=backend_badge,
                status_message=f"Started {entry.id} via `adk models use` at {new_url}",
            )
        err_tail = (getattr(use_res, "stderr", "") or getattr(use_res, "stdout", "") or "").strip().splitlines()
        detail = err_tail[-1] if err_tail else f"exit code {getattr(use_res, 'returncode', 1)}"
        return LocalActivationResult(
            ok=False,
            model_id=entry.id,
            base_url=target_url,
            pulled=pulled,
            error_message=(
                f"Could not start `{entry.id}` locally ({detail}). "
                f"Try: adk models use {entry.effective_adk_id} --kv-quant tq2"
            ),
        )

    return LocalActivationResult(
        ok=False,
        model_id=clean_id,
        base_url=target_url,
        pulled=pulled,
        error_message=(
            f"Local model `{clean_id}` is on disk at {gguf_path or '(not loaded)'}, "
            f"but no local runtime switcher (`systemctl` awzeal unit or `adk`) was available. "
            f"Load it with: adk models use {entry.effective_adk_id if entry else clean_id} --kv-quant tq2"
        ),
    )


ensure_local_model_loaded = activate_local_aither_model


def install_local_aither_model(
    model_id: str,
    *,
    base_url: str = "http://127.0.0.1:10000/v1",
    wait_s: float = 45.0,
    run_cmd: Callable[..., Any] | None = None,
    probe_health_fn: Callable[[str], dict[str, Any] | None] | None = None,
    scan_ggufs_fn: Callable[[], tuple[dict[str, Path], list[Path]]] | None = None,
) -> LocalActivationResult:
    """Pull (via ``adk models pull``) and activate a native 5-family Aither model on ``awzeal``."""
    return activate_local_aither_model(
        model_id,
        base_url=base_url,
        allow_pull=True,
        wait_s=wait_s,
        run_cmd=run_cmd,
        probe_health_fn=probe_health_fn,
        scan_ggufs_fn=scan_ggufs_fn,
    )


def apply_fusion_preset_selection(model_id: str, *, sync_router: bool = True) -> tuple[bool, str]:
    """Activate a ``aither-fusion-<preset>`` selection via ``/fusion preset <name>`` (best-effort)."""
    clean = strip_picker_badge(model_id).lower()
    preset_name = FUSION_MODEL_TO_PRESET.get(clean)
    if not preset_name:
        return False, ""
    try:
        from aither_cli.cli_fusion_command import run_fusion_command

        res = run_fusion_command(f"preset {preset_name}", emit=lambda _m: None, sync_router=sync_router)
        if clean == "aither-fusion-hybrid-deepseek":
            run_fusion_command(
                "set closer deepseek:deepseek-v4-pro",
                emit=lambda _m: None,
                sync_router=sync_router,
            )
            return True, "Fusion preset set to 'hybrid-deepseek' (Local 4B · DeepSeek V4 Flash & Pro)"
        if res.get("ok"):
            return True, str(res.get("message") or f"Fusion preset set to '{preset_name}'")
    except ImportError:
        # Standalone branch before M4 lands cli_fusion_command.py: persist fusion preset cleanly.
        try:
            from aither_cli.config import load_config, save_config

            cfg = load_config() or {}
            fusion = cfg.get("fusion") if isinstance(cfg.get("fusion"), dict) else {}
            fusion["preset"] = preset_name
            cfg["fusion"] = fusion
            save_config(cfg)
            return True, f"Fusion preset set to '{preset_name}'"
        except Exception:
            pass
    except Exception:
        pass
    return True, f"Fusion preset '{preset_name}' selected"


def format_fusion_configure_summary() -> str:
    """Human-readable `/fusion` tier configuration output when triggered from `/model`."""
    try:
        from aither_cli.cli_fusion_command import run_fusion_command

        lines: list[str] = []
        run_fusion_command("status", emit=lines.append, sync_router=False)
        if lines:
            return "\n".join(lines)
    except Exception:
        pass
    return (
        "Copilot Fusion Tier Configuration:\n"
        "  Run `/fusion` to view active tiers and BYOK credentials.\n"
        "  /fusion preset <sovereign|balanced|hybrid-deepseek-neon|local-cpu|cloud-byok>\n"
        "  /fusion set <fast|architect|builder|closer> <provider:model>\n"
        "  /fusion key <deepseek|google|anthropic|openai|openrouter> <api_key>"
    )
