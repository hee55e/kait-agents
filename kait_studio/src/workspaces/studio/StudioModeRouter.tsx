import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import LoginPage from '../../components/auth/LoginPage'
import { BindingProvider } from '../../components/binding/BindingProvider'
import SegmentStylesProvider from '../../components/common/SegmentStylesProvider'
import StudioDesktopWindowFrame from '../../components/common/StudioDesktopWindowFrame'
import StudioLoadingScreen from '../../components/common/StudioLoadingScreen'
import StudioShellLoadingFrame from '../../components/common/StudioShellLoadingFrame'
import OnboardingGate from '../../features/onboarding/OnboardingGate'
import { StateEventsRouterProvider } from '../../services/stateEventsRouter'
import type { AuthData } from '../../stores/authStore'
import { markStartupTiming } from '../../utils/startupTiming'

import { markMiniNativeSurfaceReady } from '../../services/miniNativeActivityBridge'
import type { StudioMode } from './studioMode'
import {
  LazyMiniModeAIProfileSheet,
  LazyMiniModeChatMini,
} from './miniModeSurfaceLoader'
import { MotionAvatarCompanionHost } from '../../components/ai-instances/MotionAvatarCompanion'
import { MotionAvatarOverlayRoute } from '../../components/ai-instances/MotionAvatarOverlayRoute'

import { GlobalViewportSurfaceProvider } from '../../components/viewport/GlobalViewportSurfaceContext'

import useStore from '../../stores/useStore'
import { hasGlobalModalSurfaceOpen } from '../../components/shell/globalModalActivation'
import { preloadSidebarView } from '../../components/sidebar/sidebarViewLoaders'

markStartupTiming('renderer:studio-mode-router:module-loaded')

const ChatFullStandalone = lazy(() => import('../../components/chat/modes/ChatFullStandalone'))
const loadAppShell = () => import('../../components/shell/AppShell')
const AppShell = lazy(loadAppShell)
const GlobalModals = lazy(() => import('../../components/shell/GlobalModals'))
const PixelLivingWorldWorkspace = lazy(() => import('../../features/living-world/LivingWorldWorkspace'))
const PixelRecruitmentWorkspace = lazy(() => import('../../features/living-world/LivingWorldLegacyWorkspace'))

interface StudioModeRouterProps {
  mode: StudioMode
  auth: AuthData
  setAuth: (auth: AuthData) => void
  authError?: string | null
  onAuthErrorConsumed?: () => void
  initializing: boolean
  isMaximized: boolean
  stateEventsReady: boolean
}

interface StateEventsScopeProps {
  enabled: boolean
  children: ReactNode
}

function StateEventsScope({ enabled, children }: StateEventsScopeProps) {
  return (
    <StateEventsRouterProvider enabled={enabled}>
      {children}
    </StateEventsRouterProvider>
  )
}

interface StudioAppProvidersProps {
  enabled: boolean
  stateEventsReady?: boolean
  children: ReactNode
}

interface DeferredGlobalModalsProps {
  includeChatFullSurface?: boolean
  includeAIInstanceEditorSurface?: boolean
}

function StudioAppProviders({ enabled, stateEventsReady = true, children }: StudioAppProvidersProps) {
  return (
    <StateEventsRouterProvider enabled={enabled && stateEventsReady}>
      <BindingProvider>
        <SegmentStylesProvider />
        {children}
      </BindingProvider>
    </StateEventsRouterProvider>
  )
}

function DeferredGlobalModals({
  includeChatFullSurface = true,
  includeAIInstanceEditorSurface = true,
}: DeferredGlobalModalsProps = {}) {
  const hasOpenSurface = useStore((state) => hasGlobalModalSurfaceOpen({
    processorEditorOpen: state.processorEditorOpen,
    aiInstanceEditorOpen: state.aiInstanceEditorOpen,
    toolBuilderOpen: state.toolBuilderOpen,
    chatFullOpen: state.chatFullOpen,
    connectorsModalOpen: state.connectorsModalOpen,
    aiCreatorModalOpen: state.aiCreatorModalOpen,
    userSettingsOpen: state.userSettingsOpen,
    shortcutHelpOpen: state.shortcutHelpOpen,
    chatSessionTraceInspectorOpen: state.chatSessionTraceInspectorOpen,
    toolBrowserOpen: state.toolBrowserOpen,
    filterBrowserOpen: state.filterBrowserOpen,
    processorBrowserOpen: state.processorBrowserOpen,
    galleryOpen: state.galleryOpen,
    exploreAIModalOpen: state.exploreAIModalOpen,
    nodeConfigModalOpen: state.nodeConfigModalOpen,
    processorSkillBindingProcessorId: state.processorSkillBindingProcessorId,
  }, {
    includeChatFullSurface,
    includeAIInstanceEditorSurface,
  }))

  if (!hasOpenSurface) return null

  return (
    <Suspense fallback={null}>
      <GlobalModals
        includeChatFullSurface={includeChatFullSurface}
        includeAIInstanceEditorSurface={includeAIInstanceEditorSurface}
      />
    </Suspense>
  )
}

