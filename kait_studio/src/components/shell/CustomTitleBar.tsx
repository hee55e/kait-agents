import { useState, useEffect, useMemo, useRef, useCallback, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  GalleryHorizontal,
  Keyboard,
  LayoutDashboard,
  Menu,
  MessageSquare,
  Minus,
  MonitorCog,
  PanelLeft,
  PanelsTopLeft,
  PlugZap,
  Settings,
  SlidersHorizontal,
  Square,
  X,
} from 'lucide-react'
import { shallow } from 'zustand/shallow'
import { hasKaitDesktopBridge, isElectronRuntime } from '../../utils/platform'
import useStore from '../../stores/useStore'
import type { UserSettingsInitialTab } from '../../stores/uiStore'
import { useTranslation } from '../../locales'
import { openWorkspaceInNewTab, parseWorkspaceMode, type WorkspaceMode } from '../../utils/workspaceMode'

interface CustomTitleBarProps {
  mini?: boolean
  onMenuClick?: () => void
  compactStudioControls?: boolean
  onRevealHeader?: () => void
}

type TitleBarSurface = WorkspaceMode | 'chat-full'

interface TitleBarMenuItem {
  key: string
  label: string
  checked?: boolean
  disabled?: boolean
  onSelect: () => void | Promise<void>
}

interface TitleBarMenuSection {
  key: string
  label: string
  items: TitleBarMenuItem[]
}

interface TitleBarMenuPosition {
  left: number
  top: number
  maxHeight: number
}

const TITLEBAR_MENU_ROOT_WIDTH_PX = 192
const TITLEBAR_MENU_SUBMENU_WIDTH_PX = 236
const TITLEBAR_MENU_LAYER_GAP_PX = 4
const TITLEBAR_MENU_EDGE_PADDING_PX = 8
const TITLEBAR_MENU_VERTICAL_GAP_PX = 4

const CHAT_ROUTE_QUERY_KEYS = ['mode', 'chat_tab_id', 'chat_opener_id', 'ai', 'session'] as const

const warmTitleBarGallery = () => {
  void import('../gallery/GalleryModal').catch(() => undefined)
}

const warmTitleBarConnectors = () => {
  void import('../connectors/ConnectorsModal').catch(() => undefined)
}

export function resolveTitleBarSurface(search?: string | null): TitleBarSurface {
  try {
    const params = new URLSearchParams(search || '')
    if (params.get('mode') === 'chat-full') {
      return 'chat-full'
    }
  } catch {
    return 'studio'
  }
  return parseWorkspaceMode(search)
}

export function buildWorkspaceNavigationUrl(target: WorkspaceMode, href: string): string | null {
  try {
    const url = new URL(href)
    CHAT_ROUTE_QUERY_KEYS.forEach((key) => {
      url.searchParams.delete(key)
    })
    url.searchParams.set('workspace', target)
    return url.toString()
  } catch {
    return null
  }
}

