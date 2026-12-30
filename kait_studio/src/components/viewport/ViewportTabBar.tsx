/**
 * ViewportTabBar - Elastic Taskbar System
 *
 * Implements an "OS Taskbar" metaphor with:
 * - Adaptive layout (Full -> Compact -> Icon -> Grouped)
 * - Ghost Scroll (Scroll without visible bars)
 * - Smart Stacking (Grouping by type)
 */
import clsx from 'clsx'
import {
  useState,
  useRef,
  useEffect,
  memo,
  useMemo,
  useCallback,
  type CSSProperties,
  type ElementType,
  type MouseEvent,
} from 'react'
import { createPortal } from 'react-dom'
import {
  X,
  Plus,
  Pin,
  GitBranch,
  Globe,
  FileCode,
  Terminal,
  Image,
  Sparkles,
  Copy,
  Edit2,
  Trash2,
  Minimize2,
  Maximize2,
  Layers,
  Network,
  MessagesSquare,
  Bot,
  Bug,
  Focus,
} from 'lucide-react'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { getAIInstanceId, resolveAiVisualIdentityById } from '../../utils/aiVisualIdentity'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { PUBLIC_VIEW_REGISTRY, VIEW_REGISTRY } from '../../stores/viewportStore'
import type { ViewportInstance } from '../../types/viewport'
import AIIdentityAvatar from '../ui/AIIdentityAvatar'
import {
  formatBrowserAuthorityScope,
  readBrowserControlProjection,
} from './browserControlProjection'

// =============================================================================
// Types
// =============================================================================

type IconName = 'GitBranch' | 'Globe' | 'FileCode' | 'Terminal' | 'Image' | 'Sparkles' | 'Network' | 'MessagesSquare' | 'Bot' | 'Bug'

interface ContextMenuState {
  x: number
  y: number
  type: 'tab' | 'bar' | 'group'
  instanceId?: string
  groupType?: string
}

type TabMode = 'full' | 'compact' | 'icon'
type ViewportChromeDensity = 'full' | 'compact' | 'tight'

// =============================================================================
// Constants
// =============================================================================

const ICONS: Record<IconName, ElementType> = {
  GitBranch,
  Globe,
  FileCode,
  Terminal,
  Image,
  Sparkles,
  Network,
  MessagesSquare,
  Bot,
  Bug,
}

// =============================================================================
// Helper Components
// =============================================================================

