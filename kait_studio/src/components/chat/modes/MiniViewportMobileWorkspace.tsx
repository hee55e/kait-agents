import { AppWindow, ChevronLeft, ChevronRight, GitBranch, PanelsTopLeft, PictureInPicture2, X } from 'lucide-react'
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from 'react'

import { shallow } from 'zustand/shallow'

import { useTranslation } from '../../../locales'
import { isViewportType, type ViewportCreateOptions } from '../../../stores/viewportStore'
import { hasKaitDesktopBridge } from '../../../utils/platform'
import {
  requestMiniChatViewportActivation,
  requestMiniChatViewportClose,
  requestMiniChatViewportCreate,
} from '../../../services/miniChatWindowBridge'
import type {
  MiniViewportMirrorState,
  MiniViewportProjection,
} from '../../../services/miniViewportProjection'
import useStore from '../../../stores/useStore'
import ViewportTabBar from '../../viewport/ViewportTabBar'
import ViewportInstanceComponent from '../../viewport/ViewportInstance'
import useMiniViewportTransport from './useMiniViewportTransport'

import MiniViewportEmptyState from './MiniViewportEmptyState'
import MiniViewportLiveBrowser from './MiniViewportLiveBrowser'
import BrowserActivityBoard from './MiniViewportBrowserActivityBoard'
import { MOBILE_PUBLIC_BACK_REQUEST_EVENT } from '../../../utils/mobilePublic'
import {
  MINI_VIEWPORT_EDGE_HANDLE_CLASS,
  MINI_VIEWPORT_EMPTY_STATE_CLASS,
  MINI_VIEWPORT_META_PREVIEW_CLASS,
  MINI_VIEWPORT_OVERLAY_CHIP_CLASS,
  MINI_VIEWPORT_OVERLAY_INFO_CLASS,
  MINI_VIEWPORT_ICON_BUTTON_MEDIUM_CLASS,
  MINI_VIEWPORT_ICON_BUTTON_SMALL_CLASS,
  MINI_VIEWPORT_TEXT_PREVIEW_CLASS,
  getMiniViewportCardClass,
} from './miniViewportSurface'

const SWIPE_THRESHOLD_PX = 64
const SWIPE_EDGE_GESTURE_ZONE_PX = 20
const SURFACE_SWITCH_TARGET_WIDTH_PX = 44
const SWIPE_EDGE_ZONE_HEIGHT_PX = 128
const SWIPE_DIRECTION_LOCK_PX = 8
const PIP_DEFAULT_HIDDEN = true
const PIP_DEFAULT_SIZE = { width: 188, height: 140 } as const
const PIP_MIN_SIZE = { width: 164, height: 120 } as const
const PIP_MAX_SIZE = { width: 420, height: 320 } as const
const PIP_MARGIN = 16

type MainSurface = 'chat' | 'viewport'
type ViewportDensity = 'full' | 'compact' | 'tight'

interface MiniViewportMobileWorkspaceProps {
  chatContent: ReactNode
  chatTitle: string
  chatSubtitle?: string | null
  openViewportRequestToken?: number
  activeSurface?: MainSurface
  onActiveSurfaceChange?: (surface: MainSurface) => void
  hideSurfaceEdgeControls?: boolean
  /**
   * The owner's own "done" signal after acting on a screen themselves (a captcha, a login).
   * It is deliberately just a message: the waiting run resumes because the owner said so,
   * not because this component decided the screen was satisfied.
   */
  onOwnerDone?: () => void
}

interface PipPosition {
  x: number
  y: number
}

interface PipSize {
  width: number
  height: number
}


interface ElementSize {
  width: number
  height: number
}

function clamp(value: number, min: number, max: number): number {
  if (Number.isNaN(value)) return min
  return Math.min(Math.max(value, min), max)
}

function resolveViewportDensity(width: number): ViewportDensity {
  if (width < 320) return 'tight'
  if (width < 460) return 'compact'
  return 'full'
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}


function isGlobalMiniViewportInstance(instance: { state?: Record<string, unknown> | null }): boolean {
  return !normalizeText(instance.state?.canvas_node_id)
}

function selectGlobalMiniViewportIds(state: { viewportInstances: Array<{ id: string; state?: Record<string, unknown> | null }> }): string[] {
  return state.viewportInstances
    .filter(isGlobalMiniViewportInstance)
    .map((instance) => instance.id)
}