function TitleBarMenuItems({
  items,
  onSelect,
}: {
  items: TitleBarMenuItem[]
  onSelect: (item: TitleBarMenuItem) => void
}) {
  return (
    <div className="titlebar-menu-section-items">
      {items.map((item) => {
        const role = item.checked !== undefined ? 'menuitemcheckbox' : 'menuitem'
        return (
          <button
            key={item.key}
            type="button"
            role={role}
            aria-checked={item.checked}
            disabled={item.disabled}
            className="titlebar-menu-item"
            onClick={() => onSelect(item)}
          >
            <span className="truncate">{item.label}</span>
            {item.checked !== undefined && (
              <span className="titlebar-menu-item-check" aria-hidden="true">
                {item.checked ? <Check size={14} /> : null}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}

/**
 * CustomTitleBar - Electron Frameless Window용 커스텀 타이틀바
 *
 * Claude Desktop 스타일의 네이티브 앱 느낌 타이틀바
 * - 좌측: 햄버거 메뉴 + 앱 아이콘 + 타이틀
 * - 드래그 영역으로 창 이동 가능
 * - 우측: 최소화/최대화/Close 버튼
 * - Electron 환경에서만 렌더링
 */
export function CustomTitleBar({
  mini = false,
  onMenuClick,
  compactStudioControls = false,
  onRevealHeader,
}: CustomTitleBarProps) {
  const [isMaximized, setIsMaximized] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [menuPosition, setMenuPosition] = useState<TitleBarMenuPosition | null>(null)
  const [activeSectionKey, setActiveSectionKey] = useState<string | null>(null)
  const runtimeElectron = isElectronRuntime()
  const hasBridge = hasKaitDesktopBridge()
  const menuButtonRef = useRef<HTMLButtonElement | null>(null)
  const menuLayerRef = useRef<HTMLDivElement | null>(null)
  const rootMenuRef = useRef<HTMLDivElement | null>(null)
  const submenuRef = useRef<HTMLDivElement | null>(null)
  const { t } = useTranslation()
  const {
    auth,
    sidebarOpen,
    viewportPanelOpen,
    propertiesPanelOpen,
    chatPanelOpen,
    mcpPanelOpen,
    workspaceLayoutMode,
    panelLayoutMode,
    miniChatWindowIds,
    toggleSidebar,
    toggleViewportPanel,
    togglePropertiesPanel,
    toggleChatPanel,
    toggleMCPPanel,
    toggleWorkspaceLayoutMode,
    togglePanelLayoutMode,
    openMiniChatWindow,
    closeAllMiniChatWindows,
    openConnectorsModal,
    openGallery,
    openUserSettings,
    openShortcutHelp,
  } = useStore((state) => ({
    auth: state.auth,
    sidebarOpen: state.sidebarOpen,
    viewportPanelOpen: state.viewportPanelOpen,
    propertiesPanelOpen: state.propertiesPanelOpen,
    chatPanelOpen: state.chatPanelOpen,
    mcpPanelOpen: state.mcpPanelOpen,
    workspaceLayoutMode: (state as any).workspaceLayoutMode as 'dock' | 'canvas',
    panelLayoutMode: state.panelLayoutMode,
    miniChatWindowIds: state.miniChatWindowIds,
    toggleSidebar: state.toggleSidebar,
    toggleViewportPanel: state.toggleViewportPanel,
    togglePropertiesPanel: state.togglePropertiesPanel,
    toggleChatPanel: state.toggleChatPanel,
    toggleMCPPanel: state.toggleMCPPanel,
    toggleWorkspaceLayoutMode: (state as any).toggleWorkspaceLayoutMode as () => void,
    togglePanelLayoutMode: state.togglePanelLayoutMode,
    openMiniChatWindow: state.openMiniChatWindow,
    closeAllMiniChatWindows: state.closeAllMiniChatWindows,
    openConnectorsModal: state.openConnectorsModal,
    openGallery: state.openGallery,
    openUserSettings: state.openUserSettings,
    openShortcutHelp: state.openShortcutHelp,
  }), shallow) as {
    auth: { isAuthenticated?: boolean } | null
    sidebarOpen: boolean
    viewportPanelOpen: boolean
    propertiesPanelOpen: boolean
    chatPanelOpen: boolean
    mcpPanelOpen: boolean
    workspaceLayoutMode: 'dock' | 'canvas'
    panelLayoutMode: 'tabs' | 'split'
    miniChatWindowIds: string[]
    toggleSidebar: () => void
    toggleViewportPanel: () => void
    togglePropertiesPanel: () => void
    toggleChatPanel: () => void
    toggleMCPPanel: () => void
    toggleWorkspaceLayoutMode: () => void
    togglePanelLayoutMode: () => void
    openMiniChatWindow: () => Promise<unknown>
    closeAllMiniChatWindows: () => void
    openConnectorsModal: () => void
    openGallery: () => void
    openUserSettings: (options?: { initialTab?: UserSettingsInitialTab | null }) => void
    openShortcutHelp: () => void
  }

  const currentSurface: TitleBarSurface = typeof window === 'undefined'
    ? 'studio'
    : resolveTitleBarSurface(window.location.search)
  const supportsStudioPanels = currentSurface === 'studio'
  const supportsStudioModals = currentSurface === 'studio' && auth?.isAuthenticated === true
  const showCompactStudioControls = compactStudioControls && supportsStudioPanels

  useEffect(() => {
    if (!hasBridge) return

    // 초기 최대화 상태 Confirm
    const checkMaximized = async () => {
      try {
        const maximized = await window.kaitDesktop?.windowControls?.isMaximized?.()
        setIsMaximized(maximized ?? false)
      } catch (e) {
        console.error('Failed to check maximized state:', e)
      }
    }
    checkMaximized()

    // 창 크기 변경 시 상태 업데이트
    const handleResize = () => checkMaximized()
    window.addEventListener('resize', handleResize)
    return () => window.removeEventListener('resize', handleResize)
  }, [hasBridge])

  const closeMenu = useCallback(() => {
    setMenuOpen(false)
    setActiveSectionKey(null)
    setMenuPosition(null)
  }, [])

  const recalcMenuPosition = useCallback(() => {
    const trigger = menuButtonRef.current
    if (!trigger || typeof window === 'undefined') return

    const rect = trigger.getBoundingClientRect()
    const layerWidth = TITLEBAR_MENU_ROOT_WIDTH_PX + (activeSectionKey ? TITLEBAR_MENU_SUBMENU_WIDTH_PX + TITLEBAR_MENU_LAYER_GAP_PX : 0)
    const left = Math.max(
      TITLEBAR_MENU_EDGE_PADDING_PX,
      Math.min(rect.left, window.innerWidth - layerWidth - TITLEBAR_MENU_EDGE_PADDING_PX)
    )
    const top = Math.max(TITLEBAR_MENU_EDGE_PADDING_PX, rect.bottom + TITLEBAR_MENU_VERTICAL_GAP_PX)
    const maxHeight = Math.max(120, window.innerHeight - top - TITLEBAR_MENU_EDGE_PADDING_PX)

    setMenuPosition({ left, top, maxHeight })
  }, [activeSectionKey])

  useEffect(() => {
    if (!menuOpen) return

    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (menuLayerRef.current?.contains(target)) return
      if (menuButtonRef.current?.contains(target)) return
      closeMenu()
    }

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      closeMenu()
      menuButtonRef.current?.focus()
    }

    document.addEventListener('mousedown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)

    const focusHandle = window.requestAnimationFrame(() => {
      const firstItem = rootMenuRef.current?.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)')
      firstItem?.focus()
    })

    return () => {
      document.removeEventListener('mousedown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
      window.cancelAnimationFrame(focusHandle)
    }
  }, [closeMenu, menuOpen])

  useEffect(() => {
    if (!menuOpen) {
      setActiveSectionKey(null)
      setMenuPosition(null)
      return
    }

    recalcMenuPosition()
    window.addEventListener('resize', recalcMenuPosition)
    window.addEventListener('scroll', recalcMenuPosition, true)

    return () => {
      window.removeEventListener('resize', recalcMenuPosition)
      window.removeEventListener('scroll', recalcMenuPosition, true)
    }
  }, [menuOpen, recalcMenuPosition])

  const handleMinimize = () => {
    if (hasBridge) {
      window.kaitDesktop?.windowControls?.minimize?.()
    }
  }

  const handleMaximize = async () => {
    if (!hasBridge) return
    window.kaitDesktop?.windowControls?.maximize?.()
    // 상태 업데이트
    setTimeout(async () => {
      try {
        const maximized = await window.kaitDesktop?.windowControls?.isMaximized?.()
        setIsMaximized(maximized ?? false)
      } catch {
        // ignore
      }
    }, 100)
  }

  const handleClose = () => {
    if (hasBridge) {
      window.kaitDesktop?.windowControls?.close?.()
      return
    }
    window.close()
  }

  const handleOpenDisplaySettings = useCallback(() => {
    openUserSettings({ initialTab: 'display' })
  }, [openUserSettings])

  const navigateWorkspace = useCallback((target: WorkspaceMode) => {
    if (typeof window === 'undefined') return
    const nextUrl = buildWorkspaceNavigationUrl(target, window.location.href)
    if (!nextUrl) return
    window.location.assign(nextUrl)
  }, [])

  const toggleMenu = useCallback(() => {
    if (onMenuClick) {
      onMenuClick()
      return
    }

    if (menuOpen) {
      closeMenu()
      return
    }

    recalcMenuPosition()
    setMenuOpen(true)
  }, [closeMenu, menuOpen, onMenuClick, recalcMenuPosition])

  const handleMenuSelect = useCallback((item: TitleBarMenuItem) => {
    closeMenu()
    Promise.resolve()
      .then(() => item.onSelect())
      .catch((error) => {
        console.error('[CustomTitleBar] Menu action failed:', error)
      })
  }, [closeMenu])

  const getFocusableMenuItems = useCallback((container: HTMLElement | null) => {
    if (!container) return []
    return Array.from(container.querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled)'))
  }, [])

  const focusSectionTrigger = useCallback((sectionKey: string | null) => {
    if (!sectionKey || !rootMenuRef.current) return
    const trigger = Array.from(
      rootMenuRef.current.querySelectorAll<HTMLElement>('[data-menu-section-key]')
    ).find((item) => item.dataset.menuSectionKey === sectionKey)
    trigger?.focus()
  }, [])

  const openMenuSection = useCallback((sectionKey: string, focusSubmenu = false) => {
    setActiveSectionKey(sectionKey)
    if (!focusSubmenu) return
    window.requestAnimationFrame(() => {
      const items = getFocusableMenuItems(submenuRef.current)
      items[0]?.focus()
    })
  }, [getFocusableMenuItems])

  const handleRootMenuKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!rootMenuRef.current) return
    const items = Array.from(
      rootMenuRef.current.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)')
    )
    if (items.length === 0) return

    const activeIndex = items.findIndex((item) => item === document.activeElement)
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      const nextIndex = activeIndex >= 0 ? (activeIndex + 1) % items.length : 0
      items[nextIndex]?.focus()
      return
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      const nextIndex = activeIndex >= 0 ? (activeIndex - 1 + items.length) % items.length : items.length - 1
      items[nextIndex]?.focus()
      return
    }
    if (event.key === 'Home') {
      event.preventDefault()
      items[0]?.focus()
      return
    }
    if (event.key === 'End') {
      event.preventDefault()
      items[items.length - 1]?.focus()
      return
    }
    if (event.key === 'ArrowRight' || event.key === 'Enter' || event.key === ' ') {
      const activeItem = activeIndex >= 0 ? items[activeIndex] : items[0]
      const sectionKey = activeItem?.dataset.menuSectionKey
      if (!sectionKey) return
      event.preventDefault()
      openMenuSection(sectionKey, true)
    }
  }, [openMenuSection])

  const handleSubmenuKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
    const items = getFocusableMenuItems(submenuRef.current)
    if (items.length === 0) return

    const activeIndex = items.findIndex((item) => item === document.activeElement)
    if (event.key === 'ArrowDown') {
      event.preventDefault()
      const nextIndex = activeIndex >= 0 ? (activeIndex + 1) % items.length : 0
      items[nextIndex]?.focus()
      return
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault()
      const nextIndex = activeIndex >= 0 ? (activeIndex - 1 + items.length) % items.length : items.length - 1
      items[nextIndex]?.focus()
      return
    }
    if (event.key === 'Home') {
      event.preventDefault()
      items[0]?.focus()
      return
    }
    if (event.key === 'End') {
      event.preventDefault()
      items[items.length - 1]?.focus()
      return
    }
    if (event.key === 'ArrowLeft') {
      event.preventDefault()
      const sectionKey = activeSectionKey
      setActiveSectionKey(null)
      window.requestAnimationFrame(() => {
        focusSectionTrigger(sectionKey)
      })
    }
  }, [activeSectionKey, focusSectionTrigger, getFocusableMenuItems])

  const menuSections = useMemo<TitleBarMenuSection[]>(() => {
    const sections: TitleBarMenuSection[] = [
      {
        key: 'workspace',
        label: t('app.titlebarMenu.workspace'),
        items: [
          {
            key: 'go-workhub',
            label: t('app.titlebarMenu.goWorkHub'),
            disabled: currentSurface === 'workhub',
            onSelect: () => navigateWorkspace('workhub'),
          },
          {
            key: 'go-studio',
            label: t('app.titlebarMenu.goStudio'),
            disabled: currentSurface === 'studio',
            onSelect: () => navigateWorkspace('studio'),
          },
          {
            key: 'go-dashboard',
            label: t('app.titlebarMenu.goDashboard'),
            disabled: currentSurface === 'dashboard',
            onSelect: () => navigateWorkspace('dashboard'),
          },
        ],
      },
    ]

    if (supportsStudioPanels) {
      sections.push({
        key: 'view',
        label: t('app.titlebarMenu.view'),
        items: [
          {
            key: 'sidebar',
            label: sidebarOpen ? t('app.header.hideSidebar') : t('app.header.showSidebar'),
            checked: sidebarOpen,
            onSelect: toggleSidebar,
          },
          {
            key: 'viewport',
            label: viewportPanelOpen ? t('app.header.hideMainViewport') : t('app.header.showMainViewport'),
            checked: viewportPanelOpen,
            onSelect: toggleViewportPanel,
          },
          {
            key: 'properties',
            label: t('app.header.properties'),
            checked: propertiesPanelOpen,
            onSelect: togglePropertiesPanel,
          },
          {
            key: 'chat-panel',
            label: t('app.header.chatPanel'),
            checked: chatPanelOpen,
            onSelect: toggleChatPanel,
          },
          {
            key: 'mcp',
            label: t('app.header.mcpServers'),
            checked: mcpPanelOpen,
            onSelect: toggleMCPPanel,
          },
          {
            key: 'workspace-layout',
            label: t('app.header.switchWorkspaceMode', {
              mode: workspaceLayoutMode === 'dock'
                ? t('app.header.workspaceModeCanvas')
                : t('app.header.workspaceModeDock'),
            }),
            onSelect: toggleWorkspaceLayoutMode,
          },
          {
            key: 'panel-layout',
            label: t('app.header.switchView', {
              view: panelLayoutMode === 'tabs'
                ? t('app.header.viewSplit')
                : t('app.header.viewTab'),
            }),
            onSelect: togglePanelLayoutMode,
          },
        ],
      })
    }

    if (supportsStudioModals) {
      sections.push({
        key: 'tools',
        label: t('app.titlebarMenu.tools'),
        items: [
          {
            key: 'connectors',
            label: t('app.header.connectors'),
            onSelect: openConnectorsModal,
          },
          {
            key: 'gallery',
            label: t('app.header.mediaGallery'),
            onSelect: openGallery,
          },
          {
            key: 'settings',
            label: t('app.header.userSettings'),
            onSelect: openUserSettings,
          },
        ],
      })
    }

    sections.push({
      key: 'window',
      label: t('app.titlebarMenu.window'),
      items: [
        {
          key: 'mini-chat',
          label: t('app.titlebarMenu.newMiniChat'),
          onSelect: async () => {
            await openMiniChatWindow()
          },
        },
        {
          key: 'close-mini-chats',
          label: t('app.titlebarMenu.closeMiniChats'),
          disabled: miniChatWindowIds.length === 0,
          onSelect: closeAllMiniChatWindows,
        },
        {
          key: 'devtools',
          label: t('app.titlebarMenu.toggleDevTools'),
          disabled: !hasBridge,
          onSelect: async () => {
            await window.kaitDesktop?.windowControls?.toggleDevTools?.()
          },
        },
        {
          key: 'minimize',
          label: t('app.titlebarMenu.minimize'),
          disabled: !hasBridge,
          onSelect: handleMinimize,
        },
        {
          key: 'maximize',
          label: isMaximized ? t('app.titlebarMenu.restore') : t('app.titlebarMenu.maximize'),
          disabled: !hasBridge,
          onSelect: handleMaximize,
        },
        {
          key: 'close',
          label: t('app.titlebarMenu.closeWindow'),
          onSelect: handleClose,
        },
      ],
    })

    return sections
  }, [
    chatPanelOpen,
    closeAllMiniChatWindows,
    currentSurface,
    handleClose,
    handleMaximize,
    handleMinimize,
    hasBridge,
    isMaximized,
    mcpPanelOpen,
    miniChatWindowIds.length,
    navigateWorkspace,
    openConnectorsModal,
    openGallery,
    openMiniChatWindow,
    openUserSettings,
    panelLayoutMode,
    propertiesPanelOpen,
    sidebarOpen,
    supportsStudioModals,
    supportsStudioPanels,
    t,
    toggleChatPanel,
    toggleMCPPanel,
    togglePanelLayoutMode,
    togglePropertiesPanel,
    toggleSidebar,
    toggleViewportPanel,
    toggleWorkspaceLayoutMode,
    viewportPanelOpen,
    workspaceLayoutMode,
  ])

  const activeMenuSection = useMemo(
    () => menuSections.find((section) => section.key === activeSectionKey) ?? null,
    [activeSectionKey, menuSections]
  )

  // Electron 환경이 아니면 렌더링하지 않음
  if (!runtimeElectron) {
    return null
  }

  // Mini 모드용 심플 타이틀바
  if (mini) {
    return (
      <div className="titlebar titlebar-mini">
        {/* 좌측: 아이콘 + 타이틀 */}
        <div className="titlebar-left">
          <img
            src="/kait-logo.svg"
            alt="KAIT"
            className="titlebar-app-icon"
            width={14}
            height={14}
          />
        </div>
        <div className="titlebar-drag flex-1 flex items-center gap-2 px-2">
          <span className="text-xs font-medium text-foreground/70">KAIT</span>
        </div>
        <div className="titlebar-controls">
          <button
            onClick={handleClose}
            className="titlebar-btn titlebar-btn-close"
            title={t('common.close')}
          >
            <X size={14} />
          </button>
        </div>
      </div>
    )
  }

  // 메인 윈도우용 타이틀바
  return (
    <div className="titlebar">
      {/* 좌측: 햄버거 메뉴 + 앱 아이콘 */}
      <div className="titlebar-left">
        <button
          ref={menuButtonRef}
          onClick={toggleMenu}
          className="titlebar-menu-btn"
          title={t('app.titlebarMenu.menu')}
          aria-label={t('app.titlebarMenu.menu')}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
        >
          <Menu size={16} />
        </button>
        {menuOpen && menuPosition && !onMenuClick && typeof document !== 'undefined'
          ? createPortal(
              <div
                ref={menuLayerRef}
                className="titlebar-menu-layer z-portal"
                style={{
                  left: `${menuPosition.left}px`,
                  top: `${menuPosition.top}px`,
                  ['--titlebar-menu-max-height' as string]: `${menuPosition.maxHeight}px`,
                }}
              >
                <div
                  ref={rootMenuRef}
                  role="menu"
                  aria-label={t('app.titlebarMenu.menu')}
                  className="titlebar-menu-popover titlebar-menu-root"
                  onKeyDown={handleRootMenuKeyDown}
                >
                  {menuSections.map((section) => {
                    const expanded = activeSectionKey === section.key
                    return (
                      <button
                        key={section.key}
                        type="button"
                        role="menuitem"
                        aria-haspopup="menu"
                        aria-expanded={expanded}
                        data-menu-section-key={section.key}
                        className={`titlebar-menu-item titlebar-menu-section-trigger${expanded ? ' is-active' : ''}`}
                        onClick={() => {
                          setActiveSectionKey((prev) => (prev === section.key ? null : section.key))
                        }}
                        onMouseEnter={() => {
                          openMenuSection(section.key)
                        }}
                      >
                        <span className="truncate">{section.label}</span>
                        <span className="titlebar-menu-item-chevron" aria-hidden="true">
                          <ChevronRight size={12} />
                        </span>
                      </button>
                    )
                  })}
                </div>
                {activeMenuSection && (
                  <div
                    ref={submenuRef}
                    role="menu"
                    aria-label={activeMenuSection.label}
                    className="titlebar-menu-popover titlebar-menu-submenu"
                    onKeyDown={handleSubmenuKeyDown}
                  >
                    <div className="titlebar-menu-section-label">{activeMenuSection.label}</div>
                    <TitleBarMenuItems items={activeMenuSection.items} onSelect={handleMenuSelect} />
                  </div>
                )}
              </div>,
              document.body,
            )
          : null}
        <img
          src="/kait-logo.svg"
          alt="KAIT"
          className="titlebar-app-icon"
          width={16}
          height={16}
        />
      </div>

      {/* 드래그 영역 - 타이틀 */}
      <div className="titlebar-drag flex-1 flex items-center gap-2 px-2">
        <span className="text-xs font-medium text-foreground/70">
          {currentSurface === 'workhub'
            ? `KAIT ${t('workHub.title')}`
            : currentSurface === 'dashboard'
              ? 'KAIT Dashboard'
              : 'KAIT Studio'}
        </span>
      </div>

      {/* 전역 도구 바로가기 + 네이티브 윈도우 컨트롤 */}
      <div className="titlebar-controls">
        {showCompactStudioControls && (
          <div
            className="titlebar-compact-actions"
            role="group"
            aria-label={t('app.shortcuts.scope.spatialShell')}
          >
            <button
              type="button"
              onClick={toggleSidebar}
              className={`titlebar-tool-btn titlebar-compact-action${sidebarOpen ? ' is-active' : ''}`}
              title={sidebarOpen ? t('app.header.hideSidebar') : t('app.header.showSidebar')}
              aria-label={sidebarOpen ? t('app.header.hideSidebar') : t('app.header.showSidebar')}
            >
              <PanelLeft size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={() => openWorkspaceInNewTab('dashboard')}
              className="titlebar-tool-btn titlebar-compact-action titlebar-compact-action--dashboard"
              title={t('app.header.openDashboardTab')}
              aria-label={t('app.header.openDashboardTab')}
            >
              <LayoutDashboard size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={toggleViewportPanel}
              className={`titlebar-tool-btn titlebar-compact-action${viewportPanelOpen ? ' is-active' : ''}`}
              title={viewportPanelOpen ? t('app.header.hideMainViewport') : t('app.header.showMainViewport')}
              aria-label={viewportPanelOpen ? t('app.header.hideMainViewport') : t('app.header.showMainViewport')}
            >
              <PanelsTopLeft size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={toggleChatPanel}
              className={`titlebar-tool-btn titlebar-compact-action${chatPanelOpen ? ' is-active' : ''}`}
              title={t('app.header.chatPanel')}
              aria-label={t('app.header.chatPanel')}
            >
              <MessageSquare size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={togglePropertiesPanel}
              className={`titlebar-tool-btn titlebar-compact-action${propertiesPanelOpen ? ' is-active' : ''}`}
              title={t('app.header.properties')}
              aria-label={t('app.header.properties')}
            >
              <SlidersHorizontal size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={() => openUserSettings()}
              className="titlebar-tool-btn titlebar-compact-action titlebar-compact-action--settings"
              title={t('app.header.userSettings')}
              aria-label={t('app.header.userSettings')}
            >
              <Settings size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={openShortcutHelp}
              className="titlebar-tool-btn titlebar-compact-action titlebar-compact-action--shortcuts"
              title={t('app.header.shortcutHelp')}
              aria-label={t('app.header.shortcutHelp')}
            >
              <Keyboard size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={onRevealHeader}
              className="titlebar-tool-btn titlebar-compact-action titlebar-compact-action--reveal"
              title={t('app.shortcuts.items.toggleTopChrome.title')}
              aria-label={t('app.shortcuts.items.toggleTopChrome.title')}
            >
              <ChevronDown size={14} strokeWidth={1.8} />
            </button>
          </div>
        )}

        {supportsStudioModals && (
          <div
            className="titlebar-global-tools titlebar-global-tools--secondary"
            role="group"
            aria-label={t('app.titlebarMenu.tools')}
          >
            <button
              type="button"
              onClick={openGallery}
              onPointerEnter={warmTitleBarGallery}
              onFocus={warmTitleBarGallery}
              className="titlebar-tool-btn"
              title={t('app.header.mediaGallery')}
              aria-label={t('app.header.mediaGallery')}
            >
              <GalleryHorizontal size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={() => openConnectorsModal()}
              onPointerEnter={warmTitleBarConnectors}
              onFocus={warmTitleBarConnectors}
              className="titlebar-tool-btn"
              title={t('app.header.connectors')}
              aria-label={t('app.header.connectors')}
            >
              <PlugZap size={14} strokeWidth={1.8} />
            </button>
            <button
              type="button"
              onClick={handleOpenDisplaySettings}
              className="titlebar-tool-btn"
              title={t('app.header.displaySettings')}
              aria-label={t('app.header.displaySettings')}
            >
              <MonitorCog size={14} strokeWidth={1.8} />
            </button>
          </div>
        )}

        <div
          className={supportsStudioModals
            ? 'titlebar-window-controls titlebar-window-controls-separated'
            : 'titlebar-window-controls'}
        >
          <button
            onClick={handleMinimize}
            className="titlebar-btn"
            title={t('app.titlebarMenu.minimize')}
            disabled={!hasBridge}
          >
            <Minus size={14} />
          </button>
          <button
            onClick={handleMaximize}
            className="titlebar-btn"
            title={isMaximized ? t('app.titlebarMenu.restore') : t('app.titlebarMenu.maximize')}
            disabled={!hasBridge}
          >
            {isMaximized ? <Copy size={12} /> : <Square size={12} />}
          </button>
          <button
            onClick={handleClose}
            className="titlebar-btn titlebar-btn-close"
            title={t('common.close')}
          >
            <X size={14} />
          </button>
        </div>
      </div>
    </div>
  )
}

export default CustomTitleBar