interface MobileMiniViewportShellProps {
  children: ReactNode
}

function MobileMiniViewportShell({ children }: MobileMiniViewportShellProps) {
  const [viewportMetrics, setViewportMetrics] = useState<{ height: number | null; offsetTop: number }>({
    height: null,
    offsetTop: 0,
  })

  useEffect(() => {
    if (typeof window === 'undefined') return

    const viewport = window.visualViewport
    let frameId: number | null = null
    let timeoutIds: number[] = []

    const measureViewport = () => {
      const layoutHeight = window.innerHeight
      const visualHeight = viewport?.height ?? layoutHeight
      const visualOffsetTop = viewport?.offsetTop ?? 0
      const visualBottom = visualHeight + visualOffsetTop
      const keyboardLikelyOpen = visualHeight < layoutHeight - 120
      const visualViewportDiffersFromLayout = Boolean(viewport) && (
        Math.abs(visualHeight - layoutHeight) > 1 || visualOffsetTop > 0
      )
      const shouldUseMeasuredViewport = keyboardLikelyOpen || visualViewportDiffersFromLayout
      const nextMetrics = shouldUseMeasuredViewport
        ? {
          // Browser chrome can reduce the visible height by less than the keyboard
          // threshold. Keep the shell inside the actual visual viewport in both cases.
          height: Math.max(1, visualBottom),
          offsetTop: Math.max(0, visualOffsetTop),
        }
        : {
          height: null,
          offsetTop: 0,
        }

      setViewportMetrics((prev) => {
        const roundedPrevHeight = prev.height == null ? null : Math.round(prev.height)
        const roundedNextHeight = nextMetrics.height == null ? null : Math.round(nextMetrics.height)
        const roundedPrevOffset = Math.round(prev.offsetTop)
        const roundedNextOffset = Math.round(nextMetrics.offsetTop)
        if (roundedPrevHeight === roundedNextHeight && roundedPrevOffset === roundedNextOffset) {
          return prev
        }
        return nextMetrics
      })

      if (!keyboardLikelyOpen && window.scrollY !== 0) {
        window.scrollTo(0, 0)
      }
    }

    const scheduleMeasure = () => {
      if (frameId != null) {
        window.cancelAnimationFrame(frameId)
      }
      frameId = window.requestAnimationFrame(() => {
        frameId = null
        measureViewport()
      })
    }

    const restoreAfterKeyboardDismiss = () => {
      scheduleMeasure()
      timeoutIds.forEach((id) => window.clearTimeout(id))
      timeoutIds = [80, 180, 320, 520].map((delay) => window.setTimeout(() => {
        measureViewport()
      }, delay))
    }

    const handleFocusIn = () => {
      scheduleMeasure()
    }

    const handleFocusOut = () => {
      restoreAfterKeyboardDismiss()
    }

    const previousHtmlHeight = document.documentElement.style.height
    const previousBodyHeight = document.body.style.height
    const previousHtmlOverscroll = document.documentElement.style.overscrollBehavior
    const previousBodyOverscroll = document.body.style.overscrollBehavior
    const previousHtmlBackgroundColor = document.documentElement.style.backgroundColor
    const previousBodyBackgroundColor = document.body.style.backgroundColor
    const previousBodyOverflow = document.body.style.overflow

    document.documentElement.style.height = '100%'
    document.body.style.height = '100%'
    document.documentElement.style.overscrollBehavior = 'none'
    document.body.style.overscrollBehavior = 'none'
    document.documentElement.style.backgroundColor = 'var(--bg-primary)'
    document.body.style.backgroundColor = 'var(--bg-primary)'
    document.body.style.overflow = 'hidden'

    scheduleMeasure()

    window.addEventListener('resize', scheduleMeasure)
    window.addEventListener('orientationchange', restoreAfterKeyboardDismiss)
    window.addEventListener('focusin', handleFocusIn, true)
    window.addEventListener('focusout', handleFocusOut, true)

    if (viewport) {
      viewport.addEventListener('resize', scheduleMeasure)
      viewport.addEventListener('scroll', scheduleMeasure)
    }

    return () => {
      if (frameId != null) {
        window.cancelAnimationFrame(frameId)
      }
      timeoutIds.forEach((id) => window.clearTimeout(id))
      window.removeEventListener('resize', scheduleMeasure)
      window.removeEventListener('orientationchange', restoreAfterKeyboardDismiss)
      window.removeEventListener('focusin', handleFocusIn, true)
      window.removeEventListener('focusout', handleFocusOut, true)
      if (viewport) {
        viewport.removeEventListener('resize', scheduleMeasure)
        viewport.removeEventListener('scroll', scheduleMeasure)
      }
      document.documentElement.style.height = previousHtmlHeight
      document.body.style.height = previousBodyHeight
      document.documentElement.style.overscrollBehavior = previousHtmlOverscroll
      document.body.style.overscrollBehavior = previousBodyOverscroll
      document.documentElement.style.backgroundColor = previousHtmlBackgroundColor
      document.body.style.backgroundColor = previousBodyBackgroundColor
      document.body.style.overflow = previousBodyOverflow
    }
  }, [])

  const style = (viewportMetrics.height == null
    ? undefined
    : {
      '--studio-mini-viewport-height': `${viewportMetrics.height}px`,
      '--studio-mini-viewport-offset-top': `${viewportMetrics.offsetTop}px`,
    } as CSSProperties)

  return (
    <div className="studio-mini-shell" style={style}>
      <div className="studio-mini-frame">{children}</div>
    </div>
  )
}

