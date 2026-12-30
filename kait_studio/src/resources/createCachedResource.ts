interface CreateCachedResourceOptions<T> {
  name?: string
  ttlMs?: number
  load: () => Promise<T>
}

interface LoadCachedResourceOptions {
  force?: boolean
  ttlMs?: number
}

interface CachedResourceController<T> {
  load: (options?: LoadCachedResourceOptions) => Promise<T>
  prefetch: (options?: LoadCachedResourceOptions) => void
  invalidate: () => void
}

interface CacheState<T> {
  value: T | null
  promise: Promise<T> | null
  expiresAt: number
}

function nowMs(): number {
  return typeof performance !== 'undefined' && typeof performance.now === 'function'
    ? performance.now()
    : Date.now()
}

function isFresh(expiresAt: number): boolean {
  return expiresAt > nowMs()
}

export function createCachedResource<T>(options: CreateCachedResourceOptions<T>): CachedResourceController<T> {
  const defaultTtlMs = typeof options.ttlMs === 'number' ? options.ttlMs : 30_000
  const state: CacheState<T> = {
    value: null,
    promise: null,
    expiresAt: 0,
  }

  const load = async (loadOptions?: LoadCachedResourceOptions): Promise<T> => {
    const force = loadOptions?.force === true
    const ttlMs = typeof loadOptions?.ttlMs === 'number' ? loadOptions.ttlMs : defaultTtlMs

    if (!force && state.value !== null && isFresh(state.expiresAt)) {
      return state.value
    }

    if (!force && state.promise) {
      return state.promise
    }

    const requestPromise = options.load()
      .then((value) => {
        if (state.promise === requestPromise) {
          state.value = value
          state.expiresAt = nowMs() + ttlMs
        }
        return value
      })
      .finally(() => {
        if (state.promise === requestPromise) {
          state.promise = null
        }
      })
    state.promise = requestPromise

    return requestPromise
  }

  const prefetch = (loadOptions?: LoadCachedResourceOptions): void => {
    void load(loadOptions).catch((error) => {
      console.warn(`[CachedResource:${options.name || 'anonymous'}] prefetch failed`, error)
    })
  }

  const invalidate = (): void => {
    state.value = null
    state.expiresAt = 0
  }

  return {
    load,
    prefetch,
    invalidate,
  }
}
