import React, {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ErrorInfo,
  type ReactNode,
} from 'react'
import { flushSync } from 'react-dom'
import { Bug, Copy, FolderOpen, FolderTree, Grid3x3, Image as ImageIcon, Maximize2, MessageSquarePlus, Minimize2, Minus, MoreHorizontal, Pencil, Plug, Plus, RotateCcw, Save, Search, SearchCode, Server, Trash2, Unlink, UserRound, X, Zap } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import { FloatingPalette, type FloatingPaletteLayout } from './FloatingPalette'
import ActivityBarHost from '../shell/ActivityBarHost'
import { hasSidebarViewDrag, readSidebarViewDrag } from '../sidebar/sidebarViewDrag'
import { SideBarViewContainer, type SidebarViewId as ExplorerViewId } from '../sidebar/SideBarViewContainer'
import { generateClientSessionId } from '../chat/core/helpers/sessionRuntime'
import {
  buildSessionSubscriptionIndex,
  getActivityBarChatSubscriptionGroups,
  getOrderedChatSubscriptions,
  getSessionSubscriptionTone,
  resolveSessionSubscription,
  type SessionSubscriptionDisplayStatus,
  type SessionSubscriptionSourceKind,
} from '../chat/utils/sessionSubscriptions'
import CanvasAIChatWindow from './CanvasAIChatWindow'

import AIIdentityAvatar from '../ui/AIIdentityAvatar'
import { WorkspaceCanvasBackdrop } from './canvasBackdrop/WorkspaceCanvasBackdrop'
import {
  snapCanvasCoordinateToDevicePixel,
  snapCanvasViewToDevicePixels,
} from './canvasBackdrop/dotGridRenderer'
import { MediaNodeContent } from './canvasMedia/MediaNodeContent'
import { MediaObjectToolbar } from './canvasMedia/MediaObjectToolbar'
import { copyCanvasImage } from './canvasMedia/mediaActions'
import { useCanvasMediaIngestion, extractCanvasClipboardFiles, hasCanvasFilePayload, type CanvasMediaSpawnRequest } from './canvasMedia/useCanvasMediaIngestion'
import {
  buildIntelligenceCategoryPresentation,
  compareIntelligenceCategoryAffinity,
  type IntelligenceCategoryPresentation,
} from '../ai-instances/categoryVisuals'
import { buildCanvasViewportScopeKey, normalizeCanvasBindMode, type CanvasBindMode } from '../viewport/canvasBinding'
import {
  CANVAS_WORKSPACE_ID,
  DEFAULT_VIEW,
  MAX_SCALE,
  MIN_SCALE,
  WINDOW_DEFAULTS,
  clamp,
  cloneCanvasEdge,
  cloneCanvasNode,
  cloneCanvasViewState,
  getNodeDefaultSize,
  getNodeRole,
  getWindowMinimums,
  getWindowTitle,
  isCanvasEdgeContextRelation,
  isCanvasEdgeSourceNode,
  isCanvasEdgeViewportOpenRelation,
  isEntityNode,
  isFiniteNumber,
  isInstrumentNode,
  isValidCanvasEdge,
  isValidCanvasNode,
  isViewportNode,
  isViewportOpenSourceNode,
  normalizeBoolean,
  normalizeNodeLayout,
  normalizeText,
  resolveNodeBindMode,
  resolveNodeTargetAiId,
  snapNodeLayoutToDefaultSize,
  type CanvasBindingEdge,
  type CanvasEdgeRelation,
  type CanvasNodeRole,
  type CanvasViewState,
  type CanvasWindowNode,
  type CanvasWindowType,
  type WorkspaceDocument,
} from './canvasWorkspace/canvasWorkspaceModel'
import {
  createWorkspaceCanvasBootstrap,
  type WorkspaceCanvasBootstrap,
} from './canvasWorkspace/workspaceSnapshotStorage'
import {
  useCanvasWorkspaceLifecycle,
  type CanvasWorkspaceGraphReplaceReason,
} from './canvasWorkspace/useCanvasWorkspaceLifecycle'
import { resolveViewportScope, type NormalizedViewportScope } from '../chat/core/viewportScope'
import { ViewportLocalProvider } from '../viewport/ViewportLocalProvider'

import { VIEWPORT_SHELL_ROLE_ORDER } from '../viewport/viewportShellRoles'
import useStore from '../../stores/useStore'
import { useTranslation, type UseTranslationReturn } from '../../locales'
import type { CanvasChatOpenRequest, CanvasSidebarOpenRequest } from '../../stores/uiStore'
import { emitCanvasSyncOperation } from '../../services/canvasSyncMiddleware'
import { startCanvasNodeInteractionFastPath } from '../../utils/canvasNodeInteractionFastPath'
import { scheduleAfterNextPaint, schedulePostPaintIdle } from '../../utils/postPaintIdle'
import { hasActiveTextSelection, isEditableTarget } from '../../utils/clipboardShortcutGuard'

interface WorkspaceCanvasProps {
  activityBar: ReactNode
  viewport: ReactNode
  triggerPanel: ReactNode
  debugPanel: ReactNode
  mcpPanel: ReactNode
  interactionLocked?: boolean
}

interface PendingEdgeLink {
  sourceId: string
  pointerX: number
  pointerY: number
}

interface ResolvedAIContext {
  bindMode: CanvasBindMode
  aiId?: string
  aiName?: string
  profileImageUrl?: string
  visualIdentity?: unknown
}

interface CanvasCategoryEdgeStyle {
  stroke: string
  strokeWidth: number
  strokeOpacity: number
  strokeDasharray?: string
}

const CANVAS_EDGE_STROKE_VIEWPORT = 'color-mix(in oklab, var(--accent-primary) 80%, transparent)'
const CANVAS_EDGE_STROKE_STRONG = 'color-mix(in oklab, var(--accent-primary) 82%, var(--text-primary) 8%)'
const CANVAS_EDGE_STROKE_SOFT = 'color-mix(in oklab, var(--accent-primary) 64%, transparent)'
const CANVAS_EDGE_STROKE_MUTED = 'color-mix(in oklab, var(--accent-primary) 36%, transparent)'
const CANVAS_EDGE_STROKE_NEUTRAL = 'color-mix(in oklab, var(--edge-subtle) 78%, transparent)'

const ACTIVE_CANVAS_CHAT_RUNTIME_STATUSES = new Set<SessionSubscriptionDisplayStatus>([
  'pending',
  'streaming',
  'hitl',
])

interface CanvasCategoryClusterOverlay {
  id: string
  left: number
  top: number
  width: number
  height: number
  presentation: IntelligenceCategoryPresentation
}

interface ResolvedViewportTarget {
  canvasNodeId: string
  bindMode: CanvasBindMode
  aiId?: string
  aiName?: string
  scopeKey?: string
}

interface CanvasViewportOpenTarget {
  viewportNodeId: string
  viewportScope: NormalizedViewportScope
}

interface ViewportSize {
  width: number
  height: number
}

interface CanvasContextMenuState {
  x: number
  y: number
  anchor: { x: number; y: number }
}

interface NodeContextMenuState {
  nodeId: string
  x: number
  y: number
}

interface EdgeContextMenuState {
  edgeId: string
  x: number
  y: number
}

interface CanvasSelectionState {
  kind: 'node' | 'edge'
  id: string
}

type CanvasContextMenuActionId = 'chat' | 'explorer' | 'files' | 'search' | 'viewport' | 'fit' | 'reset'
type CanvasExplorerPaletteViewId = Exclude<ExplorerViewId, 'aiSessions' | 'skillsBoard'>
type NodeContextMenuActionId = 'copy-image' | 'center' | 'reset-size' | 'toggle-collapse' | 'ensure-viewport' | 'disconnect' | 'close'
type EdgeContextMenuActionId = 'focus-source' | 'focus-target' | 'disconnect'

interface CanvasAIInstanceDragPayload {
  type: 'canvas-ai-instance'
  aiInstanceId: string
  aiName?: string
}

interface CanvasNodeErrorBoundaryProps {
  t: UseTranslationReturn['t']
  nodeId: string
  title: string
  children: ReactNode
}

interface CanvasNodeErrorBoundaryState {
  hasError: boolean
  errorMessage: string | null
}

interface HeaderActionsCacheEntry {
  signature: string
  actions: ReactNode
}

const ZOOM_STEP = 0.1
const CANVAS_WHEEL_ZOOM_SENSITIVITY = 0.0015
const NODE_HEADER_WHEEL_RESIZE_SENSITIVITY = 0.0012
const CONTENT_CULL_MARGIN_PX = 180
// Below this zoom heavy panels (chat, explorer…) show a placeholder instead of live DOM. Text is
// ~3px here, so nothing readable is lost, and it caps how many heavy panels mount near MIN_SCALE
// (0.2) where the viewport spans 25x the area. Media and viewport nodes are exempt
// (see `alwaysRenderContent`).
const CONTENT_LOD_MIN_ZOOM = 0.25
const ENABLE_CANVAS_CONTENT_VIRTUALIZATION = true
const ENABLE_CANVAS_CATEGORY_CLUSTER_OVERLAYS = false
// Even a single restored heavy canvas surface can cascade expensive mounts/effects
// (graph viewport, explorer, chat) during a Header-triggered workspace switch.
// Defer heavy content for the first frame whenever at least one such node exists,
// then release restored surfaces one idle turn at a time.
const INITIAL_CANVAS_CONTENT_DEFER_HEAVY_NODE_COUNT = 1
const CANVAS_FOCUS_ANIMATION_MS = 320
const CANVAS_WINDOW_HEADER_HEIGHT_PX = 48
const CANVAS_HANDLE_SIZE_PX = 13
const CANVAS_HANDLE_HALF_PX = CANVAS_HANDLE_SIZE_PX / 2
const CANVAS_HANDLE_EDGE_OFFSET_PX = 7
const CANVAS_INPUT_HANDLE_TOP_PX = 16
const CANVAS_EDGE_DROP_SNAP_RADIUS_PX = 48
const PAN_ACTIVATION_DISTANCE_PX = 6
const CANVAS_VIEWPORT_FULLSCREEN_TOP_INSET_PX = 52
const CANVAS_VIEWPORT_FULLSCREEN_SIDE_INSET_PX = 8
const CANVAS_VIEWPORT_FULLSCREEN_BOTTOM_INSET_PX = 8


const isCanvasBackgroundWheelTarget = (target: EventTarget | null): boolean => {
  const element = target instanceof Element ? target : null
  if (!element) return true
  return !element.closest('[data-layout-interactive], .floating-palette-window, .react-flow')
}
const isCrispScreenSpaceNode = (node: CanvasWindowNode): boolean => (
  isViewportNode(node)
  || node.type === 'explorer'
  || node.type === 'chat'
)
const shouldDeferCanvasNodeContentOnInitialFrame = (node: CanvasWindowNode): boolean => {
  if (isEntityNode(node) && node.data.collapsed === true) return false
  return (
    node.type === 'chat'
    || node.type === 'explorer'
    || node.type === 'files'
    || node.type === 'search'
    || node.type === 'plugins'
    || node.type === 'viewport'
    || node.type === 'trigger'
    || node.type === 'debug'
    || node.type === 'mcp'
  )
}

const shouldDeferCanvasNodeContentAfterSpawn = (node: CanvasWindowNode): boolean => {
  if (isEntityNode(node) && node.data.collapsed === true) return false
  return (
    node.type === 'explorer'
    || node.type === 'files'
    || node.type === 'search'
    || node.type === 'plugins'
    || node.type === 'trigger'
    || node.type === 'debug'
    || node.type === 'mcp'
  )
}
const CANVAS_AI_DRAG_MIME = 'application/x-kait-canvas-ai-instance'

const hasCanvasAIDragPayload = (dataTransfer: DataTransfer): boolean => {
  const types = Array.from(dataTransfer.types || [])
  return types.includes(CANVAS_AI_DRAG_MIME) || types.includes('application/json')
}

const parseCanvasDragPayload = (dataTransfer: DataTransfer): CanvasAIInstanceDragPayload | null => {
  const raw = dataTransfer.getData(CANVAS_AI_DRAG_MIME) || dataTransfer.getData('application/json')
  if (!raw) return null

  try {
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    const source = parsed as Record<string, unknown>

    if (source.type !== 'canvas-ai-instance') return null

    const aiInstanceId = typeof source.aiInstanceId === 'string' ? source.aiInstanceId.trim() : ''
    if (!aiInstanceId) return null

    return {
      type: 'canvas-ai-instance',
      aiInstanceId,
      aiName: typeof source.aiName === 'string' ? source.aiName : undefined,
    }
  } catch {
    return null
  }
}

class CanvasNodeErrorBoundary extends React.Component<CanvasNodeErrorBoundaryProps, CanvasNodeErrorBoundaryState> {
  state: CanvasNodeErrorBoundaryState = {
    hasError: false,
    errorMessage: null,
  }

  static getDerivedStateFromError(error: unknown): CanvasNodeErrorBoundaryState {
    return {
      hasError: true,
      errorMessage: error instanceof Error ? error.message : null,
    }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    console.error('[WorkspaceCanvas] node render error', {
      nodeId: this.props.nodeId,
      title: this.props.title,
      error,
      info,
    })
  }

  private readonly handleRetry = (): void => {
    this.setState({
      hasError: false,
      errorMessage: null,
    })
  }

  render() {
    if (!this.state.hasError) {
      return this.props.children
    }

    const { title, t } = this.props
    return (
      <div className="canvas-node-error p-3" data-layout-interactive>
        <p className="canvas-node-error-title">{t('workspaceCanvas.renderFailed', { title })}</p>
        <p className="canvas-node-error-meta">
          {this.state.errorMessage || t('workspaceCanvas.renderError')}
        </p>
        <button
          type="button"
          className="canvas-node-error-retry"
          onClick={this.handleRetry}
        >
          {t('workspaceCanvas.reloadPanel')}
        </button>
      </div>
    )
  }
}

const isTransientSessionKey = (value: string): boolean => (
  value === 'default'
  || value.startsWith('draft-')
  || value.startsWith('trigger:')
  || value.startsWith('delegation:')
  || value.startsWith('scoped:')
)

const resolveEntityContextForNode = (
  node: CanvasWindowNode,
  options: {
    aiInstances: Array<{
      ai_instance_id: string
      name?: string
      profile_image_url?: string
      visual_identity?: unknown
      category?: string
      tags?: string[]
    }>
    currentAiId?: string
  }
): ResolvedAIContext | null => {
  if (!isEntityNode(node)) return null
  const targetAiId = normalizeText(resolveNodeTargetAiId(node.data))
  const fallbackGlobalAiId = normalizeText(options.currentAiId)
  const bindMode: CanvasBindMode = node.data.bindMode === 'pinned' ? 'pinned' : 'global'
  const effectiveAiId = bindMode === 'pinned'
    ? (targetAiId || fallbackGlobalAiId)
    : (fallbackGlobalAiId || targetAiId)
  const matched = effectiveAiId
    ? options.aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === effectiveAiId)
    : undefined
  return {
    bindMode,
    aiId: effectiveAiId || undefined,
    aiName: normalizeText(node.data.aiName) || normalizeText(matched?.name) || undefined,
    profileImageUrl: normalizeText(matched?.profile_image_url) || undefined,
    visualIdentity: matched?.visual_identity,
  }
}

const getCanvasDevicePixelRatio = (): number => (
  typeof window !== 'undefined'
  && Number.isFinite(window.devicePixelRatio)
  && window.devicePixelRatio > 0
)
  ? window.devicePixelRatio
  : 1

const snapCanvasPixel = (value: number): number => (
  snapCanvasCoordinateToDevicePixel(value, getCanvasDevicePixelRatio())
)

const resolveCanvasVisualView = (view: CanvasViewState): CanvasViewState => (
  snapCanvasViewToDevicePixels(view, getCanvasDevicePixelRatio())
)

const formatCanvasStageTransform = (view: CanvasViewState): string => {
  const visualView = resolveCanvasVisualView(view)
  return `translate(${visualView.x}px, ${visualView.y}px) scale(${visualView.scale})`
}

const formatCanvasPanOffsetTransform = (nextView: CanvasViewState, baseView: CanvasViewState): string => {
  const visualView = resolveCanvasVisualView(nextView)
  const visualBaseView = resolveCanvasVisualView(baseView)
  return `translate(${visualView.x - visualBaseView.x}px, ${visualView.y - visualBaseView.y}px)`
}

const clearElementTransform = (element: HTMLElement | SVGElement | null): void => {
  element?.style.removeProperty('transform')
}

const areCanvasViewStatesEqual = (a: CanvasViewState, b: CanvasViewState): boolean => (
  a.x === b.x
  && a.y === b.y
  && a.scale === b.scale
)

const easeOutCubic = (progress: number): number => 1 - Math.pow(1 - progress, 3)

const buildCenteredCanvasViewForNode = (
  node: CanvasWindowNode,
  viewportSize: ViewportSize,
  currentView: CanvasViewState,
): CanvasViewState => {
  const scale = currentView.scale > 0 ? currentView.scale : 1
  const centerX = node.layout.x + node.layout.width / 2
  const centerY = node.layout.y + node.layout.height / 2
  return {
    x: Math.round(viewportSize.width / 2 - centerX * scale),
    y: Math.round(viewportSize.height / 2 - centerY * scale),
    scale,
  }
}

const getCanvasRuntimeStatusLabel = (status: SessionSubscriptionDisplayStatus): string => {
  switch (status) {
    case 'streaming':
      return 'LIVE'
    case 'hitl':
      return 'HITL'
    case 'completed':
      return 'DONE'
    case 'error':
      return 'ERROR'
    case 'pending':
    case 'idle':
    default:
      return 'PENDING'
  }
}

const getCanvasRuntimeSourceLabel = (sourceKind: SessionSubscriptionSourceKind): string | null => {
  switch (sourceKind) {
    case 'trigger':
      return 'TRIGGER'
    case 'delegation':
      return 'DELEGATION'
    case 'voice':
      return 'VOICE'
    case 'chat':
      return 'CHAT'
    default:
      return null
  }
}

const getCanvasRuntimeToneClasses = (status: SessionSubscriptionDisplayStatus): {
  dot: string
  badge: string
  ring: string
} => {
  switch (getSessionSubscriptionTone(status)) {
    case 'info':
      return {
        dot: 'bg-sky-400',
        badge: 'bg-sky-500/12 text-sky-200 ring-1 ring-sky-500/20',
        ring: 'ring-sky-400/35',
      }
    case 'warning':
      return {
        dot: 'bg-amber-400',
        badge: 'bg-amber-500/14 text-amber-100 ring-1 ring-amber-500/20',
        ring: 'ring-amber-400/35',
      }
    case 'success':
      return {
        dot: 'bg-emerald-400',
        badge: 'bg-emerald-500/12 text-emerald-100 ring-1 ring-emerald-500/20',
        ring: 'ring-emerald-400/35',
      }
    case 'error':
      return {
        dot: 'bg-rose-500',
        badge: 'bg-rose-500/12 text-rose-100 ring-1 ring-rose-500/20',
        ring: 'ring-rose-400/35',
      }
    default:
      return {
        dot: 'bg-ide-muted/70',
        badge: 'bg-ide-bg/70 text-ide-muted ring-1 ring-ide-border/70',
        ring: 'ring-ide-border/70',
      }
  }
}

type CanvasRuntimeDensity = 'minimal' | 'compact' | 'full'

const getCanvasRuntimeDensity = (scale: number): CanvasRuntimeDensity => {
  if (scale < 0.55) return 'minimal'
  if (scale < 0.95) return 'compact'
  return 'full'
}

const getCanvasNodeBounds = (
  sourceNodes: CanvasWindowNode[]
): { minX: number; minY: number; maxX: number; maxY: number } | null => {
  if (sourceNodes.length === 0) return null

  let minX = Number.POSITIVE_INFINITY
  let minY = Number.POSITIVE_INFINITY
  let maxX = Number.NEGATIVE_INFINITY
  let maxY = Number.NEGATIVE_INFINITY

  sourceNodes.forEach((node) => {
    minX = Math.min(minX, node.layout.x)
    minY = Math.min(minY, node.layout.y)
    maxX = Math.max(maxX, node.layout.x + node.layout.width)
    maxY = Math.max(maxY, node.layout.y + node.layout.height)
  })

  if (!Number.isFinite(minX) || !Number.isFinite(minY) || !Number.isFinite(maxX) || !Number.isFinite(maxY)) {
    return null
  }

  return { minX, minY, maxX, maxY }
}

const isCanvasViewVisible = (
  sourceNodes: CanvasWindowNode[],
  view: CanvasViewState,
  viewportSize: ViewportSize
): boolean => {
  if (sourceNodes.length === 0) return true
  if (viewportSize.width <= 0 || viewportSize.height <= 0) return true

  return sourceNodes.some((node) => {
    const screenX = view.x + node.layout.x * view.scale
    const screenY = view.y + node.layout.y * view.scale
    const screenWidth = Math.max(1, node.layout.width * view.scale)
    const screenHeight = Math.max(1, node.layout.height * view.scale)

    return (
      screenX + screenWidth >= -CONTENT_CULL_MARGIN_PX
      && screenY + screenHeight >= -CONTENT_CULL_MARGIN_PX
      && screenX <= viewportSize.width + CONTENT_CULL_MARGIN_PX
      && screenY <= viewportSize.height + CONTENT_CULL_MARGIN_PX
    )
  })
}

const fitCanvasViewToNodes = (
  sourceNodes: CanvasWindowNode[],
  viewportSize: ViewportSize
): CanvasViewState => {
  const bounds = getCanvasNodeBounds(sourceNodes)
  if (!bounds || viewportSize.width <= 0 || viewportSize.height <= 0) {
    return { ...DEFAULT_VIEW }
  }

  const padding = 72
  const boundsWidth = Math.max(1, bounds.maxX - bounds.minX)
  const boundsHeight = Math.max(1, bounds.maxY - bounds.minY)
  const availableWidth = Math.max(1, viewportSize.width - padding * 2)
  const availableHeight = Math.max(1, viewportSize.height - padding * 2)
  const fittedScale = clamp(
    Math.min(availableWidth / boundsWidth, availableHeight / boundsHeight, 1),
    MIN_SCALE,
    MAX_SCALE
  )

  return {
    x: Math.round((viewportSize.width - boundsWidth * fittedScale) / 2 - bounds.minX * fittedScale),
    y: Math.round((viewportSize.height - boundsHeight * fittedScale) / 2 - bounds.minY * fittedScale),
    scale: Number(fittedScale.toFixed(4)),
  }
}

const getCanvasNodeAnchorScreenPoint = (
  node: CanvasWindowNode,
  view: CanvasViewState,
  anchor: 'input' | 'output'
): { x: number; y: number } => {
  const scale = view.scale > 0 ? view.scale : 1
  const isCollapsedEntity = isEntityNode(node) && node.data.collapsed === true
  const headerHeightPx = isCollapsedEntity ? 0 : CANVAS_WINDOW_HEADER_HEIGHT_PX
  const contentHeightPx = Math.max(0, node.layout.height - headerHeightPx)
  const sideCenterOffsetPx = CANVAS_HANDLE_EDGE_OFFSET_PX - CANVAS_HANDLE_HALF_PX
  const localX = anchor === 'input'
    ? -sideCenterOffsetPx
    : (node.layout.width - sideCenterOffsetPx)
  const localY = anchor === 'input' && isInstrumentNode(node)
    ? (headerHeightPx + CANVAS_INPUT_HANDLE_TOP_PX + CANVAS_HANDLE_HALF_PX)
    : (headerHeightPx + (contentHeightPx / 2))

  return {
    x: view.x + (node.layout.x + localX) * scale,
    y: view.y + (node.layout.y + localY) * scale,
  }
}

const projectNodeLayoutToScreen = (
  layout: FloatingPaletteLayout,
  view: CanvasViewState
): FloatingPaletteLayout => {
  const scale = view.scale > 0 ? view.scale : 1
  return {
    x: snapCanvasPixel(view.x + layout.x * scale),
    y: snapCanvasPixel(view.y + layout.y * scale),
    width: Math.max(1, snapCanvasPixel(layout.width * scale)),
    height: Math.max(1, snapCanvasPixel(layout.height * scale)),
    z: layout.z,
  }
}

const projectNodeLayoutToWorld = (
  layout: FloatingPaletteLayout,
  view: CanvasViewState
): FloatingPaletteLayout => {
  const scale = view.scale > 0 ? view.scale : 1
  return {
    x: (layout.x - view.x) / scale,
    y: (layout.y - view.y) / scale,
    width: layout.width / scale,
    height: layout.height / scale,
    z: layout.z,
  }
}

const findCanvasEdgeDropTarget = (
  sourceId: string,
  pointerX: number,
  pointerY: number,
  sourceNodes: CanvasWindowNode[],
  view: CanvasViewState
): string | null => {
  const sourceNode = sourceNodes.find((node) => node.id === sourceId)
  if (!sourceNode) return null
  const acceptsViewportOpen = isViewportOpenSourceNode(sourceNode)
  let matchedTarget: { nodeId: string; distance: number; z: number } | null = null

  sourceNodes.forEach((node) => {
    if (node.id === sourceId) return
    if (acceptsViewportOpen) {
      if (!isViewportNode(node)) return
    } else if (!isInstrumentNode(node)) {
      return
    }
    const anchorPoint = getCanvasNodeAnchorScreenPoint(node, view, 'input')
    const distance = Math.hypot(pointerX - anchorPoint.x, pointerY - anchorPoint.y)
    if (distance > CANVAS_EDGE_DROP_SNAP_RADIUS_PX) return

    const z = node.layout.z ?? 0
    if (
      !matchedTarget
      || distance < matchedTarget.distance
      || (distance === matchedTarget.distance && z > matchedTarget.z)
    ) {
      matchedTarget = {
        nodeId: node.id,
        distance,
        z,
      }
    }
  })

  return (matchedTarget as { nodeId: string } | null)?.nodeId ?? null
}

interface CanvasWorkspaceNodeProps {
  node: CanvasWindowNode
  boundsRef: React.RefObject<HTMLElement | null>
  displayTitle: string
  screenScale?: number
  layoutOverride?: FloatingPaletteLayout
  coordinateScale?: number
  coordinateScaleRef?: React.RefObject<number>
  interactionLocked: boolean
  isSelected: boolean
  isRelatedToSelectedEdge: boolean
  headerActions: ReactNode
  renderContent: boolean
  lodReason: 'offscreen' | 'zoom' | 'deferred' | null
  hasInboundBinding: boolean
  hasLinkedViewport: boolean
  entityBindMode?: CanvasBindMode
  entityAiId?: string
  entityAiName?: string
  entityProfileImageUrl?: string

