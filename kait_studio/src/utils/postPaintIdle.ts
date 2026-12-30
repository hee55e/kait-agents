const DEFAULT_POST_PAINT_IDLE_TIMEOUT_MS = 1500

type IdleSchedulerWindow = Window & {
  requestIdleCallback?: (callback: () => void, options?: { timeout?: number }) => number
  cancelIdleCallback?: (handle: number) => void
}

interface PostPaintIdleOptions {
  timeout?: number
}

/**
 * Schedule work after the browser has had at least one full frame opportunity.
 *
 * requestAnimationFrame callbacks run before paint. Chaining a second rAF and a
 * timer keeps expensive interaction follow-up work out of the current INP frame
 * without waiting for requestIdleCallback.
 */
export function scheduleAfterNextPaint(callback: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined

  let cancelled = false
  let timeoutId: number | null = null
  const run = () => {
    if (cancelled) return
    callback()
  }

  const hasAnimationFrameScheduler =
    typeof window.requestAnimationFrame === 'function' &&
    typeof window.cancelAnimationFrame === 'function'

  if (!hasAnimationFrameScheduler) {
    timeoutId = window.setTimeout(run, 0)
    return () => {
      cancelled = true
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId)
        timeoutId = null
      }
    }
  }

  let rafId: number | null = null
  let secondRafId: number | null = null
  rafId = window.requestAnimationFrame(() => {
    rafId = null
    secondRafId = window.requestAnimationFrame(() => {
      secondRafId = null
      timeoutId = window.setTimeout(run, 0)
    })
  })

  return () => {
    cancelled = true
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId)
      rafId = null
    }
    if (secondRafId !== null) {
      window.cancelAnimationFrame(secondRafId)
      secondRafId = null
    }
    if (timeoutId !== null) {
      window.clearTimeout(timeoutId)
      timeoutId = null
    }
  }
}

/**
 * Schedule non-critical hydration work after the browser has had an opportunity
 * to present the next frame.
 *
 * Prefer requestIdleCallback, and fall back to rAF -> timer so the work lands
 * after a paint rather than inside the pre-paint rAF phase.
 */
export function schedulePostPaintIdle(
  callback: () => void,
  options: PostPaintIdleOptions = {}
): () => void {
  if (typeof window === 'undefined') return () => undefined

  let cancelled = false
  const run = () => {
    if (cancelled) return
    callback()
  }

  const idleWindow = window as IdleSchedulerWindow
  if (typeof idleWindow.requestIdleCallback === 'function') {
    const idleId = idleWindow.requestIdleCallback(run, {
      timeout: options.timeout ?? DEFAULT_POST_PAINT_IDLE_TIMEOUT_MS,
    })
    return () => {
      cancelled = true
      if (typeof idleWindow.cancelIdleCallback === 'function') {
        idleWindow.cancelIdleCallback(idleId)
      }
    }
  }

  let timeoutId: number | null = null
  const hasAnimationFrameScheduler =
    typeof window.requestAnimationFrame === 'function' &&
    typeof window.cancelAnimationFrame === 'function'

  if (!hasAnimationFrameScheduler) {
    timeoutId = window.setTimeout(run, 0)
    return () => {
      cancelled = true
      if (timeoutId !== null) {
        window.clearTimeout(timeoutId)
        timeoutId = null
      }
    }
  }

  let rafId: number | null = null
  rafId = window.requestAnimationFrame(() => {
    rafId = null
    timeoutId = window.setTimeout(run, 0)
  })

  return () => {
    cancelled = true
    if (rafId !== null) {
      window.cancelAnimationFrame(rafId)
      rafId = null
    }
    if (timeoutId !== null) {
      window.clearTimeout(timeoutId)
      timeoutId = null
    }
  }
}
