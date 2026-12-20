# Aither CLI Reference

Live sources when anything looks stale: `aither --help`, `aither <command> --help`,
https://aitherium.io/docs/awsh/reference/cli-commands

### Global Flags

```
aither [flags] [command]        (no subcommand = interactive chat)

  --version, -V             Show version
  -z, --oneshot PROMPT      One-shot: print ONLY the final response (for scripts/pipes)
  -m MODEL  --provider P    Model/provider override for this invocation
  -t, --toolsets LIST       Comma-separated toolsets for this invocation
  --resume, -r SESSION      Resume session by ID or title
  --continue, -c [NAME]     Resume by name, or most recent session
  --worktree, -w            Isolated git worktree mode (parallel agents)
  --skills, -s SKILL        Preload skills (comma-separate or repeat)
  --profile, -p NAME        Use a named profile
  --yolo                    Skip dangerous command approval
  --tui / --cli             Force the Ink TUI / classic REPL
  --ignore-rules            Skip AGENTS.md/SOUL.md/memory/skill injection
  --safe-mode               Disable ALL customizations (troubleshooting)
  --pass-session-id         Include session ID in system prompt
```

### Chat

```
aither chat [flags]
  -q, --query TEXT          Single query, non-interactive
  --image PATH              Attach a local image to a single query
  -Q, --quiet               Suppress banner, spinner, tool previews
  --checkpoints             Enable filesystem checkpoints (/rollback)
  --max-turns N             Cap tool-calling iterations
  --source TAG              Session source tag (default: cli)
```
(plus the global flags above)

### Configuration

```
aither setup [section]      Wizard (model|tts|terminal|gateway|tools|agent)
aither model                Interactive model/provider picker
aither fallback [add|remove|list]  Fallback provider chain
aither config [show|edit|get|set|unset|path|env-path|check|migrate]
aither login / logout       OAuth sign-in / clear stored auth
aither doctor [--fix]       Check dependencies and config
aither status [--full]      Component summary (--full: every section)
```

### Tools & Skills

```
aither tools [list|enable NAME|disable NAME]   Per-platform toolsets (curses UI with no args)

aither skills list|browse|search QUERY|inspect ID
aither skills install ID    Hub identifier OR a direct https://…/SKILL.md URL
aither skills config        Enable/disable skills per platform
aither skills check|update|uninstall|publish PATH
aither skills tap add REPO  Add a GitHub repo as a skill source
aither bundles              Skill bundles (one /<name> alias loads several skills)
```

### MCP Servers

```
aither mcp add NAME (--url or --command) | remove | list | test NAME
aither mcp add NAME --url URL --auth oauth   Remote server with OAuth sign-in
aither mcp configure NAME             Toggle tool selection
aither mcp-serve                      Run Aither as an MCP server (mcp-serve plugin)
```
Details (transport, tool discovery): `references/native-mcp.md`.

### Gateway (Messaging Platforms)

```
aither gateway run|install|start|stop|restart|status|setup
```

20+ platforms: Telegram, Discord, Slack, WhatsApp (Baileys + Business Cloud API), iMessage (Photon — `aither photon setup`), Signal, Email, SMS, Matrix, Mattermost, Teams, LINE, SimpleX, ntfy, Google Chat, Home Assistant, DingTalk, Feishu, WeCom, Weixin, API Server, Webhooks. Open WebUI connects via the API Server adapter. Most adapters ship under `plugins/platforms/`.
Docs: https://aitherium.io/docs/awsh/user-guide/messaging/

### Sessions

```
aither sessions list|browse|rename ID TITLE|delete ID|export OUT|prune|stats
```

### Cron / Webhooks

```
aither cron list|create SCHED|edit ID|pause|resume|run ID|remove|status
    Schedules: '30m', 'every 2h', '0 9 * * *', ISO timestamp
aither webhook subscribe NAME|list|remove NAME|test NAME
```
Webhook payloads/routes: `references/webhooks.md`.

### Profiles

```
aither profile list|create NAME (--clone|--clone-all|--clone-from)|use|show|delete
aither profile rename A B | alias NAME | export NAME | import FILE
aither profile migrate-identity A B   Retry a completed rename's session/routing identity migration
```

### Credentials & Pools

```
aither auth                 Interactive credential manager
aither auth add [PROVIDER]  Add OAuth or API-key credential (nous, openai-codex, qwen-oauth, …)
aither auth list|remove P IDX|reset PROVIDER|status
```
Multiple credentials per provider form a pool that rotates automatically and skips exhausted keys.

### Other

```
aither desktop / gui        Native desktop app
aither dashboard            Web admin panel + embedded chat (--stop / --status)
aither proxy                OpenAI-compatible local proxy backed by an OAuth provider
aither portal               Quick setup / sign in via Nous Portal
aither kanban <verb>        Multi-agent work-queue board
aither project              Named multi-folder workspaces (see references/projects-and-folders.md)
aither skin list|use|set    Switch/tweak skins (see references/themes.md)
aither pets <verb>          Pet mascots (see references/petdex.md)
aither memory setup|status|off|reset   Memory provider
aither secrets bitwarden|onepassword   External secret stores
aither moa                  Mixture-of-Agents slots
aither hooks / security / backup / import / checkpoints / console
aither logs [-f] [errors]   View agent/error logs
aither send                 One-off message through a gateway platform
aither pairing / plugins / insights / journey / computer-use
aither acp                  ACP server (IDE integration)
aither completion bash|zsh|fish
aither update / uninstall
```

Plugin- and provider-supplied subcommands (e.g. `aither photon setup`) only appear once their plugin is installed/active. Importing from OpenClaw, Claude Code, Codex CLI or Cursor (`aither import-agent <agent>`, plus the older `aither claw migrate|cleanup`) comes from the `agent-importers` plugin; a fresh `aither setup` that finds one of those agents offers to install it.

### Where to Find Things

| Looking for... | Location |
|---|---|
| Config options | `aither config edit` · [Configuration docs](https://aitherium.io/docs/awsh/user-guide/configuration) |
| Tools / toolsets | `aither tools list` · [Tools reference](https://aitherium.io/docs/awsh/reference/tools-reference) |
| Skills catalog | `aither skills browse` · [Skills catalog](https://aitherium.io/docs/awsh/reference/skills-catalog) |
| Provider setup | `aither model` · [Providers guide](https://aitherium.io/docs/awsh/integrations/providers) |
| Env variables | `aither config env-path` · [Env vars reference](https://aitherium.io/docs/awsh/reference/environment-variables) |
| Gateway logs | `~/.aither/logs/gateway.log` (or `aither logs`) |
| Sessions | `aither sessions browse` (reads state.db) |
