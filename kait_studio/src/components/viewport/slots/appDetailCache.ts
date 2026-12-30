import type { ViewportAppDetail, ViewportAppSummary } from '../../../api/uiRuntime.contract'

type ViewportAppDetailLoader = (appId: string) => Promise<ViewportAppDetail>

type CacheEntry = {
  promise: Promise<ViewportAppDetail>
  settled: boolean
}

function buildViewportAppDetailCacheKey(app: Pick<ViewportAppSummary, 'app_id' | 'version'>): string {
  return `${app.app_id}:${app.version}`
}

/**
 * Version-keyed detail cache for one App Hub lifetime.
 *
 * Saved app versions are immutable, so successful results stay fresh until the
 * registry reports a different version. In-flight requests share the same
 * promise, failures are immediately retryable, and only settled entries are
 * evicted so cache pressure never creates duplicate concurrent requests.
 */
export class ViewportAppDetailCache {
  private readonly entries = new Map<string, CacheEntry>()

  private readonly maxSettledEntries: number

  constructor(maxSettledEntries = 24) {
    this.maxSettledEntries = Math.max(1, Math.floor(maxSettledEntries))
  }

  get size(): number {
    return this.entries.size
  }

  has(app: Pick<ViewportAppSummary, 'app_id' | 'version'>): boolean {
    return this.entries.has(buildViewportAppDetailCacheKey(app))
  }

  load(app: ViewportAppSummary, loader: ViewportAppDetailLoader): Promise<ViewportAppDetail> {
    const cacheKey = buildViewportAppDetailCacheKey(app)
    const cached = this.entries.get(cacheKey)
    if (cached) {
      this.touch(cacheKey, cached)
      return cached.promise
    }

    let request: Promise<ViewportAppDetail>
    try {
      request = Promise.resolve(loader(app.app_id))
    } catch (error) {
      request = Promise.reject(error)
    }

    const entry: CacheEntry = {
      promise: request,
      settled: false,
    }
    entry.promise = request.then(
      (detail) => {
        if (this.entries.get(cacheKey) === entry) {
          entry.settled = true
          this.touch(cacheKey, entry)
          this.evictSettledOverflow()
        }
        return detail
      },
      (error) => {
        if (this.entries.get(cacheKey) === entry) this.entries.delete(cacheKey)
        throw error
      },
    )

    this.entries.set(cacheKey, entry)
    return entry.promise
  }

  retain(apps: Array<Pick<ViewportAppSummary, 'app_id' | 'version'>>): void {
    const retainedKeys = new Set(apps.map(buildViewportAppDetailCacheKey))
    for (const cacheKey of this.entries.keys()) {
      if (!retainedKeys.has(cacheKey)) this.entries.delete(cacheKey)
    }
    this.evictSettledOverflow()
  }

  invalidateApp(appId: string): void {
    const prefix = `${appId}:`
    for (const cacheKey of this.entries.keys()) {
      if (cacheKey.startsWith(prefix)) this.entries.delete(cacheKey)
    }
  }

  private touch(cacheKey: string, entry: CacheEntry): void {
    this.entries.delete(cacheKey)
    this.entries.set(cacheKey, entry)
  }

  private evictSettledOverflow(): void {
    let settledCount = 0
    for (const entry of this.entries.values()) {
      if (entry.settled) settledCount += 1
    }

    if (settledCount <= this.maxSettledEntries) return

    for (const [cacheKey, entry] of this.entries) {
      if (!entry.settled) continue
      this.entries.delete(cacheKey)
      settledCount -= 1
      if (settledCount <= this.maxSettledEntries) break
    }
  }
}
