import React, { Suspense, lazy, useState, useRef, useCallback, memo, ReactNode, useMemo, useEffect } from 'react'
import { shallow } from 'zustand/shallow'
import Resizer from '../shell/Resizer'
import ActivityBarHost from '../shell/ActivityBarHost'
import { RightPanelContainer } from './RightPanelContainer'
import { FloatingPalette, type FloatingPaletteLayout } from './FloatingPalette'
import useStore from '../../stores/useStore'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'
import { createPortal } from 'react-dom'
import { useTranslation } from '../../locales'
import { SideBarViewContainer, type SidebarViewId } from '../sidebar/SideBarViewContainer'
import { hasSidebarViewDrag, readSidebarViewDrag, SIDEBAR_DRAG_VIEWS } from '../sidebar/sidebarViewDrag'

const sidebarPanelId = (view: SidebarViewId) => `sidebar:${view}`
const sidebarViewForPanel = (id: string) => SIDEBAR_DRAG_VIEWS.find(view => sidebarPanelId(view) === id)
const sidebarTitleKeys = {
    ai: 'sidebar.aiExplorer', files: 'sidebar.files', aiSessions: 'sidebar.aiSessions',
    search: 'sidebar.search', plugins: 'sidebar.plugins', skillsBoard: 'sidebar.skillsBoard',
} as const

import { useGlobalViewportSurfaceContext } from '../viewport/GlobalViewportSurfaceContext'

const LazyWorkspaceCanvas = lazy(() => import('./WorkspaceCanvas'))

interface MainLayoutProps {
    sidebarOpen: boolean
    viewportPanelOpen: boolean
    propertiesPanelOpen: boolean
    chatPanelOpen: boolean
    triggerPanelOpen: boolean
    debugPanelOpen: boolean
    mcpPanelOpen: boolean

    activityBar: ReactNode
    sidebar: ReactNode
    viewport: ReactNode
    propertiesPanel: ReactNode
    chatPanel: ReactNode
    triggerPanel: ReactNode
    debugPanel: ReactNode
    mcpPanel: ReactNode
}

interface PanelDefinition {
    id: string
    icon: React.ElementType
    title: string
    content: ReactNode
    isOpen: boolean
    onClose?: () => void
}

interface PersistedLayoutWidths {
    sidebarWidth: number
    leftChatWidth: number
    rightZoneWidth: number
}

interface ViewportMetrics {
    width: number
    height: number
    left: number
    top: number
}

type RightZoneSplitMode = 'vertical' | 'horizontal'

const MIN_SIDEBAR_WIDTH = 150
const MAX_SIDEBAR_WIDTH = 640
const MIN_CHAT_WIDTH = 280
const MAX_CHAT_WIDTH = 560
const MIN_CENTER_WIDTH = 460
const MIN_RIGHT_ZONE_WIDTH = 400
const MAX_RIGHT_ZONE_WIDTH = 600
const DEFAULT_SIDEBAR_WIDTH = 256
const DEFAULT_RIGHT_ZONE_WIDTH = 460
const DEFAULT_LEFT_CHAT_WIDTH = 384
const LAYOUT_WIDTH_STORAGE_KEY = 'kait-layout-widths'
const LAYOUT_RESIZING_ATTR = 'data-layout-resizing'

const MIN_FLOATING_WIDTH = 360
const MIN_FLOATING_HEIGHT = 260
const FLOATING_EDGE_PADDING = 8
const MIN_RIGHT_ZONE_HORIZONTAL_WIDTH = 520
const MAX_RIGHT_ZONE_VERTICAL_STACK_HEIGHT = 380
const RIGHT_ZONE_DATA_BIAS_TIGHT_HEIGHT = 560
const RIGHT_ZONE_DATA_BIAS_MEDIUM_HEIGHT = 720

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))

const clampNumber = (value: unknown, min: number, max: number, fallback: number): number => {
    if (typeof value !== 'number' || Number.isNaN(value)) return fallback
    return Math.min(max, Math.max(min, value))
}

const getInitialLayoutWidths = (): PersistedLayoutWidths => {
    if (typeof window === 'undefined') {
        return {
            sidebarWidth: DEFAULT_SIDEBAR_WIDTH,
            leftChatWidth: DEFAULT_LEFT_CHAT_WIDTH,
            rightZoneWidth: DEFAULT_RIGHT_ZONE_WIDTH,
        }
    }

    try {
        const raw = localStorage.getItem(LAYOUT_WIDTH_STORAGE_KEY)
        if (!raw) {
            return {
                sidebarWidth: DEFAULT_SIDEBAR_WIDTH,
                leftChatWidth: DEFAULT_LEFT_CHAT_WIDTH,
                rightZoneWidth: DEFAULT_RIGHT_ZONE_WIDTH,
            }
        }

        const parsed = JSON.parse(raw) as unknown
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            return {
                sidebarWidth: DEFAULT_SIDEBAR_WIDTH,
                leftChatWidth: DEFAULT_LEFT_CHAT_WIDTH,
                rightZoneWidth: DEFAULT_RIGHT_ZONE_WIDTH,
            }
        }

        const source = parsed as Record<string, unknown>
        return {
            sidebarWidth: clampNumber(source.sidebarWidth, MIN_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH, DEFAULT_SIDEBAR_WIDTH),
            leftChatWidth: clampNumber(source.leftChatWidth, MIN_CHAT_WIDTH, MAX_CHAT_WIDTH, DEFAULT_LEFT_CHAT_WIDTH),
            rightZoneWidth: clampNumber(
                source.rightZoneWidth ?? source.rightSidebarWidth,
                MIN_RIGHT_ZONE_WIDTH,
                MAX_RIGHT_ZONE_WIDTH,
                DEFAULT_RIGHT_ZONE_WIDTH
            ),
        }
    } catch {
        return {
            sidebarWidth: DEFAULT_SIDEBAR_WIDTH,
            leftChatWidth: DEFAULT_LEFT_CHAT_WIDTH,
            rightZoneWidth: DEFAULT_RIGHT_ZONE_WIDTH,
        }
    }
}

