import {
  SESSION_HISTORY_CACHE_MAX_ENTRIES,
  SESSION_HISTORY_CACHE_TTL_MS,
} from '../helpers/constants'
import type { ChatMessage } from '../types'

export const SESSION_HISTORY_STORAGE_PREFIX = 'kait:chat:session-history:'

export interface SessionHistoryCacheEntry {
  cachedAt: number
  messages: ChatMessage[]
}

export type SessionHistoryCacheStore = Map<string, SessionHistoryCacheEntry>

export interface SessionHistoryCachePolicyOptions {
  now?: () => number
  ttlMs?: number
  maxEntries?: number
}

export interface SessionHistoryStorageLike {
  readonly length: number
  key(index: number): string | null
  removeItem(key: string): void
}

function resolveNow(options: SessionHistoryCachePolicyOptions | undefined): number {
  return options?.now?.() ?? Date.now()
}

function resolveTtlMs(options: SessionHistoryCachePolicyOptions | undefined): number {
  return options?.ttlMs ?? SESSION_HISTORY_CACHE_TTL_MS
}

function resolveMaxEntries(options: SessionHistoryCachePolicyOptions | undefined): number {
  return options?.maxEntries ?? SESSION_HISTORY_CACHE_MAX_ENTRIES
}

function normalizeCacheKey(sessionKey: unknown): string {
  return typeof sessionKey === 'string' ? sessionKey.trim() : ''
}

export function pruneSessionHistoryCacheStore(
  cache: SessionHistoryCacheStore,
  options?: SessionHistoryCachePolicyOptions
): void {
  if (cache.size === 0) return
  const now = resolveNow(options)
  const ttlMs = resolveTtlMs(options)
  const maxEntries = resolveMaxEntries(options)

  for (const [sessionKey, entry] of cache.entries()) {
    if (now - entry.cachedAt > ttlMs) {
      cache.delete(sessionKey)
    }
  }

  if (cache.size <= maxEntries) return
  const oldestEntries = Array.from(cache.entries())
    .sort((a, b) => a[1].cachedAt - b[1].cachedAt)
    .slice(0, cache.size - maxEntries)
  oldestEntries.forEach(([sessionKey]) => cache.delete(sessionKey))
}

export function readSessionHistoryCacheStore(
  cache: SessionHistoryCacheStore,
  sessionKey: string,
  options?: SessionHistoryCachePolicyOptions
): ChatMessage[] | null {
  const normalizedKey = normalizeCacheKey(sessionKey)
  if (!normalizedKey) return null
  pruneSessionHistoryCacheStore(cache, options)
  const cached = cache.get(normalizedKey)
  return cached ? [...cached.messages] : null
}

export function writeSessionHistoryCacheStore(
  cache: SessionHistoryCacheStore,
  sessionKey: string,
  messages: ChatMessage[],
  options?: SessionHistoryCachePolicyOptions
): void {
  const normalizedKey = normalizeCacheKey(sessionKey)
  if (!normalizedKey) return
  cache.set(normalizedKey, {
    cachedAt: resolveNow(options),
    messages: [...messages],
  })
  pruneSessionHistoryCacheStore(cache, options)
}

export function invalidateSessionHistoryCacheStore(
  cache: SessionHistoryCacheStore,
  sessionKey?: string | null
): void {
  const normalizedKey = normalizeCacheKey(sessionKey)
  if (!normalizedKey) {
    cache.clear()
    return
  }
  cache.delete(normalizedKey)
}

export function getDurableSessionHistoryStorageKey(sessionKey: string): string {
  return `${SESSION_HISTORY_STORAGE_PREFIX}${encodeURIComponent(sessionKey)}`
}

export function invalidateDurableSessionHistoryStorage(
  storage: SessionHistoryStorageLike | null | undefined,
  sessionKey?: string | null
): void {
  if (!storage) return
  try {
    const normalizedKey = normalizeCacheKey(sessionKey)
    if (!normalizedKey) {
      const keysToDelete: string[] = []
      for (let index = 0; index < storage.length; index += 1) {
        const key = storage.key(index)
        if (typeof key === 'string' && key.startsWith(SESSION_HISTORY_STORAGE_PREFIX)) {
          keysToDelete.push(key)
        }
      }
      keysToDelete.forEach((key) => storage.removeItem(key))
      return
    }
    storage.removeItem(getDurableSessionHistoryStorageKey(normalizedKey))
  } catch {
    // Ignore storage access errors; session history can still be fetched again.
  }
}
