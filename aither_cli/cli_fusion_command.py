"""Interactive ``/fusion`` slash command for Copilot Fusion presets, tiers, and BYOK credentials."""

from __future__ import annotations

import json
import os
import shlex
import urllib.request
from pathlib import Path
from typing import Any, Callable

FUSION_TIERS: tuple[str, ...] = ("fast", "architect", "builder", "closer")

FUSION_PRESETS: dict[str, dict[str, str]] = {
    "sovereign": {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "local:aitherzeal-35b-v2",
        "builder": "local:aitherzeal-35b-v2",
        "closer": "local:aitherzeal-35b-v2",
    },
    "balanced": {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "deepseek:deepseek-flash",
        "builder": "deepseek:deepseek-flash",
        "closer": "google-ai-ultra:gemini-4-neon",
    },
    "max": {
        "fast": "deepseek:deepseek-flash",
        "architect": "google-ai-ultra:gemini-4-neon",
        "builder": "anthropic:claude-opus-5-5",
        "closer": "google-ai-ultra:gemini-4-hydrogen",
    },
    "fast": {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "local:aitherbits-4b-v3-omni",
        "builder": "local:aitherbits-4b-v3-omni",
        "closer": "local:aitherbits-4b-v3-omni",
    },
    "local-cpu": {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "local:aitherbits-4b-v3-omni",
        "builder": "local:aitherbits-4b-v3-omni",
        "closer": "local:aitherbits-4b-v3-omni",
    },
    "hybrid-deepseek-neon": {
        "fast": "local:aitherbits-4b-v3-omni",
        "architect": "deepseek:deepseek-flash",
        "builder": "deepseek:deepseek-flash",
        "closer": "google-ai-ultra:gemini-4-neon",
    },
    "cloud-byok": {
        "fast": "deepseek:deepseek-flash",
        "architect": "deepseek:deepseek-v4-pro",
        "builder": "deepseek:deepseek-flash",
        "closer": "google:gemini-4-neon",
    },
    "byok-starter": {
        "fast": "deepseek:deepseek-flash",
        "architect": "anthropic:claude-opus-5-5",
        "builder": "openai:gpt-6.2-sol",
        "closer": "google:gemini-4-neon",
    },
}

_PROVIDER_KEY_ENV_MAP: dict[str, tuple[str, str]] = {
    "deepseek": ("DEEPSEEK_API_KEY", "deepseek"),
    "google": ("GEMINI_API_KEY", "google"),
    "gemini": ("GEMINI_API_KEY", "google"),
    "anthropic": ("ANTHROPIC_API_KEY", "anthropic"),
    "claude": ("ANTHROPIC_API_KEY", "anthropic"),
    "openai": ("OPENAI_API_KEY", "openai"),
    "openai-api": ("OPENAI_API_KEY", "openai"),
    "openrouter": ("OPENROUTER_API_KEY", "openrouter"),
    "aither": ("AITHER_AUTH_TOKEN", "aither"),
    "aitherium": ("AITHER_AUTH_TOKEN", "aither"),
}


_ROUTER_PROVIDER_ALIASES: dict[str, str] = {
    "local": "local",
    "awzeal": "local",
    "awzeal-d": "local",
    "awnode": "local",
    "ollama": "local",
    "llamacpp": "local",
    "llama.cpp": "local",
    "deepseek": "deepseek_direct",
    "deepseek_direct": "deepseek_direct",
    "deepseek-direct": "deepseek_direct",
    "google": "google_direct",
    "gemini": "google_direct",
    "google_direct": "google_direct",
    "google-direct": "google_direct",
    "google-ai-ultra": "google_ai_plan",
    "google_ai_ultra": "google_ai_plan",
    "google-antigravity": "google_ai_plan",
    "google_ai_plan": "google_ai_plan",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "openai": "openai",
    "openai-api": "openai",
    "codex": "openai",
    "openai-codex": "openai",
    "openrouter": "openrouter",
    "aither": "hosted_credits",
    "aitherium": "hosted_credits",
    "hosted": "hosted_credits",
    "hosted_credits": "hosted_credits",
    "none": "none",
}


