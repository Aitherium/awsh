"""Regression tests for Fusion defaults and local reasoning auto-tune.

Ensures `sovereign` and `balanced` Fusion presets target `local:aitherzeal-35b`
rather than the offline/16K compact `aitherbits-4b-v3-omni` tier (which caused
:8150 to CTX_FIT-truncate 14K prompts down to 240 tokens and fail with 503s),
and that switching to `aither-fusion-standard` on `aither-router` auto-tunes
high/ultra reasoning effort down to `low`.
"""

from __future__ import annotations

from aither_cli.cli_fusion_command import FUSION_PRESETS, _build_router_policy_payload
from aither_cli.model_switch import (
    is_local_reasoning_autotune_target,
    resolve_local_auto_tuned_reasoning,
)


def test_sovereign_and_balanced_presets_do_not_poison_router_with_4b():
    for preset_name in ("sovereign", "balanced"):
        tiers = FUSION_PRESETS[preset_name]
        assert tiers["fast"] == "local:aitherzeal-35b", (
            f"{preset_name}.fast must default to local:aitherzeal-35b, got {tiers['fast']!r}"
        )
        payload = _build_router_policy_payload({"preset": preset_name, "tiers": tiers})
        assert payload["tier0_fast_model"] == "aitherzeal-35b"
        assert payload["tier0_fast_provider"] == "local"


def test_fast_and_local_cpu_presets_remain_explicit_4b_opt_in():
    for preset_name in ("fast", "local-cpu"):
        assert FUSION_PRESETS[preset_name]["fast"] == "local:aitherbits-4b-v3-omni"


def test_aither_fusion_standard_on_aither_router_autotunes_ultra_to_low():
    assert is_local_reasoning_autotune_target(
        "aither-fusion-standard",
        base_url="https://127.0.0.1:8150/v1",
        provider="aither-router",
    )
    assert is_local_reasoning_autotune_target(
        "aither-fusion-standard",
        base_url="",
        provider="aither-router",
    )
    assert (
        resolve_local_auto_tuned_reasoning(
            model="aither-fusion-standard",
            base_url="https://127.0.0.1:8150/v1",
            provider="aither-router",
            explicit_reasoning="",
            current_reasoning_config={"effort": "ultra"},
            post_switch_reasoning_config={"effort": "ultra"},
        )
        == "low"
    )
