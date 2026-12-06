/**
 * live-telemetry.ts — what the daemon is ACTUALLY doing with a turn, in one place.
 *
 * Owner screenshot (2026-12-05): the footer named only the alias
 * `aither-orchestrator`, `hi` sat behind a silent `║ 14s` timer, and nothing said
 * which model/backend served the turn or how it was configured. This module is the
 * pure core of the fix (no blessed, no network, no clock reads except where a
 * caller passes `nowMs`), so the renderers, the status bars and /config all agree.
 *
 * DAEMON SSE CONTRACT (every field optional — an old daemon must still render):
 *   event: route     {requested, served_by, served_on, backend_label, lane,
 *                     priority, thinking, effort, source}
 *   event: phase     {phase: routing|recalling|prompting|waiting_model|thinking|
 *                     tool|streaming, detail, elapsed_ms, tokens}
 *   event: heartbeat {elapsed_ms, phase?, detail?, tokens?, served_by?}
 *   event: complete  {route?, served_by?, ttft_ms?, tokens_used?, ...}
 *   GET /config/live {daemon_url, identity, model_alias, resolved:{served_by,
 *                     served_on, backend_label}, thinking_mode, auto_effort, lane,
 *                     priority, scheduler_metadata, tools:{count,names[]},
 *                     hooks:[...], version}
 */
import chalk from 'chalk';
import { visibleWidth } from './tui/status-bar-fit.js';
import type { ShellConfig } from './config.js';

/* ── Route ─────────────────────────────────────────────────────────────── */

export interface RouteInfo {
  /** The alias/agent the user asked for (e.g. `aither-orchestrator`). */
  requested?: string;
  /** The real model that answered (e.g. `aitherzeal-35b`). */
  servedBy?: string;
  /** Where it ran (host / node id). */
  servedOn?: string;
  /** Human backend label (e.g. `RTX 5090`, `DGX pool`). */
  backendLabel?: string;
  lane?: string;
  priority?: string;
  /** `off` | `on` | `budget 512` ... */
  thinking?: string;
  effort?: string;
  source?: string;
  /** Genesis' MicroScheduler stand-in flag (legacy `route.cross_model`). */
  crossModel?: boolean;
}

const str = (v: unknown): string | undefined => {
  if (v == null) return undefined;
  if (typeof v === 'string') { const t = v.trim(); return t || undefined; }
  if (typeof v === 'number' || typeof v === 'boolean') return String(v);
  return undefined;
};

const isRealModel = (m: unknown): m is string =>
  typeof m === 'string' && m.trim() !== '' && m !== 'auto' && m !== 'unknown';

/**
 * Normalise a wire `route` object (snake_case) — or an already-camelCase one — into
 * a RouteInfo. Returns null when nothing usable is present, so callers can use the
 * result directly as "do we have route info?".
 */
export function parseRoute(raw: unknown): RouteInfo | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  const out: RouteInfo = {
    requested: str(r.requested ?? r.alias ?? r.model_alias),
    servedBy: str(r.served_by ?? r.servedBy ?? r.model),
    servedOn: str(r.served_on ?? r.servedOn),
    backendLabel: str(r.backend_label ?? r.backendLabel),
    lane: str(r.lane),
    priority: str(r.priority),
    thinking: str(r.thinking),
    effort: str(r.effort),
    source: str(r.source),
    crossModel: typeof r.cross_model === 'boolean' ? r.cross_model : undefined,
  };
  if (out.servedBy && !isRealModel(out.servedBy)) out.servedBy = undefined;
  for (const k of Object.keys(out) as (keyof RouteInfo)[]) if (out[k] === undefined) delete out[k];
  return Object.keys(out).length ? out : null;
}

/** Later wins per field; either side may be null. */
export function mergeRoute(base: RouteInfo | null | undefined, next: RouteInfo | null | undefined): RouteInfo | null {
  if (!base && !next) return null;
  return { ...(base || {}), ...(next || {}) };
}

/** The backend text shown in parens: the label, else where it ran. */
function backendOf(route: RouteInfo): string | undefined {
  const b = route.backendLabel || route.servedOn;
  return b && b !== route.servedBy ? b : undefined;
}

