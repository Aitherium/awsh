import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  LAUNCHER_DEPTH_ENV,
  MAX_LAUNCHER_DEPTH,
  WHEEL_FALLBACK_URL,
  candidateBinaryDirs,
  findRealAitherBinary,
  isLauncherShimPath,
  main,
  resolveLatestWheelUrl,
  sanitizeChildEnv,
} from '../bin/awsh.mjs';

const PKG_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');

test('package.json bin targets exist on disk', () => {
  const pkg = JSON.parse(readFileSync(join(PKG_DIR, 'package.json'), 'utf8'));
  assert.equal(pkg.name, '@aitherium/awsh');
  assert.equal(pkg.license, 'MIT');
  for (const rel of Object.values(pkg.bin || {})) {
    assert.equal(existsSync(join(PKG_DIR, rel)), true, `missing bin target: ${rel}`);
  }
});

test('resolveLatestWheelUrl picks awsh_tui wheel from GitHub release API', async () => {
  const url = await resolveLatestWheelUrl({
    env: {},
    fetchImpl: async () => ({
      ok: true,
      async json() {
        return {
          assets: [
            { name: 'SHA256SUMS', browser_download_url: 'https://example.com/SHA256SUMS' },
            {
              name: 'awsh_tui-4.6.2-py3-none-any.whl',
              browser_download_url:
                'https://github.com/Aitherium/awsh/releases/download/v4.6.2/awsh_tui-4.6.2-py3-none-any.whl',
            },
          ],
        };
      },
    }),
  });
  assert.equal(
    url,
    'https://github.com/Aitherium/awsh/releases/download/v4.6.2/awsh_tui-4.6.2-py3-none-any.whl',
  );
});

test('resolveLatestWheelUrl falls back cleanly when offline', async () => {
  const url = await resolveLatestWheelUrl({
    env: {},
    fetchImpl: async () => {
      throw new Error('offline');
    },
  });
  assert.equal(url, WHEEL_FALLBACK_URL);
});