function resolveBrowserFaviconUrl(state?: Record<string, unknown>): string | null {
  if (!state) return null
  const value = state.browser_favicon_url
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function readStateText(state: Record<string, unknown> | undefined, key: string): string {
  const value = state?.[key]
  return typeof value === 'string' ? value.trim() : ''
}

type TabAiRosterEntry = {
  ai_instance_id?: unknown
  id?: unknown
  name?: string
  profile_image_url?: unknown
  visual_identity?: unknown
}

interface TabBrowserVisualRoles {
  surfaceColor: string | null
  operator: {
    ai: TabAiRosterEntry
    aiInstanceId: string
    name: string
    scopeLabel: string
  } | null
}

function resolveTabBrowserVisualRoles(
  instance: ViewportInstance,
  aiInstances: readonly TabAiRosterEntry[],
): TabBrowserVisualRoles | null {
  if (instance.type !== 'browser') return null
  const state = instance.state && typeof instance.state === 'object'
    ? (instance.state as Record<string, unknown>)
    : undefined
  const boundAiId = typeof state?.bound_ai_id === 'string' ? state.bound_ai_id.trim() : ''
  const semanticOwnerId = typeof state?.semantic_owner_id === 'string' ? state.semantic_owner_id.trim() : ''
  const surfaceAiId = boundAiId || (
    state?.authority_owner_kind === 'ai_owned' ? semanticOwnerId : ''
  )
  const surfaceIdentity = resolveAiVisualIdentityById(surfaceAiId, aiInstances)

  const projection = readBrowserControlProjection(state)
  if (!projection || projection.controller !== 'ai' || !projection.operatorAiId) {
    return surfaceIdentity ? { surfaceColor: surfaceIdentity.palette.primary, operator: null } : null
  }

  const operatorAiId = projection.operatorAiId
  const matched = aiInstances.find((candidate) => getAIInstanceId(candidate) === operatorAiId)
  const operatorIdentity = resolveAiVisualIdentityById(operatorAiId, aiInstances)
  if (!matched || !operatorIdentity) {
    return surfaceIdentity ? { surfaceColor: surfaceIdentity.palette.primary, operator: null } : null
  }
  const name = typeof matched.name === 'string' && matched.name.trim() ? matched.name.trim() : 'AI operator'
  return {
    surfaceColor: surfaceIdentity?.palette.primary || null,
    operator: {
      ai: matched,
      aiInstanceId: operatorAiId,
      name,
      scopeLabel: formatBrowserAuthorityScope(state, name),
    },
  }
}

const EMPTY_ROSTER: readonly TabAiRosterEntry[] = []

const TabIcon = ({
  type,
  isActive,
  instance,
  aiInstances = EMPTY_ROSTER,
}: {
  type: string
  isActive?: boolean
  instance?: ViewportInstance
  aiInstances?: readonly TabAiRosterEntry[]
}) => {
  const registry = VIEW_REGISTRY[type as import('../../stores/viewportStore').ViewportType]
  const registryIcon = registry ? (ICONS[registry.icon as IconName] || Globe) : Globe
  const fallbackIcon = type === 'chat_session'
    ? Bot
    : type === 'chat_session_debug'
      ? Bug
      : registryIcon
  const state = instance?.state && typeof instance.state === 'object'
    ? (instance.state as Record<string, unknown>)
    : undefined
  const mediaUrl = type === 'browser' ? resolveBrowserFaviconUrl(state) : null
  const [mediaFailed, setMediaFailed] = useState(false)

  useEffect(() => {
    setMediaFailed(false)
  }, [mediaUrl])

  if (type === 'chat_session' && instance) {
    const aiInstanceId = readStateText(state, 'chat_session_ai_instance_id')
    const aiName = readStateText(state, 'chat_session_ai_name') || instance.title || 'AI'
    const profileImageUrl = toRenderableProfileImageUrl(state?.chat_session_ai_profile_image_url)
    const matchedAI = aiInstances.find((candidate) => getAIInstanceId(candidate) === aiInstanceId)

    return (
      <AIIdentityAvatar
        ai={matchedAI || {
          ai_instance_id: aiInstanceId || undefined,
          name: aiName,
          profile_image_url: profileImageUrl || undefined,
        }}
        aiInstanceId={aiInstanceId || undefined}
        profileImageUrl={profileImageUrl || matchedAI?.profile_image_url}
        alt={aiName}
        decorative
        size={14}
        testId={`viewport-tab-ai-avatar-${instance.id}`}
      />
    )
  }

  if (mediaUrl && !mediaFailed) {
    return (
      <img
        src={mediaUrl}
        alt=""
        aria-hidden="true"
        data-testid={instance ? `viewport-tab-favicon-${instance.id}` : undefined}
        className="h-[14px] w-[14px] shrink-0 rounded-sm object-contain"
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        onError={() => setMediaFailed(true)}
      />
    )
  }

  const IconComponent = fallbackIcon
  return <IconComponent size={14} className={isActive ? 'text-ide-accent' : 'text-ide-muted group-hover:text-ide-text'} />
}

// =============================================================================
// ViewportTabBar Component
// =============================================================================

export interface ViewportTabBarProps {
  viewportInstances?: ViewportInstance[]
  activeViewportId?: string | null
  activateViewport?: (id: string) => void
  closeViewport?: (id: string) => boolean
  createViewportInstance?: (
    type: string,
    initialState?: Record<string, unknown>,
    title?: string | null,
    options?: { activate?: boolean }
  ) => string | null
  toggleViewportPin?: (id: string) => void
  renameViewport?: (id: string, title: string) => void
  updateViewportState?: (id: string, state: Record<string, unknown>) => void
  toggleViewportPanel?: () => void
  toggleViewportFullscreen?: () => void
  isFullscreen?: boolean
  isImmersive?: boolean
  onToggleImmersive?: () => void
  hideCollapseButton?: boolean
  hideAddButton?: boolean
  hideFullscreenButton?: boolean
  density?: ViewportChromeDensity
  activeViewportType?: string | null
}

function ViewportTabBar(props: ViewportTabBarProps = {}) {
  const {
    viewportInstances: storeViewportInstances,
    activeViewportId: storeActiveViewportId,
    activateViewport: storeActivateViewport,
    closeViewport: storeCloseViewport,
    createViewportInstance: storeCreateViewportInstance,
    toggleViewportPin: storeToggleViewportPin,
    renameViewport: storeRenameViewport,
    updateViewportState: storeUpdateViewportState,
    toggleViewportPanel: storeToggleViewportPanel,
    viewportFullscreen: storeViewportFullscreen,
    toggleViewportFullscreen: storeToggleViewportFullscreen,
    aiInstances: storeAiInstances,
  } = useStore((state) => ({
    viewportInstances: state.viewportInstances as ViewportInstance[],
    activeViewportId: state.activeViewportId as string | null,
    activateViewport: state.activateViewport as (id: string) => void,
    closeViewport: state.closeViewport as (id: string) => boolean,
    createViewportInstance: state.createViewportInstance as (type: string, state?: any, title?: string | null) => void,
    toggleViewportPin: state.toggleViewportPin as (id: string) => void,
    renameViewport: state.renameViewport as (id: string, title: string) => void,
    updateViewportState: state.updateViewportState as (id: string, state: Record<string, unknown>) => void,
    toggleViewportPanel: state.toggleViewportPanel as () => void,
    viewportFullscreen: (state as { viewportFullscreen?: boolean }).viewportFullscreen ?? false,
    toggleViewportFullscreen: (state as { toggleViewportFullscreen?: () => void }).toggleViewportFullscreen ?? (() => {}),
    // Stable ref only — defaulted to EMPTY_ROSTER outside the selector so the
    // shallow comparator never sees a fresh [] and loops.
    aiInstances: (state as { aiInstances?: TabAiRosterEntry[] }).aiInstances,
  }), shallow)
  const aiInstances = storeAiInstances ?? EMPTY_ROSTER
  const viewportInstances = props.viewportInstances ?? storeViewportInstances
  const density = props.density ?? 'full'
  const activeViewportId = props.activeViewportId ?? storeActiveViewportId
  const activateViewport = props.activateViewport ?? storeActivateViewport
  const closeViewport = props.closeViewport ?? storeCloseViewport
  const createViewportInstance = props.createViewportInstance ?? storeCreateViewportInstance
  const toggleViewportPin = props.toggleViewportPin ?? storeToggleViewportPin
  const renameViewport = props.renameViewport ?? storeRenameViewport
  const updateViewportState = props.updateViewportState ?? storeUpdateViewportState
  const toggleViewportPanel = props.toggleViewportPanel ?? storeToggleViewportPanel
  const viewportFullscreen = props.isFullscreen ?? storeViewportFullscreen
  const toggleViewportFullscreen = props.toggleViewportFullscreen ?? storeToggleViewportFullscreen

  const [showAddMenu, setShowAddMenu] = useState(false)
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')

  // Layout State
  const [containerWidth, setContainerWidth] = useState(0)
  const [scrollState, setScrollState] = useState<'start' | 'middle' | 'end' | 'none'>('none')

  const addMenuRef = useRef<HTMLDivElement>(null)
  const tabsRef = useRef<HTMLDivElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const renameInputRef = useRef<HTMLInputElement>(null)
  const scrollRafRef = useRef<number | null>(null)
  const containerWidthRef = useRef(0)

  // ===========================================================================
  // Adaptive Logic (Fluid & Scroll)
  // ===========================================================================

  // 1. Determine Layout Mode
  // Instead of snapping to icons based on count, we now prioritize readability.
  // We only switch to 'icon' mode if the *container itself* is too narrow to show even one readable tab.
  const { mode, grouping } = useMemo<{ mode: TabMode; grouping: boolean }>(() => {
    if (!containerWidth) return { mode: 'full', grouping: false }

    // Extreme constraint: Side panel collapsed or very small viewport
    if (containerWidth < 150) return { mode: 'icon', grouping: false }

    // Check if we should group (if too many tabs to scroll comfortably?)
    // For now, let's disable auto-grouping to prioritize standard tab behavior
    // unless count is extremely high (e.g. > 20)
    const grouping = viewportInstances.length > 20;

    // Default to 'full' (which is now fluid)
    return { mode: 'full', grouping }
  }, [viewportInstances.length, containerWidth])

  // 2. Prepare Render List (Flat or Grouped)
  const renderList = useMemo(() => {
    if (!grouping) return viewportInstances.map(i => ({ type: 'instance' as const, data: i }))

    // Grouping Logic
    const groups: Record<string, ViewportInstance[]> = {}
    viewportInstances.forEach(i => {
      if (!groups[i.type]) groups[i.type] = []
      groups[i.type].push(i)
    })

    const result: Array<{ type: 'instance' | 'group', data: any, isActive: boolean }> = []

    Object.entries(groups).forEach(([type, instances]) => {
      const activeInGroup = instances.some(i => i.id === activeViewportId)

      if (instances.length === 1) {
        result.push({
          type: 'instance',
          data: instances[0],
          isActive: instances[0].id === activeViewportId
        })
      } else {
        result.push({
          type: 'group',
          data: { type, instances, title: `${type} (${instances.length})` },
          isActive: activeInGroup
        })
      }
    })

    return result
  }, [viewportInstances, grouping, activeViewportId])

  // ===========================================================================
  // Resize & Scroll Observers
  // ===========================================================================

  const checkScroll = useCallback(() => {
    const el = tabsRef.current
    if (!el) return

    const { scrollLeft, scrollWidth, clientWidth } = el
    let nextState: 'start' | 'middle' | 'end' | 'none'

    if (scrollWidth <= clientWidth) {
      nextState = 'none'
    } else if (scrollLeft <= 0) {
      nextState = 'start'
    } else if (Math.abs(scrollWidth - clientWidth - scrollLeft) < 1) {
      nextState = 'end'
    } else {
      nextState = 'middle'
    }

    setScrollState((prev) => (prev === nextState ? prev : nextState))
  }, [])

  const scheduleCheckScroll = useCallback(() => {
    if (scrollRafRef.current !== null) return
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null
      checkScroll()
    })
  }, [checkScroll])

  useEffect(() => {
    if (!containerRef.current) return

    let rafId: number | null = null
    const observer = new ResizeObserver((entries) => {
      if (rafId !== null) cancelAnimationFrame(rafId)
      rafId = requestAnimationFrame(() => {
        rafId = null
        for (const entry of entries) {
          const nextWidth = Math.round(entry.contentRect.width)
          if (nextWidth === containerWidthRef.current) continue
          containerWidthRef.current = nextWidth
          setContainerWidth((prev) => (prev === nextWidth ? prev : nextWidth))
        }
        scheduleCheckScroll()
      })
    })

    observer.observe(containerRef.current)
    return () => {
      observer.disconnect()
      if (rafId !== null) cancelAnimationFrame(rafId)
    }
  }, [scheduleCheckScroll])

  useEffect(() => {
    scheduleCheckScroll()
  }, [renderList, mode, scheduleCheckScroll])


  useEffect(() => {
    const scroller = tabsRef.current
    if (!scroller || !activeViewportId) return

    const rafId = requestAnimationFrame(() => {
      const activeItem = scroller.querySelector<HTMLElement>(
        '.viewport-taskbar-tab--active, .viewport-taskbar-group--active'
      )
      if (!activeItem) return

      const scrollerRect = scroller.getBoundingClientRect()
      const activeRect = activeItem.getBoundingClientRect()
      const hiddenDistance = activeRect.left < scrollerRect.left
        ? activeRect.left - scrollerRect.left
        : activeRect.right > scrollerRect.right
          ? activeRect.right - scrollerRect.right
          : 0

      if (hiddenDistance !== 0) {
        const scrollDelta = hiddenDistance > 0
          ? Math.ceil(hiddenDistance)
          : Math.floor(hiddenDistance)
        scroller.scrollLeft += scrollDelta
      }
      scheduleCheckScroll()
    })

    return () => cancelAnimationFrame(rafId)
  }, [activeViewportId, renderList, mode, containerWidth, density, scheduleCheckScroll])

  useEffect(() => {
    const handleResize = () => {
      scheduleCheckScroll()
    }

    window.addEventListener('resize', handleResize)
    return () => {
      window.removeEventListener('resize', handleResize)
      if (scrollRafRef.current !== null) {
        cancelAnimationFrame(scrollRafRef.current)
        scrollRafRef.current = null
      }
    }
  }, [scheduleCheckScroll])

  // Wheel Horizontal Scroll
  useEffect(() => {
    const el = tabsRef.current
    if (!el) return

    const handleWheel = (e: WheelEvent) => {
      if (e.deltaY !== 0) {
        e.preventDefault()
        el.scrollLeft += e.deltaY
        scheduleCheckScroll()
      }
    }
    el.addEventListener('wheel', handleWheel, { passive: false })
    return () => el.removeEventListener('wheel', handleWheel)
  }, [scheduleCheckScroll])

  // ===========================================================================
  // Event Handlers
  // ===========================================================================

  const handleGroupClick = (e: MouseEvent, group: any) => {
    // If group active, cycle through instances? Or show menu?
    // For now, let's open context menu to select
    e.preventDefault()
    e.stopPropagation()
    setContextMenu({
      x: e.clientX,
      y: e.clientY,
      type: 'group',
      groupType: group.type
    })
  }

  const handleTabClick = (instance: ViewportInstance) => {
    if (renamingId !== instance.id) {
      activateViewport(instance.id)
    }
  }

  // ... (Existing rename/context logic preserved but simplified) ...
  const handleAddViewport = (type: string) => {
    createViewportInstance(type, {}, null, { activate: true })
    setShowAddMenu(false)
  }

  const startRenaming = (instance: ViewportInstance) => {
    setRenamingId(instance.id)
    setRenameValue(instance.title)
    setContextMenu(null)
  }

  const commitRename = () => {
    if (renamingId && renameValue.trim()) {
      const nextTitle = renameValue.trim()
      renameViewport(renamingId, nextTitle)
      const instance = viewportInstances.find((item) => item.id === renamingId)
      if (instance) {
        updateViewportState(renamingId, {
          viewport_title_mode: 'manual',
          viewport_manual_title: nextTitle,
          ...(instance.type === 'browser'
            ? { browser_title_mode: 'manual', browser_manual_title: nextTitle }
            : {}),
        })
      }
    }
    setRenamingId(null)
  }

  // ===========================================================================
  // Context Menus
  // ===========================================================================

  const renderContextMenu = () => {
    if (!contextMenu) return null

    // Helper components for menu items...
    const MenuButton = ({ onClick, icon: Icon, label, danger = false }: any) => (
      <button
        className={clsx(
          'viewport-taskbar-menu__button flex w-full items-center gap-2 rounded-md px-3 py-1.5 text-xs transition-colors',
          danger && 'viewport-taskbar-menu__button--danger'
        )}
        onClick={(e) => { e.stopPropagation(); onClick(); }}
      >
        <Icon size={12} /><span>{label}</span>
      </button>
    )
    const GroupMenuRow = ({
      instance,
      isActive,
      onActivate,
      onClose,
    }: {
      instance: ViewportInstance
      isActive: boolean
      onActivate: () => void
      onClose: () => void
    }) => (
      <div className="viewport-taskbar-menu__group-row group flex min-w-0 items-center gap-1 rounded-md transition-colors">
        <button
          className="min-w-0 flex flex-1 items-center gap-2 px-3 py-1.5 text-xs"
          onClick={(e) => {
            e.stopPropagation()
            onActivate()
          }}
        >
          {isActive ? <Sparkles size={12} /> : <Terminal size={12} />}
          <span className="truncate text-left">{instance.title}</span>
        </button>
        {!instance.pinned && (
          <button
            type="button"
            className="viewport-taskbar-row-close mr-1 flex h-6 w-6 shrink-0 items-center justify-center rounded transition-colors focus-visible:outline-none"
            onClick={(e) => {
              e.stopPropagation()
              onClose()
            }}
            title={`Close ${instance.title}`}
            aria-label={`Close ${instance.title}`}
          >
            <X size={12} />
          </button>
        )}
      </div>
    )
    const Separator = () => <div className="viewport-taskbar-menu__separator my-1 h-px" />

    // Determine content based on type
    let content = null

    if (contextMenu.type === 'tab' && contextMenu.instanceId) {
      const instance = viewportInstances.find(i => i.id === contextMenu.instanceId)
      if (instance) {
        content = (
          <>
            <div className="viewport-taskbar-menu__eyebrow px-3 py-1.5 text-2xs font-bold uppercase opacity-75">{instance.title}</div>
            <Separator />
            <MenuButton icon={Edit2} label="Rename" onClick={() => startRenaming(instance)} />
            <MenuButton icon={Copy} label="Duplicate" onClick={() => { /* duplicate logic */ setContextMenu(null) }} />
            <MenuButton icon={instance.pinned ? Minimize2 : Pin} label={instance.pinned ? "Unpin" : "Pin"} onClick={() => { toggleViewportPin(instance.id); setContextMenu(null) }} />
            <Separator />
            <MenuButton icon={X} label="Close" danger onClick={() => { closeViewport(instance.id); setContextMenu(null) }} />
          </>
        )
      }
    } else if (contextMenu.type === 'group' && contextMenu.groupType) {
      const instances = viewportInstances.filter(i => i.type === contextMenu.groupType)
      content = (
        <>
          <div className="viewport-taskbar-menu__eyebrow px-3 py-1.5 text-2xs font-bold uppercase opacity-75">{contextMenu.groupType} Group</div>
          <Separator />
          {instances.map((inst) => (
            <GroupMenuRow
              key={inst.id}
              instance={inst}
              isActive={inst.id === activeViewportId}
              onActivate={() => {
                activateViewport(inst.id)
                setContextMenu(null)
              }}
              onClose={() => {
                closeViewport(inst.id)
              }}
            />
          ))}
          <Separator />
          <MenuButton icon={Trash2} label="Close Group" danger onClick={() => { instances.forEach(i => !i.pinned && closeViewport(i.id)); setContextMenu(null); }} />
        </>
      )
    }

    return createPortal(
      <div
        className="viewport-taskbar-menu fixed z-menu min-w-40 rounded-lg border py-1 animate-in fade-in zoom-in-95 duration-100"
        style={{ top: contextMenu.y, left: contextMenu.x }}
        onClick={(e) => e.stopPropagation()}
        onContextMenu={(e) => { e.preventDefault(); e.stopPropagation(); }}
      >
        {content}
        {/* Fallback close area */}
        <div className="fixed inset-0 -z-10" onClick={() => setContextMenu(null)} onContextMenu={(e) => { e.preventDefault(); e.stopPropagation(); }} />
      </div>,
      document.body
    )
  }

  // ===========================================================================
  // Render
  // ===========================================================================

  const barClassName = [
    'viewport-taskbar relative flex items-center w-full select-none',
    density === 'tight' ? 'h-8 px-1' : density === 'compact' ? 'h-9 px-1.5' : 'h-10 px-2',
  ].join(' ')
  const tabsClassName = [
    'flex items-center overflow-x-auto overflow-y-hidden flex-1 min-w-0 h-full no-scrollbar touch-pan-x overscroll-x-contain overscroll-y-none',
    density === 'tight' ? 'gap-1 px-0.5' : density === 'compact' ? 'gap-1 px-0.5' : 'gap-1.5 px-1',
  ].join(' ')
  const toolbarButtonClassName = density === 'tight'
    ? 'viewport-taskbar-button p-1 rounded transition-colors'
    : density === 'compact'
      ? 'viewport-taskbar-button p-1 rounded transition-colors'
      : 'viewport-taskbar-button p-1.5 rounded transition-colors'
  const groupClassName = density === 'tight'
    ? 'group relative flex min-w-0 items-center justify-center gap-1 px-2 py-1 cursor-pointer transition-colors duration-150'
    : density === 'compact'
      ? 'group relative flex min-w-0 items-center justify-center gap-1 px-2.5 py-1 cursor-pointer transition-colors duration-150'
      : 'group relative flex min-w-0 items-center justify-center gap-1.5 px-3 py-1.5 cursor-pointer transition-colors duration-150'
  const instanceBaseClassName = density === 'tight'
    ? 'group relative flex min-w-0 items-center gap-1.5 px-2 py-1 cursor-pointer transition-colors duration-150'
    : density === 'compact'
      ? 'group relative flex min-w-0 items-center gap-1.5 px-2.5 py-1 cursor-pointer transition-colors duration-150'
      : 'group relative flex min-w-0 items-center gap-2 px-3 py-1.5 cursor-pointer transition-colors duration-150'
  const instanceMinWidth = density === 'tight' ? 92 : density === 'compact' ? 108 : 120
  const instanceMaxWidth = density === 'tight' ? 180 : density === 'compact' ? 210 : 240

  return (
    <div
      ref={containerRef}
      className={barClassName}
      data-active-viewport-type={props.activeViewportType || undefined}
      data-viewport-chrome-density={density}
      onContextMenu={(e) => {
        e.preventDefault();
        // Allow bubbling to UniversalViewport for "New Viewport" menu
        /* Bar menu logic */
      }}
    >
      {/* Ghost Scroll Indicators */}
      <div className={`viewport-taskbar__fade absolute left-0 top-0 bottom-0 w-8 z-10 pointer-events-none transition-opacity duration-200 ${scrollState === 'start' || scrollState === 'none' ? 'opacity-0' : 'opacity-100'}`} style={{ '--viewport-taskbar-fade-direction': 'to right' } as CSSProperties} />
      <div className={`viewport-taskbar__fade absolute right-8 top-0 bottom-0 w-8 z-10 pointer-events-none transition-opacity duration-200 ${scrollState === 'end' || scrollState === 'none' ? 'opacity-0' : 'opacity-100'}`} style={{ '--viewport-taskbar-fade-direction': 'to left' } as CSSProperties} />

      {/* Tabs Container */}
      <div
        ref={tabsRef}
        className={tabsClassName}

        data-testid="viewport-taskbar-tabs"
        onScroll={scheduleCheckScroll}
      >
        {renderList.map((item, index) => {
          const isLastItem = index === renderList.length - 1
          if (item.type === 'group') {
            // Group Render
            const { type, instances } = item.data
            const closableInstances = instances.filter((instance: ViewportInstance) => !instance.pinned)
            return (
              <div
                key={`group-${type}`}
                className={`
                  ${groupClassName}
                  viewport-taskbar-group
                  ${item.isActive
                    ? 'viewport-taskbar-group--active'
                    : ''
                  }
                `}
                onClick={(e) => handleGroupClick(e, item.data)}
                title={`${instances.length} tabs`}
              >
                <div className="relative">
                  <TabIcon type={type} isActive={item.isActive} />
                  <span className="viewport-taskbar-badge absolute -top-1 -right-2 text-3xs px-1 rounded-full font-bold">
                    {instances.length}
                  </span>
                </div>
                {mode !== 'icon' && (
                  <span className={`${density === 'tight' ? 'text-[11px] max-w-[68px]' : 'text-xs max-w-[80px]'} font-medium truncate`}>
                    {type}
                  </span>
                )}
                <Layers size={10} className="opacity-50" />
                {closableInstances.length > 0 && (
                  <button
                    type="button"
                    className={clsx(
                      'viewport-taskbar-close ml-1 flex h-5 w-5 shrink-0 items-center justify-center rounded transition-[opacity,color,background-color] duration-150 focus-visible:outline-none',
                      item.isActive
                        ? 'visible opacity-100'
                        : 'invisible opacity-0 group-hover:visible group-hover:opacity-100'
                    )}
                    onClick={(event) => {
                      event.stopPropagation()
                      closableInstances.forEach((instance: ViewportInstance) => closeViewport(instance.id))
                    }}
                    title={`Close ${type} group`}
                    aria-label={`Close ${type} group`}
                  >
                    <X size={12} />
                  </button>
                )}
                {!item.isActive && !isLastItem && (
                  <span
                    aria-hidden="true"
                    className="viewport-taskbar-tab__separator absolute right-[-4px] top-1.5 bottom-1.5 w-px transition-opacity group-hover:opacity-0"
                  />
                )}
              </div>
            )
          } else {
            // Instance Render
            const instance = item.data as ViewportInstance
            const isActive = instance.id === activeViewportId
            const isRenaming = instance.id === renamingId
            const browserVisualRoles = resolveTabBrowserVisualRoles(instance, aiInstances)
            const surfaceColor = browserVisualRoles?.surfaceColor || null
            const operatorControl = browserVisualRoles?.operator || null

            return (
              <div
                key={instance.id}
                className={`
                  ${instanceBaseClassName}
                  viewport-taskbar-tab
                  ${isActive
                    ? 'viewport-taskbar-tab--active'
                    : ''
                  }
                  ${mode === 'icon' ? 'justify-center px-2 min-w-[32px]' : ''}
                `}
                style={{
                  minWidth: mode === 'icon' ? undefined : instanceMinWidth,
                  maxWidth: mode === 'icon' ? undefined : instanceMaxWidth,
                  flexShrink: 0, // Always force scroll instead of crushing
                  ...(surfaceColor ? ({
                    '--viewport-browser-surface-accent': surfaceColor,
                  } as CSSProperties) : {}),
                }}
                onClick={() => handleTabClick(instance)}
                onContextMenu={(e) => {
                  e.preventDefault()
                  e.stopPropagation()
                  setContextMenu({ x: e.clientX, y: e.clientY, type: 'tab', instanceId: instance.id })
                }}
                title={operatorControl ? operatorControl.scopeLabel : instance.title}
                data-testid={operatorControl ? `viewport-tab-controlled-${instance.id}` : undefined}
                data-surface-ai-accent={surfaceColor ? 'verified' : undefined}
              >
                {isActive && (
                  <span
                    aria-hidden="true"
                    className="viewport-taskbar-tab__accent absolute left-2 right-2 top-0 h-[2px] rounded-full"
                  />
                )}
                {!isActive && !isLastItem && (
                  <span
                    aria-hidden="true"
                    className="viewport-taskbar-tab__separator absolute right-[-4px] top-1.5 bottom-1.5 w-px transition-opacity group-hover:opacity-0"
                  />
                )}
                <span className="relative flex shrink-0 items-center justify-center">
                  <TabIcon type={instance.type} isActive={isActive} instance={instance} aiInstances={aiInstances} />
                  {operatorControl && (
                    <span
                      className="viewport-tab-controller-badge absolute -bottom-1 -right-1 flex h-3 w-3 items-center justify-center overflow-hidden rounded-full"
                      style={{ background: 'var(--surface-layer-2)', border: '1px solid var(--edge-subtle)' }}
                      data-testid={`viewport-tab-controller-badge-${instance.id}`}
                    >
                      <AIIdentityAvatar
                        ai={operatorControl.ai}
                        aiInstanceId={operatorControl.aiInstanceId}
                        profileImageUrl={operatorControl.ai.profile_image_url}
                        alt={operatorControl.name}
                        decorative
                        size={12}
                        testId={`viewport-tab-controller-avatar-${instance.id}`}
                      />
                    </span>
                  )}
                </span>

                {mode !== 'icon' && (
                  isRenaming ? (
                    <input
                      ref={renameInputRef}
                      value={renameValue}
                      onChange={(e) => setRenameValue(e.target.value)}
                      onBlur={commitRename}
                      onKeyDown={(e) => e.key === 'Enter' && commitRename()}
                      className="viewport-taskbar-rename-input flex-1 min-w-0 px-1 text-xs border rounded"
                      autoFocus
                    />
                  ) : (
                    <span className={`${density === 'tight' ? 'text-[11px]' : 'text-xs'} truncate flex-1 min-w-0`}>{instance.title}</span>
                  )
                )}

                {/* Close Button / Pin */}
                {mode !== 'icon' && !instance.pinned && (
                  <button
                    type="button"
                    className={clsx(
                      'viewport-taskbar-close ml-1 flex h-5 w-5 shrink-0 items-center justify-center rounded transition-[opacity,color,background-color] duration-150 focus-visible:outline-none',
                      isActive
                        ? 'visible opacity-100'
                        : 'invisible opacity-0 group-hover:visible group-hover:opacity-100'
                    )}
                    onClick={(e) => {
                      e.stopPropagation()
                      closeViewport(instance.id)
                    }}
                    title={`Close ${instance.title}`}
                    aria-label={`Close ${instance.title}`}
                  >
                    <X size={12} />
                  </button>
                )}
                {instance.pinned && (
                  <span className="ml-1 flex h-5 w-5 shrink-0 items-center justify-center">
                    <Pin size={10} className="rotate-45 opacity-50" />
                  </span>
                )}
              </div>
            )
          }
        })}
      </div>

      {/* Toolbar Buttons */}
      <div className="relative flex items-center gap-1 flex-shrink-0 ml-1" ref={addMenuRef}>
        {!props.hideAddButton && (
          <button
            className={`${toolbarButtonClassName} ${showAddMenu ? 'viewport-taskbar-button--active' : ''}`}
            onClick={() => setShowAddMenu(!showAddMenu)}
            title="New viewport"
          >
            <Plus size={16} />
          </button>
        )}
        {props.onToggleImmersive && activeViewportId && (
          <button
            className={`${toolbarButtonClassName} ${props.isImmersive ? 'viewport-taskbar-button--active' : ''}`}
            onClick={() => {
              setShowAddMenu(false)
              setContextMenu(null)
              props.onToggleImmersive?.()
            }}
            title={props.isImmersive ? 'Exit focus mode' : 'Enter focus mode'}
            aria-label={props.isImmersive ? 'Exit focus mode' : 'Enter focus mode'}
            aria-pressed={props.isImmersive === true}
          >
            <Focus size={14} />
          </button>
        )}
        {!props.hideFullscreenButton && (
          <button
            className={`${toolbarButtonClassName} ${viewportFullscreen ? 'viewport-taskbar-button--active' : ''}`}
            onClick={() => {
              setShowAddMenu(false)
              setContextMenu(null)
              toggleViewportFullscreen()
            }}
            title={viewportFullscreen ? 'Exit viewport fullscreen' : 'Open viewport fullscreen'}
            aria-label={viewportFullscreen ? 'Exit viewport fullscreen' : 'Open viewport fullscreen'}
          >
            {viewportFullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>
        )}
        {!props.hideCollapseButton && (
          <button
            className={toolbarButtonClassName}
            onClick={() => {
              setShowAddMenu(false)
              setContextMenu(null)
              toggleViewportPanel()
            }}
            title="Collapse main viewport"
          >
            <Minimize2 size={14} />
          </button>
        )}
        {/* Dropdown Menu (Simplified for brevity, similar to original) */}
        {showAddMenu && (
          <div className="viewport-taskbar-menu absolute right-0 top-full mt-1 w-48 rounded-lg border z-50 py-1">
            {Object.entries(PUBLIC_VIEW_REGISTRY).map(([type, config]) => (
              <button
                key={type}
                className={`viewport-taskbar-menu__button w-full flex items-center gap-2 ${density === 'tight' ? 'px-2.5 py-1.5 text-xs' : 'px-3 py-2 text-sm'} transition-colors`}
                onClick={() => handleAddViewport(type)}
              >
                <TabIcon type={type} />
                <span>{config.label}</span>
              </button>
            ))}
          </div>
        )}
      </div>

      {renderContextMenu()}
    </div>
  )
}

export default memo(ViewportTabBar)
