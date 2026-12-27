# `awsh-tui` Setup & Quickstart Tutorial

Get from zero to an interactive AitherOS terminal agent connected to your local GPUs **and/or** your existing AI subscriptions (**Google AI Ultra**, **Claude**, **OpenAI Codex / ChatGPT**) in under 2 minutes.

---

## Mental Model (Read This First — 15 Seconds)

**Task Engineering = Agent Harness (Tools, Memory, Security, Approvals, Workflows) + Model (BYOK Frontier or Sovereign Local).**

Four commands cover 95% of setup, operating modes, and switching:

| Command | Where to run it | What it does |
|---|---|---|
| `awsh mode list` / `awsh mode use <mode>` | Shell or `/mode` in TUI | **Switch Task Engineering operating mode** (`business-desk`, `iris-studio`, `engineering-team`), pack bundle, preset, and MCP endpoints. |
| `awsh preset use byok-starter` | Shell or `/preset` in TUI | **Zero-GPU BYOK frontier preset** (Claude, GPT, Gemini, DeepSeek — no local GPU needed, guarded by `awsh egress` iron-proxy). |
| `awsh model` or `/login <provider>` | Shell or inside TUI | **Connect a new provider** (browser OAuth sign-in, BYOK API key, or local GPU / Aither Router). |
| `/model` & `/tutorial` | Inside TUI | **Hot-switch connected models** or print the Task Engineering quickstart cheatsheet anytime. |

> **Turnkey MCP Onboarding:** Run `awsh mcp snippet` for copy-paste `.mcp.json` (`mcp.aitherium.com`, `iris.a30.run/mcp`, `openaw.org/mcp`, `opencopilot.dev/mcp`), or `adk mcp deploy --dry-run` to self-host a sealed, egress-firewalled MCP server.

> **Why did `/model` only show `Custom endpoint` on a fresh machine?**
> `/model` only lists providers that already have credentials on *this* machine. Run `/login google` (or `awsh auth add google-ai-ultra`, `awsh model`, etc.) once per machine — after you sign in, that provider appears in `/model` immediately.

---

## Step 1 — Install `awsh` / `awsh-tui`

**Linux / macOS / WSL2 / awnix / Android (Pixel Terminal):**
```bash
curl -fsSL https://a30.sh/awsh | sh
export PATH="$HOME/.local/bin:$PATH"   # or open a new terminal
```

**Windows (native PowerShell — no WSL required):**
```powershell
irm https://a30.run/awsh | iex
```

**Python / `uv` only (TUI engine):**
```bash
uv tool install awsh-tui
export PATH="$HOME/.local/bin:$PATH"   # if ~/.local/bin is not yet on PATH
```

> **PyPI package name note:** Install **`awsh-tui`** (`uv tool install awsh-tui` or `pip install awsh-tui`). **Do not run `pip install awsh`** — the unscoped `awsh` package on PyPI is an unrelated third-party AWS EC2 SSH tool.

Launch the TUI:
```bash
aither   # or: awsh
```

---

## Step 2 — Connect Your Models & Subscriptions

You can mix and match **local $0 GPUs** and **cloud subscriptions** on the same machine, then hot-switch between them mid-conversation with `/model`.

### Option A — Google Gemini & Google AI Ultra Subscription

- **Instant BYOK with a Gemini API key (zero plugins required):**
  ```bash
  awsh auth add google --api-key <GEMINI_API_KEY>
  # or for zero-GPU Fusion: awsh fusion key google
  ```
- **Google AI Ultra OAuth subscription** (uses direct Google Account OAuth 2.0 + PKCE + ES256 DPoP — no API billing required). Install the optional `google` provider plugin first on a fresh install:
  ```bash
  awsh plugins install google --enable --yes-deps
  awsh auth add google-ai-ultra
  ```
  **Or directly inside `awsh` TUI:**
  ```text
  /login google
  ```

1. Your default browser opens Google Sign-In.
2. Approve access — `awsh` catches the callback on `http://127.0.0.1:<port>/oauth2callback` automatically.
3. Verify it worked:
   ```bash
   awsh auth status google-ai-ultra
   ```