const persistLayoutWidths = (widths: PersistedLayoutWidths): void => {
    if (typeof window === 'undefined') return
    try {
        localStorage.setItem(LAYOUT_WIDTH_STORAGE_KEY, JSON.stringify(widths))
    } catch {
        // no-op
    }
}

const resolvePanelContent = (
    panel: PanelDefinition,
    options?: { embeddedInTabbedPanel?: boolean }
): ReactNode => {
    if (!React.isValidElement(panel.content)) return panel.content
    const element = panel.content as React.ReactElement<any>
    const nextProps: Record<string, unknown> = {}

    if (panel.onClose && element.props?.onClose !== panel.onClose) {
        nextProps.onClose = panel.onClose
    }

    if (options?.embeddedInTabbedPanel && panel.id === 'chat' && element.props?.embeddedInTabbedPanel !== true) {
        nextProps.embeddedInTabbedPanel = true
    }

    if (Object.keys(nextProps).length === 0) return element
    return React.cloneElement(element, nextProps)
}

const resolveRightZoneSplitMode = ({
    width,
    height,
    hasContextPanels,
    hasDataPanels,
}: {
    width: number
    height: number
    hasContextPanels: boolean
    hasDataPanels: boolean
}): RightZoneSplitMode => {
    if (!hasContextPanels || !hasDataPanels) return 'vertical'
    if (!Number.isFinite(width) || !Number.isFinite(height)) return 'vertical'

    const stackedPanelHeight = height / 2
    const aspectRatio = width / Math.max(height, 1)
    const canSupportHorizontalSplit = width >= MIN_RIGHT_ZONE_HORIZONTAL_WIDTH && aspectRatio >= 0.72
    const verticalSpaceFeelsTight = stackedPanelHeight <= MAX_RIGHT_ZONE_VERTICAL_STACK_HEIGHT

    return canSupportHorizontalSplit && verticalSpaceFeelsTight ? 'horizontal' : 'vertical'
}

const resolveRightZoneVerticalFlex = (height: number): { context: number; data: number } => {
    if (!Number.isFinite(height) || height <= 0) {
        return { context: 0.9, data: 1.1 }
    }
    if (height <= RIGHT_ZONE_DATA_BIAS_TIGHT_HEIGHT) {
        return { context: 0.72, data: 1.28 }
    }
    if (height <= RIGHT_ZONE_DATA_BIAS_MEDIUM_HEIGHT) {
        return { context: 0.82, data: 1.18 }
    }
    return { context: 0.9, data: 1.1 }
}

