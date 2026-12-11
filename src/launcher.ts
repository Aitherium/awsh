#!/usr/bin/env node
/**
 * Unified front-door launcher for `@aitherium/awsh` (3.0.0+).
 *
 * - `aither` / `awsh` launch the full Aither TUI (`awsh-tui`, MIT) by default,
 *   auto-bootstrapping via `uv tool install awsh-tui` (with automatic GitHub
 *   Release / git fallback) on first run, and falling back cleanly to the
 *   minimal Node cockpit (`aither-shell`) when `--lite` is passed, when
 *   running non-interactive CLI subcommands (`init`, `-c`, `-f`, etc.), or
 *   when Python/`uv` is unavailable.
 * - `aither-shell` invokes `dist/main.js` directly.
 */
import { existsSync, realpathSync } from 'fs';
import { homedir } from 'os';
import { basename, delimiter, join, resolve } from 'path';
import { spawnSync } from 'child_process';
import { fileURLToPath } from 'url';

export const AWSH_TUI_RELEASES_API =
  'https://api.github.com/repos/Aitherium/awsh-tui/releases/latest';

export const AWSH_TUI_WHEEL_FALLBACK_URL =
  'https://github.com/Aitherium/awsh-tui/releases/download/v3.0.0/awsh_tui-3.0.0-py3-none-any.whl';

export interface ResolveWheelOptions {
  env?: NodeJS.ProcessEnv;
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  apiUrl?: string;
}