/** `aitherzeal-35b (RTX 5090)` — the served model with its backend; '' when unknown. */
export function servedShort(route: RouteInfo | null | undefined): string {
  if (!route?.servedBy) return '';
  const b = backendOf(route);
  return b ? `${route.servedBy} (${b})` : route.servedBy;
}

/**
 * `alias → served_by (backend_label)`. The arrow is dropped when alias and served
 * model are the same string. With no served model the alias alone comes back
 * (the OLD footer text), which is the fallback for daemons without route events.
 */
export function formatServed(alias: string | undefined, route: RouteInfo | null | undefined): string {
  const served = servedShort(route);
  const from = (route?.requested || alias || '').trim();
  if (!served) return from;
  if (!from || from === route!.servedBy) return served;
  return `${from} → ${served}`;
}

/** `420ms` under a second, `1.2s` above. */
export function formatMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return '';
  return ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export interface FooterInput {
  agent?: string;
  /** The alias/model name known from the stream (the OLD footer's model). */
  model?: string;
  route?: RouteInfo | null;
  tokens?: number;
  durationMs?: number;
  ttftMs?: number;
}

/**
 * The footer segments for one landed turn, in order. With route info:
 *   `aither · aither-orchestrator → aitherzeal-35b (RTX 5090) · 56 tok · 14.0s · ttft 12.1s`
 * Without it: `aither · aither-orchestrator · 56 tok · 14.0s` — the old text.
 */
export function footerParts(i: FooterInput): string[] {
  const parts: string[] = [];
  const modelText = formatServed(i.model, i.route);
  const alias = (i.route?.requested || i.model || '').trim();
  // With route info the alias leads the model segment, so an agent name equal to it
  // would print twice. Without route info the OLD text is kept byte-for-byte.
  if (i.agent && !(i.route?.servedBy && i.agent === alias)) parts.push(i.agent);
  if (modelText) parts.push(modelText);
  if (i.tokens) parts.push(`${i.tokens} tok`);
  if (i.durationMs) parts.push(`${(i.durationMs / 1000).toFixed(1)}s`);
  if (i.ttftMs != null && Number.isFinite(i.ttftMs) && i.ttftMs >= 0) parts.push(`ttft ${formatMs(i.ttftMs)}`);
  return parts;
}

/* ── Last route seen (shared across turns: status bar + /config read it) ── */

let _lastRoute: RouteInfo | null = null;
let _lastAlias = '';

export function setLastRoute(route: RouteInfo | null, alias?: string): void {
  if (route?.servedBy) _lastRoute = route;
  if (alias) _lastAlias = alias;
}
export function getLastRoute(): RouteInfo | null { return _lastRoute; }
export function getLastAlias(): string { return _lastAlias; }
export function resetLastRoute(): void { _lastRoute = null; _lastAlias = ''; }

/**
 * Status-bar backend segment (`node`): keep the alias until a turn has landed, then
 * show the real served model + backend — never just the alias. Pure over a plain
 * `{key, text, plain}` shape so it needs no import of status-banner.
 */
export function applyRouteToBar<T extends { key: string; text: string; plain: string }>(
  segs: readonly T[],
  route: RouteInfo | null | undefined,
): T[] {
  const served = servedShort(route);
  if (!served) return [...segs];
  return segs.map((s) => {
    if (s.key === 'backend') {
      // Top bar: `● <backend> · <model alias>` → `● <backend> · <served_by (label)>`.
      const bm = /^(\S)\s+(.*?)\s·\s.*$/.exec(s.plain);
      if (!bm) return s;
      const plain = `${bm[1]} ${bm[2]} · ${served}`;
      const text = s.text.slice(0, s.text.indexOf(' ') + 1) + chalk.white(bm[2]) + chalk.gray(` · ${served}`);
      return { ...s, text, plain };
    }
    if (s.key !== 'node') return s;
    // `● <name> · up`  →  `● <served_by (label)> · up`; keep the trailing health word.
    const m = /^(.*?)(\s·\s(?:up|down))$/.exec(s.plain);
    const tail = m ? m[2] : '';
    const glyph = s.plain.slice(0, 1);
    const plain = `${glyph} ${served}${tail}`;
    // Colour: reuse the glyph's escape prefix from the original text, dim the tail.
    const text = s.text.slice(0, s.text.indexOf(' ') + 1) + chalk.bold(served) + (tail ? chalk.dim(tail) : '');
    return { ...s, text, plain };
  });
}