function useElementSize<T extends HTMLElement>(): [MutableRefObject<T | null>, ElementSize] {
  const ref = useRef<T | null>(null)
  const [size, setSize] = useState<ElementSize>({ width: 0, height: 0 })

  useEffect(() => {
    const element = ref.current
    if (!element) return

    const update = () => {
      const bounds = element.getBoundingClientRect()
      const nextSize = {
        width: Math.round(bounds.width),
        height: Math.round(bounds.height),
      }
      setSize((prev) => (
        prev.width === nextSize.width && prev.height === nextSize.height
          ? prev
          : nextSize
      ))
    }

    update()

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(() => update())
      observer.observe(element)
      return () => observer.disconnect()
    }

    window.addEventListener('resize', update)
    return () => window.removeEventListener('resize', update)
  }, [])

  return [ref, size]
}

function buildFallbackProjection(viewportState: MiniViewportMirrorState | null): MiniViewportProjection | null {
  if (!viewportState?.viewportInstances?.length) return null
  const activeViewport = viewportState.viewportInstances.find((instance) => instance.id === viewportState.activeViewportId)
    || viewportState.viewportInstances[0]
  if (!activeViewport) return null
  return {
    viewportId: activeViewport.id,
    viewportType: activeViewport.type === 'graph' || activeViewport.type === 'browser' || activeViewport.type === 'app' || activeViewport.type === 'preview'
      ? activeViewport.type
      : 'app',
    title: activeViewport.title,
    subtitle: typeof activeViewport.type === 'string' ? activeViewport.type : null,
    previewKind: activeViewport.type === 'graph'
      ? 'graph'
      : activeViewport.type === 'browser'
        ? 'browser'
        : 'app',
    previewSrc: null,
    previewText: null,
    previewLabel: typeof activeViewport.type === 'string' ? activeViewport.type.toUpperCase() : 'VIEWPORT',
  }
}

function resolveProjectionToneLabel(t: ReturnType<typeof useTranslation>['t'], viewportType: MiniViewportProjection['viewportType']): string {
  return viewportType === 'graph'
    ? t('chatMini.viewport.typeGraph')
    : viewportType === 'browser'
      ? t('chatMini.viewport.typeBrowser')
      : viewportType === 'preview'
        ? t('chatMini.viewport.typePreview')
        : t('chatMini.viewport.typeApp')
}

function ProjectionPreviewCard({
  projection,
  onOpen,
  onClose,
}: {
  projection: MiniViewportProjection
  onOpen: () => void
  onClose: () => void
}) {
  const { t } = useTranslation()

  const preview = (() => {
    if (projection.previewKind === 'image' && projection.previewSrc) {
      return <img src={projection.previewSrc} alt={projection.title} className="h-full w-full object-cover" loading="lazy" />
    }
    if (projection.previewKind === 'video' && projection.previewSrc) {
      return <video src={projection.previewSrc} className="h-full w-full object-cover" muted playsInline preload="metadata" />
    }
    if (projection.previewKind === 'text' && projection.previewText) {
      return (
        <div className={`${MINI_VIEWPORT_TEXT_PREVIEW_CLASS} px-3 py-2`}>
          <p className="text-xs leading-5 whitespace-pre-wrap break-words">{projection.previewText}</p>
        </div>
      )
    }
    return (
      <div className={`${MINI_VIEWPORT_META_PREVIEW_CLASS} px-3 py-3`}>
        <div className="min-w-0">
          <div className="text-[10px] uppercase tracking-[0.16em] text-ide-muted">
            {resolveProjectionToneLabel(t, projection.viewportType)}
          </div>
          <div className="mt-1 truncate text-xs font-medium text-ide-text">{projection.previewLabel || projection.title}</div>
        </div>
        {projection.viewportType === 'graph'
          ? <GitBranch className="h-8 w-8 shrink-0 text-ide-accent" />
          : <AppWindow className="h-8 w-8 shrink-0 text-ide-accent" />}
      </div>
    )
  })()

  return (
    <div className={`${getMiniViewportCardClass('compact')} h-full w-full`}>
      <button type="button" onClick={onOpen} className="absolute inset-0 z-0" aria-label={t('chatMini.viewport.openViewport')} />
      <div className="pointer-events-none absolute inset-0 z-0">{preview}</div>
      <div className="absolute inset-x-0 top-0 z-[1] flex items-center justify-between px-3 py-2">
        <div className={`${MINI_VIEWPORT_OVERLAY_CHIP_CLASS} text-[10px]`}>
          {t('chatMini.viewport.label')}
        </div>
        <button
          type="button"
          onClick={(event) => {
            event.stopPropagation()
            onClose()
          }}
          className={MINI_VIEWPORT_ICON_BUTTON_SMALL_CLASS}
          aria-label={t('chatMini.viewport.hidePip')}
        >
          <X size={14} />
        </button>
      </div>
      <div className="absolute inset-x-0 bottom-0 z-[1] px-3 pb-3 pt-8">
        <div className={MINI_VIEWPORT_OVERLAY_INFO_CLASS}>
          <div className="truncate text-xs font-semibold text-ide-text">{projection.title}</div>
          {projection.subtitle ? <div className="mt-1 line-clamp-2 text-[11px] leading-5 text-ide-muted">{projection.subtitle}</div> : null}
        </div>
      </div>
    </div>
  )
}

