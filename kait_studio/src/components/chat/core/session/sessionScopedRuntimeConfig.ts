import type { UseChatCoreOptions } from '../types'
import { normalizeSessionIdText } from './sessionTextNormalization'

export interface ScopedSessionRuntimeConfig {
  isScopedRuntime: boolean
  scopedDefaultSessionKey: string
  scopedInitialSessionId: string | null
  scopedInitialSessionKey: string
}

export function resolveScopedSessionRuntimeConfig(
  scope?: UseChatCoreOptions['scope']
): ScopedSessionRuntimeConfig {
  const isScopedRuntime = Boolean(scope?.id)
  const normalizedInitialSessionKey = normalizeSessionIdText(scope?.initialSessionKey)
  const normalizedInitialSessionId = normalizeSessionIdText(scope?.initialSessionId)
  const scopedDefaultSessionKey = normalizedInitialSessionKey
    ?? normalizedInitialSessionId
    ?? (scope?.id ? `scoped:${scope.id}` : 'default')
  const scopedInitialSessionId = isScopedRuntime ? normalizedInitialSessionId : null
  const scopedInitialSessionKey = isScopedRuntime
    ? (normalizedInitialSessionKey ?? scopedInitialSessionId ?? scopedDefaultSessionKey)
    : scopedDefaultSessionKey

  return {
    isScopedRuntime,
    scopedDefaultSessionKey,
    scopedInitialSessionId,
    scopedInitialSessionKey,
  }
}
