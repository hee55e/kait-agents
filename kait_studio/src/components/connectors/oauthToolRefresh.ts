import { safeErrorType } from '../../utils/safeErrorType'

export interface OAuthToolRefreshDependencies {
  invalidateDiscoveryCache: () => void
  invalidateToolCache: () => void
  loadAllTools: (force?: boolean) => Promise<unknown>
  warn?: (message: string) => void
}

/**
 * OAuth and post-OAuth UserTool registration are already committed before this
 * projection refresh runs. Cache or discovery failures are therefore best-effort
 * diagnostics and must never reclassify the successful OAuth callback.
 */
export function refreshOAuthRegisteredToolsBestEffort(
  dependencies: OAuthToolRefreshDependencies,
): void {
  const warn = dependencies.warn || console.warn
  const capture = (operation: () => unknown): void => {
    try {
      const result = operation()
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        void Promise.resolve(result).catch((error) => {
          warn(`OAuth tools registered, but binding tool refresh failed (error_type=${safeErrorType(error)})`)
        })
      }
    } catch (error) {
      warn(`OAuth tools registered, but binding tool refresh failed (error_type=${safeErrorType(error)})`)
    }
  }

  capture(dependencies.invalidateDiscoveryCache)
  capture(dependencies.invalidateToolCache)
  capture(() => dependencies.loadAllTools(true))
}
