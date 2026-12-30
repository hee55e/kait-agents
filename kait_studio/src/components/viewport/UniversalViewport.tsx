import {
  useState,
  useCallback,
  useMemo,
  useEffect,
  useRef,
  type CSSProperties,
  type DragEvent,
  type FocusEvent as ReactFocusEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import { createPortal } from 'react-dom'
import { shallow } from 'zustand/shallow'
import { X } from 'lucide-react'
import useStore from '../../stores/useStore'
import ViewportTabBar from './ViewportTabBar'
import ProjectDropModal from './ProjectDropModal'
import FileDropModal from './FileDropModal'
import { analyzeDataTransfer, type DetectedProject } from '../../utils/projectDetector'
import type { ProjectOpenOptions } from './ProjectDropModal'
import {
  resolveDropOpenTarget,
  type DroppedFileDescriptor,
  type FileDropTarget,
} from './dropOpenResolver'
import { buildCanvasViewportScopeKey, resolveCanvasViewportScopeKey } from './canvasBinding'
import { buildViewportAuthorityState } from './viewportAuthorityProfile'
import { useOwnerScopedStateEvents } from '../../hooks/useOwnerScopedStateEvents'

import ViewportInstanceComponent from './ViewportInstance'
import { DropZoneOverlay } from './DropZoneOverlay'
import { ViewportContextMenu } from './ViewportContextMenu'
import { useViewportLocalBinding } from './ViewportLocalProvider'
import { shouldBypassViewportRootDrop } from './dropOwners'

import { VIEWPORT_SHELL_ROLE_ORDER } from './viewportShellRoles'
import {
  areViewportImmersiveTargetsEqual,
  type ViewportImmersiveTarget,
  type ViewportPresentation,
} from './viewportPresentation'

const TEXT_FALLBACK_EXTENSIONS = new Set([
  'txt', 'log', 'md', 'markdown', 'json', 'yaml', 'yml', 'toml',
  'xml', 'csv', 'tsv', 'html', 'htm', 'css', 'js', 'ts', 'jsx', 'tsx',
  'py', 'java', 'c', 'cpp', 'h', 'hpp', 'go', 'rs', 'sh', 'sql',
])

const SCOPED_ACTIVE_INSTANCE_CACHE = new Map<string, string>()
const IMMERSIVE_VIEWPORT_PRESENTATION: ViewportPresentation = { immersive: true }
const STANDARD_VIEWPORT_PRESENTATION: ViewportPresentation = { immersive: false }

const IMMERSIVE_HUD_REVEAL_ZONE_PX = 18
const IMMERSIVE_HUD_DISMISS_DELAY_MS = 480
const IMMERSIVE_HUD_INTRO_DURATION_MS = 1400


type ImmersiveHudBounds = {
  left: number
  top: number
  width: number
}

const normalizeHudMetric = (value: number): number => Math.round(value * 100) / 100

const areImmersiveHudBoundsEqual = (
  left: ImmersiveHudBounds | null,
  right: ImmersiveHudBounds | null
): boolean => (
  left === right
  || Boolean(
    left
    && right
    && left.left === right.left
    && left.top === right.top
    && left.width === right.width
  )
)

function getFileExtension(fileName: string): string | null {
  const dotIndex = fileName.lastIndexOf('.')
  if (dotIndex < 0) return null
  return fileName.slice(dotIndex + 1).toLowerCase() || null
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function hasViewportFilePayload(dataTransfer: DataTransfer | null | undefined): boolean {
  if (!dataTransfer) return false
  if ((dataTransfer.files?.length || 0) > 0) return true
  if (Array.from(dataTransfer.items || []).some((item) => item.kind === 'file')) return true
  return Array.from(dataTransfer.types || []).includes('Files')
}

function toDroppedFileDescriptors(dataTransfer: DataTransfer): DroppedFileDescriptor[] {
  return Array.from(dataTransfer.files || []).map((file) => {
    const withPath = file as File & { path?: string }
    const rawPath = typeof withPath.path === 'string' ? withPath.path.trim() : ''
    return {
      file,
      name: file.name,
      mimeType: file.type || null,
      size: file.size,
      path: rawPath || undefined,
    }
  })
}

async function buildFallbackPreviewState(fileTarget: FileDropTarget): Promise<Record<string, unknown>> {
  const extension = getFileExtension(fileTarget.file.name)
  const canReadAsText = Boolean(extension && TEXT_FALLBACK_EXTENSIONS.has(extension))
  const fallbackPath = fileTarget.file.path || fileTarget.file.name
  const fallbackState: Record<string, unknown> = {
    filePath: fallbackPath,
    file_path: fallbackPath,
    mime_type: fileTarget.file.mimeType || undefined,
    file_size: fileTarget.file.size,
  }

  if (canReadAsText) {
    try {
      const content = await fileTarget.file.file.text()
      if (extension === 'md' || extension === 'markdown') {
        fallbackState.media_type = 'markdown'
        fallbackState.markdown_content = content.slice(0, 250_000)
      } else {
        fallbackState.media_type = 'text'
        fallbackState.text_content = content.slice(0, 250_000)
      }
      return fallbackState
    } catch (error) {
      console.warn('[UniversalViewport] Failed to read dropped file as text:', error)
    }
  }

  fallbackState.media_type = fileTarget.previewMediaType === 'unknown' ? 'unknown' : fileTarget.previewMediaType
  fallbackState.url = fileTarget.file.path || URL.createObjectURL(fileTarget.file.file)
  return fallbackState
}

/**
 * UniversalViewport Component
 */
export interface UniversalViewportProps {
  canvasNodeId?: string
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string

  hideFullscreenButton?: boolean
}

function UniversalViewport({
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
  canvasTargetAiName,

  hideFullscreenButton = false,
}: UniversalViewportProps = {}) {
  const localBinding = useViewportLocalBinding()
  const effectiveCanvasNodeId = canvasNodeId || localBinding.canvasNodeId
  const effectiveCanvasBindMode = canvasBindMode ?? localBinding.bindMode
  const effectiveCanvasTargetAiId = canvasTargetAiId || localBinding.aiId
  const effectiveCanvasTargetAiName = canvasTargetAiName || localBinding.aiName
  const isCanvasScoped = Boolean(localBinding.isCanvasScoped || effectiveCanvasNodeId)

  const pinnedOwnerId = effectiveCanvasBindMode === 'pinned'
    ? normalizeText(effectiveCanvasTargetAiId)
    : ''
  useOwnerScopedStateEvents({
    ownerId: pinnedOwnerId,
    enabled: Boolean(isCanvasScoped && pinnedOwnerId),
    trackConnected: false,
  })
  const effectiveCanvasScopeKey = useMemo(
    () => buildCanvasViewportScopeKey({
      canvasNodeId: effectiveCanvasNodeId,
      canvasBindMode: effectiveCanvasBindMode,
      canvasTargetAiId: effectiveCanvasTargetAiId,
    }),
    [effectiveCanvasBindMode, effectiveCanvasNodeId, effectiveCanvasTargetAiId]
  )
  const scopedCacheKey = useMemo(
    () => (effectiveCanvasScopeKey || normalizeText(effectiveCanvasNodeId)),
    [effectiveCanvasNodeId, effectiveCanvasScopeKey]
  )

  const {
    viewportInstances,
    activeViewportId,
    activateViewport,
    createViewportInstance,
    closeViewport,
    toggleViewportPin,
    renameViewport,
    updateViewportState,
    toggleViewportPanel,
    viewportImmersiveTarget,
    toggleViewportImmersive,
    exitViewportImmersive,
  } = useStore(
    (state) => ({
      viewportInstances: state.viewportInstances,
      activeViewportId: state.activeViewportId,
      activateViewport: state.activateViewport,
      createViewportInstance: state.createViewportInstance,
      closeViewport: state.closeViewport,
      toggleViewportPin: state.toggleViewportPin,
      renameViewport: state.renameViewport,
      updateViewportState: state.updateViewportState,
      toggleViewportPanel: state.toggleViewportPanel,
      viewportImmersiveTarget: state.viewportImmersiveTarget,
      toggleViewportImmersive: state.toggleViewportImmersive,
      exitViewportImmersive: state.exitViewportImmersive,
    }),
    shallow
  )

  const [isDragging, setIsDragging] = useState(false)
  const [dropModalOpen, setDropModalOpen] = useState(false)
  const [detectedProject, setDetectedProject] = useState<DetectedProject | null>(null)
  const [fileDropModalOpen, setFileDropModalOpen] = useState(false)
  const [fileDropTarget, setFileDropTarget] = useState<FileDropTarget | null>(null)
  const [scopedActiveInstanceId, setScopedActiveInstanceId] = useState<string | null>(null)
  const [viewportChromeSize, setViewportChromeSize] = useState({ width: 0, height: 0 })

  const [isImmersiveHudOpen, setIsImmersiveHudOpen] = useState(false)
  const [immersiveHudBounds, setImmersiveHudBounds] = useState<ImmersiveHudBounds | null>(null)

  const dragCounterRef = useRef(0)
  const rootRef = useRef<HTMLDivElement>(null)

  const immersiveHudHideTimerRef = useRef<number | null>(null)
  const globalInstances = useMemo(
    () => viewportInstances.filter((instance) => {
      const state = (instance.state || {}) as Record<string, unknown>
      return !normalizeText(state.canvas_node_id)
    }),
    [viewportInstances]
  )
  const effectiveGlobalActiveId = useMemo(() => {
    if (globalInstances.length === 0) return null
    const activeInGlobal = globalInstances.some((instance) => instance.id === activeViewportId)
    return activeInGlobal ? activeViewportId : globalInstances[0].id
  }, [activeViewportId, globalInstances])

  const buildCanvasScopedState = useCallback((base: Record<string, unknown> = {}): Record<string, unknown> => {
    if (!isCanvasScoped || !effectiveCanvasNodeId) return base
    const next: Record<string, unknown> = {
      ...base,
      ...buildViewportAuthorityState({
        spatialMode: 'canvas',
        canvasNodeId: effectiveCanvasNodeId,
        canvasBindMode: effectiveCanvasBindMode,
        canvasTargetAiId: normalizeText(effectiveCanvasTargetAiId),
        currentAiId: normalizeText(effectiveCanvasTargetAiId),
        ownerProfileId: normalizeText(base.owner_profile_id),
        boundAiId: normalizeText(base.bound_ai_id),
      }),
      canvas_node_id: effectiveCanvasNodeId,
      bind_mode: effectiveCanvasBindMode,
      canvas_scope_key: effectiveCanvasScopeKey || null,
    }
    const targetAiId = normalizeText(effectiveCanvasTargetAiId)
    if (effectiveCanvasBindMode === 'pinned' && targetAiId) {
      next.bound_ai_id = targetAiId
      if (normalizeText(effectiveCanvasTargetAiName)) {
        next.bound_ai_name = normalizeText(effectiveCanvasTargetAiName)
      }
    } else {
      next.bound_ai_id = null
      next.bound_ai_name = null
    }
    return next
  }, [
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasScopeKey,
    effectiveCanvasTargetAiId,
    effectiveCanvasTargetAiName,
    isCanvasScoped,
  ])

  const scopedInstances = useMemo(() => {
    if (!isCanvasScoped || !effectiveCanvasNodeId) return []
    return viewportInstances.filter((instance) => {
      const state = (instance.state || {}) as Record<string, unknown>
      const instanceCanvasNodeId = normalizeText(state.canvas_node_id)
      if (instanceCanvasNodeId !== effectiveCanvasNodeId) return false
      const instanceScopeKey = resolveCanvasViewportScopeKey(state)
      if (instanceScopeKey && effectiveCanvasScopeKey) {
        return instanceScopeKey === effectiveCanvasScopeKey
      }
      const instanceBindMode = normalizeText(state.bind_mode) || 'global'
      const instanceBoundAiId = normalizeText(state.bound_ai_id)
      const expectedBoundAiId = effectiveCanvasBindMode === 'pinned'
        ? normalizeText(effectiveCanvasTargetAiId)
        : ''
      return instanceBindMode === effectiveCanvasBindMode && instanceBoundAiId === expectedBoundAiId
    })
  }, [
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasScopeKey,
    effectiveCanvasTargetAiId,
    isCanvasScoped,
    viewportInstances,
  ])

  useEffect(() => {
    if (!isCanvasScoped) return
    if (!scopedCacheKey) {
      setScopedActiveInstanceId(null)
      return
    }
    const cachedId = SCOPED_ACTIVE_INSTANCE_CACHE.get(scopedCacheKey) || null
    setScopedActiveInstanceId(cachedId)
  }, [isCanvasScoped, scopedCacheKey])

  useEffect(() => {
    if (!isCanvasScoped || scopedInstances.length === 0) return
    const storeActiveScopedId = activeViewportId && scopedInstances.some((instance) => instance.id === activeViewportId)
      ? activeViewportId
      : null
    if (storeActiveScopedId && scopedActiveInstanceId !== storeActiveScopedId) {
      setScopedActiveInstanceId(storeActiveScopedId)
      return
    }
    const activeExists = scopedActiveInstanceId
      ? scopedInstances.some((instance) => instance.id === scopedActiveInstanceId)
      : false
    if (!activeExists) {
      setScopedActiveInstanceId(scopedInstances[0].id)
    }
  }, [activeViewportId, isCanvasScoped, scopedActiveInstanceId, scopedInstances])

  useEffect(() => {
    if (!isCanvasScoped || !scopedCacheKey) return
    if (!scopedActiveInstanceId) return
    SCOPED_ACTIVE_INSTANCE_CACHE.set(scopedCacheKey, scopedActiveInstanceId)
  }, [isCanvasScoped, scopedActiveInstanceId, scopedCacheKey])

  // instanceList memoization ensures we don't re-calculate map unless instances change
  const instanceList = useMemo(() => {
    if (isCanvasScoped && effectiveCanvasNodeId) {
      const activeId = scopedActiveInstanceId || scopedInstances[0]?.id || ''
      return scopedInstances.map((instance) => ({
        instance,
        isActive: instance.id === activeId,
      }))
    }
    return globalInstances.map((instance) => ({
      instance,
      isActive: instance.id === effectiveGlobalActiveId,
    }))
  }, [
    effectiveCanvasNodeId,
    effectiveGlobalActiveId,
    globalInstances,
    isCanvasScoped,
    scopedActiveInstanceId,
    scopedInstances,
  ])

  useEffect(() => {
    const root = rootRef.current
    if (!root || typeof ResizeObserver === 'undefined') return

    const scheduleFrame = typeof requestAnimationFrame === 'function'
      ? requestAnimationFrame
      : (callback: FrameRequestCallback) => window.setTimeout(() => callback(performance.now()), 0)
    const cancelFrame = typeof cancelAnimationFrame === 'function'
      ? cancelAnimationFrame
      : window.clearTimeout
    let rafId: number | null = null
    const observer = new ResizeObserver(([entry]) => {
      if (!entry) return
      if (rafId !== null) cancelFrame(rafId)
      rafId = scheduleFrame(() => {
        rafId = null
        const nextWidth = Math.round(entry.contentRect.width)
        const nextHeight = Math.round(entry.contentRect.height)
        setViewportChromeSize((previous) => (
          previous.width === nextWidth && previous.height === nextHeight
            ? previous
            : { width: nextWidth, height: nextHeight }
        ))
      })
    })

    observer.observe(root)
    return () => {
      observer.disconnect()
      if (rafId !== null) cancelFrame(rafId)
    }
  }, [])

  const activeViewportChromeDensity = useMemo(() => {
    const activeInstance = instanceList.find(({ isActive }) => isActive)?.instance
    const baseDensity = activeInstance?.type === 'corpus' ? 'compact' as const : 'full' as const
    if (!isCanvasScoped) return baseDensity

    const { width, height } = viewportChromeSize
    if ((width > 0 && width < 560) || (height > 0 && height < 360)) return 'tight' as const
    if ((width > 0 && width < 760) || (height > 0 && height < 460)) return 'compact' as const
    return baseDensity
  }, [instanceList, isCanvasScoped, viewportChromeSize])

  const activeViewportInstance = useMemo(
    () => instanceList.find(({ isActive }) => isActive)?.instance || null,
    [instanceList]
  )
  const activeViewportType = activeViewportInstance?.type || null
  const activeImmersiveTarget = useMemo<ViewportImmersiveTarget | null>(() => {
    if (!activeViewportInstance) return null
    if (isCanvasScoped) {
      if (!effectiveCanvasNodeId) return null
      return {
        host: 'canvas',
        canvasNodeId: effectiveCanvasNodeId,
        viewportInstanceId: activeViewportInstance.id,
      }
    }
    return {
      host: 'global',
      viewportInstanceId: activeViewportInstance.id,
    }
  }, [activeViewportInstance, effectiveCanvasNodeId, isCanvasScoped])
  const isImmersive = Boolean(
    viewportImmersiveTarget
    && activeImmersiveTarget
    && areViewportImmersiveTargetsEqual(viewportImmersiveTarget, activeImmersiveTarget)
  )

  const handleToggleImmersive = useCallback(() => {
    if (!activeImmersiveTarget) return
    toggleViewportImmersive(activeImmersiveTarget)
  }, [activeImmersiveTarget, toggleViewportImmersive])

  useEffect(() => {
    if (!viewportImmersiveTarget) return
    const ownsTarget = viewportImmersiveTarget.host === 'global'
      ? !isCanvasScoped
      : isCanvasScoped && viewportImmersiveTarget.canvasNodeId === effectiveCanvasNodeId
    if (!ownsTarget) return
    if (areViewportImmersiveTargetsEqual(viewportImmersiveTarget, activeImmersiveTarget)) return
    exitViewportImmersive()
  }, [
    activeImmersiveTarget,
    effectiveCanvasNodeId,
    exitViewportImmersive,
    isCanvasScoped,
    viewportImmersiveTarget,
  ])

  useEffect(() => {
    if (!isImmersive) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopImmediatePropagation()
      exitViewportImmersive()
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => {
      window.removeEventListener('keydown', onKeyDown, true)
    }
  }, [exitViewportImmersive, isImmersive])


  useEffect(() => {
    if (!isImmersive) {
      setImmersiveHudBounds(null)
      return
    }

    const scheduleFrame = typeof requestAnimationFrame === 'function'
      ? requestAnimationFrame
      : (callback: FrameRequestCallback) => window.setTimeout(() => callback(performance.now()), 16)
    const cancelFrame = typeof cancelAnimationFrame === 'function'
      ? cancelAnimationFrame
      : window.clearTimeout
    let frameId: number | null = null
    let disposed = false

    const measureViewportBounds = () => {
      if (disposed) return
      const root = rootRef.current
      if (root) {
        const rect = root.getBoundingClientRect()
        const nextBounds = {
          left: normalizeHudMetric(rect.left),
          top: normalizeHudMetric(rect.top),
          width: normalizeHudMetric(rect.width),
        }
        setImmersiveHudBounds((previous) => (
          areImmersiveHudBoundsEqual(previous, nextBounds) ? previous : nextBounds
        ))
      }
      frameId = scheduleFrame(measureViewportBounds)
    }

    measureViewportBounds()
    return () => {
      disposed = true
      if (frameId !== null) cancelFrame(frameId)
    }
  }, [isImmersive])

  const clearImmersiveHudHideTimer = useCallback(() => {
    if (immersiveHudHideTimerRef.current === null) return
    window.clearTimeout(immersiveHudHideTimerRef.current)
    immersiveHudHideTimerRef.current = null
  }, [])

  const revealImmersiveHud = useCallback(() => {
    clearImmersiveHudHideTimer()
    setIsImmersiveHudOpen(true)
  }, [clearImmersiveHudHideTimer])

  const scheduleImmersiveHudHide = useCallback((delay = IMMERSIVE_HUD_DISMISS_DELAY_MS) => {
    clearImmersiveHudHideTimer()
    immersiveHudHideTimerRef.current = window.setTimeout(() => {
      immersiveHudHideTimerRef.current = null
      const activeElement = document.activeElement
      if (activeElement instanceof Element && activeElement.closest('.viewport-immersive-hud')) return
      setIsImmersiveHudOpen(false)
    }, delay)
  }, [clearImmersiveHudHideTimer])

  useEffect(() => {
    clearImmersiveHudHideTimer()
    if (!isImmersive) {
      setIsImmersiveHudOpen(false)
      return
    }
    setIsImmersiveHudOpen(true)
    immersiveHudHideTimerRef.current = window.setTimeout(() => {
      immersiveHudHideTimerRef.current = null
      setIsImmersiveHudOpen(false)
    }, IMMERSIVE_HUD_INTRO_DURATION_MS)
    return clearImmersiveHudHideTimer
  }, [clearImmersiveHudHideTimer, isImmersive])

  const handleImmersivePointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!isImmersive || event.pointerType === 'touch') return
    const offsetY = event.clientY - event.currentTarget.getBoundingClientRect().top
    const target = event.target
    const isOverHud = target instanceof Element && Boolean(target.closest('.viewport-immersive-hud'))
    if (offsetY <= IMMERSIVE_HUD_REVEAL_ZONE_PX || isOverHud) {
      revealImmersiveHud()
      return
    }
    if (offsetY > 64) scheduleImmersiveHudHide()
  }, [isImmersive, revealImmersiveHud, scheduleImmersiveHudHide])

  const handleImmersiveHudBlur = useCallback((event: ReactFocusEvent<HTMLDivElement>) => {
    if (event.currentTarget.contains(event.relatedTarget as Node | null)) return
    scheduleImmersiveHudHide()
  }, [scheduleImmersiveHudHide])

  const handleImmersiveHudPointerEnter = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.pointerType === 'touch') return
    revealImmersiveHud()
  }, [revealImmersiveHud])

  const handleImmersiveHudGripClick = useCallback(() => {
    if (isImmersiveHudOpen) {
      clearImmersiveHudHideTimer()
      setIsImmersiveHudOpen(false)
      return
    }
    revealImmersiveHud()
  }, [clearImmersiveHudHideTimer, isImmersiveHudOpen, revealImmersiveHud])


  const handleImmersiveExitPointerDown = useCallback((event: ReactPointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return
    event.preventDefault()
    event.stopPropagation()
    exitViewportImmersive()
  }, [exitViewportImmersive])

  const handleImmersiveExitClick = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    if (event.detail !== 0) return
    exitViewportImmersive()
  }, [exitViewportImmersive])

  const activateScopedViewport = useCallback((instanceId: string | null) => {
    setScopedActiveInstanceId(instanceId)
    if (instanceId) {
      activateViewport(instanceId)
    }
  }, [activateViewport])

  const handleScopedCreateViewport = useCallback((type: string): string | null => {
    const instanceId = createViewportInstance(
      type as any,
      buildCanvasScopedState({}),
      null,
      { activate: false }
    )
    if (instanceId) {
      activateScopedViewport(instanceId)
    }
    return instanceId
  }, [activateScopedViewport, buildCanvasScopedState, createViewportInstance])

  const handleDragEnter = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (shouldBypassViewportRootDrop(e.target, activeViewportType)) return
    if (!hasViewportFilePayload(e.dataTransfer)) return
    e.preventDefault()
    e.stopPropagation()
    dragCounterRef.current += 1
    setIsDragging(true)
  }, [activeViewportType])

  const handleDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (shouldBypassViewportRootDrop(e.target, activeViewportType)) return
    if (dragCounterRef.current <= 0) {
      dragCounterRef.current = 0
      setIsDragging(false)
      return
    }
    e.preventDefault()
    e.stopPropagation()
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) {
      setIsDragging(false)
    }
  }, [activeViewportType])

  const handleDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (shouldBypassViewportRootDrop(e.target, activeViewportType)) return
    if (!hasViewportFilePayload(e.dataTransfer)) return
    e.preventDefault()
    e.stopPropagation()
    e.dataTransfer.dropEffect = 'copy'
  }, [activeViewportType])

  const handleDrop = useCallback(async (e: DragEvent<HTMLDivElement>) => {
    if (shouldBypassViewportRootDrop(e.target, activeViewportType)) return
    if (!hasViewportFilePayload(e.dataTransfer)) return
    e.preventDefault()
    e.stopPropagation()
    dragCounterRef.current = 0
    setIsDragging(false)
    try {
      const droppedFiles = toDroppedFileDescriptors(e.dataTransfer)
      const analysis = await analyzeDataTransfer(e.dataTransfer)
      const target = resolveDropOpenTarget(analysis, droppedFiles)

      if (!target) return

      if (target.kind === 'project') {
        setDetectedProject(target.project)
        setDropModalOpen(true)
        setFileDropTarget(null)
        setFileDropModalOpen(false)
        return
      }

      setDropModalOpen(false)
      setDetectedProject(null)
      setFileDropTarget(target)
      setFileDropModalOpen(true)
    } catch (err) {
      console.error('[UniversalViewport] Drop analysis failed:', err)
    }
  }, [activeViewportType])

  const handleProjectConfirm = useCallback((options: ProjectOpenOptions) => {
    const { mode, project, settings } = options
    const instanceId = createViewportInstance('app', {
      ...buildCanvasScopedState({
        project,
        mode,
        settings,
        viewport_id: `app_${Date.now()}`,
      }),
    }, project.name, { activate: !isCanvasScoped })
    if (instanceId && isCanvasScoped) {
      activateScopedViewport(instanceId)
    }
    console.log('[UniversalViewport] Created project viewport:', instanceId)
    setDropModalOpen(false)
    setDetectedProject(null)
  }, [buildCanvasScopedState, createViewportInstance, isCanvasScoped])

  const handleModalClose = useCallback(() => {
    setDropModalOpen(false)
    setDetectedProject(null)
  }, [])

  const handleFileModalClose = useCallback(() => {
    setFileDropModalOpen(false)
    setFileDropTarget(null)
  }, [])

  const handleFileConfirm = useCallback(async (target: FileDropTarget) => {
    const displayName = target.file.name || 'Dropped File'

    if (target.kind === 'file' && target.file.path) {
      const instanceId = createViewportInstance(
        'file',
        buildCanvasScopedState({ filePath: target.file.path }),
        displayName,
        { activate: !isCanvasScoped }
      )
      if (instanceId && isCanvasScoped) {
        activateScopedViewport(instanceId)
      }
      setFileDropModalOpen(false)
      setFileDropTarget(null)
      return
    }

    if (target.kind === 'preview') {
      const previewState: Record<string, unknown> = {
        filePath: target.file.path || target.file.name,
        file_path: target.file.path || target.file.name,
        mime_type: target.file.mimeType || undefined,
        file_size: target.file.size,
        media_type: target.previewMediaType,
        url: target.file.path || URL.createObjectURL(target.file.file),
      }
      const instanceId = createViewportInstance(
        'preview',
        buildCanvasScopedState(previewState),
        displayName,
        { activate: !isCanvasScoped }
      )
      if (instanceId && isCanvasScoped) {
        activateScopedViewport(instanceId)
      }
      setFileDropModalOpen(false)
      setFileDropTarget(null)
      return
    }

    const fallbackState = await buildFallbackPreviewState(target)
    const instanceId = createViewportInstance(
      'preview',
      buildCanvasScopedState(fallbackState),
      displayName,
      { activate: !isCanvasScoped }
    )
    if (instanceId && isCanvasScoped) {
      activateScopedViewport(instanceId)
    }
    setFileDropModalOpen(false)
    setFileDropTarget(null)
  }, [buildCanvasScopedState, createViewportInstance, isCanvasScoped])

  // ===========================================================================
  // Context Menu Logic
  // ===========================================================================

  const [contextMenu, setContextMenu] = useState<{ x: number; y: number; data?: any } | null>(null)

  const handleGlobalContextMenu = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    setContextMenu({ x: e.clientX, y: e.clientY })
  }, [])

  /* Webview context menu handled by Electron Main Process */

  const createInstanceHandler = useCallback((type: string) => {
    const instanceId = createViewportInstance(
      type as any,
      buildCanvasScopedState({}),
      null,
      { activate: !isCanvasScoped }
    )
    if (instanceId && isCanvasScoped) {
      activateScopedViewport(instanceId)
    }
  }, [activateScopedViewport, buildCanvasScopedState, createViewportInstance, isCanvasScoped])

  const immersiveHudStyle = useMemo<CSSProperties | undefined>(() => (
    immersiveHudBounds
      ? {
          left: `${immersiveHudBounds.left}px`,
          top: `${immersiveHudBounds.top}px`,
          width: `${immersiveHudBounds.width}px`,
        }
      : undefined
  ), [immersiveHudBounds])

  const immersiveHud = isImmersive && immersiveHudStyle && typeof document !== 'undefined'
    ? createPortal(
        <div
          className="viewport-immersive-hud"
          style={immersiveHudStyle}
          data-open={isImmersiveHudOpen ? 'true' : 'false'}
          role="group"
          aria-label="Focus mode controls"
          onPointerEnter={handleImmersiveHudPointerEnter}
          onPointerLeave={() => scheduleImmersiveHudHide()}
          onPointerDown={(event) => event.stopPropagation()}
          onClick={(event) => event.stopPropagation()}
          onFocusCapture={revealImmersiveHud}
          onBlurCapture={handleImmersiveHudBlur}
        >
          <div
            className="viewport-immersive-hud__panel"
            aria-hidden={isImmersiveHudOpen ? undefined : 'true'}
          >
            <span className="viewport-immersive-hud__status" aria-hidden="true" />
            <span className="viewport-immersive-hud__label">Focus mode</span>
            <span className="viewport-immersive-hud__divider" aria-hidden="true" />
            <button
              type="button"
              className="viewport-immersive-exit"
              onPointerDown={handleImmersiveExitPointerDown}
              onClick={handleImmersiveExitClick}
              aria-label="Exit focus mode"
              title="Exit focus mode (Esc)"
              tabIndex={isImmersiveHudOpen ? 0 : -1}
            >
              <X size={13} aria-hidden="true" />
              <span>Exit</span>
            </button>
            <kbd className="viewport-immersive-hud__key" aria-label="Escape key">Esc</kbd>
          </div>
          <button
            type="button"
            className="viewport-immersive-hud__grip"
            onClick={handleImmersiveHudGripClick}
            aria-label={isImmersiveHudOpen ? 'Hide focus controls' : 'Show focus controls'}
            aria-expanded={isImmersiveHudOpen}
            title={isImmersiveHudOpen ? 'Hide focus controls' : 'Show focus controls'}
          >
            <span className="viewport-immersive-hud__grip-mark" aria-hidden="true" />
          </button>
        </div>,
        document.body
      )
    : null

  return (
    <div
      ref={rootRef}
      className="universal-viewport-shell flex flex-col h-full w-full relative"
      data-viewport-immersive={isImmersive ? 'true' : undefined}
      data-active-viewport-type={activeViewportType || undefined}
      data-viewport-shell-role-order={VIEWPORT_SHELL_ROLE_ORDER}
      onDragEnter={handleDragEnter}
      onDragLeave={handleDragLeave}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
      onContextMenu={handleGlobalContextMenu}
      onPointerMove={handleImmersivePointerMove}
      onPointerLeave={() => {
        if (isImmersive) scheduleImmersiveHudHide()
      }}
    >
      {!isImmersive && (isCanvasScoped ? (
        <ViewportTabBar
          viewportInstances={scopedInstances}
          activeViewportId={scopedActiveInstanceId || scopedInstances[0]?.id || null}
          activateViewport={activateScopedViewport}
          closeViewport={closeViewport}
          createViewportInstance={handleScopedCreateViewport}
          toggleViewportPin={toggleViewportPin}
          renameViewport={renameViewport}
          updateViewportState={updateViewportState}
          toggleViewportPanel={toggleViewportPanel}
          isImmersive={isImmersive}
          onToggleImmersive={handleToggleImmersive}
          hideCollapseButton
          hideFullscreenButton
          density={activeViewportChromeDensity}
          activeViewportType={activeViewportType}
        />
      ) : (
        <ViewportTabBar
          viewportInstances={globalInstances}
          activeViewportId={effectiveGlobalActiveId}
          isImmersive={isImmersive}
          onToggleImmersive={handleToggleImmersive}
          hideFullscreenButton={hideFullscreenButton}
          density={activeViewportChromeDensity}
          activeViewportType={activeViewportType}
        />
      ))}
      <div
        className="universal-viewport-shell__content flex-1 min-h-0 relative"
        onContextMenu={(e) => e.stopPropagation()}
      >
        {instanceList.map(({ instance, isActive }) => {
          const presentation = isActive && isImmersive
            ? IMMERSIVE_VIEWPORT_PRESENTATION
            : STANDARD_VIEWPORT_PRESENTATION
          return (
            <ViewportInstanceComponent
              key={instance.id}
              instance={instance}
              isActive={isActive}
              canvasNodeId={effectiveCanvasNodeId}
              canvasBindMode={effectiveCanvasBindMode}
              canvasTargetAiId={effectiveCanvasTargetAiId}
              canvasTargetAiName={effectiveCanvasTargetAiName}
              presentation={presentation}
            />
          )
        })}

        <DropZoneOverlay isDragging={isDragging} />
      </div>
      {immersiveHud}
      <ProjectDropModal
        open={dropModalOpen}
        onClose={handleModalClose}
        onConfirm={handleProjectConfirm}
        project={detectedProject}
      />
      <FileDropModal
        open={fileDropModalOpen}
        onClose={handleFileModalClose}
        onConfirm={(target) => {
          void handleFileConfirm(target)
        }}
        target={fileDropTarget}
      />

      <ViewportContextMenu
        contextMenu={contextMenu}
        onClose={() => setContextMenu(null)}
        onCreateInstance={createInstanceHandler}
      />
    </div>
  )
}

export default UniversalViewport