def _normalize_fusion_config(config: dict[str, Any]) -> dict[str, Any]:
    raw = config.get("fusion") if isinstance(config.get("fusion"), dict) else {}
    preset = str(raw.get("preset") or "balanced").strip().lower()
    if preset not in FUSION_PRESETS:
        preset = "balanced"
    defaults = dict(FUSION_PRESETS[preset])
    raw_tiers = raw.get("tiers") if isinstance(raw.get("tiers"), dict) else {}
    tiers = {
        tier: str(raw_tiers.get(tier) or defaults[tier]).strip()
        for tier in FUSION_TIERS
    }
    return {"preset": preset, "tiers": tiers}


def _split_tier_binding(binding: str) -> tuple[str, str]:
    raw = str(binding or "").strip()
    if ":" not in raw:
        return "", raw
    prov, model = raw.split(":", 1)
    prov_clean = prov.strip().lower()
    return _ROUTER_PROVIDER_ALIASES.get(prov_clean, prov_clean), model.strip()


def _build_router_policy_payload(fusion_cfg: dict[str, Any]) -> dict[str, Any]:
    tiers = fusion_cfg.get("tiers") if isinstance(fusion_cfg.get("tiers"), dict) else {}
    fast_prov, fast_model = _split_tier_binding(tiers.get("fast", ""))
    arch_prov, arch_model = _split_tier_binding(tiers.get("architect", ""))
    build_prov, build_model = _split_tier_binding(tiers.get("builder", ""))
    closer_prov, closer_model = _split_tier_binding(tiers.get("closer", ""))

    resolved_providers = (fast_prov, arch_prov, build_prov, closer_prov)
    allow_cloud_egress = any(p not in ("local", "none", "") for p in resolved_providers)
    require_local_gpu = any(p == "local" for p in resolved_providers) and fusion_cfg["preset"] not in ("byok-starter", "cloud-byok")

    payload: dict[str, Any] = {
        "preset": fusion_cfg["preset"],
        "apply_preset_defaults": True,
        "allow_cloud_egress": allow_cloud_egress,
        "require_local_gpu": require_local_gpu,
    }
    if fast_model:
        payload["tier0_fast_model"] = fast_model
    if fast_prov:
        payload["tier0_fast_provider"] = fast_prov
    if arch_model:
        payload["tier0_architect_model"] = arch_model
    if arch_prov:
        payload["tier0_architect_provider"] = arch_prov
    if build_model:
        payload["tier1_builder_model"] = build_model
    if build_prov:
        payload["tier1_builder_provider"] = build_prov
    if closer_model:
        payload["tier2_closer_model"] = closer_model
    if closer_prov:
        payload["tier2_provider"] = closer_prov
    return payload


def _fusion_router_policy_urls() -> tuple[str, ...]:
    urls: list[str] = []
    for env_var in ("AWROUTER_URL", "AITHER_ROUTER_URL"):
        raw = (os.environ.get(env_var) or "").strip().rstrip("/")
        if not raw:
            continue
        raw = raw.removesuffix("/v1")
        policy_url = f"{raw}/v1/fusion/policy"
        if policy_url not in urls:
            urls.append(policy_url)
    if urls:
        return tuple(urls)
    return (
        "https://127.0.0.1:8150/v1/fusion/policy",
        "http://127.0.0.1:8150/v1/fusion/policy",
    )


def _fusion_router_byok_urls() -> tuple[str, ...]:
    urls: list[str] = []
    for env_var in ("AWROUTER_URL", "AITHER_ROUTER_URL"):
        raw = (os.environ.get(env_var) or "").strip().rstrip("/")
        if not raw:
            continue
        raw = raw.removesuffix("/v1")
        byok_url = f"{raw}/v1/fusion/byok"
        if byok_url not in urls:
            urls.append(byok_url)
    if urls:
        return tuple(urls)
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("AITHER_TEST_ISOLATION") == "1":
        return ()
    return (
        "https://127.0.0.1:8150/v1/fusion/byok",
        "http://127.0.0.1:8150/v1/fusion/byok",
    )


