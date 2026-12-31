"""Re-export canonical pruning tree renderer (guarded fallback when ``openaw-copilot`` is absent)."""

from __future__ import annotations

from plugins.aitheros._opencopilot_compat import render_future_pruning_tree, render_pruning_tree

__all__ = ["render_future_pruning_tree", "render_pruning_tree"]
