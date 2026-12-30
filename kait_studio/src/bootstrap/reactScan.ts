import {
  isReactScanCaptureSurfaceContext,
  isReactScanDesktopContext,
  isReactScanPublicMobileContext,
  isReactScanMotionAvatarOverlayWindow,
  readReactScanLibraryEnabled,
  isReactScanTopLevelWindow,
  readReactScanStorageOverride,
  resolveReactScanState,
  syncReactScanLibraryOptions,
} from '../utils/reactScan'
import { isStartupSafeModeEnabled } from '../utils/startupFlags'

const REACT_SCAN_GLOBAL_KEY = '__kait_react_scan_initialized__'
const REACT_SCAN_WINDOW_KEY = '__kait_react_scan_window_initialized__'
const REACT_SCAN_INTRO_GUARD_KEY = '__kait_react_scan_intro_guard__'
type ReactScanWindow = Window & typeof globalThis & {
  hideIntro?: boolean
  [key: string]: unknown
}

function suppressReactScanIntro(scanWindow: ReactScanWindow): void {
  try {
    Object.defineProperty(scanWindow, 'hideIntro', {
      configurable: true,
      enumerable: false,
      get() {
        return true
      },
      set() {
        return true
      },
    })
  } catch {
    scanWindow.hideIntro = true
  }
  scanWindow[REACT_SCAN_INTRO_GUARD_KEY] = true
}

const resolveReactScanWindow = (): ReactScanWindow | null => {
  if (typeof window === 'undefined') return null
  return window as unknown as ReactScanWindow
}
const initialWindow = resolveReactScanWindow()
const initialDesktopBridge = initialWindow?.kaitDesktop as { hostWindow?: { role?: string | null } } | undefined
const motionAvatarOverlayWindow = isReactScanMotionAvatarOverlayWindow({
  search: initialWindow?.location?.search ?? null,
  hostWindowRole: initialDesktopBridge?.hostWindow?.role ?? null,
})
const reactScanState = resolveReactScanState({
  search: initialWindow?.location?.search ?? null,
  safeModeEnabled: isStartupSafeModeEnabled(),
  publicMobileContext: isReactScanPublicMobileContext({
    search: initialWindow?.location?.search ?? null,
    hostname: initialWindow?.location?.hostname ?? null,
  }),
  desktopContext: isReactScanDesktopContext({
    search: initialWindow?.location?.search ?? null,
    isElectronBridge: initialWindow?.kaitDesktop?.isElectron === true,
  }),
  topLevelWindow: isReactScanTopLevelWindow(initialWindow),
  motionAvatarOverlayWindow,
  captureSurfaceContext: isReactScanCaptureSurfaceContext({
    search: initialWindow?.location?.search ?? null,
  }),
  storageOverride: readReactScanStorageOverride(initialWindow?.localStorage),
  envOverride: import.meta.env.VITE_REACT_SCAN ?? null,
  dev: import.meta.env.DEV,
  prod: import.meta.env.PROD,
})
const reactScanLibraryEnabled = reactScanState.shouldRunInWindow
  ? (readReactScanLibraryEnabled(initialWindow?.localStorage) ?? true)
  : false

if (!motionAvatarOverlayWindow) {
  syncReactScanLibraryOptions(
    {
      enabled: reactScanLibraryEnabled,
      showToolbar: reactScanState.shouldRunInWindow,
      log: false,
      animationSpeed: 'off',
      trackUnnecessaryRenders: false,
      showFPS: false,
      showNotificationCount: true,
    },
    initialWindow?.localStorage,
  )
}

const isAlreadyInitialized = initialWindow?.[REACT_SCAN_WINDOW_KEY] === true

if (reactScanState.shouldRunInWindow && !isAlreadyInitialized && initialWindow) {
  const reactScanWindow = initialWindow
  reactScanWindow[REACT_SCAN_WINDOW_KEY] = true

  if (reactScanWindow[REACT_SCAN_GLOBAL_KEY] !== true) {
    suppressReactScanIntro(reactScanWindow)
    void import('react-scan/all-environments').then(({ scan }) => {
      scan({
        enabled: reactScanLibraryEnabled,
        dangerouslyForceRunInProduction: reactScanState.forceInProduction,
        showToolbar: true,
        log: false,
        animationSpeed: 'off',
        trackUnnecessaryRenders: false,
        showFPS: false,
        showNotificationCount: true,
      })
      reactScanWindow[REACT_SCAN_GLOBAL_KEY] = true
    }).catch(() => {
      // react-scan initialization failures are intentionally ignored in non-dev use-cases
    })
  }
}
