import { describe, expect, it } from 'vitest'

import { isAitherCloudUrl } from './aither-cloud'

describe('isAitherCloudUrl', () => {
  it('recognises production and staging agent hosts, nothing else', () => {
    expect(isAitherCloudUrl('https://ares-3009.agents.nousresearch.com')).toBe(true)
    expect(isAitherCloudUrl('https://ares--app.agents.staging-nousresearch.com/')).toBe(true)
    expect(isAitherCloudUrl('https://agents.nousresearch.com.evil.example')).toBe(false)
    expect(isAitherCloudUrl('https://my-box.tailnet.ts.net')).toBe(false)
    expect(isAitherCloudUrl('not a url')).toBe(false)
    expect(isAitherCloudUrl(undefined)).toBe(false)
  })
})