  entityVisualIdentity?: unknown
  entityRuntimeStatus?: SessionSubscriptionDisplayStatus
  entityRuntimeSourceKind?: SessionSubscriptionSourceKind
  entityRuntimeNotify?: boolean
  entityRuntimeSessionCount?: number
  chatRuntimeActive?: boolean
  entityCategoryPresentation?: IntelligenceCategoryPresentation
  onEntityHoverIntent?: ((payload: { aiId?: string; familyKey?: string } | null) => void) | undefined
  runtimeDensity: CanvasRuntimeDensity
  instrumentBindMode?: CanvasBindMode
  instrumentAiId?: string
  instrumentAiName?: string
  isViewportFullscreen?: boolean
  isViewportImmersive?: boolean
  onToggleViewportFullscreen?: (nodeId: string) => void
  preferredViewportNodeId?: string
  preferredViewportBindMode?: CanvasBindMode
  preferredViewportAiId?: string
  preferredViewportAiName?: string
  preferredViewportScopeKey?: string
  fileViewportOpenScope?: NormalizedViewportScope | null
  fileViewportOpenTargetNodeId?: string
  viewport: ReactNode
  triggerPanel: ReactNode
  debugPanel: ReactNode
  mcpPanel: ReactNode
  onFocusNode: (nodeId: string) => void
  onSelectNode: (nodeId: string) => void
  onCloseNode: (nodeId: string) => void
  onCopyMediaNode: (nodeId: string) => void
  onUpdateNodeLayout: (
    nodeId: string,
    next: FloatingPaletteLayout,
    options?: { commit?: boolean; skipMemoryUpdate?: boolean }
  ) => void
  onToggleNodeCollapse: (nodeId: string) => void
  onEnsureEntityViewport: (nodeId: string) => ResolvedViewportTarget | null
  onUpdateNodeSessionSelection: (
    nodeId: string,
    selection: { sessionId: string | null; sessionKey: string }
  ) => void
  onExplorerAIActivate: (sourceNode: CanvasWindowNode, ai: { ai_instance_id: string; name?: string }) => void
  onBeginEdgeLink: (event: React.PointerEvent<HTMLElement>, sourceId: string) => void
  onCompleteEdgeLink: (event: React.PointerEvent<HTMLElement>, targetId: string) => void
  onNodeContextMenu: (event: React.MouseEvent<HTMLElement>, nodeId: string) => void
}