function MirroredViewportPane({
  density,
  onActivateViewport,
  onCloseViewport,
  onCreateViewport,
  projection,
  renderLiveViewport,
  viewportState,
  onOwnerDone,
}: {
  viewportState: MiniViewportMirrorState | null
  projection: MiniViewportProjection | null
  renderLiveViewport: boolean
  onOwnerDone?: () => void
  onActivateViewport: (instanceId: string) => void
  onCloseViewport: (instanceId: string) => boolean
  onCreateViewport: (
    viewportType: string,
    initialState?: Record<string, unknown>,
    title?: string | null,
    options?: ViewportCreateOptions,
  ) => string | null
  density: ViewportDensity
}) {
  const { t } = useTranslation()
  const viewportInstances = viewportState?.viewportInstances ?? []
  const activeViewportId = viewportState?.activeViewportId ?? null
  const activeViewport = viewportInstances.find((instance) => instance.id === activeViewportId)
    || viewportInstances[0]
    || null
  const activeProjection = projection || buildFallbackProjection(viewportState)

  // A browser viewport is not a picture of state — it is a live screen the owner must be
  // able to watch and touch. The projection card cannot carry that (it caps inline images
  // and strips screenshot keys), so a browser gets the live surface instead.
  //
  // This must be decided before `renderLiveViewport`. A surface without the desktop bridge
  // (a phone, a plain browser tab) cannot instantiate the attached Chromium, so rendering
  // the viewport component there only reaches the "Desktop Bridge Required" gate. A pane
  // opened by another window is the same case from the other side: the browser is already
  // hosted there, so mounting a second slot would duplicate it. Both get the frame stream.
  const hasDesktopBridge = hasKaitDesktopBridge()
  const hostsBrowserLocally = hasDesktopBridge && renderLiveViewport
  const liveBrowserViewportId = activeViewport?.type === 'browser'
    ? normalizeText((activeViewport.state || {}).viewport_id) || normalizeText(activeViewport.id)
    : ''
  const liveBrowserSessionId = activeViewport?.type === 'browser'
    ? normalizeText(activeViewport.sessionId) || null
    : null
  // The desktop registered this browser under the authority it derived; carry the same
  // scope so the controller lookup resolves to that browser instead of the signed-in user.
  const liveBrowserOwnerProfileId = activeViewport?.type === 'browser'
    ? normalizeText((activeViewport.state || {}).owner_profile_id) || null
    : null
  const liveBrowserBoundAiId = activeViewport?.type === 'browser'
    ? normalizeText((activeViewport.state || {}).bound_ai_id) || null
    : null

  // Activity view answers a different question than the single live browser: not "what is
  // this viewport doing" but "what is every browser doing right now". It is offered only
  // when more than one browser is open, because with a single one it would just repeat the
  // tile that is already on screen.
  const [showActivityView, setShowActivityView] = useState(false)
  const browserViewportCount = viewportInstances.filter(
    (instance) => instance.type === 'browser',
  ).length
  const activityViewAvailable = browserViewportCount > 1
  const activityViewActive = showActivityView && activityViewAvailable

  if (viewportInstances.length === 0) {
    return (
      <MiniViewportEmptyState
        onCreateViewport={(viewportType) => {
          onCreateViewport(viewportType, {}, null, { activate: true })
        }}
      />
    )
  }

  return (
    <div
      data-testid="mini-viewport-mobile-pane"
      className={[
        'flex h-full min-h-0 flex-col',
        getMiniViewportCardClass(density),
        density !== 'full'
          ? '[&_[data-viewport-id]]:text-[12px] [&_[data-viewport-type="browser"]]:text-[12px] [&_.no-scrollbar]:px-0 [&_[data-viewport-type]]:min-w-0'
          : '',
      ].filter(Boolean).join(' ')}>
      <ViewportTabBar
        viewportInstances={viewportInstances}
        activeViewportId={activeViewportId}
        activateViewport={onActivateViewport}
        closeViewport={onCloseViewport}
        createViewportInstance={onCreateViewport}
        hideCollapseButton
        density={density}
      />
      <div className="flex-1 min-h-0 relative" onContextMenu={(event) => event.stopPropagation()}>
        {activityViewAvailable ? (
          <div className="absolute inset-x-0 top-0 z-10 flex justify-end px-1.5 pt-1.5">
            <button
              type="button"
              data-testid="browser-activity-toggle"
              onClick={() => setShowActivityView((value) => !value)}
              className={[
                'rounded-full px-2.5 py-1 text-[10px] font-medium backdrop-blur transition-colors',
                activityViewActive
                  ? 'bg-emerald-400/25 text-emerald-100'
                  : 'bg-black/45 text-white/70 hover:text-white',
              ].join(' ')}
            >
              {t('chatMini.viewport.activityToggle')} · {browserViewportCount}
            </button>
          </div>
        ) : null}
        {activityViewActive ? (
          <div className="absolute inset-0 p-1 pt-8">
            <BrowserActivityBoard instances={viewportInstances} onOwnerDone={onOwnerDone} />
          </div>
        ) : liveBrowserViewportId && !hostsBrowserLocally ? (
          <div className="absolute inset-0 p-1">
            <MiniViewportLiveBrowser
              viewportId={liveBrowserViewportId}
              sessionId={liveBrowserSessionId}
              ownerProfileId={liveBrowserOwnerProfileId}
              boundAiId={liveBrowserBoundAiId}
              onOwnerDone={onOwnerDone}
            />
          </div>
        ) : renderLiveViewport ? (
          viewportInstances.map((instance) => (
            <ViewportInstanceComponent
              key={instance.id}
              instance={instance}
              isActive={instance.id === activeViewportId}
            />
          ))
        ) : activeProjection ? (
          <div className="absolute inset-0 p-2">
            <ProjectionPreviewCard
              projection={activeProjection}
              onOpen={() => {
                const targetViewportId = activeViewport?.id || activeProjection.viewportId
                if (targetViewportId) onActivateViewport(targetViewportId)
              }}
              onClose={() => {
                if (activeViewport?.id) onCloseViewport(activeViewport.id)
              }}
            />
          </div>
        ) : null}
      </div>
    </div>
  )
}