/* ── Phase reducer ─────────────────────────────────────────────────────── */

export interface PhaseStep {
  /** Normalised phase key: routing | recalling | prompting | waiting_model | thinking | tool | streaming | <custom>. */
  key: string;
  detail?: string;
  startedMs: number;
  tokens: number;
}

export interface PhaseState {
  startedMs: number;
  trail: PhaseStep[];
  servedBy?: string;
  backendLabel?: string;
  done: boolean;
  /** Last elapsed_ms a heartbeat reported — only used when we never saw a phase. */
  daemonElapsedMs?: number;
}

export function initialPhaseState(startedMs: number): PhaseState {
  return { startedMs, trail: [], done: false };
}

const PHASE_ALIASES: Record<string, string> = {
  route: 'routing', routing: 'routing', classify: 'routing', classifying: 'routing',
  recall: 'recalling', recalling: 'recalling', memory: 'recalling', context: 'recalling', retrieval: 'recalling',
  prompt: 'prompting', prompting: 'prompting', assembling: 'prompting', assemble: 'prompting',
  waiting: 'waiting_model', waiting_model: 'waiting_model', model: 'waiting_model', llm: 'waiting_model',
  generating: 'waiting_model', queued: 'waiting_model',
  think: 'thinking', thinking: 'thinking', reasoning: 'thinking',
  tool: 'tool', tools: 'tool', tool_call: 'tool', tool_use: 'tool', tool_calling: 'tool',
  stream: 'streaming', streaming: 'streaming', answering: 'streaming',
};

export function normalizePhase(raw: unknown): string {
  const k = String(raw ?? '').trim().toLowerCase().replace(/[\s-]+/g, '_');
  return PHASE_ALIASES[k] || k;
}

/** Map a legacy `pipeline`/`context_stage`/... stage string onto a phase (or ''). */
function phaseFromStage(stage: unknown): string {
  const s = String(stage ?? '').toLowerCase();
  if (!s) return '';
  if (/(rout|classif|intent|effort|select|plan)/.test(s)) return 'routing';
  if (/(recall|memor|context|retriev|rag|neuron|knowledge|ground)/.test(s)) return 'recalling';
  if (/(prompt|assembl|compos)/.test(s)) return 'prompting';
  if (/(llm|model|generat|inference|decode)/.test(s)) return 'waiting_model';
  if (/(think|reason)/.test(s)) return 'thinking';
  if (/(tool)/.test(s)) return 'tool';
  return '';
}

function firstToolName(d: Record<string, any>): string {
  const list = Array.isArray(d.tools) ? d.tools : Array.isArray(d.tool_calls) ? d.tool_calls : null;
  const t = list?.[0];
  return String(
    (t && (t.name || t.function?.name || t.tool)) || d.name || d.tool || d.tool_name || '',
  );
}

const TERMINAL = new Set(['complete', 'done', 'error', 'llm_error', 'stream_timeout', 'stream_interrupted']);

/** Enter (or update) a phase. Consecutive same-key steps collapse into one. */
function enter(state: PhaseState, key: string, nowMs: number, detail?: string, tokens?: number): PhaseState {
  if (!key) return state;
  const trail = state.trail.slice();
  const last = trail[trail.length - 1];
  const sameTool = key === 'tool' && last?.key === 'tool' && detail && last.detail && detail !== last.detail;
  if (last && last.key === key && !sameTool) {
    trail[trail.length - 1] = {
      ...last,
      detail: detail || last.detail,
      tokens: tokens != null ? tokens : last.tokens,
    };
  } else {
    trail.push({ key, detail, startedMs: nowMs, tokens: tokens ?? 0 });
  }
  return { ...state, trail };
}

