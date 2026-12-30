import { isHydratableSessionHistoryKey } from '../../session/sessionKeyIdentity'

export function executeHandleChatScroll({
  state: { sessionId, olderPageThresholdPx },
  refs,
  actions,
}: {
  state: { sessionId: string | null; olderPageThresholdPx: number }
  refs: {
    scrollContainerRef: { current: HTMLDivElement | null }
    scrollLockDepthRef: { current: number }
    lastObservedScrollTopRef: { current: number | null }
    activeSessionKeyRef: { current: string }
    shouldAutoScrollRef: { current: boolean }
    pendingSelectionAutoScrollRef: { current: string | null }
    programmaticScrollUntilRef: { current: number }
    autoScrollRafRef: { current: number | null }
  }
  actions: {
    isResizeContextActive: (container?: HTMLDivElement | null) => boolean
    syncScrollToLatestVisibility: (container: HTMLDivElement) => void
    resolveSessionKey: (sessionKey?: string | null) => string
    beginOlderHistoryScrollPreservation: (sessionKey: string, holdMs?: number) => void
    setScrollToLatestVisibility: (visible: boolean) => void
    loadOlderSessionHistoryMessages: (container?: HTMLDivElement | null) => Promise<void>
    isOlderHistoryScrollPreservationActive: (sessionKey?: string | null) => boolean
  }
}): void {
  const container = refs.scrollContainerRef.current
  if (!container) return
  if (refs.scrollLockDepthRef.current > 0 || actions.isResizeContextActive(container)) {
    actions.syncScrollToLatestVisibility(container)
    return
  }

  const { scrollTop, scrollHeight, clientHeight } = container
  const previousScrollTop = refs.lastObservedScrollTopRef.current
  refs.lastObservedScrollTopRef.current = scrollTop
  const isNearBottom = scrollHeight - scrollTop - clientHeight < 100
  const scrollDelta = previousScrollTop == null ? 0 : scrollTop - previousScrollTop
  const targetScrollTop = Math.max(0, scrollHeight - clientHeight)
  const isAtBottom = Math.abs(scrollTop - targetScrollTop) < 2

  if (scrollTop <= olderPageThresholdPx) {
    const targetSessionKey = actions.resolveSessionKey(refs.activeSessionKeyRef.current || sessionId || '')
    if (!isAtBottom && isHydratableSessionHistoryKey(targetSessionKey)) {
      actions.beginOlderHistoryScrollPreservation(targetSessionKey, 1800)
      actions.setScrollToLatestVisibility(!isNearBottom)
    }
    void actions.loadOlderSessionHistoryMessages(container)
  }

  if (actions.isOlderHistoryScrollPreservationActive()) {
    refs.shouldAutoScrollRef.current = false
    actions.syncScrollToLatestVisibility(container)
    return
  }

  const userIntentToScrollUp = refs.shouldAutoScrollRef.current && scrollDelta < -2 && !isAtBottom
  const pendingSelectionKey = refs.pendingSelectionAutoScrollRef.current
  if (pendingSelectionKey) {
    const resolvedPendingSelectionKey = actions.resolveSessionKey(pendingSelectionKey)
    const resolvedActiveSessionKey = actions.resolveSessionKey(refs.activeSessionKeyRef.current || '')
    if (resolvedPendingSelectionKey && resolvedPendingSelectionKey === resolvedActiveSessionKey) {
      if (userIntentToScrollUp) {
        refs.pendingSelectionAutoScrollRef.current = null
        refs.shouldAutoScrollRef.current = false
        refs.programmaticScrollUntilRef.current = 0
        actions.setScrollToLatestVisibility(!isNearBottom)
      }
      return
    }
  }

  if (userIntentToScrollUp) {
    refs.shouldAutoScrollRef.current = false
    refs.programmaticScrollUntilRef.current = 0
    actions.setScrollToLatestVisibility(!isNearBottom)
    return
  }

  const now = typeof performance !== 'undefined' ? performance.now() : Date.now()
  if (
    refs.shouldAutoScrollRef.current &&
    (refs.autoScrollRafRef.current !== null || now < refs.programmaticScrollUntilRef.current)
  ) {
    actions.setScrollToLatestVisibility(false)
    return
  }
  if (now < refs.programmaticScrollUntilRef.current) return

  if (scrollDelta !== 0) {
    refs.shouldAutoScrollRef.current = isNearBottom
  }
  actions.setScrollToLatestVisibility(!isNearBottom)
}