4. Switch to Gemini inside `awsh`:
   ```text
   /model
   ```
   Select **Google AI Ultra plan** → `gemini-4-neon` (or run `/model gemini-4-neon --global` to make it your default).

> **Multi-device note (Windows + Linux/awnix laptop):**
> Google AI Ultra binds each refresh token to a per-device ES256 DPoP keypair in the local OS keystore. Signing in on Windows does *not* automatically copy the token to a Linux/awnix laptop — simply run `awsh auth add google-ai-ultra` once on each machine.

---

### Option B — Local GPU / Aither Router / AitherMesh ($0 Sovereign Inference)

If you have a local GPU (`:8126` / `:10000`), Aither Router (`:8150`), or enrolled fleet peers over AitherMesh:

```bash
awsh model
```
Pick **1. Aither Router / Local GPU ($0 — auto-detected :8150 / :8126 / AitherMesh peers)**.

`awsh` probes your local GPU, Aither Router, and AitherMesh peers automatically and wires up `aitherzeal-35b` / `aitherapex-284b` with zero cloud egress.

---

### Option C — OpenAI Codex (ChatGPT Plus / Pro) & Anthropic (Claude)

**OpenAI Codex (ChatGPT OAuth):**
```bash
awsh auth add openai-codex
# or inside TUI: /login codex
```

**Anthropic (Claude OAuth or API Key):**
```bash
awsh auth add anthropic
# or inside TUI: /login claude
```

**Google Gemini API Key (pay-as-you-go via AI Studio):**
```bash
awsh auth add gemini
```

**OpenRouter / DeepSeek / Any Custom OpenAI-Compatible Endpoint:**
```bash
awsh model
# Pick: OpenRouter / DeepSeek / Custom Endpoint
```

---

### Option D — Aitherium Account (Fleet Mesh & Cloud Credits)

Link this machine to your Aitherium account via RFC 8628 device flow (no copy-pasted tokens):
```bash
aither setup connect
# or inside TUI: /login aitherium
```

### Option E — Aither Copilot Fusion (Multi-Tier $0 Local + Escalation)

**Aither Copilot Fusion** orchestrates multi-tier coding, refactoring, and Ignis verification across your local GPU and enrolled AitherMesh peers (`aitherzeal-35b` + mesh architect nodes) at **$0.00 cloud spend**, with optional balanced/max escalation presets:

```bash
awsh model
# Pick: Aither Copilot Fusion (Sovereign $0)  or  Aither Router / Local GPU
# Models: aither-fusion-sovereign | aither-fusion-balanced | aither-fusion-max
```

- **Endpoint:** `https://fusion.a30.services/v1` (or your local Aither Router at `https://127.0.0.1:8150/v1`)
- **Inside `awsh` TUI:** the bundled `aitheros` plugin exposes `aither_fusion` automatically alongside `aither_ask` and `aither_awsh`.

---

## Step 3 — Everyday TUI Workflow

Once inside `aither` / `awsh`:

### Switching Models & Reasoning Effort
```text
/model                           # Interactive provider -> model -> reasoning picker
/model gemini-4-neon             # Switch for this session only
/model gemini-4-neon --global    # Switch and save as default in config.yaml
/model aitherzeal-35b --once     # Use local GPU for the next turn only
/model --refresh                 # Re-fetch live model lists from all providers
```

### Multi-Session 3-Pane Cockpit
```text
/cockpit                         # Open 3-pane Workstation Cockpit (local + mesh nodes)
/resume                          # Browse and resume previous sessions
/resume 1,2                      # Resume multiple sessions side-by-side
/branch                          # Fork the current conversation into a new branch
Ctrl+P                           # Open fuzzy command palette
```

### Code Safety, Context & Skills
```text
/diff                            # Review workspace file diffs
/rollback                        # Restore a prior checkpoint
/ctx                             # Inspect context token usage
/compress                        # Compact long conversation history
/tools                           # Enable/disable active toolsets
/skills                          # Browse and invoke installed skills
/mcp                             # Configure MCP servers
/posture                         # Live GPU VRAM, active models & lease status
```

