/**
 * F8 — GobboNet / Gateway HTTP 503 local inference fallback.
 *
 * When `offline: false` and GobboNet / Gateway / Genesis returns HTTP 503
 * (either `preflight_capacity_zero`, exhausted retries on `/chat/stream`,
 * `/v1/chat/completions`, or non-streaming `/chat`), `awsh` must fall back
 * cleanly to the healthy local model server (`AWNIX_MODEL_PORT` / `127.0.0.1:10000/v1`
 * or `AITHER_LLM_URL`). When `offline: true`, 503 must NEVER trigger fallback.
 */
import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const tmpHome = mkdtempSync(join(tmpdir(), 'awsh-503-fb-'));
process.env.USERPROFILE = tmpHome;
process.env.HOME = tmpHome;
process.env.AWSH_GROUNDING = '0';
process.env.AWSH_SPINE_PROGRESS = '0';

const { GenesisClient } = await import('../src/client.ts');
const { setActiveConfig } = await import('../src/config.ts');
const { localModelCandidates, LOCAL_MICROSCHEDULER_URL } = await import('../src/backend-resolver.ts');

const REMOTE = 'https://gateway.example.invalid';
const LOCAL_BASE = 'http://127.0.0.1:10000/v1';
const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  delete process.env.AWNIX_MODEL_PORT;
  delete process.env.AWSH_HONOR_REMOTE_PIN;
  delete process.env.AITHERSHELL_LOCAL_LLM;
});

function cfg(over: Record<string, any> = {}): any {
  return {
    genesisUrl: REMOTE,
    endpointPinned: true,
    inferenceMode: 'auto',
    llmUrl: `${REMOTE}/v1`,
    mcpUrl: `${REMOTE}/mcp`,
    offline: false,
    ...over,
  };
}

test('localModelCandidates includes AWNIX_MODEL_PORT when llmUrl is remote', () => {
  const cands = localModelCandidates('https://gateway.example.invalid/v1', { AWNIX_MODEL_PORT: '10000' });
  assert.deepEqual(cands, ['http://127.0.0.1:10000/v1', LOCAL_MICROSCHEDULER_URL]);
});

