import { vi } from 'vitest'

import type { AitherApiRequest } from '@/global'

export type MockApiMatcher = (request: AitherApiRequest) => boolean

export interface MockApiResponseSpec<T = unknown> {
  body?: T
  error?: Error | string
  match?: MockApiMatcher
  method?: string
  path?: RegExp | string
  profile?: null | string
  connectionId?: null | string
}

interface RegisteredMockResponse {
  spec: MockApiResponseSpec
  spy: ReturnType<typeof vi.fn<(request: AitherApiRequest) => void>>
}

function matchesPath(pattern: RegExp | string | undefined, requestPath: string): boolean {
  if (pattern === undefined) {
    return true
  }

  if (typeof pattern === 'string') {
    return requestPath === pattern || requestPath.split('?')[0] === pattern
  }

  const lastIndex = pattern.lastIndex

  try {
    pattern.lastIndex = 0

    return pattern.test(requestPath)
  } finally {
    pattern.lastIndex = lastIndex
  }
}

const MOCK_API_STATE_SYMBOL = Symbol.for('vitest.desktopMockApiClient')

interface MockApiState {
  requests: AitherApiRequest[]
  responses: RegisteredMockResponse[]
}

function getMockApiState(): MockApiState {
  const holder = globalThis as unknown as Record<symbol, MockApiState | undefined>
  let state = holder[MOCK_API_STATE_SYMBOL]

  if (!state) {
    state = { requests: [], responses: [] }
    holder[MOCK_API_STATE_SYMBOL] = state
  }

  return state
}

/**
 * Shared in-memory fake for `window.aitherDesktop.api`, modeled after Sentry's MockApiClient.
 * Tests register expected endpoints via `addMockResponse(...)` and `resetDesktopTestState()`
 * clears all registered routes and recorded requests after each test.
 */
export class MockApiClient {
  static addMockResponse<T = unknown>(spec: MockApiResponseSpec<T>) {
    const spy = vi.fn<(request: AitherApiRequest) => void>()
    getMockApiState().responses.unshift({ spec, spy })

    return spy
  }

  static clearMockResponses(): void {
    const state = getMockApiState()
    state.responses = []
    state.requests = []
  }

  static getRequests(): readonly AitherApiRequest[] {
    return getMockApiState().requests
  }

  static findMockResponse(request: AitherApiRequest): RegisteredMockResponse | undefined {
    const method = (request.method ?? 'GET').toUpperCase()

    return getMockApiState().responses.find(({ spec }) => {
      if (spec.method !== undefined && spec.method.toUpperCase() !== method) {
        return false
      }

      if (!matchesPath(spec.path, request.path)) {
        return false
      }

      if (spec.profile !== undefined && (request.profile ?? null) !== spec.profile) {
        return false
      }

      if (spec.connectionId !== undefined && (request.connectionId ?? null) !== spec.connectionId) {
        return false
      }

      if (spec.match !== undefined && !spec.match(request)) {
        return false
      }

      return true
    })
  }

  static async dispatch<T = unknown>(request: AitherApiRequest): Promise<T> {
    getMockApiState().requests.push(request)
    const entry = MockApiClient.findMockResponse(request)

    if (!entry) {
      throw new Error(`MockApiClient: unexpected ${request.method ?? 'GET'} ${request.path}`)
    }

    entry.spy(request)

    if (entry.spec.error !== undefined) {
      throw typeof entry.spec.error === 'string' ? new Error(entry.spec.error) : entry.spec.error
    }

    return entry.spec.body as T
  }
}

/**
 * Install `MockApiClient.dispatch` on `window.aitherDesktop.api` (preserving any other
 * bridge properties already mounted on `window.aitherDesktop`).
 */
export function installMockApiClient(extraBridge: Partial<Window['aitherDesktop']> = {}) {
  const api = vi.fn(<T = unknown>(request: AitherApiRequest): Promise<T> => MockApiClient.dispatch<T>(request))
  const current = typeof window !== 'undefined' ? (window as { aitherDesktop?: Record<string, unknown> }).aitherDesktop : undefined

  Object.defineProperty(window, 'aitherDesktop', {
    configurable: true,
    value: { ...current, ...extraBridge, api },
    writable: true
  })

  return api
}
