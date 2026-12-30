import { useEffect, useRef, useState } from 'react'
import apiClient from '../../api/client'
import { shouldPreloadChatBlocks } from '../../bootstrap/chatBlockPreloadPolicy'
import {
  announceMiniChatClosingFromCurrentWindow,
  announceMiniChatReadyFromCurrentWindow,
  getMiniChatWindowId,
  publishMiniChatViewportProjection,
  subscribeMiniChatWindowMessages,
} from '../../services/miniChatWindowBridge'
import {
  buildActiveMiniViewportTransportPayload,
  serializeMiniViewportMirrorState,
  serializeMiniViewportProjection,
} from '../../services/miniViewportProjection'
import { routeDesktopOpenFile, startDesktopFileOpenConsumer } from '../../services/desktopFileOpen'
import { startRealtimeActivityConnector } from '../../services/realtimeActivityConnector'
import {
  loadRealtimeActivityConfig,
  toRealtimeActivityConnectorOptions,
} from '../../services/realtimeActivityConfig'
import { readStartupAuthToken, resolveStartupAuthState } from '../../services/startupAuth'
import type { MainStore, NeuralStore, StoreApiType } from '../../services/storeSync/types'
import type { AuthData, AuthStore } from '../../stores/authStore'
import useEnvStore from '../../stores/envStore'
import useNeuralStore from '../../stores/neuralStore'
import useStore from '../../stores/useStore'
import { isViewportType } from '../../stores/viewportStore'
import type { VoiceSettings } from '../../stores/voiceStore'

import { prefetchSidebarCriticalData } from '../../resources/sidebarCriticalDataResource'

import {
  isMiniNativeActivityBridgeAvailable,
  startMiniNativeActivityBridge,
} from '../../services/miniNativeActivityBridge'
import { schedulePostPaintIdle } from '../../utils/postPaintIdle'
import { isElectron } from '../../utils/platform'
import { markStartupReadinessGate, markStartupTiming } from '../../utils/startupTiming'
import { readCurrentStudioMode, type StudioMode } from './studioMode'

markStartupTiming('renderer:studio-runtime:module-loaded')

interface UseStudioRuntimeParams {
  auth: AuthData
  setAuth: AuthStore['setAuth']
  logout: AuthStore['logout']
}

interface UseStudioRuntimeResult {
  mode: StudioMode
  initializing: boolean
  isMaximized: boolean
  stateEventsReady: boolean
}

const REALTIME_ACTIVITY_FALLBACK_OPTIONS = {
  includeCompletions: true,
  includeResourceUpdates: false,
  includeAlerts: false,
  enableNativeNotification: true,
  requestPermissionOnStart: true,
}

