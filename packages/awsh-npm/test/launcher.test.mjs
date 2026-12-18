import assert from 'node:assert/strict';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import {
  WHEEL_FALLBACK_URL,
  findRealAitherBinary,
  main,
  resolveLatestWheelUrl,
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

test('WHEEL_FALLBACK_URL matches package.json version 4.6.2 and forwards unified subcommands', async () => {
  const pkg = JSON.parse(readFileSync(join(PKG_DIR, 'package.json'), 'utf8'));
  assert.equal(pkg.version, '4.6.2');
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
