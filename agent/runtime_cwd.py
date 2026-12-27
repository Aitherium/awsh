"""Single source of truth for the agent working directory.

`TERMINAL_CWD` is the runtime carrier for the configured working directory (`terminal.cwd`
is bridged to it once at gateway/cron startup; the local CLI leaves it unset and relies on
the launch dir). Reading it in one place keeps the system prompt, tool surfaces, and
context-file discovery agreeing on where the agent lives. Multi-session gateways can pin a
logical cwd via `_SESSION_CWD`.
"""

import logging
import os
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from aither_cli._startup_fast import project_root_str

logger = logging.getLogger(__name__)

_UNSET: Any = object()

_SESSION_CWD: ContextVar = ContextVar("AITHER_SESSION_CWD", default=_UNSET)

# The package/source root (<root>/agent/runtime_cwd.py). A backend launched from or
# self-spawned into this tree (desktop default) must never let an os.getcwd() fallback
# inject this repo's contributor AGENTS.md as project context.
_PACKAGE_ROOT = Path(project_root_str())


_PACKAGE_INSTALL_MARKERS = frozenset({"site-packages", "dist-packages"})


def is_package_install_dir(path: str | Path | None) -> bool:
    """True when *path* points into a Python/uv/pipx package install directory (e.g.
    ``site-packages``, ``dist-packages``, ``uv/tools``, ``pipx/venvs``) that must NEVER be
    advertised as a user's working directory."""
    raw = str(path or "").strip()
    if not raw:
        return False
    try:
        p = Path(raw).expanduser()
        parts = tuple(part.lower() for part in p.parts)
    except Exception:
        return False
    if any(part in _PACKAGE_INSTALL_MARKERS for part in parts):
        return True
    for i in range(len(parts) - 1):
        pair = (parts[i], parts[i + 1])
        if pair in (("uv", "tools"), ("pipx", "venvs")):
            return True
    return False


def _is_install_tree(p: Path) -> bool:
    """True only when ``p`` IS the package root or sits inside it — ancestors
    (a home dir containing the checkout) are legitimate workspaces."""
    if is_package_install_dir(p):
        return True
    try:
        p = p.resolve()
    except Exception:
        return False
    return p == _PACKAGE_ROOT or _PACKAGE_ROOT in p.parents


def resolve_safe_working_dir(agent: Any = None) -> str:
    """Return the user's real working directory, rejecting package install dirs (``site-packages``,
    ``uv/tools``, daemon-rooted ``_PACKAGE_ROOT``) and falling back to caller CWD / ``$PWD`` / home."""
    candidates: list[tuple[str, bool]] = []
    if agent is not None:
        agent_cwd = getattr(agent, "session_cwd", None)
        if isinstance(agent_cwd, str) and agent_cwd.strip():
            candidates.append((agent_cwd.strip(), False))
    scwd = scoped_session_cwd()
    if scwd:
        candidates.append((scwd, False))
    tcwd = scope_terminal_cwd().strip()
    if tcwd:
        candidates.append((tcwd, False))
    pwd_env = (os.environ.get("PWD") or "").strip()
    if pwd_env:
        candidates.append((pwd_env, True))
    proc_cwd = process_cwd().strip()
    if proc_cwd:
        candidates.append((proc_cwd, True))

    for cand, check_install_tree in candidates:
        if is_package_install_dir(cand):
            continue
        if check_install_tree:
            try:
                p = Path(cand).expanduser()
                if not p.is_dir():
                    continue
                if _is_install_tree(p):
                    continue
            except Exception:
                continue
        return cand

    try:
        home_str = str(Path.home())
        if home_str and not is_package_install_dir(home_str):
            return home_str
    except Exception:
        pass
    return ""


def set_session_cwd(cwd: str | None) -> Token:
    """Pin the logical cwd for the current context."""
    return _SESSION_CWD.set((cwd or "").strip())


def clear_session_cwd() -> None:
    _SESSION_CWD.set("")


def scoped_session_cwd() -> str:
    """Return the current session's declared cwd without local path validation.

    Remote and container paths may not exist on the Aither host. Callers that only need
    logical workspace identity should preserve the declared value instead of resolving it.
    """
    value = _SESSION_CWD.get()
    return "" if value is _UNSET else str(value).strip()


def reset_session_cwd(token: Token) -> None:
    """Restore the logical cwd that was active before the matching ``set_session_cwd``."""
    _SESSION_CWD.reset(token)


def scope_terminal_cwd() -> str:
    """Scope-aware TERMINAL_CWD value (may be empty) — every cwd consumer reads through this.

    Under gateway multiplexing the per-turn terminal scope carries the active profile's cwd;
    the process-global env var may hold another profile's. Only an ImportError falls back: an
    active refusal scope must raise, not silently resolve the launch profile's cwd.
    """
    try:
        from terminal_backends.terminal_scope import terminal_env
    except ImportError:
        return os.environ.get("TERMINAL_CWD", "")
    return terminal_env("TERMINAL_CWD", "")


def _existing_dir(raw: str, label: str) -> Path | None:
    p = Path(raw).expanduser()
    if p.is_dir():
        return p
    logger.warning("%s does not exist: %s", label, raw)
    return None


def _resolve_configured_cwd(
    *, override_is_final: bool, include_session_override: bool = True,
) -> Path | None:
    """Session override, then TERMINAL_CWD; each validated as a real directory.

    ``override_is_final``: a set-but-missing session override yields None
    instead of falling through to TERMINAL_CWD.
    ``include_session_override``: skip a session cwd known to be a launch artifact
    while still consulting the active profile's TERMINAL_CWD.
    """
    if include_session_override:
        override = _SESSION_CWD.get()
        override = "" if override is _UNSET else str(override).strip()
        if override:
            p = _existing_dir(override, "configured working directory")
            if p is not None or override_is_final:
                return p
    raw = scope_terminal_cwd().strip()
    return _existing_dir(raw, "TERMINAL_CWD") if raw else None


def process_cwd() -> str:
    """``os.getcwd()``, or ``""`` when the process cwd is gone (deleted worktree/temp dir) or
    unreadable (macOS TCC). The one crash-proof process-cwd read every tool falls back through;
    other OSErrors still propagate so callers see the real problem."""
    try:
        return os.getcwd()
    except (FileNotFoundError, PermissionError):
        return ""


def resolve_agent_cwd() -> Path:
    """Configured cwd, else the launch dir (os.getcwd()'s OSError on a deleted cwd deliberately propagates)."""
    return _resolve_configured_cwd(override_is_final=False) or Path(os.getcwd())


def resolve_context_cwd(*, include_session_override: bool = True) -> Path | None:
    """Configured cwd for context-file discovery, or None (build_context_files_prompt then falls back to the
    launch dir). An existing configured path is honored verbatim — including the Aither source tree, a
    legitimate workspace when developing Aither; fallback-directory policy lives in the caller.

    Launch-artifact callers can skip the session override while still honoring the active profile's
    TERMINAL_CWD.
    """
    return _resolve_configured_cwd(
        override_is_final=True, include_session_override=include_session_override,
    )