test('findRealAitherBinary skips self symlink and resolves native binary', () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-test-'));
  try {
    const fakeSelf = join(root, 'self-awsh.mjs');
    const shimDir = join(root, 'npm-bin');
    const localBin = join(root, '.local', 'bin');
    mkdirSync(shimDir, { recursive: true });
    mkdirSync(localBin, { recursive: true });
    writeFileSync(fakeSelf, '#!/usr/bin/env node\n');
    symlinkSync(fakeSelf, join(shimDir, 'aither'));

    const realBin = join(localBin, 'aither');
    writeFileSync(realBin, '#!/bin/sh\necho ok\n');
    chmodSync(realBin, 0o755);

    const found = findRealAitherBinary({
      selfPath: fakeSelf,
      env: { PATH: shimDir },
      home: root,
      platform: 'linux',
    });
    assert.equal(found, realBin);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('WHEEL_FALLBACK_URL matches package.json version 4.6.9 and forwards unified subcommands', async () => {
  const pkg = JSON.parse(readFileSync(join(PKG_DIR, 'package.json'), 'utf8'));
  assert.equal(pkg.version, '4.6.9');
  assert.equal(WHEEL_FALLBACK_URL.includes(`/v${pkg.version}/awsh_tui-${pkg.version}-`), true);

  if (process.platform === 'win32') return;

  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-forward-'));
  const prevBinDir = process.env.AITHER_BIN_DIR;
  try {
    const binDir = join(root, 'bin');
    mkdirSync(binDir, { recursive: true });
    const outFile = join(root, 'args.json');
    const fakeBin = join(binDir, 'aither');
    writeFileSync(
      fakeBin,
      `#!/usr/bin/env node\nimport { writeFileSync } from 'node:fs';\nwriteFileSync(${JSON.stringify(outFile)}, JSON.stringify(process.argv.slice(2)));\n`,
    );
    chmodSync(fakeBin, 0o755);
    process.env.AITHER_BIN_DIR = binDir;

    for (const subcmd of ['guard', 'shield', 'router', 'fusion', 'solve', 'bricks']) {
      const code = await main([subcmd, '--json']);
      assert.equal(code, 0);
      assert.deepEqual(JSON.parse(readFileSync(outFile, 'utf8')), [subcmd, '--json']);
    }
  } finally {
    if (prevBinDir === undefined) {
      delete process.env.AITHER_BIN_DIR;
    } else {
      process.env.AITHER_BIN_DIR = prevBinDir;
    }
    rmSync(root, { recursive: true, force: true });
  }
});

test('main handles --launcher-version cleanly without spawning', async () => {
  const code = await main(['--launcher-version']);
  assert.equal(code, 0);
});

test('main rejects retired --lite flag with exit code 2 before bootstrapping', async () => {
  const errors = [];
  const code = await main(['--lite'], { stderr: (...args) => errors.push(args.join(' ')) });
  assert.equal(code, 2);
  const msg = errors.join('\n');
  assert.equal(msg.includes('--lite'), true);
  assert.equal(msg.includes('awsh-tui'), true);
});

test('candidateBinaryDirs prioritizes AITHER_BIN_DIR > UV_TOOL_BIN_DIR > XDG_BIN_HOME > ~/.local/bin > PATH', () => {
  const home = '/fake/home';
  const dirs = candidateBinaryDirs(
    {
      AITHER_BIN_DIR: '/custom/aither',
      UV_TOOL_BIN_DIR: '/custom/uv-tools',
      XDG_BIN_HOME: '/custom/xdg-bin',
      PATH: '/usr/local/bin:/usr/bin',
    },
    home,
    'linux',
  );
  assert.deepEqual(dirs.slice(0, 6), [
    resolve('/custom/aither'),
    resolve('/custom/uv-tools'),
    resolve('/custom/xdg-bin'),
    resolve(join(home, '.local', 'bin')),
    resolve('/usr/local/bin'),
    resolve('/usr/bin'),
  ]);
});

test('findRealAitherBinary skips Volta, pnpm, fnm, and @aitherium/awsh wrapper shims', () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-shims-'));
  try {
    const fakeSelf = join(root, 'self-awsh.mjs');
    const voltaBin = join(root, '.volta', 'bin');
    const pnpmBin = join(root, '.local', 'share', 'pnpm');
    const fnmBin = join(root, '.fnm', 'node-versions', 'v22', 'installation', 'bin');
    const customWrapDir = join(root, 'custom-wrap');
    const uvToolBin = join(root, 'uv-tools');

    for (const d of [voltaBin, pnpmBin, fnmBin, customWrapDir, uvToolBin]) {
      mkdirSync(d, { recursive: true });
    }
    writeFileSync(fakeSelf, '#!/usr/bin/env node\n');
    // Volta-style binary shim (not a symlink to awsh.mjs)
    writeFileSync(join(voltaBin, 'awsh'), Buffer.from([0x7f, 0x45, 0x4c, 0x46, 0x00]));
    // pnpm shell wrapper
    writeFileSync(
      join(pnpmBin, 'aither'),
      '#!/bin/sh\nexec node "$basedir/global/5/node_modules/@aitherium/awsh/bin/awsh.mjs" "$@"\n',
    );
    // fnm shim
    writeFileSync(join(fnmBin, 'aither'), '#!/bin/sh\necho fnm\n');
    // Arbitrary wrapper referencing @aitherium/awsh
    writeFileSync(
      join(customWrapDir, 'aither'),
      '#!/bin/sh\nexec node /opt/global/@aitherium/awsh/bin/awsh.mjs "$@"\n',
    );
    // Real native binary in UV_TOOL_BIN_DIR
    const realBin = join(uvToolBin, 'aither');
    writeFileSync(realBin, '#!/usr/bin/env python3\nimport awsh_entry\n');
    chmodSync(realBin, 0o755);

    assert.equal(isLauncherShimPath(join(voltaBin, 'awsh'), join(voltaBin, 'awsh')), true);
    assert.equal(isLauncherShimPath(join(pnpmBin, 'aither'), join(pnpmBin, 'aither')), true);
    assert.equal(isLauncherShimPath(join(fnmBin, 'aither'), join(fnmBin, 'aither')), true);
    assert.equal(isLauncherShimPath(join(customWrapDir, 'aither'), join(customWrapDir, 'aither')), true);
    assert.equal(isLauncherShimPath(realBin, realBin), false);

    const found = findRealAitherBinary({
      selfPath: fakeSelf,
      env: {
        UV_TOOL_BIN_DIR: uvToolBin,
        PATH: [voltaBin, pnpmBin, fnmBin, customWrapDir].join(':'),
      },
      home: root,
      platform: 'linux',
    });
    assert.equal(found, realBin);

    // Without a real binary, all shims are skipped and null is returned (never self-recursing).
    const noneFound = findRealAitherBinary({
      selfPath: fakeSelf,
      env: {
        PATH: [voltaBin, pnpmBin, fnmBin, customWrapDir].join(':'),
      },
      home: root,
      platform: 'linux',
    });
    assert.equal(noneFound, null);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('sanitizeChildEnv drops PYTHONPATH entries with standalone aither_cli.py and keeps valid entries', () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-pypath-'));
  try {
    const shadowDir = join(root, 'monorepo');
    const pkgDir = join(root, 'real-pkg');
    const extraDir = join(root, 'extra');
    mkdirSync(shadowDir, { recursive: true });
    mkdirSync(join(pkgDir, 'aither_cli'), { recursive: true });
    mkdirSync(extraDir, { recursive: true });

    writeFileSync(join(shadowDir, 'aither_cli.py'), '# shadow\n');
    writeFileSync(join(pkgDir, 'aither_cli.py'), '# also has package\n');
    writeFileSync(join(pkgDir, 'aither_cli', '__init__.py'), '# real package\n');

    const cleaned = sanitizeChildEnv({
      PYTHONPATH: [shadowDir, extraDir, pkgDir].join(':'),
      KEEP: 'yes',
    });
    assert.equal(cleaned.PYTHONPATH, [extraDir, pkgDir].join(':'));
    assert.equal(cleaned.KEEP, 'yes');

    const onlyShadow = sanitizeChildEnv({ PYTHONPATH: shadowDir });
    assert.equal('PYTHONPATH' in onlyShadow, false);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('main aborts immediately when AWSH_NPM_LAUNCHER_DEPTH >= MAX_LAUNCHER_DEPTH', async () => {
  let spawned = false;
  let installed = false;
  const errors = [];

  const code = await main(['--version'], {
    env: { [LAUNCHER_DEPTH_ENV]: String(MAX_LAUNCHER_DEPTH) },
    findBinFn: () => '/usr/local/bin/aither',
    spawnFn: () => {
      spawned = true;
      return { status: 0 };
    },
    installFn: async () => {
      installed = true;
      return true;
    },
    stderr: (msg) => errors.push(msg),
  });

  assert.equal(code, 1);
  assert.equal(spawned, false);
  assert.equal(installed, false);
  assert.equal(errors.some((m) => m.includes(LAUNCHER_DEPTH_ENV)), true);
});

test('main propagates incremented AWSH_NPM_LAUNCHER_DEPTH and sanitized PYTHONPATH to child', async () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-env-'));
  try {
    const shadowDir = join(root, 'shadow');
    const safeDir = join(root, 'safe');
    mkdirSync(shadowDir, { recursive: true });
    mkdirSync(safeDir, { recursive: true });
    writeFileSync(join(shadowDir, 'aither_cli.py'), 'raise RuntimeError("boom")\n');

    let seenEnv = null;
    const code = await main(['--version'], {
      env: { PYTHONPATH: `${shadowDir}:${safeDir}`, FOO: 'bar' },
      findBinFn: () => '/opt/uv/bin/aither',
      spawnFn: (_bin, _argv, spawnOpts) => {
        seenEnv = spawnOpts.env;
        return { status: 0 };
      },
    });

    assert.equal(code, 0);
    assert.ok(seenEnv);
    assert.equal(seenEnv[LAUNCHER_DEPTH_ENV], '1');
    assert.equal(seenEnv.PYTHONPATH, safeDir);
    assert.equal(seenEnv.FOO, 'bar');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('win32 platform derives semicolon delimiter for PATH and PYTHONPATH even on Linux hosts', async () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-win32-delim-'));
  try {
    const firstDir = join(root, 'first-bin');
    const secondDir = join(root, 'second-bin');
    const shadowDir = join(root, 'shadow');
    const safeDir = join(root, 'safe');
    const extraDir = join(root, 'extra');
    for (const d of [firstDir, secondDir, shadowDir, safeDir, extraDir]) {
      mkdirSync(d, { recursive: true });
    }

    const fakeSelf = join(root, 'self-awsh.mjs');
    writeFileSync(fakeSelf, '#!/usr/bin/env node\n');
    const winBin = join(secondDir, 'aither.exe');
    writeFileSync(winBin, 'MZfake-native-binary');
    writeFileSync(join(shadowDir, 'aither_cli.py'), '# shadowing file\n');

    // candidateBinaryDirs splits PATH on ';' when platform === 'win32'.
    const dirs = candidateBinaryDirs({ PATH: `${firstDir};${secondDir}` }, root, 'win32');
    assert.equal(dirs.includes(resolve(firstDir)), true);
    assert.equal(dirs.includes(resolve(secondDir)), true);

    // findRealAitherBinary splits PATH on ';' when platform === 'win32' and locates aither.exe.
    const found = findRealAitherBinary({
      selfPath: fakeSelf,
      env: { PATH: `${firstDir};${secondDir}` },
      home: root,
      platform: 'win32',
    });
    assert.equal(found, winBin);

    // sanitizeChildEnv derives ';' from platform: 'win32' (both options-bag and 4th-arg forms).
    const sanitizedOpts = sanitizeChildEnv(
      { PYTHONPATH: `${shadowDir};${safeDir};${extraDir}` },
      { platform: 'win32' },
    );
    assert.equal(sanitizedOpts.PYTHONPATH, `${safeDir};${extraDir}`);

    const sanitizedPositional = sanitizeChildEnv(
      { PYTHONPATH: `${shadowDir};${safeDir}` },
      existsSync,
      undefined,
      'win32',
    );
    assert.equal(sanitizedPositional.PYTHONPATH, safeDir);

    // main() propagates platform into sanitizeChildEnv so win32 PYTHONPATH is split on ';'.
    let seenEnv = null;
    const code = await main(['--version'], {
      env: { PYTHONPATH: `${shadowDir};${safeDir}` },
      platform: 'win32',
      findBinFn: () => winBin,
      spawnFn: (_bin, _argv, spawnOpts) => {
        seenEnv = spawnOpts.env;
        return { status: 0 };
      },
    });
    assert.equal(code, 0);
    assert.ok(seenEnv);
    assert.equal(seenEnv.PYTHONPATH, safeDir);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test('T5-B06: skips directories and non-executable files on PATH and returns non-zero on signal-killed child', async () => {
  const root = mkdtempSync(join(tmpdir(), 'awsh-npm-t5b06-'));
  try {
    const dirFirst = join(root, 'dir-first');
    const nonExecDir = join(root, 'non-exec');
    const realDir = join(root, 'real-bin');
    mkdirSync(join(dirFirst, 'awsh'), { recursive: true });
    mkdirSync(join(dirFirst, 'aither'), { recursive: true });
    mkdirSync(nonExecDir, { recursive: true });
    mkdirSync(realDir, { recursive: true });

    const nonExecFile = join(nonExecDir, 'aither');
    writeFileSync(nonExecFile, '#!/bin/sh\necho not-exec\n');
    chmodSync(nonExecFile, 0o644);

    const realBin = join(realDir, 'awsh');
    writeFileSync(realBin, '#!/bin/sh\necho real-ok\n');
    chmodSync(realBin, 0o755);

    const fakeSelf = join(root, 'self-awsh.mjs');
    writeFileSync(fakeSelf, '#!/usr/bin/env node\n');

    const found = findRealAitherBinary({
      selfPath: fakeSelf,
      env: { PATH: [dirFirst, nonExecDir, realDir].join(':') },
      home: root,
      platform: 'linux',
    });
    assert.equal(found, realBin);

    const sigTermCode = await main(['--version'], {
      env: {},
      findBinFn: () => realBin,
      spawnFn: () => ({ status: null, signal: 'SIGTERM' }),
    });
    assert.ok(sigTermCode > 128, `expected 128+SIGTERM, got ${sigTermCode}`);

    const unknownSigCode = await main(['--version'], {
      env: {},
      findBinFn: () => realBin,
      spawnFn: () => ({ status: null, signal: 'SIGUNKNOWN' }),
    });
    assert.equal(unknownSigCode, 1);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
