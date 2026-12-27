# `@aitherium/awsh`

Unified MIT npm launcher for **`awsh` / `aither`** — the AitherOS interactive AI agent shell and OpenTUI.

## Install

```bash
npm install -g @aitherium/awsh
aither
```

Or install directly via the one-line bootstrap:

- **macOS / Linux:** `curl -fsSL https://a30.sh/awsh | sh` (then `export PATH="$HOME/.local/bin:$PATH"` or open a new terminal)
- **Windows PowerShell:** `irm https://a30.run/awsh | iex`
- **Python (`uv`):** `uv tool install awsh-tui`

> **PyPI package name note:** Install **`awsh-tui`** (`uv tool install awsh-tui` or `pip install awsh-tui`). **Do not run `pip install awsh`** — the unscoped `awsh` package on PyPI is an unrelated third-party AWS EC2 SSH tool.

## How it works

`@aitherium/awsh` provides the `awsh`, `aither`, and `aither-tui` commands and automatically installs or upgrades the MIT `awsh-tui` runtime (with bundled OpenTUI, local LLM auto-discovery, and AitherMesh support) via `uv`.

Launcher flags:
- `awsh --launcher-version` — print the `@aitherium/awsh` launcher version
- `awsh --upgrade` — upgrade the underlying `awsh-tui` runtime via `uv`
- `awsh --cli` — launch the classic terminal REPL instead of full-screen OpenTUI

Source & documentation: https://github.com/Aitherium/awsh
Issues & bug reports: https://github.com/Aitherium/awsh/issues