test('F8: /chat/stream 503 preflight_capacity_zero falls back to local :10000 when offline:false', async () => {
  process.env.AWNIX_MODEL_PORT = '10000';
  process.env.AITHERSHELL_LOCAL_LLM = '0';
  globalThis.fetch = (async (url: any, init?: RequestInit) => {
    const u = String(url);
    if (u === `${REMOTE}/health`) {
      return new Response(JSON.stringify({ status: 'healthy', service: 'AitherGenesis', generation_ready: true }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${REMOTE}/chat/stream`) {
      return new Response(JSON.stringify({ detail: 'preflight_capacity_zero', preflight_rejected: true }), {
        status: 503,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/models`) {
      return new Response(JSON.stringify({ data: [{ id: 'Ternary-Bonsai-2.5-27B-PQ2_0' }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/chat/completions`) {
      const parsed = JSON.parse(String(init?.body || '{}'));
      assert.equal(parsed.model, 'Ternary-Bonsai-2.5-27B-PQ2_0');
      const sse = [
        'data: {"choices":[{"delta":{"content":"Local "}}]}\n\n',
        'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n',
        'data: [DONE]\n\n',
      ].join('');
      return new Response(sse, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  const c = cfg();
  setActiveConfig(c);
  const client = new GenesisClient(REMOTE);
  const events: any[] = [];
  for await (const ev of client.streamChat('hello', { noSituation: true, noGrounding: true })) {
    events.push(ev);
  }
  assert.ok(events.some((e) => e.type === 'backend_switch'), 'expected backend_switch event');
  const tokens = events.filter((e) => e.type === 'token').map((e) => e.data.t).join('');
  assert.equal(tokens, 'Local ok');
  assert.equal(c.llmUrl, LOCAL_BASE);
  assert.equal(c.inferenceMode, 'raw');
});

test('F8: OpenAI /v1/chat/completions 503 falls back cleanly to local :10000 when offline:false', async () => {
  process.env.AWNIX_MODEL_PORT = '10000';
  process.env.AITHERSHELL_LOCAL_LLM = '0';
  globalThis.fetch = (async (url: any) => {
    const u = String(url);
    if (u === `${REMOTE}/health`) {
      return new Response(JSON.stringify({ status: 'ok', service: 'AitherGateway' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${REMOTE}/v1/chat/completions`) {
      return new Response('{"error":"upstream 503"}', {
        status: 503,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/models`) {
      return new Response(JSON.stringify({ data: [{ id: 'bonsai-2.5' }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/chat/completions`) {
      const sse = 'data: {"choices":[{"delta":{"content":"fallback reply"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n';
      return new Response(sse, { status: 200, headers: { 'content-type': 'text/event-stream' } });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  const c = cfg({ inferenceMode: 'raw' });
  setActiveConfig(c);
  const client = new GenesisClient(REMOTE);
  const events: any[] = [];
  for await (const ev of client.streamChat('ping', { noSituation: true, noGrounding: true })) {
    events.push(ev);
  }
  assert.ok(events.some((e) => e.type === 'backend_switch'));
  const text = events.filter((e) => e.type === 'token').map((e) => e.data.t).join('');
  assert.equal(text, 'fallback reply');
});

test('F8: non-streaming chat() 503 falls back to local :10000 when offline:false', async () => {
  process.env.AWNIX_MODEL_PORT = '10000';
  process.env.AITHERSHELL_LOCAL_LLM = '0';
  globalThis.fetch = (async (url: any) => {
    const u = String(url);
    if (u === `${REMOTE}/chat`) {
      return new Response('{"detail":"unavailable"}', { status: 503 });
    }
    if (u === `${LOCAL_BASE}/models`) {
      return new Response(JSON.stringify({ data: [{ id: 'bonsai-2.5' }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/chat/completions`) {
      return new Response(JSON.stringify({ model: 'bonsai-2.5', choices: [{ message: { content: 'local sync' } }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  setActiveConfig(cfg());
  const client = new GenesisClient(REMOTE);
  const res = await client.chat('hi');
  assert.equal(res.response, 'local sync');
  assert.equal(res.fallback, true);
});

test('F8: offline:true does NOT fall back on HTTP 503', async () => {
  process.env.AWNIX_MODEL_PORT = '10000';
  process.env.AITHERSHELL_LOCAL_LLM = '0';
  let localCalled = false;
  globalThis.fetch = (async (url: any) => {
    const u = String(url);
    if (u.startsWith('http://127.0.0.1:10000')) {
      localCalled = true;
      return new Response(JSON.stringify({ data: [{ id: 'bonsai-2.5' }] }), { status: 200 });
    }
    if (u === `${REMOTE}/v1/chat/completions`) {
      return new Response('{"error":"503"}', { status: 503 });
    }
    return new Response('{}', { status: 503 });
  }) as typeof fetch;

  setActiveConfig(cfg({ offline: true, inferenceMode: 'raw' }));
  const client = new GenesisClient(REMOTE);
  await assert.rejects(async () => {
    for await (const _ of client.streamChat('hi', { noSituation: true, noGrounding: true })) { /* drain */ }
  }, /HTTP 503/);
  assert.equal(localCalled, false);
});

test('F8: chat() dual-HTML-503 throws clean HTTP 503 error (never SyntaxError from res.json)', async () => {
  process.env.AWNIX_MODEL_PORT = '10000';
  process.env.AITHERSHELL_LOCAL_LLM = '0';
  globalThis.fetch = (async (url: any) => {
    const u = String(url);
    if (u === `${REMOTE}/chat`) {
      return new Response('<html><body>503 Service Unavailable</body></html>', {
        status: 503,
        headers: { 'content-type': 'text/html' },
      });
    }
    if (u === `${LOCAL_BASE}/models`) {
      return new Response(JSON.stringify({ data: [{ id: 'bonsai-2.5' }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === `${LOCAL_BASE}/chat/completions`) {
      return new Response('<html><body>503 Local Busy</body></html>', {
        status: 503,
        headers: { 'content-type': 'text/html' },
      });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  setActiveConfig(cfg());
  const client = new GenesisClient(REMOTE);
  await assert.rejects(
    async () => client.chat('hi'),
    (err: any) => !(err instanceof SyntaxError) && /HTTP 503/.test(String(err?.message)),
  );
});

test('F8: chat() 503 fallback normalizes MicroScheduler spine URL when falling back to :8150', async () => {
  process.env.AITHERSHELL_LOCAL_LLM = '1';
  const hitUrls: string[] = [];
  globalThis.fetch = (async (url: any) => {
    const u = String(url);
    hitUrls.push(u);
    if (u === `${REMOTE}/chat`) {
      return new Response('<html><body>503 Upstream</body></html>', { status: 503 });
    }
    if (u === `${LOCAL_MICROSCHEDULER_URL}/models`) {
      return new Response(JSON.stringify({ data: [{ id: 'bonsai-spine' }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (u === 'https://127.0.0.1:8150/v1/chat/completions') {
      return new Response(JSON.stringify({ model: 'bonsai-spine', choices: [{ message: { content: 'spine ok' } }] }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    throw new Error(`unexpected fetch: ${u}`);
  }) as typeof fetch;

  setActiveConfig(cfg());
  const client = new GenesisClient(REMOTE);
  const res = await client.chat('ping');
  assert.equal(res.response, 'spine ok');
  assert.equal(res.fallback, true);
  assert.ok(hitUrls.includes('https://127.0.0.1:8150/v1/chat/completions'));
});
