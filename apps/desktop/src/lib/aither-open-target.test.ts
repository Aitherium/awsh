import { describe, expect, it } from 'vitest'

import {
  normalizeAitherOpenString,
  pathFromAitherDeepLink,
  pathFromOpenDeepLink,
  resolveAitherOpenPath
} from './aither-open-target'

describe('normalizeAitherOpenString', () => {
  it('accepts hash-router paths and strips a leading hash', () => {
    expect(normalizeAitherOpenString('/index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeAitherOpenString('#/index-network/intent/1')).toBe('/index-network/intent/1')
  })

  it('maps plugin-scoped aither:// deep links to the same path', () => {
    expect(normalizeAitherOpenString('aither://index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeAitherOpenString('aither://index-network/intent/1?focus=true')).toBe(
      '/index-network/intent/1?focus=true'
    )
  })

  it('maps aither://open/… deep links by stripping the open host', () => {
    expect(normalizeAitherOpenString('aither://open/index-network/intent/1')).toBe('/index-network/intent/1')
    expect(normalizeAitherOpenString('aither://open/settings/plugins')).toBe('/settings/plugins')
  })

  it('rejects reserved aither kinds and unsafe paths', () => {
    expect(normalizeAitherOpenString('aither://blueprint/morning-brief')).toBeNull()
    expect(normalizeAitherOpenString('aither://plugin/install')).toBeNull()
    expect(normalizeAitherOpenString('https://example.com/x')).toBeNull()
    expect(normalizeAitherOpenString('/../etc/passwd')).toBeNull()
    expect(normalizeAitherOpenString('index-network')).toBeNull()
  })
})

describe('resolveAitherOpenPath', () => {
  it('merges structured path + params', () => {
    expect(resolveAitherOpenPath({ path: '/index-network/intent/1', params: { focus: 'true' } })).toBe(
      '/index-network/intent/1?focus=true'
    )
  })

  it('resolves href the same as a bare string', () => {
    expect(resolveAitherOpenPath({ href: 'aither://index-network/intent/1' })).toBe('/index-network/intent/1')
  })
})

describe('pathFromAitherDeepLink', () => {
  it('builds the navigate path from a plugin-scoped deep-link payload', () => {
    expect(pathFromAitherDeepLink('index-network', 'intent/1')).toBe('/index-network/intent/1')
  })

  it('builds the navigate path from aither://open/… payloads', () => {
    expect(pathFromOpenDeepLink('index-network/intent/1')).toBe('/index-network/intent/1')
    expect(pathFromAitherDeepLink('open', 'agent/42')).toBe('/agent/42')
  })

  it('ignores reserved kinds', () => {
    expect(pathFromAitherDeepLink('blueprint', 'morning-brief')).toBeNull()
    expect(pathFromAitherDeepLink('plugin', 'install')).toBeNull()
  })
})
