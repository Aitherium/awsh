/**
 * Tests for Wall #2 (--gateway override precedence over shell.yaml offline/local defaults)
 * and Wall #3 (interactive priority headers + fail-fast queued stream diagnostic).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import {
  applyGatewayOverride,
  setActiveConfig,
  type ShellConfig,
} from '../src/config.js';
import { resolveBackend, shouldPreferLocalAgent } from '../src/backend-resolver.js';
import { isPrivateHost } from '../src/tls-trust.js';
import {
  GenesisClient,
  interactivePriorityHeaders,
  requestPriorityValue,
} from '../src/client.js';

function awnixOfflineConfig(): ShellConfig {
  return {
    genesisUrl: 'http://127.0.0.1:9001',
    defaultAgent: 'aither',
    sessionId: 'sess-test',
    historyFile: '/dev/null',
    identityUrl: 'http://127.0.0.1:8115',
    mcpUrl: 'http://127.0.0.1:8182/mcp',
    inferenceMode: 'auto',
    llmUrl: 'https://127.0.0.1:8150/v1',
    requireAuth: false,
    authToken: null,
    authUser: null,
    backendType: 'unknown',
    backendName: '',
    endpointPinned: true,
    offline: true,
  };
}

function startStubServer(
  handler: (req: any, res: any, body: string) => void,
): Promise<{ server: Server; url: string }> {
  return new Promise((resolve) => {
    const server = createServer((req, res) => {
      let body = '';
      req.on('data', (chunk: Buffer) => { body += chunk.toString('utf8'); });
      req.on('end', () => handler(req, res, body));
    });
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address() as AddressInfo;
      resolve({ server, url: `http://127.0.0.1:${port}` });
    });
  });
}

test('Wall #2: applyGatewayOverride beats shell.yaml offline, local llm_url, and mcp_url', () => {
  const cfg = awnixOfflineConfig();
  applyGatewayOverride(cfg, 'https://100.64.0.2:8001/');

  assert.equal(cfg.genesisUrl, 'https://100.64.0.2:8001');
  assert.equal(cfg.llmUrl, 'https://100.64.0.2:8001/v1');
  assert.equal(cfg.mcpUrl, 'https://100.64.0.2:8001/mcp');
  assert.equal(cfg.offline, false);
  assert.equal(cfg.endpointPinned, true);
  assert.equal(cfg.gatewayExplicit, true);
  assert.equal(cfg.inferenceMode, 'raw');
  assert.equal(shouldPreferLocalAgent(cfg, {}), false);
});

test('Wall #2: explicit --gateway with --inference-mode genesis is never hijacked by local daemon', async () => {
  const cfg = awnixOfflineConfig();
  cfg.inferenceMode = 'genesis';
  applyGatewayOverride(cfg, 'https://100.64.0.2:8001');

  assert.equal(cfg.inferenceMode, 'genesis');
  assert.equal(shouldPreferLocalAgent(cfg, {}), false);

  const realFetch = globalThis.fetch;
  const dialed: string[] = [];
  globalThis.fetch = (async (input: any) => {
    const url = typeof input === 'string' ? input : String(input?.url ?? input);
    dialed.push(url);
    if (url === 'https://100.64.0.2:8001/health') {
      return new Response(JSON.stringify({ status: 'ok', service: 'AitherGenesis' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    throw new TypeError(`unexpected dial: ${url}`);
  }) as typeof fetch;

  try {
    const resolved = await resolveBackend(cfg);
    assert.equal(resolved.chosen, 'pinned');
    assert.equal(resolved.url, 'https://100.64.0.2:8001');
    assert.equal(resolved.reachable, true);
    assert.deepEqual(dialed, ['https://100.64.0.2:8001/health']);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test('Tailnet CGNAT 100.64.x.x is treated as private host for TLS reconciliation', () => {
  assert.equal(isPrivateHost('https://100.64.0.2:8001'), true);
  assert.equal(isPrivateHost('https://100.127.255.1:8001'), true);
  assert.equal(isPrivateHost('https://gateway.aitherium.com'), false);
});

test('Wall #3: interactivePriorityHeaders and requestPriorityValue', () => {
  assert.deepEqual(interactivePriorityHeaders(), {
    'X-Priority': 'critical',
    'X-Caller-Priority': '0',
  });
  assert.deepEqual(interactivePriorityHeaders('user'), {
    'X-Priority': 'critical',
    'X-Caller-Priority': '0',
  });
  assert.deepEqual(interactivePriorityHeaders('background'), {});
  assert.deepEqual(interactivePriorityHeaders('batch'), {});
  assert.equal(requestPriorityValue(undefined), 'interactive');
  assert.equal(requestPriorityValue('user'), 'interactive');
  assert.equal(requestPriorityValue('background'), 'background');
});

test('Wall #3: GenesisClient /chat/stream sends critical interactive headers + priority=interactive', async () => {
  let capturedHeaders: Record<string, string | string[] | undefined> = {};
  let capturedBody: any = null;

  const { server, url } = await startStubServer((req, res, body) => {
    if (req.url === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', service: 'AitherGenesis', generation_ready: true }));
      return;
    }
    if (req.url === '/chat/stream') {
      capturedHeaders = req.headers;
      capturedBody = JSON.parse(body);
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      res.write('event: answer\ndata: {"answer":"pong"}\n\n');
      res.write('event: complete\ndata: {"type":"complete"}\n\n');
      res.end();
      return;
    }
    res.writeHead(404);
    res.end();
  });

  const cfg = awnixOfflineConfig();
  cfg.inferenceMode = 'genesis';
  applyGatewayOverride(cfg, url);
  setActiveConfig(cfg);

  try {
    const client = new GenesisClient(url);
    const events: any[] = [];
    for await (const ev of client.streamChat('ping', { noGrounding: true, noSituation: true })) {
      events.push(ev);
    }
    assert.equal(capturedHeaders['x-priority'], 'critical');
    assert.equal(capturedHeaders['x-caller-priority'], '0');
    assert.equal(capturedBody.priority, 'interactive');
    assert.ok(events.some((e) => e.type === 'answer' && e.data?.answer === 'pong'));
  } finally {
    server.close();
  }
});

test('Wall #3: queued /chat/stream after pipeline banner fails fast with diagnostic', async () => {
  const prevTimeout = process.env.AWSH_FIRST_TOKEN_TIMEOUT_MS;
  process.env.AWSH_FIRST_TOKEN_TIMEOUT_MS = '150';

  const { server, url } = await startStubServer((req, res) => {
    if (req.url === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ status: 'ok', service: 'AitherGenesis', generation_ready: true }));
      return;
    }
    if (req.url === '/chat/stream') {
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      // Emit only a pipeline banner ("Answering (fast first pass)") and then stall queued.
      res.write('event: pipeline\ndata: {"step":"Answering (fast first pass)"}\n\n');
      // Keep connection open without sending any answer tokens.
      return;
    }
    res.writeHead(404);
    res.end();
  });

  const cfg = awnixOfflineConfig();
  cfg.inferenceMode = 'genesis';
  applyGatewayOverride(cfg, url);
  setActiveConfig(cfg);

  try {
    const client = new GenesisClient(url);
    const events: any[] = [];
    const t0 = Date.now();
    for await (const ev of client.streamChat('ping', { noGrounding: true, noSituation: true })) {
      events.push(ev);
    }
    const elapsed = Date.now() - t0;
    assert.ok(elapsed < 3000, `expected fail-fast timeout, took ${elapsed}ms`);
    const timeoutEv = events.find((e) => e.type === 'stream_timeout');
    assert.ok(timeoutEv, 'expected stream_timeout event');
    assert.equal(timeoutEv.data.queued_stall, true);
    assert.match(String(timeoutEv.data.diagnostic), /queued/i);
    assert.match(String(timeoutEv.data.diagnostic), /X-Priority: critical/);
  } finally {
    if (prevTimeout === undefined) delete process.env.AWSH_FIRST_TOKEN_TIMEOUT_MS;
    else process.env.AWSH_FIRST_TOKEN_TIMEOUT_MS = prevTimeout;
    server.closeAllConnections?.();
    server.close();
  }
});
