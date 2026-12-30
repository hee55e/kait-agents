import useStore from '../../../stores/useStore'
import type { ViewportInstance } from '../../../types/viewport'

export interface BrowserViewportBridgeDeps {
  viewportInstances: ViewportInstance[]
  activeViewportId: string
  createViewportInstance: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
  updateViewportState: (instanceId: string, state: Record<string, unknown>) => void
  activateViewport: (instanceId: string) => void
  viewportPanelOpen: boolean
  toggleViewportPanel: () => void
}

export interface LinkActivationEvent {
  button: number
  defaultPrevented?: boolean
  metaKey: boolean
  ctrlKey: boolean
  shiftKey: boolean
  altKey: boolean
  preventDefault: () => void
}

export type BrowserContextOpenTarget = 'new_tab' | 'new_viewport'

export interface DesktopBrowserOpenLinkPayload {
  url?: string
  target?: BrowserContextOpenTarget
}

const EXTERNAL_HTTP_PROTOCOLS = new Set(['http:', 'https:'])
const DESKTOP_CONTEXT_MENU_BROWSER_PROTOCOLS = new Set(['http:', 'https:', 'file:', 'view-source:', 'data:'])

function isElectronDesktopEnvironment(): boolean {
  if (typeof window === 'undefined') return false
  return Boolean((window as { kaitDesktop?: { isElectron?: boolean } }).kaitDesktop?.isElectron)
}

export function normalizeExternalHttpUrl(url: string): string | null {
  const trimmed = String(url || '').trim()
  if (!trimmed) return null

  try {
    const parsed = new URL(trimmed)
    if (!EXTERNAL_HTTP_PROTOCOLS.has(parsed.protocol)) return null
    return parsed.toString()
  } catch {
    return null
  }
}


export function normalizeDesktopContextMenuBrowserUrl(url: string): string | null {
  const trimmed = String(url || '').trim()
  if (!trimmed) return null

  try {
    const parsed = new URL(trimmed)
    if (!DESKTOP_CONTEXT_MENU_BROWSER_PROTOCOLS.has(parsed.protocol)) return null

    if (parsed.protocol === 'view-source:') {
      const sourceUrl = trimmed.slice('view-source:'.length).trim()
      const normalizedSourceUrl = normalizeExternalHttpUrl(sourceUrl)
      return normalizedSourceUrl ? `view-source:${normalizedSourceUrl}` : null
    }

    if (parsed.protocol === 'data:') {
      const lower = trimmed.toLowerCase()
      return lower.startsWith('data:text/html') ? trimmed : null
    }

    return parsed.toString()
  } catch {
    return null
  }
}

export function isViewportRoutableClick(event: LinkActivationEvent): boolean {
  if (event.defaultPrevented) return false
  if (event.button !== 0) return false
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false
  return true
}

function toBrowserViewportTitle(url: string): string {
  if (url.startsWith('view-source:')) return 'Browser · Page Source'
  if (url.startsWith('data:text/html')) return 'Browser · Generated Page'

  try {
    const hostname = new URL(url).hostname
    return hostname ? `Browser · ${hostname}` : 'Browser'
  } catch {
    return 'Browser'
  }
}

function ensureViewportPanelOpen(deps: BrowserViewportBridgeDeps): void {
  if (!deps.viewportPanelOpen) {
    deps.toggleViewportPanel()
  }
}

function findTargetBrowserViewport(deps: BrowserViewportBridgeDeps): ViewportInstance | null {
  const activeBrowser = deps.viewportInstances.find(
    (instance) => instance.id === deps.activeViewportId && instance.type === 'browser'
  )
  if (activeBrowser) return activeBrowser

  return deps.viewportInstances.find((instance) => instance.type === 'browser') || null
}

function toBrowserNavigationState(url: string): Record<string, unknown> {
  return {
    initial_url: url,
    url,
    last_opened_url: url,
    navigation_source: 'chat_link',
    last_opened_at: Date.now(),
  }
}

function toBrowserCreationState(
  url: string,
  navigationSource: 'chat_link' | 'context_menu_new_tab' | 'context_menu_new_viewport'
): Record<string, unknown> {
  return {
    ...toBrowserNavigationState(url),
    navigation_source: navigationSource,
    viewport_title_mode: 'auto',
    browser_title_mode: 'auto',
  }
}

function createBrowserViewportInstance(
  normalizedUrl: string,
  deps: BrowserViewportBridgeDeps,
  navigationSource: 'chat_link' | 'context_menu_new_tab' | 'context_menu_new_viewport'
): string | null {
  const createdId = deps.createViewportInstance(
    'browser',
    toBrowserCreationState(normalizedUrl, navigationSource),
    toBrowserViewportTitle(normalizedUrl)
  )
  if (!createdId) return null

  deps.activateViewport(createdId)
  ensureViewportPanelOpen(deps)
  return createdId
}

export function openOrFocusBrowserViewport(url: string, deps: BrowserViewportBridgeDeps): string | null {
  const normalizedUrl = normalizeExternalHttpUrl(url)
  if (!normalizedUrl) return null

  const existing = findTargetBrowserViewport(deps)
  if (existing) {
    deps.updateViewportState(existing.id, toBrowserNavigationState(normalizedUrl))
    deps.activateViewport(existing.id)
    ensureViewportPanelOpen(deps)
    return existing.id
  }

  return createBrowserViewportInstance(normalizedUrl, deps, 'chat_link')
}

export function openBrowserViewportInNewInstance(
  url: string,
  deps: BrowserViewportBridgeDeps,
  target: BrowserContextOpenTarget = 'new_tab'
): string | null {
  const normalizedUrl = normalizeDesktopContextMenuBrowserUrl(url)
  if (!normalizedUrl) return null

  const navigationSource = target === 'new_viewport'
    ? 'context_menu_new_viewport'
    : 'context_menu_new_tab'
  return createBrowserViewportInstance(normalizedUrl, deps, navigationSource)
}

function readBrowserViewportBridgeDepsFromStore(): BrowserViewportBridgeDeps {
  const state = useStore.getState()
  return {
    viewportInstances: state.viewportInstances,
    activeViewportId: state.activeViewportId,
    createViewportInstance: state.createViewportInstance,
    updateViewportState: state.updateViewportState as (instanceId: string, state: Record<string, unknown>) => void,
    activateViewport: state.activateViewport,
    viewportPanelOpen: state.viewportPanelOpen,
    toggleViewportPanel: state.toggleViewportPanel,
  }
}

export function routeExternalLinkToBrowserViewport(
  url: string,
  event: LinkActivationEvent
): boolean {
  if (!isElectronDesktopEnvironment()) return false
  if (!isViewportRoutableClick(event)) return false

  const instanceId = openOrFocusBrowserViewport(url, readBrowserViewportBridgeDepsFromStore())
  if (!instanceId) return false

  event.preventDefault()
  return true
}

export function openBrowserLinkFromDesktopContextMenu(
  payload: DesktopBrowserOpenLinkPayload
): string | null {
  const target = payload?.target === 'new_viewport' ? 'new_viewport' : 'new_tab'
  const url = typeof payload?.url === 'string' ? payload.url : ''
  return openBrowserViewportInNewInstance(url, readBrowserViewportBridgeDepsFromStore(), target)
}
