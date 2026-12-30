import {
  ChevronDown,
  Keyboard,
  LogOut,
  Menu,
  Moon,
  MoreHorizontal,
  PanelLeftClose,
  Sun,
} from 'lucide-react'
import {
  lazy,
  memo,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import type { ColorStyleMode, ColorStyleSlots } from '../../theme/colorStyleContract'
import { getColorStyleCatalogForTheme } from '../../theme/colorStyleCatalog'
import type { TextureMode, ThemeMode } from '../../theme/themeContract'
import { modalBodyStateAttrs } from '../ui/modalBodyState'

import AIIdentityAvatar from '../ui/AIIdentityAvatar'
import KaitMark from '../brand/KaitMark'
import { openWorkspaceInNewTab } from '../../utils/workspaceMode'
import {
  getTrackedMiniChatWindowIds,
  requestMiniChatWindowPresenceSync,
  type OpenMiniChatWindowResult,
} from '../../services/miniChatWindowBridge'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'
import { formatShortcutLabels, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'
import { getOrderedChatSubscriptions, pickDominantSessionSubscription } from '../chat/utils/sessionSubscriptions'

interface AuthState {
  isAuthenticated: boolean
  user?: {
    email?: string
    username?: string
    full_name?: string
    profile_image_url?: string
  }
}

interface AIInstance {
  ai_instance_id: string
  name: string
  profile_image_url?: string
  [key: string]: unknown
}

type ThemeType = ThemeMode

const LazyColorStyleSlotTray = lazy(() => import('../theme/ColorStyleSlotTray'))
const LazyAccentColorPicker = lazy(() => import('../ui/AccentColorPicker'))
const LazyTexturePicker = lazy(() => import('../ui/TexturePicker'))

const createPreloadOnce = (loader: () => Promise<unknown>) => {
  let preloadPromise: Promise<void> | null = null

  return (): Promise<void> => {
    if (!preloadPromise) {
      preloadPromise = loader().then(() => undefined, () => undefined)
    }
    return preloadPromise
  }
}

const createDeferredPreloadOnce = (preload: () => Promise<void>) => {
  let scheduled = false

  return (): void => {
    if (scheduled) return
    scheduled = true

    const run = () => {
      void preload()
    }

    if (typeof window === 'undefined') {
      run()
      return
    }

    if (typeof window.requestIdleCallback === 'function') {
      window.requestIdleCallback(() => {
        run()
      }, { timeout: 1200 })
      return
    }

    window.setTimeout(run, 0)
  }
}

const preloadHeaderAppearanceControls = createPreloadOnce(() => Promise.all([
  import('../theme/ColorStyleSlotTray'),
  import('../ui/AccentColorPicker'),
  import('../ui/TexturePicker'),
]))
const preloadUserSettingsModal = createPreloadOnce(() => import('../settings/UserSettingsModal'))
const preloadShortcutHelpOverlay = createPreloadOnce(() => import('./ShortcutHelpOverlay'))
const preloadChatFullSurface = createPreloadOnce(() => import('../chat/modes/ChatFull'))
const preloadConnectorsModal = createPreloadOnce(() => import('../connectors/ConnectorsModal'))

const scheduleHeaderAppearanceControlsPreload = createDeferredPreloadOnce(preloadHeaderAppearanceControls)
const scheduleUserSettingsModalPreload = createDeferredPreloadOnce(preloadUserSettingsModal)
const scheduleShortcutHelpOverlayPreload = createDeferredPreloadOnce(preloadShortcutHelpOverlay)
const scheduleChatFullSurfacePreload = createDeferredPreloadOnce(preloadChatFullSurface)
const scheduleConnectorsModalPreload = createDeferredPreloadOnce(preloadConnectorsModal)

const HEADER_PICKER_FALLBACK = (
  <div className="flex min-h-[40px] items-center justify-center rounded-xl border border-ide-border/50 px-3 text-[11px] text-ide-muted">
    Loading appearance…
  </div>
)

interface HeaderMoreMenuPosition {
  left: number
  top?: number
  bottom?: number
  maxHeight: number
}

const HEADER_MORE_MENU_WIDTH_PX = 288
const HEADER_MORE_MENU_EDGE_PADDING_PX = 12
const HEADER_MORE_MENU_GAP_PX = 8
const HEADER_MENU_OPENING_ATTR = 'data-header-menu-opening'

type UserSettingsInitialTab = 'profile' | 'env' | 'executor' | 'voice' | 'segments' | 'appearance' | 'performance' | 'display'

interface StoreState {
  auth: AuthState
  logout: () => void
  sidebarOpen: boolean
  toggleSidebar: () => void
  propertiesPanelOpen: boolean
  propertiesAutoFollowSelectionEnabled: boolean
  togglePropertiesPanel: () => void
  togglePropertiesAutoFollowSelection: () => void
  texture: TextureMode
  iconOverrides: IconOverrideMap
  cycleIconOverride: (semanticId: 'header.viewport' | 'header.properties') => void
  chatPanelOpen: boolean
  toggleChatPanel: () => void
  viewportPanelOpen: boolean
  toggleViewportPanel: () => void
  triggerPanelOpen: boolean
  toggleTriggerPanel: () => void
  debugPanelOpen: boolean
  toggleDebugPanel: () => void
  mcpPanelOpen: boolean
  toggleMCPPanel: () => void
  workspaceLayoutMode: 'dock' | 'canvas'
  toggleWorkspaceLayoutMode: () => void
  panelLayoutMode: 'tabs' | 'split'
  togglePanelLayoutMode: () => void
  miniChatWindowIds: string[]
  openMiniChatWindow: () => Promise<OpenMiniChatWindowResult>
  closeAllMiniChatWindows: () => void
  replaceMiniChatWindowIds: (windowIds: string[]) => void
  currentAI: AIInstance | null
  chatSubscriptions: Record<string, unknown>
  chatSubscriptionOrder: string[]
  openChatFull: () => void
  openConnectorsModal: () => void
  theme: ThemeType
  toggleTheme: () => void
  colorStyleSlots: ColorStyleSlots
  setColorStyleForTheme: (theme: ThemeType, colorStyle: ColorStyleMode) => void
  openUserSettings: (options?: { initialTab?: UserSettingsInitialTab | null }) => void
  openGallery: () => void
  openShortcutHelp: () => void
}

function Header() {
  const { t } = useTranslation()

  const {
    auth,
    logout,
    sidebarOpen,
    toggleSidebar,
    propertiesPanelOpen,
    propertiesAutoFollowSelectionEnabled,
    togglePropertiesPanel,
    togglePropertiesAutoFollowSelection,
    texture,
    iconOverrides,
    cycleIconOverride,
    chatPanelOpen,
    toggleChatPanel,
    viewportPanelOpen,
    toggleViewportPanel,
    triggerPanelOpen,
    toggleTriggerPanel,
    debugPanelOpen,
    toggleDebugPanel,
    mcpPanelOpen,
    toggleMCPPanel,
    workspaceLayoutMode,
    toggleWorkspaceLayoutMode,
    panelLayoutMode,
    togglePanelLayoutMode,
    miniChatWindowIds,
    openMiniChatWindow,
    closeAllMiniChatWindows,
    replaceMiniChatWindowIds,
    currentAI,
    chatSubscriptions,
    chatSubscriptionOrder,
    openChatFull,
    openConnectorsModal,
    theme,
    toggleTheme,
    colorStyleSlots,
    setColorStyleForTheme,
    openUserSettings,
    openGallery,
    openShortcutHelp,
  } = useStore((state) => ({
    auth: state.auth,
    logout: state.logout,
    sidebarOpen: state.sidebarOpen,
    toggleSidebar: state.toggleSidebar,
    propertiesPanelOpen: state.propertiesPanelOpen,
    propertiesAutoFollowSelectionEnabled: state.propertiesAutoFollowSelectionEnabled,
    togglePropertiesPanel: state.togglePropertiesPanel,
    togglePropertiesAutoFollowSelection: state.togglePropertiesAutoFollowSelection,
    texture: state.texture,
    iconOverrides: state.iconOverrides,
    cycleIconOverride: state.cycleIconOverride,
    chatPanelOpen: state.chatPanelOpen,
    toggleChatPanel: state.toggleChatPanel,
    viewportPanelOpen: state.viewportPanelOpen,
    toggleViewportPanel: state.toggleViewportPanel,
    triggerPanelOpen: state.triggerPanelOpen,
    toggleTriggerPanel: state.toggleTriggerPanel,
    debugPanelOpen: state.debugPanelOpen,
    toggleDebugPanel: state.toggleDebugPanel,
    mcpPanelOpen: state.mcpPanelOpen,
    toggleMCPPanel: state.toggleMCPPanel,
    workspaceLayoutMode: (state as any).workspaceLayoutMode as 'dock' | 'canvas',
    toggleWorkspaceLayoutMode: (state as any).toggleWorkspaceLayoutMode,
    panelLayoutMode: state.panelLayoutMode,
    togglePanelLayoutMode: state.togglePanelLayoutMode,
    miniChatWindowIds: state.miniChatWindowIds,
    openMiniChatWindow: state.openMiniChatWindow,
    closeAllMiniChatWindows: state.closeAllMiniChatWindows,
    replaceMiniChatWindowIds: (state as any).replaceMiniChatWindowIds,
    currentAI: state.currentAI,
    chatSubscriptions: (state as any).chatSubscriptions || {},
    chatSubscriptionOrder: (state as any).chatSubscriptionOrder || [],
    openChatFull: state.openChatFull,
    openConnectorsModal: state.openConnectorsModal,
    theme: state.theme,
    toggleTheme: state.toggleTheme,
    colorStyleSlots: state.colorStyleSlots,
    setColorStyleForTheme: state.setColorStyleForTheme,
    openUserSettings: state.openUserSettings,
    openGallery: state.openGallery,
    openShortcutHelp: state.openShortcutHelp,
  }), shallow) as unknown as StoreState

  const darkColorStyleOptions = getColorStyleCatalogForTheme('dark')
  const lightColorStyleOptions = getColorStyleCatalogForTheme('light')

  const [moreMenuOpen, setMoreMenuOpen] = useState(false)
  const [moreMenuPosition, setMoreMenuPosition] = useState<HeaderMoreMenuPosition | null>(null)
  const [appearanceControlsReady, setAppearanceControlsReady] = useState(false)
  const moreMenuRef = useRef<HTMLDivElement | null>(null)
  const moreMenuButtonRef = useRef<HTMLButtonElement | null>(null)
  const appearanceControlsFrameRef = useRef<number | null>(null)
  const menuOpenFastPathFrameRef = useRef<number | null>(null)
  const menuOpenFastPathCleanupFrameRef = useRef<number | null>(null)

  const clearHeaderMenuOpenFastPath = useCallback(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.removeAttribute(HEADER_MENU_OPENING_ATTR)
    }
    if (typeof window === 'undefined') return
    if (menuOpenFastPathFrameRef.current !== null) {
      window.cancelAnimationFrame(menuOpenFastPathFrameRef.current)
      menuOpenFastPathFrameRef.current = null
    }
    if (menuOpenFastPathCleanupFrameRef.current !== null) {
      window.cancelAnimationFrame(menuOpenFastPathCleanupFrameRef.current)
      menuOpenFastPathCleanupFrameRef.current = null
    }
  }, [])

  const startHeaderMenuOpenFastPath = useCallback(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute(HEADER_MENU_OPENING_ATTR, 'true')
    }

    if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
      clearHeaderMenuOpenFastPath()
      return
    }

    if (menuOpenFastPathFrameRef.current !== null) {
      window.cancelAnimationFrame(menuOpenFastPathFrameRef.current)
      menuOpenFastPathFrameRef.current = null
    }
    if (menuOpenFastPathCleanupFrameRef.current !== null) {
      window.cancelAnimationFrame(menuOpenFastPathCleanupFrameRef.current)
      menuOpenFastPathCleanupFrameRef.current = null
    }

    menuOpenFastPathFrameRef.current = window.requestAnimationFrame(() => {
      menuOpenFastPathFrameRef.current = null
      menuOpenFastPathCleanupFrameRef.current = window.requestAnimationFrame(() => {
        menuOpenFastPathCleanupFrameRef.current = null
        clearHeaderMenuOpenFastPath()
      })
    })
  }, [clearHeaderMenuOpenFastPath])

  const closeMoreMenu = useCallback(() => {
    setMoreMenuOpen(false)
    setMoreMenuPosition(null)
  }, [])

  const recalcMoreMenuPosition = useCallback(() => {
    const trigger = moreMenuButtonRef.current
    if (!trigger || typeof window === 'undefined') return

    const rect = trigger.getBoundingClientRect()
    const left = Math.max(
      HEADER_MORE_MENU_EDGE_PADDING_PX,
      Math.min(
        rect.right - HEADER_MORE_MENU_WIDTH_PX,
        window.innerWidth - HEADER_MORE_MENU_WIDTH_PX - HEADER_MORE_MENU_EDGE_PADDING_PX
      )
    )
    const availableBelow = Math.max(
      0,
      window.innerHeight - rect.bottom - HEADER_MORE_MENU_EDGE_PADDING_PX - HEADER_MORE_MENU_GAP_PX
    )
    const availableAbove = Math.max(
      0,
      rect.top - HEADER_MORE_MENU_EDGE_PADDING_PX - HEADER_MORE_MENU_GAP_PX
    )
    const openUpwards = availableAbove > availableBelow

    setMoreMenuPosition(
      openUpwards
        ? {
            left,
            bottom: Math.max(
              HEADER_MORE_MENU_EDGE_PADDING_PX,
              window.innerHeight - rect.top + HEADER_MORE_MENU_GAP_PX
            ),
            maxHeight: availableAbove,
          }
        : {
            left,
            top: rect.bottom + HEADER_MORE_MENU_GAP_PX,
            maxHeight: availableBelow,
          }
    )
  }, [])

  const openMoreMenu = useCallback(() => {
    startHeaderMenuOpenFastPath()
    recalcMoreMenuPosition()
    setMoreMenuOpen(true)
  }, [recalcMoreMenuPosition, startHeaderMenuOpenFastPath])

  const toggleMoreMenu = useCallback(() => {
    if (moreMenuOpen) {
      closeMoreMenu()
      return
    }

    openMoreMenu()
  }, [closeMoreMenu, moreMenuOpen, openMoreMenu])

  useEffect(() => {
    if (!moreMenuOpen) return
    const keepMenuOpenSelector = '[data-header-menu-keepopen="true"], .z-portal, .z-portal-backdrop'

    const handleDocumentMouseDown = (event: globalThis.MouseEvent) => {
      const target = event.target as Element | null
      if (!target) return

      // Keep the header menu open while interacting with portal-driven controls
      // such as AccentColorPicker / TexturePicker.
      if (target.closest(keepMenuOpenSelector)) {
        return
      }

      if (moreMenuRef.current && !moreMenuRef.current.contains(event.target as Node)) {
        closeMoreMenu()
      }
    }

    const handleEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') closeMoreMenu()
    }

    document.addEventListener('mousedown', handleDocumentMouseDown)
    document.addEventListener('keydown', handleEscape)

    return () => {
      document.removeEventListener('mousedown', handleDocumentMouseDown)
      document.removeEventListener('keydown', handleEscape)
    }
  }, [closeMoreMenu, moreMenuOpen])

  useEffect(() => {
    if (!moreMenuOpen) return

    recalcMoreMenuPosition()
    window.addEventListener('resize', recalcMoreMenuPosition)
    window.addEventListener('scroll', recalcMoreMenuPosition, true)

    return () => {
      window.removeEventListener('resize', recalcMoreMenuPosition)
      window.removeEventListener('scroll', recalcMoreMenuPosition, true)
    }
  }, [moreMenuOpen, recalcMoreMenuPosition])

  useEffect(() => {
    if (!moreMenuOpen || typeof document === 'undefined') return

    const body = document.body
    if (!body) return

    const closeWhenModalOpens = () => {
      if (body.getAttribute(modalBodyStateAttrs.open) === 'true') {
        closeMoreMenu()
      }
    }

    closeWhenModalOpens()

    const observer = new MutationObserver(closeWhenModalOpens)
    observer.observe(body, {
      attributes: true,
      attributeFilter: [modalBodyStateAttrs.open],
    })

    return () => {
      observer.disconnect()
    }
  }, [closeMoreMenu, moreMenuOpen])

  useEffect(() => {
    if (typeof window !== 'undefined' && appearanceControlsFrameRef.current !== null) {
      window.cancelAnimationFrame(appearanceControlsFrameRef.current)
      appearanceControlsFrameRef.current = null
    }

    if (!moreMenuOpen) {
      setAppearanceControlsReady(false)
      return
    }

    // Let the menu paint first, then mount the heavier appearance controls on the
    // following frame. This keeps the initial menu-open interaction path lighter.
    void preloadHeaderAppearanceControls()

    if (typeof window === 'undefined') {
      setAppearanceControlsReady(true)
      return
    }

    appearanceControlsFrameRef.current = window.requestAnimationFrame(() => {
      appearanceControlsFrameRef.current = null
      setAppearanceControlsReady(true)
    })

    return () => {
      if (appearanceControlsFrameRef.current !== null) {
        window.cancelAnimationFrame(appearanceControlsFrameRef.current)
        appearanceControlsFrameRef.current = null
      }
    }
  }, [moreMenuOpen])

  useEffect(() => {
    if (!moreMenuOpen) return

    const trackedWindowIds = getTrackedMiniChatWindowIds()
    if (trackedWindowIds.length !== miniChatWindowIds.length) {
      replaceMiniChatWindowIds(trackedWindowIds)
    }
    if (trackedWindowIds.length === 0 && miniChatWindowIds.length === 0) return

    let cancelled = false
    void requestMiniChatWindowPresenceSync()
      .then((liveWindowIds) => {
        if (cancelled) return
        replaceMiniChatWindowIds(liveWindowIds)
      })
      .catch((error) => {
        if (cancelled) return
        console.warn('[Header] Failed to reconcile mini chat windows:', error)
        replaceMiniChatWindowIds(trackedWindowIds)
      })

    return () => {
      cancelled = true
    }
  }, [miniChatWindowIds.length, moreMenuOpen, replaceMiniChatWindowIds])

  const miniChatWindowCount = miniChatWindowIds.length
  const shortcutHelpButtonLabel = t('app.header.shortcutHelp')
  const shortcutHelpTitle = useMemo(
    () => `${shortcutHelpButtonLabel} · ${formatShortcutLabels(STUDIO_SHORTCUTS.OPEN_SHORTCUT_HELP)}`,
    [shortcutHelpButtonLabel]
  )

  const panelLayoutSwitchTitle = t('app.header.switchView', {
    view: panelLayoutMode === 'tabs'
      ? t('app.header.viewSplit')
      : t('app.header.viewTab'),
  })
  const workspaceLayoutSwitchTitle = t('app.header.switchWorkspaceMode', {
    mode: workspaceLayoutMode === 'dock'
      ? t('app.header.workspaceModeCanvas')
      : t('app.header.workspaceModeDock'),
  })

  const propertiesAutoModeLabel = propertiesAutoFollowSelectionEnabled
    ? t('app.header.propertiesAutoModeOn')
    : t('app.header.propertiesAutoModeOff')

  const propertiesButtonTitle = `${t('app.header.properties')} · ${propertiesAutoModeLabel} · ${t('app.header.propertiesAutoModeHint')}`
  const iconCycleHint = t('app.header.iconCycleHint')
  const viewportButtonTitle = `${viewportPanelOpen ? t('app.header.hideMainViewport') : t('app.header.showMainViewport')} · ${iconCycleHint}`

  const ViewportIcon = useMemo(
    () => resolveSemanticIconComponent('header.viewport', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const PropertiesIcon = useMemo(
    () => resolveSemanticIconComponent('header.properties', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const DashboardIcon = useMemo(
    () => resolveSemanticIconComponent('header.dashboard', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const ProjectsIcon = useMemo(
    () => resolveSemanticIconComponent('header.projects', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const AIManagerIcon = useMemo(
    () => resolveSemanticIconComponent('header.ai_manager', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const TriggerIcon = useMemo(
    () => resolveSemanticIconComponent('header.trigger', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const DebugIcon = useMemo(
    () => resolveSemanticIconComponent('header.debug', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const ChatPanelIcon = useMemo(
    () => resolveSemanticIconComponent('header.chat_panel', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const ChatMiniIcon = useMemo(
    () => resolveSemanticIconComponent('header.chat_mini', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const MCPIcon = useMemo(
    () => resolveSemanticIconComponent('header.mcp', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const WorkspaceLayoutIcon = useMemo(
    () => resolveSemanticIconComponent('header.workspace_layout', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const PanelLayoutIcon = useMemo(
    () => resolveSemanticIconComponent('header.panel_layout', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const ConnectorsIcon = useMemo(
    () => resolveSemanticIconComponent('header.connectors', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const GalleryIcon = useMemo(
    () => resolveSemanticIconComponent('header.gallery', texture, iconOverrides),
    [iconOverrides, texture]
  )
  const UserIcon = useMemo(
    () => resolveSemanticIconComponent('header.user', texture, iconOverrides),
    [iconOverrides, texture]
  )

  const userProfileImage = useMemo(
    () => toRenderableProfileImageUrl(auth.user?.profile_image_url),
    [auth.user?.profile_image_url]
  )

  const userDisplayName = useMemo(() => {
    const fullName = String(auth.user?.full_name || '').trim()
    if (fullName) return fullName

    const username = String(auth.user?.username || '').trim()
    if (username) return username

    const email = String(auth.user?.email || '').trim()
    if (email.includes('@')) {
      const [local] = email.split('@')
      if (local.trim()) return local.trim()
    }
    if (email) return email

    return t('dashboard.identitySummary.anonymous')
  }, [auth.user?.email, auth.user?.full_name, auth.user?.username, t])

  const userDisplayTitle = useMemo(() => {
    const email = String(auth.user?.email || '').trim()
    return email ? `${userDisplayName} · ${email}` : userDisplayName
  }, [auth.user?.email, userDisplayName])

  const currentAISubscription = useMemo(() => {
    const aiInstanceId = String(currentAI?.ai_instance_id || '').trim()
    if (!aiInstanceId) {
      return { status: 'idle', notify: false, profileImageUrl: null }
    }

    const ordered = getOrderedChatSubscriptions(
      chatSubscriptionOrder,
      chatSubscriptions as Record<string, unknown>
    ).filter((subscription) => String(subscription.aiInstanceId || '').trim() === aiInstanceId)

    const selected = pickDominantSessionSubscription(ordered)
    if (!selected) {
      return { status: 'idle', notify: false, profileImageUrl: null }
    }

    return {
      status: selected.status,
      notify: selected.notify,
      profileImageUrl: selected.profileImageUrl,
    }
  }, [chatSubscriptionOrder, chatSubscriptions, currentAI?.ai_instance_id])

  const currentAIProfileImage = useMemo(
    () =>
      toRenderableProfileImageUrl(currentAI?.profile_image_url) ||
      toRenderableProfileImageUrl(currentAISubscription.profileImageUrl),
    [currentAI?.profile_image_url, currentAISubscription.profileImageUrl]
  )

  const currentAIStatusClass = useMemo(() => {
    switch (currentAISubscription.status) {
      case 'streaming':
        return 'status-dot-info animate-pulse'
      case 'hitl':
        return 'status-dot-warning'
      case 'completed':
        return 'status-dot-success'
      case 'error':
        return 'status-dot-error'
      case 'pending':
        return 'status-dot-warning'
      default:
        return 'status-dot-muted'
    }
  }, [currentAISubscription.status])

  const currentAIStatusLabel = useMemo(() => {
    switch (currentAISubscription.status) {
      case 'streaming':
        return t('activityBar.subscriptions.status.streaming')
      case 'hitl':
        return t('activityBar.subscriptions.status.hitl')
      case 'completed':
        return t('activityBar.subscriptions.status.completed')
      case 'error':
        return t('activityBar.subscriptions.status.error')
      case 'pending':
        return t('activityBar.subscriptions.status.pending')
      default:
        return t('activityBar.subscriptions.status.idle')
    }
  }, [currentAISubscription.status, t])

  const handleOpenManager = useCallback(() => {
    if (!currentAI) return
    openChatFull()
  }, [currentAI, openChatFull])

  const handleWarmMoreMenu = useCallback(() => {
    scheduleHeaderAppearanceControlsPreload()
    scheduleConnectorsModalPreload()
  }, [])

  const handleWarmConnectorsModal = useCallback(() => {
    void preloadConnectorsModal()
  }, [])

  const handleWarmUserSettings = useCallback(() => {
    scheduleUserSettingsModalPreload()
  }, [])

  const handleWarmShortcutHelp = useCallback(() => {
    scheduleShortcutHelpOverlayPreload()
  }, [])

  const handleWarmChatFull = useCallback(() => {
    scheduleChatFullSurfacePreload()
  }, [])

  const handleMiniChatClick = useCallback(async (event: ReactMouseEvent<HTMLButtonElement>) => {
    if (event.shiftKey) {
      closeAllMiniChatWindows()
      return
    }

    const result = await openMiniChatWindow()
    if (!result.opened && result.error) {
      console.warn('[Header] Failed to open mini chat window:', result.error)
    }
  }, [closeAllMiniChatWindows, openMiniChatWindow])

  const handleViewportButtonClick = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    if (event.altKey) {
      cycleIconOverride('header.viewport')
      return
    }
    toggleViewportPanel()
  }, [cycleIconOverride, toggleViewportPanel])

  const handlePropertiesButtonClick = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    if (event.shiftKey) {
      togglePropertiesAutoFollowSelection()
      return
    }
    if (event.altKey) {
      cycleIconOverride('header.properties')
      return
    }
    togglePropertiesPanel()
  }, [cycleIconOverride, togglePropertiesAutoFollowSelection, togglePropertiesPanel])

  useEffect(() => {
    return () => {
      clearHeaderMenuOpenFastPath()
    }
  }, [clearHeaderMenuOpenFastPath])

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.OPEN_SHORTCUT_HELP,
    onTrigger: () => openShortcutHelp(),
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: true,
    capture: true,
  })

  return (
    <header className={clsx('app-bar', moreMenuOpen && 'app-bar--menu-open')}>
      <div className="flex items-center gap-2">
        <button
          onClick={toggleSidebar}
          className={sidebarOpen ? 'btn-icon-active' : 'btn-icon'}
          title={sidebarOpen ? t('app.header.hideSidebar') : t('app.header.showSidebar')}
        >
          {sidebarOpen ? <PanelLeftClose size={18} /> : <Menu size={18} />}
        </button>

        <a href="/" className="brand-chip no-underline" aria-label="KAIT Studio home">
          <span className="brand-mark-shell" aria-hidden="true">
            <KaitMark className="brand-mark-glyph" decorative />
          </span>
          <span>KAIT</span>
          <span className="brand-subtitle">Studio</span>
        </a>

        <button
          type="button"
          className="toggle-btn toggle-btn--icon"
          onClick={() => openWorkspaceInNewTab('dashboard')}
          aria-label={t('app.header.openDashboardTab')}
          data-tooltip={t('app.header.dashboard')}
        >
          <DashboardIcon size={16} />
        </button>

        <button
          type="button"
          className="toggle-btn toggle-btn--icon"
          onClick={() => openWorkspaceInNewTab('projects')}
          aria-label={t('app.header.openProjectsTab')}
          data-tooltip={t('app.header.projects')}
        >
          <ProjectsIcon size={16} />
        </button>
        {currentAI && (
          <div
            className="hidden md:flex items-center ml-1"
            title={`${currentAI.name} · ${currentAIStatusLabel}`}
            aria-label={`${currentAI.name} · ${currentAIStatusLabel}`}
          >
            <div className="relative w-8 h-8 shrink-0 overflow-visible">
              <div className="w-full h-full rounded-full overflow-hidden border bg-ide-bg flex items-center justify-center">
                <AIIdentityAvatar
                  ai={currentAI}
                  profileImageUrl={currentAIProfileImage}
                  alt={currentAI.name}
                  decorative
                  size={32}
                  state={currentAISubscription.status === 'streaming' ? 'streaming' : 'idle'}
                />
              </div>
              <span className={`absolute bottom-0 right-0 z-10 w-2.5 h-2.5 rounded-full border border-ide-bg/70 ${currentAIStatusClass}`} />
              {currentAISubscription.notify && (
                <span className="header-accent-indicator absolute top-0 left-0 z-10 w-2 h-2 rounded-full animate-pulse border" />
              )}
            </div>
          </div>
        )}
      </div>

      <div className="flex-1" />

      <div className="flex items-center gap-1.5">
        <div className="header-action-group">
          {currentAI && (
            <button
              onClick={handleOpenManager}
              onPointerEnter={handleWarmChatFull}
              onFocus={handleWarmChatFull}
              className="btn-icon"
              title={t('app.header.openAiChatManager')}
              aria-label={t('app.header.openAiChatManager')}
            >
              <AIManagerIcon size={18} />
            </button>
          )}

          <button
            onClick={handleViewportButtonClick}
            className={viewportPanelOpen ? 'btn-icon-active' : 'btn-icon'}
            title={viewportButtonTitle}
            aria-label={viewportPanelOpen ? t('app.header.hideMainViewport') : t('app.header.showMainViewport')}
          >
            <ViewportIcon size={18} />
          </button>

          <button
            onClick={toggleChatPanel}
            className={chatPanelOpen ? 'btn-icon-active' : 'btn-icon'}
            title={t('app.header.chatPanel')}
          >
            <ChatPanelIcon size={18} />
          </button>

          <button
            onClick={handlePropertiesButtonClick}
            className={propertiesPanelOpen ? 'btn-icon-active' : 'btn-icon'}
            title={`${propertiesButtonTitle} · ${iconCycleHint}`}
            aria-label={`${propertiesButtonTitle} · ${iconCycleHint}`}
          >
            <span className="relative inline-flex">
              <PropertiesIcon size={18} />
              {propertiesAutoFollowSelectionEnabled && (
                <span className="header-accent-indicator absolute -top-0.5 -right-0.5 w-1.5 h-1.5 rounded-full border" />
              )}
            </span>
          </button>
        </div>

        <button
          type="button"
          onClick={openShortcutHelp}
          onPointerEnter={handleWarmShortcutHelp}
          onFocus={handleWarmShortcutHelp}
          className="btn-icon"
          title={shortcutHelpTitle}
          aria-label={shortcutHelpButtonLabel}
        >
          <Keyboard size={18} />
        </button>

        <div className="relative" ref={moreMenuRef}>
          <button
            ref={moreMenuButtonRef}
            onClick={toggleMoreMenu}
            onPointerEnter={handleWarmMoreMenu}
            onFocus={handleWarmMoreMenu}
            className={moreMenuOpen ? 'btn-icon-active' : 'btn-icon'}
            title={t('app.header.moreActions')}
            aria-label={t('app.header.moreActions')}
            aria-expanded={moreMenuOpen}
            aria-haspopup="menu"
          >
            <MoreHorizontal size={18} />
          </button>
        </div>

        {moreMenuOpen && moreMenuPosition && typeof document !== 'undefined' ? createPortal(
          <div
            className="header-more-menu z-portal"
            role="menu"
            aria-label={t('app.header.moreActions')}
            data-header-menu-keepopen="true"
            onMouseDown={(event) => event.stopPropagation()}
            style={{
              left: `${moreMenuPosition.left}px`,
              top: moreMenuPosition.top != null ? `${moreMenuPosition.top}px` : undefined,
              bottom: moreMenuPosition.bottom != null ? `${moreMenuPosition.bottom}px` : undefined,
              maxHeight: `${moreMenuPosition.maxHeight}px`,
            }}
          >
              <div className="header-more-group">
                <p className="header-more-title">{t('app.header.morePanels')}</p>
                <button
                  type="button"
                  className={triggerPanelOpen ? 'header-more-item header-more-item-active' : 'header-more-item'}
                  onClick={() => {
                    toggleTriggerPanel()
                    closeMoreMenu()
                  }}
                >
                  <TriggerIcon size={15} />
                  <span>{t('app.header.triggers')}</span>
                </button>
                <button
                  type="button"
                  className={debugPanelOpen ? 'header-more-item header-more-item-active' : 'header-more-item'}
                  onClick={() => {
                    toggleDebugPanel()
                    closeMoreMenu()
                  }}
                >
                  <DebugIcon size={15} />
                  <span>{t('app.header.debugTrace')}</span>
                </button>
                <button
                  type="button"
                  className={mcpPanelOpen ? 'header-more-item header-more-item-active' : 'header-more-item'}
                  onClick={() => {
                    toggleMCPPanel()
                    closeMoreMenu()
                  }}
                >
                  <MCPIcon size={15} />
                  <span>{t('app.header.mcpServers')}</span>
                </button>
                <button
                  type="button"
                  className={miniChatWindowCount > 0 ? 'header-more-item header-more-item-active' : 'header-more-item'}
                  onClick={(event) => {
                    void handleMiniChatClick(event)
                    closeMoreMenu()
                  }}
                >
                  <ChatMiniIcon size={15} />
                  <span>{t('app.header.chatMini')}</span>
                  {miniChatWindowCount > 0 && <span className="header-more-count">{miniChatWindowCount}</span>}
                </button>
              </div>

              <div className="header-more-separator" />

              <div className="header-more-group">
                <p className="header-more-title">{t('app.header.moreTools')}</p>
                <button
                  type="button"
                  className={workspaceLayoutMode === 'canvas' ? 'header-more-item header-more-item-active' : 'header-more-item'}
                  onClick={() => {
                    toggleWorkspaceLayoutMode()
                    closeMoreMenu()
                  }}
                >
                  <WorkspaceLayoutIcon size={15} />
                  <span>{workspaceLayoutSwitchTitle}</span>
                </button>
                <button
                  type="button"
                  className="header-more-item"
                  onClick={() => {
                    togglePanelLayoutMode()
                    closeMoreMenu()
                  }}
                >
                  {panelLayoutMode === 'tabs' ? (
                    <PanelLayoutIcon size={15} className="rotate-90" />
                  ) : (
                    <PanelLayoutIcon size={15} />
                  )}
                  <span>{panelLayoutSwitchTitle}</span>
                </button>
                <button
                  type="button"
                  className="header-more-item"
                  onPointerEnter={handleWarmConnectorsModal}
                  onPointerDown={handleWarmConnectorsModal}
                  onFocus={handleWarmConnectorsModal}
                  onClick={() => {
                    void preloadConnectorsModal()
                    openConnectorsModal()
                    closeMoreMenu()
                  }}
                >
                  <ConnectorsIcon size={15} />
                  <span>{t('app.header.connectors')}</span>
                </button>
                <button
                  type="button"
                  className="header-more-item"
                  onClick={() => {
                    openGallery()
                    closeMoreMenu()
                  }}
                >
                  <GalleryIcon size={15} />
                  <span>{t('app.header.mediaGallery')}</span>
                </button>
              </div>

              <div className="header-more-separator" />

              <div className="header-more-group">
                <p className="header-more-title">{t('app.header.moreAppearance')}</p>
                {appearanceControlsReady ? (
                  <Suspense fallback={HEADER_PICKER_FALLBACK}>
                    <div className="header-more-pickers">
                      <LazyTexturePicker className="min-w-0 flex-1" />
                      <LazyAccentColorPicker className="shrink-0" surfaceVariant="solid" />
                    </div>
                    <div className="px-0.5 py-0.5">
                      <LazyColorStyleSlotTray
                        currentTheme={theme}
                        layout="stacked"
                        compact
                        slots={[
                          {
                            theme: 'dark',
                            label: t('userSettings.appearance.colorStyle.darkPalette'),
                            activeStyle: colorStyleSlots.dark,
                            options: darkColorStyleOptions,
                            onSelect: (style) => setColorStyleForTheme('dark', style),
                          },
                          {
                            theme: 'light',
                            label: t('userSettings.appearance.colorStyle.whitePalette'),
                            activeStyle: colorStyleSlots.light,
                            options: lightColorStyleOptions,
                            onSelect: (style) => setColorStyleForTheme('light', style),
                          },
                        ]}
                      />
                    </div>
                  </Suspense>
                ) : (
                  <div className="px-1 py-0.5">
                    {HEADER_PICKER_FALLBACK}
                  </div>
                )}
                <button
                  type="button"
                  className="header-more-item"
                  onClick={() => {
                    toggleTheme()
                    closeMoreMenu()
                  }}
                >
                  {theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
                  <span>{theme === 'dark' ? t('app.header.switchToLightMode') : t('app.header.switchToDarkMode')}</span>
                </button>
              </div>
            </div>,
            document.body,
          ) : null}

        <div className="divider-vertical" />

        {auth.isAuthenticated ? (
          <div className="flex items-center gap-1">
            <button
              onClick={() => openUserSettings()}
              onPointerEnter={handleWarmUserSettings}
              onFocus={handleWarmUserSettings}
              className="user-avatar-chip hidden md:flex items-center gap-2 pl-1 pr-2 py-1 rounded-full max-w-[220px]"
              title={userDisplayTitle}
            >
              <span className="w-7 h-7 rounded-full overflow-hidden border border-ide-border/60 flex items-center justify-center shrink-0">
                {userProfileImage ? (
                  <img
                    src={userProfileImage}
                    alt={userDisplayName}
                    className="w-full h-full object-cover"
                  />
                ) : (
                  <UserIcon size={13} className="text-ide-muted" />
                )}
              </span>
              <span className="text-sm font-medium truncate whitespace-nowrap">{userDisplayName}</span>
              <ChevronDown size={14} className="text-ide-muted" />
            </button>
            <button
              onClick={() => logout()}
              className="btn-icon btn-icon-danger"
              title={t('app.header.logout')}
            >
              <LogOut size={18} />
            </button>
          </div>
        ) : (
          <a href="/login" className="btn-primary">
            {t('app.header.login')}
          </a>
        )}
      </div>
    </header>
  )
}

export default memo(Header)
