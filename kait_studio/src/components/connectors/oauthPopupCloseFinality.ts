export interface OAuthPopupCloseFinalityDependencies {
  schedule: (callback: () => void, delayMs: number) => void
  isAttemptPending: () => boolean
  cancelAttempt: () => Promise<boolean>
  presentNotCompleted: () => void
  presentCancellationFailed?: () => void
}

/**
 * Popup closure is not proof of OAuth success or failure. Keep the attempt
 * callback-eligible for a short grace period, then terminally cancel it only
 * if the exact attempt is still pending. Catalog connection state is
 * intentionally not an input to this decision.
 */
export function scheduleOAuthPopupCloseFinality(
  dependencies: OAuthPopupCloseFinalityDependencies,
  delayMs = 1500,
): void {
  dependencies.schedule(() => {
    if (!dependencies.isAttemptPending()) return
    void dependencies.cancelAttempt()
      .then((cancelled) => {
        if (cancelled) dependencies.presentNotCompleted()
        else if (dependencies.isAttemptPending()) dependencies.presentCancellationFailed?.()
      })
      .catch(() => {
        if (dependencies.isAttemptPending()) dependencies.presentCancellationFailed?.()
      })
  }, delayMs)
}


export interface OAuthPopupBlockedFinalityDependencies {
  isAttemptPending: () => boolean
  cancelAttempt: () => Promise<boolean>
  clearAttempt: () => void
  presentPopupBlocked: () => void
  presentCancellationFailed?: () => void
}

/**
 * A blocked popup leaves a live backend attempt. Keep local identity until the
 * exact backend cancellation receipt is accepted. A callback may win while
 * cancellation is pending; in that case the callback owns local finality.
 */
export async function finalizeOAuthPopupBlocked(
  dependencies: OAuthPopupBlockedFinalityDependencies,
): Promise<boolean> {
  dependencies.presentPopupBlocked()
  try {
    const cancelled = await dependencies.cancelAttempt()
    if (cancelled && dependencies.isAttemptPending()) {
      dependencies.clearAttempt()
      return true
    }
    if (dependencies.isAttemptPending()) dependencies.presentCancellationFailed?.()
    return false
  } catch {
    if (dependencies.isAttemptPending()) dependencies.presentCancellationFailed?.()
    return false
  }
}
