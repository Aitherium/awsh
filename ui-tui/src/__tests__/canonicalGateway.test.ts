import { canonicalRequest, canonicalResult, sharedControlParams } from '@aither/shared/gateway-canonical'
import { expect, it } from 'vitest'

import type { GatewayRpc } from '../app/interfaces.js'
import { launchRouteServes, localCreationOptions } from '../launchOptions.js'

it.each(['AITHER_SAFE_MODE', 'AITHER_IGNORE_USER_CONFIG'])('carries %s on the launching session policy', flag => {
  const field = flag === 'AITHER_SAFE_MODE' ? 'safe_mode' : 'ignore_user_config'
  const options = localCreationOptions({ [flag]: '1' } as NodeJS.ProcessEnv)
  expect(options[field]).toBe(true)
  expect(localCreationOptions({ [flag]: '0' } as NodeJS.ProcessEnv)).not.toHaveProperty(field)
  const contract = { sources: ['tui'], parameters: ['source', 'request_id', field] }
  expect(canonicalRequest('session.create', { ...options, request_id: 'owned' }, contract).params[field]).toBe(true)
})

it('retains prepared identity and rejects unsupported TUI launch policy instead of impersonating CLI', () => {
  const contract = { sources: ['tui'], parameters: ['request_id', 'source', 'model', 'cwd', 'toolsets'] }
  expect(canonicalRequest('session.create', { request_id: 'fresh', model: 'local-model', cwd: '/tmp/project' }, contract)).toEqual({ method: 'session.create', params: { request_id: 'fresh', source: 'tui', model: 'local-model', cwd: '/tmp/project' } })
  expect(() => canonicalRequest('session.create', {}, { sources: ['cli'], parameters: [] })).toThrow('tui')
  expect(() => canonicalRequest('session.create', { yolo: true }, contract)).toThrow('yolo')
  expect(canonicalRequest('prompt.submit', { session_id: 'sid', submission_id: 'prepared-id', text: 'hello', queued: true }, contract).params).toEqual({ session_id: 'sid', input_id: 'prepared-id', text: 'hello', queued: true })
  expect(sharedControlParams({ sharedControl: { session_id: 'sid', execution_generation: 9, prompt_id: 'approval-9' } })).toEqual({ session_id: 'sid', execution_generation: 9, prompt_id: 'approval-9' })
  const receipt = canonicalResult('prompt.submit', { admission_id: 'server-admission', ref: { profile_id: '/tmp/profile', session_id: 'sid' }, status: 'queued' }, { input_id: 'prepared-id' })
  expect(receipt).toMatchObject({ admission_id: 'server-admission', input_id: 'prepared-id', target_profile_home: '/tmp/profile', target_session_id: 'sid' })
})

it('carries -s/--checkpoints/--pass-session-id/--accept-hooks (and exported AITHER_ACCEPT_HOOKS=1) onto session.create', () => {
  const options = localCreationOptions({ AITHER_TUI_SKILLS: 'a, b,a', AITHER_TUI_CHECKPOINTS: '1',
    AITHER_TUI_PASS_SESSION_ID: '1', AITHER_ACCEPT_HOOKS: '1' } as NodeJS.ProcessEnv)

  expect(options).toEqual({ skills: ['a', 'b'], checkpoints: true, pass_session_id: true, accept_hooks: true })
  expect(localCreationOptions({ AITHER_ACCEPT_HOOKS: '0', AITHER_TUI_SKILLS: ' , ' } as NodeJS.ProcessEnv)).toEqual({})
  const contract = { sources: ['tui'], parameters: ['request_id', 'source', ...Object.keys(options)] }
  expect(canonicalRequest('session.create', { request_id: 'owned', ...options }, contract).params).toMatchObject(options)
})

it('rebuilds --max-turns from the launcher environment as the integer the session policy requires', () => {
  const options = localCreationOptions({ AITHER_TUI_MAX_TURNS: '5', AITHER_MODEL: 'local-model' } as NodeJS.ProcessEnv)
  expect(options.max_turns).toBe(5)
  expect(localCreationOptions({} as NodeJS.ProcessEnv)).not.toHaveProperty('max_turns')
  // The pre-gateway "unlimited" spellings reach session.create as values the policy reads, never NaN/null.
  const wire = (value: string) => JSON.parse(JSON.stringify(localCreationOptions({ AITHER_TUI_MAX_TURNS: value } as NodeJS.ProcessEnv))).max_turns
  expect(['0', '-1', 'none', 'unlimited'].map(wire)).toEqual([0, -1, 'none', 'unlimited'])
})

