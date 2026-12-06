/**
 * live-telemetry: the per-turn footer (alias → served_by (backend)), the live
 * in-flight phase line, the /config readout and the status-bar backend segment.
 *
 * Every function under test is pure (or takes an injected client/clock), so these
 * drive event streams in and assert on the exact strings the owner will read.
 */
import { strict as assert } from 'assert';
import { test, describe, mock, afterEach } from 'node:test';
import {
  parseRoute, mergeRoute, formatServed, servedShort, footerParts, formatMs,
  phaseLineFromEvents, initialPhaseState, reducePhase, phaseLine, normalizePhase,
  formatConfigView, fetchLiveConfig, buildConfigView, applyRouteToBar,
  setLastRoute, getLastRoute, resetLastRoute,
  type ConfigViewInput, type LocalConfigView, type LiveConfig,
} from '../src/live-telemetry.js';
import { createChatFormatter } from '../src/tui/chat-formatter.js';
import { createTuiRenderer } from '../src/tui/controller.js';
import type { TuiSurface } from '../src/tui/screen.js';
import { createStreamRenderer } from '../src/renderer.js';

// eslint-disable-next-line no-control-regex
const strip = (s: string): string => s.replace(/\x1b\[[0-9;]*m/g, '');

const ROUTE = {
  type: 'route', requested: 'aither-orchestrator', served_by: 'aitherzeal-35b', served_on: 'awnix0',
  backend_label: 'RTX 5090', lane: 'interactive', priority: 'user', thinking: 'off', effort: '3', source: 'scheduler',
};

describe('route parsing + served text', () => {
  test('parseRoute maps the snake_case wire shape and drops empties', () => {
    const r = parseRoute(ROUTE)!;
    assert.equal(r.servedBy, 'aitherzeal-35b');
    assert.equal(r.backendLabel, 'RTX 5090');
    assert.equal(r.requested, 'aither-orchestrator');
    assert.equal(r.thinking, 'off');
    assert.equal(parseRoute(null), null);
    assert.equal(parseRoute({}), null);
    assert.equal(parseRoute('x'), null);
    // a placeholder model is not a real served model
    assert.equal(parseRoute({ served_by: 'auto' }), null);
  });

  test('mergeRoute: later fields win, either side may be null', () => {
    const m = mergeRoute(parseRoute({ served_by: 'a', lane: 'x' }), parseRoute({ served_by: 'b' }))!;
    assert.equal(m.servedBy, 'b');
    assert.equal(m.lane, 'x');
    assert.equal(mergeRoute(null, null), null);
  });

  test('formatServed: arrow + backend, no arrow when alias == served, alias-only fallback', () => {
    const r = parseRoute(ROUTE)!;
    assert.equal(formatServed('aither-orchestrator', r), 'aither-orchestrator → aitherzeal-35b (RTX 5090)');
    assert.equal(servedShort(r), 'aitherzeal-35b (RTX 5090)');
    assert.equal(formatServed('aitherzeal-35b', parseRoute({ served_by: 'aitherzeal-35b' })), 'aitherzeal-35b');
    assert.equal(formatServed('aither-orchestrator', null), 'aither-orchestrator');
    // backend_label absent -> served_on is the parenthetical; identical to model -> none
    assert.equal(servedShort(parseRoute({ served_by: 'm', served_on: 'dgx1' })), 'm (dgx1)');
    assert.equal(servedShort(parseRoute({ served_by: 'm', backend_label: 'm' })), 'm');
  });

  test('formatMs', () => {
    assert.equal(formatMs(420), '420ms');
    assert.equal(formatMs(1234), '1.2s');
    assert.equal(formatMs(-1), '');
  });
});

describe('footer formatting with / without route', () => {
  test('footerParts WITH route: agent · alias → served (backend) · tok · secs · ttft', () => {
    const parts = footerParts({
      agent: 'aither', model: 'aither-orchestrator', route: parseRoute(ROUTE),
      tokens: 56, durationMs: 14000, ttftMs: 12100,
    });
    assert.deepEqual(parts, ['aither', 'aither-orchestrator → aitherzeal-35b (RTX 5090)', '56 tok', '14.0s', 'ttft 12.1s']);
  });

  test('agent equal to the alias is not printed twice when a route exists', () => {
    const parts = footerParts({ agent: 'aither-orchestrator', model: 'aither-orchestrator', route: parseRoute(ROUTE), durationMs: 2000 });
    assert.deepEqual(parts, ['aither-orchestrator → aitherzeal-35b (RTX 5090)', '2.0s']);
  });

  test('footerParts WITHOUT route is the old text, byte for byte', () => {
    assert.deepEqual(
      footerParts({ agent: 'aither', model: 'aither-orchestrator', tokens: 56, durationMs: 14000 }),
      ['aither', 'aither-orchestrator', '56 tok', '14.0s'],
    );
    // agent == model still prints twice without a route (unchanged behaviour)
    assert.deepEqual(footerParts({ agent: 'x', model: 'x' }), ['x', 'x']);
  });

  test('ChatFormatter.formatTurn footer: route + ttft', () => {
    const f = createChatFormatter({ paneWidth: 80 });
    const turn = f.formatTurn('hi', 'hello there', {
      agent: 'aither', model: 'aither-orchestrator', tokensUsed: 56, durationMs: 14000,
      route: parseRoute(ROUTE), ttftMs: 12100,
    });
    assert.equal(strip(turn.footer), '╰─ aither · aither-orchestrator → aitherzeal-35b (RTX 5090) · 56 tok · 14.0s · ttft 12.1s');
  });

  test('ChatFormatter.formatTurn footer: no route falls back to the old text', () => {
    const f = createChatFormatter({ paneWidth: 80 });
    const turn = f.formatTurn('hi', 'hello', { agent: 'aither', model: 'aither-orchestrator', tokensUsed: 56, durationMs: 14000 });
    assert.equal(strip(turn.footer), '╰─ aither · aither-orchestrator · 56 tok · 14.0s');
    const empty = f.formatTurn('hi', 'hello', {});
    assert.equal(empty.footer, '');
  });
});

describe('phase-line reducer (event stream -> status string)', () => {
  const at = (atMs: number, type: string, data: Record<string, any> = {}) => ({ type, data, atMs });

  test('full new-contract stream renders the whole trail with live stats', () => {
    const line = phaseLineFromEvents([
      at(0, 'phase', { phase: 'routing' }),
      at(200, 'phase', { phase: 'recalling' }),
      at(400, 'route', ROUTE),
      at(500, 'phase', { phase: 'waiting_model', detail: 'aitherzeal-35b' }),
      at(3500, 'phase', { phase: 'thinking', tokens: 142 }),
      at(8000, 'phase', { phase: 'tool', detail: 'web_search' }),
      at(12000, 'phase', { phase: 'streaming' }),
    ], 14000);
    assert.equal(
      line,
      'routing → recalling → waiting model (aitherzeal-35b) 3s → thinking 142 tok → tool: web_search → streaming · 14s',
    );
  });

  test('in-flight: current waiting-model step ticks with the clock', () => {
    const events = [at(0, 'phase', { phase: 'routing' }), at(100, 'phase', { phase: 'waiting_model' }), at(100, 'route', ROUTE)];
    assert.equal(phaseLineFromEvents(events, 3100), 'routing → waiting model (aitherzeal-35b) 3s · 3s');
    assert.equal(phaseLineFromEvents(events, 7100), 'routing → waiting model (aitherzeal-35b) 7s · 7s');
    // under a second: no per-phase seconds yet
    assert.equal(phaseLineFromEvents(events, 600), 'routing → waiting model (aitherzeal-35b) · 0s');
  });

  test('heartbeat carrying phase/detail/tokens/served_by drives the line', () => {
    const line = phaseLineFromEvents([
      at(0, 'heartbeat', { elapsed_ms: 1000 }),
      at(2000, 'heartbeat', { elapsed_ms: 2000, phase: 'thinking', tokens: 30, served_by: 'aitherzeal-35b' }),
      at(5000, 'heartbeat', { elapsed_ms: 5000, phase: 'thinking', tokens: 88 }),
    ], 6000);
    assert.equal(line, 'thinking 88 tok · 6s');
  });

  test('OLD daemon: only session_start / pipeline / thinking / tool_call / token events', () => {
    const line = phaseLineFromEvents([
      at(0, 'session_start', { agent: 'aither' }),
      at(100, 'pipeline', { stage: 'memory_recall' }),
      at(300, 'llm_start', { model: 'qwen3.6' }),
      at(2000, 'thinking', { content: 'x'.repeat(400) }),
      at(4000, 'tool_call', { tools: [{ name: 'web_search' }] }),
      at(6000, 'token', { t: 'Hel' }),
      at(6010, 'token', { t: 'lo' }),
    ], 7000);
    assert.equal(
      line,
      'routing → recalling → waiting model (qwen3.6) 1s → thinking 100 tok → tool: web_search → streaming 2 tok · 7s',
    );
  });

  test('OLD daemon with only a heartbeat and nothing else still says something', () => {
    assert.equal(phaseLineFromEvents([at(0, 'heartbeat', { elapsed_ms: 14000 })], 14000), 'working · 14s');
    assert.equal(phaseLineFromEvents([], 0), 'working · 0s');
  });

  test('terminal events end the line (empty string)', () => {
    for (const t of ['complete', 'done', 'error', 'stream_timeout']) {
      assert.equal(phaseLineFromEvents([at(0, 'phase', { phase: 'routing' }), at(10, t)], 5000), '');
    }
  });

  test('consecutive same-phase events collapse; a different tool starts a new step', () => {
    const line = phaseLineFromEvents([
      at(0, 'phase', { phase: 'routing' }), at(10, 'phase', { phase: 'routing' }),
      at(20, 'tool_call', { name: 'a' }), at(30, 'tool_call', { name: 'a' }), at(40, 'tool_call', { name: 'b' }),
    ], 1000);
    assert.equal(line, 'routing → tool: a → tool: b · 1s');
  });

  test('maxWidth drops the OLDEST steps and says so', () => {
    const events = [
      at(0, 'phase', { phase: 'routing' }), at(100, 'phase', { phase: 'recalling' }),
      at(200, 'phase', { phase: 'waiting_model', detail: 'aitherzeal-35b' }), at(300, 'phase', { phase: 'streaming' }),
    ];
    const wide = phaseLineFromEvents(events, 2000);
    const narrow = phaseLineFromEvents(events, 2000, { maxWidth: 30 });
    assert.ok(wide.startsWith('routing → recalling'));
    assert.ok(narrow.length <= 30, narrow);
    assert.ok(narrow.startsWith('… → '), narrow);
    assert.ok(narrow.includes('streaming'), narrow);
  });

  test('unknown phase names are shown verbatim; aliases normalise', () => {
    assert.equal(normalizePhase('Waiting Model'), 'waiting_model');
    assert.equal(normalizePhase('tool-call'), 'tool');
    assert.equal(normalizePhase('Thinking'), 'thinking');
    assert.equal(phaseLineFromEvents([at(0, 'phase', { phase: 'compacting_context' })], 1000), 'compacting context · 1s');
  });

  test('reducer is pure: input state is never mutated', () => {
    const s0 = initialPhaseState(0);
    const s1 = reducePhase(s0, { type: 'phase', data: { phase: 'routing' } }, 10);
    assert.equal(s0.trail.length, 0);
    assert.equal(s1.trail.length, 1);
    const s2 = reducePhase(s1, { type: 'phase', data: { phase: 'routing', detail: 'x' } }, 20);
    assert.equal(s1.trail[0].detail, undefined);
    assert.equal(s2.trail[0].detail, 'x');
    assert.equal(phaseLine(s2, 1000), 'routing (x) · 1s');
  });
});

describe('/config formatter', () => {
  const local: LocalConfigView = {
    genesisUrl: 'http://127.0.0.1:9000', defaultAgent: 'aither', effort: undefined,
    inferenceMode: 'auto', sessionId: 'abcdef0123456789',
  };
  const live: LiveConfig = {
    daemon_url: 'http://127.0.0.1:9000', identity: 'aither', model_alias: 'aither-orchestrator',
    resolved: { served_by: 'aitherzeal-35b', served_on: 'awnix0', backend_label: 'RTX 5090' },
    thinking_mode: 'off', auto_effort: 'auto (3)', lane: 'interactive', priority: 'user',
    scheduler_metadata: { queue: 0, slots_free: 3, nested: { a: 1 } },
    tools: { count: 3, names: ['web_search', 'read_file', 'bash'] },
    hooks: ['pre_tool', { name: 'post_turn' }], version: '4.0.1',
  };
  const text = (i: ConfigViewInput): string => strip(formatConfigView(i).join('\n'));

  test('live: daemon, alias → resolved backend, thinking, effort, lane, tools, hooks', () => {
    const t = text({ local, live, status: { kind: 'ok' }, lastRoute: null });
    assert.match(t, /daemon\s+http:\/\/127\.0\.0\.1:9000\s+v4\.0\.1/);
    assert.match(t, /identity\s+aither/);
    assert.match(t, /backend\s+aither-orchestrator → aitherzeal-35b \(RTX 5090\)/);
    assert.match(t, /thinking\s+off/);
    assert.match(t, /auto-effort\s+auto \(3\)/);
    assert.match(t, /lane\s+interactive · priority user/);
    assert.match(t, /scheduler\s+queue=0 slots_free=3/);
    assert.ok(!/nested/.test(t), 'object-valued scheduler fields are skipped');
    assert.match(t, /tools\s+3 — web_search, read_file, bash/);
    assert.match(t, /hooks\s+2 — pre_tool, post_turn/);
    assert.ok(!/no GET \/config\/live/.test(t));
  });

  test('absent endpoint: local config + last route, and it says so', () => {
    const lastRoute = parseRoute({ ...ROUTE })!;
    const t = text({ local: { ...local, effort: 7 }, live: null, status: { kind: 'absent' }, lastRoute });
    assert.match(t, /daemon\s+http:\/\/127\.0\.0\.1:9000/);
    assert.match(t, /backend\s+aither-orchestrator → aitherzeal-35b \(RTX 5090\)\s+\(last turn\)/);
    assert.match(t, /thinking\s+off/, 'thinking falls back to the last route');
    assert.match(t, /auto-effort\s+7 \(shell override\)/);
    assert.match(t, /lane\s+interactive · priority user/);
    assert.match(t, /no GET \/config\/live/);
    assert.ok(!/\btools\b\s+\d/.test(t), 'no tools/hooks rows without the endpoint');
  });

  test('absent endpoint AND no turn yet: honest unknowns, alias only', () => {
    const t = text({ local: { ...local, model: 'aither-orchestrator' }, live: null, status: { kind: 'absent' }, lastRoute: null });
    assert.match(t, /backend\s+aither-orchestrator\s+\(alias only — no turn yet\)/);
    assert.match(t, /thinking\s+unknown/);
  });

  test('unreachable daemon: error note carries the reason', () => {
    const t = text({ local, live: null, status: { kind: 'error', message: 'fetch failed' }, lastRoute: null });
    assert.match(t, /\/config\/live unavailable \(fetch failed\)/);
  });

  test('object-shaped auto_effort (current daemon) renders readably, never [object Object]', () => {
    const t = text({
      local,
      live: { auto_effort: { enabled: true, last_effort: 1, trivial_max_effort: 2, lean_trivial_turns: true } } as any,
      status: { kind: 'ok' }, lastRoute: null,
    });
    assert.match(t, /auto-effort\s+auto \(last 1\) · lean fast lane for effort <=2/);
    assert.ok(!t.includes('[object Object]'));
  });

  test('boolean thinking/auto_effort render on/off; array-shaped tools accepted', () => {
    const t = text({
      local, status: { kind: 'ok' }, lastRoute: null,
      live: { thinking_mode: true, auto_effort: false, tools: ['a', 'b'], hooks: [] },
    });
    assert.match(t, /thinking\s+on/);
    assert.match(t, /auto-effort\s+off/);
    assert.match(t, /tools\s+2 — a, b/);
    assert.match(t, /hooks\s+0/);
  });

  test('long tool list is capped with a +N count (never silently truncated)', () => {
    const names = Array.from({ length: 20 }, (_, i) => `t${i}`);
    const t = text({ local, status: { kind: 'ok' }, lastRoute: null, live: { tools: { count: 20, names } } });
    assert.match(t, /tools\s+20 — t0, t1, .*t11, … \+8/);
  });

  test('fetchLiveConfig classifies ok / 404 / 405 / unreachable / 500 and never throws', async () => {
    const mk = (res: any) => ({ getDetailed: async () => res });
    assert.deepEqual((await fetchLiveConfig(mk(live))).status, { kind: 'ok' });
    assert.deepEqual((await fetchLiveConfig(mk({ error: 'Not Found', status: 404 }))).status, { kind: 'absent' });
    assert.deepEqual((await fetchLiveConfig(mk({ error: 'x', status: 405 }))).status, { kind: 'absent' });
    assert.deepEqual((await fetchLiveConfig(mk({ error: 'ECONNREFUSED', status: 0 }))).status, { kind: 'error', message: 'ECONNREFUSED' });
    assert.deepEqual((await fetchLiveConfig(mk({ error: 'boom', status: 500 }))).status, { kind: 'error', message: 'HTTP 500' });
    const thrower = { getDetailed: async () => { throw new Error('kaput'); } };
    assert.deepEqual((await fetchLiveConfig(thrower)).status, { kind: 'error', message: 'kaput' });
  });

  test('buildConfigView uses the last route seen when the daemon lacks /config/live', async () => {
    resetLastRoute();
    setLastRoute(parseRoute(ROUTE), 'aither-orchestrator');
    const lines = await buildConfigView({ getDetailed: async () => ({ error: 'nf', status: 404 }) }, local);
    assert.match(strip(lines.join('\n')), /aither-orchestrator → aitherzeal-35b \(RTX 5090\)/);
    resetLastRoute();
  });
});

describe('status-bar backend segment', () => {
  const bar = [
    { key: 'brand', text: 'AI', plain: '◉ AI' },
    { key: 'node', text: '●' + ' ' + 'aither-orchestrator · up', plain: '● aither-orchestrator · up' },
    { key: 'portrait', text: 'p', plain: '❤ portrait' },
  ];
  afterEach(() => resetLastRoute());

  test('keeps the alias until a turn has landed', () => {
    assert.equal(applyRouteToBar(bar, null)[1].plain, '● aither-orchestrator · up');
    assert.equal(applyRouteToBar(bar, parseRoute({ requested: 'aither-orchestrator' }))[1].plain, '● aither-orchestrator · up');
  });

  test('shows the real served model + backend once it landed, keeps health + other segments', () => {
    const out = applyRouteToBar(bar, parseRoute(ROUTE));
    assert.equal(out[1].plain, '● aitherzeal-35b (RTX 5090) · up');
    assert.ok(strip(out[1].text).includes('aitherzeal-35b (RTX 5090)'));
    assert.ok(!strip(out[1].text).includes('aither-orchestrator'));
    assert.equal(out[0], bar[0]);
    assert.equal(out[2], bar[2]);
    assert.equal(bar[1].plain, '● aither-orchestrator · up', 'input is not mutated');
  });

  test('top-bar `backend` segment: alias until a turn lands, then the served model', () => {
    const top = [
      { key: 'brand', text: ' ◆ AitherShell', plain: ' ◆ AitherShell' },
      { key: 'backend', text: '● adk-daemon' + ' · aither-orchestrator', plain: '● adk-daemon · aither-orchestrator' },
    ];
    assert.equal(applyRouteToBar(top, null)[1].plain, '● adk-daemon · aither-orchestrator');
    const out = applyRouteToBar(top, parseRoute(ROUTE));
    assert.equal(out[1].plain, '● adk-daemon · aitherzeal-35b (RTX 5090)');
    assert.ok(strip(out[1].text).includes('adk-daemon · aitherzeal-35b (RTX 5090)'));
    assert.ok(!strip(out[1].text).includes('aither-orchestrator'));
    assert.equal(top[1].plain, '● adk-daemon · aither-orchestrator', 'input is not mutated');
  });

  test('setLastRoute only records a route that names a served model', () => {
    resetLastRoute();
    setLastRoute(parseRoute({ requested: 'x' }), 'x');
    assert.equal(getLastRoute(), null);
    setLastRoute(parseRoute(ROUTE), 'x');
    assert.equal(getLastRoute()?.servedBy, 'aitherzeal-35b');
  });
});

describe('TUI controller integration (status line + footer)', () => {
  function surfaceRecorder() {
    const rec = { status: [] as string[], out: [] as string[], traceLines: [] as string[] };
    let buf = '';
    const surface = {
      screen: {}, input: {},
      appendOutput: (t: string) => { buf += t; }, outputLine: (l: string) => { rec.out.push(l); },
      markCheckpoint: () => buf.length, replaceOutputFrom: () => {}, prependOutput: () => {},
      traceLine: (l: string) => { rec.traceLines.push(l); }, startTraceTurn: () => {}, finishTraceTurn: () => {},
      setStatus: (t: string) => { rec.status.push(t); }, setTracePanel: () => {}, getTraceWidth: () => 80,
      setTraceRowToNodeMap: () => {}, setOutputLabel: () => {}, clearPanes: () => {}, toggleTrace: () => {},
      setPendingFollowups: () => {}, getPendingFollowups: () => [], render: () => {}, focusInput: () => {},
      destroy: () => {}, pickerOpen: () => false, showPicker: async () => null, showViewer: async () => {},
      showEditor: async () => {}, runDetached: () => {}, setTimeline: () => {},
    } as unknown as TuiSurface;
    return { surface, rec };
  }

  afterEach(() => { mock.timers.reset(); resetLastRoute(); });

  test('status line shows live phase text, ticks on the clock, and names the served model', () => {
    mock.timers.enable({ apis: ['setInterval', 'Date'] });
    const { surface, rec } = surfaceRecorder();
    const r = createTuiRenderer(surface, 's1', 'hi');
    r.onEvent({ type: 'session_start', data: { agent: 'aither' } });
    r.onEvent({ type: 'phase', data: { phase: 'routing' } });
    r.onEvent({ type: 'route', data: ROUTE });
    r.onEvent({ type: 'phase', data: { phase: 'waiting_model' } });
    mock.timers.tick(3200);
    const last = strip(rec.status[rec.status.length - 1]);
    assert.match(last, /aitherzeal-35b \(RTX 5090\)/, 'served model in the status line');
    assert.match(last, /routing → waiting model \(aitherzeal-35b\) 3s · 3s/);
    assert.ok(!/║\s+3s$/.test(last), 'not the old silent timer');
    r.finish();
  });

  test('old daemon (no route/phase): status line still shows live pipeline/token activity', () => {
    mock.timers.enable({ apis: ['setInterval', 'Date'] });
    const { surface, rec } = surfaceRecorder();
    const r = createTuiRenderer(surface, 's1', 'hi');
    r.onEvent({ type: 'session_start', data: { agent: 'aither' } });
    r.onEvent({ type: 'llm_start', data: { model: 'qwen3.6' } });
    mock.timers.tick(2200);
    assert.match(strip(rec.status[rec.status.length - 1]), /waiting model \(qwen3.6\) 2s · 2s/);
    r.onEvent({ type: 'token', data: { t: 'Hi' } });
    assert.match(strip(rec.status[rec.status.length - 1]), /streaming 1 tok/);
    r.finish();
  });

  test('complete with route: footer is `alias → served (backend)` + tok + secs + ttft, and the route is remembered', () => {
    const { surface, rec } = surfaceRecorder();
    const r = createTuiRenderer(surface, 's1', 'hi');
    r.onEvent({ type: 'session_start', data: { agent: 'aither', model: 'aither-orchestrator' } });
    r.onEvent({ type: 'route', data: ROUTE });
    r.onEvent({ type: 'token', data: { t: 'hello' } });
    r.onEvent({ type: 'complete', data: { answer: 'hello', tokens_used: 56, duration_ms: 14000, ttft_ms: 12100, model: 'aither-orchestrator' } });
    const footer = strip(rec.out.find((l) => strip(l).startsWith('╰─')) || '');
    assert.equal(footer, '╰─ aither · aither-orchestrator → aitherzeal-35b (RTX 5090) · 56 tok · 14.0s · ttft 12.1s');
    assert.equal(getLastRoute()?.servedBy, 'aitherzeal-35b');
    r.finish();
  });

  test('complete carrying only route/served_by/ttft (no route event) still produces the route footer', () => {
    const { surface, rec } = surfaceRecorder();
    const r = createTuiRenderer(surface, 's1', 'hi');
    r.onEvent({ type: 'session_start', data: { agent: 'aither', model: 'aither-orchestrator' } });
    r.onEvent({ type: 'complete', data: { answer: 'ok', tokens_used: 5, duration_ms: 2000, model: 'aither-orchestrator', route: { served_by: 'aitherzeal-35b', backend_label: 'DGX pool' }, ttft_ms: 420 } });
    const footer = strip(rec.out.find((l) => strip(l).startsWith('╰─')) || '');
    assert.equal(footer, '╰─ aither · aither-orchestrator → aitherzeal-35b (DGX pool) · 5 tok · 2.0s · ttft 420ms');
    r.finish();
  });

  test('complete without any route info keeps the OLD footer text', () => {
    const { surface, rec } = surfaceRecorder();
    const r = createTuiRenderer(surface, 's1', 'hi');
    r.onEvent({ type: 'session_start', data: { agent: 'aither', model: 'aither-orchestrator' } });
    r.onEvent({ type: 'complete', data: { answer: 'ok', tokens_used: 5, duration_ms: 2000, model: 'aither-orchestrator' } });
    const footer = strip(rec.out.find((l) => strip(l).startsWith('╰─')) || '');
    assert.equal(footer, '╰─ aither · aither-orchestrator · 5 tok · 2.0s');
    assert.equal(getLastRoute(), null);
    r.finish();
  });
});

describe('plain stream renderer footer (non-TUI REPL)', () => {
  // NB: no `session_start` here — it starts an ora spinner, which segfaults on a non-TTY CI stdin.
  function capture(events: Array<{ type: string; data: Record<string, any> }>): string {
    const logs: string[] = [];
    const origLog = console.log;
    const origWrite = process.stdout.write.bind(process.stdout);
    console.log = (...a: unknown[]) => { logs.push(a.join(' ')); };
    (process.stdout as any).write = () => true;
    try {
      const r = createStreamRenderer();   // no sessionId -> nothing persisted
      for (const e of events) r.onEvent(e);
      r.finish();
    } finally { console.log = origLog; (process.stdout as any).write = origWrite; }
    return strip(logs[logs.length - 1] || '');
  }

  afterEach(() => resetLastRoute());

  test('route on complete: footer names alias → served (backend), tok, secs, ttft', () => {
    const line = capture([
      { type: 'route', data: ROUTE },
      { type: 'token', data: { t: 'hi' } },
      { type: 'complete', data: { answer: 'hi', model: 'aither-orchestrator', tokens_used: 3, ttft_ms: 900 } },
    ]);
    assert.match(line, /aither-orchestrator → aitherzeal-35b \(RTX 5090\)/);
    assert.match(line, /3 tok/);
    assert.match(line, /ttft 900ms/);
    assert.ok(!/answered by/.test(line));
    assert.equal(getLastRoute()?.servedBy, 'aitherzeal-35b');
  });

  test('no route info: old footer (model only, no arrow, no ttft)', () => {
    const line = capture([
      { type: 'token', data: { t: 'hi' } },
      { type: 'complete', data: { answer: 'hi', model: 'aither-orchestrator' } },
    ]);
    assert.ok(line.includes('aither-orchestrator'));
    assert.ok(!line.includes('→'));
    assert.ok(!line.includes('ttft'));
  });

  test('route/phase events never print trace rows', () => {
    const logs: string[] = [];
    const origLog = console.log;
    console.log = (...a: unknown[]) => { logs.push(a.join(' ')); };
    try {
      const r = createStreamRenderer();
      r.onEvent({ type: 'route', data: { ...ROUTE, detail: 'x', message: 'm' } });
      r.onEvent({ type: 'phase', data: { phase: 'routing', detail: 'classifying intent' } });
      assert.deepEqual(logs, []);
      assert.equal(r.getRoute?.()?.servedBy, 'aitherzeal-35b');
      r.finish();
    } finally { console.log = origLog; }
  });
});