export const MainLayout = memo(function MainLayout(props: MainLayoutProps) {

    const globalViewportSurface = useGlobalViewportSurfaceContext()
    const { t } = useTranslation()
    const dockOverlayHost = globalViewportSurface?.dockOverlayHost
    const blockingSurfaceOpen = globalViewportSurface?.blockingSurfaceOpen
    const registerDockHost = globalViewportSurface?.registerDockHost
    const {
        togglePropertiesPanel,
        toggleChatPanel,
        toggleTriggerPanel,
        toggleDebugPanel,
        toggleMCPPanel,
        chatPanelDock,
        workspaceLayoutMode,
        panelLayoutMode,
        viewportFullscreen,
        closeViewportFullscreen,
        texture,
        iconOverrides,
    } = useStore((state) => ({
        togglePropertiesPanel: state.togglePropertiesPanel,
        toggleChatPanel: state.toggleChatPanel,
        toggleTriggerPanel: state.toggleTriggerPanel,
        toggleDebugPanel: state.toggleDebugPanel,
        toggleMCPPanel: state.toggleMCPPanel,
        chatPanelDock: state.chatPanelDock,
        workspaceLayoutMode: (state as any).workspaceLayoutMode as 'dock' | 'canvas',
        panelLayoutMode: state.panelLayoutMode,
        viewportFullscreen: (state as any).viewportFullscreen as boolean,
        closeViewportFullscreen: state.closeViewportFullscreen,
        texture: (state as any).texture as TextureMode,
        iconOverrides: (state as any).iconOverrides as IconOverrideMap,
    }), shallow) as any

    const panelIcons = useMemo(() => ({
        properties: resolveSemanticIconComponent('mainlayout.panel.properties', texture, iconOverrides),
        chat: resolveSemanticIconComponent('mainlayout.panel.chat', texture, iconOverrides),
        trigger: resolveSemanticIconComponent('mainlayout.panel.trigger', texture, iconOverrides),
        debug: resolveSemanticIconComponent('mainlayout.panel.debug', texture, iconOverrides),
        mcp: resolveSemanticIconComponent('mainlayout.panel.mcp', texture, iconOverrides),
    }), [iconOverrides, texture])

    const showLeftChat = props.chatPanelOpen && chatPanelDock === 'left'

    const contextPanels = useMemo<PanelDefinition[]>(() => {
        const panels: PanelDefinition[] = [
            {
                id: 'properties',
                icon: panelIcons.properties,
                title: 'Properties',
                content: props.propertiesPanel,
                isOpen: props.propertiesPanelOpen,
                onClose: togglePropertiesPanel,
            },
        ]

        if (chatPanelDock === 'right') {
            panels.push({
                id: 'chat',
                icon: panelIcons.chat,
                title: 'AI Chat',
                content: props.chatPanel,
                isOpen: props.chatPanelOpen,
                onClose: toggleChatPanel,
            })
        }

        return panels
    }, [
        props.propertiesPanel,
        props.chatPanel,
        props.propertiesPanelOpen,
        props.chatPanelOpen,
        togglePropertiesPanel,
        toggleChatPanel,
        chatPanelDock,
        panelIcons,
    ])

    const dataPanels = useMemo<PanelDefinition[]>(() => ([
        {
            id: 'trigger',
            icon: panelIcons.trigger,
            title: 'Triggers',
            content: props.triggerPanel,
            isOpen: props.triggerPanelOpen,
            onClose: toggleTriggerPanel,
        },
        {
            id: 'debug',
            icon: panelIcons.debug,
            title: 'Debug',
            content: props.debugPanel,
            isOpen: props.debugPanelOpen,
            onClose: toggleDebugPanel,
        },
        {
            id: 'mcp',
            icon: panelIcons.mcp,
            title: 'Servers',
            content: props.mcpPanel,
            isOpen: props.mcpPanelOpen,
            onClose: toggleMCPPanel,
        },
    ]), [
        props.triggerPanel,
        props.debugPanel,
        props.mcpPanel,
        props.triggerPanelOpen,
        props.debugPanelOpen,
        props.mcpPanelOpen,
        toggleTriggerPanel,
        toggleDebugPanel,
        toggleMCPPanel,
        panelIcons,
    ])

    const leftChatContent = useMemo(() => {
        if (!React.isValidElement(props.chatPanel)) return props.chatPanel
        return React.cloneElement(props.chatPanel as React.ReactElement<any>, {
            dockSide: 'left',
        })
    }, [props.chatPanel])

    const allRightPanels = useMemo<PanelDefinition[]>(() => [...contextPanels, ...dataPanels], [contextPanels, dataPanels])
    const rightPanelById = useMemo(() => {
        const map = new Map<string, PanelDefinition>()
        allRightPanels.forEach((panel) => map.set(panel.id, panel))
        SIDEBAR_DRAG_VIEWS.forEach(view => map.set(sidebarPanelId(view), {
            id: sidebarPanelId(view),
            title: t(sidebarTitleKeys[view]),
            icon: resolveSemanticIconComponent(`activity.view.${view}`, texture, iconOverrides),
            content: <SideBarViewContainer forceVisible forcedView={view} />,
            isOpen: true,
        }))
        return map
    }, [allRightPanels, t, texture, iconOverrides])

    const initialWidths = useMemo(() => getInitialLayoutWidths(), [])
    const [sidebarWidth, setSidebarWidth] = useState(initialWidths.sidebarWidth)
    const [leftChatWidth, setLeftChatWidth] = useState(initialWidths.leftChatWidth)
    const [rightZoneWidth, setRightZoneWidth] = useState(initialWidths.rightZoneWidth)

    const [floatingPanelIds, setFloatingPanelIds] = useState<string[]>([])
    const [floatingLayouts, setFloatingLayouts] = useState<Record<string, FloatingPaletteLayout>>({})

    const sidebarWidthRef = useRef(initialWidths.sidebarWidth)
    const leftChatWidthRef = useRef(initialWidths.leftChatWidth)
    const rightZoneWidthRef = useRef(initialWidths.rightZoneWidth)
    const floatingZRef = useRef(30)

    const layoutRef = useRef<HTMLDivElement>(null)
    const viewportPanelRef = useRef<HTMLDivElement>(null)

    const setViewportPanelHostRef = useCallback((node: HTMLDivElement | null) => {
        viewportPanelRef.current = node
        registerDockHost?.(node)
    }, [registerDockHost])
    const rightZoneRef = useRef<HTMLDivElement>(null)
    const viewportWidthRef = useRef<number | null>(null)
    const resizeSessionCountRef = useRef(0)
    const [isLayoutResizing, setIsLayoutResizing] = useState(false)

    const floatingSet = useMemo(() => new Set(floatingPanelIds), [floatingPanelIds])

    const contextDockPanels = useMemo<PanelDefinition[]>(() => (
        contextPanels.map((panel) => ({
            ...panel,
            isOpen: panel.isOpen && !floatingSet.has(panel.id),
        }))
    ), [contextPanels, floatingSet])

    const dataDockPanels = useMemo<PanelDefinition[]>(() => (
        dataPanels.map((panel) => ({
            ...panel,
            isOpen: panel.isOpen && !floatingSet.has(panel.id),
        }))
    ), [dataPanels, floatingSet])

    const allDockPanels = useMemo<PanelDefinition[]>(() => (
        allRightPanels.map((panel) => ({
            ...panel,
            isOpen: panel.isOpen && !floatingSet.has(panel.id),
        }))
    ), [allRightPanels, floatingSet])

    const hasContextPanels = useMemo(() => contextDockPanels.some((panel) => panel.isOpen), [contextDockPanels])
    const hasDataPanels = useMemo(() => dataDockPanels.some((panel) => panel.isOpen), [dataDockPanels])
    const hasRightZone = hasContextPanels || hasDataPanels
    const [rightZoneSplitMode, setRightZoneSplitMode] = useState<RightZoneSplitMode>('vertical')
    const [rightZoneHeight, setRightZoneHeight] = useState(0)
    const shouldExpandSidebar = props.sidebarOpen && !props.viewportPanelOpen && !showLeftChat && !hasRightZone
    const shouldExpandLeftChat = showLeftChat && !props.viewportPanelOpen && !hasRightZone
    const shouldExpandRightZone = hasRightZone && !props.viewportPanelOpen
    const shouldUseViewportFullscreen = workspaceLayoutMode === 'dock' && viewportFullscreen && props.viewportPanelOpen

    const floatingOpenPanels = useMemo(() => {
        return floatingPanelIds
            .map((panelId) => rightPanelById.get(panelId))
            .filter((panel): panel is PanelDefinition => Boolean(panel && panel.isOpen))
            .sort((a, b) => (floatingLayouts[a.id]?.z ?? 0) - (floatingLayouts[b.id]?.z ?? 0))
    }, [floatingLayouts, floatingPanelIds, rightPanelById])

    const floatingContentById = useMemo(() => {
        const map = new Map<string, ReactNode>()
        floatingOpenPanels.forEach((panel) => {
            map.set(panel.id, resolvePanelContent(panel))
        })
        return map
    }, [floatingOpenPanels])

    const tabbedContentById = useMemo(() => {
        const map = new Map<string, ReactNode>()
        allDockPanels.forEach((panel) => {
            map.set(panel.id, resolvePanelContent(panel, { embeddedInTabbedPanel: panelLayoutMode === 'tabs' }))
        })
        return map
    }, [allDockPanels, panelLayoutMode])

    const applySidebarWidth = useCallback((next: number) => {
        sidebarWidthRef.current = next
        layoutRef.current?.style.setProperty('--layout-sidebar-width', `${next}px`)
    }, [])

    const applyLeftChatWidth = useCallback((next: number) => {
        leftChatWidthRef.current = next
        layoutRef.current?.style.setProperty('--layout-left-chat-width', `${next}px`)
    }, [])

    const applyRightZoneWidth = useCallback((next: number) => {
        rightZoneWidthRef.current = next
        layoutRef.current?.style.setProperty('--layout-right-width', `${next}px`)
    }, [])

    const syncViewportWidthCache = useCallback((target?: HTMLDivElement | null): number => {
        if (!props.viewportPanelOpen) {
            viewportWidthRef.current = null
            return Number.POSITIVE_INFINITY
        }
        const node = target ?? viewportPanelRef.current
        if (!node) return viewportWidthRef.current ?? Number.POSITIVE_INFINITY
        const width = node.getBoundingClientRect().width
        if (Number.isFinite(width) && width > 0) {
            viewportWidthRef.current = width
        }
        return viewportWidthRef.current ?? Number.POSITIVE_INFINITY
    }, [props.viewportPanelOpen])

    const readViewportWidth = useCallback((preferCached = false): number => {
        if (!props.viewportPanelOpen) return Number.POSITIVE_INFINITY
        if (preferCached) {
            const cachedWidth = viewportWidthRef.current
            if (typeof cachedWidth === 'number' && Number.isFinite(cachedWidth)) {
                return cachedWidth
            }
        }
        return syncViewportWidthCache()
    }, [props.viewportPanelOpen, syncViewportWidthCache])

    const readViewportMetrics = useCallback((): ViewportMetrics | null => {
        const node = viewportPanelRef.current
        if (!node) return null
        const rect = node.getBoundingClientRect()
        return {
            width: rect.width,
            height: rect.height,
            left: rect.left,
            top: rect.top,
        }
    }, [])

    const clampFloatingLayoutToViewport = useCallback((layout: FloatingPaletteLayout, metrics: ViewportMetrics | null): FloatingPaletteLayout => {
        if (!metrics) return layout

        const maxWidth = Math.max(MIN_FLOATING_WIDTH, metrics.width - FLOATING_EDGE_PADDING * 2)
        const maxHeight = Math.max(MIN_FLOATING_HEIGHT, metrics.height - FLOATING_EDGE_PADDING * 2)

        const width = clamp(layout.width, MIN_FLOATING_WIDTH, maxWidth)
        const height = clamp(layout.height, MIN_FLOATING_HEIGHT, maxHeight)

        const maxX = Math.max(FLOATING_EDGE_PADDING, metrics.width - width - FLOATING_EDGE_PADDING)
        const maxY = Math.max(FLOATING_EDGE_PADDING, metrics.height - height - FLOATING_EDGE_PADDING)

        return {
            ...layout,
            width,
            height,
            x: clamp(layout.x, FLOATING_EDGE_PADDING, maxX),
            y: clamp(layout.y, FLOATING_EDGE_PADDING, maxY),
        }
    }, [])

    const createInitialFloatingLayout = useCallback((anchor?: { x: number; y: number }): FloatingPaletteLayout => {
        const metrics = readViewportMetrics()
        const width = metrics
            ? clamp(Math.round(metrics.width * 0.44), MIN_FLOATING_WIDTH, Math.max(MIN_FLOATING_WIDTH, metrics.width - FLOATING_EDGE_PADDING * 2))
            : 460
        const height = metrics
            ? clamp(Math.round(metrics.height * 0.62), MIN_FLOATING_HEIGHT, Math.max(MIN_FLOATING_HEIGHT, metrics.height - FLOATING_EDGE_PADDING * 2))
            : 420

        let x = FLOATING_EDGE_PADDING * 2
        let y = FLOATING_EDGE_PADDING * 2

        if (metrics && anchor) {
            const relativeX = anchor.x - metrics.left - Math.round(width * 0.45)
            const relativeY = anchor.y - metrics.top - 24
            x = relativeX
            y = relativeY
        }

        return clampFloatingLayoutToViewport(
            {
                x,
                y,
                width,
                height,
                z: floatingZRef.current,
            },
            metrics
        )
    }, [clampFloatingLayoutToViewport, readViewportMetrics])

    const clampGrowthByCenterWidth = useCallback((current: number, proposed: number): number => {
        const growth = proposed - current
        if (growth <= 0) return proposed
        // During active drag we prefer the cached viewport width so we do not
        // force synchronous layout on every resize frame after width writes.
        const viewportWidth = readViewportWidth(true)
        if (!Number.isFinite(viewportWidth)) return proposed
        const allowedGrowth = Math.max(0, viewportWidth - MIN_CENTER_WIDTH)
        return current + Math.min(growth, allowedGrowth)
    }, [readViewportWidth])

    const persistCurrentLayoutWidths = useCallback(() => {
        persistLayoutWidths({
            sidebarWidth: sidebarWidthRef.current,
            leftChatWidth: leftChatWidthRef.current,
            rightZoneWidth: rightZoneWidthRef.current,
        })
    }, [])

    const beginLayoutResize = useCallback(() => {
        resizeSessionCountRef.current += 1
        if (resizeSessionCountRef.current > 1) return
        setIsLayoutResizing(true)
        layoutRef.current?.setAttribute(LAYOUT_RESIZING_ATTR, 'true')
        document.documentElement.setAttribute(LAYOUT_RESIZING_ATTR, 'true')
    }, [])

    const endLayoutResize = useCallback(() => {
        if (resizeSessionCountRef.current === 0) return
        resizeSessionCountRef.current -= 1
        if (resizeSessionCountRef.current > 0) return
        setIsLayoutResizing(false)
        layoutRef.current?.removeAttribute(LAYOUT_RESIZING_ATTR)
        document.documentElement.removeAttribute(LAYOUT_RESIZING_ATTR)
    }, [])

    const rebalanceWidthsForViewport = useCallback(() => {
        if (!props.viewportPanelOpen) return
        const viewportWidth = readViewportWidth()
        if (!Number.isFinite(viewportWidth) || viewportWidth >= MIN_CENTER_WIDTH) return

        let deficit = MIN_CENTER_WIDTH - viewportWidth

        const reduceWidth = (
            current: number,
            min: number,
            apply: (next: number) => void
        ): void => {
            if (deficit <= 0) return
            const reducible = Math.max(0, current - min)
            if (reducible <= 0) return
            const reduceBy = Math.min(deficit, reducible)
            apply(current - reduceBy)
            deficit -= reduceBy
        }

        if (hasRightZone) {
            reduceWidth(rightZoneWidthRef.current, MIN_RIGHT_ZONE_WIDTH, applyRightZoneWidth)
        }
        if (showLeftChat) {
            reduceWidth(leftChatWidthRef.current, MIN_CHAT_WIDTH, applyLeftChatWidth)
        }
        if (props.sidebarOpen) {
            reduceWidth(sidebarWidthRef.current, MIN_SIDEBAR_WIDTH, applySidebarWidth)
        }
    }, [
        props.viewportPanelOpen,
        props.sidebarOpen,
        hasRightZone,
        showLeftChat,
        readViewportWidth,
        applyRightZoneWidth,
        applyLeftChatWidth,
        applySidebarWidth,
    ])

    const handleSidebarResize = useCallback((delta: number) => {
        const current = sidebarWidthRef.current
        let next = clamp(current + delta, MIN_SIDEBAR_WIDTH, MAX_SIDEBAR_WIDTH)
        next = clampGrowthByCenterWidth(current, next)
        if (next === current) return
        applySidebarWidth(next)
    }, [applySidebarWidth, clampGrowthByCenterWidth])

    const handleLeftChatResize = useCallback((delta: number) => {
        const current = leftChatWidthRef.current
        let next = clamp(current + delta, MIN_CHAT_WIDTH, MAX_CHAT_WIDTH)
        next = clampGrowthByCenterWidth(current, next)
        if (next === current) return
        applyLeftChatWidth(next)
    }, [applyLeftChatWidth, clampGrowthByCenterWidth])

    const handleRightZoneResizeDelta = useCallback((delta: number) => {
        const current = rightZoneWidthRef.current
        let next = clamp(current - delta, MIN_RIGHT_ZONE_WIDTH, MAX_RIGHT_ZONE_WIDTH)
        next = clampGrowthByCenterWidth(current, next)
        if (next === current) return
        applyRightZoneWidth(next)
    }, [applyRightZoneWidth, clampGrowthByCenterWidth])

    const commitSidebarWidth = useCallback(() => {
        setSidebarWidth((prev) => (prev === sidebarWidthRef.current ? prev : sidebarWidthRef.current))
        persistCurrentLayoutWidths()
    }, [persistCurrentLayoutWidths])

    const commitLeftChatWidth = useCallback(() => {
        setLeftChatWidth((prev) => (prev === leftChatWidthRef.current ? prev : leftChatWidthRef.current))
        persistCurrentLayoutWidths()
    }, [persistCurrentLayoutWidths])

    const commitRightZoneWidth = useCallback(() => {
        setRightZoneWidth((prev) => (prev === rightZoneWidthRef.current ? prev : rightZoneWidthRef.current))
        persistCurrentLayoutWidths()
    }, [persistCurrentLayoutWidths])

    const handleSidebarResizeEnd = useCallback(() => {
        commitSidebarWidth()
        endLayoutResize()
    }, [commitSidebarWidth, endLayoutResize])

    const handleLeftChatResizeEnd = useCallback(() => {
        commitLeftChatWidth()
        endLayoutResize()
    }, [commitLeftChatWidth, endLayoutResize])

    const handleRightZoneResizeEnd = useCallback(() => {
        commitRightZoneWidth()
        endLayoutResize()
    }, [commitRightZoneWidth, endLayoutResize])

    const handleUndockPanel = useCallback((panelId: string, anchor: { x: number; y: number }) => {
        const panel = rightPanelById.get(panelId)
        if (!panel?.isOpen) return

        setFloatingPanelIds((prev) => (prev.includes(panelId) ? prev : [...prev, panelId]))
        setFloatingLayouts((prev) => {
            const nextZ = ++floatingZRef.current
            const existing = prev[panelId]
            if (existing) {
                return {
                    ...prev,
                    [panelId]: {
                        ...existing,
                        z: nextZ,
                    },
                }
            }

            const base = createInitialFloatingLayout(anchor)
            return {
                ...prev,
                [panelId]: {
                    ...base,
                    z: nextZ,
                },
            }
        })
    }, [createInitialFloatingLayout, rightPanelById])

    useEffect(() => {
        if (workspaceLayoutMode !== 'dock' || !props.viewportPanelOpen || blockingSurfaceOpen) return
        // The visible viewport is portaled out of MainLayout; claim drops at its
        // actual DOM owner, before viewport file/project drop handlers consume them.
        const surface = dockOverlayHost?.parentElement ?? viewportPanelRef.current
        if (!surface) return
        const isAvailable = () => surface.getAttribute('data-global-viewport-interaction') !== 'blocked'
        const onDragOver = (event: DragEvent) => {
            if (!isAvailable() || !hasSidebarViewDrag(event.dataTransfer)) return
            event.preventDefault()
            event.stopPropagation()
            if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy'
        }
        const onDrop = (event: DragEvent) => {
            if (!isAvailable()) return
            const view = readSidebarViewDrag(event.dataTransfer)
            if (!view) return
            event.preventDefault()
            event.stopPropagation()
            const id = sidebarPanelId(view)
            const initial = createInitialFloatingLayout({ x: event.clientX, y: event.clientY })
            initial.width = Math.min(initial.width, 420)
            setFloatingPanelIds(prev => prev.includes(id) ? prev : [...prev, id])
            setFloatingLayouts(prev => ({ ...prev, [id]: clampFloatingLayoutToViewport({
                ...initial, ...prev[id], x: initial.x, y: initial.y, z: ++floatingZRef.current,
            }, readViewportMetrics()) }))
        }
        surface.addEventListener('dragover', onDragOver, true)
        surface.addEventListener('drop', onDrop, true)
        return () => {
            surface.removeEventListener('dragover', onDragOver, true)
            surface.removeEventListener('drop', onDrop, true)
        }
    }, [blockingSurfaceOpen, clampFloatingLayoutToViewport, createInitialFloatingLayout, dockOverlayHost, props.viewportPanelOpen, readViewportMetrics, workspaceLayoutMode])

    const focusFloatingPanel = useCallback((panelId: string) => {
        setFloatingLayouts((prev) => {
            const current = prev[panelId]
            if (!current) return prev
            const nextZ = ++floatingZRef.current
            if (current.z === nextZ) return prev
            return {
                ...prev,
                [panelId]: {
                    ...current,
                    z: nextZ,
                },
            }
        })
    }, [])

    const updateFloatingLayout = useCallback((panelId: string, next: FloatingPaletteLayout) => {
        const metrics = readViewportMetrics()
        setFloatingLayouts((prev) => {
            const current = prev[panelId]
            if (!current) return prev
            const clamped = clampFloatingLayoutToViewport(
                {
                    ...next,
                    z: current.z,
                },
                metrics
            )
            if (
                clamped.x === current.x
                && clamped.y === current.y
                && clamped.width === current.width
                && clamped.height === current.height
                && clamped.z === current.z
            ) {
                return prev
            }
            return {
                ...prev,
                [panelId]: clamped,
            }
        })
    }, [clampFloatingLayoutToViewport, readViewportMetrics])

    const dockFloatingPanel = useCallback((panelId: string) => {
        const view = sidebarViewForPanel(panelId)
        const state = useStore.getState()
        if (view && (state.activeSidebarView !== view || !state.sidebarOpen)) {
            state.setActiveSidebarView(view)
        }
        setFloatingPanelIds((prev) => prev.filter((id) => id !== panelId))
    }, [])

    const closeFloatingPanel = useCallback((panelId: string) => {
        const panel = rightPanelById.get(panelId)
        panel?.onClose?.()
        setFloatingPanelIds((prev) => prev.filter((id) => id !== panelId))
    }, [rightPanelById])

    useEffect(() => {
        if (!viewportFullscreen) return
        if (workspaceLayoutMode !== 'dock' || !props.viewportPanelOpen) {
            closeViewportFullscreen()
        }
    }, [closeViewportFullscreen, props.viewportPanelOpen, viewportFullscreen, workspaceLayoutMode])

    useEffect(() => {
        const openPanelIds = new Set([
            ...allRightPanels.filter((panel) => panel.isOpen).map((panel) => panel.id),
            ...SIDEBAR_DRAG_VIEWS.map(sidebarPanelId),
        ])
        setFloatingPanelIds((prev) => {
            const filtered = prev.filter((panelId) => openPanelIds.has(panelId))
            if (!props.viewportPanelOpen && filtered.length > 0) return []
            return filtered
        })
        setFloatingLayouts((prev) => {
            const next: Record<string, FloatingPaletteLayout> = {}
            let changed = false
            Object.entries(prev).forEach(([panelId, layout]) => {
                if (!openPanelIds.has(panelId)) {
                    changed = true
                    return
                }
                next[panelId] = layout
            })
            return changed ? next : prev
        })
    }, [allRightPanels, props.viewportPanelOpen])

    useEffect(() => {
        if (floatingPanelIds.length === 0) return
        const node = viewportPanelRef.current
        if (!node) return

        let rafId = 0
        const scheduleClamp = () => {
            cancelAnimationFrame(rafId)
            rafId = requestAnimationFrame(() => {
                rafId = 0
                const metrics = readViewportMetrics()
                setFloatingLayouts((prev) => {
                    let changed = false
                    const next: Record<string, FloatingPaletteLayout> = { ...prev }
                    floatingPanelIds.forEach((panelId) => {
                        const current = prev[panelId]
                        if (!current) return
                        const clamped = clampFloatingLayoutToViewport(current, metrics)
                        if (
                            clamped.x !== current.x
                            || clamped.y !== current.y
                            || clamped.width !== current.width
                            || clamped.height !== current.height
                        ) {
                            next[panelId] = clamped
                            changed = true
                        }
                    })
                    return changed ? next : prev
                })
            })
        }

        const observer = new ResizeObserver(scheduleClamp)
        observer.observe(node)
        window.addEventListener('resize', scheduleClamp, { passive: true })

        return () => {
            cancelAnimationFrame(rafId)
            observer.disconnect()
            window.removeEventListener('resize', scheduleClamp)
        }
    }, [clampFloatingLayoutToViewport, floatingPanelIds, readViewportMetrics])

    useEffect(() => {
        applySidebarWidth(sidebarWidthRef.current)
        applyLeftChatWidth(leftChatWidthRef.current)
        applyRightZoneWidth(rightZoneWidthRef.current)
        return () => {
            document.documentElement.removeAttribute(LAYOUT_RESIZING_ATTR)
        }
    }, [applySidebarWidth, applyLeftChatWidth, applyRightZoneWidth])

    useEffect(() => {
        if (!props.viewportPanelOpen) {
            viewportWidthRef.current = null
            return
        }

        const node = viewportPanelRef.current
        if (!node) return

        let rafId = 0
        const updateCachedWidth = (nextWidth?: number) => {
            if (typeof nextWidth === 'number' && Number.isFinite(nextWidth) && nextWidth > 0) {
                viewportWidthRef.current = nextWidth
                return
            }
            syncViewportWidthCache(node)
        }

        updateCachedWidth()

        if (typeof ResizeObserver === 'undefined') {
            const handleWindowResize = () => {
                cancelAnimationFrame(rafId)
                rafId = requestAnimationFrame(() => {
                    updateCachedWidth()
                })
            }
            window.addEventListener('resize', handleWindowResize, { passive: true })
            return () => {
                cancelAnimationFrame(rafId)
                window.removeEventListener('resize', handleWindowResize)
            }
        }

        const observer = new ResizeObserver((entries) => {
            const entry = entries[0]
            const borderBoxSize = Array.isArray(entry?.borderBoxSize)
                ? entry.borderBoxSize[0]
                : entry?.borderBoxSize
            const nextWidth = typeof borderBoxSize?.inlineSize === 'number' && borderBoxSize.inlineSize > 0
                ? borderBoxSize.inlineSize
                : entry?.contentRect.width

            cancelAnimationFrame(rafId)
            rafId = requestAnimationFrame(() => {
                updateCachedWidth(nextWidth)
            })
        })

        observer.observe(node)

        return () => {
            cancelAnimationFrame(rafId)
            observer.disconnect()
        }
    }, [props.viewportPanelOpen, syncViewportWidthCache])

    useEffect(() => {
        const layoutNode = layoutRef.current
        if (!layoutNode) return
        let rafId = 0
        const scheduleRebalance = () => {
            cancelAnimationFrame(rafId)
            rafId = requestAnimationFrame(() => {
                rafId = 0
                rebalanceWidthsForViewport()
            })
        }
        const observer = new ResizeObserver(scheduleRebalance)
        observer.observe(layoutNode)
        window.addEventListener('resize', scheduleRebalance, { passive: true })
        scheduleRebalance()
        return () => {
            cancelAnimationFrame(rafId)
            observer.disconnect()
            window.removeEventListener('resize', scheduleRebalance)
        }
    }, [rebalanceWidthsForViewport])

    useEffect(() => {
        const rafId = requestAnimationFrame(rebalanceWidthsForViewport)
        return () => cancelAnimationFrame(rafId)
    }, [
        rebalanceWidthsForViewport,
        props.sidebarOpen,
        props.viewportPanelOpen,
        props.chatPanelOpen,
        props.propertiesPanelOpen,
        props.triggerPanelOpen,
        props.debugPanelOpen,
        props.mcpPanelOpen,
        chatPanelDock,
        floatingPanelIds,
    ])

    useEffect(() => {
        const supportsGroupedSplitLayout = panelLayoutMode === 'split' && hasContextPanels && hasDataPanels
        if (!supportsGroupedSplitLayout) {
            setRightZoneSplitMode('vertical')
            setRightZoneHeight(0)
            return
        }

        const node = rightZoneRef.current
        if (!node) return

        let rafId = 0
        const syncRightZoneSplitMode = () => {
            cancelAnimationFrame(rafId)
            rafId = requestAnimationFrame(() => {
                rafId = 0
                const rect = node.getBoundingClientRect()
                const nextMode = resolveRightZoneSplitMode({
                    width: rect.width,
                    height: rect.height,
                    hasContextPanels,
                    hasDataPanels,
                })
                setRightZoneHeight((prev) => (prev === rect.height ? prev : rect.height))
                setRightZoneSplitMode((prev) => (prev === nextMode ? prev : nextMode))
            })
        }

        const observer = new ResizeObserver(syncRightZoneSplitMode)
        observer.observe(node)
        window.addEventListener('resize', syncRightZoneSplitMode, { passive: true })
        syncRightZoneSplitMode()

        return () => {
            cancelAnimationFrame(rafId)
            observer.disconnect()
            window.removeEventListener('resize', syncRightZoneSplitMode)
        }
    }, [hasContextPanels, hasDataPanels, panelLayoutMode])

    const noopResize = useCallback(() => {
        // RightPanelContainer expandToFill mode in fixed right zone.
    }, [])

    const rightZoneVerticalFlex = useMemo(() => {
        if (panelLayoutMode !== 'split' || !hasContextPanels || !hasDataPanels || rightZoneSplitMode !== 'vertical') {
            return { context: undefined, data: undefined } as const
        }
        const weights = resolveRightZoneVerticalFlex(rightZoneHeight)
        return {
            context: { flex: `${weights.context} 1 0%` },
            data: { flex: `${weights.data} 1 0%` },
        } as const
    }, [hasContextPanels, hasDataPanels, panelLayoutMode, rightZoneHeight, rightZoneSplitMode])

    const floatingLayer = (
        <div className="floating-palette-layer" aria-hidden={floatingOpenPanels.length === 0}>
            {floatingOpenPanels.map((panel) => {
                const layout = floatingLayouts[panel.id]
                if (!layout) return null
                return (
                    <FloatingPalette
                        key={panel.id}
                        id={panel.id}
                        icon={panel.icon}
                        title={panel.title}
                        layout={layout}
                        boundsRef={viewportPanelRef}
                        minWidth={MIN_FLOATING_WIDTH}
                        minHeight={MIN_FLOATING_HEIGHT}
                        interactionLocked={isLayoutResizing}
                        onFocus={focusFloatingPanel}
                        onDock={dockFloatingPanel}
                        onClose={closeFloatingPanel}
                        onLayoutChange={updateFloatingLayout}
                    >
                        {floatingContentById.get(panel.id) ?? resolvePanelContent(panel)}
                    </FloatingPalette>
                )
            })}
        </div>
    )

    if (workspaceLayoutMode === 'canvas') {
        return (
            <Suspense fallback={<div className="main-layout-solid flex-1 min-h-0 bg-ide-bg" data-workspace-canvas-loading="true" />}>
                <LazyWorkspaceCanvas
                    activityBar={props.activityBar}
                    viewport={props.viewport}
                    triggerPanel={props.triggerPanel}
                    debugPanel={props.debugPanel}
                    mcpPanel={props.mcpPanel}
                    interactionLocked={isLayoutResizing}
                />
            </Suspense>
        )
    }

    if (shouldUseViewportFullscreen) {
        return (
            <div
                ref={layoutRef}
                className="main-layout-solid flex-1 min-h-0 overflow-hidden bg-ide-bg text-ide-text"
                data-main-layout="true"
                data-viewport-fullscreen="true"
            >
                <div className="h-full w-full flex min-h-0">
                    <div
                        ref={setViewportPanelHostRef}
                        data-bento-region="viewport-fullscreen"
                        className="layout-zone-surface flex-1 min-w-0 canvas-shell panel-theme-stable viewport-shell-stable overflow-hidden relative"
                    >
                        {dockOverlayHost ? createPortal(floatingLayer, dockOverlayHost) : floatingLayer}
                    </div>
                </div>
            </div>
        )
    }

    return (
        <div
            ref={layoutRef}
            className="main-layout-solid flex-1 min-h-0 overflow-hidden bg-ide-bg text-ide-text"
            data-main-layout="true"
            data-viewport-fullscreen="false"
        >
            <div className="relative h-full w-full flex min-h-0 gap-2 p-2">
                {props.activityBar ? (
                    <ActivityBarHost
                        mode="pinned"
                        interactionLocked={isLayoutResizing}
                    >
                        {props.activityBar}
                    </ActivityBarHost>
                ) : null}

                <div
                    data-bento-region="sidebar"
                    hidden={!props.sidebarOpen}
                    aria-hidden={!props.sidebarOpen}
                    className={`layout-zone-surface ${props.sidebarOpen && shouldExpandSidebar ? 'flex-1 min-w-0' : 'shrink-0'} overflow-visible`}
                    style={
                        props.sidebarOpen
                            ? shouldExpandSidebar
                                ? { pointerEvents: isLayoutResizing ? 'none' : 'auto' }
                                : { width: `var(--layout-sidebar-width, ${sidebarWidth}px)`, pointerEvents: isLayoutResizing ? 'none' : 'auto' }
                            : undefined
                    }
                >
                    {props.sidebar}
                </div>
                {props.sidebarOpen && !shouldExpandSidebar && (
                    <Resizer
                        direction="horizontal"
                        onResize={handleSidebarResize}
                        onResizeStart={beginLayoutResize}
                        onResizeEnd={handleSidebarResizeEnd}
                        resizeTarget="none"
                        className="resizer-split-left"
                    />
                )}

                {showLeftChat && (
                    <>
                        <div
                            data-bento-region="panel-chat-left"
                            className={`layout-zone-surface ${shouldExpandLeftChat ? 'flex-1 min-w-0' : 'shrink-0'} overflow-visible`}
                            style={
                                shouldExpandLeftChat
                                    ? { pointerEvents: isLayoutResizing ? 'none' : 'auto' }
                                    : { width: `var(--layout-left-chat-width, ${leftChatWidth}px)`, pointerEvents: isLayoutResizing ? 'none' : 'auto' }
                            }
                        >
                            {leftChatContent}
                        </div>
                        {!shouldExpandLeftChat && (
                            <Resizer
                                direction="horizontal"
                                onResize={handleLeftChatResize}
                                onResizeStart={beginLayoutResize}
                                onResizeEnd={handleLeftChatResizeEnd}
                                resizeTarget="none"
                                className="resizer-split-left"
                            />
                        )}
                    </>
                )}

                {props.viewportPanelOpen && (
                    <div
                        ref={setViewportPanelHostRef}
                        data-bento-region="canvas"
                        className="layout-zone-surface flex-1 min-w-0 canvas-shell panel-theme-stable viewport-shell-stable overflow-hidden relative"
                    >
                        {dockOverlayHost ? createPortal(floatingLayer, dockOverlayHost) : floatingLayer}
                    </div>
                )}

                {hasRightZone && (
                    <>
                        {props.viewportPanelOpen && (
                            <Resizer
                                direction="horizontal"
                                onResize={handleRightZoneResizeDelta}
                                onResizeStart={beginLayoutResize}
                                onResizeEnd={handleRightZoneResizeEnd}
                                resizeTarget="none"
                                className="resizer-split-right"
                            />
                        )}

                        <div
                            ref={rightZoneRef}
                            className={`${shouldExpandRightZone ? 'flex-1 min-w-0' : 'shrink-0'} min-h-0 flex gap-2 ${
                                panelLayoutMode === 'split' && hasContextPanels && hasDataPanels
                                    ? (rightZoneSplitMode === 'horizontal' ? 'flex-row items-stretch' : 'flex-col')
                                    : 'flex-col'
                            }`}
                            style={shouldExpandRightZone ? undefined : { width: `var(--layout-right-width, ${rightZoneWidth}px)` }}
                            data-right-zone-layout={panelLayoutMode}
                            data-right-zone-split={rightZoneSplitMode}
                        >
                            {panelLayoutMode === 'tabs' ? (
                                <div className="flex-1 min-w-0 min-h-0">
                                    <RightPanelContainer
                                        panels={allDockPanels.map((panel) => ({
                                            ...panel,
                                            content: tabbedContentById.get(panel.id) ?? panel.content,
                                        }))}
                                        width={rightZoneWidth}
                                        onResizeDelta={noopResize}
                                        expandToFill
                                        interactionLocked={isLayoutResizing}
                                        onTabTearOff={handleUndockPanel}
                                        containerClassName="right-zone-group right-zone-group--tabs"
                                    />
                                </div>
                            ) : (
                                <>
                                    {hasContextPanels && (
                                        <div className="flex-1 min-w-0 min-h-0" style={rightZoneVerticalFlex.context}>
                                            <RightPanelContainer
                                                panels={contextDockPanels}
                                                width={rightZoneWidth}
                                                onResizeDelta={noopResize}
                                                expandToFill
                                                interactionLocked={isLayoutResizing}
                                                onTabTearOff={handleUndockPanel}
                                                containerClassName="right-zone-group right-zone-group--context"
                                            />
                                        </div>
                                    )}

                                    {hasDataPanels && (
                                        <div className="flex-1 min-w-0 min-h-0" style={rightZoneVerticalFlex.data}>
                                            <RightPanelContainer
                                                panels={dataDockPanels}
                                                width={rightZoneWidth}
                                                onResizeDelta={noopResize}
                                                expandToFill
                                                interactionLocked={isLayoutResizing}
                                                onTabTearOff={handleUndockPanel}
                                                containerClassName="right-zone-group right-zone-group--data"
                                            />
                                        </div>
                                    )}
                                </>
                            )}
                        </div>
                    </>
                )}
            </div>
        </div>
    )
})

export default MainLayout