interface MiniModeStartupSurfaceProps {
  initializing: boolean
  auth: AuthData
  stateEventsReady: boolean
  nativeMiniSessionId: string | null
}

interface MiniSurfaceReadySignalProps {
  onReady: () => void
}

function MiniSurfaceReadySignal({ onReady }: MiniSurfaceReadySignalProps) {
  useLayoutEffect(() => {
    onReady()
  }, [onReady])

  return null
}


function MiniNativeReadyAfterPaint() {
  useLayoutEffect(() => {
    const firstFrame = window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        markMiniNativeSurfaceReady()
      })
    })

    return () => window.cancelAnimationFrame(firstFrame)
  }, [])

  return null
}

function MiniModeStartupSurface({
  initializing,
  auth,
  stateEventsReady,
  nativeMiniSessionId,
}: MiniModeStartupSurfaceProps) {
  const [surfaceReady, setSurfaceReady] = useState(false)
  const readyReportedRef = useRef(false)
  const handleSurfaceReady = useCallback(() => {
    if (readyReportedRef.current) return
    readyReportedRef.current = true
    setSurfaceReady(true)

    // Remove the web loader first, let the real ChatMini surface paint, and only
    // then release the Android splash that is covering this handoff.
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => {
        markMiniNativeSurfaceReady()
      })
    })
  }, [])

  useEffect(() => {
    if (!initializing) return
    readyReportedRef.current = false
    setSurfaceReady(false)
  }, [initializing])

  return (
    <MobileMiniViewportShell>
      <div className="relative flex h-full min-h-0 w-full bg-ide-bg">
        {!initializing ? (
          <StudioAppProviders enabled={auth.isAuthenticated} stateEventsReady={stateEventsReady}>
            <Suspense fallback={null}>
              <LazyMiniModeChatMini
                embedded
                mobileFullscreen
                onClose={() => window.close()}
                {...(nativeMiniSessionId
                  ? {
                    scopedInstanceId: 'android-native-mini',
                    scopedSessionId: nativeMiniSessionId,
                    scopedSessionKey: nativeMiniSessionId,
                  }
                  : {})}
              />
              <MiniSurfaceReadySignal onReady={handleSurfaceReady} />
            </Suspense>
            <Suspense fallback={null}>
              <LazyMiniModeAIProfileSheet />
            </Suspense>
            <DeferredGlobalModals includeChatFullSurface={false} />
          </StudioAppProviders>
        ) : null}

        {!surfaceReady ? (
          <div className="absolute inset-0 z-[100] flex bg-ide-bg">
            <StudioLoadingScreen label="KAIT" transparent fillParent />
          </div>
        ) : null}
      </div>
    </MobileMiniViewportShell>
  )
}

function readNativeMiniSessionId(): string | null {
  if (typeof window === 'undefined') return null
  try {
    const value = new URLSearchParams(window.location.search).get('session_id')?.trim() || ''
    return value ? value.slice(0, 256) : null
  } catch {
    return null
  }
}