/** Add `n` tokens (estimated) or set an absolute count to the current step. */
function bump(state: PhaseState, key: string, nowMs: number, n: number): PhaseState {
  const last = state.trail[state.trail.length - 1];
  const base = last && last.key === key ? state : enter(state, key, nowMs);
  const trail = base.trail.slice();
  const cur = trail[trail.length - 1];
  trail[trail.length - 1] = { ...cur, tokens: cur.tokens + n };
  return { ...base, trail };
}

const estTokens = (text: string): number => Math.max(1, Math.round(text.length / 4));

/**
 * Fold one SSE event into the phase state. PURE: same inputs, same output. Handles
 * the new `route`/`phase`/`heartbeat{phase}` contract AND old daemons that only send
 * session_start / pipeline / thinking / tool_call / token events.
 */
export function reducePhase(
  state: PhaseState,
  event: { type: string; data?: Record<string, any> },
  nowMs: number,
): PhaseState {
  const d = event.data || {};
  const type = event.type;
  if (state.done) return state;
  if (TERMINAL.has(type)) return { ...state, done: true };

  switch (type) {
    case 'route': {
      const r = parseRoute(d);
      let next = state;
      if (r?.servedBy) next = { ...next, servedBy: r.servedBy, backendLabel: r.backendLabel || r.servedOn || next.backendLabel };
      // A route event means routing just finished; surface it if nothing else has.
      if (!next.trail.length) next = enter(next, 'routing', nowMs);
      return next;
    }
    case 'phase':
    case 'heartbeat':
    case 'keepalive': {
      let next = state;
      const served = str(d.served_by);
      if (served && isRealModel(served)) next = { ...next, servedBy: served };
      if (type !== 'phase' && d.elapsed_ms != null && Number.isFinite(Number(d.elapsed_ms))) {
        next = { ...next, daemonElapsedMs: Number(d.elapsed_ms) };
      }
      const key = normalizePhase(d.phase);
      if (!key) return next;
      const tokens = d.tokens != null && Number.isFinite(Number(d.tokens)) ? Number(d.tokens) : undefined;
      return enter(next, key, nowMs, str(d.detail), tokens);
    }
    case 'session_start':
    case 'classify':
    case 'classify_update':
    case 'model_select':
      return enter(state, 'routing', nowMs);
    case 'context_start':
    case 'context_stage':
    case 'context_assembly':
    case 'memory_recall':
    case 'neurons_start':
      return enter(state, 'recalling', nowMs);
    case 'context_done':
    case 'neurons_done':
      return state.trail.length ? state : enter(state, 'recalling', nowMs);
    case 'llm_route':
    case 'llm_start': {
      const model = str(d.model_used) || str(d.model);
      return enter(state, 'waiting_model', nowMs, isRealModel(model) ? model : undefined);
    }
    case 'thinking':
    case 'thought': {
      const text = String(d.thought || d.content || d.text || '');
      const n = d.tokens != null && Number.isFinite(Number(d.tokens)) ? Number(d.tokens) : (text ? estTokens(text) : 0);
      return n ? bump(state, 'thinking', nowMs, n) : enter(state, 'thinking', nowMs);
    }
    case 'tool_call':
      return enter(state, 'tool', nowMs, firstToolName(d) || undefined);
    case 'tool_result':
      return state;
    case 'token': {
      const t = d.t || d.token || '';
      return t ? bump(state, 'streaming', nowMs, 1) : state;
    }
    case 'answer_segment':
      return enter(state, 'streaming', nowMs);
    case 'partial':
    case 'answer':
    case 'message':
    case 'final_answer':
      return (d.answer || d.content || d.message) ? enter(state, 'streaming', nowMs) : state;
    case 'pipeline': {
      const key = phaseFromStage(d.stage ?? d.phase ?? d.name);
      return key ? enter(state, key, nowMs, undefined) : state;
    }
    default: {
      // Other stage-bearing events (e.g. `context_*` variants) only when they say so.
      if (d.stage) {
        const key = phaseFromStage(d.stage);
        if (key) return enter(state, key, nowMs);
      }
      return state;
    }
  }
}

