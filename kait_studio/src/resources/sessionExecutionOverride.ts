import apiClient from '../api/client'
import { createSessionExecutionOverrideApi } from '../api/sessionExecutionOverrideApi'
import type {
  SessionExecutionOptionsResponse,
  SessionExecutionOverrideDocument,
  SessionExecutionOverrideUpdateRequest,
} from '../api/sessionExecutionOverride.contract'

const DEFAULT_TTL_MS = 15_000
const OPTIONS_TTL_MS = 5 * 60_000

interface CacheEntry<T> {
  value: T | null
  promise: Promise<T> | null
  expiresAt: number
  generation: number
}

interface LoadOptions {
  force?: boolean
  ttlMs?: number
  signal?: AbortSignal
}

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function normalizeKey(value: string, label: string): string {
  const normalized = value.trim()
  if (!normalized) throw new Error(`${label} is required`)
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

export function createSessionExecutionOverrideResource(api: ReturnType<typeof createSessionExecutionOverrideApi>) {
  const documents = new Map<string, CacheEntry<SessionExecutionOverrideDocument>>()
  const options = new Map<string, CacheEntry<SessionExecutionOptionsResponse>>()

  const entryFor = <T>(): CacheEntry<T> => {
    const created: CacheEntry<T> = { value: null, promise: null, expiresAt: 0, generation: 0 }
    return created
  }

  const documentEntry = (sessionId: string): CacheEntry<SessionExecutionOverrideDocument> => {
    const existing = documents.get(sessionId)
    if (existing) return existing
    const created = entryFor<SessionExecutionOverrideDocument>()
    documents.set(sessionId, created)
    return created
  }

  const optionsEntry = (aiInstanceId: string): CacheEntry<SessionExecutionOptionsResponse> => {
    const existing = options.get(aiInstanceId)
    if (existing) return existing
    const created = entryFor<SessionExecutionOptionsResponse>()
    options.set(aiInstanceId, created)
    return created
  }

  const load = async (
    sessionId: string,
    loadOptions?: LoadOptions,
  ): Promise<SessionExecutionOverrideDocument> => {
    const key = normalizeKey(sessionId, 'sessionId')
    const entry = documentEntry(key)
    const force = loadOptions?.force === true
    const ttlMs = loadOptions?.ttlMs ?? DEFAULT_TTL_MS
    if (!force && entry.value && entry.expiresAt > nowMs()) return entry.value
    if (!force && entry.promise) return forConsumer(entry.promise, loadOptions?.signal)
    const generation = entry.generation

    const requestPromise = api
      .getSessionExecutionOverride(key)
      .then((response) => {
        // A write that landed while this read was in flight is authoritative;
        // the older read must not clobber it, and its consumer must not be
        // handed the superseded document.
        if (entry.promise === requestPromise && entry.generation === generation) {
          entry.value = response
          entry.expiresAt = nowMs() + ttlMs
          return response
        }
        return entry.value ?? response
      })
      .finally(() => {
        if (entry.promise === requestPromise) entry.promise = null
      })
    entry.promise = requestPromise
    return forConsumer(requestPromise, loadOptions?.signal)
  }

  const update = async (
    sessionId: string,
    request: SessionExecutionOverrideUpdateRequest,
    updateOptions?: { aiInstanceId?: string | null },
  ): Promise<SessionExecutionOverrideDocument> => {
    const key = normalizeKey(sessionId, 'sessionId')
    const response = await api.updateSessionExecutionOverride(key, request, updateOptions)
    const entry = documentEntry(key)
    entry.value = response
    entry.generation += 1
    entry.expiresAt = nowMs() + DEFAULT_TTL_MS
    return response
  }

  /** Adopt the authoritative document a 409 already carried. */
  const adopt = (sessionId: string, document: SessionExecutionOverrideDocument): void => {
    const key = normalizeKey(sessionId, 'sessionId')
    const entry = documentEntry(key)
    entry.value = document
    entry.generation += 1
    entry.expiresAt = nowMs() + DEFAULT_TTL_MS
  }

  const loadOptions = async (
    aiInstanceId: string,
    loadOptionsArg?: LoadOptions,
  ): Promise<SessionExecutionOptionsResponse> => {
    const key = normalizeKey(aiInstanceId, 'aiInstanceId')
    const entry = optionsEntry(key)
    const force = loadOptionsArg?.force === true
    const ttlMs = loadOptionsArg?.ttlMs ?? OPTIONS_TTL_MS
    if (!force && entry.value && entry.expiresAt > nowMs()) return entry.value
    if (!force && entry.promise) return forConsumer(entry.promise, loadOptionsArg?.signal)

    const requestPromise = api
      .getSessionExecutionOptions(key)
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
    return forConsumer(requestPromise, loadOptionsArg?.signal)
  }

  const invalidate = (sessionId?: string): void => {
    if (sessionId === undefined) {
      documents.clear()
      options.clear()
      return
    }
    documents.delete(normalizeKey(sessionId, 'sessionId'))
  }

  const peek = (sessionId: string): SessionExecutionOverrideDocument | null =>
    documents.get(normalizeKey(sessionId, 'sessionId'))?.value ?? null

  return { load, update, adopt, loadOptions, invalidate, peek }
}

export type SessionExecutionOverrideResource = ReturnType<typeof createSessionExecutionOverrideResource>

export const sessionExecutionOverrideApi = createSessionExecutionOverrideApi(apiClient.client)
export const sessionExecutionOverrideResource = createSessionExecutionOverrideResource(
  sessionExecutionOverrideApi,
)
