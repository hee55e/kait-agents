import { hasTransientFilePickerIntent } from './filePickerLifecycle'

export interface UnloadRecoveryExecutionArgs {
  isSessionLoading: boolean
  controller: AbortController | undefined
}

export function shouldSkipUnloadEvent(event?: Event): boolean {
  if (hasTransientFilePickerIntent()) return true
  if (event?.type !== 'pagehide') return false
  const pageHideEvent = event as PageTransitionEvent
  return Boolean(pageHideEvent.persisted)
}

export function resolveEffectiveSessionId(
  sessionId: string | null | undefined,
  mappedSessionId: string | undefined,
  targetSessionKey: string
): string | null {
  return (
    sessionId ||
    mappedSessionId ||
    (targetSessionKey.startsWith('draft-') || targetSessionKey === 'default'
      ? null
      : targetSessionKey)
  )
}

export function executeUnloadRecovery(args: UnloadRecoveryExecutionArgs): void {
  const hasActivity = args.isSessionLoading || Boolean(args.controller)
  if (!hasActivity) return

  if (args.controller) {
    try {
      args.controller.abort()
    } catch {
      // Ignore abort errors on unload path
    }
  }
}