const PHASE_LABEL: Record<string, string> = {
  routing: 'routing',
  recalling: 'recalling',
  prompting: 'prompting',
  waiting_model: 'waiting model',
  thinking: 'thinking',
  tool: 'tool',
  streaming: 'streaming',
};

export function formatElapsed(ms: number): string {
  const secs = Math.max(0, Math.floor(ms / 1000));
  if (secs < 60) return `${secs}s`;
  return `${Math.floor(secs / 60)}m ${String(secs % 60).padStart(2, '0')}s`;
}

function stepText(state: PhaseState, i: number, nowMs: number): string {
  const step = state.trail[i];
  const isCurrent = i === state.trail.length - 1;
  const endMs = isCurrent ? nowMs : state.trail[i + 1].startedMs;
  const inPhaseSecs = Math.floor(Math.max(0, endMs - step.startedMs) / 1000);
  const label = PHASE_LABEL[step.key] || step.key.replace(/_/g, ' ');
  switch (step.key) {
    case 'tool':
      return step.detail ? `tool: ${step.detail}` : 'tool';
    case 'waiting_model': {
      const model = state.servedBy || step.detail;
      return `${label}${model ? ` (${model})` : ''}${inPhaseSecs >= 1 ? ` ${inPhaseSecs}s` : ''}`;
    }
    case 'thinking':
      return step.tokens > 0 ? `${label} ${step.tokens} tok`
        : inPhaseSecs >= 1 ? `${label} ${inPhaseSecs}s` : label;
    case 'streaming':
      return step.tokens > 0 ? `${label} ${step.tokens} tok` : label;
    default:
      return step.detail && step.detail.length <= 24 && isCurrent ? `${label} (${step.detail})` : label;
  }
}

export interface PhaseLineOpts {
  /** Printable-column budget; the OLDEST steps are dropped (`…`) to fit. */
  maxWidth?: number;
  /** Append ` · 14s` total elapsed. Default true. */
  showElapsed?: boolean;
}

/**
 * The live in-flight line, e.g.
 *   routing → recalling → waiting model (aitherzeal-35b) 3s → thinking 142 tok → tool: web_search → streaming · 14s
 * Empty once the turn is done. With NO phase information at all (very old daemon,
 * nothing but a connection) it says `working · 14s` rather than going silent.
 */
export function phaseLine(state: PhaseState, nowMs: number, opts: PhaseLineOpts = {}): string {
  if (state.done) return '';
  const total = Math.max(
    nowMs - state.startedMs,
    state.trail.length ? 0 : (state.daemonElapsedMs ?? 0),
  );
  const elapsed = opts.showElapsed === false ? '' : ` · ${formatElapsed(total)}`;
  if (!state.trail.length) return `working${elapsed}`;

  const parts = state.trail.map((_, i) => stepText(state, i, nowMs));
  let ellipsis = false;
  const compose = (): string => (ellipsis ? '… → ' : '') + parts.join(' → ') + elapsed;
  const max = opts.maxWidth;
  if (max && max > 0) {
    while (parts.length > 1 && visibleWidth(compose()) > max) { parts.shift(); ellipsis = true; }
    const line = compose();
    if (visibleWidth(line) > max) return line.slice(0, Math.max(1, max - 1)) + '…';
    return line;
  }
  return compose();
}

/**
 * Event stream → status string. `events[i].atMs` is when it arrived (defaults to the
 * start, i.e. instantaneous). The pure entry point the unit tests drive.
 */
export function phaseLineFromEvents(
  events: Array<{ type: string; data?: Record<string, any>; atMs?: number }>,
  nowMs: number,
  opts: PhaseLineOpts & { startedMs?: number } = {},
): string {
  const startedMs = opts.startedMs ?? 0;
  let st = initialPhaseState(startedMs);
  for (const e of events) st = reducePhase(st, e, e.atMs ?? startedMs);
  return phaseLine(st, nowMs, opts);
}

/* ── /config ───────────────────────────────────────────────────────────── */