---

## Step 4 — Discovering & Acquiring Plugins + Agent / Skill / Tool Packs

### A. `awsh-tui` Plugins (Model Providers, Connectors & Extensions)

Model providers like `google` (`google-ai-ultra` + `gemini`), messaging adapters, memory backends, and tool extensions live under `~/.aither/tui/plugins/` (or `%LOCALAPPDATA%\aither\tui\plugins\` on Windows) and hot-reload into the running gateway:

```bash
awsh plugins browse                          # Browse the entire curated plugin catalog
awsh plugins search google                   # Search by keyword (providers, memory, platforms)
awsh plugins show google                     # Inspect version, tier & declared capabilities
awsh plugins install google --enable         # Install & hot-reload from the curated catalog
awsh plugins install owner/repo --enable     # Install any compatible GitHub plugin repo
awsh plugins capabilities                    # Audit declared vs granted permissions
awsh plugins doctor                          # Validate installed plugins against runtime contracts
awsh plugins pack                            # Export/apply declarative aither-pack.yaml bundles
awsh plugins update                          # Update installed plugins
```

### B. Agent Packs, Skill Packs & Tool Packs (`adk pack` & `adk skills`)

Extend `awsh`, Aither, and the routed MCP gateway with Ed25519-signed (`awseal`) **Tool Packs**, portable `agentskills.io` **Skill Packs**, and complete **Agent Packs** from the AitherOS pack catalog (`adk pack search <query>`) and [openAW](https://www.openaw.org):

```bash
# Tool Packs & Agent Packs — canonical hyphenated slugs (e.g. opencopilot-dev, mode-engineering-team, openaw)
# Always install a pack (including mode-* packs) before enabling it:
adk pack search <query>                      # Discover packs in the catalog
adk pack install <pack-name>                 # Download & verify awseal Ed25519 signature
adk pack enable <pack-name>                  # Register tools into awsh + MCP gateway
adk pack list                                # List installed packs & status
adk pack new my-pack                         # Author your own pack (new -> validate -> build -> publish)

# Example: install and enable the Engineering Team mode pack bundle
adk pack install mode-engineering-team && adk pack enable mode-engineering-team

# Skill Packs (agentskills.io SKILL.md — auto-loaded by /skills in awsh)
adk skills search <query>                    # Search 100+ public operational skills
adk skills install <skill-name>              # Install into ~/.aither/skills
adk skills list                              # List active skills visible inside awsh
```

---

## Step 5 — Troubleshooting Cheatsheet

| Symptom | Fix |
|---|---|
| `/model` only shows `Custom endpoint` | No other provider is authenticated on this machine yet. Run `/login google` (or `awsh auth add <provider>` / `awsh model`). |
| `awsh auth status google-ai-ultra` says unknown provider | Install the curated `google` plugin: `awsh plugins install google --enable --yes-deps` (optional upstream fallback: `awsh plugins install https://github.com/NousResearch/hermes-official-plugins#google --enable --yes-deps`), or use API-key BYOK directly with `awsh auth add google --api-key <GEMINI_API_KEY>` / `awsh fusion key google`. |
| Browser didn't open during OAuth (SSH / headless) | `awsh auth add google-ai-ultra --no-browser` prints the exact URL and SSH port-forward command (`ssh -N -L <port>:127.0.0.1:<port> ...`). |
| Token expired / auth error | `awsh auth refresh <provider>` or re-run `awsh auth add <provider> --force-consent`. |
| Disconnect & revoke a Google account | `awsh auth disconnect google-ai-ultra` |
| Full health check | `awsh status --deep` and `awsh doctor` |

---

## Full Documentation

- **Web Docs:** [docs.aitherium.com/docs/awsh](https://docs.aitherium.com/docs/awsh)
- **Unified Releases:** [github.com/Aitherium/awsh/releases](https://github.com/Aitherium/awsh/releases)
- **Issues:** [github.com/Aitherium/awsh/issues](https://github.com/Aitherium/awsh/issues)