function StudioModeRouter({
  mode,
  auth,
  setAuth,
  authError = null,
  onAuthErrorConsumed,
  initializing,
  isMaximized,
  stateEventsReady,
}: StudioModeRouterProps) {
  markStartupTiming('renderer:studio-mode-router:render:start', { mode, initializing, isAuthenticated: auth.isAuthenticated, stateEventsReady })
  const isMiniView = mode === 'mini'
  const nativeMiniSessionId = isMiniView ? readNativeMiniSessionId() : null
  const activeSidebarView = useStore((state) => state.activeSidebarView)

  useEffect(() => {
    if (
      mode === 'default'
      && auth.isAuthenticated
      && !initializing
      && stateEventsReady
    ) {
      void loadAppShell()
      void preloadSidebarView(activeSidebarView)
    }
  }, [activeSidebarView, auth.isAuthenticated, initializing, mode, stateEventsReady])

  const isMotionAvatarOverlay = typeof window !== 'undefined'
    && new URLSearchParams(window.location.search).get('win') === 'motion-avatar-overlay'

  if (isMotionAvatarOverlay) {
    return <MotionAvatarOverlayRoute />
  }

  if (isMiniView && (initializing || auth.isAuthenticated)) {
    markStartupTiming(
      initializing
        ? 'renderer:studio-mode-router:route:initializing'
        : 'renderer:studio-mode-router:route:mini',
      { mode },
    )
    return (
      <MiniModeStartupSurface
        initializing={initializing}
        auth={auth}
        stateEventsReady={stateEventsReady}
        nativeMiniSessionId={nativeMiniSessionId}
      />
    )
  }

  if (initializing) {
    markStartupTiming('renderer:studio-mode-router:route:initializing', { mode })
    return (
      <StudioShellLoadingFrame label="KAIT" />
    )
  }

  if (mode === 'pixel-hire') {
    return (
      <StateEventsScope enabled={auth.isAuthenticated}>
        <Suspense fallback={<div className="h-screen w-screen flex items-center justify-center text-ide-muted">Loading Pixel Hiring Simulation...</div>}>
          <PixelLivingWorldWorkspace />
        </Suspense>
      </StateEventsScope>
    )
  }

  if (mode === 'pixel-hire-legacy') {
    return (
      <StateEventsScope enabled={auth.isAuthenticated}>
        <Suspense fallback={<div className="h-screen w-screen flex items-center justify-center text-ide-muted">Loading Pixel Hiring Simulation...</div>}>
          <PixelRecruitmentWorkspace />
        </Suspense>
      </StateEventsScope>
    )
  }

  if (!auth.isAuthenticated) {
    markStartupTiming('renderer:studio-mode-router:route:login', { mode })
    return (
      <StudioDesktopWindowFrame>
        <LoginPage
          onLoginSuccess={() => window.location.reload()}
          fillParent
          authError={authError}
          onAuthErrorConsumed={onAuthErrorConsumed}
          onAuthenticated={setAuth}
        />
        {isMiniView ? <MiniNativeReadyAfterPaint /> : null}
      </StudioDesktopWindowFrame>
    )
  }

  if (mode === 'chat-full') {
    markStartupTiming('renderer:studio-mode-router:route:chat-full')
    return (
      <StudioDesktopWindowFrame>
        <StudioAppProviders enabled={auth.isAuthenticated} stateEventsReady={stateEventsReady}>
          <Suspense fallback={<div className="flex h-full w-full items-center justify-center text-ide-muted">Loading AI Chat mode...</div>}>
            <ChatFullStandalone />
          </Suspense>
          <DeferredGlobalModals includeChatFullSurface={false} />
        </StudioAppProviders>
      </StudioDesktopWindowFrame>
    )
  }

  markStartupTiming('renderer:studio-mode-router:route:default-shell', { stateEventsReady })
  return (
    <StudioAppProviders enabled={auth.isAuthenticated} stateEventsReady={stateEventsReady}>
      <GlobalViewportSurfaceProvider>
        <OnboardingGate>
          <Suspense fallback={<StudioShellLoadingFrame label="KAIT" />}>
            <AppShell isMaximized={isMaximized} />
          </Suspense>
        </OnboardingGate>
        <MotionAvatarCompanionHost />
        <DeferredGlobalModals />
      </GlobalViewportSurfaceProvider>
    </StudioAppProviders>
  )
}

export default StudioModeRouter
