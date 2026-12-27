"""Small-context floor policy, tool budgeting, and compact prompts for edge/local models.

Standard models (>= 64K context) keep ``MINIMUM_CONTEXT_LENGTH = 64_000`` and
bypass every budgeting helper here with zero byte changes to their system prompt
or tool surface. Local and Aitherium small-context models (AitherBits, AitherCore,
Bonsai, explicit custom loopback endpoints, or explicitly configured
``model.context_length >= 4096``) are accepted down to 4,096 tokens and use
deterministic tool/prompt budgeting so Turn 1 fits inside 4K / 8K / 16K windows
while keeping prompt caching byte-stable across turns.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# Sessions, model switches and cron jobs reject generic models below this.
MINIMUM_CONTEXT_LENGTH = 64_000
# Floor for local / Aitherium small-context models (AitherBits, AitherCore, Bonsai,
# explicit custom loopback endpoints, or explicitly configured model.context_length >= 4096).
SMALL_MODEL_MINIMUM_CONTEXT_LENGTH = 4_096

# Models below this window budget their tool schemas so tools leave headroom for
# the prompt, user input, tool outputs, and model generation.
SMALL_CONTEXT_TOOL_BUDGET_THRESHOLD = 32_768
# Models below this window use the concise system prompt (~100 tokens) instead of
# the multi-kilotoken default guidance/skills/context-file bundle.
COMPACT_PROMPT_CONTEXT_THRESHOLD = 16_384

_AITHER_SMALL_CONTEXT_PREFIXES = (
    "aitherbits",
    "aithercore",
    "bonsai",
    "aither-small",
    "aitherzeal",
)

# Family-pattern fallback windows for Aitherium local/edge models when live probes miss.
AITHER_DEFAULT_CONTEXT_LENGTHS: dict[str, int] = {
    "aitherbits-4b-v3-omni": 16_384,
    "aitherbits-4b-v2": 16_384,
    "aitherbits": 16_384,
    "aithercore-14b": 8_192,
    "aithercore-8b": 8_192,
    "aithercore-3b": 8_192,
    "aithercore": 8_192,
    "bonsai-local": 8_192,
    "bonsai": 8_192,
    "aither-small": 16_384,
}

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

_TOOL_PRIORITY: dict[str, int] = {
    "terminal": 0,
    "read_file": 1,
    "write_file": 2,
    "patch": 3,
    "search_files": 4,
    "web_search": 10,
    "web_extract": 11,
    "aither_ask": 12,
    "aither_router": 13,
    "aither_fusion": 14,
    "aither_gateway": 15,
    "aither_awsh": 16,
    "aither_aw": 17,
    "todo": 20,
    "skills_list": 21,
    "skill_view": 22,
    "tool_describe": 23,
    "tool_call": 24,
}

_COMPACT_IDENTITY = (
    "You are Aither, a direct, capable AI assistant. Be concise and accurate. "
    "Use the available tools when needed to inspect files or run commands, "
    "and answer plainly without filler."
)


def _matches_aither_prefix(token: str) -> bool:
    return any(
        token == prefix
        or token.startswith(f"{prefix}-")
        or token.startswith(f"{prefix}_")
        or token.startswith(f"{prefix}2")
        for prefix in _AITHER_SMALL_CONTEXT_PREFIXES
    )


def is_small_context_aither_model(model: str) -> bool:
    """True for Aitherium edge/local models that legitimately serve 4K-32K windows."""
    if not isinstance(model, str) or not model.strip():
        return False
    cleaned = model.strip().lower()
    bare = cleaned.rsplit("/", 1)[-1]
    if ":" in bare:
        head, tail = bare.split(":", 1)
        return _matches_aither_prefix(head) or _matches_aither_prefix(tail.rsplit("/", 1)[-1])
    return _matches_aither_prefix(bare)


def _is_loopback_endpoint(base_url: str) -> bool:
    """True only for literal loopback hosts (localhost / 127.0.0.1 / ::1)."""
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return False
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return host in _LOOPBACK_HOSTS


def effective_minimum_context_length(
    model: str = "",
    *,
    base_url: str = "",
    provider: str = "",
    config_context_length: Optional[int] = None,
) -> int:
    """Minimum accepted context window for *model* on *provider*/*base_url*.

    Standard models require ``MINIMUM_CONTEXT_LENGTH`` (64K). Aitherium edge/local
    models, custom loopback endpoints, and explicitly configured
    ``model.context_length >= 4096`` are accepted down to
    ``SMALL_MODEL_MINIMUM_CONTEXT_LENGTH`` (4,096 tokens).
    """
    if is_small_context_aither_model(model):
        return SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
    if (
        isinstance(config_context_length, int)
        and not isinstance(config_context_length, bool)
        and config_context_length >= SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
    ):
        return SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
    prov = (provider or "").strip().lower()
    if (prov == "custom" or prov.startswith("custom:local-")) and _is_loopback_endpoint(base_url):
        return SMALL_MODEL_MINIMUM_CONTEXT_LENGTH
    return MINIMUM_CONTEXT_LENGTH


def _tool_name(tool: Any) -> str:
    if not isinstance(tool, dict):
        return ""
    fn = tool.get("function")
    if isinstance(fn, dict):
        return str(fn.get("name") or "")
    return str(tool.get("name") or "")


def _estimate_single_tool_tokens(tool: Any) -> int:
    if not isinstance(tool, dict):
        return 0
    fn = tool.get("function", tool)
    if not isinstance(fn, dict):
        return 0
    chars = len(str(fn.get("name") or "")) + len(str(fn.get("description") or ""))
    params = fn.get("parameters")
    if params:
        chars += len(json.dumps(params, separators=(",", ":")))
    return max(1, chars // 4)


def _compact_sentence(text: str, max_chars: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_chars:
        return clean
    first = clean.split(". ", 1)[0].strip()
    if 0 < len(first) <= max_chars:
        return first if first.endswith(".") else first + "."
    return clean[: max_chars - 1].rstrip() + "…"


def _compact_tool_schema(tool: dict[str, Any]) -> dict[str, Any]:
    """Return a new tool schema with concise descriptions for <16K models (never mutates input)."""
    fn = tool.get("function")
    if not isinstance(fn, dict):
        return tool
    new_fn = dict(fn)
    if isinstance(fn.get("description"), str):
        new_fn["description"] = _compact_sentence(fn["description"], 110)
    params = fn.get("parameters")
    if isinstance(params, dict):
        new_params = dict(params)
        props = params.get("properties")
        if isinstance(props, dict):
            new_props: dict[str, Any] = {}
            for key, spec in props.items():
                if isinstance(spec, dict):
                    copied = dict(spec)
                    if isinstance(copied.get("description"), str):
                        copied["description"] = _compact_sentence(copied["description"], 55)
                    new_props[key] = copied
                else:
                    new_props[key] = spec
            new_params["properties"] = new_props
        new_fn["parameters"] = new_params
    return {**tool, "function": new_fn}


def trim_tools_for_context_window(tools: list[dict[str, Any]], context_length: int) -> list[dict[str, Any]]:
    """Trim (and for <16K windows, compact) *tools* to fit a small context window.

    No-op for windows >= ``SMALL_CONTEXT_TOOL_BUDGET_THRESHOLD`` (32K).
    Preserves the original tool order for the retained subset.
    """
    if not tools or not isinstance(context_length, int) or context_length <= 0:
        return tools
    if context_length >= SMALL_CONTEXT_TOOL_BUDGET_THRESHOLD:
        return tools

    compact_mode = context_length < COMPACT_PROMPT_CONTEXT_THRESHOLD
    working = [_compact_tool_schema(tool) for tool in tools] if compact_mode else tools
    budget = (
        min(max(256, int(context_length * 0.15)), 1_200)
        if compact_mode
        else max(512, int(context_length * 0.35))
    )
    per_tool = [_estimate_single_tool_tokens(tool) for tool in working]
    if sum(per_tool) <= budget:
        return working

    scored = [
        (_TOOL_PRIORITY.get(_tool_name(tool), 100), tok, idx)
        for idx, (tool, tok) in enumerate(zip(working, per_tool))
    ]
    scored.sort()

    kept_indices: set[int] = set()
    used = 0
    for _prio, tok, idx in scored:
        if used + tok <= budget:
            kept_indices.add(idx)
            used += tok

    return [tool for idx, tool in enumerate(working) if idx in kept_indices]


def enforce_minimum_context(agent: Any) -> None:
    """Reject models whose resolved context window is below their effective minimum floor."""
    from agent.process_transport import is_local_server

    ctx = getattr(agent.context_compressor, "context_length", 0)
    if agent._ollama_num_ctx and is_local_server(agent.base_url, agent.provider):
        ctx = max(ctx or 0, agent._ollama_num_ctx)
    allow_lmstudio_explicit_below_floor = (
        str(agent.provider or "").strip().lower() == "lmstudio"
        and isinstance(agent._config_context_length, int)
        and not isinstance(agent._config_context_length, bool)
        and agent._config_context_length > 0
    )
    min_ctx = effective_minimum_context_length(
        agent.model,
        base_url=agent.base_url,
        provider=agent.provider,
        config_context_length=agent._config_context_length,
    )
    if ctx and ctx < min_ctx and not allow_lmstudio_explicit_below_floor:
        floor_k = min_ctx // 1000
        if is_local_server(agent.base_url, agent.provider):
            remedy = (
                f"Your local server is serving a {ctx:,}-token window.  Start it with at least "
                f"{floor_k}K context (llama.cpp: -c {min_ctx}; vLLM: --max-model-len; "
                f"Ollama: OLLAMA_CONTEXT_LENGTH={min_ctx} or a Modelfile num_ctx), "
                f"or set model.ollama_num_ctx in config.yaml to the window it really serves "
                f"(at least {floor_k}K)."
            )
        else:
            remedy = (
                f"Choose a model with at least {floor_k}K context.  If your server "
                f"reports a window smaller than the model's true window, set "
                f"model.context_length in config.yaml to the real value "
                f"(this must be at least {floor_k}K)."
            )
        raise ValueError(
            f"Model {agent.model} has a context window of {ctx:,} tokens, "
            f"which is below the minimum {min_ctx:,} required "
            f"by Aither.  {remedy}"
        )


def apply_small_context_tool_budget(agent: Any) -> None:
    """Trim ``agent.tools`` on small-context (<32K) models so Turn 1 fits."""
    if not getattr(agent, "tools", None):
        return
    ctx = getattr(getattr(agent, "context_compressor", None), "context_length", 0)
    if not isinstance(ctx, int) or ctx <= 0:
        return
    trimmed = trim_tools_for_context_window(agent.tools, ctx)
    if trimmed is not agent.tools:
        logger.info(
            "Small-context window (%s tokens): budgeted tool surface %d -> %d tools to fit Turn 1",
            f"{ctx:,}", len(agent.tools), len(trimmed),
        )
        agent.tools = trimmed
        agent.valid_tool_names = {
            t["function"]["name"]
            for t in agent.tools
            if isinstance(t, dict) and isinstance(t.get("function"), dict)
        }


def build_compact_system_prompt_parts(
    agent: Any,
    system_message: Optional[str],
    context_length: int,
) -> dict[str, str]:
    """Assemble a concise, cache-stable 3-tier system prompt for <16K models."""
    stable_parts: list[str] = [_COMPACT_IDENTITY]
    tool_names = sorted(n for n in (getattr(agent, "valid_tool_names", None) or set()) if isinstance(n, str) and n)
    if tool_names:
        stable_parts.append("Available tools: " + ", ".join(tool_names) + ".")

    context_parts: list[str] = []
    if system_message and system_message.strip():
        max_sys_chars = max(512, int(context_length * 0.25) * 4)
        trimmed = system_message.strip()
        if len(trimmed) > max_sys_chars:
            trimmed = trimmed[:max_sys_chars].rstrip() + "\n[...truncated for context window...]"
        context_parts.append(trimmed)

    volatile_parts: list[str] = []
    from agent.runtime_cwd import resolve_safe_working_dir

    cwd = resolve_safe_working_dir(agent)
    if cwd:
        volatile_parts.append(f"Working directory: {cwd}")

    return {
        "stable": "\n\n".join(stable_parts),
        "context": "\n\n".join(context_parts),
        "volatile": "\n\n".join(volatile_parts),
    }
