"""Collision-free CLI entry point for ``awsh``, ``aither``, and ``aither-tui``.

Sanitizes ``sys.path`` before importing ``aither_cli`` so an unrelated single-file
``aither_cli.py`` exposed via ``PYTHONPATH`` (such as an AitherOS monorepo checkout)
cannot shadow the installed ``aither_cli`` package.
"""

from __future__ import annotations

import os
import sys


def _is_shadowing_aither_cli_dir(directory: str) -> bool:
    """Return True if *directory* has a standalone ``aither_cli.py`` without a package."""
    return os.path.isfile(os.path.join(directory, "aither_cli.py")) and not os.path.isfile(
        os.path.join(directory, "aither_cli", "__init__.py")
    )


def _strip_shadowing_sys_path() -> None:
    """Remove shadowing ``sys.path`` entries and ensure this distribution precedes ``PYTHONPATH``."""
    own_root = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""

    cleaned: list[str] = []
    for entry in sys.path:
        target = entry if entry else cwd
        if target:
            resolved = os.path.realpath(target)
            if resolved != own_root and _is_shadowing_aither_cli_dir(resolved):
                continue
        cleaned.append(entry)

    if os.path.isfile(os.path.join(own_root, "aither_cli", "__init__.py")):
        if not cleaned or os.path.realpath(cleaned[0] or cwd) != own_root:
            cleaned.insert(0, own_root)

    sys.path[:] = cleaned

    loaded = sys.modules.get("aither_cli")
    if loaded is not None and getattr(loaded, "__path__", None) is None:
        sys.modules.pop("aither_cli", None)


def main():
    """Sanitize import path and delegate to ``aither_cli.main:main``."""
    # Once the real Python entry point is reached, clear the npm launcher's
    # recursion guard so legitimate nested ``awsh`` subshell invocations inside
    # an npm-launched session succeed. Genuine shim-to-shim loops never reach
    # this module and still abort in ``awsh.mjs`` at depth 1.
    os.environ.pop("AWSH_NPM_LAUNCHER_DEPTH", None)
    _strip_shadowing_sys_path()
    from aither_cli.main import main as _cli_main

    return _cli_main()


if __name__ == "__main__":
    sys.exit(main())