/** Shape of `GET /config/live` — every field optional (daemon versions differ). */
export interface LiveConfig {
  daemon_url?: string;
  identity?: string;
  model_alias?: string;
  resolved?: { served_by?: string; served_on?: string; backend_label?: string };
  thinking_mode?: string | boolean;
  auto_effort?: string | number | boolean | Record<string, unknown>;
  lane?: string;
  priority?: string;
  scheduler_metadata?: Record<string, unknown>;
  tools?: { count?: number; names?: string[] } | string[];
  hooks?: unknown[];
  version?: string;
}

/** What the shell itself knows without asking the daemon (ShellConfig subset). */
export interface LocalConfigView {
  genesisUrl: string;
  defaultAgent?: string;
  model?: string;
  effort?: number;
  inferenceMode?: string;
  backendType?: string;
  backendName?: string;
  sessionId?: string;
}

/** The local view of a ShellConfig (what /config prints when the daemon can't say). */
export function localConfigView(c: ShellConfig): LocalConfigView {
  return {
    genesisUrl: c.genesisUrl,
    defaultAgent: c.defaultAgent,
    model: c.model,
    effort: c.effort,
    inferenceMode: c.inferenceMode,
    backendType: c.backendType,
    backendName: c.backendName,
    sessionId: c.sessionId,
  };
}

export type LiveConfigStatus =
  | { kind: 'ok' }
  | { kind: 'absent' }                       // 404/405: daemon predates /config/live
  | { kind: 'error'; message: string };      // unreachable / 5xx

export interface ConfigViewInput {
  local: LocalConfigView;
  live: LiveConfig | null;
  status: LiveConfigStatus;
  lastRoute: RouteInfo | null;
}

const onOff = (v: unknown): string => (typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v));

function compactMeta(meta: Record<string, unknown> | undefined, max = 6): string {
  if (!meta || typeof meta !== 'object') return '';
  const pairs: string[] = [];
  for (const [k, v] of Object.entries(meta)) {
    if (v == null || typeof v === 'object') continue;
    pairs.push(`${k}=${String(v)}`);
    if (pairs.length >= max) break;
  }
  return pairs.join(' ');
}

/** `auto_effort` is a scalar on older daemons and an object (`{enabled, last_effort,
 *  trivial_max_effort, lean_trivial_turns, ...}`) on the current one. */
function autoEffortText(v: unknown): string {
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>;
    let head = o.enabled === false ? 'off' : 'auto';
    if (o.last_effort != null) head += ` (last ${String(o.last_effort)})`;
    const parts = [head];
    if (o.lean_trivial_turns) parts.push(`lean fast lane for effort <=${String(o.trivial_max_effort ?? 2)}`);
    return parts.join(' · ');
  }
  return onOff(v);
}

function hookName(h: unknown): string {
  if (typeof h === 'string') return h;
  if (h && typeof h === 'object') {
    const o = h as Record<string, unknown>;
    return String(o.name ?? o.event ?? o.id ?? o.type ?? JSON.stringify(h)).slice(0, 40);
  }
  return String(h);
}

function listWithMore(names: string[], max: number): string {
  if (names.length <= max) return names.join(', ');
  return `${names.slice(0, max).join(', ')}, … +${names.length - max}`;
}

/**
 * The `/config` readout, as plain lines (callers paint nothing further). PURE.
 * Live values win; with no `/config/live` it prints what the shell knows locally plus
 * the last `route` seen, and says the endpoint is absent.
 */
