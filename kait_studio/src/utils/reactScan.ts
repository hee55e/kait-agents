import { shouldBootstrapPublicMobileSession } from './mobilePublic'
import { parseBooleanLike } from './startupFlags'

export const REACT_SCAN_QUERY_KEYS = ['reactScan', 'scan'] as const
export const REACT_SCAN_STORAGE_KEY = 'kait-react-scan-enabled'
export const REACT_SCAN_LIBRARY_OPTIONS_STORAGE_KEY = 'react-scan-options'

const DESKTOP_QUERY_KEY = 'app'
const DESKTOP_QUERY_VALUE = 'desktop'
const MOTION_AVATAR_OVERLAY_QUERY_KEY = 'win'
const MOTION_AVATAR_OVERLAY_QUERY_VALUE = 'motion-avatar-overlay'
const CAPTURE_SURFACE_QUERY_KEY = 'kait_capture_surface'
const CAPTURE_DESCRIPTOR_QUERY_KEY = 'kait_capture'

export type ReactScanStateSource = 'query' | 'storage' | 'env' | 'disabled'
export type ReactScanBlockedReason = 'safe_mode' | 'capture_surface' | 'public_mobile' | 'iframe' | 'motion_avatar_overlay' | null

export interface ResolveReactScanStateParams {
  search?: string | null
  safeModeEnabled: boolean
  publicMobileContext: boolean
  desktopContext: boolean
  topLevelWindow: boolean
  motionAvatarOverlayWindow?: boolean
  captureSurfaceContext?: boolean
  storageOverride?: boolean | null
  envOverride?: string | null
  dev: boolean
  prod: boolean
}

export interface ReactScanResolvedState {
  enabled: boolean
  shouldRunInWindow: boolean
  forceInProduction: boolean
  source: ReactScanStateSource
  blockedReason: ReactScanBlockedReason
  queryOverride: boolean | null
  storageOverride: boolean | null
  envOverride: boolean | null
  preferenceEnabled: boolean
}

export function readReactScanQueryOverride(search?: string | null): boolean | null {
  const params = new URLSearchParams(search ?? '')

  for (const key of REACT_SCAN_QUERY_KEYS) {
    if (!params.has(key)) continue
    const value = params.get(key) ?? ''
    if (!value) return true
    const parsed = parseBooleanLike(value)
    if (parsed !== null) return parsed
  }

  return null
}

export function readReactScanStorageOverride(
  storage?: Pick<Storage, 'getItem'> | null,
): boolean | null {
  if (!storage) return null

  try {
    return parseBooleanLike(storage.getItem(REACT_SCAN_STORAGE_KEY) ?? null)
  } catch {
    return null
  }
}

export function writeReactScanStorageOverride(
  value: boolean | null,
  storage?: Pick<Storage, 'setItem' | 'removeItem'> | null,
): void {
  if (!storage) return

  try {
    if (value === null) {
      storage.removeItem(REACT_SCAN_STORAGE_KEY)
      return
    }

    storage.setItem(REACT_SCAN_STORAGE_KEY, value ? 'true' : 'false')
  } catch {
    // ignore storage write failures for optional profiling controls
  }
}

export function readReactScanLibraryOptions(
  storage?: Pick<Storage, 'getItem'> | null,
): Record<string, unknown> | null {
  if (!storage) return null

  try {
    const raw = storage.getItem(REACT_SCAN_LIBRARY_OPTIONS_STORAGE_KEY)
    if (!raw || typeof raw !== 'string') return null

    const value = JSON.parse(raw)
    return value && typeof value === 'object' && !Array.isArray(value)
      ? value as Record<string, unknown>
      : null
  } catch {
    return null
  }
}

export function readReactScanLibraryEnabled(
  storage?: Pick<Storage, 'getItem'> | null,
): boolean | null {
  const options = readReactScanLibraryOptions(storage)
  return typeof options?.enabled === 'boolean' ? options.enabled : null
}

export interface ReactScanLibraryOptionsPatch {
  enabled?: boolean
  showToolbar?: boolean
  log?: boolean
  animationSpeed?: 'slow' | 'fast' | 'off'
  trackUnnecessaryRenders?: boolean
  showFPS?: boolean
  showNotificationCount?: boolean
}