const CanvasWorkspaceNode = memo(function CanvasWorkspaceNode({
  node,
  boundsRef,
  displayTitle,
  screenScale,
  layoutOverride,
  coordinateScale,
  coordinateScaleRef,
  interactionLocked,
  isSelected,
  isRelatedToSelectedEdge,
  headerActions,
  renderContent,
  lodReason,
  hasInboundBinding,
  hasLinkedViewport,
  entityBindMode,
  entityAiId,
  entityAiName,
  entityProfileImageUrl,

  entityVisualIdentity,
  entityRuntimeStatus,
  entityRuntimeSourceKind,
  entityRuntimeNotify,
  entityRuntimeSessionCount,
  chatRuntimeActive,
  entityCategoryPresentation,
  onEntityHoverIntent,
  runtimeDensity,
  instrumentBindMode,
  instrumentAiId,
  instrumentAiName,
  isViewportFullscreen,
  isViewportImmersive,
  onToggleViewportFullscreen,
  preferredViewportNodeId,
  preferredViewportBindMode,
  preferredViewportAiId,
  preferredViewportAiName,
  preferredViewportScopeKey,
  fileViewportOpenScope,
  fileViewportOpenTargetNodeId,
  viewport,
  triggerPanel,
  debugPanel,
  mcpPanel,
  onFocusNode,
  onSelectNode,
  onCloseNode,
  onCopyMediaNode,
  onUpdateNodeLayout,
  onToggleNodeCollapse,
  onEnsureEntityViewport,
  onUpdateNodeSessionSelection,
  onExplorerAIActivate,
  onBeginEdgeLink,
  onCompleteEdgeLink,
  onNodeContextMenu,
}: CanvasWorkspaceNodeProps) {
  const { t } = useTranslation()
  const isCollapsedEntity = isEntityNode(node) && node.data.collapsed === true

  const chatRuntimeMountRequested = node.type === 'chat' && (!isCollapsedEntity || chatRuntimeActive === true)
  const [chatRuntimeWasMounted, setChatRuntimeWasMounted] = useState(chatRuntimeMountRequested)
  const shouldMountChatRuntime = chatRuntimeWasMounted || chatRuntimeMountRequested

  useEffect(() => {
    if (chatRuntimeWasMounted || !chatRuntimeMountRequested) return
    setChatRuntimeWasMounted(true)
  }, [chatRuntimeMountRequested, chatRuntimeWasMounted])
  const nodeRole = getNodeRole(node.type)
  const resolvedLayout = layoutOverride ?? node.layout
  const isScreenSpaceLayout = Boolean(layoutOverride)
  const minimumScale = isScreenSpaceLayout ? Math.max(screenScale ?? 1, 0.01) : 1
  const visualScale = isScreenSpaceLayout && !isCollapsedEntity
    ? minimumScale
    : 1
  const isViewportNodeImmersive = node.type === 'viewport' && isViewportImmersive === true
  const showNodeHeader = !isCollapsedEntity && !isViewportNodeImmersive
  const { minWidth: baseMinWidth, minHeight: baseMinHeight } = getWindowMinimums(node.type, isCollapsedEntity)
  const minWidth = baseMinWidth * minimumScale
  const minHeight = baseMinHeight * minimumScale
  const entityName = normalizeText(entityAiName || node.data.aiName || 'AI')
  const entityRuntimeTone = entityRuntimeStatus ? getCanvasRuntimeToneClasses(entityRuntimeStatus) : null
  const entityRuntimeStatusLabel = entityRuntimeStatus ? getCanvasRuntimeStatusLabel(entityRuntimeStatus) : null
  const entityRuntimeSourceLabel = entityRuntimeSourceKind ? getCanvasRuntimeSourceLabel(entityRuntimeSourceKind) : null
  const entityRuntimeCount = Math.max(1, entityRuntimeSessionCount || 0)
  const entityCategoryMeta = entityCategoryPresentation || null
  const entityCategoryVisual = entityCategoryMeta?.visual || null
  const entityCategoryRootLabel = entityCategoryMeta?.rootLabel || null
  const entityCategoryDepth = entityCategoryMeta?.depth || 0
  const isRuntimeEmphasized = entityRuntimeStatus === 'streaming' || entityRuntimeNotify === true
  const showCollapsedSource = runtimeDensity === 'full'
  const showCollapsedCount = runtimeDensity !== 'minimal'
  const showCategoryRoot = Boolean(entityCategoryRootLabel)
  const collapsedEntitySizeMode: 'full' | 'compact' | 'tight' = !isCollapsedEntity
    ? 'full'
    : (resolvedLayout.width <= 58 || resolvedLayout.height <= 54)
      ? 'tight'
      : (resolvedLayout.width <= 74 || resolvedLayout.height <= 62)
        ? 'compact'
        : 'full'
  const collapsedEntityAvatarSize = isCollapsedEntity
    ? Math.max(
        32,
        Math.round(
          Math.min(resolvedLayout.width, resolvedLayout.height)
          - (collapsedEntitySizeMode === 'tight' ? 8 : collapsedEntitySizeMode === 'compact' ? 10 : 12)
        )
      )
    : 32
  const showCollapsedViewportButton = collapsedEntitySizeMode !== 'tight'
  const showCollapsedCategoryLabel = showCategoryRoot && collapsedEntitySizeMode !== 'tight'
  const showCollapsedCategoryDepth = showCollapsedCategoryLabel && collapsedEntitySizeMode === 'full' && entityCategoryDepth > 0
  const showCollapsedSourceBadge = showCollapsedSource && Boolean(entityRuntimeSourceLabel) && collapsedEntitySizeMode === 'full'
  const showCollapsedCountBadge = showCollapsedCount && entityRuntimeCount > 1
  const showCollapsedNotifyBadge = entityRuntimeNotify && !showCollapsedCountBadge && collapsedEntitySizeMode !== 'tight'
  const isViewportNodeFullscreen = node.type === 'viewport' && isViewportFullscreen === true

  const handleEntityPointerEnter = useCallback(() => {
    if (!isEntityNode(node) || !onEntityHoverIntent) return
    onEntityHoverIntent({
      aiId: entityAiId,
      familyKey: entityCategoryMeta?.familyKey,
    })
  }, [entityAiId, entityCategoryMeta?.familyKey, node, onEntityHoverIntent])

  const handleEntityPointerLeave = useCallback(() => {
    if (!isEntityNode(node) || !onEntityHoverIntent) return
    onEntityHoverIntent(null)
  }, [node, onEntityHoverIntent])

  const handleNodeContextMenu = useCallback((event: React.MouseEvent<HTMLElement>) => {
    onNodeContextMenu(event, node.id)
  }, [node.id, onNodeContextMenu])

  const handleNodePointerDownCapture = useCallback((event: React.PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return
    startCanvasNodeInteractionFastPath()
    onSelectNode(node.id)
  }, [node.id, onSelectNode])

  const handleNodeHeaderWheel = useCallback((event: React.WheelEvent<HTMLElement>) => {
    if (interactionLocked) return
    if (isViewportNodeFullscreen) return
    if (!showNodeHeader) return
    if (event.ctrlKey || event.metaKey || event.altKey) return
    event.preventDefault()
    event.stopPropagation()
    onFocusNode(node.id)

    const resizeFactor = Math.exp(-event.deltaY * NODE_HEADER_WHEEL_RESIZE_SENSITIVITY)
    const nextWidth = Math.max(minWidth, resolvedLayout.width * resizeFactor)
    const nextHeight = Math.max(minHeight, resolvedLayout.height * resizeFactor)

    if (
      Math.abs(nextWidth - resolvedLayout.width) < 0.5
      && Math.abs(nextHeight - resolvedLayout.height) < 0.5
    ) {
      return
    }

    onUpdateNodeLayout(node.id, {
      ...resolvedLayout,
      width: nextWidth,
      height: nextHeight,
      z: node.layout.z,
    }, { commit: true })
  }, [interactionLocked, minHeight, minWidth, node.id, node.layout.z, onFocusNode, onUpdateNodeLayout, resolvedLayout, showNodeHeader])

  const handleLayoutCommit = useCallback((panelId: string, next: FloatingPaletteLayout) => {
    onUpdateNodeLayout(panelId, next, { commit: true })
  }, [onUpdateNodeLayout])

  const combinedHeaderActions = useMemo(() => {
    if (node.type !== 'viewport' || !onToggleViewportFullscreen) {
      return headerActions
    }
    return (
      <>
        {headerActions}
        <button
          type="button"
          className={`floating-palette-btn ${isViewportNodeFullscreen ? 'floating-palette-btn-active' : ''}`.trim()}
          onClick={() => onToggleViewportFullscreen(node.id)}
          title={isViewportNodeFullscreen ? t('workspaceCanvas.exitViewportFullscreen') : t('workspaceCanvas.openViewportFullscreen')}
          aria-label={isViewportNodeFullscreen ? t('workspaceCanvas.exitViewportFullscreen') : t('workspaceCanvas.openViewportFullscreen')}
        >
          {isViewportNodeFullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
        </button>
      </>
    )
  }, [headerActions, isViewportNodeFullscreen, node.id, node.type, onToggleViewportFullscreen, t])

  return (
    <FloatingPalette
      id={node.id}
      icon={
        node.type === 'chat'
          ? MessageSquarePlus
          : node.type === 'explorer'
            ? SearchCode
            : node.type === 'files'
              ? FolderTree
              : node.type === 'search'
                ? Search
                : node.type === 'plugins'
                  ? Plug
                  : node.type === 'viewport'
                    ? Grid3x3
                    : node.type === 'trigger'
                      ? Zap
                      : node.type === 'debug'
                        ? Bug
                        : node.type === 'media'
                          ? ImageIcon
                          : Server
      }
      title={displayTitle}
      layout={resolvedLayout}
      boundsRef={boundsRef}
      minWidth={minWidth}
      minHeight={minHeight}
      disableBoundsClamp
      coordinateScale={coordinateScale}
      coordinateScaleRef={coordinateScaleRef}
      visualScale={visualScale}
      interactionLocked={interactionLocked}
      onFocus={onFocusNode}
      onClose={onCloseNode}
      onLayoutChange={onUpdateNodeLayout}
      onLayoutCommit={handleLayoutCommit}
      showDockButton={false}
      showHeader={node.type === 'media' ? false : showNodeHeader}
      allowResize={isViewportNodeFullscreen || isViewportNodeImmersive ? false : (nodeRole === 'entity' ? true : !isCollapsedEntity)}
      dragDisabled={isViewportNodeFullscreen || isViewportNodeImmersive}
      dragOnWindow={isCollapsedEntity || node.type === 'media'}
      dragLayoutCommitMode={isCollapsedEntity ? 'end' : 'realtime'}
      resizeLayoutCommitMode={node.type === 'viewport' || (node.type === 'media' && node.data.mediaKind === 'video') ? 'end' : 'realtime'}
      onPointerEnter={isEntityNode(node) ? handleEntityPointerEnter : undefined}
      onPointerLeave={isEntityNode(node) ? handleEntityPointerLeave : undefined}
      onPointerDownCapture={handleNodePointerDownCapture}
      onHeaderWheel={isViewportNodeFullscreen || isViewportNodeImmersive ? undefined : handleNodeHeaderWheel}
      onContextMenu={handleNodeContextMenu}
      headerActions={combinedHeaderActions}
      windowClassName={[
        'canvas-node-container',
        isSelected ? 'canvas-node-container--selected' : '',
        isRelatedToSelectedEdge ? 'canvas-node-container--edge-related' : '',
        node.type === 'chat' ? 'canvas-node-container--chat' : '',
        isCollapsedEntity ? 'canvas-node-container--entity-collapsed' : '',
        (node.type === 'explorer' || node.type === 'files' || node.type === 'search' || node.type === 'plugins') ? 'canvas-node-container--explorer-surface' : '',
        node.type === 'viewport' ? 'canvas-node-container--viewport' : '',
        node.type === 'media' ? 'canvas-node-container--media' : '',
        isViewportNodeFullscreen ? 'canvas-node-container--viewport-fullscreen' : '',
        isViewportNodeImmersive ? 'canvas-node-container--viewport-immersive' : '',
        isScreenSpaceLayout ? 'canvas-node-container--screen-space' : '',
        entityCategoryVisual ? `canvas-node-container--category-${entityCategoryVisual.name}` : '',
      ].filter(Boolean).join(' ')}

      viewportShellRoleOrder={node.type === 'viewport' ? VIEWPORT_SHELL_ROLE_ORDER : undefined}
    >
      <CanvasNodeErrorBoundary
        t={t}
        nodeId={node.id}
        title={displayTitle}
      >
        {!renderContent ? (
          <div className="canvas-node-skeleton" data-layout-interactive>
            <div className="canvas-node-skeleton-label">
              {lodReason === 'zoom'
                ? t('workspaceCanvas.zoomToRender')
                : lodReason === 'deferred'
                  ? t('workspaceCanvas.preparingPanel')
                  : t('workspaceCanvas.offscreen')}
            </div>
          </div>
        ) : (
          <>
            {node.type === 'chat' && (
              <>
                {isCollapsedEntity ? (
                  <div
                    className="canvas-entity-collapsed"
                    data-layout-interactive
                    data-size-mode={collapsedEntitySizeMode}
                    onDoubleClick={() => onToggleNodeCollapse(node.id)}
                  >
                    <div className="canvas-entity-collapsed-toolbar">
                      <div className="canvas-entity-collapsed-toolbar-group canvas-entity-collapsed-toolbar-group--start">
                        <button
                          type="button"
                          className="canvas-entity-expand-btn"
                          onPointerDown={(event) => event.stopPropagation()}
                          onClick={() => onToggleNodeCollapse(node.id)}
                          title={t('aiExplorer.tree.expand')}
                          aria-label={t('workspaceCanvas.expandAiNode')}
                        >
                          <Maximize2 size={12} />
                        </button>
                        {showCollapsedViewportButton ? (
                          <button
                            type="button"
                            className="canvas-entity-viewport-btn"
                            onPointerDown={(event) => event.stopPropagation()}
                            onClick={() => onEnsureEntityViewport(node.id)}
                            title={hasLinkedViewport ? t('workspaceCanvas.focusConnectedViewport') : t('workspaceCanvas.createConnectedViewport')}
                            aria-label={hasLinkedViewport ? t('workspaceCanvas.focusConnectedViewport') : t('workspaceCanvas.createConnectedViewport')}
                          >
                            <Grid3x3 size={12} />
                          </button>
                        ) : null}
                      </div>
                      <div className="canvas-entity-collapsed-toolbar-group canvas-entity-collapsed-toolbar-group--end">
                        <button
                          type="button"
                          className="canvas-entity-close-btn"
                          onPointerDown={(event) => event.stopPropagation()}
                          onClick={() => onCloseNode(node.id)}
                          title={t('common.close')}
                          aria-label={t('workspaceCanvas.closeAiNode')}
                        >
                          x
                        </button>
                      </div>
                    </div>
                    {showCategoryRoot ? (
                      <div className="canvas-entity-category-chip" data-chip-mode={collapsedEntitySizeMode}>
                        <span className={`canvas-entity-category-dot ${entityCategoryVisual?.stripeClass || 'bg-ide-accent'}`} />
                        {showCollapsedCategoryLabel ? (
                          <span className="canvas-entity-category-root">{entityCategoryRootLabel}</span>
                        ) : null}
                        {showCollapsedCategoryDepth ? (
                          <span className="canvas-category-depth-bars" aria-hidden="true">
                            {Array.from({ length: Math.min(entityCategoryDepth, 4) }).map((_, index) => (
                              <span
                                key={`collapsed-depth-${index}`}
                                className={`canvas-category-depth-bar ${entityCategoryVisual?.stripeClass || 'bg-ide-accent'}`}
                              />
                            ))}
                          </span>
                        ) : null}
                      </div>
                    ) : null}
                    <AIIdentityAvatar
                      ai={{
                        ai_instance_id: entityAiId,
                        name: entityName,
                        profile_image_url: entityProfileImageUrl,
                        visual_identity: entityVisualIdentity,
                      }}
                      alt={entityName}
                      size={collapsedEntityAvatarSize}
                      state={entityRuntimeStatus === 'streaming' ? 'streaming' : 'idle'}
                      imageShape="rounded"
                      className={[
                        'canvas-entity-avatar',
                        'transition-[transform,box-shadow,filter,border-color] duration-300 ease-out',
                        entityRuntimeTone ? `ring-2 ${entityRuntimeTone.ring}` : '',
                        isRuntimeEmphasized ? 'scale-[1.03]' : 'scale-100',
                      ].filter(Boolean).join(' ')}
                      testId="canvas-entity-ai-avatar"
                    />
                    {entityRuntimeTone && entityRuntimeStatusLabel && (
                      <>
                        <span className={[
                          'absolute bottom-1 right-7 h-2.5 w-2.5 rounded-full ring-2 ring-ide-bg',
                          'transition-[transform,background-color,box-shadow] duration-300 ease-out',
                          entityRuntimeTone.dot,
                          isRuntimeEmphasized ? 'animate-pulse scale-110' : 'scale-100',
                        ].filter(Boolean).join(' ')} />
                        {showCollapsedSourceBadge ? (
                          <span className={[
                            'canvas-entity-runtime-source-badge rounded-full px-1.5 py-0.5 text-[9px] font-semibold tracking-[0.08em]',
                            'transition-[transform,opacity,background-color,color,border-color] duration-300 ease-out',
                            entityRuntimeTone.badge,
                            isRuntimeEmphasized ? 'translate-y-0 scale-[1.02]' : 'scale-100',
                          ].filter(Boolean).join(' ')}>
                            {entityRuntimeSourceLabel}
                          </span>
                        ) : null}
                        {showCollapsedCountBadge ? (
                          <span className="canvas-entity-runtime-count-badge absolute -top-1 -right-1 inline-flex min-w-[18px] items-center justify-center rounded-full border border-ide-border/80 bg-panel-bg px-1 text-[10px] font-semibold leading-4 text-ide-text transition-[transform,opacity] duration-300 ease-out">
                            {entityRuntimeCount}
                          </span>
                        ) : null}
                        {showCollapsedNotifyBadge ? (
                          <span className="canvas-entity-runtime-notify-dot absolute top-1 right-1 h-2 w-2 rounded-full bg-ide-accent animate-pulse ring-2 ring-ide-bg" />
                        ) : null}
                      </>
                    )}
                    {shouldMountChatRuntime ? (
                      <div className="canvas-node-headless">
                        <CanvasAIChatWindow
                          nodeId={node.id}
                          targetAiId={entityAiId || resolveNodeTargetAiId(node.data)}
                          bindMode={entityBindMode || node.data.bindMode}
                          aiName={entityAiName || node.data.aiName}
                          viewportCanvasNodeId={preferredViewportNodeId}
                          viewportBindMode={preferredViewportBindMode}
                          viewportTargetAiId={preferredViewportAiId}
                          viewportTargetAiName={preferredViewportAiName}
                          viewportScopeKey={preferredViewportScopeKey}
                          sessionId={node.data.sessionId}
                          sessionKey={node.data.sessionKey}
                          onSessionSelectionChange={onUpdateNodeSessionSelection}
                          onClose={onCloseNode}
                          onEnsureBoundViewport={onEnsureEntityViewport}
                        />
                      </div>
                    ) : null}
                  </div>
                ) : (
                  <div className="h-full min-h-0 flex flex-col">
                    <div className="min-h-0 flex-1">
                      <CanvasAIChatWindow
                        nodeId={node.id}
                        targetAiId={entityAiId || resolveNodeTargetAiId(node.data)}
                        bindMode={entityBindMode || node.data.bindMode}
                        aiName={entityAiName || node.data.aiName}
                        viewportCanvasNodeId={preferredViewportNodeId}
                        viewportBindMode={preferredViewportBindMode}
                        viewportTargetAiId={preferredViewportAiId}
                        viewportTargetAiName={preferredViewportAiName}
                        viewportScopeKey={preferredViewportScopeKey}
                        sessionId={node.data.sessionId}
                        sessionKey={node.data.sessionKey}
                        onSessionSelectionChange={onUpdateNodeSessionSelection}
                        onClose={onCloseNode}
                        onEnsureBoundViewport={onEnsureEntityViewport}
                      />
                    </div>
                  </div>
                )}
              </>
            )}
            {node.type === 'explorer' && (
              <SideBarViewContainer
                forceVisible
                forcedView="ai"
                onAIActivate={(ai) => onExplorerAIActivate(node, ai)}
              />
            )}
            {node.type === 'files' && (
              <SideBarViewContainer
                forceVisible
                forcedView="files"
                viewportOpenScope={fileViewportOpenScope || null}
                onViewportOpen={fileViewportOpenTargetNodeId
                  ? () => onFocusNode(fileViewportOpenTargetNodeId)
                  : undefined}
              />
            )}
            {node.type === 'search' && (
              <SideBarViewContainer
                forceVisible
                forcedView="search"
              />
            )}
            {node.type === 'plugins' && (
              <SideBarViewContainer
                forceVisible
                forcedView="plugins"
              />
            )}
            {node.type === 'viewport' && (
              <ViewportLocalProvider
                canvasNodeId={node.id}
                bindMode={instrumentBindMode || 'global'}
                aiId={instrumentAiId}
                aiName={instrumentAiName}
                isCanvasScoped
              >
                {React.isValidElement(viewport)
                  ? React.cloneElement(viewport as React.ReactElement<any>, {
                      key: `${node.id}-viewport`,
                      canvasNodeId: node.id,
                      canvasBindMode: instrumentBindMode || 'global',
                      canvasTargetAiId: instrumentAiId,
                      canvasTargetAiName: instrumentAiName,
                    })
                  : viewport}
              </ViewportLocalProvider>
            )}
            {node.type === 'trigger' && (
              <ViewportLocalProvider
                canvasNodeId={node.id}
                bindMode={instrumentBindMode || 'global'}
                aiId={instrumentAiId}
                aiName={instrumentAiName}
                isCanvasScoped
              >
                {React.isValidElement(triggerPanel)
                  ? React.cloneElement(triggerPanel as React.ReactElement<any>, {
                      key: `${node.id}-trigger`,
                      onClose: () => onCloseNode(node.id),
                      canvasNodeId: node.id,
                      canvasBindMode: instrumentBindMode || 'global',
                      canvasTargetAiId: instrumentAiId,
                      canvasTargetAiName: instrumentAiName,
                    })
                  : triggerPanel}
              </ViewportLocalProvider>
            )}
            {node.type === 'debug' && (
              <ViewportLocalProvider
                canvasNodeId={node.id}
                bindMode={instrumentBindMode || 'global'}
                aiId={instrumentAiId}
                aiName={instrumentAiName}
                isCanvasScoped
              >
                {React.isValidElement(debugPanel)
                  ? React.cloneElement(debugPanel as React.ReactElement<any>, {
                      key: `${node.id}-debug`,
                      onClose: () => onCloseNode(node.id),
                      canvasNodeId: node.id,
                      canvasBindMode: instrumentBindMode || 'global',
                      canvasTargetAiId: instrumentAiId,
                      canvasTargetAiName: instrumentAiName,
                    })
                  : debugPanel}
              </ViewportLocalProvider>
            )}
            {node.type === 'mcp' && (
              <>
                {React.isValidElement(mcpPanel)
                  ? React.cloneElement(mcpPanel as React.ReactElement<any>, {
                      key: `${node.id}-mcp`,
                      onClose: () => onCloseNode(node.id),
                    })
                  : mcpPanel}
              </>
            )}
            {node.type === 'media' && (
              <>
                <MediaNodeContent
                  kind={node.data.mediaKind}
                  mediaRef={node.data.mediaRef}
                  objectUrl={node.data.objectUrl}
                  status={node.data.mediaStatus}
                  alt={node.title}
                />
                {isSelected && (
                  <MediaObjectToolbar
                    kind={node.data.mediaKind}
                    mediaRef={node.data.mediaRef}
                    objectUrl={node.data.objectUrl}
                    mediaMime={node.data.mediaMime}
                    title={node.title}
                    onCopy={() => onCopyMediaNode(node.id)}
                    onDelete={() => onCloseNode(node.id)}
                  />
                )}
              </>
            )}
            {(nodeRole === 'entity' || node.type === 'files') && (
              <button
                type="button"
                className="canvas-node-handle canvas-node-handle--output"
                onPointerDown={(event) => onBeginEdgeLink(event, node.id)}
                title={node.type === 'files' ? t('workspaceCanvas.routeFilesHint') : t('workspaceCanvas.bindContextHint')}
                aria-label={node.type === 'files' ? t('workspaceCanvas.routeFilesFrom', { title: node.title }) : t('workspaceCanvas.bindFrom', { title: node.title })}
                data-layout-interactive
              />
            )}
            {nodeRole === 'instrument' && (
              <button
                type="button"
                className="canvas-node-handle canvas-node-handle--input canvas-node-handle--input-top"
                onPointerUp={(event) => onCompleteEdgeLink(event, node.id)}
                title={hasInboundBinding ? t('workspaceCanvas.contextBound') : t('workspaceCanvas.dropBinding')}
                aria-label={t('workspaceCanvas.bindTo', { title: node.title })}
                data-layout-interactive
              />
            )}
          </>
        )}
      </CanvasNodeErrorBoundary>
    </FloatingPalette>
  )
}, (prev, next) => (
  prev.node === next.node
  && prev.boundsRef === next.boundsRef
  && prev.displayTitle === next.displayTitle
  && prev.screenScale === next.screenScale
  && prev.layoutOverride === next.layoutOverride
  && prev.coordinateScale === next.coordinateScale
  && prev.coordinateScaleRef === next.coordinateScaleRef
  && prev.interactionLocked === next.interactionLocked
  && prev.isSelected === next.isSelected
  && prev.isRelatedToSelectedEdge === next.isRelatedToSelectedEdge
  && prev.headerActions === next.headerActions
  && prev.renderContent === next.renderContent
  && prev.lodReason === next.lodReason
  && prev.hasInboundBinding === next.hasInboundBinding
  && prev.hasLinkedViewport === next.hasLinkedViewport
  && prev.entityBindMode === next.entityBindMode
  && prev.entityAiId === next.entityAiId
  && prev.entityAiName === next.entityAiName
  && prev.entityProfileImageUrl === next.entityProfileImageUrl

  && prev.entityVisualIdentity === next.entityVisualIdentity
  && prev.entityRuntimeStatus === next.entityRuntimeStatus
  && prev.entityRuntimeSourceKind === next.entityRuntimeSourceKind
  && prev.entityRuntimeNotify === next.entityRuntimeNotify
  && prev.entityRuntimeSessionCount === next.entityRuntimeSessionCount
  && prev.chatRuntimeActive === next.chatRuntimeActive
  && prev.entityCategoryPresentation === next.entityCategoryPresentation
  && prev.onEntityHoverIntent === next.onEntityHoverIntent
  && prev.onNodeContextMenu === next.onNodeContextMenu
  && prev.onCopyMediaNode === next.onCopyMediaNode
  && prev.onFocusNode === next.onFocusNode
  && prev.onSelectNode === next.onSelectNode
  && prev.onCloseNode === next.onCloseNode
  && prev.onUpdateNodeLayout === next.onUpdateNodeLayout
  && prev.onToggleNodeCollapse === next.onToggleNodeCollapse
  && prev.onEnsureEntityViewport === next.onEnsureEntityViewport
  && prev.onUpdateNodeSessionSelection === next.onUpdateNodeSessionSelection
  && prev.onExplorerAIActivate === next.onExplorerAIActivate
  && prev.onBeginEdgeLink === next.onBeginEdgeLink
  && prev.onCompleteEdgeLink === next.onCompleteEdgeLink
  && prev.runtimeDensity === next.runtimeDensity
  && prev.instrumentBindMode === next.instrumentBindMode
  && prev.instrumentAiId === next.instrumentAiId
  && prev.instrumentAiName === next.instrumentAiName
  && prev.isViewportFullscreen === next.isViewportFullscreen

  && prev.isViewportImmersive === next.isViewportImmersive
  && prev.onToggleViewportFullscreen === next.onToggleViewportFullscreen
  && prev.preferredViewportNodeId === next.preferredViewportNodeId
  && prev.preferredViewportBindMode === next.preferredViewportBindMode
  && prev.preferredViewportAiId === next.preferredViewportAiId
  && prev.preferredViewportAiName === next.preferredViewportAiName
  && prev.preferredViewportScopeKey === next.preferredViewportScopeKey
  && prev.fileViewportOpenScope === next.fileViewportOpenScope
  && prev.fileViewportOpenTargetNodeId === next.fileViewportOpenTargetNodeId
  && prev.viewport === next.viewport
  && prev.triggerPanel === next.triggerPanel
  && prev.debugPanel === next.debugPanel
  && prev.mcpPanel === next.mcpPanel
))


export const WorkspaceCanvas = memo(function WorkspaceCanvas({
  activityBar,
  viewport,
  triggerPanel,
  debugPanel,
  mcpPanel,
  interactionLocked = false,
}: WorkspaceCanvasProps) {
  const { t, locale } = useTranslation()
  const viewportRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const clusterLayerRef = useRef<HTMLDivElement>(null)
  const screenViewportLayerRef = useRef<HTMLDivElement>(null)
  const edgeLayerRef = useRef<SVGSVGElement>(null)
  const contextMenuRef = useRef<HTMLDivElement>(null)
  const toolbarMenuRef = useRef<HTMLDivElement>(null)
  const panCleanupRef = useRef<(() => void) | null>(null)
  const backdropInvalidateRef = useRef<(() => void) | null>(null)
  const handledCanvasRequestIdRef = useRef(0)
  const handledCanvasSidebarRequestIdRef = useRef(0)
  const initialCanvasStateRef = useRef<WorkspaceCanvasBootstrap | null>(null)
  if (initialCanvasStateRef.current === null) {
    initialCanvasStateRef.current = createWorkspaceCanvasBootstrap()
  }
  const initialCanvasState = initialCanvasStateRef.current as WorkspaceCanvasBootstrap
  const {
    aiInstances,
    currentAI,
    canvasChatOpenRequest,
    canvasSidebarOpenRequest,
    chatLoadingBySession,
    chatSubscriptions,
    chatSubscriptionOrder,
    viewportImmersiveTarget,
    exitViewportImmersive,
  } = useStore((state) => ({
    aiInstances: (state as any).aiInstances as Array<{
      ai_instance_id: string
      name?: string
      profile_image_url?: string
      visual_identity?: unknown
      category?: string
      tags?: string[]
    }>,
    currentAI: (state as any).currentAI as { ai_instance_id?: string; name?: string } | null,
    canvasChatOpenRequest: (state as any).canvasChatOpenRequest as CanvasChatOpenRequest | null,
    canvasSidebarOpenRequest: (state as any).canvasSidebarOpenRequest as CanvasSidebarOpenRequest | null,
    chatLoadingBySession: (state as any).chatLoadingBySession as Record<string, boolean> || {},
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
    viewportImmersiveTarget: state.viewportImmersiveTarget,
    exitViewportImmersive: state.exitViewportImmersive,
  }), shallow)

  const [editingDocumentId, setEditingDocumentId] = useState<string | null>(null)
  const [documentNameDraft, setDocumentNameDraft] = useState('')
  const [view, setView] = useState<CanvasViewState>(() => cloneCanvasViewState(initialCanvasState.view))
  const [viewportSize, setViewportSize] = useState<ViewportSize>({ width: 0, height: 0 })
  const [nodes, setNodes] = useState<CanvasWindowNode[]>(() => initialCanvasState.nodes.map(cloneCanvasNode))
  const [edges, setEdges] = useState<CanvasBindingEdge[]>(() => initialCanvasState.edges.map(cloneCanvasEdge))
  const [pendingEdge, setPendingEdge] = useState<PendingEdgeLink | null>(null)
  const [aiPickerNodeId, setAiPickerNodeId] = useState<string | null>(null)
  const [toolbarMenuOpen, setToolbarMenuOpen] = useState(false)
  const [canvasContextMenu, setCanvasContextMenu] = useState<CanvasContextMenuState | null>(null)
  const [nodeContextMenu, setNodeContextMenu] = useState<NodeContextMenuState | null>(null)
  const [edgeContextMenu, setEdgeContextMenu] = useState<EdgeContextMenuState | null>(null)
  const [tabContextMenu, setTabContextMenu] = useState<{ documentId: string; x: number; y: number } | null>(null)
  const [selection, setSelection] = useState<CanvasSelectionState | null>(null)
  const [fullscreenViewportNodeId, setFullscreenViewportNodeId] = useState<string | null>(null)
  const [isPanning, setIsPanning] = useState(false)
  const [contentHydrated, setContentHydrated] = useState(() => {
    const initialHeavyNodeCount = initialCanvasState.nodes.filter(shouldDeferCanvasNodeContentOnInitialFrame).length
    return initialHeavyNodeCount < INITIAL_CANVAS_CONTENT_DEFER_HEAVY_NODE_COUNT
  })
  const [initialContentDeferredNodeIds, setInitialContentDeferredNodeIds] = useState<Set<string>>(() => (
    contentHydrated
      ? new Set()
      : new Set(
        initialCanvasState.nodes
          .filter(shouldDeferCanvasNodeContentOnInitialFrame)
          .map((node) => node.id)
      )
  ))
  const [deferredContentNodeIds, setDeferredContentNodeIds] = useState<Set<string>>(() => new Set())
  const [contentHydrationRevision, setContentHydrationRevision] = useState(0)
  const contentHydratedRef = useRef(contentHydrated)
  const contentHydrationCancelRef = useRef<(() => void) | null>(null)
  const initialContentDeferredNodeIdsRef = useRef(initialContentDeferredNodeIds)
  const releasedContentNodeIdsByDocumentRef = useRef<Map<string, Set<string>>>(new Map())
  const deferredContentNodeIdsRef = useRef<Set<string>>(new Set())
  const deferredContentHydrationCancelersRef = useRef<Map<string, () => void>>(new Map())
  const aiInstancesSignature = useMemo(
    () => aiInstances.map((ai) => `${normalizeText(ai.ai_instance_id)}:${normalizeText(ai.name)}`).join('|'),
    [aiInstances]
  )
  const nodesRef = useRef<CanvasWindowNode[]>(initialCanvasState.nodes.map(cloneCanvasNode))
  const edgesRef = useRef<CanvasBindingEdge[]>(initialCanvasState.edges.map(cloneCanvasEdge))
  const aiInstancesRef = useRef(aiInstances)
  const renderScaleRef = useRef(initialCanvasState.view.scale)
  const lodViewRef = useRef<CanvasViewState>(cloneCanvasViewState(initialCanvasState.view))
  const viewRef = useRef<CanvasViewState>(cloneCanvasViewState(initialCanvasState.view))
  const backdropViewRef = useRef<CanvasViewState>(resolveCanvasVisualView(initialCanvasState.view))
  const viewportSizeRef = useRef<ViewportSize>({ width: 0, height: 0 })
  const replaceActiveGraphPortRef = useRef<(
    document: WorkspaceDocument,
    reason: CanvasWorkspaceGraphReplaceReason,
  ) => void>(() => undefined)
  const readActiveGraph = useCallback(() => ({
    view: cloneCanvasViewState(viewRef.current),
    nodes: nodesRef.current.map(cloneCanvasNode),
    edges: edgesRef.current.map(cloneCanvasEdge),
  }), [])
  const replaceActiveGraph = useCallback((
    document: WorkspaceDocument,
    reason: CanvasWorkspaceGraphReplaceReason,
  ): void => {
    replaceActiveGraphPortRef.current(document, reason)
  }, [])
  const workspaceLifecycle = useCanvasWorkspaceLifecycle({
    bootstrap: initialCanvasState,
    readActiveGraph,
    replaceActiveGraph,
    liveView: view,
    liveNodes: nodes,
    liveEdges: edges,
    aiInstancesSignature,
    currentAiId: currentAI?.ai_instance_id,
  })
  const {
    documents,
    activeDocumentId,
    workspaceHydrated,
    workspaceBusy,
    getDocuments,
    getActiveDocumentId,
    updateDocumentView,
    renameDocument,
    switchDocument,
    createDocument,
    closeDocument,
    clearActiveDocument,
    save: saveWorkspace,
    load: loadWorkspace,
    nextNodeId: allocateNodeId,
    nextEdgeId: allocateEdgeId,
    nextZ: allocateZ,
    currentZ: getCurrentZ,
  } = workspaceLifecycle
  const canvasInteractionLocked = interactionLocked || !workspaceHydrated
  const pendingEdgeRef = useRef<PendingEdgeLink | null>(null)
  const selectionRef = useRef<CanvasSelectionState | null>(null)
  const edgeCleanupRef = useRef<(() => void) | null>(null)
  const focusedNodeIdRef = useRef<string | null>(null)
  const isPanningRef = useRef(false)
  const panFrameRef = useRef<number | null>(null)
  const pendingPanViewRef = useRef<CanvasViewState | null>(null)
  const focusAnimationFrameRef = useRef<number | null>(null)
  const pendingViewRecoveryDocumentIdRef = useRef<string | null>(initialCanvasState.activeDocumentId)
  const headerActionsCacheRef = useRef<Map<string, HeaderActionsCacheEntry>>(new Map())

  useEffect(() => {
    nodesRef.current = nodes
  }, [nodes])

  useEffect(() => {
    edgesRef.current = edges
  }, [edges])

  useEffect(() => {
    aiInstancesRef.current = aiInstances
  }, [aiInstances])

  useEffect(() => {
    renderScaleRef.current = view.scale
  }, [view.scale])

  useEffect(() => {
    viewRef.current = view
  }, [view])

  useLayoutEffect(() => {
    backdropViewRef.current = resolveCanvasVisualView(view)
    backdropInvalidateRef.current?.()
  }, [view])

  useEffect(() => {
    viewportSizeRef.current = viewportSize
  }, [viewportSize])

  useEffect(() => {
    if (!editingDocumentId) return
    const stillExists = documents.some((document) => document.id === editingDocumentId)
    if (!stillExists) {
      setEditingDocumentId(null)
      setDocumentNameDraft('')
    }
  }, [documents, editingDocumentId])

  useEffect(() => {
    pendingEdgeRef.current = pendingEdge
  }, [pendingEdge])

  useEffect(() => {
    selectionRef.current = selection
  }, [selection])

  const nodeIdsSignature = useMemo(
    () => nodes.map((node) => node.id).join('|'),
    [nodes]
  )


  const markCanvasDocumentContentNodeReleased = useCallback((documentId: string, nodeId: string): void => {
    const normalizedDocumentId = normalizeText(documentId)
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedDocumentId || !normalizedNodeId) return

    const releasedNodeIds = releasedContentNodeIdsByDocumentRef.current.get(normalizedDocumentId)
    if (releasedNodeIds?.has(normalizedNodeId)) return

    const nextReleasedNodeIds = new Set(releasedNodeIds || [])
    nextReleasedNodeIds.add(normalizedNodeId)
    releasedContentNodeIdsByDocumentRef.current.set(normalizedDocumentId, nextReleasedNodeIds)
  }, [])

  const removeDeferredCanvasNodeContent = useCallback((nodeId: string, documentId: string): void => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    if (!deferredContentNodeIdsRef.current.has(normalizedNodeId)) return

    const nextDeferredNodeIds = new Set(deferredContentNodeIdsRef.current)
    nextDeferredNodeIds.delete(normalizedNodeId)
    deferredContentNodeIdsRef.current = nextDeferredNodeIds
    setDeferredContentNodeIds(nextDeferredNodeIds)
    markCanvasDocumentContentNodeReleased(documentId, normalizedNodeId)
  }, [markCanvasDocumentContentNodeReleased])

  const deferCanvasNodeContentUntilAfterPaint = useCallback((nodeId: string, documentId: string): void => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return

    const existingCancel = deferredContentHydrationCancelersRef.current.get(normalizedNodeId)
    existingCancel?.()

    if (!deferredContentNodeIdsRef.current.has(normalizedNodeId)) {
      const nextDeferredNodeIds = new Set(deferredContentNodeIdsRef.current)
      nextDeferredNodeIds.add(normalizedNodeId)
      deferredContentNodeIdsRef.current = nextDeferredNodeIds
      setDeferredContentNodeIds(nextDeferredNodeIds)
    }

    const cancel = scheduleAfterNextPaint(() => {
      deferredContentHydrationCancelersRef.current.delete(normalizedNodeId)
      removeDeferredCanvasNodeContent(normalizedNodeId, documentId)
    })
    deferredContentHydrationCancelersRef.current.set(normalizedNodeId, cancel)
  }, [removeDeferredCanvasNodeContent])

  useEffect(() => {
    return () => {
      deferredContentHydrationCancelersRef.current.forEach((cancel) => cancel())
      deferredContentHydrationCancelersRef.current.clear()
    }
  }, [])


  const prepareCanvasDocumentContentHydration = useCallback((document: WorkspaceDocument): void => {
    if (contentHydrationCancelRef.current !== null) {
      contentHydrationCancelRef.current()
      contentHydrationCancelRef.current = null
    }

    const releasedNodeIds = releasedContentNodeIdsByDocumentRef.current.get(document.id) || new Set<string>()
    const nextDeferredNodeIds = new Set(
      document.nodes
        .filter(shouldDeferCanvasNodeContentOnInitialFrame)
        .map((node) => node.id)
        .filter((nodeId) => (
          !releasedNodeIds.has(nodeId)
          && !deferredContentNodeIdsRef.current.has(nodeId)
        ))
    )

    initialContentDeferredNodeIdsRef.current = nextDeferredNodeIds
    setInitialContentDeferredNodeIds(nextDeferredNodeIds)

    const nextContentHydrated = nextDeferredNodeIds.size === 0
    contentHydratedRef.current = nextContentHydrated
    setContentHydrated(nextContentHydrated)
    setContentHydrationRevision((revision) => revision + 1)
  }, [])

  useEffect(() => {
    const setInitialDeferredNodeIds = (nextDeferredNodeIds: Set<string>): void => {
      initialContentDeferredNodeIdsRef.current = nextDeferredNodeIds
      setInitialContentDeferredNodeIds(nextDeferredNodeIds)
    }

    if (!workspaceHydrated) {
      if (contentHydrationCancelRef.current !== null) {
        contentHydrationCancelRef.current()
        contentHydrationCancelRef.current = null
      }
      deferredContentHydrationCancelersRef.current.forEach((cancel) => cancel())
      deferredContentHydrationCancelersRef.current.clear()
      setInitialDeferredNodeIds(new Set())
      deferredContentNodeIdsRef.current = new Set()
      setDeferredContentNodeIds(new Set())
      releasedContentNodeIdsByDocumentRef.current.clear()
      contentHydratedRef.current = false
      setContentHydrated(false)
      return
    }

    const releasedNodeIds = releasedContentNodeIdsByDocumentRef.current.get(activeDocumentId) || new Set<string>()
    const pendingNodeIds = nodes
      .filter(shouldDeferCanvasNodeContentOnInitialFrame)
      .map((node) => node.id)
      .filter((nodeId) => (
        !releasedNodeIds.has(nodeId)
        && !deferredContentNodeIdsRef.current.has(nodeId)
      ))
    const shouldDeferInitialContent = (
      ENABLE_CANVAS_CONTENT_VIRTUALIZATION
      && pendingNodeIds.length >= INITIAL_CANVAS_CONTENT_DEFER_HEAVY_NODE_COUNT
    )

    if (!shouldDeferInitialContent) {
      if (initialContentDeferredNodeIdsRef.current.size > 0) {
        setInitialDeferredNodeIds(new Set())
      }
      if (!contentHydratedRef.current) {
        startCanvasNodeInteractionFastPath()
      }
      contentHydratedRef.current = true
      setContentHydrated(true)
      return
    }

    const nextDeferredNodeIds = new Set(pendingNodeIds)
    const currentDeferredNodeIds = initialContentDeferredNodeIdsRef.current
    const deferredNodeIdsChanged = (
      currentDeferredNodeIds.size !== nextDeferredNodeIds.size
      || Array.from(nextDeferredNodeIds).some((nodeId) => !currentDeferredNodeIds.has(nodeId))
    )
    if (deferredNodeIdsChanged) {
      setInitialDeferredNodeIds(nextDeferredNodeIds)
    }
    contentHydratedRef.current = false
    setContentHydrated(false)

    const hydrateNextInitialContentNode = (): void => {
      contentHydrationCancelRef.current = null
      if (!workspaceHydrated || getActiveDocumentId() !== activeDocumentId) return

      const pendingDeferredNodeIds = initialContentDeferredNodeIdsRef.current
      const nextNodeId = pendingDeferredNodeIds.values().next().value as string | undefined
      if (!nextNodeId) {
        contentHydratedRef.current = true
        setContentHydrated(true)
        return
      }

      const remainingDeferredNodeIds = new Set(pendingDeferredNodeIds)
      remainingDeferredNodeIds.delete(nextNodeId)
      markCanvasDocumentContentNodeReleased(activeDocumentId, nextNodeId)
      setInitialDeferredNodeIds(remainingDeferredNodeIds)
      startCanvasNodeInteractionFastPath()
      if (!contentHydratedRef.current) {
        contentHydratedRef.current = true
        setContentHydrated(true)
      }

      if (remainingDeferredNodeIds.size > 0) {
        contentHydrationCancelRef.current = schedulePostPaintIdle(hydrateNextInitialContentNode)
      }
    }

    contentHydrationCancelRef.current = schedulePostPaintIdle(hydrateNextInitialContentNode)

    return () => {
      if (contentHydrationCancelRef.current !== null) {
        contentHydrationCancelRef.current()
        contentHydrationCancelRef.current = null
      }
    }
  }, [activeDocumentId, contentHydrationRevision, getActiveDocumentId, markCanvasDocumentContentNodeReleased, nodeIdsSignature, workspaceHydrated])

  useEffect(() => {
    if (headerActionsCacheRef.current.size === 0) return
    const activeNodeIds = new Set(nodes.map((node) => node.id))
    for (const nodeId of headerActionsCacheRef.current.keys()) {
      if (!activeNodeIds.has(nodeId)) {
        headerActionsCacheRef.current.delete(nodeId)
      }
    }
  }, [nodeIdsSignature, nodes])

  useEffect(() => {
    if (!aiPickerNodeId) return
    if (nodes.some((node) => node.id === aiPickerNodeId)) return
    setAiPickerNodeId(null)
  }, [aiPickerNodeId, nodes])

  useEffect(() => {
    if (!aiPickerNodeId) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as HTMLElement | null
      if (target?.closest('[data-canvas-ai-picker-root="true"]')) return
      setAiPickerNodeId(null)
    }
    window.addEventListener('pointerdown', onPointerDown, true)
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true)
    }
  }, [aiPickerNodeId])

  useEffect(() => {
    if (!toolbarMenuOpen) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (target && toolbarMenuRef.current?.contains(target)) return
      setToolbarMenuOpen(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setToolbarMenuOpen(false)
    }
    window.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [toolbarMenuOpen])

  useEffect(() => {
    if (!fullscreenViewportNodeId) return
    const fullscreenViewportNode = nodes.find((node) => node.id === fullscreenViewportNodeId)
    if (fullscreenViewportNode?.type === 'viewport') return
    setFullscreenViewportNodeId(null)
  }, [fullscreenViewportNodeId, nodes])

  useEffect(() => {
    if (viewportImmersiveTarget?.host !== 'canvas') return
    const immersiveViewportNode = nodes.find((node) => node.id === viewportImmersiveTarget.canvasNodeId)
    if (immersiveViewportNode?.type === 'viewport') return
    exitViewportImmersive()
  }, [exitViewportImmersive, nodes, viewportImmersiveTarget])

  useEffect(() => {
    if (!fullscreenViewportNodeId) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (viewportImmersiveTarget) {
        event.preventDefault()
        event.stopImmediatePropagation()
        exitViewportImmersive()
        return
      }
      if (isEditableTarget(event.target)) return
      event.preventDefault()
      setFullscreenViewportNodeId(null)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [exitViewportImmersive, fullscreenViewportNodeId, viewportImmersiveTarget])

  useEffect(() => {
    if (!workspaceHydrated) return
    const existingCanvasNodeIds = new Set<string>()
    const currentActiveDocumentId = getActiveDocumentId()
    getDocuments().forEach((document) => {
      const sourceNodes = document.id === currentActiveDocumentId
        ? nodesRef.current
        : document.nodes
      sourceNodes.forEach((node) => {
        existingCanvasNodeIds.add(node.id)
      })
    })
    const storeState = useStore.getState() as {
      viewportInstances: Array<{ id: string; state?: Record<string, unknown> }>
      closeViewport: (id: string) => boolean
    }
    const orphanViewportIds = storeState.viewportInstances
      .filter((instance) => {
        const state = (instance.state || {}) as Record<string, unknown>
        const canvasNodeId = normalizeText(state.canvas_node_id)
        if (!canvasNodeId) return false
        return !existingCanvasNodeIds.has(canvasNodeId)
      })
      .map((instance) => instance.id)

    if (orphanViewportIds.length === 0) return
    orphanViewportIds.forEach((viewportId) => {
      storeState.closeViewport(viewportId)
    })
  }, [activeDocumentId, documents, getActiveDocumentId, getDocuments, nodeIdsSignature, workspaceHydrated])

  useEffect(() => {
    const nodeMap = new Map<string, CanvasWindowNode>(nodesRef.current.map((node) => [node.id, node]))
    setEdges((prev) => {
      const filtered = prev.filter((edge) => isValidCanvasEdge(edge, nodeMap))
      return filtered.length === prev.length ? prev : filtered
    })
  }, [nodeIdsSignature])

  const cancelFocusAnimation = useCallback((): void => {
    if (focusAnimationFrameRef.current !== null) {
      cancelAnimationFrame(focusAnimationFrameRef.current)
      focusAnimationFrameRef.current = null
    }
  }, [])

  const setCanvasViewImmediate = useCallback((nextView: CanvasViewState): void => {
    cancelFocusAnimation()
    const resolvedView = cloneCanvasViewState(nextView)
    viewRef.current = resolvedView
    setView(resolvedView)
  }, [cancelFocusAnimation])

  const animateCanvasViewTo = useCallback((
    targetView: CanvasViewState,
    options?: { durationMs?: number }
  ): void => {
    const resolvedTarget = cloneCanvasViewState(targetView)
    const currentView = cloneCanvasViewState(viewRef.current)
    if (
      currentView.x === resolvedTarget.x
      && currentView.y === resolvedTarget.y
      && currentView.scale === resolvedTarget.scale
    ) {
      return
    }

    cancelFocusAnimation()

    const durationMs = Math.max(0, options?.durationMs ?? CANVAS_FOCUS_ANIMATION_MS)
    if (durationMs === 0) {
      setCanvasViewImmediate(resolvedTarget)
      return
    }

    const startTime = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const animate = (frameTime: number) => {
      const elapsed = Math.max(0, frameTime - startTime)
      const progress = clamp(elapsed / durationMs, 0, 1)
      const eased = easeOutCubic(progress)
      const nextView: CanvasViewState = {
        x: currentView.x + ((resolvedTarget.x - currentView.x) * eased),
        y: currentView.y + ((resolvedTarget.y - currentView.y) * eased),
        scale: currentView.scale + ((resolvedTarget.scale - currentView.scale) * eased),
      }
      viewRef.current = nextView
      setView(nextView)
      if (progress >= 1) {
        focusAnimationFrameRef.current = null
        viewRef.current = resolvedTarget
        setView(resolvedTarget)
        return
      }
      focusAnimationFrameRef.current = requestAnimationFrame(animate)
    }

    const immediateFrameTime = startTime + Math.min(16, durationMs)
    animate(immediateFrameTime)
  }, [cancelFocusAnimation, setCanvasViewImmediate])

  const centerNodeInView = useCallback((
    nodeId: string,
    options?: { animated?: boolean }
  ): void => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return

    const currentViewport = viewportSizeRef.current
    if (currentViewport.width <= 0 || currentViewport.height <= 0) return

    const targetNode = nodesRef.current.find((node) => node.id === normalizedNodeId)
    if (!targetNode) return

    const nextView = buildCenteredCanvasViewForNode(targetNode, currentViewport, viewRef.current)
    if (
      nextView.x === viewRef.current.x
      && nextView.y === viewRef.current.y
      && nextView.scale === viewRef.current.scale
    ) {
      return
    }

    if (options?.animated) {
      animateCanvasViewTo(nextView)
      return
    }

    setCanvasViewImmediate(nextView)
  }, [animateCanvasViewTo, setCanvasViewImmediate])

  const applyWorkspaceDocumentState = useCallback((document: WorkspaceDocument): void => {
    const nextView = cloneCanvasViewState(document.view)
    const nextNodes = document.nodes.map(cloneCanvasNode)
    const nextEdges = document.edges.map(cloneCanvasEdge)
    prepareCanvasDocumentContentHydration(document)
    setCanvasViewImmediate(nextView)
    setSelection(null)
    setNodes(nextNodes)
    nodesRef.current = nextNodes
    setEdges(nextEdges)
    edgesRef.current = nextEdges
    focusedNodeIdRef.current = null
    pendingViewRecoveryDocumentIdRef.current = document.id
  }, [prepareCanvasDocumentContentHydration, setCanvasViewImmediate])

  const recoverDocumentViewIfHidden = useCallback((documentId: string): void => {
    const normalizedDocumentId = normalizeText(documentId)
    if (!normalizedDocumentId) return

    const currentViewport = viewportSizeRef.current
    if (currentViewport.width <= 0 || currentViewport.height <= 0) return

    const sourceDocuments = getDocuments()
    const targetDocument = sourceDocuments.find((document) => document.id === normalizedDocumentId)
    if (!targetDocument || targetDocument.nodes.length === 0) return

    const isActiveDocument = getActiveDocumentId() === normalizedDocumentId
    const activeNodes = isActiveDocument ? nodesRef.current : targetDocument.nodes
    const activeView = isActiveDocument ? viewRef.current : targetDocument.view
    if (activeNodes.length === 0) return
    if (isCanvasViewVisible(activeNodes, activeView, currentViewport)) return

    const recoveredView = fitCanvasViewToNodes(activeNodes, currentViewport)
    if (
      recoveredView.x === activeView.x
      && recoveredView.y === activeView.y
      && recoveredView.scale === activeView.scale
    ) {
      return
    }

    if (isActiveDocument) {
      setCanvasViewImmediate(recoveredView)
    }

    updateDocumentView(normalizedDocumentId, recoveredView)
  }, [getActiveDocumentId, getDocuments, setCanvasViewImmediate, updateDocumentView])

  const revealNodeIfHidden = useCallback((nodeId: string): void => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return

    const currentViewport = viewportSizeRef.current
    if (currentViewport.width <= 0 || currentViewport.height <= 0) return

    const targetNode = nodesRef.current.find((node) => node.id === normalizedNodeId)
    if (!targetNode) return

    const currentView = viewRef.current
    if (isCanvasViewVisible([targetNode], currentView, currentViewport)) return

    const recoveredView = fitCanvasViewToNodes([targetNode], currentViewport)
    if (
      recoveredView.x === currentView.x
      && recoveredView.y === currentView.y
      && recoveredView.scale === currentView.scale
    ) {
      return
    }

    setCanvasViewImmediate(recoveredView)
  }, [setCanvasViewImmediate])

  useLayoutEffect(() => {
    replaceActiveGraphPortRef.current = (document) => {
      applyWorkspaceDocumentState(document)
    }
  }, [applyWorkspaceDocumentState])

  const resetWorkspaceDocumentRenameEditor = useCallback((): void => {
    setEditingDocumentId(null)
    setDocumentNameDraft('')
  }, [])

  const startWorkspaceDocumentRename = useCallback((documentId: string): void => {
    if (!workspaceHydrated) return
    const normalizedDocumentId = normalizeText(documentId)
    if (!normalizedDocumentId) return
    const targetDocument = getDocuments()
      .find((document) => document.id === normalizedDocumentId)
    if (!targetDocument) return
    setEditingDocumentId(normalizedDocumentId)
    setDocumentNameDraft(targetDocument.name)
  }, [getDocuments, workspaceHydrated])

  const commitWorkspaceDocumentRename = useCallback((documentId: string): void => {
    renameDocument(documentId, documentNameDraft)
    resetWorkspaceDocumentRenameEditor()
  }, [documentNameDraft, renameDocument, resetWorkspaceDocumentRenameEditor])

  const switchWorkspaceDocument = useCallback((documentId: string): void => {
    resetWorkspaceDocumentRenameEditor()
    switchDocument(documentId)
  }, [resetWorkspaceDocumentRenameEditor, switchDocument])

  const createWorkspaceDocument = useCallback((): void => {
    resetWorkspaceDocumentRenameEditor()
    createDocument()
  }, [createDocument, resetWorkspaceDocumentRenameEditor])

  const closeWorkspaceDocument = useCallback((documentId: string): void => {
    resetWorkspaceDocumentRenameEditor()
    closeDocument(documentId)
  }, [closeDocument, resetWorkspaceDocumentRenameEditor])

  // Right-click on a canvas tab: the discoverable path to rename (double-click/F2 stay as shortcuts).
  const openWorkspaceTabContextMenu = useCallback((event: React.MouseEvent<HTMLElement>, documentId: string): void => {
    event.preventDefault()
    event.stopPropagation()
    if (!workspaceHydrated) return
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const viewportRect = viewportNode.getBoundingClientRect()
    const tabRect = event.currentTarget.getBoundingClientRect()
    const menuWidth = 224
    setCanvasContextMenu(null)
    setNodeContextMenu(null)
    setEdgeContextMenu(null)
    setTabContextMenu({
      documentId,
      x: clamp(tabRect.left - viewportRect.left, 12, Math.max(12, viewportRect.width - menuWidth - 12)),
      y: Math.max(12, tabRect.bottom - viewportRect.top + 4),
    })
  }, [workspaceHydrated])

  const handleWorkspaceTabContextMenuAction = useCallback((actionId: 'rename' | 'close'): void => {
    const menu = tabContextMenu
    setTabContextMenu(null)
    if (!menu) return
    if (actionId === 'close') {
      closeWorkspaceDocument(menu.documentId)
      return
    }
    if (menu.documentId !== activeDocumentId) {
      switchWorkspaceDocument(menu.documentId)
    }
    startWorkspaceDocumentRename(menu.documentId)
  }, [activeDocumentId, closeWorkspaceDocument, startWorkspaceDocumentRename, switchWorkspaceDocument, tabContextMenu])

  const handleSaveWorkspace = useCallback(async (): Promise<void> => {
    await saveWorkspace()
  }, [saveWorkspace])

  const handleLoadWorkspace = useCallback(async (): Promise<void> => {
    await loadWorkspace()
  }, [loadWorkspace])

  const handleClearCanvas = useCallback((): void => {
    clearActiveDocument()
  }, [clearActiveDocument])

  useEffect(() => {
    if (!workspaceHydrated) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (isEditableTarget(event.target)) return
      if (!(event.metaKey || event.ctrlKey) || event.altKey) return
      const key = event.key.toLowerCase()
      if (key === 's') {
        event.preventDefault()
        void handleSaveWorkspace()
        return
      }
      if (key === 'l') {
        event.preventDefault()
        void handleLoadWorkspace()
        return
      }
      if (key === 'backspace' && event.shiftKey) {
        event.preventDefault()
        handleClearCanvas()
      }
    }
    window.addEventListener('keydown', onKeyDown, { passive: false })
    return () => {
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [handleClearCanvas, handleLoadWorkspace, handleSaveWorkspace, workspaceHydrated])

  const renderScale = useMemo(() => view.scale, [view.scale])
  const stageTransform = useMemo(() => formatCanvasStageTransform(view), [view])

  const updateViewportMetrics = useCallback(() => {
    const node = viewportRef.current
    if (!node) return
    const rect = node.getBoundingClientRect()
    const nextWidth = Math.max(0, Math.round(rect.width))
    const nextHeight = Math.max(0, Math.round(rect.height))
    setViewportSize((prev) => {
      if (prev.width === nextWidth && prev.height === nextHeight) {
        return prev
      }
      return {
        width: nextWidth,
        height: nextHeight,
      }
    })
  }, [])

  useEffect(() => {
    updateViewportMetrics()
    const node = viewportRef.current
    if (!node) return

    const observer = new ResizeObserver(updateViewportMetrics)
    observer.observe(node)
    window.addEventListener('resize', updateViewportMetrics, { passive: true })

    return () => {
      observer.disconnect()
      window.removeEventListener('resize', updateViewportMetrics)
    }
  }, [updateViewportMetrics])

  useEffect(() => {
    const pendingDocumentId = pendingViewRecoveryDocumentIdRef.current
    if (!pendingDocumentId) return
    if (viewportSize.width <= 0 || viewportSize.height <= 0) return
    recoverDocumentViewIfHidden(pendingDocumentId)
    pendingViewRecoveryDocumentIdRef.current = null
  }, [recoverDocumentViewIfHidden, viewportSize.height, viewportSize.width, activeDocumentId, nodes])

  useEffect(() => {
    return () => {
      panCleanupRef.current?.()
      panCleanupRef.current = null
      edgeCleanupRef.current?.()
      edgeCleanupRef.current = null
      cancelFocusAnimation()
    }
  }, [cancelFocusAnimation])

  const spawnNode = useCallback((type: CanvasWindowType, options?: {
    anchor?: { x: number; y: number }
    anchorOrigin?: 'top-left' | 'center'
    size?: { width: number; height: number }
    data?: Partial<CanvasWindowNode['data']>
  }): string | undefined => {
    const prevNodes = nodesRef.current
    const id = allocateNodeId()
    const nextZ = allocateZ()
    const anchor = options?.anchor
    const currentView = viewRef.current
    const currentViewport = viewportSizeRef.current
    const scale = currentView.scale > 0 ? currentView.scale : 1
    const hasValidAnchor = Boolean(anchor && isFiniteNumber(anchor.x) && isFiniteNumber(anchor.y))
    const fallbackScreenX = currentViewport.width > 0 ? currentViewport.width / 2 : 540
    const fallbackScreenY = currentViewport.height > 0 ? currentViewport.height / 2 : 360
    const isMediaNode = type === 'media'
    const sessionId = isMediaNode ? null : (options?.data?.sessionId || generateClientSessionId())
    const sessionKey = isMediaNode
      ? `media-${id}`
      : (normalizeText(options?.data?.sessionKey) || (sessionId as string))
    const bindMode = resolveNodeBindMode(type, options?.data)
    const targetAiId = normalizeText(options?.data?.targetAiId || options?.data?.aiInstanceId) || undefined
    const collapsed = type === 'chat' ? normalizeBoolean(options?.data?.collapsed) : false
    const initialSize = options?.size ?? getNodeDefaultSize(type, { collapsed })
    const anchorOrigin = options?.anchorOrigin === 'center' ? 'center' : 'top-left'
    const toWorldCoords = (screenX: number, screenY: number): { x: number; y: number } => ({
      x: (screenX - currentView.x) / scale,
      y: (screenY - currentView.y) / scale,
    })
    const world = hasValidAnchor
      ? toWorldCoords(anchor!.x, anchor!.y)
      : toWorldCoords(fallbackScreenX, fallbackScreenY)
    const overlapIndex = prevNodes.length % 4
    const baseX = hasValidAnchor
      ? Math.round(anchorOrigin === 'center' ? world.x - initialSize.width / 2 : world.x)
      : Math.round(world.x - initialSize.width / 2 + overlapIndex * 18)
    const baseY = hasValidAnchor
      ? Math.round(anchorOrigin === 'center' ? world.y - initialSize.height / 2 : world.y)
      : Math.round(world.y - initialSize.height / 2 + overlapIndex * 16)
    const nodeData: CanvasWindowNode['data'] = {
      bindMode,
      targetAiId,
      aiInstanceId: targetAiId,
      sessionId,
      sessionKey,
      aiName: options?.data?.aiName,
      boundAiId: undefined,
      boundAiName: undefined,
      collapsed,
      expandedWidth: collapsed ? WINDOW_DEFAULTS.chat.width : undefined,
      expandedHeight: collapsed ? WINDOW_DEFAULTS.chat.height : undefined,
      collapsedWidth: collapsed ? initialSize.width : undefined,
      collapsedHeight: collapsed ? initialSize.height : undefined,
      mediaKind: options?.data?.mediaKind,
      mediaRef: options?.data?.mediaRef,
      mediaMime: options?.data?.mediaMime,
      naturalWidth: options?.data?.naturalWidth,
      naturalHeight: options?.data?.naturalHeight,
      mediaSource: options?.data?.mediaSource,
      mediaStatus: options?.data?.mediaStatus,
      objectUrl: options?.data?.objectUrl,
    }

    const node: CanvasWindowNode = {
      id,
      type,
      title: getWindowTitle(type, nodeData),
      data: nodeData,
      layout: normalizeNodeLayout(type, {
        x: baseX,
        y: baseY,
        width: initialSize.width,
        height: initialSize.height,
        z: nextZ,
      }, collapsed),
    }

    if (!isValidCanvasNode(node)) {
      console.warn('[WorkspaceCanvas] invalid node payload blocked', { node })
      return
    }

    const activeDocumentId = getActiveDocumentId()
    if (shouldDeferCanvasNodeContentAfterSpawn(node)) {
      deferCanvasNodeContentUntilAfterPaint(node.id, activeDocumentId)
    } else if (shouldDeferCanvasNodeContentOnInitialFrame(node)) {
      markCanvasDocumentContentNodeReleased(activeDocumentId, node.id)
    }

    const nextNodes = [...prevNodes, node]
    nodesRef.current = nextNodes
    setNodes(nextNodes)
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'node_created',
      payload: {
        nodeId: node.id,
        nodeType: node.type,
      },
    })
    return node.id
  }, [allocateNodeId, allocateZ, deferCanvasNodeContentUntilAfterPaint, getActiveDocumentId, markCanvasDocumentContentNodeReleased])

  const patchNodeData = useCallback((nodeId: string, patch: Partial<CanvasWindowNode['data']>) => {
    const prevNodes = nodesRef.current
    let changed = false
    const nextNodes = prevNodes.map((existing) => {
      if (existing.id !== nodeId) return existing
      changed = true
      return { ...existing, data: { ...existing.data, ...patch } }
    })
    if (!changed) return
    nodesRef.current = nextNodes
    setNodes(nextNodes)
  }, [])

  const spawnMediaNode = useCallback((request: CanvasMediaSpawnRequest): string | undefined => (
    spawnNode('media', {
      anchor: request.anchor,
      anchorOrigin: request.anchorOrigin,
      size: request.size,
      data: request.data,
    })
  ), [spawnNode])

  const { ingestFiles: ingestCanvasMediaFiles } = useCanvasMediaIngestion({
    spawnMediaNode,
    patchMediaNode: patchNodeData,
  })

  // Last pointer position over the canvas (client coords), so Ctrl/Cmd+V lands where the user is
  // looking — the same placement rule drop uses. Cleared when the pointer leaves the canvas.
  const lastCanvasPointerRef = useRef<{ x: number; y: number } | null>(null)
  useEffect(() => {
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const onPointerMove = (event: PointerEvent) => {
      lastCanvasPointerRef.current = { x: event.clientX, y: event.clientY }
    }
    const onPointerLeave = () => {
      lastCanvasPointerRef.current = null
    }
    viewportNode.addEventListener('pointermove', onPointerMove, { passive: true })
    viewportNode.addEventListener('pointerleave', onPointerLeave, { passive: true })
    return () => {
      viewportNode.removeEventListener('pointermove', onPointerMove)
      viewportNode.removeEventListener('pointerleave', onPointerLeave)
    }
  }, [])

  // Ctrl/Cmd+V: paste clipboard images/videos (screenshots, "Copy image", files copied in the OS
  // file manager, or a canvas image copied with Ctrl/Cmd+C) as media nodes. Text inputs keep their
  // native paste; pastes aimed at other surfaces (modals, side panels) are left alone.
  useEffect(() => {
    if (!workspaceHydrated) return
    const onPaste = (event: ClipboardEvent) => {
      if (event.defaultPrevented || canvasInteractionLocked) return
      if (isEditableTarget(event.target)) return
      const viewportNode = viewportRef.current
      if (!viewportNode) return
      const target = event.target instanceof Node ? event.target : null
      const shell = viewportNode.closest('.workspace-canvas-shell') ?? viewportNode
      const aimedAtCanvas = !target
        || target === document.body
        || target === document.documentElement
        || shell.contains(target)
      if (!aimedAtCanvas) return

      const files = extractCanvasClipboardFiles(event.clipboardData)
      if (files.length === 0) return

      const rect = viewportNode.getBoundingClientRect()
      const pointer = lastCanvasPointerRef.current
      const pointerInside = Boolean(
        pointer
        && pointer.x >= rect.left && pointer.x <= rect.right
        && pointer.y >= rect.top && pointer.y <= rect.bottom
      )
      const anchor = pointerInside && pointer
        ? { x: pointer.x - rect.left, y: pointer.y - rect.top }
        : { x: rect.width / 2, y: rect.height / 2 }
      const accepted = ingestCanvasMediaFiles(files, anchor, { source: 'paste', anchorOrigin: 'center' })
      if (accepted > 0) {
        event.preventDefault()
      }
    }
    document.addEventListener('paste', onPaste)
    return () => {
      document.removeEventListener('paste', onPaste)
    }
  }, [canvasInteractionLocked, ingestCanvasMediaFiles, workspaceHydrated])

  const provisionViewportForEntity = useCallback((sourceNode: CanvasWindowNode, resolved: ResolvedAIContext): string | null => {
    const sourceNodeId = normalizeText(sourceNode.id)
    const boundAiId = normalizeText(resolved.aiId || resolveNodeTargetAiId(sourceNode.data))
    if (!sourceNodeId || !boundAiId) return null
    const boundAiName = normalizeText(resolved.aiName || sourceNode.data.aiName) || undefined
    const defaults = WINDOW_DEFAULTS.viewport
    const nextZ = allocateZ()
    const viewportId = allocateNodeId()
    const sessionId = generateClientSessionId()

    const activeDocumentId = getActiveDocumentId()

    setNodes((prev) => {
      const latestSourceNode = prev.find((node) => node.id === sourceNodeId)
      if (!latestSourceNode || !isEntityNode(latestSourceNode)) {
        return prev
      }

      const viewportData: CanvasWindowNode['data'] = {
        bindMode: 'pinned',
        targetAiId: boundAiId,
        aiInstanceId: boundAiId,
        aiName: boundAiName,
        boundAiId,
        boundAiName,
        sessionId,
        sessionKey: sessionId,
        collapsed: false,
      }
      const viewportNode: CanvasWindowNode = {
        id: viewportId,
        type: 'viewport',
        title: getWindowTitle('viewport', viewportData),
        data: viewportData,
        layout: normalizeNodeLayout('viewport', {
          x: Math.round(latestSourceNode.layout.x + latestSourceNode.layout.width + 44),
          y: Math.round(latestSourceNode.layout.y + 20),
          width: defaults.width,
          height: defaults.height,
          z: nextZ,
        }),
      }
      if (!isValidCanvasNode(viewportNode)) {
        return prev
      }
      // User-spawned viewport runtime is not startup restore work. Mark it released
      // before the node-id hydration effect runs, otherwise the new viewport is
      // mistaken for an initial heavy node and every existing canvas surface is
      // temporarily replaced by its skeleton.
      markCanvasDocumentContentNodeReleased(activeDocumentId, viewportNode.id)
      const nextNodes = [...prev, viewportNode]
      nodesRef.current = nextNodes
      return nextNodes
    })

    const nextEdge: CanvasBindingEdge = {
      id: allocateEdgeId(),
      sourceId: sourceNodeId,
      targetId: viewportId,
      createdAt: Date.now(),
      boundAiId,
      boundAiName,
      boundBindMode: 'pinned',
    }

    setEdges((prev) => {
      const nextEdges = prev.filter((edge) => edge.targetId !== viewportId)
      const merged = [...nextEdges, nextEdge]
      edgesRef.current = merged
      return merged
    })
    focusedNodeIdRef.current = viewportId
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'node_created',
      payload: {
        nodeId: viewportId,
        nodeType: 'viewport',
        provisionedBy: sourceNodeId,
      },
    })
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'edge_connected',
      payload: {
        edgeId: nextEdge.id,
        sourceId: sourceNodeId,
        targetId: viewportId,
        boundAiId,
      },
    })
    return viewportId
  }, [allocateEdgeId, allocateNodeId, allocateZ, getActiveDocumentId, markCanvasDocumentContentNodeReleased])

  const closeNode = useCallback((nodeId: string) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    const prevNodes = nodesRef.current
    const nextNodes = prevNodes.filter((node) => node.id !== normalizedNodeId)
    if (nextNodes.length === prevNodes.length) return
    const prevEdges = edgesRef.current
    const nextEdges = prevEdges.filter((edge) => edge.sourceId !== normalizedNodeId && edge.targetId !== normalizedNodeId)
    const removedEdgeCount = prevEdges.length - nextEdges.length
    nodesRef.current = nextNodes
    edgesRef.current = nextEdges
    setSelection((current) => {
      if (!current) return current
      if (current.kind === 'node' && current.id === normalizedNodeId) return null
      if (current.kind === 'edge' && prevEdges.some((edge) => edge.id === current.id && (edge.sourceId === normalizedNodeId || edge.targetId === normalizedNodeId))) {
        return null
      }
      return current
    })
    if (focusedNodeIdRef.current === normalizedNodeId) {
      focusedNodeIdRef.current = null
    }
    setNodes(nextNodes)
    setEdges(nextEdges)
    setPendingEdge((current) => (current?.sourceId === normalizedNodeId ? null : current))
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'node_removed',
      payload: {
        nodeId: normalizedNodeId,
      },
    })
    if (removedEdgeCount > 0) {
      emitCanvasSyncOperation({
        workspaceId: CANVAS_WORKSPACE_ID,
        documentId: getActiveDocumentId(),
        type: 'edge_removed',
        payload: {
          reason: 'node_removed',
          nodeId: normalizedNodeId,
          count: removedEdgeCount,
        },
      })
    }
  }, [getActiveDocumentId])

  const handleNodeSelection = useCallback((nodeId: string) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    setSelection((current) => (
      current?.kind === 'node' && current.id === normalizedNodeId
        ? current
        : { kind: 'node', id: normalizedNodeId }
    ))
  }, [])

  const handleEdgeSelection = useCallback((edgeId: string) => {
    const normalizedEdgeId = normalizeText(edgeId)
    if (!normalizedEdgeId) return
    setSelection((current) => (
      current?.kind === 'edge' && current.id === normalizedEdgeId
        ? current
        : { kind: 'edge', id: normalizedEdgeId }
    ))
  }, [])

  const clearSelection = useCallback(() => {
    setSelection((current) => (current ? null : current))
  }, [])

  const focusNode = useCallback((
    nodeId: string,
    options?: { camera?: 'none' | 'reveal' | 'center'; animated?: boolean }
  ) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    focusedNodeIdRef.current = normalizedNodeId
    setNodes((prev) => {
      let targetIndex = -1
      const currentTopZ = getCurrentZ()
      for (let index = 0; index < prev.length; index += 1) {
        const current = prev[index]
        if (current.id === normalizedNodeId) {
          targetIndex = index
          break
        }
      }
      if (targetIndex < 0) return prev

      const targetNode = prev[targetIndex]
      const targetZ = targetNode.layout.z || 0
      if (targetZ >= currentTopZ) {
        return prev
      }

      const nextZ = allocateZ()
      const next = [...prev]
      next[targetIndex] = {
        ...targetNode,
        layout: {
          ...targetNode.layout,
          z: nextZ,
        },
      }
      nodesRef.current = next
      return next
    })

    const cameraMode = options?.camera ?? 'reveal'
    if (cameraMode === 'none') return
    if (cameraMode === 'center') {
      centerNodeInView(normalizedNodeId, { animated: options?.animated })
      return
    }
    revealNodeIfHidden(normalizedNodeId)
  }, [allocateZ, centerNodeInView, getCurrentZ, revealNodeIfHidden])

  const findTopNodeIdByType = useCallback((type: CanvasWindowType): string | null => {
    const matched = [...nodesRef.current]
      .filter((node) => node.type === type)
      .sort((a, b) => (b.layout.z ?? 0) - (a.layout.z ?? 0))[0]
    return matched?.id || null
  }, [])

  const focusOrSpawnSingletonNode = useCallback((type: CanvasWindowType, options?: {
    anchor?: { x: number; y: number }
    data?: Partial<CanvasWindowNode['data']>
  }) => {
    const existingNodeId = findTopNodeIdByType(type)
    if (existingNodeId) {
      focusNode(existingNodeId, { camera: 'center', animated: true })
      return existingNodeId
    }
    spawnNode(type, options)
    return null
  }, [findTopNodeIdByType, focusNode, spawnNode])

  const openExplorerPalette = useCallback((
    view: CanvasExplorerPaletteViewId,
    options?: { anchor?: { x: number; y: number } }
  ) => {
    const typeByView: Record<CanvasExplorerPaletteViewId, CanvasWindowType> = {
      ai: 'explorer',
      files: 'files',
      search: 'search',
      plugins: 'plugins',
    }
    const targetType = typeByView[view]
    return focusOrSpawnSingletonNode(targetType, options)
  }, [focusOrSpawnSingletonNode])

  const fitNodesInView = useCallback(() => {
    if (canvasInteractionLocked) return
    const currentViewport = viewportSizeRef.current
    if (currentViewport.width <= 0 || currentViewport.height <= 0) return
    const activeNodes = nodesRef.current
    if (activeNodes.length === 0) {
      setCanvasViewImmediate(DEFAULT_VIEW)
      return
    }
    setCanvasViewImmediate(fitCanvasViewToNodes(activeNodes, currentViewport))
  }, [canvasInteractionLocked, setCanvasViewImmediate])

  const runCanvasContextMenuAction = useCallback((
    actionId: CanvasContextMenuActionId,
    anchor: { x: number; y: number }
  ) => {
    if (canvasInteractionLocked) return
    if (actionId === 'chat') {
      spawnNode('chat', { anchor, data: { collapsed: true } })
      return
    }
    if (actionId === 'explorer') {
      openExplorerPalette('ai', { anchor })
      return
    }
    if (actionId === 'files') {
      openExplorerPalette('files', { anchor })
      return
    }
    if (actionId === 'search') {
      openExplorerPalette('search', { anchor })
      return
    }
    if (actionId === 'viewport') {
      focusOrSpawnSingletonNode('viewport', { anchor })
      return
    }
    if (actionId === 'fit') {
      fitNodesInView()
      return
    }
    setCanvasViewImmediate(DEFAULT_VIEW)
  }, [canvasInteractionLocked, fitNodesInView, focusOrSpawnSingletonNode, openExplorerPalette, setCanvasViewImmediate, spawnNode])

  const updateNodeLayout = useCallback((
    nodeId: string,
    nextLayout: FloatingPaletteLayout,
    options?: { commit?: boolean; skipMemoryUpdate?: boolean }
  ) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    const prevNodes = nodesRef.current
    let changed = false
    let nextLayoutSnapshot: FloatingPaletteLayout | null = null
    const nextNodes = prevNodes.map((node) => {
      if (node.id !== normalizedNodeId) return node
      const normalizedBase = normalizeNodeLayout(node.type, {
        ...nextLayout,
        z: node.layout.z,
      }, node.data.collapsed === true)
      const normalized = options?.commit
        ? normalizeNodeLayout(node.type, snapNodeLayoutToDefaultSize(node, normalizedBase), node.data.collapsed === true)
        : normalizedBase

      const nextData = options?.skipMemoryUpdate ? node.data : (() => {
        if (node.type !== 'chat') return node.data
        if (node.data.collapsed === true) {
          if (node.data.collapsedWidth === normalized.width && node.data.collapsedHeight === normalized.height) {
            return node.data
          }
          return {
            ...node.data,
            collapsedWidth: normalized.width,
            collapsedHeight: normalized.height,
          }
        }
        if (node.data.expandedWidth === normalized.width && node.data.expandedHeight === normalized.height) {
          return node.data
        }
        return {
          ...node.data,
          expandedWidth: normalized.width,
          expandedHeight: normalized.height,
        }
      })()

      if (
        normalized.x === node.layout.x
        && normalized.y === node.layout.y
        && normalized.width === node.layout.width
        && normalized.height === node.layout.height
        && normalized.z === node.layout.z
        && nextData === node.data
      ) {
        return node
      }
      changed = true
      nextLayoutSnapshot = normalized
      return {
        ...node,
        data: nextData,
        layout: normalized,
      }
    })
    if (!changed) return
    nodesRef.current = nextNodes
    setNodes(nextNodes)
    const layoutSnapshot = nextLayoutSnapshot as FloatingPaletteLayout | null
    if (layoutSnapshot) {
      emitCanvasSyncOperation({
        workspaceId: CANVAS_WORKSPACE_ID,
        documentId: getActiveDocumentId(),
        type: 'node_layout_updated',
        payload: {
          nodeId: normalizedNodeId,
          x: layoutSnapshot.x,
          y: layoutSnapshot.y,
          width: layoutSnapshot.width,
          height: layoutSnapshot.height,
          z: layoutSnapshot.z,
        },
      })
    }
  }, [])

  const updateScreenSpaceNodeLayout = useCallback((
    nodeId: string,
    nextLayout: FloatingPaletteLayout,
    options?: { commit?: boolean; skipMemoryUpdate?: boolean }
  ) => {
    updateNodeLayout(nodeId, projectNodeLayoutToWorld(nextLayout, viewRef.current), options)
  }, [updateNodeLayout])

  const resetNodeSize = useCallback((nodeId: string) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    const targetNode = nodesRef.current.find((node) => node.id === normalizedNodeId)
    if (!targetNode) return
    const collapsed = targetNode.type === 'chat' && targetNode.data.collapsed === true
    const baseline = getNodeDefaultSize(targetNode.type, { collapsed })
    updateNodeLayout(normalizedNodeId, {
      ...targetNode.layout,
      width: baseline.width,
      height: baseline.height,
      z: targetNode.layout.z,
    }, { commit: true })
  }, [updateNodeLayout])

  const updateNodeSessionSelection = useCallback((
    nodeId: string,
    selection: { sessionId: string | null; sessionKey: string }
  ) => {
    const normalizedSessionId = normalizeText(selection.sessionId) || null
    const normalizedSessionKey = normalizeText(selection.sessionKey) || normalizedSessionId
    if (!normalizedSessionId && !normalizedSessionKey) return
    setNodes((prev) => {
      let changed = false
      const next = prev.map((node) => {
        if (node.id !== nodeId || node.type !== 'chat') return node
        const currentSessionId = normalizeText(node.data.sessionId) || null
        const currentSessionKey = normalizeText(node.data.sessionKey || node.data.sessionId)
        const nextSessionKey = normalizedSessionKey || currentSessionKey
        if (currentSessionId === normalizedSessionId && currentSessionKey === nextSessionKey) return node
        changed = true
        return {
          ...node,
          data: {
            ...node.data,
            sessionId: normalizedSessionId,
            sessionKey: nextSessionKey,
          },
        }
      })
      if (!changed) return prev
      nodesRef.current = next
      return next
    })
  }, [])

  const toggleNodeCollapse = useCallback((nodeId: string) => {
    setNodes((prev) => prev.map((node) => {
      if (node.id !== nodeId || node.type !== 'chat') return node

      const willCollapse = node.data.collapsed !== true
      const nextData: CanvasWindowNode['data'] = {
        ...node.data,
        collapsed: willCollapse,
      }

      let nextLayout = node.layout
      if (willCollapse) {
        nextData.expandedWidth = node.layout.width
        nextData.expandedHeight = node.layout.height
        const collapsedBaseline = getNodeDefaultSize('chat', { collapsed: true })
        nextLayout = normalizeNodeLayout('chat', {
          ...node.layout,
          width: node.data.collapsedWidth || collapsedBaseline.width,
          height: node.data.collapsedHeight || collapsedBaseline.height,
        }, true)
      } else {
        nextData.collapsedWidth = node.layout.width
        nextData.collapsedHeight = node.layout.height
        const expandedBaseline = getNodeDefaultSize('chat', { collapsed: false })
        nextLayout = normalizeNodeLayout('chat', {
          ...node.layout,
          width: Math.max(node.data.expandedWidth || expandedBaseline.width, WINDOW_DEFAULTS.chat.minWidth),
          height: Math.max(node.data.expandedHeight || expandedBaseline.height, WINDOW_DEFAULTS.chat.minHeight),
        }, false)
      }

      return {
        ...node,
        data: nextData,
        layout: nextLayout,
        title: getWindowTitle(node.type, nextData),
      }
    }))
  }, [])

  const upsertBindingEdge = useCallback((sourceId: string, targetId: string) => {
    if (!sourceId || !targetId || sourceId === targetId) return
    const nodeMap = new Map<string, CanvasWindowNode>(nodesRef.current.map((node) => [node.id, node]))
    const sourceNode = nodeMap.get(sourceId)
    const targetNode = nodeMap.get(targetId)
    if (!sourceNode || !targetNode) return

    const relation: CanvasEdgeRelation = isViewportOpenSourceNode(sourceNode) && isViewportNode(targetNode)
      ? 'viewport_open'
      : 'context'

    let boundAiId: string | undefined
    let boundAiName: string | undefined
    if (relation === 'context') {
      if (!isEntityNode(sourceNode)) return
      const resolvedSource = resolveEntityContextForNode(sourceNode, {
        aiInstances,
        currentAiId: currentAI?.ai_instance_id,
      })
      boundAiId = normalizeText(resolvedSource?.aiId) || undefined
      if (!boundAiId) {
        console.warn("[WorkspaceCanvas] blocked edge bind without resolved ai context", { sourceId, targetId })
        return
      }
      boundAiName = normalizeText(resolvedSource?.aiName) || undefined
    }

    const nextEdge: CanvasBindingEdge = {
      id: allocateEdgeId(),
      sourceId,
      targetId,
      createdAt: Date.now(),
      relation,
      boundAiId,
      boundAiName,
      boundBindMode: relation === 'context' ? 'pinned' : undefined,
    }
    if (!isValidCanvasEdge(nextEdge, nodeMap)) return
    setEdges((prev) => {
      const existingForTarget = relation === 'context'
        ? prev.find((edge) => isCanvasEdgeContextRelation(edge) && edge.targetId === targetId)
        : null
      if (
        relation === 'context'
        && existingForTarget
        && existingForTarget.sourceId === sourceId
        && normalizeText(existingForTarget.boundAiId) === (boundAiId || '')
      ) {
        return prev
      }
      if (
        relation === 'viewport_open'
        && prev.some((edge) => isCanvasEdgeViewportOpenRelation(edge) && edge.sourceId === sourceId && edge.targetId === targetId)
      ) {
        return prev
      }
      const kept = prev.filter((edge) => {
        if (relation === 'context') {
          return !(isCanvasEdgeContextRelation(edge) && edge.targetId === targetId)
        }
        return !(isCanvasEdgeViewportOpenRelation(edge) && edge.sourceId === sourceId)
      })
      const merged = [...kept, nextEdge]
      edgesRef.current = merged
      return merged
    })
    if (relation === 'context') {
      setNodes((prev) => {
        let changed = false
        const next = prev.map((node) => {
          if (node.id !== targetId || !isInstrumentNode(node)) return node
          const currentBoundAiId = normalizeText(node.data.boundAiId || resolveNodeTargetAiId(node.data))
          const nextBoundAiName = normalizeText(nextEdge.boundAiName)
          const currentBoundAiName = normalizeText(node.data.boundAiName || node.data.aiName)
          if (
            node.data.bindMode === 'pinned'
            && currentBoundAiId === (boundAiId || '')
            && currentBoundAiName === nextBoundAiName
          ) {
            return node
          }
          const nextData: CanvasWindowNode['data'] = {
            ...node.data,
            bindMode: 'pinned',
            targetAiId: boundAiId,
            aiInstanceId: boundAiId,
            aiName: nextEdge.boundAiName || node.data.aiName,
            boundAiId,
            boundAiName: nextEdge.boundAiName || undefined,
          }
          changed = true
          return {
            ...node,
            data: nextData,
            title: getWindowTitle(node.type, nextData),
          }
        })
        if (!changed) return prev
        nodesRef.current = next
        return next
      })
    }
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'edge_connected',
      payload: {
        edgeId: nextEdge.id,
        sourceId,
        targetId,
        relation,
        boundAiId: boundAiId || null,
      },
    })
  }, [aiInstances, allocateEdgeId, currentAI?.ai_instance_id, getActiveDocumentId])

  const clearPendingEdgeLink = useCallback(() => {
    edgeCleanupRef.current?.()
    edgeCleanupRef.current = null
    pendingEdgeRef.current = null
    setPendingEdge((current) => (current ? null : current))
  }, [])

  const beginEdgeLink = useCallback((event: React.PointerEvent<HTMLElement>, sourceId: string) => {
    event.preventDefault()
    event.stopPropagation()
    if (canvasInteractionLocked || isPanningRef.current) return
    clearPendingEdgeLink()
    const sourceNode = nodesRef.current.find((node) => node.id === sourceId)
    if (!sourceNode || !isCanvasEdgeSourceNode(sourceNode)) return

    focusNode(sourceId)
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const rect = viewportNode.getBoundingClientRect()

    const pointerState: PendingEdgeLink = {
      sourceId,
      pointerX: event.clientX - rect.left,
      pointerY: event.clientY - rect.top,
    }
    pendingEdgeRef.current = pointerState
    setPendingEdge(pointerState)

    const pointerId = event.pointerId
    const onMove = (moveEvent: PointerEvent) => {
      if (moveEvent.pointerId !== pointerId) return
      const next: PendingEdgeLink = {
        sourceId,
        pointerX: moveEvent.clientX - rect.left,
        pointerY: moveEvent.clientY - rect.top,
      }
      pendingEdgeRef.current = next
      setPendingEdge(next)
    }

    const onUp = (upEvent: PointerEvent) => {
      if (upEvent.pointerId !== pointerId) return
      const resolvedTargetId = findCanvasEdgeDropTarget(
        sourceId,
        upEvent.clientX - rect.left,
        upEvent.clientY - rect.top,
        nodesRef.current,
        viewRef.current
      )
      pendingEdgeRef.current = null
      clearPendingEdgeLink()
      if (!resolvedTargetId) return
      upsertBindingEdge(sourceId, resolvedTargetId)
      focusNode(resolvedTargetId)
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
    edgeCleanupRef.current = cleanup
    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerup', onUp, { passive: true })
    window.addEventListener('pointercancel', onUp, { passive: true })
  }, [canvasInteractionLocked, clearPendingEdgeLink, focusNode, upsertBindingEdge])

  const completeEdgeLink = useCallback((event: React.PointerEvent<HTMLElement>, targetId: string) => {
    event.preventDefault()
    event.stopPropagation()
    const pending = pendingEdgeRef.current
    if (!pending) return
    const sourceNode = nodesRef.current.find((node) => node.id === pending.sourceId)
    const targetNode = nodesRef.current.find((node) => node.id === targetId)
    const acceptsTarget = sourceNode && isViewportOpenSourceNode(sourceNode)
      ? Boolean(targetNode && isViewportNode(targetNode))
      : Boolean(targetNode && isInstrumentNode(targetNode))
    if (!acceptsTarget) {
      clearPendingEdgeLink()
      return
    }
    upsertBindingEdge(pending.sourceId, targetId)
    pendingEdgeRef.current = null
    clearPendingEdgeLink()
    focusNode(targetId)
  }, [clearPendingEdgeLink, focusNode, upsertBindingEdge])

  const disconnectInstrumentNode = useCallback((targetId: string) => {
    const normalizedTargetId = normalizeText(targetId)
    if (!normalizedTargetId) return
    const prevEdges = edgesRef.current
    const nextEdges = prevEdges.filter((edge) => edge.targetId !== normalizedTargetId)
    const removedEdgeCount = prevEdges.length - nextEdges.length
    edgesRef.current = nextEdges
    setEdges(nextEdges)
    setSelection((current) => {
      if (!current) return current
      if (current.kind === 'edge' && prevEdges.some((edge) => edge.id === current.id && edge.targetId === normalizedTargetId)) {
        return null
      }
      return current
    })
    setNodes((prev) => {
      const nextNodes = prev.map((node) => {
        if (node.id !== normalizedTargetId || !isInstrumentNode(node)) return node
        const nextData: CanvasWindowNode['data'] = {
          ...node.data,
          bindMode: 'global',
          targetAiId: undefined,
          aiInstanceId: undefined,
          boundAiId: undefined,
          boundAiName: undefined,
        }
        const currentBoundAiId = normalizeText(node.data.boundAiId || resolveNodeTargetAiId(node.data))
        if (!currentBoundAiId && node.data.bindMode !== 'pinned') return node
        return {
          ...node,
          data: nextData,
          title: getWindowTitle(node.type, nextData),
        }
      })
      nodesRef.current = nextNodes
      return nextNodes
    })
    if (removedEdgeCount > 0) {
      emitCanvasSyncOperation({
        workspaceId: CANVAS_WORKSPACE_ID,
        documentId: getActiveDocumentId(),
        type: 'edge_removed',
        payload: {
          reason: 'instrument_disconnected',
          targetId: normalizedTargetId,
          count: removedEdgeCount,
        },
      })
    }
  }, [getActiveDocumentId])

  const removeBindingEdge = useCallback((edgeId: string) => {
    const normalizedEdgeId = normalizeText(edgeId)
    if (!normalizedEdgeId) return
    const targetEdge = edgesRef.current.find((edge) => edge.id === normalizedEdgeId)
    if (!targetEdge) return
    const targetNode = nodesRef.current.find((node) => node.id === targetEdge.targetId)
    if (isCanvasEdgeContextRelation(targetEdge) && targetNode && isInstrumentNode(targetNode)) {
      disconnectInstrumentNode(targetEdge.targetId)
      return
    }
    const prevEdges = edgesRef.current
    const nextEdges = prevEdges.filter((edge) => edge.id !== normalizedEdgeId)
    if (nextEdges.length === prevEdges.length) return
    edgesRef.current = nextEdges
    setEdges(nextEdges)
    setSelection((current) => (
      current?.kind === 'edge' && current.id === normalizedEdgeId ? null : current
    ))
    emitCanvasSyncOperation({
      workspaceId: CANVAS_WORKSPACE_ID,
      documentId: getActiveDocumentId(),
      type: 'edge_removed',
      payload: {
        reason: 'edge_context_menu',
        edgeId: normalizedEdgeId,
        sourceId: targetEdge.sourceId,
        targetId: targetEdge.targetId,
        count: 1,
      },
    })
  }, [disconnectInstrumentNode, getActiveDocumentId])

  const deleteSelection = useCallback(() => {
    if (!selection) return false
    if (selection.kind === 'node') {
      closeNode(selection.id)
      return true
    }
    removeBindingEdge(selection.id)
    return true
  }, [closeNode, removeBindingEdge, selection])

  const copyMediaNode = useCallback(async (nodeId: string): Promise<boolean> => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return false
    const targetNode = nodesRef.current.find((node) => node.id === normalizedNodeId)
    if (!targetNode || targetNode.type !== 'media' || targetNode.data.mediaKind !== 'image') return false
    const source = targetNode.data.mediaRef || targetNode.data.objectUrl
    if (!source) return false

    try {
      await copyCanvasImage(source, targetNode.data.mediaMime)
      return true
    } catch (error) {
      console.warn('[WorkspaceCanvas] failed to copy canvas image', error)
      return false
    }
  }, [])

  const bindEntityNodeToAi = useCallback((nodeId: string, aiId: string, aiName?: string) => {
    const normalizedNodeId = normalizeText(nodeId)
    const normalizedAiId = normalizeText(aiId)
    if (!normalizedNodeId || !normalizedAiId) return
    const normalizedAiName = normalizeText(aiName) || undefined
    const reboundSessionId = generateClientSessionId()

    const linkedTargets = new Set(
      edgesRef.current
        .filter((edge) => isCanvasEdgeContextRelation(edge) && edge.sourceId === normalizedNodeId)
        .map((edge) => edge.targetId)
    )

    setEdges((prev) => {
      let changed = false
      const nextEdges = prev.map((edge) => {
        if (!isCanvasEdgeContextRelation(edge) || edge.sourceId !== normalizedNodeId) return edge
        const currentBoundAiId = normalizeText(edge.boundAiId)
        const currentBoundAiName = normalizeText(edge.boundAiName)
        const nextBoundAiName = normalizeText(normalizedAiName)
        if (currentBoundAiId === normalizedAiId && currentBoundAiName === nextBoundAiName) {
          return edge
        }
        changed = true
        return {
          ...edge,
          boundAiId: normalizedAiId,
          boundAiName: normalizedAiName,
        }
      })
      if (!changed) return prev
      edgesRef.current = nextEdges
      return nextEdges
    })

    setNodes((prev) => {
      let changed = false
      const nextNodes = prev.map((node) => {
        if (node.id === normalizedNodeId && isEntityNode(node)) {
          const currentAiId = normalizeText(resolveNodeTargetAiId(node.data))
          const currentAiName = normalizeText(node.data.aiName)
          const nextAiName = normalizeText(normalizedAiName)
          const aiChanged = currentAiId !== normalizedAiId
          if (
            node.data.bindMode === 'pinned'
            && !aiChanged
            && currentAiName === nextAiName
          ) {
            return node
          }
          changed = true
          const nextData: CanvasWindowNode['data'] = {
            ...node.data,
            bindMode: 'pinned',
            targetAiId: normalizedAiId,
            aiInstanceId: normalizedAiId,
            aiName: normalizedAiName || node.data.aiName,
            sessionId: aiChanged ? reboundSessionId : node.data.sessionId,
            sessionKey: aiChanged ? reboundSessionId : (node.data.sessionKey || node.data.sessionId),
          }
          return {
            ...node,
            data: nextData,
            title: getWindowTitle(node.type, nextData),
          }
        }

        if (linkedTargets.has(node.id) && isInstrumentNode(node)) {
          const currentAiId = normalizeText(node.data.boundAiId || resolveNodeTargetAiId(node.data))
          const currentAiName = normalizeText(node.data.boundAiName || node.data.aiName)
          const nextAiName = normalizeText(normalizedAiName)
          if (
            node.data.bindMode === 'pinned'
            && currentAiId === normalizedAiId
            && currentAiName === nextAiName
          ) {
            return node
          }
          changed = true
          const nextData: CanvasWindowNode['data'] = {
            ...node.data,
            bindMode: 'pinned',
            targetAiId: normalizedAiId,
            aiInstanceId: normalizedAiId,
            aiName: normalizedAiName || node.data.aiName,
            boundAiId: normalizedAiId,
            boundAiName: normalizedAiName,
          }
          return {
            ...node,
            data: nextData,
            title: getWindowTitle(node.type, nextData),
          }
        }

        return node
      })
      if (!changed) return prev
      nodesRef.current = nextNodes
      return nextNodes
    })
  }, [])

  const handleToggleNodeCollapseAction = useCallback((event: React.MouseEvent<HTMLButtonElement>) => {
    const nodeId = event.currentTarget.dataset.nodeId
    if (!nodeId) return
    toggleNodeCollapse(nodeId)
  }, [toggleNodeCollapse])

  const handleToggleEntityAiPickerAction = useCallback((event: React.MouseEvent<HTMLButtonElement>) => {
    const nodeId = event.currentTarget.dataset.nodeId
    if (!nodeId) return
    setAiPickerNodeId((current) => (current === nodeId ? null : nodeId))
  }, [])

  const handleSelectEntityAiAction = useCallback((event: React.MouseEvent<HTMLButtonElement>) => {
    const nodeId = event.currentTarget.dataset.nodeId
    const aiId = event.currentTarget.dataset.aiId
    if (!nodeId || !aiId) return
    const selected = aiInstancesRef.current.find((ai) => normalizeText(ai.ai_instance_id) === normalizeText(aiId))
    bindEntityNodeToAi(nodeId, aiId, selected?.name)
    setAiPickerNodeId(null)
  }, [bindEntityNodeToAi])

  const handleDisconnectInstrumentAction = useCallback((event: React.MouseEvent<HTMLButtonElement>) => {
    const nodeId = event.currentTarget.dataset.nodeId
    if (!nodeId) return
    disconnectInstrumentNode(nodeId)
  }, [disconnectInstrumentNode])

  const resetView = useCallback(() => {
    if (canvasInteractionLocked) return
    setCanvasViewImmediate(DEFAULT_VIEW)
  }, [canvasInteractionLocked, setCanvasViewImmediate])

  const adjustZoom = useCallback((delta: number) => {
    if (canvasInteractionLocked) return
    cancelFocusAnimation()
    const node = viewportRef.current
    if (!node) return

    const rect = node.getBoundingClientRect()
    const anchorX = rect.width / 2
    const anchorY = rect.height / 2

    setView((prev) => {
      const nextScale = clamp(prev.scale + delta, MIN_SCALE, MAX_SCALE)
      if (nextScale === prev.scale) return prev

      const worldX = (anchorX - prev.x) / prev.scale
      const worldY = (anchorY - prev.y) / prev.scale

      return {
        x: anchorX - worldX * nextScale,
        y: anchorY - worldY * nextScale,
        scale: nextScale,
      }
    })
  }, [cancelFocusAnimation, canvasInteractionLocked])

  useEffect(() => {
    const node = viewportRef.current
    if (!node) return

    const onWheel = (event: WheelEvent) => {
      if (canvasInteractionLocked) return
      if (!isCanvasBackgroundWheelTarget(event.target)) return
      cancelFocusAnimation()
      if (event.cancelable) {
        event.preventDefault()
      }

      const rect = node.getBoundingClientRect()
      const localX = event.clientX - rect.left
      const localY = event.clientY - rect.top

      setView((prev) => {
        const nextScale = clamp(
          prev.scale * Math.exp(-event.deltaY * CANVAS_WHEEL_ZOOM_SENSITIVITY),
          MIN_SCALE,
          MAX_SCALE,
        )
        if (Math.abs(nextScale - prev.scale) < 0.0001) return prev

        const worldX = (localX - prev.x) / prev.scale
        const worldY = (localY - prev.y) / prev.scale

        return {
          x: localX - worldX * nextScale,
          y: localY - worldY * nextScale,
          scale: nextScale,
        }
      })
    }

    node.addEventListener('wheel', onWheel, { passive: false })
    return () => {
      node.removeEventListener('wheel', onWheel)
    }
  }, [cancelFocusAnimation, canvasInteractionLocked])

  const applyTransientCanvasPanView = useCallback((nextView: CanvasViewState, baseView: CanvasViewState): void => {
    const stageNode = stageRef.current
    if (stageNode) {
      stageNode.style.transform = formatCanvasStageTransform(nextView)
    }

    const offsetTransform = formatCanvasPanOffsetTransform(nextView, baseView)

    const edgeLayer = edgeLayerRef.current
    if (edgeLayer) {
      edgeLayer.style.transform = offsetTransform
    }

    const clusterLayer = clusterLayerRef.current
    if (clusterLayer) {
      clusterLayer.style.transform = offsetTransform
    }

    const screenViewportLayer = screenViewportLayerRef.current
    if (screenViewportLayer) {
      screenViewportLayer.style.transform = offsetTransform
    }
  }, [])

  const clearTransientCanvasPanLayers = useCallback((): void => {
    clearElementTransform(edgeLayerRef.current)
    clearElementTransform(clusterLayerRef.current)
    clearElementTransform(screenViewportLayerRef.current)
  }, [])

  const startPan = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (canvasInteractionLocked) return
    cancelFocusAnimation()

    const shouldPan = event.button === 0 || event.button === 1
    if (!shouldPan) return

    const target = event.target as HTMLElement | null
    if (target?.closest('[data-layout-interactive], .floating-palette-window, .react-flow')) return

    event.preventDefault()

    const pointerId = event.pointerId
    const startX = event.clientX
    const startY = event.clientY
    const startView = viewRef.current
    let hasActivatedPan = false

    const applyCanvasBackgroundInteraction = () => {
      if (selectionRef.current || pendingEdgeRef.current) {
        startCanvasNodeInteractionFastPath()
      }
      clearSelection()
      if (pendingEdgeRef.current) {
        clearPendingEdgeLink()
      }
    }

    const applyPanningState = (active: boolean) => {
      isPanningRef.current = active
      const viewportNode = viewportRef.current
      if (!viewportNode) return
      viewportNode.classList.toggle('workspace-canvas--panning', active)
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('blur', onWindowBlur)
      if (hasActivatedPan) {
        applyPanningState(false)
        setIsPanning(false)
      }
      if (panFrameRef.current !== null) {
        cancelAnimationFrame(panFrameRef.current)
        panFrameRef.current = null
      }
      const pendingView = pendingPanViewRef.current
      pendingPanViewRef.current = null
      if (pendingView && !areCanvasViewStatesEqual(viewRef.current, pendingView)) {
        flushSync(() => {
          viewRef.current = pendingView
          setView(pendingView)
        })
      }
      clearTransientCanvasPanLayers()
      panCleanupRef.current = null
    }

    const onMove = (moveEvent: PointerEvent) => {
      if (moveEvent.pointerId !== pointerId) return
      const deltaX = moveEvent.clientX - startX
      const deltaY = moveEvent.clientY - startY
      if (!hasActivatedPan) {
        if (
          Math.abs(deltaX) < PAN_ACTIVATION_DISTANCE_PX
          && Math.abs(deltaY) < PAN_ACTIVATION_DISTANCE_PX
        ) {
          return
        }
        hasActivatedPan = true
        lodViewRef.current = cloneCanvasViewState(viewRef.current)
        startCanvasNodeInteractionFastPath()
        applyCanvasBackgroundInteraction()
        applyPanningState(true)
        setIsPanning(true)
      }

      const nextView: CanvasViewState = {
        ...startView,
        x: startView.x + deltaX,
        y: startView.y + deltaY,
      }
      pendingPanViewRef.current = nextView
      if (panFrameRef.current !== null) return
      panFrameRef.current = requestAnimationFrame(() => {
        panFrameRef.current = null
        const scheduledView = pendingPanViewRef.current
        if (!scheduledView) return
        backdropViewRef.current = resolveCanvasVisualView(scheduledView)
        applyTransientCanvasPanView(scheduledView, startView)
        backdropInvalidateRef.current?.()
      })
    }

    const onUp = (upEvent: PointerEvent) => {
      if (upEvent.pointerId !== pointerId) return
      if (!hasActivatedPan) {
        applyCanvasBackgroundInteraction()
      }
      cleanup()
    }

    const onWindowBlur = () => {
      cleanup()
    }

    panCleanupRef.current = cleanup
    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerup', onUp, { passive: true })
    window.addEventListener('pointercancel', onUp, { passive: true })
    window.addEventListener('blur', onWindowBlur)
  }, [applyTransientCanvasPanView, cancelFocusAnimation, canvasInteractionLocked, clearPendingEdgeLink, clearSelection, clearTransientCanvasPanLayers])

  const handleCanvasDragOver = useCallback((event: React.DragEvent<HTMLDivElement>) => {
    if (canvasInteractionLocked) return
    if (hasCanvasFilePayload(event.dataTransfer)) {
      // Must claim OS file drags or the browser navigates to the dropped file (looks like a reload).
      event.preventDefault()
      event.dataTransfer.dropEffect = 'copy'
      return
    }
    if (!hasCanvasAIDragPayload(event.dataTransfer) && !hasSidebarViewDrag(event.dataTransfer)) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'copy'
  }, [canvasInteractionLocked])

  const handleCanvasDrop = useCallback((event: React.DragEvent<HTMLDivElement>) => {
    if (canvasInteractionLocked) return

    const viewportNode = viewportRef.current
    const droppedFiles = event.dataTransfer?.files
    const sidebarView = readSidebarViewDrag(event.dataTransfer)
    if (viewportNode && sidebarView && sidebarView !== 'aiSessions' && sidebarView !== 'skillsBoard') {
      event.preventDefault()
      event.stopPropagation()
      const rect = viewportNode.getBoundingClientRect()
      const anchor = { x: event.clientX - rect.left, y: event.clientY - rect.top }
      const typeByView = { ai: 'explorer', files: 'files', search: 'search', plugins: 'plugins' } as const
      const type = typeByView[sidebarView]
      const existing = nodesRef.current.find(node => node.type === type)
      if (existing) {
        const view = viewRef.current
        updateNodeLayout(existing.id, {
          ...existing.layout,
          x: (anchor.x - view.x) / view.scale,
          y: (anchor.y - view.y) / view.scale,
        })
        focusNode(existing.id, { camera: 'none' })
      } else {
        openExplorerPalette(sidebarView, { anchor })
      }
      return
    }
    if (viewportNode && droppedFiles && droppedFiles.length > 0) {
      const files = Array.from(droppedFiles)
      event.preventDefault()
      event.stopPropagation()
      const fileRect = viewportNode.getBoundingClientRect()
      ingestCanvasMediaFiles(files, {
        x: event.clientX - fileRect.left,
        y: event.clientY - fileRect.top,
      })
      return
    }

    const payload = parseCanvasDragPayload(event.dataTransfer)
    if (!payload) return

    event.preventDefault()
    event.stopPropagation()

    if (!viewportNode) return

    const rect = viewportNode.getBoundingClientRect()
    const anchor = {
      x: event.clientX - rect.left,
      y: event.clientY - rect.top,
    }

    spawnNode('chat', {
      anchor,
      anchorOrigin: 'top-left',
      data: {
        targetAiId: payload.aiInstanceId,
        aiName: payload.aiName,
        bindMode: 'pinned',
        sessionId: generateClientSessionId(),
        collapsed: true,
      },
    })
  }, [canvasInteractionLocked, focusNode, ingestCanvasMediaFiles, openExplorerPalette, spawnNode, updateNodeLayout])

  const closeCanvasContextMenu = useCallback(() => {
    setCanvasContextMenu(null)
  }, [])

  const closeNodeContextMenu = useCallback(() => {
    setNodeContextMenu(null)
  }, [])

  const closeEdgeContextMenu = useCallback(() => {
    setEdgeContextMenu(null)
  }, [])

  const toggleCanvasViewportFullscreen = useCallback((nodeId: string) => {
    const normalizedNodeId = normalizeText(nodeId)
    if (!normalizedNodeId) return
    setFullscreenViewportNodeId((current) => current === normalizedNodeId ? null : normalizedNodeId)
  }, [])

  const handleCanvasContextMenu = useCallback((event: React.MouseEvent<HTMLDivElement>) => {
    if (canvasInteractionLocked) return
    const target = event.target as HTMLElement | null
    if (target?.closest('[data-layout-interactive], .floating-palette-window, .workspace-canvas-tabbar, .workspace-canvas-toolbar, .workspace-canvas-context-menu')) {
      return
    }
    event.preventDefault()
    event.stopPropagation()
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const rect = viewportNode.getBoundingClientRect()
    const localX = event.clientX - rect.left
    const localY = event.clientY - rect.top
    const menuWidth = 224
    const menuHeight = 7 * 40 + 16
    const clampedX = clamp(localX, 12, Math.max(12, rect.width - menuWidth - 12))
    const clampedY = clamp(localY, 12, Math.max(12, rect.height - menuHeight - 12))
    clearSelection()
    closeNodeContextMenu()
    closeEdgeContextMenu()
    setCanvasContextMenu({
      x: clampedX,
      y: clampedY,
      anchor: {
        x: localX,
        y: localY,
      },
    })
  }, [canvasInteractionLocked, clearSelection, closeEdgeContextMenu, closeNodeContextMenu])

  const handleCanvasContextMenuAction = useCallback((actionId: CanvasContextMenuActionId) => {
    if (!canvasContextMenu) return
    runCanvasContextMenuAction(actionId, canvasContextMenu.anchor)
    closeCanvasContextMenu()
  }, [canvasContextMenu, closeCanvasContextMenu, runCanvasContextMenuAction])

  useEffect(() => {
    if (!canvasContextMenu && !nodeContextMenu && !edgeContextMenu && !tabContextMenu) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (target && contextMenuRef.current?.contains(target)) return
      closeCanvasContextMenu()
      closeNodeContextMenu()
      closeEdgeContextMenu()
      setTabContextMenu(null)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        closeCanvasContextMenu()
        closeNodeContextMenu()
        closeEdgeContextMenu()
        setTabContextMenu(null)
      }
    }
    window.addEventListener('pointerdown', onPointerDown, { passive: true })
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [canvasContextMenu, closeCanvasContextMenu, closeEdgeContextMenu, closeNodeContextMenu, edgeContextMenu, nodeContextMenu, tabContextMenu])

  useEffect(() => {
    if (!workspaceHydrated) return
    const onKeyDown = (event: KeyboardEvent) => {
      const key = event.key
      if (key === 'Escape' && viewportImmersiveTarget) {
        event.preventDefault()
        event.stopImmediatePropagation()
        exitViewportImmersive()
        return
      }
      if (isEditableTarget(event.target)) return
      const hasSelection = Boolean(selection)
      const hasOpenMenu = Boolean(canvasContextMenu || nodeContextMenu || edgeContextMenu)

      if (key === 'Escape') {
        if (fullscreenViewportNodeId) {
          event.preventDefault()
          setFullscreenViewportNodeId(null)
          return
        }
        if (!hasSelection && !hasOpenMenu) return
        event.preventDefault()
        closeCanvasContextMenu()
        closeNodeContextMenu()
        closeEdgeContextMenu()
        clearSelection()
        return
      }

      const isCopyShortcut = (
        (event.metaKey || event.ctrlKey)
        && !event.altKey
        && !event.shiftKey
        && key.toLowerCase() === 'c'
      )
      if (isCopyShortcut && selection?.kind === 'node') {
        const targetNode = nodesRef.current.find((node) => node.id === selection.id)
        if (targetNode?.type === 'media' && targetNode.data.mediaKind === 'image') {
          // A selected text range belongs to the native clipboard even when a canvas
          // image node happens to be selected behind it.
          if (hasActiveTextSelection()) return
          event.preventDefault()
          void copyMediaNode(targetNode.id)
          return
        }
      }

      if (event.metaKey || event.ctrlKey || event.altKey) return
      if (!hasSelection) return
      if (key === 'Delete' || key === 'Backspace') {
        event.preventDefault()
        deleteSelection()
      }
    }
    window.addEventListener('keydown', onKeyDown, { passive: false })
    return () => {
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [
    canvasContextMenu,
    clearSelection,
    closeCanvasContextMenu,
    closeEdgeContextMenu,
    closeNodeContextMenu,
    copyMediaNode,
    deleteSelection,
    edgeContextMenu,
    exitViewportImmersive,
    fullscreenViewportNodeId,
    nodeContextMenu,
    selection,
    viewportImmersiveTarget,
    workspaceHydrated,
  ])

  const findExistingChatNodeId = useCallback((request: CanvasChatOpenRequest): string | null => {
    const requestSessionId = normalizeText(request.sessionId)
    const requestSessionKey = normalizeText(request.sessionKey)
    const requestAiInstanceId = normalizeText(request.aiInstanceId)
    if (!requestSessionId && !requestSessionKey && !requestAiInstanceId) return null

    const orderedByZ = [...nodes].sort((a, b) => (b.layout.z ?? 0) - (a.layout.z ?? 0))
    if (requestSessionId) {
      const matchedBySessionId = orderedByZ.find((node) => (
        node.type === 'chat'
        && normalizeText(node.data.sessionId) === requestSessionId
      ))
      if (matchedBySessionId) return matchedBySessionId.id
    }

    if (requestSessionKey) {
      const matchedBySessionKey = orderedByZ.find((node) => (
        node.type === 'chat'
        && normalizeText(node.data.sessionKey || node.data.sessionId) === requestSessionKey
      ))
      if (matchedBySessionKey) return matchedBySessionKey.id
    }

    if (requestAiInstanceId) {
      const matchedByAi = orderedByZ.find((node) => (
        node.type === 'chat'
        && node.data.bindMode === 'pinned'
        && normalizeText(resolveNodeTargetAiId(node.data)) === requestAiInstanceId
      ))
      if (matchedByAi) return matchedByAi.id
    }

    return null
  }, [nodes])

  const syncExistingChatNodeRequest = useCallback((nodeId: string, request: CanvasChatOpenRequest): void => {
    const requestSessionId = normalizeText(request.sessionId)
    const requestSessionKey = normalizeText(request.sessionKey)
    const requestAiInstanceId = normalizeText(request.aiInstanceId)
    const requestAiName = normalizeText(request.aiName)
    if (!requestSessionId && !requestSessionKey && !requestAiInstanceId && !requestAiName) return

    setNodes((prev) => {
      let changed = false
      const next = prev.map((node) => {
        if (node.id !== nodeId || node.type !== 'chat') return node
        const currentSessionId = normalizeText(node.data.sessionId)
        const currentSessionKey = normalizeText(node.data.sessionKey || node.data.sessionId)
        const currentAiId = normalizeText(resolveNodeTargetAiId(node.data))
        const currentAiName = normalizeText(node.data.aiName)

        const nextSessionId = requestSessionId || currentSessionId || null
        const nextSessionKey = requestSessionKey || requestSessionId || currentSessionKey
        const nextAiId = requestAiInstanceId || currentAiId || undefined
        const nextAiName = requestAiName || currentAiName || undefined
        const nextBindMode = nextAiId ? 'pinned' : node.data.bindMode
        if (
          currentSessionId === nextSessionId
          && currentSessionKey === nextSessionKey
          && currentAiId === (nextAiId || '')
          && currentAiName === normalizeText(nextAiName)
          && node.data.bindMode === nextBindMode
        ) {
          return node
        }

        changed = true
        const nextData: CanvasWindowNode['data'] = {
          ...node.data,
          bindMode: nextBindMode,
          targetAiId: nextAiId,
          aiInstanceId: nextAiId,
          aiName: nextAiName,
          sessionId: nextSessionId,
          sessionKey: nextSessionKey,
        }
        return {
          ...node,
          data: nextData,
          title: getWindowTitle(node.type, nextData),
        }
      })
      if (!changed) return prev
      nodesRef.current = next
      return next
    })
  }, [])

  useEffect(() => {
    if (!workspaceHydrated) return
    if (!canvasChatOpenRequest) return
    if (handledCanvasRequestIdRef.current === canvasChatOpenRequest.requestId) return
    handledCanvasRequestIdRef.current = canvasChatOpenRequest.requestId

    const existingNodeId = findExistingChatNodeId(canvasChatOpenRequest)
    if (existingNodeId) {
      syncExistingChatNodeRequest(existingNodeId, canvasChatOpenRequest)
      focusNode(existingNodeId, { camera: 'center', animated: true })
      return
    }

    const aiInstanceId = normalizeText(canvasChatOpenRequest.aiInstanceId) || undefined
    const aiNameFromRequest = normalizeText(canvasChatOpenRequest.aiName)
    const aiNameFromStore = aiInstanceId
      ? normalizeText(aiInstances.find((ai) => ai.ai_instance_id === aiInstanceId)?.name)
      : ''
    const sessionId = normalizeText(canvasChatOpenRequest.sessionId) || generateClientSessionId()
    const sessionKey = normalizeText(canvasChatOpenRequest.sessionKey) || sessionId
    const bindMode: CanvasBindMode = aiInstanceId ? 'pinned' : 'global'

    spawnNode('chat', {
      data: {
        targetAiId: aiInstanceId,
        aiName: aiNameFromRequest || aiNameFromStore || undefined,
        bindMode,
        sessionId,
        sessionKey,
      },
    })
  }, [aiInstances, canvasChatOpenRequest, findExistingChatNodeId, focusNode, spawnNode, syncExistingChatNodeRequest, workspaceHydrated])

  useEffect(() => {
    if (!workspaceHydrated) return
    if (!canvasSidebarOpenRequest) return
    if (handledCanvasSidebarRequestIdRef.current === canvasSidebarOpenRequest.requestId) return
    handledCanvasSidebarRequestIdRef.current = canvasSidebarOpenRequest.requestId

    const requestedView = normalizeText(canvasSidebarOpenRequest.view) as ExplorerViewId
    if (requestedView !== 'ai' && requestedView !== 'files' && requestedView !== 'search' && requestedView !== 'plugins') {
      return
    }
    openExplorerPalette(requestedView)
  }, [canvasSidebarOpenRequest, openExplorerPalette, workspaceHydrated])

  const sortedNodes = useMemo(
    () => [...nodes].sort((a, b) => (a.layout.z ?? 0) - (b.layout.z ?? 0)),
    [nodes]
  )
  const stageNodes = useMemo(
    () => nodes.filter((node) => !isCrispScreenSpaceNode(node)),
    [nodes]
  )
  const screenSpaceNodes = useMemo(
    () => nodes.filter((node) => isCrispScreenSpaceNode(node)),
    [nodes]
  )
  const nodeById = useMemo(
    () => new Map<string, CanvasWindowNode>(sortedNodes.map((node) => [node.id, node])),
    [sortedNodes]
  )
  const inboundEdgeByTarget = useMemo(() => {
    const map = new Map<string, CanvasBindingEdge>()
    edges.forEach((edge) => {
      if (!isCanvasEdgeContextRelation(edge)) return
      if (!isValidCanvasEdge(edge, nodeById)) return
      const previous = map.get(edge.targetId)
      if (!previous || edge.createdAt >= previous.createdAt) {
        map.set(edge.targetId, edge)
      }
    })
    return map
  }, [edges, nodeById])

  const defaultAI = aiInstances[0]
  const preferredAI = (currentAI?.ai_instance_id ? currentAI : defaultAI) || defaultAI
  const orderedChatSubscriptions = useMemo(
    () => getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions),
    [chatSubscriptionOrder, chatSubscriptions]
  )
  const chatSubscriptionIndex = useMemo(
    () => buildSessionSubscriptionIndex(orderedChatSubscriptions),
    [orderedChatSubscriptions]
  )
  const entityRuntimeMetaByAiId = useMemo(() => {
    const groups = getActivityBarChatSubscriptionGroups(chatSubscriptionOrder, chatSubscriptions)
    const map = new Map<string, {
      status: SessionSubscriptionDisplayStatus
      sourceKind: SessionSubscriptionSourceKind
      notify: boolean
      sessionCount: number
    }>()
    groups.forEach((group) => {
      const aiId = normalizeText(group.aiInstanceId)
      if (!aiId) return
      map.set(aiId, {
        status: group.dominant.status,
        sourceKind: group.dominant.sourceKind,
        notify: group.notify,
        sessionCount: group.sessionCount,
      })
    })
    return map
  }, [chatSubscriptionOrder, chatSubscriptions])

  const categoryPresentationByAiId = useMemo(() => {
    const map = new Map<string, IntelligenceCategoryPresentation>()
    aiInstances.forEach((ai) => {
      const aiId = normalizeText(ai.ai_instance_id)
      if (!aiId) return
      map.set(aiId, buildIntelligenceCategoryPresentation(ai.category))
    })
    return map
  }, [aiInstances])

  const canvasRuntimeDensity = useMemo<CanvasRuntimeDensity>(
    () => getCanvasRuntimeDensity(renderScale),
    [renderScale]
  )

  const resolvedEntityContextByNodeId = useMemo(() => {
    const map = new Map<string, ResolvedAIContext>()
    sortedNodes.forEach((node) => {
      const resolved = resolveEntityContextForNode(node, {
        aiInstances,
        currentAiId: currentAI?.ai_instance_id,
      })
      if (!resolved) return
      map.set(node.id, resolved)
    })
    return map
  }, [aiInstances, currentAI?.ai_instance_id, sortedNodes])
  const resolvedInstrumentContextByNodeId = useMemo(() => {
    const map = new Map<string, ResolvedAIContext>()
    sortedNodes.forEach((node) => {
      if (!isInstrumentNode(node)) return
      const directBoundAiId = normalizeText(node.data.boundAiId || resolveNodeTargetAiId(node.data))
      const directBoundAiName = normalizeText(node.data.boundAiName || node.data.aiName)
      if (node.data.bindMode === 'pinned' && directBoundAiId) {
        const matched = aiInstances.find((ai) => normalizeText(ai.ai_instance_id) === directBoundAiId)
        map.set(node.id, {
          bindMode: 'pinned',
          aiId: directBoundAiId,
          aiName: directBoundAiName || normalizeText(matched?.name) || undefined,
          profileImageUrl: normalizeText(matched?.profile_image_url) || undefined,
          visualIdentity: matched?.visual_identity,
        })
        return
      }
      const inbound = inboundEdgeByTarget.get(node.id)
      if (!inbound) {
        map.set(node.id, {
          bindMode: "global",
          aiId: undefined,
          aiName: undefined,
          profileImageUrl: undefined,
        })
        return
      }

      const boundAiId = normalizeText(inbound.boundAiId)
      if (!boundAiId) {
        map.set(node.id, {
          bindMode: "global",
          aiId: undefined,
          aiName: undefined,
          profileImageUrl: undefined,
        })
        return
      }

      const sourceContext = resolvedEntityContextByNodeId.get(inbound.sourceId)
      map.set(node.id, {
        bindMode: "pinned",
        aiId: boundAiId,
        aiName: normalizeText(inbound.boundAiName) || sourceContext?.aiName,
        profileImageUrl: sourceContext?.profileImageUrl,
        visualIdentity: sourceContext?.visualIdentity,
      })
    })
    return map
  }, [aiInstances, inboundEdgeByTarget, resolvedEntityContextByNodeId, sortedNodes])
  const preferredViewportTargetByEntityNodeId = useMemo(() => {
    const latestEdgeBySource = new Map<string, CanvasBindingEdge>()
    edges.forEach((edge) => {
      if (!isCanvasEdgeContextRelation(edge)) return
      if (!isValidCanvasEdge(edge, nodeById)) return
      const sourceNode = nodeById.get(edge.sourceId)
      const targetNode = nodeById.get(edge.targetId)
      if (!sourceNode || !targetNode) return
      if (!isEntityNode(sourceNode) || !isViewportNode(targetNode)) return
      const current = latestEdgeBySource.get(edge.sourceId)
      if (!current || edge.createdAt >= current.createdAt) {
        latestEdgeBySource.set(edge.sourceId, edge)
      }
    })

    const result = new Map<string, ResolvedViewportTarget>()
    latestEdgeBySource.forEach((edge, sourceId) => {
      const targetNode = nodeById.get(edge.targetId)
      if (!targetNode || !isInstrumentNode(targetNode)) return
      const targetContext = resolvedInstrumentContextByNodeId.get(targetNode.id)
      const bindMode = targetContext?.bindMode || normalizeCanvasBindMode(targetNode.data.bindMode)
      const aiId = normalizeText(
        targetContext?.aiId
        || targetNode.data.boundAiId
        || resolveNodeTargetAiId(targetNode.data)
      ) || undefined
      const aiName = normalizeText(
        targetContext?.aiName
        || targetNode.data.boundAiName
        || targetNode.data.aiName
      ) || undefined
      const scopeKey = buildCanvasViewportScopeKey({
        canvasNodeId: targetNode.id,
        canvasBindMode: bindMode,
        canvasTargetAiId: aiId,
      })
      result.set(sourceId, {
        canvasNodeId: targetNode.id,
        bindMode,
        aiId,
        aiName,
        scopeKey: scopeKey || undefined,
      })
    })
    return result
  }, [edges, nodeById, resolvedInstrumentContextByNodeId])

  const viewportOpenTargetBySourceNodeId = useMemo(() => {
    const latestEdgeBySource = new Map<string, CanvasBindingEdge>()
    edges.forEach((edge) => {
      if (!isCanvasEdgeViewportOpenRelation(edge)) return
      if (!isValidCanvasEdge(edge, nodeById)) return
      const sourceNode = nodeById.get(edge.sourceId)
      const targetNode = nodeById.get(edge.targetId)
      if (!sourceNode || !targetNode) return
      if (!isViewportOpenSourceNode(sourceNode) || !isViewportNode(targetNode)) return
      const current = latestEdgeBySource.get(edge.sourceId)
      if (!current || edge.createdAt >= current.createdAt) {
        latestEdgeBySource.set(edge.sourceId, edge)
      }
    })

    const result = new Map<string, CanvasViewportOpenTarget>()
    latestEdgeBySource.forEach((edge, sourceId) => {
      const targetNode = nodeById.get(edge.targetId)
      if (!targetNode || !isViewportNode(targetNode)) return
      const targetContext = resolvedInstrumentContextByNodeId.get(targetNode.id)
      const scope = resolveViewportScope({
        canvasNodeId: targetNode.id,
        bindMode: targetContext?.bindMode || normalizeCanvasBindMode(targetNode.data.bindMode),
        targetAiId: targetContext?.aiId,
        targetAiName: targetContext?.aiName,
        scopeKey: buildCanvasViewportScopeKey({
          canvasNodeId: targetNode.id,
          canvasBindMode: targetContext?.bindMode || normalizeCanvasBindMode(targetNode.data.bindMode),
          canvasTargetAiId: targetContext?.aiId,
        }) || undefined,
      })
      if (!scope) return
      result.set(sourceId, {
        viewportNodeId: targetNode.id,
        viewportScope: scope,
      })
    })
    return result
  }, [edges, nodeById, resolvedInstrumentContextByNodeId])

  const ensureViewportForEntityNodeId = useCallback((sourceNodeId: string): ResolvedViewportTarget | null => {
    const normalizedNodeId = normalizeText(sourceNodeId)
    if (!normalizedNodeId) return null

    const latestNodeMap = new Map<string, CanvasWindowNode>(
      nodesRef.current.map((node) => [node.id, node])
    )
    const existingLiveEdge = [...edgesRef.current]
      .filter((edge) => isCanvasEdgeContextRelation(edge) && edge.sourceId === normalizedNodeId)
      .sort((a, b) => b.createdAt - a.createdAt)
      .find((edge) => {
        const targetNode = latestNodeMap.get(edge.targetId)
        return Boolean(targetNode && isViewportNode(targetNode))
      })
    if (existingLiveEdge?.targetId) {
      const latestSourceNode = latestNodeMap.get(normalizedNodeId)
      const fallbackAiId = normalizeText(
        existingLiveEdge.boundAiId
        || (latestSourceNode ? resolveNodeTargetAiId(latestSourceNode.data) : '')
      ) || undefined
      const fallbackAiName = normalizeText(
        existingLiveEdge.boundAiName
        || latestSourceNode?.data.aiName
      ) || undefined
      const scopeKey = buildCanvasViewportScopeKey({
        canvasNodeId: existingLiveEdge.targetId,
        canvasBindMode: 'pinned',
        canvasTargetAiId: fallbackAiId,
      })
      focusNode(existingLiveEdge.targetId)
      return {
        canvasNodeId: existingLiveEdge.targetId,
        bindMode: 'pinned',
        aiId: fallbackAiId,
        aiName: fallbackAiName,
        scopeKey: scopeKey || undefined,
      }
    }

    const existingTarget = preferredViewportTargetByEntityNodeId.get(normalizedNodeId)
    if (existingTarget?.canvasNodeId) {
      focusNode(existingTarget.canvasNodeId)
      return existingTarget
    }

    const sourceNode = nodeById.get(normalizedNodeId)
    if (!sourceNode || !isEntityNode(sourceNode)) return null

    const resolved = resolvedEntityContextByNodeId.get(normalizedNodeId)
    const aiId = normalizeText(resolved?.aiId || resolveNodeTargetAiId(sourceNode.data))
    if (!aiId) return null
    const aiName = normalizeText(resolved?.aiName || sourceNode.data.aiName) || undefined

    const createdViewportNodeId = provisionViewportForEntity(sourceNode, {
      bindMode: 'pinned',
      aiId,
      aiName,
      profileImageUrl: resolved?.profileImageUrl,
    })
    if (!createdViewportNodeId) return null

    const scopeKey = buildCanvasViewportScopeKey({
      canvasNodeId: createdViewportNodeId,
      canvasBindMode: 'pinned',
      canvasTargetAiId: aiId,
    })
    return {
      canvasNodeId: createdViewportNodeId,
      bindMode: 'pinned',
      aiId,
      aiName,
      scopeKey: scopeKey || undefined,
    }
  }, [focusNode, nodeById, preferredViewportTargetByEntityNodeId, provisionViewportForEntity, resolvedEntityContextByNodeId])

  const ensureViewportForEntityNodeIdRef = useRef(ensureViewportForEntityNodeId)

  useEffect(() => {
    ensureViewportForEntityNodeIdRef.current = ensureViewportForEntityNodeId
  }, [ensureViewportForEntityNodeId])

  const handleEnsureEntityViewport = useCallback((nodeId: string): ResolvedViewportTarget | null => (
    ensureViewportForEntityNodeIdRef.current(nodeId)
  ), [])

  const handleExplorerAIActivate = useCallback((
    sourceNode: CanvasWindowNode,
    ai: { ai_instance_id: string; name?: string }
  ): void => {
    const aiInstanceId = normalizeText(ai.ai_instance_id)
    if (!aiInstanceId) return

    const currentView = viewRef.current
    const scale = currentView.scale > 0 ? currentView.scale : 1
    const anchor = {
      x: Math.round(currentView.x + (sourceNode.layout.x + sourceNode.layout.width + 22) * scale),
      y: Math.round(currentView.y + (sourceNode.layout.y + 38) * scale),
    }
    const sessionId = generateClientSessionId()
    // Activating an AI spawns a chat node: the canvas re-renders and a new chat
    // surface mounts in one frame. Engage the canvas-scoped compositor fast path
    // (as other node interactions do) so glass blur / shadow / filter don't paint
    // on that frame. Must be the surface-local fast path — the global workspace
    // fast path is contractually disallowed on the canvas.
    startCanvasNodeInteractionFastPath()
    spawnNode('chat', {
      anchor,
      anchorOrigin: 'top-left',
      data: {
        targetAiId: aiInstanceId,
        aiName: ai.name,
        bindMode: 'pinned',
        sessionId,
        sessionKey: sessionId,
        collapsed: true,
      },
    })
  }, [canvasInteractionLocked, spawnNode])

  const handleEnsureEntityViewportAction = useCallback((event: React.MouseEvent<HTMLButtonElement>) => {
    const nodeId = event.currentTarget.dataset.nodeId
    if (!nodeId) return
    ensureViewportForEntityNodeIdRef.current(nodeId)
  }, [])

  const handleNodeContextMenu = useCallback((event: React.MouseEvent<HTMLElement>, nodeId: string) => {
    if (canvasInteractionLocked) return
    event.preventDefault()
    event.stopPropagation()
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const rect = viewportNode.getBoundingClientRect()
    const localX = event.clientX - rect.left
    const localY = event.clientY - rect.top
    const menuWidth = 232
    const targetNode = nodesRef.current.find((node) => node.id === nodeId)
    const isImageTarget = targetNode?.type === 'media' && targetNode.data.mediaKind === 'image'
    const menuHeight = (isImageTarget ? 7 : 6) * 40 + 16
    const clampedX = clamp(localX, 12, Math.max(12, rect.width - menuWidth - 12))
    const clampedY = clamp(localY, 12, Math.max(12, rect.height - menuHeight - 12))
    handleNodeSelection(nodeId)
    closeCanvasContextMenu()
    closeEdgeContextMenu()
    setNodeContextMenu({
      nodeId,
      x: clampedX,
      y: clampedY,
    })
  }, [canvasInteractionLocked, closeCanvasContextMenu, closeEdgeContextMenu, handleNodeSelection])

  const handleNodeContextMenuAction = useCallback((actionId: NodeContextMenuActionId) => {
    if (!nodeContextMenu) return
    const nodeId = nodeContextMenu.nodeId
    if (actionId === 'copy-image') {
      void copyMediaNode(nodeId)
    } else if (actionId === 'center') {
      focusNode(nodeId, { camera: 'center', animated: true })
    } else if (actionId === 'reset-size') {
      resetNodeSize(nodeId)
    } else if (actionId === 'toggle-collapse') {
      toggleNodeCollapse(nodeId)
    } else if (actionId === 'ensure-viewport') {
      ensureViewportForEntityNodeIdRef.current(nodeId)
    } else if (actionId === 'disconnect') {
      disconnectInstrumentNode(nodeId)
    } else {
      closeNode(nodeId)
    }
    closeNodeContextMenu()
  }, [closeNode, closeNodeContextMenu, copyMediaNode, disconnectInstrumentNode, focusNode, nodeContextMenu, resetNodeSize, toggleNodeCollapse])

  const handleEdgeContextMenu = useCallback((event: React.MouseEvent<SVGPathElement>, edgeId: string) => {
    if (canvasInteractionLocked) return
    event.preventDefault()
    event.stopPropagation()
    const viewportNode = viewportRef.current
    if (!viewportNode) return
    const rect = viewportNode.getBoundingClientRect()
    const localX = event.clientX - rect.left
    const localY = event.clientY - rect.top
    const menuWidth = 216
    const menuHeight = 3 * 40 + 16
    const clampedX = clamp(localX, 12, Math.max(12, rect.width - menuWidth - 12))
    const clampedY = clamp(localY, 12, Math.max(12, rect.height - menuHeight - 12))
    handleEdgeSelection(edgeId)
    closeCanvasContextMenu()
    closeNodeContextMenu()
    setEdgeContextMenu({
      edgeId,
      x: clampedX,
      y: clampedY,
    })
  }, [canvasInteractionLocked, closeCanvasContextMenu, closeNodeContextMenu, handleEdgeSelection])

  const handleEdgeContextMenuAction = useCallback((actionId: EdgeContextMenuActionId) => {
    if (!edgeContextMenu) return
    const targetEdge = edgesRef.current.find((edge) => edge.id === edgeContextMenu.edgeId)
    if (!targetEdge) {
      closeEdgeContextMenu()
      return
    }
    if (actionId === 'focus-source') {
      focusNode(targetEdge.sourceId, { camera: 'center', animated: true })
    } else if (actionId === 'focus-target') {
      focusNode(targetEdge.targetId, { camera: 'center', animated: true })
    } else {
      removeBindingEdge(targetEdge.id)
    }
    closeEdgeContextMenu()
  }, [closeEdgeContextMenu, edgeContextMenu, focusNode, removeBindingEdge])

  const getHeaderActions = useCallback((
    nodeId: string,
    nodeRole: CanvasNodeRole,
    isCollapsedEntity: boolean,
    hasInboundBinding: boolean,
    hasLinkedViewport: boolean,
    selectedEntityAiId?: string
  ): ReactNode => {
    const canRenderEntityToggle = nodeRole === 'entity'
    const canRenderEntityViewportAction = nodeRole === 'entity'
    const canRenderEntityAiPicker = nodeRole === 'entity' && aiInstances.length > 0
    const canRenderUnbind = nodeRole === 'instrument' && hasInboundBinding
    const isAiPickerOpen = canRenderEntityAiPicker && aiPickerNodeId === nodeId
    const signature = [
      locale,
      nodeRole,
      isCollapsedEntity ? '1' : '0',
      hasInboundBinding ? '1' : '0',
      hasLinkedViewport ? '1' : '0',
      selectedEntityAiId || '',
      canRenderEntityAiPicker ? '1' : '0',
      isAiPickerOpen ? '1' : '0',
      aiInstancesSignature,
    ].join('|')
    const cached = headerActionsCacheRef.current.get(nodeId)
    if (cached && cached.signature === signature) {
      return cached.actions
    }

    if (!canRenderEntityToggle && !canRenderUnbind && !canRenderEntityViewportAction && !canRenderEntityAiPicker) {
      headerActionsCacheRef.current.set(nodeId, {
        signature,
        actions: null,
      })
      return null
    }

    const actions = (
      <>
        {canRenderEntityAiPicker && (
          <div
            className="canvas-entity-ai-picker"
            data-canvas-ai-picker-root="true"
            onPointerDown={(event) => event.stopPropagation()}
          >
            <button
              type="button"
              className={`floating-palette-btn ${isAiPickerOpen ? 'floating-palette-btn-active' : ''}`.trim()}
              data-node-id={nodeId}
              onClick={handleToggleEntityAiPickerAction}
              title={t('workspaceCanvas.switchAiProfile')}
              aria-label={t('workspaceCanvas.switchAiProfile')}
            >
              <UserRound size={14} />
            </button>
            {isAiPickerOpen && (
              <div className="canvas-entity-ai-picker-menu" data-layout-interactive>
                {aiInstances.map((ai) => {
                  const aiId = normalizeText(ai.ai_instance_id)
                  if (!aiId) return null
                  const aiName = normalizeText(ai.name) || 'AI'
                  const isActive = aiId === (selectedEntityAiId || '')
                  return (
                    <button
                      key={aiId}
                      type="button"
                      className={`canvas-entity-ai-picker-item ${isActive ? 'is-active' : ''}`.trim()}
                      data-node-id={nodeId}
                      data-ai-id={aiId}
                      onClick={handleSelectEntityAiAction}
                      title={aiName}
                      aria-label={t('workspaceCanvas.switchAiTo', { name: aiName })}
                    >
                      <span className="canvas-entity-ai-picker-item-name">{aiName}</span>
                    </button>
                  )
                })}
              </div>
            )}
          </div>
        )}
        {canRenderEntityViewportAction && (
          <button
            type="button"
            className={`floating-palette-btn ${hasLinkedViewport ? 'floating-palette-btn-active' : ''}`.trim()}
            data-node-id={nodeId}
            onClick={handleEnsureEntityViewportAction}
            title={hasLinkedViewport ? t('workspaceCanvas.focusConnectedViewport') : t('workspaceCanvas.createConnectedViewport')}
            aria-label={hasLinkedViewport ? t('workspaceCanvas.focusConnectedViewport') : t('workspaceCanvas.createConnectedViewport')}
          >
            <Grid3x3 size={14} />
          </button>
        )}
        {canRenderEntityToggle && (
          <button
            type="button"
            className="floating-palette-btn"
            data-node-id={nodeId}
            onClick={handleToggleNodeCollapseAction}
            title={isCollapsedEntity ? t('workspaceCanvas.expandAiNode') : t('workspaceCanvas.collapseAiNode')}
            aria-label={isCollapsedEntity ? t('workspaceCanvas.expandAiNode') : t('workspaceCanvas.collapseAiNode')}
          >
            {isCollapsedEntity ? <Maximize2 size={14} /> : <Minimize2 size={14} />}
          </button>
        )}
        {canRenderUnbind && (
          <button
            type="button"
            className="floating-palette-btn"
            data-node-id={nodeId}
            onClick={handleDisconnectInstrumentAction}
            title={t('workspaceCanvas.unbindContext')}
            aria-label={t('workspaceCanvas.unbindContext')}
          >
            <Unlink size={14} />
          </button>
        )}
      </>
    )

    headerActionsCacheRef.current.set(nodeId, {
      signature,
      actions,
    })
    return actions
  }, [
    aiInstances,
    aiInstancesSignature,
    aiPickerNodeId,
    handleDisconnectInstrumentAction,
    handleEnsureEntityViewportAction,
    handleSelectEntityAiAction,
    handleToggleEntityAiPickerAction,
    handleToggleNodeCollapseAction,
    locale,
    t,
  ])

  const lodViewportX = isPanning ? lodViewRef.current.x : view.x
  const lodViewportY = isPanning ? lodViewRef.current.y : view.y
  const lodViewportScale = isPanning ? lodViewRef.current.scale : view.scale

  const nodeRenderState = useMemo(() => {
    const state: Record<string, { renderContent: boolean; lodReason: 'offscreen' | 'zoom' | 'deferred' | null }> = {}
    if (!ENABLE_CANVAS_CONTENT_VIRTUALIZATION) {
      sortedNodes.forEach((node) => {
        state[node.id] = {
          renderContent: true,
          lodReason: null,
        }
      })
      return state
    }

    const viewportWidth = viewportSize.width
    const viewportHeight = viewportSize.height

    sortedNodes.forEach((node) => {
      const sessionKey = normalizeText(node.data.sessionKey || node.data.sessionId)
      const isStreamingNode = node.type === 'chat' && Boolean(sessionKey && chatLoadingBySession[sessionKey])
      const stagedContentDeferred = (
        (
          initialContentDeferredNodeIds.has(node.id)
          || deferredContentNodeIds.has(node.id)
        )
        && shouldDeferCanvasNodeContentOnInitialFrame(node)
      )
      if (!viewportWidth || !viewportHeight) {
        state[node.id] = {
          renderContent: !stagedContentDeferred,
          lodReason: stagedContentDeferred ? 'deferred' : null,
        }
        return
      }

      const screenX = lodViewportX + node.layout.x * lodViewportScale
      const screenY = lodViewportY + node.layout.y * lodViewportScale
      const screenWidth = Math.max(1, node.layout.width * lodViewportScale)
      const screenHeight = Math.max(1, node.layout.height * lodViewportScale)
      const inViewport = (
        screenX + screenWidth >= -CONTENT_CULL_MARGIN_PX
        && screenY + screenHeight >= -CONTENT_CULL_MARGIN_PX
        && screenX <= viewportWidth + CONTENT_CULL_MARGIN_PX
        && screenY <= viewportHeight + CONTENT_CULL_MARGIN_PX
      )
      const lodHiddenByZoom = lodViewportScale < CONTENT_LOD_MIN_ZOOM
      const isCollapsedEntity = isEntityNode(node) && node.data.collapsed === true
      // Viewport nodes can host long-lived browser/app runtime (audio, playback, session state).
      // Visual LOD should not replace that runtime with a skeleton just because the canvas is
      // zoomed out or the viewport surface moved off-screen.
      // Media nodes are a single <img>/<video>: cheap at any zoom, and an image canvas that blanks
      // its images when zoomed out is unusable (every whiteboard tool keeps images visible).
      const alwaysRenderContent = isViewportNode(node) || node.type === 'media'
      const renderContent = (
        alwaysRenderContent
        || isCollapsedEntity
        || isStreamingNode
        || (contentHydrated && inViewport && !lodHiddenByZoom)
      ) && !stagedContentDeferred

      state[node.id] = {
        renderContent,
        lodReason: renderContent
          ? null
          : stagedContentDeferred
            ? 'deferred'
            : (!inViewport ? 'offscreen' : 'zoom'),
      }
    })

    return state
  }, [
    chatLoadingBySession,
    contentHydrated,
    deferredContentNodeIds,
    initialContentDeferredNodeIds,
    isPanning,
    lodViewportScale,
    lodViewportX,
    lodViewportY,
    sortedNodes,
    viewportSize.height,
    viewportSize.width,
  ])

  const getNodeAnchorScreenPoint = useCallback((node: CanvasWindowNode, anchor: 'input' | 'output') => {
    return getCanvasNodeAnchorScreenPoint(node, view, anchor)
  }, [renderScale, view.x, view.y])

  const categoryClusterOverlays = useMemo<CanvasCategoryClusterOverlay[]>(() => {
    if (!ENABLE_CANVAS_CATEGORY_CLUSTER_OVERLAYS || canvasRuntimeDensity === 'minimal' || renderScale < 0.72 || sortedNodes.length < 2) {
      return []
    }

    const familyGroups = new Map<string, Array<{
      nodeId: string
      left: number
      top: number
      width: number
      height: number
      centerX: number
      centerY: number
      presentation: IntelligenceCategoryPresentation
    }>>()

    sortedNodes.forEach((node) => {
      if (!isEntityNode(node)) return
      const renderState = nodeRenderState[node.id]
      if (!renderState?.renderContent || renderState.lodReason === 'offscreen') return
      const context = resolvedEntityContextByNodeId.get(node.id)
      const aiId = normalizeText(context?.aiId || resolveNodeTargetAiId(node.data))
      if (!aiId) return
      const presentation = categoryPresentationByAiId.get(aiId)
      if (!presentation || presentation.depth <= 0) return
      const left = view.x + node.layout.x * renderScale
      const top = view.y + node.layout.y * renderScale
      const width = Math.max(1, node.layout.width * renderScale)
      const height = Math.max(1, node.layout.height * renderScale)
      const group = familyGroups.get(presentation.familyKey) || []
      group.push({
        nodeId: node.id,
        left,
        top,
        width,
        height,
        centerX: left + width / 2,
        centerY: top + height / 2,
        presentation,
      })
      familyGroups.set(presentation.familyKey, group)
    })

    const overlays: CanvasCategoryClusterOverlay[] = []
    familyGroups.forEach((items, familyKey) => {
      if (items.length < 2) return
      const visited = new Set<number>()
      const threshold = Math.max(220, 420 * Math.max(renderScale, 0.65))
      for (let index = 0; index < items.length; index += 1) {
        if (visited.has(index)) continue
        const queue = [index]
        const cluster: typeof items = []
        visited.add(index)
        while (queue.length > 0) {
          const currentIndex = queue.shift() as number
          const current = items[currentIndex]
          cluster.push(current)
          for (let candidateIndex = 0; candidateIndex < items.length; candidateIndex += 1) {
            if (visited.has(candidateIndex)) continue
            const candidate = items[candidateIndex]
            const dx = candidate.centerX - current.centerX
            const dy = candidate.centerY - current.centerY
            if (Math.hypot(dx, dy) <= threshold) {
              visited.add(candidateIndex)
              queue.push(candidateIndex)
            }
          }
        }
        if (cluster.length < 2) continue
        const left = Math.min(...cluster.map((item) => item.left)) - 18
        const top = Math.min(...cluster.map((item) => item.top)) - 18
        const right = Math.max(...cluster.map((item) => item.left + item.width)) + 18
        const bottom = Math.max(...cluster.map((item) => item.top + item.height)) + 18
        const presentation = cluster[0]?.presentation
        if (!presentation) continue
        overlays.push({
          id: `${familyKey}-${cluster[0]?.nodeId || index}`,
          left,
          top,
          width: right - left,
          height: bottom - top,
          presentation,
        })
      }
    })

    return overlays
  }, [canvasRuntimeDensity, categoryPresentationByAiId, nodeRenderState, renderScale, resolvedEntityContextByNodeId, sortedNodes, view.x, view.y])

  const renderedEdges = useMemo(() => {
    return edges
      .map((edge) => {
        const sourceNode = nodeById.get(edge.sourceId)
        const targetNode = nodeById.get(edge.targetId)
        if (!sourceNode || !targetNode) return null
        if (!isValidCanvasEdge(edge, nodeById)) return null
        if (!isCanvasEdgeSourceNode(sourceNode) || !isInstrumentNode(targetNode)) return null
        const sourcePoint = getNodeAnchorScreenPoint(sourceNode, 'output')
        const targetPoint = getNodeAnchorScreenPoint(targetNode, 'input')
        const sourceContext = isEntityNode(sourceNode)
          ? resolvedEntityContextByNodeId.get(edge.sourceId)
          : undefined
        const targetContext = resolvedInstrumentContextByNodeId.get(edge.targetId)
        const sourceCategory = sourceContext?.aiId ? categoryPresentationByAiId.get(sourceContext.aiId) : undefined
        const targetCategory = targetContext?.aiId ? categoryPresentationByAiId.get(targetContext.aiId) : undefined
        const edgeStyle: CanvasCategoryEdgeStyle = isCanvasEdgeViewportOpenRelation(edge)
          ? {
              stroke: CANVAS_EDGE_STROKE_VIEWPORT,
              strokeWidth: 2.05,
              strokeOpacity: 0.82,
              strokeDasharray: '4 4',
            }
          : (() => {
              const affinity = compareIntelligenceCategoryAffinity(
                sourceCategory?.normalizedCategory,
                targetCategory?.normalizedCategory,
              )
              return sourceCategory
                ? affinity === 'same-branch'
                  ? {
                      stroke: CANVAS_EDGE_STROKE_STRONG,
                      strokeWidth: 2.4,
                      strokeOpacity: 0.9,
                    }
                  : affinity === 'same-family'
                    ? {
                        stroke: CANVAS_EDGE_STROKE_SOFT,
                        strokeWidth: 2.25,
                        strokeOpacity: 0.82,
                      }
                    : affinity === 'same-root'
                      ? {
                          stroke: CANVAS_EDGE_STROKE_SOFT,
                          strokeWidth: 2.05,
                          strokeOpacity: 0.68,
                        }
                      : affinity === 'cross-root'
                        ? {
                            stroke: CANVAS_EDGE_STROKE_MUTED,
                            strokeWidth: 1.85,
                            strokeOpacity: 0.48,
                            strokeDasharray: '6 6',
                          }
                        : {
                            stroke: CANVAS_EDGE_STROKE_SOFT,
                            strokeWidth: 1.95,
                            strokeOpacity: 0.62,
                            strokeDasharray: '3 5',
                          }
                : {
                    stroke: CANVAS_EDGE_STROKE_NEUTRAL,
                    strokeWidth: 1.8,
                    strokeOpacity: 0.52,
                    strokeDasharray: '3 5',
                  }
            })()
        return {
          edge,
          sourcePoint,
          targetPoint,
          edgeStyle,
          sourceAiId: sourceContext?.aiId,
          targetAiId: targetContext?.aiId,
          sourceFamilyKey: sourceCategory?.familyKey,
          targetFamilyKey: targetCategory?.familyKey,
        }
      })
      .filter((item): item is {
        edge: CanvasBindingEdge
        sourcePoint: { x: number; y: number }
        targetPoint: { x: number; y: number }
        edgeStyle: CanvasCategoryEdgeStyle
        sourceAiId: string | undefined
        targetAiId: string | undefined
        sourceFamilyKey: string | undefined
        targetFamilyKey: string | undefined
      } => Boolean(item))
  }, [categoryPresentationByAiId, edges, getNodeAnchorScreenPoint, nodeById, resolvedEntityContextByNodeId, resolvedInstrumentContextByNodeId])

  const handleEntityHoverIntent = useCallback((payload: { aiId?: string; familyKey?: string } | null) => {
    const edgeLayer = edgeLayerRef.current
    if (!edgeLayer) return
    const edgePaths = edgeLayer.querySelectorAll<SVGPathElement>('[data-edge-kind="binding"]')
    edgePaths.forEach((path) => {
      if (!payload) {
        path.removeAttribute('data-hover-state')
        return
      }
      const sourceAiId = path.getAttribute('data-source-ai') || ''
      const targetAiId = path.getAttribute('data-target-ai') || ''
      const sourceFamilyKey = path.getAttribute('data-source-family') || ''
      const targetFamilyKey = path.getAttribute('data-target-family') || ''
      const matchesAi = Boolean(payload.aiId && (sourceAiId === payload.aiId || targetAiId === payload.aiId))
      const matchesFamily = Boolean(payload.familyKey && (sourceFamilyKey === payload.familyKey || targetFamilyKey === payload.familyKey))
      path.setAttribute('data-hover-state', matchesAi || matchesFamily ? 'active' : 'dim')
    })
  }, [])

  const pendingEdgePreview = useMemo(() => {
    if (!pendingEdge) return null
    const sourceNode = nodeById.get(pendingEdge.sourceId)
    if (!sourceNode || !isCanvasEdgeSourceNode(sourceNode)) return null
    const sourcePoint = getNodeAnchorScreenPoint(sourceNode, 'output')
    return {
      sourcePoint,
      targetPoint: {
        x: pendingEdge.pointerX,
        y: pendingEdge.pointerY,
      },
    }
  }, [getNodeAnchorScreenPoint, nodeById, pendingEdge])

  const renderCanvasNode = useCallback((
    node: CanvasWindowNode,
    options?: {
      boundsRef?: React.RefObject<HTMLElement | null>
      layoutOverride?: FloatingPaletteLayout
      screenScale?: number
      coordinateScale?: number
      coordinateScaleRef?: React.RefObject<number>
      onUpdateLayout?: (nodeId: string, nextLayout: FloatingPaletteLayout) => void
    }
  ) => {
    const isCollapsedEntity = isEntityNode(node) && node.data.collapsed === true
    const isViewportNodeFullscreen = node.type === 'viewport' && fullscreenViewportNodeId === node.id
    const isViewportNodeImmersive = node.type === 'viewport'
      && viewportImmersiveTarget?.host === 'canvas'
      && viewportImmersiveTarget.canvasNodeId === node.id
    const renderState = nodeRenderState[node.id] || { renderContent: true, lodReason: null }
    const entityContext = resolvedEntityContextByNodeId.get(node.id)
    const instrumentContext = resolvedInstrumentContextByNodeId.get(node.id)
    const preferredViewportTarget = preferredViewportTargetByEntityNodeId.get(node.id)
    const viewportOpenTarget = viewportOpenTargetBySourceNodeId.get(node.id)
    const hasLinkedViewport = Boolean(preferredViewportTarget?.canvasNodeId || viewportOpenTarget?.viewportNodeId)
    const nodeRole = getNodeRole(node.type)
    const hasInboundBinding = inboundEdgeByTarget.has(node.id)
    const selectedEntityAiId = normalizeText(entityContext?.aiId || resolveNodeTargetAiId(node.data)) || undefined
    const entityRuntimeMeta = selectedEntityAiId ? entityRuntimeMetaByAiId.get(selectedEntityAiId) : undefined

    const nodeSessionId = normalizeText(node.data.sessionId)
    const nodeSessionKey = normalizeText(node.data.sessionKey)
    const nodeSubscription = node.type === 'chat'
      ? resolveSessionSubscription(chatSubscriptionIndex, nodeSessionId, nodeSessionKey, selectedEntityAiId)
      : null
    const chatRuntimeActive = node.type === 'chat' && Boolean(
      (nodeSessionKey && chatLoadingBySession[nodeSessionKey])
      || (nodeSessionId && chatLoadingBySession[nodeSessionId])
      || (nodeSubscription && ACTIVE_CANVAS_CHAT_RUNTIME_STATUSES.has(nodeSubscription.status))
    )
    const entityCategoryPresentation = selectedEntityAiId ? categoryPresentationByAiId.get(selectedEntityAiId) : undefined
    const isSelectedNode = selection?.kind === 'node' && selection.id === node.id
    const isRelatedToSelectedEdge = selection?.kind === 'edge' && edges.some((edge) => (
      edge.id === selection.id && (edge.sourceId === node.id || edge.targetId === node.id)
    ))
    const displayTitle = nodeRole === 'instrument' && instrumentContext?.bindMode === 'pinned'
      ? `${normalizeText(instrumentContext.aiName) || t('workspaceCanvas.bound')} ${
        node.type === 'viewport'
          ? t('app.header.viewport')
          : node.type === 'trigger'
            ? t('workspaceCanvas.trigger')
            : t('chat.debug')
      }`
      : node.title

    return (
      <CanvasWorkspaceNode
        key={node.id}
        node={node}
        boundsRef={options?.boundsRef ?? stageRef}
        displayTitle={displayTitle}
        screenScale={options?.screenScale}
        layoutOverride={options?.layoutOverride}
        coordinateScale={options?.coordinateScale}
        coordinateScaleRef={options?.coordinateScaleRef ?? (options?.coordinateScale === undefined ? renderScaleRef : undefined)}
        interactionLocked={canvasInteractionLocked}
        isSelected={Boolean(isSelectedNode)}
        isRelatedToSelectedEdge={Boolean(isRelatedToSelectedEdge)}
        headerActions={getHeaderActions(node.id, nodeRole, isCollapsedEntity, hasInboundBinding, hasLinkedViewport, selectedEntityAiId)}
        renderContent={renderState.renderContent}
        lodReason={renderState.lodReason}
        hasInboundBinding={hasInboundBinding}
        hasLinkedViewport={hasLinkedViewport}
        entityBindMode={entityContext?.bindMode}
        entityAiId={entityContext?.aiId}
        entityAiName={entityContext?.aiName}
        entityProfileImageUrl={entityContext?.profileImageUrl}

        entityVisualIdentity={entityContext?.visualIdentity}
        entityRuntimeStatus={entityRuntimeMeta?.status}
        entityRuntimeSourceKind={entityRuntimeMeta?.sourceKind}
        entityRuntimeNotify={entityRuntimeMeta?.notify}
        entityRuntimeSessionCount={entityRuntimeMeta?.sessionCount}
        chatRuntimeActive={chatRuntimeActive}
        entityCategoryPresentation={entityCategoryPresentation}
        onEntityHoverIntent={handleEntityHoverIntent}
        runtimeDensity={canvasRuntimeDensity}
        instrumentBindMode={instrumentContext?.bindMode}
        instrumentAiId={instrumentContext?.aiId}
        instrumentAiName={instrumentContext?.aiName}
        isViewportFullscreen={isViewportNodeFullscreen}
        isViewportImmersive={isViewportNodeImmersive}
        onToggleViewportFullscreen={toggleCanvasViewportFullscreen}
        preferredViewportNodeId={preferredViewportTarget?.canvasNodeId}
        preferredViewportBindMode={preferredViewportTarget?.bindMode}
        preferredViewportAiId={preferredViewportTarget?.aiId}
        preferredViewportAiName={preferredViewportTarget?.aiName}
        preferredViewportScopeKey={preferredViewportTarget?.scopeKey}
        fileViewportOpenScope={viewportOpenTarget?.viewportScope || null}
        fileViewportOpenTargetNodeId={viewportOpenTarget?.viewportNodeId}
        viewport={viewport}
        triggerPanel={triggerPanel}
        debugPanel={debugPanel}
        mcpPanel={mcpPanel}
        onFocusNode={focusNode}
        onSelectNode={handleNodeSelection}
        onCloseNode={closeNode}
        onCopyMediaNode={copyMediaNode}
        onUpdateNodeLayout={options?.onUpdateLayout ?? updateNodeLayout}
        onToggleNodeCollapse={toggleNodeCollapse}
        onEnsureEntityViewport={handleEnsureEntityViewport}
        onUpdateNodeSessionSelection={updateNodeSessionSelection}
        onExplorerAIActivate={handleExplorerAIActivate}
        onBeginEdgeLink={beginEdgeLink}
        onCompleteEdgeLink={completeEdgeLink}
        onNodeContextMenu={handleNodeContextMenu}
      />
    )
  }, [
    beginEdgeLink,
    closeNode,
    copyMediaNode,
    completeEdgeLink,
    debugPanel,
    edges,
    focusNode,
    getHeaderActions,
    handleEnsureEntityViewport,
    handleExplorerAIActivate,
    inboundEdgeByTarget,
    canvasInteractionLocked,
    mcpPanel,
    nodeRenderState,
    preferredViewportTargetByEntityNodeId,
    viewportOpenTargetBySourceNodeId,
    resolvedEntityContextByNodeId,
    resolvedInstrumentContextByNodeId,
    fullscreenViewportNodeId,
    viewportImmersiveTarget,
    toggleCanvasViewportFullscreen,
    toggleNodeCollapse,
    triggerPanel,
    updateNodeLayout,
    updateNodeSessionSelection,
    viewport,
    entityRuntimeMetaByAiId,
    canvasRuntimeDensity,
    categoryPresentationByAiId,
    chatLoadingBySession,
    chatSubscriptionIndex,
    handleEntityHoverIntent,
    handleNodeContextMenu,
    handleNodeSelection,
    selection,
    t,
  ])

  const activeNodeContextTarget = nodeContextMenu ? nodeById.get(nodeContextMenu.nodeId) || null : null
  const activeNodeContextIsEntity = Boolean(activeNodeContextTarget && isEntityNode(activeNodeContextTarget))
  const activeNodeContextIsChat = activeNodeContextTarget?.type === 'chat'
  const activeNodeContextIsImage = activeNodeContextTarget?.type === 'media' && activeNodeContextTarget.data.mediaKind === 'image'
  const activeNodeContextHasInboundBinding = Boolean(activeNodeContextTarget && inboundEdgeByTarget.has(activeNodeContextTarget.id))
  const activeNodeContextHasLinkedViewport = Boolean(
    activeNodeContextTarget && (
      preferredViewportTargetByEntityNodeId.get(activeNodeContextTarget.id)?.canvasNodeId
      || viewportOpenTargetBySourceNodeId.get(activeNodeContextTarget.id)?.viewportNodeId
    )
  )
  const activeNodeContextCollapseLabel = activeNodeContextTarget?.data.collapsed ? t('workspaceCanvas.expandNode') : t('workspaceCanvas.collapseNode')
  const activeNodeContextViewportLabel = activeNodeContextHasLinkedViewport ? t('workspaceCanvas.focusViewport') : t('workspaceCanvas.createViewport')
  const activeEdgeContextTarget = edgeContextMenu ? edges.find((edge) => edge.id === edgeContextMenu.edgeId) || null : null

  return (
    <div className="main-layout-solid main-layout-canvas flex-1 min-h-0 overflow-hidden bg-ide-bg text-ide-text" data-main-layout="true">
      <div className="relative h-full w-full flex min-h-0 gap-2 p-2">
        {activityBar ? (
          <ActivityBarHost
            mode="pinned"
            interactionLocked={interactionLocked}
          >
            {activityBar}
          </ActivityBarHost>
        ) : null}

        <div
          data-bento-region="canvas"
          className="layout-zone-surface flex-1 min-w-0 canvas-shell panel-theme-stable viewport-shell-stable overflow-hidden relative workspace-canvas-shell"
        >
          <div
            ref={viewportRef}
            className="workspace-canvas-viewport"
            onPointerDown={startPan}
            onContextMenu={handleCanvasContextMenu}
            onDragOver={handleCanvasDragOver}
            onDrop={handleCanvasDrop}
          >
            <WorkspaceCanvasBackdrop
              viewportRef={viewportRef}
              viewRef={backdropViewRef}
              view={view}
              invalidateRef={backdropInvalidateRef}
            />

            <div ref={clusterLayerRef} className="workspace-canvas-cluster-layer" aria-hidden="true">
              {categoryClusterOverlays.map((cluster) => (
                <div
                  key={cluster.id}
                  className="workspace-canvas-cluster"
                  style={{
                    left: `${cluster.left}px`,
                    top: `${cluster.top}px`,
                    width: `${cluster.width}px`,
                    height: `${cluster.height}px`,
                  } as React.CSSProperties}
                />
              ))}
            </div>

            {tabContextMenu ? (
              <div
                ref={contextMenuRef}
                className="workspace-canvas-context-menu"
                role="menu"
                style={{
                  left: `${tabContextMenu.x}px`,
                  top: `${tabContextMenu.y}px`,
                }}
                onPointerDown={(event) => event.stopPropagation()}
                onContextMenu={(event) => {
                  event.preventDefault()
                  event.stopPropagation()
                }}
              >
                <button type="button" role="menuitem" className="workspace-canvas-context-item" onClick={() => handleWorkspaceTabContextMenuAction('rename')}>
                  <Pencil size={14} />
                  <span>{t('workspaceCanvas.renameCanvas')}</span>
                </button>
                <span className="workspace-canvas-context-divider" />
                <button
                  type="button"
                  role="menuitem"
                  className="workspace-canvas-context-item"
                  onClick={() => handleWorkspaceTabContextMenuAction('close')}
                  disabled={documents.length <= 1}
                  title={documents.length <= 1 ? t('workspaceCanvas.requiredCanvas') : undefined}
                >
                  <X size={14} />
                  <span>{t('workspaceCanvas.closeTab')}</span>
                </button>
              </div>
            ) : edgeContextMenu && activeEdgeContextTarget ? (
              <div
                ref={contextMenuRef}
                className="workspace-canvas-context-menu"
                style={{
                  left: `${edgeContextMenu.x}px`,
                  top: `${edgeContextMenu.y}px`,
                }}
                onContextMenu={(event) => {
                  event.preventDefault()
                  event.stopPropagation()
                }}
              >
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleEdgeContextMenuAction('focus-source')}>
                  <MessageSquarePlus size={14} />
                  <span>{t('workspaceCanvas.focusSource')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleEdgeContextMenuAction('focus-target')}>
                  <Grid3x3 size={14} />
                  <span>{t('workspaceCanvas.focusTarget')}</span>
                </button>
                <span className="workspace-canvas-context-divider" />
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleEdgeContextMenuAction('disconnect')}>
                  <Unlink size={14} />
                  <span>{t('workspaceCanvas.disconnect')}</span>
                </button>
              </div>
            ) : nodeContextMenu && activeNodeContextTarget ? (
              <div
                ref={contextMenuRef}
                className="workspace-canvas-context-menu"
                style={{
                  left: `${nodeContextMenu.x}px`,
                  top: `${nodeContextMenu.y}px`,
                }}
                onContextMenu={(event) => {
                  event.preventDefault()
                  event.stopPropagation()
                }}
              >
                {activeNodeContextIsImage ? (
                  <>
                    <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('copy-image')}>
                      <Copy size={14} />
                      <span>{t('workspaceCanvas.copyImage')}</span>
                    </button>
                    <span className="workspace-canvas-context-divider" />
                  </>
                ) : null}
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('center')}>
                  <Maximize2 size={14} />
                  <span>{t('workspaceCanvas.centerInView')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('reset-size')}>
                  <Minimize2 size={14} />
                  <span>{t('workspaceCanvas.resetSize')}</span>
                </button>
                {activeNodeContextIsChat ? (
                  <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('toggle-collapse')}>
                    {activeNodeContextTarget.data.collapsed ? <Maximize2 size={14} /> : <Minimize2 size={14} />}
                    <span>{activeNodeContextCollapseLabel}</span>
                  </button>
                ) : null}
                {activeNodeContextIsEntity ? (
                  <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('ensure-viewport')}>
                    <Grid3x3 size={14} />
                    <span>{activeNodeContextViewportLabel}</span>
                  </button>
                ) : null}
                {activeNodeContextHasInboundBinding ? (
                  <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('disconnect')}>
                    <Unlink size={14} />
                    <span>{t('workspaceCanvas.disconnectBinding')}</span>
                  </button>
                ) : null}
                <span className="workspace-canvas-context-divider" />
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleNodeContextMenuAction('close')}>
                  <X size={14} />
                  <span>{t('workspaceCanvas.closeNode')}</span>
                </button>
              </div>
            ) : canvasContextMenu ? (
              <div
                ref={contextMenuRef}
                className="workspace-canvas-context-menu"
                style={{
                  left: `${canvasContextMenu.x}px`,
                  top: `${canvasContextMenu.y}px`,
                }}
                onContextMenu={(event) => {
                  event.preventDefault()
                  event.stopPropagation()
                }}
              >
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('chat')}>
                  <MessageSquarePlus size={14} />
                  <span>{t('workspaceCanvas.newAiChat')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('explorer')}>
                  <SearchCode size={14} />
                  <span>{t('sidebar.aiExplorer')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('files')}>
                  <FolderTree size={14} />
                  <span>{t('workspaceCanvas.filesExplorer')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('search')}>
                  <Search size={14} />
                  <span>{t('common.search')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('viewport')}>
                  <Grid3x3 size={14} />
                  <span>{t('app.header.viewport')}</span>
                </button>
                <span className="workspace-canvas-context-divider" />
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('fit')}>
                  <Maximize2 size={14} />
                  <span>{t('workspaceCanvas.fitContent')}</span>
                </button>
                <button type="button" className="workspace-canvas-context-item" onClick={() => handleCanvasContextMenuAction('reset')}>
                  <RotateCcw size={14} />
                  <span>{t('workspaceCanvas.resetView')}</span>
                </button>
              </div>
            ) : null}

            <svg
              ref={edgeLayerRef}
              className="workspace-canvas-edge-layer"
              width={Math.max(0, viewportSize.width)}
              height={Math.max(0, viewportSize.height)}
              viewBox={`0 0 ${Math.max(1, viewportSize.width)} ${Math.max(1, viewportSize.height)}`}
              aria-hidden="true"
            >
              {renderedEdges.map(({ edge, sourcePoint, targetPoint, edgeStyle, sourceAiId, targetAiId, sourceFamilyKey, targetFamilyKey }) => {
                const delta = Math.max(40, Math.abs(targetPoint.x - sourcePoint.x) * 0.45)
                const path = `M ${sourcePoint.x} ${sourcePoint.y} C ${sourcePoint.x + delta} ${sourcePoint.y}, ${targetPoint.x - delta} ${targetPoint.y}, ${targetPoint.x} ${targetPoint.y}`
                const isSelectedEdge = selection?.kind === 'edge' && selection.id === edge.id
                const shouldDimEdge = selection?.kind === 'edge' && !isSelectedEdge
                return (
                  <g key={edge.id}>
                    <path
                      className="workspace-canvas-edge-hit"
                      d={path}
                      onPointerDown={(event) => {
                        if (event.button !== 0) return
                        event.stopPropagation()
                        handleEdgeSelection(edge.id)
                      }}
                      onContextMenu={(event) => handleEdgeContextMenu(event, edge.id)}
                    />
                    <path
                      className="workspace-canvas-edge"
                      d={path}
                      stroke={edgeStyle.stroke}
                      strokeWidth={edgeStyle.strokeWidth}
                      strokeOpacity={edgeStyle.strokeOpacity}
                      strokeDasharray={edgeStyle.strokeDasharray}
                      data-edge-kind={isCanvasEdgeViewportOpenRelation(edge) ? 'viewport-open' : 'binding'}
                      data-source-ai={sourceAiId || ''}
                      data-target-ai={targetAiId || ''}
                      data-source-family={sourceFamilyKey || ''}
                      data-target-family={targetFamilyKey || ''}
                      data-selected={isSelectedEdge ? 'true' : undefined}
                      data-selection-dim={shouldDimEdge ? 'true' : undefined}
                    />
                  </g>
                )
              })}
              {pendingEdgePreview && (
                <path
                  className="workspace-canvas-edge workspace-canvas-edge--pending"
                  d={`M ${pendingEdgePreview.sourcePoint.x} ${pendingEdgePreview.sourcePoint.y} C ${pendingEdgePreview.sourcePoint.x + 48} ${pendingEdgePreview.sourcePoint.y}, ${pendingEdgePreview.targetPoint.x - 48} ${pendingEdgePreview.targetPoint.y}, ${pendingEdgePreview.targetPoint.x} ${pendingEdgePreview.targetPoint.y}`}
                />
              )}
            </svg>

            <div
              ref={stageRef}
              className="workspace-canvas-stage"
              style={{
                width: '1px',
                height: '1px',
                transform: stageTransform,
              }}
              aria-hidden={sortedNodes.length === 0}
            >
              {stageNodes.map((node) => renderCanvasNode(node))}
            </div>

            <div ref={screenViewportLayerRef} className="workspace-canvas-window-layer">
              {screenSpaceNodes.map((node) => {
                const screenLayout = projectNodeLayoutToScreen(node.layout, view)
                const viewportFullscreenLayout = fullscreenViewportNodeId === node.id
                  ? {
                      x: CANVAS_VIEWPORT_FULLSCREEN_SIDE_INSET_PX,
                      y: CANVAS_VIEWPORT_FULLSCREEN_TOP_INSET_PX,
                      width: Math.max(1, viewportSize.width - CANVAS_VIEWPORT_FULLSCREEN_SIDE_INSET_PX * 2),
                      height: Math.max(1, viewportSize.height - CANVAS_VIEWPORT_FULLSCREEN_TOP_INSET_PX - CANVAS_VIEWPORT_FULLSCREEN_BOTTOM_INSET_PX),
                      z: screenLayout.z,
                    }
                  : null
                return renderCanvasNode(node, {
                  boundsRef: viewportRef,
                  layoutOverride: viewportFullscreenLayout || screenLayout,
                  screenScale: viewportFullscreenLayout ? 1 : view.scale,
                  coordinateScale: 1,
                  onUpdateLayout: updateScreenSpaceNodeLayout,
                })
              })}
            </div>

          </div>

          <div className="workspace-canvas-tabbar" data-layout-interactive>
            {documents.map((document) => {
              const isActive = document.id === activeDocumentId
              const canClose = documents.length > 1
              return (
                <div
                  key={document.id}
                  className={`workspace-canvas-tab ${isActive ? 'is-active' : ''}`}
                  onContextMenu={(event) => openWorkspaceTabContextMenu(event, document.id)}
                >
                  {editingDocumentId === document.id ? (
                    <input
                      type="text"
                      className="workspace-canvas-tab-rename"
                      value={documentNameDraft}
                      onChange={(event) => setDocumentNameDraft(event.target.value)}
                      onBlur={() => commitWorkspaceDocumentRename(document.id)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') {
                          event.preventDefault()
                          event.stopPropagation()
                          commitWorkspaceDocumentRename(document.id)
                        } else if (event.key === 'Escape') {
                          event.preventDefault()
                          event.stopPropagation()
                          resetWorkspaceDocumentRenameEditor()
                        }
                      }}
                      onClick={(event) => event.stopPropagation()}
                      onPointerDown={(event) => event.stopPropagation()}
                      title={document.name}
                      aria-label={t('workspaceCanvas.renameTab', { name: document.name })}
                      disabled={!workspaceHydrated}
                      autoFocus
                    />
                  ) : (
                    <button
                      type="button"
                      className="workspace-canvas-tab-select"
                      onClick={() => switchWorkspaceDocument(document.id)}
                      onDoubleClick={(event) => {
                        event.preventDefault()
                        event.stopPropagation()
                        if (!isActive) {
                          switchWorkspaceDocument(document.id)
                        }
                        startWorkspaceDocumentRename(document.id)
                      }}
                      onKeyDown={(event) => {
                        if (event.key !== 'F2') return
                        event.preventDefault()
                        event.stopPropagation()
                        if (!isActive) {
                          switchWorkspaceDocument(document.id)
                        }
                        startWorkspaceDocumentRename(document.id)
                      }}
                      title={t('workspaceCanvas.renameHint', { name: document.name })}
                      aria-label={t('workspaceCanvas.switchTab', { name: document.name })}
                      aria-keyshortcuts="F2"
                      disabled={!workspaceHydrated}
                    >
                      <span className="workspace-canvas-tab-label">{document.name}</span>
                    </button>
                  )}
                  <button
                    type="button"
                    className="workspace-canvas-tab-close"
                    onClick={(event) => {
                      event.preventDefault()
                      event.stopPropagation()
                      closeWorkspaceDocument(document.id)
                    }}
                    disabled={!canClose || !workspaceHydrated}
                    title={canClose ? t('workspaceCanvas.closeTab') : t('workspaceCanvas.requiredCanvas')}
                    aria-label={t('workspaceCanvas.closeNamedTab', { name: document.name })}
                  >
                    <X size={12} />
                  </button>
                </div>
              )
            })}
            <button
              type="button"
              className="workspace-canvas-tab-add"
              onClick={createWorkspaceDocument}
              title={t('workspaceCanvas.newTab')}
              aria-label={t('workspaceCanvas.newTab')}
              disabled={!workspaceHydrated}
            >
              <Plus size={13} />
            </button>
          </div>

          <div className="workspace-canvas-toolbar" data-layout-interactive>
            <button
              type="button"
              className={`workspace-canvas-toolbtn ${workspaceBusy || !workspaceHydrated ? 'is-busy' : ''}`}
              onClick={() => void handleSaveWorkspace()}
              title={t('workspaceCanvas.saveWorkspaceShortcut')}
              aria-label={t('workspaceCanvas.saveWorkspace')}
              disabled={workspaceBusy || !workspaceHydrated}
            >
              <Save size={14} />
            </button>
            <button
              type="button"
              className={`workspace-canvas-toolbtn ${workspaceBusy || !workspaceHydrated ? 'is-busy' : ''}`}
              onClick={() => void handleLoadWorkspace()}
              title={t('workspaceCanvas.loadWorkspaceShortcut')}
              aria-label={t('workspaceCanvas.loadWorkspace')}
              disabled={workspaceBusy || !workspaceHydrated}
            >
              <FolderOpen size={14} />
            </button>
            <div className="workspace-canvas-toolbar-overflow" ref={toolbarMenuRef}>
              <button
                type="button"
                className={`workspace-canvas-toolbtn ${toolbarMenuOpen ? 'is-active' : ''}`}
                onClick={() => setToolbarMenuOpen((open) => !open)}
                title={t('workspaceCanvas.moreActions')}
                aria-label={t('workspaceCanvas.moreActions')}
                aria-haspopup="menu"
                aria-expanded={toolbarMenuOpen}
                disabled={!workspaceHydrated}
              >
                <MoreHorizontal size={15} />
              </button>
              {toolbarMenuOpen && (
                <div className="workspace-canvas-toolbar-menu" role="menu" aria-label={t('workspaceCanvas.actions')}>
                  <button type="button" role="menuitem" onClick={() => { handleClearCanvas(); setToolbarMenuOpen(false) }}>
                    <Trash2 size={14} />
                    <span>{t('workspaceCanvas.clear')}</span>
                  </button>
                  <button type="button" role="menuitem" onClick={() => { openExplorerPalette('ai'); setToolbarMenuOpen(false) }}>
                    <SearchCode size={14} />
                    <span>{t('workspaceCanvas.openExplorer')}</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      spawnNode('chat', {
                        data: {
                          targetAiId: preferredAI?.ai_instance_id,
                          aiName: preferredAI?.name,
                          bindMode: preferredAI?.ai_instance_id ? 'pinned' : 'global',
                          sessionId: generateClientSessionId(),
                          collapsed: Boolean(preferredAI?.ai_instance_id),
                        },
                      })
                      setToolbarMenuOpen(false)
                    }}
                  >
                    <MessageSquarePlus size={14} />
                    <span>{t('workspaceCanvas.newAiChat')}</span>
                  </button>
                  <button type="button" role="menuitem" onClick={() => { spawnNode('viewport'); setToolbarMenuOpen(false) }}>
                    <Grid3x3 size={14} />
                    <span>{t('workspaceCanvas.newViewport')}</span>
                  </button>
                  <button type="button" role="menuitem" onClick={() => { spawnNode('trigger'); setToolbarMenuOpen(false) }}>
                    <Zap size={14} />
                    <span>{t('workspaceCanvas.triggerPanel')}</span>
                  </button>
                  <button type="button" role="menuitem" onClick={() => { spawnNode('debug'); setToolbarMenuOpen(false) }}>
                    <Bug size={14} />
                    <span>{t('workspaceCanvas.debugPanel')}</span>
                  </button>
                  <button type="button" role="menuitem" onClick={() => { spawnNode('mcp'); setToolbarMenuOpen(false) }}>
                    <Server size={14} />
                    <span>{t('app.header.mcpServers')}</span>
                  </button>
                </div>
              )}
            </div>
            <span className="workspace-canvas-divider" />
            <button
              type="button"
              className="workspace-canvas-toolbtn"
              onClick={() => adjustZoom(-ZOOM_STEP)}
              title={t('workspaceCanvas.zoomOut')}
              aria-label={t('workspaceCanvas.zoomOut')}
              disabled={!workspaceHydrated}
            >
              <Minus size={14} />
            </button>
            <button
              type="button"
              className="workspace-canvas-toolbtn"
              onClick={() => adjustZoom(ZOOM_STEP)}
              title={t('workspaceCanvas.zoomIn')}
              aria-label={t('workspaceCanvas.zoomIn')}
              disabled={!workspaceHydrated}
            >
              <Plus size={14} />
            </button>
            <button
              type="button"
              className="workspace-canvas-toolbtn"
              onClick={resetView}
              title={t('workspaceCanvas.resetCanvasView')}
              aria-label={t('workspaceCanvas.resetCanvasView')}
              disabled={!workspaceHydrated}
            >
              <RotateCcw size={14} />
            </button>
            <div className="workspace-canvas-zoom">{Math.round(view.scale * 100)}%</div>
          </div>

          <div className="workspace-canvas-hint" data-layout-interactive>
            <span>{t('workspaceCanvas.help')}</span>
          </div>
        </div>
      </div>
    </div>
  )
})

export default WorkspaceCanvas
