export type WorkspaceMode = 'workhub' | 'studio' | 'dashboard' | 'projects'

const WORKSPACE_QUERY_KEY = 'workspace'
const DEFAULT_WORKSPACE_MODE: WorkspaceMode = 'studio'
const STUDIO_ONLY_MODES = new Set(['mini', 'chat-full', 'pixel-hire', 'pixel-hire-legacy'])

export function parseWorkspaceMode(search?: string | null): WorkspaceMode {
  if (!search) return DEFAULT_WORKSPACE_MODE
  try {
    const params = new URLSearchParams(search)
    const studioMode = params.get('mode')
    if (studioMode && STUDIO_ONLY_MODES.has(studioMode)) return 'studio'

    const value = params.get(WORKSPACE_QUERY_KEY)
    if (value === 'studio' || value === 'dashboard' || value === 'workhub' || value === 'projects') return value
    return DEFAULT_WORKSPACE_MODE
  } catch {
    return DEFAULT_WORKSPACE_MODE
  }
}

export function buildWorkspaceUrl(
  mode: WorkspaceMode,
  options?: { pathname?: string; search?: string }
): string {
  const pathname = options?.pathname ?? '/'
  const params = new URLSearchParams(options?.search ?? '')
  params.set(WORKSPACE_QUERY_KEY, mode)
  const query = params.toString()
  return query ? `${pathname}?${query}` : pathname
}

export function openWorkspaceInNewTab(mode: WorkspaceMode): void {
  if (typeof window === 'undefined') return
  const url = buildWorkspaceUrl(mode, {
    pathname: window.location.pathname,
    search: window.location.search,
  })
  window.open(url, '_blank', 'noopener,noreferrer')
}