export function syncReactScanLibraryOptions(
  options: ReactScanLibraryOptionsPatch,
  storage?: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null,
): void {
  if (!storage) return

  try {
    const parsed = readReactScanLibraryOptions(storage)
    const next: Record<string, unknown> = {
      ...(parsed || {}),
    }

    if (typeof options.enabled === 'boolean') {
      next.enabled = options.enabled
    }

    if (typeof options.showToolbar === 'boolean') {
      next.showToolbar = options.showToolbar
    } else if (typeof options.enabled === 'boolean' && typeof next.showToolbar !== 'boolean') {
      next.showToolbar = options.enabled
    }

    if (typeof options.log === 'boolean') {
      next.log = options.log
    }

    if (options.animationSpeed === 'slow' || options.animationSpeed === 'fast' || options.animationSpeed === 'off') {
      next.animationSpeed = options.animationSpeed
    }

    if (typeof options.trackUnnecessaryRenders === 'boolean') {
      next.trackUnnecessaryRenders = options.trackUnnecessaryRenders
    }

    if (typeof options.showFPS === 'boolean') {
      next.showFPS = options.showFPS
    }

    if (typeof options.showNotificationCount === 'boolean') {
      next.showNotificationCount = options.showNotificationCount
    }

    storage.setItem(REACT_SCAN_LIBRARY_OPTIONS_STORAGE_KEY, JSON.stringify(next))
  } catch {
    // ignore storage sync failures for optional profiling controls
  }
}

export function isReactScanCaptureSurfaceContext(params?: {
  search?: string | null
}): boolean {
  const parsed = new URLSearchParams(params?.search ?? '')
  return parsed.get(CAPTURE_SURFACE_QUERY_KEY) === '1'
    && Boolean(parsed.get(CAPTURE_DESCRIPTOR_QUERY_KEY))
}

export function isReactScanDesktopContext(params?: {
  search?: string | null
  isElectronBridge?: boolean
}): boolean {
  if (params?.isElectronBridge === true) return true
  const parsed = new URLSearchParams(params?.search ?? '')
  return parsed.get(DESKTOP_QUERY_KEY) === DESKTOP_QUERY_VALUE
}

export function isReactScanMotionAvatarOverlayWindow(params?: {
  search?: string | null
  hostWindowRole?: string | null
}): boolean {
  const role = typeof params?.hostWindowRole === 'string' ? params.hostWindowRole.trim() : ''
  if (role === 'motionAvatarOverlay') return true
  const parsed = new URLSearchParams(params?.search ?? '')
  return parsed.get(MOTION_AVATAR_OVERLAY_QUERY_KEY) === MOTION_AVATAR_OVERLAY_QUERY_VALUE
}

export function isReactScanPublicMobileContext(params?: {
  search?: string | null
  hostname?: string | null
}): boolean {
  return shouldBootstrapPublicMobileSession({
    search: params?.search,
    hostname: params?.hostname,
  })
}

export function isReactScanTopLevelWindow(
  currentWindow?: Pick<Window, 'self' | 'top'> | null,
): boolean {
  if (!currentWindow) return false

  try {
    return currentWindow.self === currentWindow.top
  } catch {
    return false
  }
}

export function buildReactScanReloadUrl(currentUrl: string): string {
  const normalized = String(currentUrl || '').trim()
  if (!normalized) return normalized

  try {
    const url = new URL(normalized)
    for (const key of REACT_SCAN_QUERY_KEYS) {
      url.searchParams.delete(key)
    }
    return url.toString()
  } catch {
    return normalized
  }
}

export function applyReactScanQueryOverrideToUrl(currentUrl: string, value: boolean | null): string {
  const normalized = String(currentUrl || '').trim()
  if (!normalized) return normalized

  try {
    const url = new URL(normalized)
    for (const key of REACT_SCAN_QUERY_KEYS) {
      url.searchParams.delete(key)
    }
    if (value !== null) {
      url.searchParams.set(REACT_SCAN_QUERY_KEYS[0], value ? '1' : '0')
    }
    return url.toString()
  } catch {
    return normalized
  }
}

export function resolveReactScanState(
  params: ResolveReactScanStateParams,
): ReactScanResolvedState {
  const queryOverride = readReactScanQueryOverride(params.search)
  const storageOverride = params.storageOverride ?? null
  const envOverride = parseBooleanLike(params.envOverride ?? null)

  let blockedReason: ReactScanBlockedReason = null
  if (params.safeModeEnabled) {
    blockedReason = 'safe_mode'
  } else if (params.captureSurfaceContext) {
    blockedReason = 'capture_surface'
  } else if (params.publicMobileContext) {
    blockedReason = 'public_mobile'
  } else if (!params.topLevelWindow) {
    blockedReason = 'iframe'
  } else if (params.motionAvatarOverlayWindow) {
    blockedReason = 'motion_avatar_overlay'
  }

  let source: ReactScanStateSource = 'disabled'
  let preferenceEnabled = false

  if (queryOverride !== null) {
    source = 'query'
    preferenceEnabled = queryOverride
  } else if (storageOverride !== null) {
    source = 'storage'
    preferenceEnabled = storageOverride
  } else if (envOverride !== null) {
    source = 'env'
    preferenceEnabled = envOverride
  }

  const shouldRunInWindow = blockedReason === null && preferenceEnabled
  const enabled = shouldRunInWindow
  const forceInProduction = Boolean(params.prod && enabled)

  return {
    enabled,
    shouldRunInWindow,
    forceInProduction,
    source,
    blockedReason,
    queryOverride,
    storageOverride,
    envOverride,
    preferenceEnabled,
  }
}
