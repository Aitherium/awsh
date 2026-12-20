import { vi } from 'vitest'

import type { AitherApiRequest } from '@/global'

/** Install a fake `window.aitherDesktop.api`, the preload bridge every REST helper sends through. */
export function installRestBridge(answer: (request: AitherApiRequest) => object) {
  const api = vi.fn(async (request: AitherApiRequest) => answer(request))

  Object.defineProperty(window, 'aitherDesktop', { configurable: true, value: { api }, writable: true })

  return api
}
