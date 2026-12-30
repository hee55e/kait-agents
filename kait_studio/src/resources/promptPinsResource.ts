import type {
  SessionPromptPinsDocument,
  SessionPromptPinsUpdateRequest,
} from '../api/promptPins.contract'
import type { PromptPinsApi } from '../api/promptPinsApi'

const DEFAULT_TTL_MS = 15_000

interface PromptPinsCacheEntry {
  value: SessionPromptPinsDocument | null
  promise: Promise<SessionPromptPinsDocument> | null
  expiresAt: number
}

interface LoadPromptPinsOptions {
  force?: boolean
  ttlMs?: number
  signal?: AbortSignal
}

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function normalizeSessionId(sessionId: string): string {
  const normalized = sessionId.trim()
  if (!normalized) throw new Error('sessionId is required')
  return normalized
}

function forConsumer<T>(promise: Promise<T>, signal?: AbortSignal): Promise<T> {
  if (!signal) return promise
  if (signal.aborted) return Promise.reject(new DOMException('Aborted', 'AbortError'))
  return new Promise<T>((resolve, reject) => {
    const abort = () => reject(new DOMException('Aborted', 'AbortError'))
    signal.addEventListener('abort', abort, { once: true })
    promise.then(resolve, reject).finally(() => signal.removeEventListener('abort', abort))
  })
}

export function createPromptPinsResource(api: PromptPinsApi) {
  const entries = new Map<string, PromptPinsCacheEntry>()

  const getEntry = (sessionId: string): PromptPinsCacheEntry => {
    const existing = entries.get(sessionId)
    if (existing) return existing
    const created: PromptPinsCacheEntry = { value: null, promise: null, expiresAt: 0 }
    entries.set(sessionId, created)
    return created
  }

  const load = async (
    sessionId: string,
    options?: LoadPromptPinsOptions,
  ): Promise<SessionPromptPinsDocument> => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const entry = getEntry(normalizedSessionId)
    const force = options?.force === true
    const ttlMs = options?.ttlMs ?? DEFAULT_TTL_MS

    if (!force && entry.value && entry.expiresAt > nowMs()) return entry.value
    if (!force && entry.promise) return forConsumer(entry.promise, options?.signal)

    const requestPromise = api.getSessionPromptPins(normalizedSessionId)
      .then((response) => {
        if (entry.promise === requestPromise) {
          entry.value = response
          entry.expiresAt = nowMs() + ttlMs
        }
        return response
      })
      .finally(() => {
        if (entry.promise === requestPromise) entry.promise = null
      })
    entry.promise = requestPromise
    return forConsumer(requestPromise, options?.signal)
  }

  const update = async (
    sessionId: string,
    request: SessionPromptPinsUpdateRequest,
  ): Promise<SessionPromptPinsDocument> => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const response = await api.updateSessionPromptPins(normalizedSessionId, request)
    const entry = getEntry(normalizedSessionId)
    entry.value = response
    entry.expiresAt = nowMs() + DEFAULT_TTL_MS
    return response
  }

  /**
   * A 409 already carries the authoritative document. Adopting it here keeps a
   * stale tab from re-reading a value it was just told is wrong.
   */
  const adopt = (sessionId: string, document: SessionPromptPinsDocument): void => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const entry = getEntry(normalizedSessionId)
    entry.value = document
    entry.expiresAt = nowMs() + DEFAULT_TTL_MS
  }

  const invalidate = (sessionId?: string): void => {
    if (sessionId === undefined) {
      entries.clear()
      return
    }
    entries.delete(normalizeSessionId(sessionId))
  }

  const peek = (sessionId: string): SessionPromptPinsDocument | null => {
    return entries.get(normalizeSessionId(sessionId))?.value ?? null
  }

  return { load, update, adopt, invalidate, peek }
}

export type PromptPinsResource = ReturnType<typeof createPromptPinsResource>
