import apiClient from '../api/client'

/**
 * Provider schema loader with a small in-memory cache keyed by
 * provider + model + auth_mode.
 *
 * Node-level surfaces (e.g. the LLM processor node's thinking control) need the
 * provider schema only to decide model-gated visibility and to list the
 * per-model reasoning levels. Many nodes on a canvas share the same
 * provider/model, so we dedupe those into a single request instead of one
 * fetch per node. Failures are not cached so a transient error can retry.
 */
export type ProviderSchemaResult = Awaited<ReturnType<typeof apiClient.getProviderSchema>>

const cache = new Map<string, Promise<ProviderSchemaResult>>()

function cacheKey(provider: string, model: string | null, authMode: string | null): string {
  return `${provider}::${model || ''}::${authMode || ''}`
}

export function loadProviderSchemaCached(
  provider: string,
  model: string | null = null,
  authMode: string | null = null,
): Promise<ProviderSchemaResult> {
  const key = cacheKey(provider, model, authMode)
  let entry = cache.get(key)
  if (!entry) {
    // Defer into the promise chain so a synchronous throw (e.g. a mocked or
    // partially-unavailable client) surfaces as a rejection callers can catch.
    entry = Promise.resolve()
      .then(() => apiClient.getProviderSchema(provider, model, authMode))
      .catch((error) => {
        cache.delete(key)
        throw error
      })
    cache.set(key, entry)
  }
  return entry
}

export function invalidateProviderSchemaCache(): void {
  cache.clear()
}
