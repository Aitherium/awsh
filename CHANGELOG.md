# Changelog

All notable changes to `@aitherium/awsh` are documented here.

## [4.4.2] — 2026-12-17

- Lockstep release synced automatically with **`awsh-tui 4.4.2`** (`https://github.com/Aitherium/awsh-tui/releases/tag/v4.4.2`), updating standalone binaries, mirrored wheel/sdist assets, and `@aitherium/awsh` on npm.

## [4.4.1] — 2026-12-17

- Lockstep release synced automatically with **`awsh-tui 4.4.1`** (`https://github.com/Aitherium/awsh-tui/releases/tag/v4.4.1`), updating standalone binaries, mirrored wheel/sdist assets, and `@aitherium/awsh` on npm.

## [4.4.0] — 2026-12-15

- Lockstep release synced automatically with **`awsh-tui 4.4.0`** (`https://github.com/Aitherium/awsh-tui/releases/tag/v4.4.0`), updating standalone binaries, mirrored wheel/sdist assets, and `@aitherium/awsh` on npm.

## [4.3.0] — 2026-12-14

- Lockstep release synced automatically with **`awsh-tui 4.3.0`** (`https://github.com/Aitherium/awsh-tui/releases/tag/v4.3.0`), updating standalone binaries, mirrored wheel/sdist assets, and `@aitherium/awsh` on npm.

## [4.2.0] — 2026-12-12

Aligned with **`awsh-tui 4.2.0`** and **`awdk 4.2.5`** so `Aitherium/awsh`, `@aitherium/awsh` (npm), `awsh-tui` (PyPI), `a30.sh/awsh`, and `a30.run/awsh` all ship the unified **v4.2.0** release.

### Highlights
- **Aitherium-first providers & 3-pane single-tab cockpit (`awsh-tui 4.2.0`)**: default launcher now resolves the latest `awsh-tui` wheel dynamically with `v4.2.0` fallback, bringing single-tab multi-session management, `/resume` multi-session support, live `awdesk` sync, and clean PTY sizing (`rows`/`cols` + `COLORTERM=truecolor` via `awdk 4.2.5`).
- **Wave 0 P0 security fixes (closes #3)**:
  - Removed `execSync(art.retrieve_cmd)` remote command execution fallback from `/get`.
  - Added strict `resolveSafeArtifactPath()` confinement (`src/artifact-path.ts`) so server-supplied artifact filenames cannot traverse outside the destination directory, and stripped control characters from OSC 8 terminal hyperlinks.
  - Removed global `NODE_TLS_REJECT_UNAUTHORIZED='0'` startup mutation from `src/main.ts` so public endpoints (`api.aitherium.com`, `idp.aitherium.com`) and spawned child processes keep strict certificate verification.

## [3.0.1] — 2026-12-11
- Dynamic GitHub Releases latest-wheel resolution for `awsh-tui`, gated legacy unscoped npm aliases behind opt-in input.

## [3.0.0] — 2026-12-11
- Unified `@aitherium/awsh` front-door launcher (`awsh` / `aither` → `awsh-tui` by default, `--lite` → standalone `aither-shell` cockpit).

## [2.0.0] — 2026-11-25

Paired with **`awdk 4.0.0`** — overhauled as a daily-driver multi-harness terminal cockpit with proper terminal avatars back and working out of the box.

### Terminal Avatars Overhaul
- **Multi-protocol native terminal graphics engine (`src/tui/terminal-graphics.ts`)**: auto-detects and renders **Kitty Graphics Protocol** (Kitty, Ghostty, WezTerm), **iTerm2 Inline Images** (OSC 1337), **Sixel Graphics** (Windows Terminal 1.22+, foot, mlterm, Contour, Mintty), and crisp **area-averaged 24-bit half-block** fallback (universal, tmux/SSH safe). Zero external dependencies.
- **Fixed 50% vertical portrait clipping bug in `portrait.ts`**: replaced doubled `scaleY * 2` nearest-neighbor sampling with premultiplied-alpha box-filter area averaging across every cell's top and bottom halves, plus full 8-bit PNG color-type decoding (greyscale, RGB, palette, grey+alpha, RGBA).
- **Smart portrait bust framing**: automatically trims transparent headroom and frames head & shoulders (`bust`, switchable to `full`) so faces are crisp and expressive at 16–32 terminal columns.
- **Bundled avatar packs ship inside npm (`assets-bundled/`, 1.71 MB for 5 animated characters)**: `aither`, `blob`, `bun`, `bunny`, and `pip` now work out of the box on every `npm i -g @aitherium/awsh` install — plus `~/.aither/avatars/<name>-portrait/` for custom avatars and `awdesk` `cast.json` sync.
- **Fixed TUI avatar docking geometry (`screen.ts`)**: docked portraits now start on row 2 (never overwriting the top status bar), reserve columns from `output` when `trace` is hidden (never overlapping chat text), pause cleanly behind open overlays/pickers, clear Kitty image IDs cleanly on hide/detach, and display a live `✦ <name> · <emotion>` caption underneath.
- **New `awsh avatar` CLI & upgraded `/avatar` slash command**: `awsh avatar [show|list|use|protocol|crop|demo|sync]` and `/avatar protocol|crop|mood|sync`.

### Daily-Driver Cockpit & `awdk 4.0` Pairing
- **`awsh up` / `awsh harness up`**: one-command local harness bootstrap paired with `adk harness up` (`hookd`, `awsh` :8362, `aw-hub`, Antigravity & Claude Code wiring) plus avatar/graphics readiness summary.
- **`awsh antigravity`**: first-class 2-way Google Antigravity bridge (`setup`, `doctor`, `sessions`, `spawn`, `steer`).
- **Multi-harness `awsh agent`**: `--harness <antigravity|claude|codex|gemini|aider|opencode|adk>` (no longer hardcoded to Claude Code), fairy-colored headers, plus `/harness` and `/avatar` inside the agent REPL.
- **Interactive Sessions Cockpit (`Ctrl+S`)**: press `i` inside the live cockpit to `steer <n> <msg>`, `focus <n>`, `new <harness> [title]`, or `kill <n>` without leaving the view.
- **Updated docs & `--help`**: accurate TUI-default documentation, unified `@aitherium/awsh` package name.
