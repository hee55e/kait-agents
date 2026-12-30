const CANVAS_NODE_INTERACTION_ATTR = 'data-canvas-node-interacting'

let canvasNodeInteractionRaf: number | null = null
let canvasNodeInteractionCleanupRaf: number | null = null
let canvasNodeInteractionTimeout: number | null = null

const clearCanvasNodeInteractionFastPathTimers = (): void => {
  if (typeof window === 'undefined') return

  if (canvasNodeInteractionRaf !== null) {
    window.cancelAnimationFrame(canvasNodeInteractionRaf)
    canvasNodeInteractionRaf = null
  }

  if (canvasNodeInteractionCleanupRaf !== null) {
    window.cancelAnimationFrame(canvasNodeInteractionCleanupRaf)
    canvasNodeInteractionCleanupRaf = null
  }

  if (canvasNodeInteractionTimeout !== null) {
    window.clearTimeout(canvasNodeInteractionTimeout)
    canvasNodeInteractionTimeout = null
  }
}

export const clearCanvasNodeInteractionFastPath = (
  root: HTMLElement | null = typeof document !== 'undefined' ? document.documentElement : null,
): void => {
  if (root) {
    root.removeAttribute(CANVAS_NODE_INTERACTION_ATTR)
  }
  clearCanvasNodeInteractionFastPathTimers()
}

export const startCanvasNodeInteractionFastPath = (
  root: HTMLElement | null = typeof document !== 'undefined' ? document.documentElement : null,
): void => {
  if (!root) return

  root.setAttribute(CANVAS_NODE_INTERACTION_ATTR, 'true')

  if (typeof window === 'undefined') return

  clearCanvasNodeInteractionFastPathTimers()

  if (typeof window.requestAnimationFrame !== 'function') {
    canvasNodeInteractionTimeout = window.setTimeout(() => {
      canvasNodeInteractionTimeout = null
      root.removeAttribute(CANVAS_NODE_INTERACTION_ATTR)
    }, 0)
    return
  }

  canvasNodeInteractionRaf = window.requestAnimationFrame(() => {
    canvasNodeInteractionRaf = null
    canvasNodeInteractionCleanupRaf = window.requestAnimationFrame(() => {
      canvasNodeInteractionCleanupRaf = null
      root.removeAttribute(CANVAS_NODE_INTERACTION_ATTR)
    })
  })
}
