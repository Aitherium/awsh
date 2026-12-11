import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  shouldUseLiteMode,
  stripLauncherFlags,
  findInstalledTui,
  isOwnLauncherBinary,
} from '../src/launcher.js';

describe('awsh unified launcher', () => {
  it('routes default interactive TTY invocations to Aither TUI', () => {
    assert.equal(shouldUseLiteMode([], {}, true), false);
    assert.equal(shouldUseLiteMode(['--skin', 'aither'], {}, true), false);
  });

  it('routes --lite, --legacy, env override, non-TTY, and CLI subcommands to minimal aither-shell', () => {
    assert.equal(shouldUseLiteMode(['--lite'], {}, true), true);
    assert.equal(shouldUseLiteMode(['--legacy'], {}, true), true);
    assert.equal(shouldUseLiteMode([], { AITHER_SHELL_LITE: '1' }, true), true);
    assert.equal(shouldUseLiteMode(['init', 'bash'], {}, true), true);
    assert.equal(shouldUseLiteMode(['-c', 'status'], {}, true), true);
    assert.equal(shouldUseLiteMode(['--help'], {}, true), true);
    assert.equal(shouldUseLiteMode(['--version'], {}, true), true);
    assert.equal(shouldUseLiteMode([], {}, false), true);
    assert.equal(shouldUseLiteMode(['--tui'], { AITHER_SHELL_LITE: '1' }, false), false);
  });

  it('strips launcher-only flags cleanly before forwarding args', () => {
    assert.deepEqual(stripLauncherFlags(['--lite', 'status', '--tui']), ['status']);
  });

  it('resolves installed awsh-tui binary without recursing on npm shims', () => {
    const dir = mkdtempSync(join(tmpdir(), 'awsh-launcher-test-'));
    try {
      const binDir = join(dir, '.local', 'bin');
      mkdirSync(binDir, { recursive: true });
      const fakeTui = join(binDir, 'aither-tui');
      writeFileSync(fakeTui, '#!/usr/bin/env bash\necho ok\n', { mode: 0o755 });

      const found = findInstalledTui({ PATH: '' }, dir, 'linux', '/opt/awsh/dist/launcher.js');
      assert.equal(found, fakeTui);

      assert.equal(isOwnLauncherBinary('/usr/local/lib/node_modules/@aitherium/awsh/dist/launcher.js', '/usr/local/lib/node_modules/@aitherium/awsh/dist/launcher.js'), true);
      assert.equal(isOwnLauncherBinary('C:\\Users\\demo\\AppData\\Roaming\\npm\\aither.cmd', 'C:\\elsewhere\\launcher.js'), true);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
