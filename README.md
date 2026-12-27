# awsh — Unified AitherOS AI Agent Shell & 3-Pane OpenTUI

**`awsh`** (`aither`) is the unified, 100% MIT-licensed AitherOS interactive agent shell, 3-pane OpenTUI cockpit, local LLM auto-discovery engine, and multi-channel gateway — shipped from a single canonical repository (`Aitherium/awsh`) across PyPI, npm, and one-line installers.

<p align="center">
  <a href="https://pypi.org/project/awsh-tui/"><img src="https://img.shields.io/pypi/v/awsh-tui?style=for-the-badge&color=00E5FF&label=PyPI" alt="PyPI"></a>
  <a href="https://www.npmjs.com/package/@aitherium/awsh"><img src="https://img.shields.io/npm/v/@aitherium/awsh?style=for-the-badge&color=00B8D4&label=npm" alt="npm"></a>
  <a href="https://github.com/Aitherium/awsh/releases"><img src="https://img.shields.io/github/v/release/Aitherium/awsh?style=for-the-badge&color=00B8D4" alt="Release"></a>
  <a href="https://github.com/Aitherium/awsh/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License: MIT"></a>
  <a href="https://docs.aitherium.com/docs/awsh"><img src="https://img.shields.io/badge/Docs-docs.aitherium.com-111827?style=for-the-badge" alt="Documentation"></a>
</p>

## One Unified MIT Repo, Every Install Surface