it('carries `aither --tui --yolo` (AITHER_YOLO_MODE) onto session.create as the frozen launch flag', () => {
  expect(localCreationOptions({ AITHER_YOLO_MODE: '1' } as NodeJS.ProcessEnv).yolo).toBe(true)
  expect(localCreationOptions({ AITHER_YOLO_MODE: '0' } as NodeJS.ProcessEnv)).not.toHaveProperty('yolo')
  expect(localCreationOptions({} as NodeJS.ProcessEnv)).not.toHaveProperty('yolo')
})

it('carries `aither --tui --ignore-rules` (AITHER_IGNORE_RULES) onto session.create as the frozen launch flag', () => {
  expect(localCreationOptions({ AITHER_IGNORE_RULES: '1' } as NodeJS.ProcessEnv).ignore_rules).toBe(true)
  expect(localCreationOptions({ AITHER_IGNORE_RULES: '0' } as NodeJS.ProcessEnv)).not.toHaveProperty('ignore_rules')
  expect(localCreationOptions({} as NodeJS.ProcessEnv)).not.toHaveProperty('ignore_rules')
})

it('sends the launcher\'s client environment (LC-8, T3) only to a gateway that takes it', () => {
  const options = localCreationOptions({ AITHER_TUI_CLIENT_ENV: JSON.stringify({ PATH: '/client/bin' }) } as NodeJS.ProcessEnv)
  expect(options.client_env).toEqual({ PATH: '/client/bin' })
  const takes = { sources: ['tui'], parameters: ['request_id', 'source', 'client_env'] }
  expect(canonicalRequest('session.create', { request_id: 'r', ...options }, takes).params.client_env).toEqual({ PATH: '/client/bin' })
  // An older gateway has no such field: the launch goes ahead without it rather than failing.
  const older = { sources: ['tui'], parameters: ['request_id', 'source'] }
  expect(canonicalRequest('session.create', { request_id: 'r', ...options }, older).params).not.toHaveProperty('client_env')

  for (const raw of ['not json', '[]', '{"PATH": 1}']) {
    expect(localCreationOptions({ AITHER_TUI_CLIENT_ENV: raw } as NodeJS.ProcessEnv)).not.toHaveProperty('client_env')
  }
})

it('carries AITHER_TUI_BASE_URL and AITHER_TUI_API_KEY onto session.create', () => {
  const options = localCreationOptions({
    AITHER_TUI_BASE_URL: 'http://127.0.0.1:8080/v1',
    AITHER_TUI_API_KEY: 'sk-launch-test',
    AITHER_MODEL: 'local-model',
  } as NodeJS.ProcessEnv)
  expect(options).toMatchObject({
    base_url: 'http://127.0.0.1:8080/v1',
    api_key: 'sk-launch-test',
    model: 'local-model',
  })
  const contract = { sources: ['tui'], parameters: ['request_id', 'source', 'base_url', 'api_key', 'model'] }
  expect(canonicalRequest('session.create', { request_id: 'r', ...options }, contract).params).toMatchObject({
    base_url: 'http://127.0.0.1:8080/v1',
    api_key: 'sk-launch-test',
    model: 'local-model',
  })
})

it('trims launch env overrides and ignores whitespace-only AITHER_TUI_BASE_URL / AITHER_TUI_API_KEY', async () => {
  expect(localCreationOptions({
    AITHER_TUI_BASE_URL: '   ',
    AITHER_TUI_API_KEY: ' \t\n ',
    AITHER_MODEL: '   ',
    AITHER_TUI_PROVIDER: '   ',
    AITHER_CWD: '   ',
  } as NodeJS.ProcessEnv)).toEqual({})

  let rpcCalls = 0
  const fakeRpc: GatewayRpc = async () => {
    rpcCalls += 1
    return null
  }

  expect(await launchRouteServes(fakeRpc, {
    AITHER_TUI_BASE_URL: '   ',
    AITHER_TUI_API_KEY: '   ',
    AITHER_TUI_PROVIDER: '   ',
  } as NodeJS.ProcessEnv)).toBe(false)
  expect(rpcCalls).toBe(0)

  expect(localCreationOptions({
    AITHER_TUI_BASE_URL: '  http://127.0.0.1:8080/v1  ',
    AITHER_TUI_API_KEY: '  sk-trimmed  ',
    AITHER_MODEL: '  local-model  ',
    AITHER_TUI_PROVIDER: '  custom  ',
    AITHER_CWD: '/tmp/project',
  } as NodeJS.ProcessEnv)).toEqual({
    base_url: 'http://127.0.0.1:8080/v1',
    api_key: 'sk-trimmed',
    model: 'local-model',
    provider: 'custom',
    cwd: '/tmp/project',
  })

  expect(await launchRouteServes(fakeRpc, {
    AITHER_TUI_BASE_URL: '  http://127.0.0.1:8080/v1  ',
  } as NodeJS.ProcessEnv)).toBe(true)
  expect(rpcCalls).toBe(0)
})
