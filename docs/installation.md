# Installing `awsh` (`awsh-tui`)

`awsh` is the **MIT-licensed** AitherOS interactive AI agent shell and 3-pane OpenTUI cockpit (`Aitherium/awsh`, [LICENSE](../LICENSE)). Installing `awsh-tui` provides four CLI entrypoints: `aither`, `awsh`, `aither-tui`, and `aither-acp`.

---

## 1. One-Line Installer (Recommended)

Installs `uv` (if needed) and `awsh-tui` with the bundled OpenTUI runtime.

**macOS / Linux / WSL2 / Pixel Terminal:**

```bash
curl -fsSL https://a30.sh/awsh | sh
export PATH="$HOME/.local/bin:$PATH"   # required in the current shell if ~/.local/bin is not yet on PATH
aither --version
```

**Windows (native PowerShell — no WSL required):**

```powershell
irm https://a30.run/awsh | iex
aither --version
```

---

## 2. Python / `uv` (`awsh-tui` on PyPI)

Requires Python **3.11–3.14** (`uv` downloads and manages Python automatically):

```bash
uv tool install awsh-tui
export PATH="$HOME/.local/bin:$PATH"   # or open a new shell
aither --version
```

Or with `pip` inside a virtual environment:

```bash
pip install awsh-tui
```

> **Warning — PyPI package name collision:** Always install **`awsh-tui`**. **Do not run `pip install awsh`** — the unscoped `awsh` package on PyPI is an unrelated third-party AWS EC2 SSH tool.

---

## 3. npm Front-Door Launcher (`@aitherium/awsh`)

Requires Node.js >= 18. Installs a thin, MIT-licensed Node launcher (`awsh`, `aither`, `aither-tui`) that locates or auto-bootstraps `awsh-tui` via `uv`:

```bash
npm i -g @aitherium/awsh
awsh --launcher-version
awsh                  # launches the 3-pane OpenTUI (auto-bootstraps via uv if missing)
awsh --cli            # classic terminal REPL mode
awsh --upgrade        # upgrade the underlying awsh-tui runtime via uv
```

---

## 4. Building & Running from Source (Contributors & `main` Features)

> **Release alignment note (`v4.6.7` vs `main`):** Tagged releases on PyPI (`awsh-tui==4.6.7`) and npm (`@aitherium/awsh@4.6.7`) track `v4.6.7`, while `main` includes newer unreleased commits (including `awsh mode`, `byok-starter`, `awsh mcp snippet`, and `awsh auth switch`). To install straight from `main`:
>
> ```bash
> uv tool install --force "git+https://github.com/Aitherium/awsh.git"
> ```

**Full PM-managed contributor checkout (Python + OpenTUI / Node + pnpm):**

```bash
# macOS / Linux / WSL2
git clone https://github.com/Aitherium/awsh.git && cd awsh
./setup-aither.sh
source ./activate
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

**Lightweight Python-only dev environment (Python 3.11–3.14):**

```bash
uv venv --python ">=3.11,<3.15" .venv
uv pip install --python .venv/bin/python -e . pytest pytest-asyncio
```

---

## 5. Upgrading, Diagnostics & Next Steps

- Upgrade installed runtime: `aither update` (or `uv tool upgrade awsh-tui`, or `awsh --upgrade` via npm launcher)
- Verify environment health: `awsh status` and `awsh doctor`
- Continue to the **[5-Minute Quickstart](quickstart.md)** or **[TUI Setup & Provider Tutorial](TUI_QUICKSTART.md)**
- Report issues at **[github.com/Aitherium/awsh/issues](https://github.com/Aitherium/awsh/issues)**
- License: **MIT** ([LICENSE](../LICENSE))