def sync_byok_key_to_router(provider_slug: str, api_key: str, *, timeout: float = 0.8) -> bool:
    """Best-effort sync of a BYOK API key to local Aither Router ``:8150/v1/fusion/byok``.

    Never logs or returns the secret value. Skips host loopback probes during isolated
    pytest runs unless ``AWROUTER_URL`` / ``AITHER_ROUTER_URL`` is explicitly configured.
    """
    clean_prov = str(provider_slug or "").strip().lower()
    if clean_prov in ("google", "gemini"):
        router_prov = "gemini"
    elif clean_prov in ("openai-api", "openai"):
        router_prov = "openai"
    elif clean_prov in ("claude", "anthropic"):
        router_prov = "anthropic"
    elif clean_prov in ("deepseek", "openrouter"):
        router_prov = clean_prov
    else:
        return False
    secret_val = str(api_key or "").strip()
    if not secret_val:
        return False
    urls = _fusion_router_byok_urls()
    if not urls:
        return False

    from aither_cli.aither_connect import _discover_aither_bearer_token, _ssl_context_for_url

    tok = _discover_aither_bearer_token()
    body = json.dumps({"provider": router_prov, "api_key": secret_val}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "awsh-fusion/1.0.0",
    }
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    for url in urls:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        ctx = _ssl_context_for_url(url)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                if 200 <= resp.status < 300:
                    return True
        except Exception:
            continue
    return False


def _sync_fusion_policy_to_router(fusion_cfg: dict[str, Any], *, timeout: float = 0.8) -> bool:
    """Best-effort sync of ``fusion:`` policy to local Aither Router ``:8150/v1/fusion/policy``."""
    from aither_cli.aither_connect import _discover_aither_bearer_token, _ssl_context_for_url

    tok = _discover_aither_bearer_token()
    body = json.dumps(_build_router_policy_payload(fusion_cfg)).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "awsh-fusion/1.0.0",
    }
    if tok:
        headers["Authorization"] = f"Bearer {tok}"

    for url in _fusion_router_policy_urls():
        req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
        ctx = _ssl_context_for_url(url)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                if 200 <= resp.status < 300:
                    return True
        except Exception:
            continue
    return False


def _write_dotenv_key(env_path: Path, env_var: str, value: str) -> None:
    from utils.files import atomic_write_text

    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    replaced = False
    new_lines: list[str] = []
    prefix = f"{env_var}="
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(prefix) or stripped.startswith(f"export {prefix}"):
            if not replaced:
                new_lines.append(f"{env_var}={value}")
                replaced = True
            continue
        new_lines.append(line)
    if not replaced:
        new_lines.append(f"{env_var}={value}")
    atomic_write_text(env_path, "\n".join(new_lines) + "\n", mode=0o600)