export async function resolveLatestWheelUrl(
  options: ResolveWheelOptions = {},
): Promise<string> {
  const env = options.env ?? process.env;
  const override = (env.AITHER_TUI_WHEEL_URL || '').trim();
  if (override) return override;

  const fetchImpl = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchImpl !== 'function') return AWSH_TUI_WHEEL_FALLBACK_URL;

  const apiUrl = options.apiUrl ?? AWSH_TUI_RELEASES_API;
  const timeoutMs = options.timeoutMs ?? 5000;

  try {
    const res = await fetchImpl(apiUrl, {
      headers: {
        Accept: 'application/vnd.github+json',
        'User-Agent': 'aitherium-awsh',
      },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return AWSH_TUI_WHEEL_FALLBACK_URL;

    const data = (await res.json()) as {
      assets?: Array<{ name?: string; browser_download_url?: string }>;
    };
    const assets = Array.isArray(data?.assets) ? data.assets : [];
    const preferred =
      assets.find(
        (a) =>
          typeof a?.name === 'string' &&
          a.name.startsWith('awsh_tui-') &&
          a.name.endsWith('.whl') &&
          typeof a.browser_download_url === 'string' &&
          a.browser_download_url.startsWith('https://'),
      ) ||
      assets.find(
        (a) =>
          typeof a?.name === 'string' &&
          a.name.endsWith('.whl') &&
          typeof a.browser_download_url === 'string' &&
          a.browser_download_url.startsWith('https://'),
      );
    if (preferred?.browser_download_url) {
      return preferred.browser_download_url;
    }
  } catch {
    // Offline, timed out, or rate-limited — fall back cleanly.
  }
  return AWSH_TUI_WHEEL_FALLBACK_URL;
}

const LITE_SUBCOMMANDS = new Set([
  'init',
  'status',
  'doctor',
  'login',
  'logout',
  'whoami',
  'daemon',
  'serve',
  'completion',
  'help',
]);

const LITE_FLAGS = new Set([
  '--lite',
  '--legacy',
  '-c',
  '--command',
  '-f',
  '--forge',
  '-v',
  '--version',
  '-h',
  '--help',
]);

export function shouldUseLiteMode(
  argv: string[],
  env: NodeJS.ProcessEnv = process.env,
  isTTY: boolean = Boolean(process.stdin.isTTY),
): boolean {
  if (argv.includes('--tui')) return false;
  const liteEnv = (env.AITHER_SHELL_LITE || '').trim().toLowerCase();
  if (liteEnv === '1' || liteEnv === 'true' || liteEnv === 'yes') return true;
  if (argv.some((a) => LITE_FLAGS.has(a))) return true;
  const firstPositional = argv.find((a) => !a.startsWith('-'));
  if (firstPositional && LITE_SUBCOMMANDS.has(firstPositional)) return true;
  if (!isTTY) return true;
  return false;
}

export function stripLauncherFlags(argv: string[]): string[] {
  return argv.filter((a) => a !== '--lite' && a !== '--legacy' && a !== '--tui');
}

export function isOwnLauncherBinary(candidatePath: string, selfPath: string): boolean {
  try {
    const cReal = realpathSync(candidatePath);
    const sReal = realpathSync(selfPath);
    if (cReal === sReal) return true;
  } catch {
    if (resolve(candidatePath) === resolve(selfPath)) return true;
  }
  const norm = candidatePath.replace(/\\/g, '/').toLowerCase();
  const base = norm.split('/').pop() || '';
  // Never recurse into npm's own `awsh` / `aither` shims
  if (base === 'awsh' || base === 'awsh.cmd' || base === 'awsh.ps1' || base === 'aither' || base === 'aither.cmd' || base === 'aither.ps1') {
    if (norm.includes('/npm/') || norm.includes('/node_modules/')) return true;
  }
  return false;
}

export function findExecutableOnPath(
  names: string[],
  pathEnv: string = process.env.PATH || '',
  platform: NodeJS.Platform = process.platform,
  selfPath: string = '',
): string | null {
  const dirs = pathEnv.split(delimiter).filter(Boolean);
  const exts = platform === 'win32' ? ['.exe', '.cmd', '.bat', ''] : [''];
  for (const dir of dirs) {
    for (const name of names) {
      for (const ext of exts) {
        const cand = join(dir, name.endsWith(ext) ? name : `${name}${ext}`);
        if (existsSync(cand)) {
          if (selfPath && isOwnLauncherBinary(cand, selfPath)) continue;
          return cand;
        }
      }
    }
  }
  return null;
}

export function findInstalledTui(
  env: NodeJS.ProcessEnv = process.env,
  home: string = homedir(),
  platform: NodeJS.Platform = process.platform,
  selfPath: string = '',
): string | null {
  const explicit = (env.AITHER_TUI_BIN || '').trim();
  if (explicit && existsSync(explicit)) return explicit;

  const isWin = platform === 'win32';
  const venvCandidates = isWin
    ? [
        join(home, '.local', 'share', 'awsh-tui', '.venv', 'Scripts', 'aither-tui.exe'),
        join(home, '.local', 'share', 'awsh-tui', '.venv', 'Scripts', 'awsh.exe'),
        join(home, '.local', 'bin', 'aither-tui.exe'),
      ]
    : [
        join(home, '.local', 'bin', 'aither-tui'),
        join(home, '.local', 'share', 'awsh-tui', '.venv', 'bin', 'aither-tui'),
        join(home, '.local', 'share', 'awsh-tui', '.venv', 'bin', 'awsh'),
      ];

  for (const cand of venvCandidates) {
    if (existsSync(cand) && (!selfPath || !isOwnLauncherBinary(cand, selfPath))) {
      return cand;
    }
  }

  return findExecutableOnPath(['aither-tui'], env.PATH || '', platform, selfPath);
}

async function bootstrapWithUv(uvBin: string): Promise<boolean> {
  const pkgSpec = (process.env.AITHER_TUI_PACKAGE || 'awsh-tui').trim();
  console.error(`[awsh] Bootstrapping Aither TUI (${pkgSpec}) via uv...`);
  const pypiAttempt = spawnSync(uvBin, ['tool', 'install', pkgSpec], {
    stdio: 'inherit',
  });
  if (pypiAttempt.status === 0) return true;

  const fallbackSpec = await resolveLatestWheelUrl();
  console.error(`[awsh] Installing from ${fallbackSpec}...`);
  const fallbackAttempt = spawnSync(uvBin, ['tool', 'install', '--from', fallbackSpec, 'awsh-tui'], {
    stdio: 'inherit',
  });
  return fallbackAttempt.status === 0;
}

async function runLiteShell(argv: string[]): Promise<void> {
  process.argv = [process.argv[0], process.argv[1], ...stripLauncherFlags(argv)];
  await import('./main.js');
}

export async function runLauncher(argv: string[] = process.argv.slice(2)): Promise<void> {
  if (shouldUseLiteMode(argv, process.env, Boolean(process.stdin.isTTY))) {
    await runLiteShell(argv);
    return;
  }

  const selfPath = fileURLToPath(import.meta.url);
  let tuiBin = findInstalledTui(process.env, homedir(), process.platform, selfPath);

  if (!tuiBin && process.env.AITHER_TUI_NO_BOOTSTRAP !== '1') {
    const uvBin = findExecutableOnPath(['uv'], process.env.PATH || '', process.platform);
    if (uvBin && (await bootstrapWithUv(uvBin))) {
      tuiBin = findInstalledTui(process.env, homedir(), process.platform, selfPath);
    }
  }

  if (tuiBin) {
    const passArgs = stripLauncherFlags(argv);
    const res = spawnSync(tuiBin, passArgs, { stdio: 'inherit' });
    if (res.error) {
      console.error(`[awsh] Failed to launch ${tuiBin}: ${res.error.message}`);
    } else {
      process.exit(res.status ?? 0);
    }
  }

  console.error('[awsh] Aither TUI unavailable (install uv from https://astral.sh/uv for full TUI); starting minimal aither-shell (--lite)...');
  await runLiteShell(argv);
}

const isDirectRun = (() => {
  try {
    const self = realpathSync(fileURLToPath(import.meta.url));
    const entry = process.argv[1] ? realpathSync(process.argv[1]) : '';
    return self === entry;
  } catch {
    return true;
  }
})();

if (isDirectRun) {
  runLauncher().catch((err) => {
    console.error(`[awsh] Launcher error: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(1);
  });
}
