export interface LiveMarkdownFrameScheduler {
  cancel: () => void
  hasPendingFrame: () => boolean
  schedule: () => void
}

export function createLiveMarkdownFrameScheduler(
  applyFrame: () => void,
  raf: (callback: FrameRequestCallback) => number = globalThis.requestAnimationFrame?.bind(globalThis) ?? ((callback) => window.setTimeout(() => callback(performance.now()), 16)),
  cancelRaf: (handle: number) => void = globalThis.cancelAnimationFrame?.bind(globalThis) ?? ((handle) => window.clearTimeout(handle)),
): LiveMarkdownFrameScheduler {
  let pendingFrame: number | null = null

  const cancel = () => {
    if (pendingFrame === null) return
    cancelRaf(pendingFrame)
    pendingFrame = null
  }

  return {
    cancel,
    hasPendingFrame: () => pendingFrame !== null,
    schedule: () => {
      if (pendingFrame !== null) return
      pendingFrame = raf(() => {
        pendingFrame = null
        applyFrame()
      })
    },
  }
}