def _write_provider_keys_json(pk_path: Path, json_slug: str, value: str) -> None:
    from utils.files import atomic_write_text

    pk_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if pk_path.is_file():
        try:
            loaded = json.loads(pk_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    data[json_slug] = value
    atomic_write_text(pk_path, json.dumps(data, indent=2) + "\n", mode=0o600)


def _tier_readiness_tag(binding: str, statuses: dict[str, dict[str, Any]]) -> str:
    """Human readiness indicator for one ``provider:model`` Fusion tier binding."""
    prov, _model = _split_tier_binding(binding)
    if prov in ("local", "none", ""):
        return "✓ local"
    if prov == "deepseek_direct":
        if (statuses.get("deepseek") or {}).get("configured"):
            return "✓ ready"
        return "○ needs DEEPSEEK_API_KEY (/model → DeepSeek)"
    if prov == "openrouter":
        if (statuses.get("openrouter") or {}).get("configured"):
            return "✓ ready"
        return "○ needs OPENROUTER_API_KEY (/model → OpenRouter)"
    if prov == "google_ai_plan":
        if (statuses.get("google-ai-ultra") or {}).get("configured"):
            return "✓ ready"
        return "○ run `aither auth add google-ai-ultra`"
    if prov == "google_direct":
        if (statuses.get("google") or {}).get("configured"):
            return "✓ ready"
        return "○ needs GOOGLE_API_KEY (/model → Gemini API key)"
    if prov == "anthropic":
        if (statuses.get("anthropic") or {}).get("configured"):
            return "✓ ready"
        return "○ needs ANTHROPIC_API_KEY (/model → Anthropic)"
    if prov == "openai":
        if (statuses.get("openai") or {}).get("configured"):
            return "✓ ready"
        return "○ needs OPENAI_API_KEY (/model → OpenAI API)"
    if prov == "hosted_credits":
        if (statuses.get("aither") or {}).get("configured"):
            return "✓ ready"
        return "○ run `aither login`"
    return ""


def _format_fusion_status_lines(fusion_cfg: dict[str, Any], *, config: dict[str, Any]) -> list[str]:
    from aither_cli.aither_connect import get_fusion_provider_status

    model_cfg = config.get("model") if isinstance(config.get("model"), dict) else {}
    cur_provider = str(model_cfg.get("provider") or "unset").strip()
    cur_model = str(model_cfg.get("default") or "unset").strip()
    cur_base = str(model_cfg.get("base_url") or "").strip()
    statuses = get_fusion_provider_status()

    lines = [
        f"Copilot Fusion preset: {fusion_cfg['preset']}",
        f"Active route: provider={cur_provider} model={cur_model}" + (f" base_url={cur_base}" if cur_base else ""),
        "Tiers:",
    ]
    for tier in FUSION_TIERS:
        binding = fusion_cfg["tiers"].get(tier, "")
        tag = _tier_readiness_tag(binding, statuses)
        lines.append(f"  - {tier:<9}: {binding}" + (f"   [{tag}]" if tag else ""))

    lines.append("Configured credentials (masked booleans only):")
    for slug in ("aither", "deepseek", "google-ai-ultra", "google", "anthropic", "openai", "openrouter"):
        st = statuses.get(slug) or {"configured": False, "source": ""}
        flag = "yes" if st["configured"] else "no"
        src = f" ({st['source']})" if st["configured"] and st.get("source") else ""
        lines.append(f"  - {slug:<16}: configured={flag}{src}")
    from aither_cli.mesh_picker_pool import format_live_mesh_pool_lines
    lines.extend(format_live_mesh_pool_lines())
    lines.append(f"Presets: {', '.join(FUSION_PRESETS.keys())}")
    lines.append("Quick API-key setup (masked, zero chat history): open /model → DeepSeek / OpenRouter / Gemini / Anthropic / OpenAI")
    lines.append("Guided terminal wizard: aither fusion setup   |   Example: /fusion set builder deepseek:deepseek-v4.1-flash")
    lines.append("Usage: /fusion [status | setup | preset <name> | set <tier> <provider:model> | key <provider> [<key>|--from-file <path>]]")
    return lines


_SETUP_KEY_PROVIDERS: tuple[tuple[str, str, str], ...] = (
    ("deepseek", "DeepSeek (V4.1 Flash / V4 Pro)", "DEEPSEEK_API_KEY"),
    ("openrouter", "OpenRouter (DeepSeek V4.1 Flash, Claude, Gemini, GPT)", "OPENROUTER_API_KEY"),
    ("google", "Gemini API key (Gemini 4 Neon / Hydrogen)", "GEMINI_API_KEY"),
    ("anthropic", "Anthropic (Claude Opus 5.5 / Sonnet 5.5)", "ANTHROPIC_API_KEY"),
    ("openai", "OpenAI API (GPT-6.2 / GPT-5.4)", "OPENAI_API_KEY"),
)

_SETUP_TIER_CHOICES: dict[str, tuple[tuple[str, str], ...]] = {
    "fast": (
        ("local:aitherbits-4b-v3-omni", "Local AitherBits 4B v3 Omni ($0 · audio+vision)"),
        ("local:aitherzeal-35b-orchestrator", "Local AitherZeal 35B Orchestrator ($0 · GPU)"),
        ("deepseek:deepseek-v4.1-flash", "DeepSeek V4.1 Flash (direct API)"),
        ("openrouter:deepseek/deepseek-v4.1-flash", "DeepSeek V4.1 Flash via OpenRouter"),
    ),
    "architect": (
        ("deepseek:deepseek-v4.1-flash", "DeepSeek V4.1 Flash (direct API)"),
        ("openrouter:deepseek/deepseek-v4.1-flash", "DeepSeek V4.1 Flash via OpenRouter"),
        ("deepseek:deepseek-v4-pro", "DeepSeek V4 Pro (direct API)"),
        ("google-ai-ultra:gemini-4-neon", "Gemini 4 Neon (Google AI Ultra OAuth)"),
        ("local:aitherzeal-35b-orchestrator", "Local AitherZeal 35B Orchestrator ($0 · GPU)"),
        ("local:aitherzeal-35b-v2-128e", "Local AitherZeal 35B 128E ($0 · 1M NVMe KV)"),
    ),
    "builder": (
        ("deepseek:deepseek-v4.1-flash", "DeepSeek V4.1 Flash (direct API)"),
        ("openrouter:deepseek/deepseek-v4.1-flash", "DeepSeek V4.1 Flash via OpenRouter"),
        ("anthropic:claude-opus-5-5", "Claude Opus 5.5 (Anthropic)"),
        ("google-ai-ultra:gemini-4-neon", "Gemini 4 Neon (Google AI Ultra OAuth)"),
        ("local:aitherzeal-35b-orchestrator", "Local AitherZeal 35B Orchestrator ($0 · GPU)"),
    ),
    "closer": (
        ("google-ai-ultra:gemini-4-neon", "Gemini 4 Neon (Google AI Ultra OAuth)"),
        ("google-ai-ultra:gemini-4-hydrogen", "Gemini 4 Hydrogen (Google AI Ultra OAuth)"),
        ("deepseek:deepseek-v4-pro", "DeepSeek V4 Pro (direct API)"),
        ("deepseek:deepseek-v4.1-flash", "DeepSeek V4.1 Flash (direct API)"),
        ("google:gemini-4-neon", "Gemini 4 Neon (Gemini API key)"),
        ("local:aitherzeal-35b-orchestrator", "Local AitherZeal 35B Orchestrator ($0 · GPU)"),
    ),
}


def run_fusion_setup_wizard(
    *,
    emit: Callable[[str], Any] | None = None,
    input_fn: Callable[[str], str] | None = None,
    secret_fn: Callable[[str], str] | None = None,
    sync_router: bool = True,
) -> dict[str, Any]:
    """Interactive terminal wizard for Fusion API keys + preset/tier model bindings."""
    import getpass
    import sys
    from aither_cli.aither_connect import get_fusion_provider_status
    from aither_cli.config import load_config, save_config

    out_fn = emit or print
    if input_fn is None and (not sys.stdin.isatty() or not sys.stdout.isatty()):
        config = load_config() or {}
        fusion_cfg = _normalize_fusion_config(config)
        lines = _format_fusion_status_lines(fusion_cfg, config=config)
        lines.append("Interactive wizard requires a terminal TTY — run `aither fusion setup` in your shell,")
        lines.append("or press `/model` and select DeepSeek / OpenRouter / Gemini / Anthropic / OpenAI to paste keys masked.")
        for line in lines:
            out_fn(f"  {line}")
        return {"ok": True, "action": "setup", "interactive": False, "fusion": fusion_cfg, "lines": lines}

    ask = input_fn or input
    ask_secret = secret_fn or getpass.getpass

    out_fn("\n=== Aither Copilot Fusion Setup (API Keys + Tier Models) ===")
    statuses = get_fusion_provider_status()
    out_fn("\nStep 1/2 — API Keys (masked input; Enter to keep/skip):")
    saved_keys: list[str] = []
    for idx, (slug, label, env_var) in enumerate(_SETUP_KEY_PROVIDERS, 1):
        st = statuses.get(slug) or {}
        mark = f"✓ configured ({st.get('source')})" if st.get("configured") else "○ not set"
        out_fn(f"  [{idx}] {label:<52} [{mark}]")
    if (statuses.get("google-ai-ultra") or {}).get("configured"):
        out_fn("  [✓] Google AI Ultra OAuth already signed in (Gemini 4 Neon / Hydrogen ready)")
    raw_pick = ask("\nEnter provider number(s) to add/update keys (e.g. 1 or 1,2, Enter to skip): ").strip()
    if raw_pick:
        chosen_indices = []
        for part in raw_pick.replace(" ", ",").split(","):
            part = part.strip()
            if part.isdigit():
                i = int(part)
                if 1 <= i <= len(_SETUP_KEY_PROVIDERS) and i not in chosen_indices:
                    chosen_indices.append(i)
        for i in chosen_indices:
            slug, label, env_var = _SETUP_KEY_PROVIDERS[i - 1]
            val = (ask_secret(f"  Paste {env_var} for {label} (hidden, Enter to skip): ") or "").strip()
            if val:
                res = run_fusion_command(f"key {slug} {shlex.quote(val)}", emit=out_fn, sync_router=False)
                if res.get("ok"):
                    saved_keys.append(slug)

    config = load_config() or {}
    fusion_cfg = _normalize_fusion_config(config)
    out_fn("\nStep 2/2 — Fusion Preset & Tier Models:")
    preset_menu: tuple[tuple[str, str, dict[str, str] | None], ...] = (
        (
            "BYOK Starter (Zero-GPU Laptop) — Claude / GPT / Gemini / DeepSeek",
            "byok-starter",
            dict(FUSION_PRESETS["byok-starter"]),
        ),
        (
            "Hybrid Local + DeepSeek V4.1 Flash + Gemini 4 Neon (Recommended)",
            "hybrid-deepseek-neon",
            {
                "fast": "local:aitherbits-4b-v3-omni",
                "architect": "deepseek:deepseek-v4.1-flash",
                "builder": "deepseek:deepseek-v4.1-flash",
                "closer": "google-ai-ultra:gemini-4-neon",
            },
        ),
        (
            "Cloud BYOK — DeepSeek V4.1 Flash + V4 Pro + Gemini 4 Neon",
            "cloud-byok",
            {
                "fast": "deepseek:deepseek-v4.1-flash",
                "architect": "deepseek:deepseek-v4-pro",
                "builder": "deepseek:deepseek-v4.1-flash",
                "closer": "google-ai-ultra:gemini-4-neon"
                if (get_fusion_provider_status().get("google-ai-ultra") or {}).get("configured")
                else "google:gemini-4-neon",
            },
        ),
        ("Sovereign Local $0 — AitherBits 4B + AitherZeal 35B GPU", "sovereign", dict(FUSION_PRESETS["sovereign"])),
        ("Max Frontier — DeepSeek V4.1 Flash + Claude Opus 5.5 + Gemini 4 Hydrogen", "max", {
            "fast": "deepseek:deepseek-v4.1-flash",
            "architect": "google-ai-ultra:gemini-4-neon",
            "builder": "anthropic:claude-opus-5-5",
            "closer": "google-ai-ultra:gemini-4-hydrogen",
        }),
        ("Customize each tier (fast / architect / builder / closer) individually", fusion_cfg["preset"], None),
    )
    for idx, (label, _pname, _tiers) in enumerate(preset_menu, 1):
        out_fn(f"  [{idx}] {label}")
    choice = ask(f"\nChoose preset [1-{len(preset_menu)}] (Enter to keep '{fusion_cfg['preset']}'): ").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(preset_menu):
        _label, pname, ptiers = preset_menu[int(choice) - 1]
        if ptiers is not None:
            fusion_cfg = {"preset": pname, "tiers": dict(ptiers)}
        else:
            for tier in FUSION_TIERS:
                cur_val = fusion_cfg["tiers"].get(tier, "")
                opts = _SETUP_TIER_CHOICES.get(tier, ())
                out_fn(f"\n  Tier '{tier}' (current: {cur_val}):")
                for o_idx, (binding, desc) in enumerate(opts, 1):
                    out_fn(f"    [{o_idx}] {binding:<42} — {desc}")
                t_in = ask(f"  Pick 1-{len(opts)} or type <provider:model> (Enter to keep): ").strip()
                if not t_in:
                    continue
                if t_in.isdigit() and 1 <= int(t_in) <= len(opts):
                    fusion_cfg["tiers"][tier] = opts[int(t_in) - 1][0]
                elif ":" in t_in:
                    fusion_cfg["tiers"][tier] = t_in

    config["fusion"] = fusion_cfg
    save_config(config)
    router_synced = _sync_fusion_policy_to_router(fusion_cfg) if sync_router else False
    out_fn("\n✓ Saved Copilot Fusion configuration" + (" (synced to :8150)" if router_synced else "") + ":")
    for line in _format_fusion_status_lines(fusion_cfg, config=config):
        out_fn(f"  {line}")
    return {
        "ok": True,
        "action": "setup",
        "interactive": True,
        "saved_keys": saved_keys,
        "fusion": fusion_cfg,
        "router_synced": router_synced,
    }


def run_fusion_command(
    arg: str = "",
    *,
    emit: Callable[[str], Any] | None = None,
    sync_router: bool = True,
) -> dict[str, Any]:
    """Execute a ``/fusion`` subcommand and persist changes cleanly."""
    from aither_cli.config import get_aither_home, load_config, save_config

    out_fn = emit or print
    raw = str(arg or "").strip()
    try:
        tokens = shlex.split(raw) if raw else []
    except ValueError:
        tokens = raw.split()

    config = load_config() or {}
    fusion_cfg = _normalize_fusion_config(config)
    sub = tokens[0].lower() if tokens else "status"

    if sub in ("status", "show", "tiers", "keys", ""):
        lines = _format_fusion_status_lines(fusion_cfg, config=config)
        for line in lines:
            out_fn(f"  {line}")
        return {"ok": True, "action": "status", "fusion": fusion_cfg, "lines": lines}

    if sub in ("setup", "configure", "wizard"):
        return run_fusion_setup_wizard(emit=out_fn, sync_router=sync_router)

    if sub in ("help", "-h", "--help"):
        lines = [
            "Copilot Fusion commands:",
            "  /fusion                                    Show active preset, per-tier readiness, and credentials",
            "  /fusion setup                              Launch guided Fusion API-key & tier wizard (TTY)",
            f"  /fusion preset <name>                      Set preset ({', '.join(FUSION_PRESETS)})",
            "  /fusion set <tier> <provider:model>        Bind fast|architect|builder|closer (e.g. deepseek:deepseek-v4.1-flash)",
            "  /fusion key <provider> [<key>|--from-file <path>]  Save BYOK/token (0600); or paste masked in /model",
        ]
        for line in lines:
            out_fn(f"  {line}")
        return {"ok": True, "action": "help", "fusion": fusion_cfg, "lines": lines}

    if sub == "presets":
        lines = ["Available Fusion presets:"]
        for pname, ptiers in FUSION_PRESETS.items():
            mark = "*" if pname == fusion_cfg["preset"] else " "
            lines.append(f" {mark} {pname}: builder={ptiers['builder']} closer={ptiers['closer']}")
        for line in lines:
            out_fn(f"  {line}")
        return {"ok": True, "action": "presets", "fusion": fusion_cfg, "lines": lines}

    if sub == "preset":
        if len(tokens) < 2:
            msg = f"Usage: /fusion preset <{'|'.join(FUSION_PRESETS)}>"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "preset", "error": msg}
        preset_name = tokens[1].strip().lower()
        if preset_name not in FUSION_PRESETS:
            msg = f"Unknown preset '{preset_name}'. Choose one of: {', '.join(FUSION_PRESETS)}"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "preset", "error": msg}
        fusion_cfg = {
            "preset": preset_name,
            "tiers": dict(FUSION_PRESETS[preset_name]),
        }
        config["fusion"] = fusion_cfg
        save_config(config)
        router_synced = _sync_fusion_policy_to_router(fusion_cfg) if sync_router else False
        msg = f"Fusion preset set to '{preset_name}'" + (" (synced to :8150)" if router_synced else "")
        out_fn(f"  {msg}")
        return {"ok": True, "action": "preset", "fusion": fusion_cfg, "router_synced": router_synced, "message": msg}

    if sub == "set":
        if len(tokens) < 3:
            msg = f"Usage: /fusion set <{'|'.join(FUSION_TIERS)}> <provider:model>"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "set", "error": msg}
        tier = tokens[1].strip().lower()
        binding = tokens[2].strip()
        if tier not in FUSION_TIERS:
            msg = f"Unknown tier '{tier}'. Choose one of: {', '.join(FUSION_TIERS)}"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "set", "error": msg}
        if ":" not in binding or not binding.split(":", 1)[0].strip() or not binding.split(":", 1)[1].strip():
            msg = "Binding must be in <provider:model> form (e.g. deepseek:deepseek-v4-flash)"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "set", "error": msg}
        fusion_cfg["tiers"][tier] = binding
        config["fusion"] = fusion_cfg
        save_config(config)
        router_synced = _sync_fusion_policy_to_router(fusion_cfg) if sync_router else False
        msg = f"Fusion tier '{tier}' set to '{binding}'" + (" (synced to :8150)" if router_synced else "")
        out_fn(f"  {msg}")
        return {"ok": True, "action": "set", "fusion": fusion_cfg, "router_synced": router_synced, "message": msg}

    if sub == "key":
        if len(tokens) < 2:
            msg = f"Usage: /fusion key <{'|'.join(sorted(set(_PROVIDER_KEY_ENV_MAP)))}> [<key> | --from-file <path>]"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "key", "error": msg}
        prov = tokens[1].strip().lower()
        if prov not in _PROVIDER_KEY_ENV_MAP:
            msg = f"Unknown Fusion credential provider '{prov}'. Supported: {', '.join(sorted(set(_PROVIDER_KEY_ENV_MAP)))}"
            out_fn(f"  {msg}")
            return {"ok": False, "action": "key", "error": msg}
        env_var, json_slug = _PROVIDER_KEY_ENV_MAP[prov]
        secret_val = ""
        if len(tokens) >= 4 and tokens[2] == "--from-file":
            src_path = Path(tokens[3]).expanduser()
            if not src_path.is_file():
                msg = f"Key file not found: {src_path}"
                out_fn(f"  {msg}")
                return {"ok": False, "action": "key", "error": msg}
            secret_val = src_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        elif len(tokens) >= 3 and tokens[2].startswith("@") and len(tokens[2]) > 1:
            src_path = Path(tokens[2][1:]).expanduser()
            if not src_path.is_file():
                msg = f"Key file not found: {src_path}"
                out_fn(f"  {msg}")
                return {"ok": False, "action": "key", "error": msg}
            secret_val = src_path.read_text(encoding="utf-8-sig", errors="replace").strip()
        elif len(tokens) >= 3:
            secret_val = tokens[2].strip()
        else:
            import getpass
            import sys
            if sys.stdin.isatty() and sys.stdout.isatty():
                secret_val = (getpass.getpass(f"  Paste {env_var} for {json_slug} (hidden): ") or "").strip()
            else:
                msg = (
                    f"To paste {env_var} masked (without chat history), open /model and press Enter on "
                    f"'{json_slug}', or run `aither fusion key {prov}` in a terminal."
                )
                out_fn(f"  {msg}")
                return {"ok": False, "action": "key", "error": msg}
        if not secret_val:
            msg = "API key / token cannot be empty."
            out_fn(f"  {msg}")
            return {"ok": False, "action": "key", "error": msg}
        from aither_cli.aither_connect import _aither_dir

        env_path = Path(get_aither_home()) / ".env"
        pk_path = _aither_dir() / "provider_keys.json"
        _write_dotenv_key(env_path, env_var, secret_val)
        _write_provider_keys_json(pk_path, json_slug, secret_val)
        os.environ[env_var] = secret_val
        router_synced = sync_byok_key_to_router(json_slug, secret_val)
        sync_note = " + synced to :8150" if router_synced else ""
        msg = f"Configured {json_slug} credential ({env_var}; saved with 0600 permissions{sync_note})."
        out_fn(f"  {msg}")
        return {
            "ok": True,
            "action": "key",
            "provider": json_slug,
            "env_var": env_var,
            "router_synced": router_synced,
            "message": msg,
        }

    msg = f"Unknown /fusion subcommand '{sub}'. Run /fusion help for usage."
    out_fn(f"  {msg}")
    return {"ok": False, "action": sub, "error": msg}


class CliFusionCommandMixin:
    """Slash command mixin wiring ``/fusion`` into ``AitherCLI``."""

    def _cmd_fusion(self, cmd_original: str) -> bool:
        from cli import _cprint, _slash_args

        payload = _slash_args(cmd_original)
        result = run_fusion_command(payload, emit=_cprint)
        if result.get("ok") and result.get("action") in ("preset", "set"):
            try:
                from aither_cli.config import load_config
                fresh = load_config() or {}
                if isinstance(getattr(self, "config", None), dict) and isinstance(fresh.get("fusion"), dict):
                    self.config["fusion"] = fresh["fusion"]
            except Exception:
                pass
        return bool(result.get("ok"))
