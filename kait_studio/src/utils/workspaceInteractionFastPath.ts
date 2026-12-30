const WORKSPACE_INTERACTION_ATTR = 'data-workspace-interacting'

let workspaceInteractionRaf: number | null = null
let workspaceInteractionCleanupRaf: number | null = null
let workspaceInteractionTimeout: number | null = null

const clearWorkspaceInteractionFastPathRafs = (): void => {
  if (typeof window === 'undefined') return

  if (workspaceInteractionRaf !== null) {
    window.cancelAnimationFrame(workspaceInteractionRaf)
    workspaceInteractionRaf = null
  }

  if (workspaceInteractionCleanupRaf !== null) {
    window.cancelAnimationFrame(workspaceInteractionCleanupRaf)
    workspaceInteractionCleanupRaf = null
  }

  if (workspaceInteractionTimeout !== null) {
    window.clearTimeout(workspaceInteractionTimeout)
    workspaceInteractionTimeout = null
  }
}

export const clearWorkspaceInteractionFastPath = (
  root: HTMLElement | null = typeof document !== 'undefined' ? document.documentElement : null,
): void => {
  if (root) {
    root.removeAttribute(WORKSPACE_INTERACTION_ATTR)
  }
  clearWorkspaceInteractionFastPathRafs()
}

export const startWorkspaceInteractionFastPath = (
  root: HTMLElement | null = typeof document !== 'undefined' ? document.documentElement : null,
): void => {
  if (!root) return

  root.setAttribute(WORKSPACE_INTERACTION_ATTR, 'true')

  if (typeof window === 'undefined') return

  clearWorkspaceInteractionFastPathRafs()

  if (typeof window.requestAnimationFrame !== 'function') {
    workspaceInteractionTimeout = window.setTimeout(() => {
      workspaceInteractionTimeout = null
      root.removeAttribute(WORKSPACE_INTERACTION_ATTR)
    }, 0)
    return
  }

  workspaceInteractionRaf = window.requestAnimationFrame(() => {
    workspaceInteractionRaf = null
    workspaceInteractionCleanupRaf = window.requestAnimationFrame(() => {
      workspaceInteractionCleanupRaf = null
      root.removeAttribute(WORKSPACE_INTERACTION_ATTR)
    })
  })
}
