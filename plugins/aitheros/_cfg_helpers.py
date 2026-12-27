"""Standalone config-reading helper for plugins/aitheros."""

from __future__ import annotations

import os
from typing import Any


def read_tui_plugin_cfg() -> dict[str, Any]:
    """Read plugins.aitheros.{gateway_url,mcp_url} from active awsh-tui config.yaml (stdlib-only)."""
    homes = []
    for env_k in ("AITHER_HOME", "AWSH_HOME", "AITHER_TUI_HOME", "HERMES_HOME"):
        v = os.environ.get(env_k, "").strip()
        if v:
            homes.append(v)
    if not homes:
        homes.extend(["~/.aither/tui", "~/.aither"])
    for h in homes:
        cfg_p = os.path.join(os.path.expanduser(h), "config.yaml")
        if not os.path.isfile(cfg_p):  # config-reader: ok — standalone plugin fallback without config_backend
            continue
        try:
            out: dict[str, Any] = {}
            in_aitheros = False
            aitheros_indent = -1
            with open(cfg_p, encoding="utf-8-sig", errors="ignore") as fh:  # config-reader: ok — standalone plugin fallback without config_backend
                for raw in fh:
                    stripped = raw.strip()
                    if not stripped or stripped.startswith("#"):
                        continue
                    indent = len(raw) - len(raw.lstrip(" "))
                    if stripped == "aitheros:":
                        in_aitheros = True
                        aitheros_indent = indent
                        continue
                    if in_aitheros:
                        if indent <= aitheros_indent:
                            break
                        if ":" in stripped:
                            k, v = stripped.split(":", 1)
                            out[k.strip()] = v.strip().strip("'\"")
            if out:
                return out
        except OSError:
            continue
    return {}
