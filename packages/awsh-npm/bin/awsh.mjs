#!/usr/bin/env node
/**
 * Thin MIT npm launcher for `@aitherium/awsh`.
 *
 * Locates the native `aither` / `awsh` executable installed by `uv tool install awsh-tui`
 * (bootstrapping `uv` and `awsh-tui` automatically on first run if absent) and hands
 * control directly to it with inherited stdio and exit code.
 */
import { spawnSync } from 'node:child_process';
import {
  accessSync,
  constants as fsConstants,
  existsSync,
  readFileSync,
  realpathSync,
  statSync,
} from 'node:fs';
import { constants as osConstants, homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const RELEASES_API_URL =
  'https://api.github.com/repos/Aitherium/awsh/releases/latest';

export const WHEEL_FALLBACK_URL =
  'https://github.com/Aitherium/awsh/releases/download/v4.6.9/awsh_tui-4.6.9-py3-none-any.whl';

export const LAUNCHER_DEPTH_ENV = 'AWSH_NPM_LAUNCHER_DEPTH';
export const MAX_LAUNCHER_DEPTH = 1;

const MAX_SHIM_INSPECT_BYTES = 8192;

function readPackageVersion() {
  try {
    const pkgPath = resolve(dirname(fileURLToPath(import.meta.url)), '..', 'package.json');
    return JSON.parse(readFileSync(pkgPath, 'utf8')).version || '0.0.0';
  } catch {
    return '0.0.0';
  }
}

export function safeRealpath(p) {
  try {
    return realpathSync(p);
  } catch {
    return resolve(p);
  }
}

function delimiterForPlatform(platform = process.platform) {
  return platform === 'win32' ? ';' : ':';
}

export function sanitizeChildEnv(
  env = process.env,
  existsFnOrOpts = existsSync,
  pathDelimiter,
  platform = process.platform,
) {
  let existsFn = existsSync;
  let effectivePlatform = platform;
  let effectiveDelimiter = pathDelimiter;
  if (typeof existsFnOrOpts === 'function') {
    existsFn = existsFnOrOpts;
  } else if (existsFnOrOpts && typeof existsFnOrOpts === 'object') {
    existsFn = existsFnOrOpts.existsFn ?? existsSync;
    effectivePlatform = existsFnOrOpts.platform ?? platform;
    effectiveDelimiter = existsFnOrOpts.pathDelimiter ?? pathDelimiter;
  }
  const delim = effectiveDelimiter ?? delimiterForPlatform(effectivePlatform);

  const next = { ...env };
  const raw = next.PYTHONPATH;
  if (typeof raw === 'string' && raw.length > 0) {
    const kept = [];
    for (const part of raw.split(delim)) {
      const trimmed = part.trim();
      if (!trimmed) continue;
      const hasStandaloneFile = existsFn(join(trimmed, 'aither_cli.py'));
      const hasPackageInit = existsFn(join(trimmed, 'aither_cli', '__init__.py'));
      if (hasStandaloneFile && !hasPackageInit) {
        continue;
      }
      kept.push(trimmed);
    }
    if (kept.length > 0) {
      next.PYTHONPATH = kept.join(delim);
    } else {
      delete next.PYTHONPATH;
    }
  }
  return next;
}

export function candidateBinaryDirs(
  env = process.env,
  home = homedir(),
  platform = process.platform,
  pathDelimiter,
) {
  const effectiveDelimiter = pathDelimiter ?? delimiterForPlatform(platform);
  const dirs = [];
  const seen = new Set();
  const add = (d) => {
    if (!d) return;
    const norm = resolve(d);
    const key = platform === 'win32' ? norm.toLowerCase() : norm;
    if (!seen.has(key)) {
      seen.add(key);
      dirs.push(norm);
    }
  };
  if (env.AITHER_BIN_DIR) add(env.AITHER_BIN_DIR);
  if (env.UV_TOOL_BIN_DIR) add(env.UV_TOOL_BIN_DIR);
  if (env.XDG_BIN_HOME) add(env.XDG_BIN_HOME);
  add(join(home, '.local', 'bin'));
  if (platform === 'win32') {
    if (env.USERPROFILE) add(join(env.USERPROFILE, '.local', 'bin'));
    if (env.LOCALAPPDATA) add(join(env.LOCALAPPDATA, 'uv', 'bin'));
  }
  const pathVal = env.PATH || env.Path || '';
  for (const part of pathVal.split(effectiveDelimiter)) {
    if (part.trim()) add(part.trim());
  }
  return dirs;
}

export function isLauncherShimPath(
  candidate,
  candReal,
  { selfReal = '', readFileFn = readFileSync, statFn = statSync } = {},
) {
  if (selfReal && candReal === selfReal) return true;

  const normCand = String(candidate || '').replace(/\\/g, '/').toLowerCase();
  const normReal = String(candReal || '').replace(/\\/g, '/').toLowerCase();

  for (const p of [normCand, normReal]) {
    if (
      p.includes('/node_modules/@aitherium/awsh/') ||
      p.endsWith('/packages/awsh-npm/bin/awsh.mjs') ||
      p.endsWith('/bin/awsh.mjs') ||
      p.includes('/.volta/bin/') ||
      p.includes('/volta/bin/') ||
      p.includes('/.local/share/pnpm/') ||
      p.includes('/pnpm/') ||
      p.includes('/.fnm/') ||
      p.includes('/fnm_multishells/')
    ) {
      return true;
    }
  }

  // Inspect small wrapper scripts (e.g., pnpm/npm/asdf/mise/Windows shims) for self-references.
  try {
    const inspectPath = candReal || candidate;
    if (typeof statFn === 'function') {
      const st = statFn(inspectPath);
      if (st && typeof st.size === 'number' && st.size > MAX_SHIM_INSPECT_BYTES) {
        return false;
      }
    }
    if (typeof readFileFn === 'function') {
      const head = String(readFileFn(inspectPath, 'utf8')).slice(0, MAX_SHIM_INSPECT_BYTES);
      if (!head.includes('\0') && (head.includes('@aitherium/awsh') || head.includes('awsh.mjs'))) {
        return true;
      }
    }
  } catch {
    // Non-readable or synthetic path in unit tests — treat as non-shim unless path matched above.
  }

  return false;
}

export function isExecutableFile(
  candidate,
  { statFn = statSync, accessFn = accessSync, platform = process.platform } = {},
) {
  try {
    const st = statFn(candidate);
    if (!st || typeof st.isFile !== 'function' || !st.isFile()) return false;
    if (platform !== 'win32') {
      accessFn(candidate, fsConstants.X_OK);
    }
    return true;
  } catch {
    return false;
  }
}

export function findRealAitherBinary({
  selfPath = fileURLToPath(import.meta.url),
  env = process.env,
  home = homedir(),
  platform = process.platform,
  pathDelimiter,
  existsFn = existsSync,
  realpathFn = safeRealpath,
  readFileFn = readFileSync,
  statFn = statSync,
  accessFn = accessSync,
} = {}) {
  const effectiveDelimiter = pathDelimiter ?? delimiterForPlatform(platform);
  const selfReal = realpathFn(selfPath);
  const names =
    platform === 'win32'
      ? ['aither.exe', 'aither-tui.exe', 'awsh.exe']
      : ['aither', 'aither-tui', 'awsh'];

  for (const dir of candidateBinaryDirs(env, home, platform, effectiveDelimiter)) {
    for (const name of names) {
      const candidate = join(dir, name);
      if (!existsFn(candidate)) continue;
      if (!isExecutableFile(candidate, { statFn, accessFn, platform })) continue;
      const candReal = realpathFn(candidate);
      if (isLauncherShimPath(candidate, candReal, { selfReal, readFileFn, statFn })) {
        continue;
      }
      return candidate;
    }
  }
  return null;
}

export async function resolveLatestWheelUrl({
  env = process.env,
  fetchImpl = globalThis.fetch,
  apiUrl = RELEASES_API_URL,
  timeoutMs = 5000,
} = {}) {
  const override = (env.AITHER_TUI_WHEEL_URL || '').trim();
  if (override) return override;
  if (typeof fetchImpl !== 'function') return WHEEL_FALLBACK_URL;

  try {
    const res = await fetchImpl(apiUrl, {
      headers: {
        Accept: 'application/vnd.github+json',
        'User-Agent': 'aitherium-awsh-launcher',
      },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return WHEEL_FALLBACK_URL;
    const data = await res.json();
    const assets = Array.isArray(data?.assets) ? data.assets : [];
    const whl = assets.find(
      (a) =>
        typeof a?.name === 'string' &&
        a.name.startsWith('awsh_tui-') &&
        a.name.endsWith('.whl') &&
        typeof a?.browser_download_url === 'string' &&
        a.browser_download_url.startsWith('https://'),
    );
    if (whl?.browser_download_url) return whl.browser_download_url;
  } catch {
    // Offline or GitHub rate-limited — fall back cleanly.
  }
  return WHEEL_FALLBACK_URL;
}

function findUvBinary(env = process.env, home = homedir(), platform = process.platform) {
  const names = platform === 'win32' ? ['uv.exe', 'uv'] : ['uv'];
  const dirs = [...candidateBinaryDirs(env, home, platform)];
  const cargoBin = resolve(join(home, '.cargo', 'bin'));
  if (!dirs.includes(cargoBin)) dirs.push(cargoBin);
  for (const dir of dirs) {
    for (const name of names) {
      const cand = join(dir, name);
      if (existsSync(cand) && isExecutableFile(cand, { platform })) return cand;
    }
  }
  return null;
}

function ensureUvInstalled(platform = process.platform, env = process.env, home = homedir()) {
  const existing = findUvBinary(env, home, platform);
  if (existing) return existing;
  console.error('[awsh] Installing uv (one-time Python toolchain bootstrap)...');
  if (platform === 'win32') {
    spawnSync(
      'powershell',
      ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', 'irm https://astral.sh/uv/install.ps1 | iex'],
      { stdio: 'inherit', env },
    );
  } else {
    spawnSync('sh', ['-c', 'curl -LsSf https://astral.sh/uv/install.sh | sh'], { stdio: 'inherit', env });
  }
  return findUvBinary(env, home, platform);
}

async function installOrUpgradeRuntime({ upgrade = false, env = process.env, home = homedir(), platform = process.platform } = {}) {
  const uvBin = ensureUvInstalled(platform, env, home);
  if (!uvBin) {
    console.error('[awsh] Could not install uv automatically. Install manually from https://docs.astral.sh/uv/');
    return false;
  }
  const wheelUrl = await resolveLatestWheelUrl({ env });
  const targets = upgrade ? ['awsh-tui', wheelUrl] : [wheelUrl, 'awsh-tui'];
  for (const target of targets) {
    const args = ['tool', 'install', '--force'];
    if (target === 'awsh-tui') args.push('--upgrade');
    args.push(target);
    console.error(`[awsh] ${upgrade ? 'Upgrading' : 'Installing'} awsh-tui (${target})...`);
    const res = spawnSync(uvBin, args, { stdio: 'inherit', env });
    if (res.status === 0) return true;
  }
  return false;
}

export async function main(argv = process.argv.slice(2), opts = {}) {
  const {
    env = process.env,
    home = homedir(),
    platform = process.platform,
    spawnFn = spawnSync,
    findBinFn = () => findRealAitherBinary({ env, home, platform }),
    installFn = (installOpts) => installOrUpgradeRuntime({ ...installOpts, env, home, platform }),
    stderr = console.error,
    stdout = console.log,
  } = opts;

  if (argv.includes('--launcher-version')) {
    stdout(`@aitherium/awsh ${readPackageVersion()}`);
    return 0;
  }

  if (argv.includes('--lite')) {
    stderr(
      '[awsh] `--lite` was retired when awsh unified on v4 (awsh-tui).\n' +
        'Run `awsh` (or `aither`) for the unified OpenTUI, `awsh --cli` for the classic REPL, or `awsh --upgrade` to update.',
    );
    return 2;
  }

  const parsedDepth = Number.parseInt(String(env[LAUNCHER_DEPTH_ENV] ?? '0'), 10);
  const depth = Number.isFinite(parsedDepth) && parsedDepth > 0 ? parsedDepth : 0;
  if (depth >= MAX_LAUNCHER_DEPTH) {
    stderr(
      `[awsh] Aborting recursive launcher invocation (${LAUNCHER_DEPTH_ENV}=${depth}).\n` +
        'Install or repair the native awsh-tui binary directly:\n' +
        '  uv tool install --force awsh-tui',
    );
    return 1;
  }

  const wantsUpgrade = argv.length === 1 && (argv[0] === '--upgrade' || argv[0] === '--update');
  if (wantsUpgrade) {
    const ok = await installFn({ upgrade: true });
    return ok ? 0 : 1;
  }

  let bin = findBinFn();
  if (!bin) {
    const ok = await installFn({ upgrade: false });
    if (ok) bin = findBinFn();
  }
  if (!bin) {
    stderr(
      '[awsh] Unable to locate or install awsh-tui.\n' +
        'Run: curl -fsSL https://a30.sh/awsh | sh && export PATH="$HOME/.local/bin:$PATH"  (macOS/Linux)\n' +
        '  or: irm https://a30.run/awsh | iex                                               (Windows PowerShell)',
    );
    return 1;
  }

  const childEnv = {
    ...sanitizeChildEnv(env, { platform }),
    [LAUNCHER_DEPTH_ENV]: String(depth + 1),
  };
  const child = spawnFn(bin, argv, { stdio: 'inherit', env: childEnv });
  if (child.error) {
    stderr(`[awsh] Failed to launch ${bin}: ${child.error.message}`);
    return 1;
  }
  if (typeof child.status === 'number') {
    return child.status;
  }
  if (child.signal) {
    const sigNum = osConstants?.signals?.[child.signal];
    return typeof sigNum === 'number' && sigNum > 0 ? 128 + sigNum : 1;
  }
  return 1;
}

const isEntrypoint =
  process.argv[1] && safeRealpath(process.argv[1]) === safeRealpath(fileURLToPath(import.meta.url));

if (isEntrypoint) {
  main().then((code) => process.exit(code));
}
