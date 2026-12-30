import type {
  SessionToolAuthorizationDocument,
  SessionToolAuthorizationEffectiveRequest,
  SessionToolAuthorizationEffectiveResponse,
  SessionToolAuthorizationUpdateRequest,
} from '../api/sessionToolAuthorization.contract'
import type { SessionToolAuthorizationApi } from '../api/sessionToolAuthorizationApi'

const DEFAULT_TTL_MS = 30_000

interface SessionToolAuthorizationCacheEntry {
  value: SessionToolAuthorizationDocument | null
  promise: Promise<SessionToolAuthorizationDocument> | null
  expiresAt: number
}

interface SessionToolAuthorizationEffectiveCacheEntry {
  value: SessionToolAuthorizationEffectiveResponse | null
  promise: Promise<SessionToolAuthorizationEffectiveResponse> | null
  expiresAt: number
}

interface LoadSessionToolAuthorizationOptions {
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

function effectiveCacheKey(sessionId: string, request: SessionToolAuthorizationEffectiveRequest): string {
  return [
    sessionId,
    request.connector_instance_id?.trim().toLowerCase() || '',
    request.tool_name.trim().toLowerCase(),
    request.action?.trim().toLowerCase() || '',
  ].join('|')
}

export function createSessionToolAuthorizationResource(api: SessionToolAuthorizationApi) {
  const entries = new Map<string, SessionToolAuthorizationCacheEntry>()
  const effectiveEntries = new Map<string, SessionToolAuthorizationEffectiveCacheEntry>()

  const getEntry = (sessionId: string): SessionToolAuthorizationCacheEntry => {
    const existing = entries.get(sessionId)
    if (existing) return existing
    const created: SessionToolAuthorizationCacheEntry = {
      value: null,
      promise: null,
      expiresAt: 0,
    }
    entries.set(sessionId, created)
    return created
  }

  const load = async (
    sessionId: string,
    options?: LoadSessionToolAuthorizationOptions,
  ): Promise<SessionToolAuthorizationDocument> => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const entry = getEntry(normalizedSessionId)
    const force = options?.force === true
    const ttlMs = options?.ttlMs ?? DEFAULT_TTL_MS

    if (!force && entry.value && entry.expiresAt > nowMs()) return entry.value
    if (!force && entry.promise) return forConsumer(entry.promise, options?.signal)

    const requestPromise = api.getSessionToolAuthorization(normalizedSessionId)
      .then((response) => {
        if (entry.promise === requestPromise) {
          entry.value = response.document
          entry.expiresAt = nowMs() + ttlMs
        }
        return response.document
      })
      .finally(() => {
        if (entry.promise === requestPromise) entry.promise = null
      })
    entry.promise = requestPromise
    return forConsumer(requestPromise, options?.signal)
  }

  const resolveEffective = async (
    sessionId: string,
    request: SessionToolAuthorizationEffectiveRequest,
    options?: LoadSessionToolAuthorizationOptions,
  ): Promise<SessionToolAuthorizationEffectiveResponse> => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const key = effectiveCacheKey(normalizedSessionId, request)
    const existing = effectiveEntries.get(key) || { value: null, promise: null, expiresAt: 0 }
    if (!effectiveEntries.has(key)) effectiveEntries.set(key, existing)
    const force = options?.force === true
    const ttlMs = options?.ttlMs ?? DEFAULT_TTL_MS

    if (!force && existing.value && existing.expiresAt > nowMs()) return existing.value
    if (!force && existing.promise) return forConsumer(existing.promise, options?.signal)

    const requestPromise = api.getEffectiveSessionToolAuthorization(normalizedSessionId, request)
      .then((response) => {
        if (existing.promise === requestPromise) {
          existing.value = response
          existing.expiresAt = nowMs() + ttlMs
        }
        return response
      })
      .finally(() => {
        if (existing.promise === requestPromise) existing.promise = null
      })
    existing.promise = requestPromise
    return forConsumer(requestPromise, options?.signal)
  }

  const update = async (
    sessionId: string,
    request: SessionToolAuthorizationUpdateRequest,
  ): Promise<SessionToolAuthorizationDocument> => {
    const normalizedSessionId = normalizeSessionId(sessionId)
    const response = await api.updateSessionToolAuthorization(normalizedSessionId, request)
    const entry = getEntry(normalizedSessionId)
    entry.value = response.document
    entry.expiresAt = nowMs() + DEFAULT_TTL_MS
    Array.from(effectiveEntries.keys()).forEach((key) => {
      if (key.startsWith(`${normalizedSessionId}|`)) effectiveEntries.delete(key)
    })
    return response.document
  }

  const invalidate = (sessionId?: string): void => {
    if (sessionId === undefined) {
      entries.clear()
      effectiveEntries.clear()
      return
    }
    const normalizedSessionId = normalizeSessionId(sessionId)
    entries.delete(normalizedSessionId)
    Array.from(effectiveEntries.keys()).forEach((key) => {
      if (key.startsWith(`${normalizedSessionId}|`)) effectiveEntries.delete(key)
    })
  }

  const peek = (sessionId: string): SessionToolAuthorizationDocument | null => {
    return entries.get(normalizeSessionId(sessionId))?.value ?? null
  }

  return { load, resolveEffective, update, invalidate, peek }
}

export type SessionToolAuthorizationResource = ReturnType<typeof createSessionToolAuthorizationResource>