export function formatConfigView(input: ConfigViewInput): string[] {
  const { local, live, status, lastRoute } = input;
  const L = (label: string, value: string): string => `  ${label.padEnd(12)}${value}`;
  const lines: string[] = [];
  const dim = (s: string) => chalk.dim(s);

  lines.push(chalk.bold('  CONFIG') + dim(status.kind === 'ok' ? '   live from daemon /config/live' : '   local view'));
  lines.push(L('daemon', (live?.daemon_url || local.genesisUrl) + (live?.version ? dim(`  v${live.version.replace(/^v/, '')}`) : '')));
  const identity = live?.identity || local.defaultAgent;
  if (identity) lines.push(L('identity', identity));

  // alias → live resolved backend (or the last route we saw).
  const alias = live?.model_alias || lastRoute?.requested || local.model || local.backendName || local.defaultAgent || '';
  const liveRoute: RouteInfo | null = live?.resolved
    ? parseRoute({ ...live.resolved, requested: alias })
    : null;
  const routeForBackend = liveRoute?.servedBy ? liveRoute : lastRoute;
  const backend = formatServed(alias, routeForBackend);
  const fromLive = !!liveRoute?.servedBy;
  if (backend) {
    lines.push(L('backend', backend + dim(routeForBackend?.servedBy ? (fromLive ? '' : '  (last turn)') : '  (alias only — no turn yet)')));
  } else {
    lines.push(L('backend', dim('unknown — no turn has landed yet')));
  }

  const thinking = live?.thinking_mode ?? lastRoute?.thinking;
  lines.push(L('thinking', thinking != null ? onOff(thinking) : dim('unknown')));
  const effort = live?.auto_effort ?? (local.effort != null ? `${local.effort} (shell override)` : lastRoute?.effort);
  lines.push(L('auto-effort', effort != null ? autoEffortText(effort) : dim('unknown')));
  const lane = live?.lane ?? lastRoute?.lane;
  const priority = live?.priority ?? lastRoute?.priority;
  lines.push(L('lane', [lane, priority ? `priority ${priority}` : ''].filter(Boolean).join(' · ') || dim('unknown')));
  const sched = compactMeta(live?.scheduler_metadata);
  if (sched) lines.push(L('scheduler', sched));

  if (live) {
    const t = live.tools;
    const names = Array.isArray(t) ? t.map(String) : (t?.names || []).map(String);
    const count = Array.isArray(t) ? t.length : (t?.count ?? names.length);
    lines.push(L('tools', count ? `${count}${names.length ? ` — ${listWithMore(names, 12)}` : ''}` : '0'));
    const hooks = (live.hooks || []).map(hookName);
    lines.push(L('hooks', hooks.length ? `${hooks.length} — ${listWithMore(hooks, 8)}` : '0'));
  }

  if (local.inferenceMode) lines.push(L('inference', local.inferenceMode));
  if (local.sessionId) lines.push(L('session', local.sessionId.slice(0, 12)));

  if (status.kind === 'absent') {
    lines.push('');
    lines.push(dim('  note: this daemon has no GET /config/live (older build) — showing local config + last route.'));
  } else if (status.kind === 'error') {
    lines.push('');
    lines.push(dim(`  note: /config/live unavailable (${status.message}) — showing local config + last route.`));
  }
  return lines;
}

/** Minimal client surface /config needs (GenesisClient satisfies it). */
export interface ConfigClientLike {
  getDetailed(path: string): Promise<any>;
}

/**
 * Fetch `/config/live` and classify the outcome. Never throws: a daemon without the
 * endpoint (404/405) is a normal, supported state.
 */
export async function fetchLiveConfig(client: ConfigClientLike): Promise<{ live: LiveConfig | null; status: LiveConfigStatus }> {
  let res: any;
  try { res = await client.getDetailed('/config/live'); }
  catch (e: any) { return { live: null, status: { kind: 'error', message: String(e?.message || e).slice(0, 80) } }; }
  if (res && typeof res === 'object' && 'error' in res && res.error) {
    const code = Number(res.status) || 0;
    if (code === 404 || code === 405) return { live: null, status: { kind: 'absent' } };
    return { live: null, status: { kind: 'error', message: code ? `HTTP ${code}` : String(res.error).slice(0, 80) } };
  }
  if (!res || typeof res !== 'object') return { live: null, status: { kind: 'absent' } };
  return { live: res as LiveConfig, status: { kind: 'ok' } };
}

/** One-call helper: lines for `/config`, from the daemon + local shell config. */
export async function buildConfigView(client: ConfigClientLike, local: LocalConfigView): Promise<string[]> {
  const { live, status } = await fetchLiveConfig(client);
  return formatConfigView({ local, live, status, lastRoute: getLastRoute() });
}
