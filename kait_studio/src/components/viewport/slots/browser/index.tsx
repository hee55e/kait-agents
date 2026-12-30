/**
 * BrowserRenderer - browser viewport owner selector
 *
 * Local studio viewport type stays `browser`, while backend runtime ownership can be
 * `chromium_browser` or `browser_use` without changing local viewport identity.
 */
import { lazy, Suspense } from 'react'
import { Loader2 } from 'lucide-react'
import { hasKaitDesktopBridge, isElectronRuntime } from '../../../../utils/platform'
import {
  isBackendBrowserRuntimeSlotType,
  type BackendBrowserRuntimeSlotType,
} from '../../../../types/viewportSlotConvergence'
import { DEFAULT_BROWSER_LANDING_URL } from './browserDefaults'

import type { ViewportPresentation } from '../../viewportPresentation'

// Lazy load browser runtime renderers
const ChromiumBrowserRenderer = lazy(() => import('./ChromiumBrowserRenderer'))
const BrowserUseRenderer = lazy(() => import('./BrowserUseRenderer'))

// =============================================================================
// Types
// =============================================================================

export interface BrowserState {
  url?: string
  title?: string
  screenshot?: string
  screenshot_base64?: string
  can_go_back?: boolean
  can_go_forward?: boolean
  viewport_width?: number
  viewport_height?: number
  profile_name?: string
  incognito?: boolean
  is_changed?: boolean
}

export interface BrowserConfig {
  initial_url?: string
  profile_name?: string
  persist_auth?: boolean
}

interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: Record<string, unknown>
}

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

export function resolveBrowserInitialUrl(
  config?: BrowserConfig,
  instance?: ViewportInstance
): string {
  const state = (instance?.state || {}) as Record<string, unknown>
  return (
    asNonEmptyString(state.url)
    || asNonEmptyString(state.last_opened_url)
    || asNonEmptyString(config?.initial_url)
    || asNonEmptyString(state.initial_url)
    || DEFAULT_BROWSER_LANDING_URL
  )
}

export interface BrowserRendererProps {
  instance?: ViewportInstance
  isActive?: boolean
  sessionId?: string
  state?: BrowserState
  status?: string
  config?: BrowserConfig
  executeAction?: (action: string, params?: Record<string, unknown>) => Promise<unknown>
  canvasNodeId?: string
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string

  presentation?: ViewportPresentation
}

export type BrowserRuntimeOwner = BackendBrowserRuntimeSlotType

export function resolveBrowserRuntimeOwner(instance?: ViewportInstance): BrowserRuntimeOwner {
  const state = (instance?.state || {}) as Record<string, unknown>
  const explicitOwner = asNonEmptyString(state.session_slot_type)
    || asNonEmptyString(state.slot_type)
    || asNonEmptyString(state.runtime_owner)
  return isBackendBrowserRuntimeSlotType(explicitOwner)
    ? explicitOwner
    : 'chromium_browser'
}

// =============================================================================
// BrowserRenderer Component
// =============================================================================

function BrowserRenderer({
  instance,
  isActive = true,
  config: externalConfig,
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
  canvasTargetAiName,

  presentation,
}: BrowserRendererProps) {
  const runtimeOwner = resolveBrowserRuntimeOwner(instance)
  const runtimeElectron = isElectronRuntime()
  const hasBridge = hasKaitDesktopBridge()

  if (runtimeOwner === 'browser_use') {
    return (
      <Suspense fallback={
        <div className="h-full flex flex-col items-center justify-center text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
          <Loader2 className="w-8 h-8 animate-spin mb-3" />
          <div>Initializing Managed Chromium...</div>
        </div>
      }>
        <BrowserUseRenderer
          instance={instance}
          isActive={isActive}

          presentation={presentation}
        />
      </Suspense>
    )
  }

  if (!hasBridge) {
    return (
      <div className="h-full flex flex-col items-center justify-center p-8 text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <div className="text-xl mb-4 font-semibold text-red-400">KAIT Desktop Bridge Required</div>
        <div className="text-sm text-center max-w-md leading-relaxed">
          The <strong>Browser Viewport</strong> relies on the desktop-attached Chromium runtime for performance,
          security, and login persistence.
          <br /><br />
          {runtimeElectron
            ? (
                <>
                  The desktop shell runtime was detected, but the <strong>KAIT Desktop bridge</strong> was not available in this window.
                  <br /><br />
                  Restart the desktop window from <strong>KAIT Desktop</strong> and verify `window.kaitDesktop?.isElectron === true`.
                </>
              )
            : (
                <>
                  Please run KAIT Studio within the <strong>KAIT Desktop</strong> application to use this feature.
                </>
              )}
          <br />
          (Legacy Playwright streaming has been deprecated)
        </div>
      </div>
    )
  }

  return (
    <Suspense fallback={
      <div className="h-full flex flex-col items-center justify-center text-ide-muted" style={{ backgroundColor: 'var(--viewport-surface)' }}>
        <Loader2 className="w-8 h-8 animate-spin mb-3" />
        <div>Initializing Attached Chromium...</div>
      </div>
    }>
      <ChromiumBrowserRenderer
        instance={instance}
        isActive={isActive}
        initialUrl={resolveBrowserInitialUrl(externalConfig, instance)}
        profileName={externalConfig?.profile_name || (instance?.state as any)?.profile_name || 'default'}
        canvasNodeId={canvasNodeId}
        canvasBindMode={canvasBindMode}
        canvasTargetAiId={canvasTargetAiId}
        canvasTargetAiName={canvasTargetAiName}

        presentation={presentation}
      />
    </Suspense>
  )
}

export default BrowserRenderer