function MiniViewportMobileWorkspace({
  chatContent,
  chatTitle: _chatTitle,
  chatSubtitle: _chatSubtitle,
  openViewportRequestToken = 0,
  activeSurface,
  onActiveSurfaceChange,
  hideSurfaceEdgeControls = false,
  onOwnerDone,
}: MiniViewportMobileWorkspaceProps) {
  const { t } = useTranslation()
  const { hasRemoteOpener, projection, viewportState } = useMiniViewportTransport()
  const {
    activateViewport: activateLocalViewport,
    closeViewport: closeLocalViewport,
    createViewportInstance: createLocalViewportInstance,
  } = useStore((state) => ({
    activateViewport: state.activateViewport,
    closeViewport: state.closeViewport,
    createViewportInstance: state.createViewportInstance,
  }), shallow)
  const localViewportInstances = useStore(selectGlobalMiniViewportIds, shallow)
  const localViewportInstancesById = useStore((state) => Object.fromEntries(
    state.viewportInstances
      .filter((instance) => isGlobalMiniViewportInstance(instance))
      .map((instance) => [instance.id, instance]),
  ), shallow)
  const requestedActiveViewportId = useStore((state) => state.activeViewportId)
  const localViewportState = useMemo(() => {
    const viewportInstances = localViewportInstances
      .map((id) => localViewportInstancesById[id])
      .filter((instance): instance is NonNullable<typeof instance> => Boolean(instance))
    const normalizedActiveViewportId = normalizeText(requestedActiveViewportId)
    const activeViewportId = viewportInstances.some((instance) => instance.id === normalizedActiveViewportId)
      ? normalizedActiveViewportId
      : viewportInstances[0]?.id || null
    return viewportInstances.length > 0 ? { viewportInstances, activeViewportId } : null
  }, [localViewportInstances, localViewportInstancesById, requestedActiveViewportId])
  const effectiveViewportState = useMemo(() => {
    if (hasRemoteOpener) return viewportState
    if (localViewportState) return localViewportState
    return viewportState
  }, [hasRemoteOpener, localViewportState, viewportState])
  const fallbackProjection = useMemo(
    () => projection || buildFallbackProjection(effectiveViewportState),
    [effectiveViewportState, projection],
  )
  const hasViewportSurface = Boolean(effectiveViewportState?.viewportInstances?.length || fallbackProjection)
  const [internalMainSurface, setInternalMainSurface] = useState<MainSurface>('chat')
  const mainSurface = activeSurface ?? internalMainSurface
  const setMainSurface = useCallback((surface: MainSurface) => {
    if (activeSurface === undefined) setInternalMainSurface(surface)
    onActiveSurfaceChange?.(surface)
  }, [activeSurface, onActiveSurfaceChange])
  const [pipHidden, setPipHidden] = useState<boolean>(PIP_DEFAULT_HIDDEN)
  const [paneRef, paneSize] = useElementSize<HTMLDivElement>()
  const [pipPosition, setPipPosition] = useState<PipPosition>({ x: 0, y: 0 })
  const [pipSize, setPipSize] = useState<PipSize>({ ...PIP_DEFAULT_SIZE })
  const [dragOffset, setDragOffset] = useState(0)
  const [isHorizontalSwipe, setIsHorizontalSwipe] = useState(false)

  const pipPositionInitializedRef = useRef(false)
  const swipeRef = useRef<{
    pointerId: number | null
    startX: number
    startY: number
    target: HTMLDivElement | null
    isHorizontal: boolean
  }>({
    pointerId: null,
    startX: 0,
    startY: 0,
    target: null,
    isHorizontal: false,
  })
  const pipDragRef = useRef<{ pointerId: number | null; startX: number; startY: number; x: number; y: number; mode: 'move' | 'resize' | null }>({
    pointerId: null,
    startX: 0,
    startY: 0,
    x: 0,
    y: 0,
    mode: null,
  })

  const resolvedMainSurface: MainSurface = mainSurface
  const sliderIndex = resolvedMainSurface === 'chat' ? 0 : 1
  const sliderTransform = `translateX(calc(-${sliderIndex * 50}% + ${dragOffset}px))`
  const showViewportPip = !pipHidden && resolvedMainSurface === 'chat' && hasViewportSurface
  const shouldRenderViewportPane = resolvedMainSurface === 'viewport' || isHorizontalSwipe

  const paneWidth = paneSize.width
  const paneHeight = paneSize.height
  const paneDensity = resolveViewportDensity(paneWidth)
  const chatPrimarySurface = resolvedMainSurface === 'chat' && !isHorizontalSwipe
  const activeSwipeEdge = resolvedMainSurface === 'chat' ? 'right' : 'left'

  const setViewportSurface = useCallback(() => {
    setMainSurface('viewport')
  }, [])

  useEffect(() => {
    if (openViewportRequestToken <= 0) return
    setViewportSurface()
  }, [openViewportRequestToken, setViewportSurface])

  const handleActivateViewport = useCallback((instanceId: string) => {
    if (hasRemoteOpener) {
      requestMiniChatViewportActivation(instanceId)
      return
    }
    activateLocalViewport(instanceId)
  }, [activateLocalViewport, hasRemoteOpener])

  const handleCloseViewport = useCallback((instanceId: string) => {
    if (hasRemoteOpener) {
      return requestMiniChatViewportClose(instanceId)
    }
    return closeLocalViewport(instanceId)
  }, [closeLocalViewport, hasRemoteOpener])

  const handleCreateViewport = useCallback((
    viewportType: string,
    initialState?: Record<string, unknown>,
    title?: string | null,
    options?: ViewportCreateOptions,
  ) => {
    if (!isViewportType(viewportType)) {
      return null
    }
    if (hasRemoteOpener) {
      return requestMiniChatViewportCreate(viewportType, options) ? viewportType : null
    }
    return createLocalViewportInstance(viewportType, initialState, title, options)
  }, [createLocalViewportInstance, hasRemoteOpener])

  const setChatSurface = useCallback(() => {
    setMainSurface('chat')
  }, [])


  const resetWorkspaceSwipe = useCallback(() => {
    const { pointerId, target } = swipeRef.current
    if (pointerId !== null && target?.hasPointerCapture?.(pointerId)) {
      target.releasePointerCapture(pointerId)
    }
    swipeRef.current = {
      pointerId: null,
      startX: 0,
      startY: 0,
      target: null,
      isHorizontal: false,
    }
    setDragOffset(0)
    setIsHorizontalSwipe(false)
  }, [])

  useEffect(() => {
    const handleMobilePublicBackRequest = (event: Event) => {
      if (event.defaultPrevented) return
      if (resolvedMainSurface !== 'viewport') return
      resetWorkspaceSwipe()
      setChatSurface()
      event.preventDefault()
    }

    window.addEventListener(MOBILE_PUBLIC_BACK_REQUEST_EVENT, handleMobilePublicBackRequest)
    return () => {
      window.removeEventListener(MOBILE_PUBLIC_BACK_REQUEST_EVENT, handleMobilePublicBackRequest)
    }
  }, [resetWorkspaceSwipe, resolvedMainSurface, setChatSurface])

  const finishSwipe = useCallback((deltaX: number) => {
    if (resolvedMainSurface === 'chat' && deltaX <= -SWIPE_THRESHOLD_PX) {
      setViewportSurface()
    } else if (resolvedMainSurface === 'viewport' && deltaX >= SWIPE_THRESHOLD_PX) {
      setChatSurface()
    }

    resetWorkspaceSwipe()
  }, [resetWorkspaceSwipe, resolvedMainSurface, setChatSurface, setViewportSurface])

  const handleWorkspacePointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    if (target.closest('button,input,textarea,select,a')) return
    swipeRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      target: event.currentTarget,
      isHorizontal: false,
    }
    event.currentTarget.setPointerCapture?.(event.pointerId)
  }, [])

  const handleWorkspacePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (swipeRef.current.pointerId !== event.pointerId) return

    const deltaX = event.clientX - swipeRef.current.startX
    const deltaY = event.clientY - swipeRef.current.startY

    if (!swipeRef.current.isHorizontal) {
      if (Math.abs(deltaX) < SWIPE_DIRECTION_LOCK_PX && Math.abs(deltaY) < SWIPE_DIRECTION_LOCK_PX) return
      if (Math.abs(deltaX) <= Math.abs(deltaY) * 1.15) {
        resetWorkspaceSwipe()
        return
      }
      swipeRef.current.isHorizontal = true
      setIsHorizontalSwipe(true)
    }

    setDragOffset(deltaX)
  }, [resetWorkspaceSwipe])

  const handleWorkspacePointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (swipeRef.current.pointerId !== event.pointerId) return
    const deltaX = event.clientX - swipeRef.current.startX
    if (!swipeRef.current.isHorizontal) {
      resetWorkspaceSwipe()
      return
    }
    finishSwipe(deltaX)
  }, [finishSwipe, resetWorkspaceSwipe])

  const handleWorkspacePointerCancel = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (swipeRef.current.pointerId !== event.pointerId) return
    resetWorkspaceSwipe()
  }, [resetWorkspaceSwipe])

  const resetPipDrag = useCallback(() => {
    pipDragRef.current.pointerId = null
    pipDragRef.current.mode = null
  }, [])

  useEffect(() => {
    if (paneWidth <= 0 || paneHeight <= 0) return

    const maxWidth = Math.max(1, Math.min(PIP_MAX_SIZE.width, paneWidth - PIP_MARGIN * 2))
    const maxHeight = Math.max(1, Math.min(PIP_MAX_SIZE.height, paneHeight - PIP_MARGIN * 2))
    const minWidth = Math.min(PIP_MIN_SIZE.width, maxWidth)
    const minHeight = Math.min(PIP_MIN_SIZE.height, maxHeight)
    const nextSize = {
      width: clamp(pipSize.width, minWidth, maxWidth),
      height: clamp(pipSize.height, minHeight, maxHeight),
    }
    const maxX = Math.max(0, paneWidth - nextSize.width - PIP_MARGIN * 2)
    const maxY = Math.max(0, paneHeight - nextSize.height - PIP_MARGIN * 2)
    const shouldInitializePosition = !pipPositionInitializedRef.current
    pipPositionInitializedRef.current = true

    if (nextSize.width !== pipSize.width || nextSize.height !== pipSize.height) {
      setPipSize(nextSize)
    }
    setPipPosition((prev) => {
      const nextPosition = {
        x: shouldInitializePosition ? maxX : clamp(prev.x, 0, maxX),
        y: clamp(prev.y, 0, maxY),
      }
      return nextPosition.x === prev.x && nextPosition.y === prev.y
        ? prev
        : nextPosition
    })
  }, [paneHeight, paneWidth, pipSize.height, pipSize.width])

  const handlePipPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    if (target.closest('button')) return

    const isResizeHandle = Boolean(target.closest('[data-pip-resize-handle]'))
    const isMouse = event.pointerType === 'mouse'
    const hasDragHandle = Boolean(target.closest('[data-pip-drag-handle]'))

    if (isMouse && !isResizeHandle && !hasDragHandle) return

    pipDragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      x: isResizeHandle ? pipSize.width : pipPosition.x,
      y: isResizeHandle ? pipSize.height : pipPosition.y,
      mode: isResizeHandle ? 'resize' : 'move',
    }
    event.currentTarget.setPointerCapture(event.pointerId)
  }, [pipPosition.x, pipPosition.y, pipSize.height, pipSize.width])

  const handlePipPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (pipDragRef.current.pointerId !== event.pointerId) return
    const dx = event.clientX - pipDragRef.current.startX
    const dy = event.clientY - pipDragRef.current.startY

    if (pipDragRef.current.mode === 'resize') {
      const pane = paneRef.current
      const bounds = pane?.getBoundingClientRect()
      const maxWidth = bounds
        ? Math.max(1, Math.min(
          PIP_MAX_SIZE.width,
          bounds.width - pipPosition.x - PIP_MARGIN * 2,
        ))
        : PIP_MAX_SIZE.width
      const maxHeight = bounds
        ? Math.max(1, Math.min(
          PIP_MAX_SIZE.height,
          bounds.height - pipPosition.y - PIP_MARGIN * 2,
        ))
        : PIP_MAX_SIZE.height
      setPipSize({
        width: clamp(pipDragRef.current.x + dx, Math.min(PIP_MIN_SIZE.width, maxWidth), maxWidth),
        height: clamp(pipDragRef.current.y + dy, Math.min(PIP_MIN_SIZE.height, maxHeight), maxHeight),
      })
      return
    }

    const pane = paneRef.current
    if (!pane) {
      setPipPosition({ x: pipDragRef.current.x + dx, y: pipDragRef.current.y + dy })
      return
    }

    const bounds = pane.getBoundingClientRect()
    const maxX = Math.max(0, bounds.width - pipSize.width - PIP_MARGIN * 2)
    const maxY = Math.max(0, bounds.height - pipSize.height - PIP_MARGIN * 2)

    setPipPosition({
      x: clamp(pipDragRef.current.x + dx, 0, maxX),
      y: clamp(pipDragRef.current.y + dy, 0, maxY),
    })
  }, [paneRef, pipPosition.x, pipPosition.y, pipSize.height, pipSize.width])

  const handlePipPointerUp = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (pipDragRef.current.pointerId !== event.pointerId) return
    resetPipDrag()
    if (event.currentTarget.hasPointerCapture?.(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
  }, [resetPipDrag])

  const pipCard = useMemo(() => {
    if (!showViewportPip || !fallbackProjection) return null
    return (
      <ProjectionPreviewCard
        projection={fallbackProjection}
        onOpen={setViewportSurface}
        onClose={() => setPipHidden(true)}
      />
    )
  }, [fallbackProjection, setViewportSurface, showViewportPip])

  return (
    <div
      data-mini-density={paneDensity}
      className={[
        'absolute inset-0 flex flex-col',
        chatPrimarySurface
          ? (paneDensity === 'tight' ? 'px-0' : paneDensity === 'compact' ? 'px-0.5' : 'px-1')
          : (paneDensity === 'tight' ? 'px-0.5' : paneDensity === 'compact' ? 'px-1' : 'px-1.5'),
      ].join(' ')}
    >
      <div
        ref={paneRef}
        data-testid="mini-viewport-mobile-pane-host"
        className="relative flex-1 min-h-0 overflow-hidden"
      >
        <div
          data-testid="mini-viewport-surface-slider"
          data-main-surface={resolvedMainSurface}
          className="flex h-full w-[200%]"
          style={{
            transform: sliderTransform,
            transition: isHorizontalSwipe ? 'none' : 'transform 260ms cubic-bezier(0.22, 1, 0.36, 1)',
          }}
        >
          <div className={chatPrimarySurface ? 'h-full w-1/2 shrink-0 pr-0' : 'h-full w-1/2 shrink-0 pr-0.5'}>
            <div className={[
              'relative flex h-full min-h-0 overflow-hidden',
              chatPrimarySurface
                ? 'rounded-[16px] bg-transparent'
                : `${getMiniViewportCardClass('compact')}`,
            ].join(' ')}>
              {chatContent}
            </div>
          </div>

          <div className="h-full w-1/2 shrink-0 pl-0.5">
            {shouldRenderViewportPane ? (
              <MirroredViewportPane
                viewportState={effectiveViewportState}
                projection={fallbackProjection}
                renderLiveViewport={!hasRemoteOpener}
                onActivateViewport={handleActivateViewport}
                onCloseViewport={handleCloseViewport}
                onCreateViewport={handleCreateViewport}
                density={paneDensity}
                onOwnerDone={onOwnerDone}
              />
            ) : (
              <div className={`${getMiniViewportCardClass('compact')} h-full w-full`} />
            )}
          </div>
        </div>

        {!hideSurfaceEdgeControls && pipHidden && resolvedMainSurface === 'chat' && hasViewportSurface ? (
          <button
            type="button"
            data-testid="mini-viewport-mobile-pip-toggle"
            onClick={() => setPipHidden(false)}
            className="pointer-events-auto absolute right-14 top-3 z-[7] inline-flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/60 bg-[var(--color-base)]/82 text-ide-muted opacity-75 transition-[opacity,background-color,color] hover:bg-[var(--color-mantle)] hover:text-ide-text hover:opacity-100"
            aria-label={t('chatMini.viewport.showPip')}
            title={t('chatMini.viewport.showPip')}
          >
            <PictureInPicture2 size={16} aria-hidden="true" />
          </button>
        ) : null}

        {!hideSurfaceEdgeControls && !pipCard && hasViewportSurface && resolvedMainSurface === 'chat' ? (
          <div className="absolute left-3 top-3 z-[7]">
            <button
              type="button"
              data-testid="mini-viewport-direct-surface-switch"
              onClick={setViewportSurface}
              className={MINI_VIEWPORT_ICON_BUTTON_MEDIUM_CLASS}
              aria-label={t('chatMini.viewport.openViewport')}
              title={t('chatMini.viewport.openViewport')}
            >
              <PanelsTopLeft size={16} className="shrink-0 text-ide-accent" aria-hidden="true" />
            </button>
          </div>
        ) : null}

        {pipCard ? (
          <div
            data-testid="mini-viewport-mobile-pip-shell"
            className="absolute left-4 top-4 z-[8] touch-none"
            style={{
              width: `${pipSize.width}px`,
              height: `${pipSize.height}px`,
              transform: `translate(${pipPosition.x}px, ${pipPosition.y}px)`,
            }}
            onPointerDown={handlePipPointerDown}
            onPointerMove={handlePipPointerMove}
            onPointerUp={handlePipPointerUp}
            onPointerCancel={handlePipPointerUp}
            onLostPointerCapture={resetPipDrag}
          >
            {pipCard}
            <div
              data-pip-resize-handle
              data-pip-drag-handle
              className="absolute bottom-1.5 right-1.5 z-[9] h-4 w-4 cursor-nwse-resize rounded-sm border border-ide-border/70 bg-[var(--color-base)]/85"
            />
          </div>
        ) : null}

        {!hideSurfaceEdgeControls ? (
          <div
            className={[
              'pointer-events-none absolute z-[6] -translate-y-1/2',
              activeSwipeEdge === 'right'
                ? 'right-0 top-[31%]'
                : 'left-0 top-1/2',
            ].join(' ')}
            style={{
              width: SWIPE_EDGE_GESTURE_ZONE_PX + SURFACE_SWITCH_TARGET_WIDTH_PX,
              height: SWIPE_EDGE_ZONE_HEIGHT_PX,
            }}
          >
          <div
            data-testid="mini-viewport-edge-gesture-zone"
            aria-hidden="true"
            className={[
              'pointer-events-auto absolute inset-y-0 touch-pan-y',
              activeSwipeEdge === 'right' ? 'right-0' : 'left-0',
            ].join(' ')}
            style={{ width: SWIPE_EDGE_GESTURE_ZONE_PX }}
            onPointerDown={handleWorkspacePointerDown}
            onPointerMove={handleWorkspacePointerMove}
            onPointerUp={handleWorkspacePointerUp}
            onPointerCancel={handleWorkspacePointerCancel}
          />
          {resolvedMainSurface === 'viewport' || !hasViewportSurface ? (
            <button
              type="button"
              data-testid="mini-viewport-surface-switch"
              onClick={resolvedMainSurface === 'chat' ? setViewportSurface : setChatSurface}
              className={[
                'pointer-events-auto absolute top-1/2 inline-flex h-16 w-11 -translate-y-1/2 items-center opacity-60 transition-opacity hover:opacity-100 focus-visible:opacity-100',
                activeSwipeEdge === 'right' ? 'justify-end' : 'justify-start',
              ].join(' ')}
              style={activeSwipeEdge === 'right'
                ? { right: SWIPE_EDGE_GESTURE_ZONE_PX }
                : { left: SWIPE_EDGE_GESTURE_ZONE_PX }}
              aria-label={resolvedMainSurface === 'chat' ? t('chatMini.viewport.openViewport') : t('chatMini.viewport.openChat')}
            >
              <span className={[
                MINI_VIEWPORT_EDGE_HANDLE_CLASS,
                activeSwipeEdge === 'right' ? 'translate-x-1' : '-translate-x-1',
              ].join(' ')}>
                {resolvedMainSurface === 'chat' ? <ChevronLeft size={14} /> : <ChevronRight size={14} />}
              </span>
            </button>
          ) : null}
          </div>
        ) : null}
      </div>
    </div>
  )
}

export default memo(MiniViewportMobileWorkspace)