| Channel | Package / URL | License | What It Ships |
|---|---|---|---|
| **One-line installer** | `curl -fsSL https://a30.sh/awsh \| sh` / `irm https://a30.run/awsh \| iex` | MIT | Installs `uv` + `awsh-tui` with bundled OpenTUI & PATH setup |
| **PyPI (`uv` / `pip`)** | [`awsh-tui`](https://pypi.org/project/awsh-tui/) | MIT | Full Python runtime, bundled OpenTUI, `aither` / `awsh` / `aither-tui` / `aither-acp` |
| **npm** | [`@aitherium/awsh`](https://www.npmjs.com/package/@aitherium/awsh) (`packages/awsh-npm/`) | MIT | Zero-dependency Node launcher that auto-installs and runs `awsh-tui` |

*(Legacy v3 TypeScript AitherShell history is preserved on branch [`archive/v3-aithershell`](https://github.com/Aitherium/awsh/tree/archive/v3-aithershell); historical `awsh-tui` v4.2–v4.4 releases remain archived read-only at [`Aitherium/awsh-tui`](https://github.com/Aitherium/awsh-tui).)*

---

## Quick Install

### Recommended — One-Line Installer (`aither` / `awsh`)

**macOS / Linux / WSL2 / Pixel Terminal:**

```bash
curl -fsSL https://a30.sh/awsh | sh
export PATH="$HOME/.local/bin:$PATH"   # or open a new terminal
aither
```

**Windows (native PowerShell):**

```powershell
irm https://a30.run/awsh | iex
```

### Direct Python / `uv` Install (TUI Engine Only)

```bash
uv tool install awsh-tui
aither
```

> **PyPI package name note:** Install **`awsh-tui`** (`uv tool install awsh-tui` or `pip install awsh-tui`). **Do not run `pip install awsh`** — the unscoped `awsh` package on PyPI is an unrelated third-party AWS EC2 SSH tool.

### npm Front-Door Launcher

```bash
npm i -g @aitherium/awsh
awsh                   # launches awsh-tui (auto-bootstraps via uv if missing)
awsh --cli             # lightweight classic prompt_toolkit REPL (skips OpenTUI)
awsh --upgrade         # upgrade awsh-tui to the latest release via uv
awsh --launcher-version
```

---

## Key Capabilities

- **Task Engineering (`Agent Harness + Model`)**: Turn your existing BYOK frontier key (Claude, GPT, Gemini, DeepSeek, or OpenRouter — zero local GPU required via `byok-starter`) or sovereign local GPU (`sovereign` / `balanced`) into a governed multi-surface operating environment with `awsh mode` (`business-desk`, `iris-studio`, `engineering-team`), `awsh egress` iron-proxy key isolation, and turnkey MCP onboarding (`awsh mcp snippet` / `adk mcp deploy`).
- **3-Pane Single-Tab Cockpit**: Manage sessions, live traces, and conversations inside one terminal tab without juggling windows (`Ctrl+P` command palette, multi-session `/resume`, live `awdesk` sync).
- **Aitherium-First & Local-First Providers**: Connects directly to your local Aither Router (`127.0.0.1:8150`), `aitherzeal-35b` (`127.0.0.1:8126`), Aitherium Cloud, llama.cpp, vLLM, Ollama, or any OpenAI/Anthropic/Google endpoint — switch anytime with `/model`.
- **AitherOS Native Toolsets**: Ships first-party `aitheros` gateway/fusion/awsh tools, `mobile_device` bridge, `skills` (`agentskills.io` compatible), code execution, delegation, terminal, web, and memory tools.
- **Persistent Learning Loop & Memory**: FTS5 cross-session search, agent-curated memory, procedural skill creation, and multi-channel messaging gateway (Discord, Telegram, Slack, Matrix, Email).
- **Cross-Platform Native**: Runs natively on Linux, macOS, Windows (no WSL required), WSL2, and Android / Pixel Terminal.

---

## Connect Your Providers & AI Subscriptions (2-Minute Setup)

> **Full step-by-step walkthrough:** **[`docs/TUI_QUICKSTART.md`](docs/TUI_QUICKSTART.md)** · **[docs.aitherium.com/docs/awsh](https://docs.aitherium.com/docs/awsh)**

On a fresh machine, `/model` only lists providers that are already authenticated locally. Connect any combination of local GPUs and frontier subscriptions once per machine:

```bash
# Local GPU / Aither Router ($0 sovereign — auto-probes :8150, :8126, or local peers)
awsh model

# Google Gemini / Google AI Ultra (install optional google plugin first for OAuth)
awsh plugins install google --enable --yes-deps
awsh auth add google-ai-ultra
# Or use a Gemini API key directly with zero plugins: awsh auth add google --api-key <GEMINI_API_KEY> (or awsh fusion key google)

# OpenAI Codex (ChatGPT Plus / Pro OAuth)
awsh auth add openai-codex

# Anthropic (Claude OAuth or API key)
awsh auth add anthropic

# Aither Copilot Fusion ($0 local multi-tier GPU + enrolled mesh peers + Ignis verifier)
awsh model   # -> Aither Copilot Fusion (aither-fusion-sovereign / balanced / max)

# Discover & install additional plugins, Tool Packs, Agent Packs & Skill Packs
# (canonical pack slugs use hyphens, e.g. opencopilot-dev, mode-engineering-team; install before enabling)
awsh plugins browse && awsh plugins install <name> --enable
adk pack search <query> && adk pack install <pack> && adk pack enable <pack>
adk skills search <query> && adk skills install <skill>

# Aitherium Account & Fleet Mesh (RFC 8628 device flow)
aither setup connect
```

Inside `awsh`, you can also type **`/login google`**, **`/login codex`**, **`/login claude`**, **`/login aitherium`**, **`/tutorial`**, or pick **`+ Connect / Sign in to a provider…`** directly from `/model`.

- **Developer Portal & Offline Man Page:** [`developer.aitherium.com/developers/awsh-tui-setup`](https://developer.aitherium.com/developers/awsh-tui-setup) · `awkno awsh`

---

## Task Engineering Modes & Zero-GPU BYOK (`byok-starter`)

`Task Engineering = Agent Harness (Tools, Memory, Security, Approvals, Workflows) + Model (BYOK Frontier or Sovereign Local)`

Start on any laptop with **zero local GPU** using your existing frontier API key, guarded by `awsh egress` iron-proxy so secrets never leak into prompts, and switch between turnkey domain operating modes in one command:

```bash
# 1. Inspect available Task Engineering operating modes
awsh mode list
awsh mode show engineering-team

# 2. Activate a mode with zero-GPU BYOK preset + MCP endpoints
awsh mode use engineering-team --preset byok-starter --apply-mcp
# Also available:
#   awsh mode use business-desk --preset byok-starter    # mode-business-desk
#   awsh mode use iris-studio --preset byok-starter      # mode-iris-eusyra-studio

# 3. Configure a BYOK frontier key (stored 0600 in ~/.aither/provider_keys.json, never echoed)
awsh fusion key anthropic     # or: openai | google | deepseek | openrouter
awsh preset show byok-starter # verify zero-GPU readiness + egress iron-proxy status

# 4. Print copy-paste .mcp.json (mcp.aitherium.com, iris.a30.run/mcp, openaw.org/mcp, opencopilot.dev/mcp)
awsh mcp snippet
# Install + enable a mode pack bundle (canonical hyphenated slugs, e.g. mode-engineering-team, opencopilot-dev):
adk pack install mode-engineering-team && adk pack enable mode-engineering-team
# Or deploy a self-hosted sealed + egress-firewalled MCP server:
adk mcp deploy --packs mode-engineering-team --expose local --dry-run
```

---

## Everyday Commands

```bash
aither                          # Launch interactive 3-pane Aither TUI
awsh mode list                  # List Task Engineering modes (business-desk, iris-studio, engineering-team)
awsh mode use engineering-team  # Activate mode pack bundle, recommended preset & MCP endpoints
awsh preset use byok-starter    # Zero-GPU BYOK frontier preset (Claude / GPT / Gemini / DeepSeek)
awsh mcp snippet                # Print copy-paste .mcp.json + adk mcp deploy onboarding
awsh status                     # Show active model, mode, BYOK readiness & MCP surfaces
awsh doctor                     # Audit config, 0600 provider_keys.json, egress guard & MCP
aither setup connect            # Sign in to Aitherium / link local node & mesh
aither model                    # Choose or connect active provider & model
aither auth add google-ai-ultra # Sign in with Google AI Ultra (requires google plugin; or use --api-key for Gemini BYOK)
aither auth status              # Check connected provider credentials
aither plugins list             # Inspect installed plugins (`google`, `aitheros`, …)
aither sessions list            # List resumable local & gateway sessions
aither gateway status           # Inspect local messaging & harness gateway
aither status --deep            # Run deep diagnostics across providers & tools
aither update                   # Upgrade awsh-tui to the latest release
```

Inside the TUI:

| Command | Action |
|---|---|
| `/tutorial` | Print the 5-step Task Engineering & provider setup cheatsheet |
| `/mode [list\|show\|use]` | Switch Task Engineering mode (`business-desk`, `iris-studio`, `engineering-team`) |
| `/preset [list\|use]` | Switch routing preset (`byok-starter`, `balanced`, `sovereign`, `max`) |
| `/login [google\|codex\|claude\|aitherium]` | Sign in to a subscription or Aitherium account |
| `/model` | Switch connected provider/model (or select `+ Connect / Sign in…`) |
| `/cockpit` | Open the 3-pane multi-node Workstation Cockpit |
| `/resume` | List or resume one or multiple recent sessions (`/resume 2,3,4`) |
| `/tools`, `/mcp`, `/plugins` | Inspect and toggle active tools, MCP servers, and plugins |
| `/skills` | Search, inspect, and invoke installed skills |
| `/compress`, `/ctx` | Inspect context budget or compact conversation history |
| `/diff`, `/rollback` | Review workspace diffs or restore checkpoints |
| `/help` | Browse all slash commands (`Ctrl+P` opens fuzzy palette) |

---

## Contributing & Building from Source

> **Release alignment note (`v4.6.7` vs `main`):** Published packages on PyPI (`awsh-tui==4.6.7`) and npm (`@aitherium/awsh@4.6.7`) track tag `v4.6.7`, while `main` includes newer unreleased commits (such as Task Engineering `awsh mode`, zero-GPU `byok-starter`, `awsh mcp snippet`, `awsh auth switch`, and live prefill progress). To install directly from `main`, run `uv tool install --force "git+https://github.com/Aitherium/awsh.git"`, or develop locally using the setup scripts below.

**Full PM-managed toolchain (Python + OpenTUI / Node + pnpm):**

Note: the root `package.json` enforces the pinned `pnpm` version from `pm/lock.json` (not plain `npm install`).

```bash
# macOS / Linux / WSL2
git clone https://github.com/Aitherium/awsh.git && cd awsh
./setup-aither.sh        # stages pinned uv + Python + Node + pnpm via pm/lock.json
source ./activate        # activates checkout-scoped `aither` / `awsh` in this shell
pnpm install --frozen-lockfile
aither --version
```

```powershell
# Windows (PowerShell)
git clone https://github.com/Aitherium/awsh.git; cd awsh
.\setup-aither.ps1
. .\activate.ps1
aither --version
```

**Lightweight Python-only dev environment (Python 3.11–3.14, matching CI):**

```bash
uv venv --python ">=3.11,<3.15" .venv
uv pip install --python .venv/bin/python -e . pytest pytest-asyncio
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for `just` developer recipes, lint checks, and test runners.

---

## Documentation & Community

- **Installation Guide:** [docs/installation.md](docs/installation.md)
- **5-Minute Quickstart:** [docs/quickstart.md](docs/quickstart.md)
- **TUI Quickstart & Provider Setup:** [docs/TUI_QUICKSTART.md](docs/TUI_QUICKSTART.md)
- **Web Docs:** [docs.aitherium.com/docs/awsh](https://docs.aitherium.com/docs/awsh)
- **Unified Releases & Binaries:** [github.com/Aitherium/awsh/releases](https://github.com/Aitherium/awsh/releases)
- **Forum:** [app.aitherium.com/forum](https://app.aitherium.com/forum)
- **Issues:** [github.com/Aitherium/awsh/issues](https://github.com/Aitherium/awsh/issues)

---

## License & Upstream Attribution

Licensed under the **MIT License** — see [LICENSE](LICENSE).

`awsh-tui` builds upon the MIT-licensed upstream [Hermes Agent](https://github.com/NousResearch/hermes-agent) codebase (`Copyright (c) 2025 Nous Research`), extended and maintained by **Aitherium** for AitherOS, `awsh`, and local-first sovereign agent workflows.
