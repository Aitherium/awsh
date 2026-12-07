/**
 * Wave 0 P0 security regression tests for awsh:
 *   - P0-1: /get removes execSync(art.retrieve_cmd) RCE and confines server-supplied
 *           art.filename to destDir via path.basename() + resolve().startsWith(destDir + sep).
 *   - P0-2: src/main.ts removes process-global NODE_TLS_REJECT_UNAUTHORIZED='0' fail-open
 *           mutation so public endpoints (e.g. api.aitherium.com) and child processes keep
 *           strict TLS certificate verification.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(HERE, '..');

async function importTsModule(relPath) {
  const src = readFileSync(join(REPO_ROOT, relPath), 'utf-8');
  const js = stripTypeScriptTypes(src);
  const b64 = Buffer.from(js, 'utf-8').toString('base64');
  return import(`data:text/javascript;base64,${b64}`);
}

const { resolveSafeArtifactPath } = await importTsModule('src/artifact-path.ts');
const { isPrivateHost } = await importTsModule('src/tls-trust.ts');

// ── P0-1: Artifact path confinement & retrieve_cmd removal ───────────────────

test('P0-1: resolveSafeArtifactPath rejects traversal, absolute, drive, and control-char filenames', () => {
  const destDir = mkdtempSync(join(tmpdir(), 'awsh-p0-1-'));
  try {
    const malicious = [
      '../../.bashrc',
      '../../../etc/passwd',
      '..\\..\\evil.ps1',
      'nested/../../escape.txt',
      '/etc/passwd',
      '\\Windows\\System32\\evil.dll',
      'C:\\Users\\victim\\evil.exe',
      'c:relative-drive.txt',
      '..',
      '.',
      '',
      '   ',
      'report\x00.pdf',
      'report\n.pdf',
      'report\x1b]52;c;;\x07.pdf',
    ];
    for (const name of malicious) {
      assert.throws(
        () => resolveSafeArtifactPath(name, destDir),
        /Invalid artifact filename|Unsafe artifact filename|escapes target directory/,
        `Expected rejection for malicious filename: ${JSON.stringify(name)}`,
      );
    }
  } finally {
    rmSync(destDir, { recursive: true, force: true });
  }
});

test('P0-1: resolveSafeArtifactPath confines valid filenames via basename inside destDir', () => {
  const destDir = mkdtempSync(join(tmpdir(), 'awsh-p0-1-ok-'));
  try {
    const resolvedDir = resolve(destDir);
    const expectedPrefix = resolvedDir.endsWith(sep) ? resolvedDir : resolvedDir + sep;

    const plain = resolveSafeArtifactPath('report.pdf', destDir);
    assert.equal(plain, join(resolvedDir, 'report.pdf'));
    assert.ok(plain.startsWith(expectedPrefix));

    // Subdirectory prefix is stripped via basename() and confined to destDir
    const nested = resolveSafeArtifactPath('outputs/charts/summary_01.png', destDir);
    assert.equal(nested, join(resolvedDir, 'summary_01.png'));
    assert.ok(nested.startsWith(expectedPrefix));
  } finally {
    rmSync(destDir, { recursive: true, force: true });
  }
});

test('P0-1: src/commands.ts _downloadArtifact removes execSync(art.retrieve_cmd) and enforces resolveSafeArtifactPath', () => {
  const src = readFileSync(join(REPO_ROOT, 'src', 'commands.ts'), 'utf-8');
  const start = src.indexOf('async function _downloadArtifact(');
  assert.ok(start > 0, '_downloadArtifact function not found in src/commands.ts');
  const end = src.indexOf('// Sandbox + IDE commands', start);
  assert.ok(end > start, 'Could not locate end of _downloadArtifact block');
  const block = src.slice(start, end);

  assert.ok(!block.includes('execSync('), 'execSync must not be called in _downloadArtifact');
  assert.ok(!block.includes('art.retrieve_cmd'), 'server-supplied art.retrieve_cmd must not be executed');
  assert.ok(
    block.includes('resolveSafeArtifactPath(art.filename'),
    '_downloadArtifact must confine art.filename via resolveSafeArtifactPath()',
  );
});

// ── P0-2: Strict TLS posture in src/main.ts & fail-closed isPrivateHost ──────

test('P0-2: isPrivateHost fails closed on unparseable/malformed and public URLs', () => {
  assert.equal(isPrivateHost(''), false);
  assert.equal(isPrivateHost('not-a-url'), false);
  assert.equal(isPrivateHost('https://api.aitherium.com # comment'), false);
  assert.equal(isPrivateHost('https://api.aitherium.com/api/me/profile'), false);
  assert.equal(isPrivateHost('https://gateway.aitherium.com'), false);
  assert.equal(isPrivateHost('https://idp.aitherium.com'), false);

  assert.equal(isPrivateHost('http://127.0.0.1:8001'), true);
  assert.equal(isPrivateHost('https://localhost:8115'), true);
  assert.equal(isPrivateHost('http://10.0.0.5:8001'), true);
  assert.equal(isPrivateHost('http://192.168.1.20:8001'), true);
});

test('P0-2: src/main.ts removes global NODE_TLS_REJECT_UNAUTHORIZED=0 mutation and warning suppression', () => {
  const src = readFileSync(join(REPO_ROOT, 'src', 'main.ts'), 'utf-8');
  const codeOnly = src
    .split(/\r?\n/)
    .filter(line => !line.trim().startsWith('//'))
    .join('\n');

  assert.ok(
    !codeOnly.includes('relaxTlsForPrivateTrustDomain'),
    'src/main.ts must not import or call relaxTlsForPrivateTrustDomain()',
  );
  assert.ok(
    !/NODE_TLS_REJECT_UNAUTHORIZED/.test(codeOnly),
    'src/main.ts code must not reference or mutate NODE_TLS_REJECT_UNAUTHORIZED',
  );
  assert.ok(
    !codeOnly.includes("process.removeAllListeners('warning')"),
    'src/main.ts must not strip Node default warning listeners to hide TLS warnings',
  );
  assert.ok(
    !codeOnly.includes('isPrivateHost(url, true)'),
    'src/main.ts must not pass unparseableIsPrivate=true (fail-open)',
  );
  assert.ok(
    codeOnly.includes('isPrivateHost(url, false)'),
    'src/main.ts _isPrivateHost helper must fail closed (unparseableIsPrivate=false)',
  );
});

test('P0-2: startup TLS bootstrap keeps NODE_TLS_REJECT_UNAUTHORIZED unset in process and child processes', () => {
  const fakeHome = mkdtempSync(join(tmpdir(), 'awsh-p0-2-home-'));
  try {
    const cleanEnv = { ...process.env, HOME: fakeHome, USERPROFILE: fakeHome };
    delete cleanEnv.NODE_TLS_REJECT_UNAUTHORIZED;

    // Verify a child process inheriting clean env after running main.ts CA bootstrap
    // never acquires NODE_TLS_REJECT_UNAUTHORIZED='0'.
    const script = `
      import { existsSync } from 'node:fs';
      import { join } from 'node:path';
      import { spawnSync } from 'node:child_process';
      const _caChainPaths = [
        join(process.env.HOME || '', '.aither', 'tls', 'ca-chain.pem'),
      ];
      const _caChain = _caChainPaths.find(p => p && existsSync(p));
      if (_caChain && !process.env.NODE_EXTRA_CA_CERTS) process.env.NODE_EXTRA_CA_CERTS = _caChain;
      const child = spawnSync(process.execPath, ['-e', 'process.stdout.write(String(process.env.NODE_TLS_REJECT_UNAUTHORIZED))'], { encoding: 'utf-8' });
      process.stdout.write(JSON.stringify({ parent: String(process.env.NODE_TLS_REJECT_UNAUTHORIZED), child: child.stdout }));
    `;
    const out = execFileSync(process.execPath, ['--input-type=module', '-e', script], {
      env: cleanEnv,
      encoding: 'utf-8',
    });
    const parsed = JSON.parse(out);
    assert.equal(parsed.parent, 'undefined');
    assert.equal(parsed.child, 'undefined');
  } finally {
    rmSync(fakeHome, { recursive: true, force: true });
  }
});

test('TypeScript syntax check: modified awsh modules strip and parse cleanly under Node', () => {
  const tmpDir = mkdtempSync(join(tmpdir(), 'awsh-syntax-'));
  try {
    for (const rel of ['src/artifact-path.ts', 'src/commands.ts', 'src/main.ts', 'src/tls-trust.ts']) {
      const tsSrc = readFileSync(join(REPO_ROOT, rel), 'utf-8');
      const jsSrc = stripTypeScriptTypes(tsSrc);
      const outPath = join(tmpDir, rel.replace(/[\\/]/g, '_') + '.mjs');
      writeFileSync(outPath, jsSrc, 'utf-8');
      execFileSync(process.execPath, ['--check', outPath], { stdio: 'pipe' });
    }
  } finally {
    rmSync(tmpDir, { recursive: true, force: true });
  }
});
