# `awsh` 5-Minute Quickstart (v4.6.7+, MIT)

Get running with `awsh` / `aither` in five minutes using verified v4 CLI commands. If you have not installed `awsh-tui` yet, start with [installation.md](installation.md).

---

## 1. Launch Interactive Mode or Run a One-Shot Query

```bash
# Full-screen 3-pane OpenTUI (default)
aither               # or: awsh

# Classic line-mode terminal REPL
awsh --cli

# One-shot scripted prompt (exits after answering)
awsh -z "explain EADDRINUSE on 127.0.0.1:8001"

# Pipe stdin into a one-shot query
git diff | awsh chat --query-file - --oneshot
```

---

## 2. Connect a Provider (Zero-GPU BYOK, Local Endpoint, or OAuth)

### Zero-GPU BYOK (Claude, OpenAI, Gemini, DeepSeek, OpenRouter)

```bash
awsh preset use byok-starter
awsh fusion key anthropic      # or: openai | google | deepseek | openrouter
awsh preset show byok-starter  # verifies masked 0600 keys in ~/.aither/provider_keys.json
```

### Direct OpenAI-Compatible Endpoint Override (`--base-url` / `--api-key`)

Connect straight to Ollama, llama.cpp, vLLM, LM Studio, or any OpenAI-compatible server without modifying `config.yaml`:

```bash
awsh --base-url http://127.0.0.1:8000/v1 --model <model-id>
# With an explicit bearer key (never persisted to disk):
awsh --base-url https://api.example.com/v1 --api-key "$API_KEY" --model <model-id>
```

### Interactive Provider & Local GPU Discovery

```bash
awsh model
```

### Google Gemini / Google AI Ultra

- **Gemini API key (zero plugins required):** `awsh auth add google --api-key <GEMINI_API_KEY>` (or `awsh fusion key google`)
- **Google AI Ultra OAuth subscription:** install the optional `google` plugin first, then sign in:
  ```bash
  awsh plugins install google --enable --yes-deps
  awsh auth add google-ai-ultra
  ```

---

## 3. Connect Your Aitherium Account (Optional)

Link this machine to Aitherium Cloud (`https://api.aitherium.com/v1` / `https://mcp.aitherium.com`) via RFC 8628 device flow:

```bash
aither setup connect
```

Credentials are stored with `0600` permissions in `~/.aither/auth.json` (active profile resolved in priority order: `active_profile` -> `portal` -> `cloud` -> `local` -> URL-keyed profiles).

---

## 4. Activate a Task Engineering Mode & Packs

```bash
# Browse and activate a Task Engineering operating mode
awsh mode list
awsh mode use engineering-team --preset byok-starter --apply-mcp

# Install before enabling adk pack bundles (canonical hyphenated slugs)
adk pack install mode-engineering-team && adk pack enable mode-engineering-team
adk pack install opencopilot-dev && adk pack enable opencopilot-dev

# Or have awsh install & enable the mode's pack automatically when `adk` is on PATH:
awsh mode use engineering-team --preset byok-starter --apply-pack
```

---

## 5. Resume Sessions & Run Diagnostics

```bash
awsh -c                        # continue the most recent session
awsh --resume latest           # resume by session id or 'latest'
awsh status                    # active model, mode, BYOK readiness & MCP surfaces
awsh doctor                    # audit config (~/.aither/tui/config.yaml), permissions & tools
awsh --version
```

---

## Next Steps

- **Full TUI & Slash-Command Walkthrough:** [TUI_QUICKSTART.md](TUI_QUICKSTART.md)
- **Installation & Source Builds:** [installation.md](installation.md)
- **Web Documentation:** [docs.aitherium.com/docs/awsh](https://docs.aitherium.com/docs/awsh)
- **Issues & Bug Reports:** [github.com/Aitherium/awsh/issues](https://github.com/Aitherium/awsh/issues)