export function useStudioRuntime({
  auth,
  setAuth,
  logout,
}: UseStudioRuntimeParams): UseStudioRuntimeResult {
  markStartupTiming('renderer:studio-runtime:hook:start', { hasToken: Boolean(auth.token), isAuthenticated: auth.isAuthenticated })
  const mode = readCurrentStudioMode()
  const isMiniView = mode === 'mini'
  const [initializing, setInitializing] = useState(() => Boolean(auth.token) && !auth.isAuthenticated)
  const [isMaximized, setIsMaximized] = useState(false)
  const [stateEventsReady, setStateEventsReady] = useState(false)
  const setAuthRef = useRef(setAuth)

  // Identity projection is opt-in in Electron main. Revalidate via the existing authenticated
  // API owner, not persisted account snapshots; never send credentials over this bridge.
  useEffect(() => {
    const bridge = (window.kaitDesktop as unknown as { launcherProfile?: { publish(user: unknown): Promise<boolean> } } | undefined)?.launcherProfile
    if (!bridge || mode !== 'default') return
    let cancelled = false
    let refreshing = false
    const clear = () => { void bridge.publish(null).catch(() => {}) }
    const refresh = async () => {
      if (refreshing) return
      refreshing = true
      if (!auth.isAuthenticated) { clear(); refreshing = false; return }
      try {
        const user = await apiClient.getCurrentUser()
        if (cancelled) return
        await bridge.publish({ user_id: user.user_id, username: user.username, full_name: user.full_name, is_active: user.is_active })
      } catch { if (!cancelled) clear() }
      finally { refreshing = false }
    }
    void refresh()
    const timer = window.setInterval(() => { void refresh() }, 8000)
    window.addEventListener('pagehide', clear)
    return () => { cancelled = true; window.clearInterval(timer); window.removeEventListener('pagehide', clear); clear() }
  }, [auth.isAuthenticated, auth.token, mode])

  const nativeMiniBridgeAvailable = isMiniView && isMiniNativeActivityBridgeAvailable()

  useEffect(() => {
    setAuthRef.current = setAuth
  }, [setAuth])

  useEffect(() => {
    if (!isElectron() || isMiniView) return

    const checkMaximized = async () => {
      try {
        const windowControls = window.kaitDesktop?.windowControls
        if (!windowControls?.isMaximized) {
          setIsMaximized(false)
          return
        }
        const maximized = await windowControls.isMaximized()
        setIsMaximized(maximized ?? false)
      } catch (error) {
        console.error('Failed to check maximized state:', error)
      }
    }

    void checkMaximized()
    window.addEventListener('resize', checkMaximized)
    return () => window.removeEventListener('resize', checkMaximized)
  }, [isMiniView])

  useEffect(() => {
    const desktop = window.kaitDesktop
    if (!auth.isAuthenticated || initializing || mode !== 'default' || desktop?.hostWindow?.role !== 'main' || !desktop.fileOpen) return
    return startDesktopFileOpenConsumer(desktop.fileOpen, request => routeDesktopOpenFile(request, useStore.getState))
  }, [auth.isAuthenticated, initializing, mode])

  const lastMiniViewportProjectionSignatureRef = useRef<string>('')
  const lastMiniViewportMirrorSignatureRef = useRef<string>('')
  const lastMiniWindowIdsSignatureRef = useRef<string>('')

  useEffect(() => {
    if (isMiniView) {
      const miniWindowId = announceMiniChatReadyFromCurrentWindow()
      const handleBeforeUnload = () => {
        announceMiniChatClosingFromCurrentWindow(miniWindowId)
      }

      window.addEventListener('beforeunload', handleBeforeUnload)
      return () => {
        window.removeEventListener('beforeunload', handleBeforeUnload)
        announceMiniChatClosingFromCurrentWindow(miniWindowId)
      }
    }

    const openerWindowId = getMiniChatWindowId()
    const publishProjectionToTargets = (targetWindowIds: string[]) => {
      if (targetWindowIds.length === 0) return
      const state = useStore.getState()
      const payload = buildActiveMiniViewportTransportPayload({
        activeViewportId: state.activeViewportId,
        viewportInstances: state.viewportInstances,
      })
      targetWindowIds.forEach((targetWindowId) => {
        publishMiniChatViewportProjection({
          targetWindowId,
          openerWindowId,
          projection: payload.projection,
          viewportState: payload.viewportState,
        })
      })
    }

    const uiState = useStore.getState()
    uiState.clearMiniChatWindows()
    lastMiniViewportProjectionSignatureRef.current = ''
    lastMiniViewportMirrorSignatureRef.current = ''
    lastMiniWindowIdsSignatureRef.current = ''

    const unsubscribeBridge = subscribeMiniChatWindowMessages((message) => {
      if (!message.windowId) return
      if (message.openerWindowId !== openerWindowId) return

      if (message.type === 'mini_chat_open_requested' || message.type === 'mini_chat_opened') {
        uiState.registerMiniChatWindow(message.windowId)
        publishProjectionToTargets([message.windowId])
        return
      }

      if (message.type === 'mini_chat_viewport_projection_sync_requested') {
        uiState.registerMiniChatWindow(message.windowId)
        publishProjectionToTargets([message.windowId])
        return
      }

      if (message.type === 'mini_chat_viewport_activate_requested' && message.instanceId) {
        useStore.getState().activateViewport(message.instanceId)
        return
      }

      if (message.type === 'mini_chat_viewport_close_requested' && message.instanceId) {
        useStore.getState().closeViewport(message.instanceId)
        return
      }

      if (message.type === 'mini_chat_viewport_create_requested' && message.viewportType) {
        if (isViewportType(message.viewportType)) {
          const instanceId = useStore.getState().createViewportInstance(
            message.viewportType,
            {},
            null,
            message.viewportCreateOptions,
          )
          if (instanceId) {
            publishProjectionToTargets([message.windowId])
          }
        } else {
          console.warn('[StudioRuntime] Ignoring invalid mini chat viewport type:', message.viewportType)
        }
        return
      }

      if (message.type === 'mini_chat_closing') {
        uiState.unregisterMiniChatWindow(message.windowId)
      }
    })

    const unsubscribeViewportProjection = useStore.subscribe((state) => {
      const targetWindowIds = Array.isArray(state.miniChatWindowIds)
        ? state.miniChatWindowIds.filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
        : []
      const payload = buildActiveMiniViewportTransportPayload({
        activeViewportId: state.activeViewportId,
        viewportInstances: state.viewportInstances,
      })
      const projectionSignature = serializeMiniViewportProjection(payload.projection)
      const mirrorSignature = serializeMiniViewportMirrorState(payload.viewportState)
      const windowIdsSignature = JSON.stringify(targetWindowIds)

      if (
        projectionSignature === lastMiniViewportProjectionSignatureRef.current
        && mirrorSignature === lastMiniViewportMirrorSignatureRef.current
        && windowIdsSignature === lastMiniWindowIdsSignatureRef.current
      ) {
        return
      }

      lastMiniViewportProjectionSignatureRef.current = projectionSignature
      lastMiniViewportMirrorSignatureRef.current = mirrorSignature
      lastMiniWindowIdsSignatureRef.current = windowIdsSignature
      publishProjectionToTargets(targetWindowIds)
    })

    return () => {
      unsubscribeBridge()
      unsubscribeViewportProjection()
    }
  }, [isMiniView])

  useEffect(() => {
    const handleOAuthCallback = async () => {
      const params = new URLSearchParams(window.location.search)
      const code = params.get('code')
      const state = params.get('state')

      if (code && state) {
        console.log('[App] Detected OAuth callback, forwarding to backend...')
        try {
          await apiClient.completeConnectorOAuthCallback(code, state)
          console.log('[App] OAuth callback processed successfully')
          window.history.replaceState({}, '', window.location.pathname)
        } catch (error) {
          console.error('[App] Error processing OAuth callback:', error)
        }
      }
    }

    void handleOAuthCallback()
  }, [])

  useEffect(() => {
    // Already authenticated in-memory: nothing to bootstrap.
    if (auth.isAuthenticated) return

    // No stored token means a genuine signed-out state — let the router show login.
    // Read the persisted token (not just the in-memory prop) so this stays aligned
    // with resolveStartupAuthState, which validates against the stored token.
    if (!readStartupAuthToken()) {
      setInitializing(false)
      return
    }

    // A stored token without an authenticated in-memory session means either the
    // first startup, or that the in-memory auth flag was dropped while the token
    // survived (e.g. a Vite HMR store re-init during dev editing). Re-validate the
    // token against the server instead of falling through to the login screen.
    let cancelled = false
    let cancelChatBlockPreload: (() => void) | null = null

    const checkAuth = async () => {
      markStartupTiming('renderer:studio-runtime:auth:start')
      const authState = await resolveStartupAuthState({
        readCurrentUser: () => apiClient.getCurrentUser(),
      })
      markStartupTiming('renderer:studio-runtime:auth:resolved', {
        isAuthenticated: authState.isAuthenticated,
        didTimeout: authState.didTimeout,
        hasUser: Boolean(authState.user),
      })

      if (cancelled) return

      setAuthRef.current({
        token: authState.token,
        user: authState.user as Record<string, unknown> | null,
        isAuthenticated: authState.isAuthenticated,
      })
      setInitializing(false)
      markStartupTiming('renderer:studio-runtime:auth:applied', { isAuthenticated: authState.isAuthenticated })

      if (shouldPreloadChatBlocks()) {
        cancelChatBlockPreload = schedulePostPaintIdle(() => {
          void import('../../components/chat/blocks/registry/index')
            .then(({ segmentRegistry }) => segmentRegistry.preloadCommon())
            .catch((error: unknown) => {
              console.warn('[App] Failed to preload block components:', error)
            })
        }, { timeout: 3000 })
      }
    }

    void checkAuth()

    return () => {
      cancelled = true
      cancelChatBlockPreload?.()
    }
  }, [auth.token, auth.isAuthenticated])

  useEffect(() => {
    const onAuthInvalid = () => {
      logout('Session expired or invalid authentication. Please log in again.')
    }

    window.addEventListener('kait:auth-invalid', onAuthInvalid)
    return () => window.removeEventListener('kait:auth-invalid', onAuthInvalid)
  }, [logout])

  useEffect(() => {
    if (!auth.isAuthenticated || isMiniView) return

    let cancelled = false

    const preloadVoiceSettings = async () => {
      try {
        const config = await apiClient.getExecutorConfig()
        if (cancelled) return
        const voice = (config as { custom_settings?: { voice?: unknown } })?.custom_settings?.voice
        if (voice) {
          useStore.getState().syncFromConfig(voice as VoiceSettings)
        }
      } catch (error) {
        if (cancelled) return
        console.warn('[App] Failed to preload voice settings:', error)
      }
    }

    void preloadVoiceSettings()

    return () => {
      cancelled = true
    }
  }, [auth.isAuthenticated, isMiniView])

  useEffect(() => {
    if (!auth.isAuthenticated) {
      setStateEventsReady(false)
      return
    }

    let cancelled = false
    let cleanupStoreSyncHandlers: (() => void) | null = null
    setStateEventsReady(false)
    const mainStoreWithEnv = {
      getState: () => ({
        ...useStore.getState(),
        ...useEnvStore.getState(),
      }),
    } as unknown as StoreApiType<MainStore>

    markStartupTiming('renderer:studio-runtime:store-sync-import:start')
    void import('../../services/storeSyncHandlers')
      .then(({ initStoreSyncHandlers }) => {
        if (cancelled) return
        markStartupTiming('renderer:studio-runtime:store-sync-import:resolved')
        cleanupStoreSyncHandlers = initStoreSyncHandlers(
          mainStoreWithEnv,
          useNeuralStore as unknown as StoreApiType<NeuralStore>
        )
        markStartupTiming('renderer:studio-runtime:store-sync-ready')
        markStartupReadinessGate('store_sync_ready')

        if (mode === 'default') {
          prefetchSidebarCriticalData()
        }
        setStateEventsReady(true)
      })
      .catch((error: unknown) => {
        if (cancelled) return
        markStartupTiming('renderer:studio-runtime:store-sync-error', { error: error instanceof Error ? error.message : String(error) })
        setStateEventsReady(false)
        console.warn('[App] Failed to initialize store sync handlers:', error)
      })

    return () => {
      cancelled = true
      cleanupStoreSyncHandlers?.()
    }
  }, [auth.isAuthenticated, mode])

  useEffect(() => {
    if (!auth.isAuthenticated || !nativeMiniBridgeAvailable) return
    return startMiniNativeActivityBridge({
      getStoreState: useStore.getState,
      subscribeStore: useStore.subscribe as unknown as (
        listener: (state: ReturnType<typeof useStore.getState>) => void
      ) => () => void,
    })
  }, [auth.isAuthenticated, nativeMiniBridgeAvailable])

  useEffect(() => {
    if (!auth.isAuthenticated || (isMiniView && !nativeMiniBridgeAvailable)) return

    let cancelled = false
    let stopRealtimeConnector: (() => void) | null = null

    const initRealtimeConnector = async () => {
      markStartupTiming('renderer:studio-runtime:realtime:start')
      try {
        const config = await loadRealtimeActivityConfig()
        if (cancelled) return
        markStartupTiming('renderer:studio-runtime:realtime:config-loaded')
        const connectorOptions = toRealtimeActivityConnectorOptions(config)
        stopRealtimeConnector = startRealtimeActivityConnector(
          nativeMiniBridgeAvailable
            ? {
                ...connectorOptions,
                enableNativeNotification: false,
                requestPermissionOnStart: false,
              }
            : connectorOptions
        )
      } catch (error) {
        if (cancelled) return
        markStartupTiming('renderer:studio-runtime:realtime:fallback', { error: error instanceof Error ? error.message : String(error) })
        console.warn('[App] Failed to load realtime connector config, fallback to defaults:', error)
        stopRealtimeConnector = startRealtimeActivityConnector(
          nativeMiniBridgeAvailable
            ? {
                ...REALTIME_ACTIVITY_FALLBACK_OPTIONS,
                enableNativeNotification: false,
                requestPermissionOnStart: false,
              }
            : REALTIME_ACTIVITY_FALLBACK_OPTIONS
        )
      }
    }

    void initRealtimeConnector()

    return () => {
      cancelled = true
      stopRealtimeConnector?.()
    }
  }, [auth.isAuthenticated, isMiniView, nativeMiniBridgeAvailable])

  // Hold the app in the initializing (loading) state whenever we still have a
  // stored token but no authenticated in-memory session. This keeps the router
  // on the loading frame — instead of flashing the login screen — while the
  // startup/HMR re-validation above resolves. A real logout clears the stored
  // token, so this never masks a genuine signed-out state.
  const revalidatingStoredSession = Boolean(readStartupAuthToken()) && !auth.isAuthenticated

  return {
    mode,
    initializing: initializing || revalidatingStoredSession,
    isMaximized,
    stateEventsReady,
  }
}
