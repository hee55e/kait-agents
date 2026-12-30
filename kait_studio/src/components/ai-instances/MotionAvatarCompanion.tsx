import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { ExternalLink } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'
import { loadAIInstancesCached } from '../../resources/aiCatalogResource'
import useStore from '../../stores/useStore'
import MotionAvatarCanvas from './MotionAvatarCanvas'
import MotionSlotMedia, { type MotionSlotSurface } from './MotionSlotMedia'
import { useResolvedContentRect } from './motionAvatarContentRect'
import {
  chooseCompanionState,
  companionSize,
  overlayWindowSize,
  OVERLAY_MARGIN_BOTTOM,
  OVERLAY_MARGIN_TOP,
  OVERLAY_MARGIN_X,
  type CompanionStatus,
} from './motionAvatarLayout'
import { useMotionAvatarReaction } from './motionAvatarReaction'
import { hasRenderableMotion } from './motionAvatarSlots'
import { pickMotionSlotForStage } from './motionAvatarSlots'
import {
  resolveMotionActivity,
  selectActivityMessage,
  type ActivityMessageLike,
  type RuntimeActivity,
} from './motionAvatarActivity'
import { resolveMotionAvatarRuntimeStatus, type MotionAvatarSubscriptionLike } from './motionAvatarStatus'

import {
  isCurrentAriaMotionAvatarAssetUrl,
  isLegacyAriaMotionAvatarAssetUrl,
} from './ariaMotionAvatarDefault'

interface MotionAvatarAIRecord {
  ai_instance_id?: string
  name?: string | null
  motion_avatar?: AiMotionAvatar | null
  [key: string]: unknown
}

interface CompanionPayload {
  aiInstanceId: string | null
  aiName: string
  avatar: AiMotionAvatar | null
  status: CompanionStatus
  /**
   * Open activity key for slot lookup. `status` stays the closed atlas
   * vocabulary; `activity` is what the runtime is actually doing and may be any
   * string an Owner authored a slot for.
   */
  activity: RuntimeActivity
}

interface Point {
  x: number
  y: number
}

interface Bounds {
  x: number
  y: number
  width: number
  height: number
}

interface DragState {
  dx: number
  dy: number
  x: number
  y: number
}

const POSITION_KEY = 'kait.motionAvatar.companion.position.v1'
const OVERLAY_ACTIVE_KEY = 'kait.motionAvatar.companion.overlayActive.v1'
const OVERLAY_BOUNDS_KEY = 'kait.motionAvatar.companion.overlayBounds.v1'
const DEFAULT_COMPANION_W = 120
const DEFAULT_COMPANION_H = 130
function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asMotionAvatarAIRecord(value: unknown): MotionAvatarAIRecord | null {
  if (!isRecord(value)) return null
  return value as MotionAvatarAIRecord
}

function readAIInstanceId(record: MotionAvatarAIRecord | null): string | null {
  const aiInstanceId = record?.ai_instance_id
  if (typeof aiInstanceId === 'string' && aiInstanceId.trim()) return aiInstanceId.trim()
  const fallbackId = record?.id
  return typeof fallbackId === 'string' && fallbackId.trim() ? fallbackId.trim() : null
}

function resolveMotionAvatar(record: MotionAvatarAIRecord | null): AiMotionAvatar | null {
  const explicitAvatar = record?.motion_avatar
  if (explicitAvatar?.enabled === false) return null
  if (isLegacyAriaMotionAvatarAssetUrl(explicitAvatar?.asset_url) || isCurrentAriaMotionAvatarAssetUrl(explicitAvatar?.asset_url)) return null
  if (explicitAvatar?.asset_url) return explicitAvatar
  return hasRenderableMotion(explicitAvatar) ? explicitAvatar as AiMotionAvatar : null
}

function hasRenderableMotionAvatar(value: unknown): value is MotionAvatarAIRecord {
  return Boolean(resolveMotionAvatar(asMotionAvatarAIRecord(value)))
}

function clampPoint(point: Point, width: number, height: number): Point {
  if (typeof window === 'undefined') return point
  return {
    x: Math.min(Math.max(0, point.x), Math.max(0, window.innerWidth - width)),
    y: Math.min(Math.max(0, point.y), Math.max(0, window.innerHeight - height)),
  }
}

function loadPosition(): Point {
  if (typeof window === 'undefined') return { x: 24, y: 240 }
  try {
    const raw = window.localStorage.getItem(POSITION_KEY)
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<Point>
      if (typeof parsed.x === 'number' && typeof parsed.y === 'number') {
        return clampPoint({ x: parsed.x, y: parsed.y }, DEFAULT_COMPANION_W, DEFAULT_COMPANION_H)
      }
    }
  } catch {
    // Cosmetic position only; fall back to the Hermes-style lower-left default.
  }
  return clampPoint({ x: 24, y: window.innerHeight - 220 }, DEFAULT_COMPANION_W, DEFAULT_COMPANION_H)
}

function persistPosition(point: Point) {
  try {
    window.localStorage.setItem(POSITION_KEY, JSON.stringify(point))
  } catch {
    // Best-effort UI preference.
  }
}

function persistStorageBoolean(key: string, value: boolean) {
  try {
    window.localStorage.setItem(key, value ? 'true' : 'false')
  } catch {
    // Best-effort UI preference.
  }
}

function readSavedOverlayBounds(): Bounds | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(OVERLAY_BOUNDS_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<Bounds>
    if (
      typeof parsed.x === 'number' &&
      typeof parsed.y === 'number' &&
      typeof parsed.width === 'number' &&
      typeof parsed.height === 'number'
    ) {
      return parsed as Bounds
    }
  } catch {
    // Best-effort UI preference.
  }
  return null
}

function persistOverlayBounds(bounds: Bounds) {
  try {
    window.localStorage.setItem(OVERLAY_BOUNDS_KEY, JSON.stringify(bounds))
  } catch {
    // Best-effort UI preference.
  }
}

function defaultOverlayBounds(avatar: AiMotionAvatar | null): Bounds {
  const { width, height } = overlayWindowSize(avatar)
  if (typeof window === 'undefined') return { x: 48, y: 220, width, height }
  return {
    x: 48,
    y: Math.max(0, window.screen.height - height - 120),
    width,
    height,
  }
}

function getKaitDesktopBridge(): any {
  if (typeof window === 'undefined') return undefined
  return (window as unknown as { kaitDesktop?: any }).kaitDesktop
}

function isOverlayWindow(): boolean {
  if (typeof window === 'undefined') return false
  const role = getKaitDesktopBridge()?.hostWindow?.role
  const search = new URLSearchParams(window.location.search)
  return role === 'motionAvatarOverlay' || search.get('win') === 'motion-avatar-overlay'
}

function canUseDesktopOverlay(): boolean {
  if (typeof window === 'undefined') return false
  return Boolean(getKaitDesktopBridge()?.motionAvatarOverlay) && !isOverlayWindow()
}

function buildPayload(
  currentAI: unknown,
  aiInstances: unknown[],
  status: CompanionStatus,
  activity: RuntimeActivity = 'idle',
): CompanionPayload {
  const activeAI = hasRenderableMotionAvatar(currentAI)
    ? currentAI
    : aiInstances.find(hasRenderableMotionAvatar)
  const record = asMotionAvatarAIRecord(activeAI)
  const avatar = resolveMotionAvatar(record)
  return {
    aiInstanceId: readAIInstanceId(record),
    aiName: typeof record?.name === 'string' && record.name.trim() ? record.name.trim() : 'AI Companion',
    avatar,
    status,
    activity,
  }
}

function MotionAvatarCompanionSurface({
  payload,
  overlayMode = false,
  onOpenAI,
}: {
  payload: CompanionPayload
  overlayMode?: boolean
  onOpenAI?: (aiInstanceId: string | null) => void
}) {
  const [position, setPosition] = useState<Point>(loadPosition)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<DragState | null>(null)
  const contentRect = useResolvedContentRect(payload.avatar)
  const size = companionSize(payload.avatar, contentRect)
  const state = chooseCompanionState(payload.avatar, payload.status)
  // A slot only takes over the stage when it actually answers for this
  // activity AND is allowed on this surface. Otherwise the atlas canvas keeps
  // rendering, which is what every existing pet relies on.
  const slotSurface: MotionSlotSurface = overlayMode ? 'overlay' : 'profile'
  // `default_state` no longer answers slot lookups, so a slots-only avatar needs
  // the stage to hold what it was already drawing instead of going blank.
  const previousActivityRef = useRef<string | null>(null)
  const companionSlot = useMemo(() => pickMotionSlotForStage({
    avatar: payload.avatar,
    activity: payload.activity,
    surface: slotSurface,
    previousActivity: previousActivityRef.current,
  }), [payload.avatar, payload.activity, slotSurface])
  useEffect(() => {
    if (companionSlot?.activity) previousActivityRef.current = companionSlot.activity
  }, [companionSlot])

  useEffect(() => {
    if (overlayMode || typeof window === 'undefined') return
    const handleResize = () => {
      setPosition((prev) => {
        const next = clampPoint(prev, size.width, size.height)
        if (next.x === prev.x && next.y === prev.y) return prev
        persistPosition(next)
        return next
      })
    }
    window.addEventListener('resize', handleResize)
    return () => window.removeEventListener('resize', handleResize)
  }, [overlayMode, size.height, size.width])

  const onPointerDown = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    if (!element || event.button !== 0) return
    const rect = element.getBoundingClientRect()
    dragRef.current = overlayMode
      ? { dx: event.screenX - window.screenX, dy: event.screenY - window.screenY, x: window.screenX, y: window.screenY }
      : { dx: event.clientX - rect.left, dy: event.clientY - rect.top, x: rect.left, y: rect.top }
    element.setPointerCapture(event.pointerId)
    element.style.cursor = 'grabbing'
  }, [overlayMode])

  const onPointerMove = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    const drag = dragRef.current
    if (!element || !drag) return

    if (overlayMode) {
      const bounds = {
        height: window.outerHeight,
        width: window.outerWidth,
        x: Math.round(event.screenX - drag.dx),
        y: Math.round(event.screenY - drag.dy),
      }
      getKaitDesktopBridge()?.motionAvatarOverlay?.setBounds(bounds)
      return
    }

    const next = clampPoint({ x: event.clientX - drag.dx, y: event.clientY - drag.dy }, size.width, size.height)
    drag.x = next.x
    drag.y = next.y
    element.style.left = `${next.x}px`
    element.style.top = `${next.y}px`
  }, [overlayMode, size.height, size.width])

  const onPointerUp = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    const drag = dragRef.current
    dragRef.current = null
    if (element) {
      element.style.cursor = 'grab'
      element.releasePointerCapture?.(event.pointerId)
    }
    if (!drag) return
    if (overlayMode) {
      getKaitDesktopBridge()?.motionAvatarOverlay?.control({
        bounds: {
          height: window.outerHeight,
          width: window.outerWidth,
          x: Math.round(event.screenX - drag.dx),
          y: Math.round(event.screenY - drag.dy),
        },
        type: 'bounds',
      })
      return
    }
    const committed = { x: drag.x, y: drag.y }
    setPosition(committed)
    persistPosition(committed)
  }, [overlayMode])

  if (!payload.avatar) return null

  const wrapperStyle = overlayMode
    ? {
      alignItems: 'flex-end',
      background: 'transparent',
      boxSizing: 'border-box' as const,
      display: 'flex',
      height: '100vh',
      justifyContent: 'center',
      padding: `${OVERLAY_MARGIN_TOP}px ${OVERLAY_MARGIN_X}px ${OVERLAY_MARGIN_BOTTOM}px`,
      pointerEvents: 'auto' as const,
      width: '100vw',
    }
    : {
      height: size.height,
      left: position.x,
      position: 'fixed' as const,
      top: position.y,
      width: size.width,
      zIndex: 80,
    }

  return (
    <div
      aria-label={`${payload.aiName} motion avatar companion`}
      className="motion-avatar-companion"
      data-overlay={overlayMode ? 'true' : undefined}
      data-status={payload.status}
      ref={containerRef}
      role="button"
      tabIndex={0}
      title={`${payload.aiName} companion`}
      onDoubleClick={() => onOpenAI?.(payload.aiInstanceId)}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          onOpenAI?.(payload.aiInstanceId)
        }
      }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      style={wrapperStyle}
    >
      <div className="motion-avatar-companion__stage" style={{ height: size.height, pointerEvents: 'auto', width: size.width }}>
        {/* The companion serves two surfaces: the desktop overlay (transparent
            window hugging the character) and the in-page stage beside the
            dossier. A slot declares which one it may use, so a square video
            with a solid background never lands in the transparent overlay.

            Avatars with no slots must keep the original atlas behaviour: the
            slot renderer answers nothing for them, so falling through to the
            canvas is what keeps every existing pet visible. */}
        {companionSlot ? (
          <MotionSlotMedia
            avatar={payload.avatar}
            activity={payload.activity}
            surface={slotSurface}
            className="motion-avatar-companion__canvas"
            title={`${payload.aiName} ${payload.activity}`}
          />
        ) : (
          <MotionAvatarCanvas
            avatar={payload.avatar}
            state={state}
            className="motion-avatar-companion__canvas"
            title={`${payload.aiName} ${payload.status}`}
          />
        )}
        <div className="motion-avatar-companion__shadow" />
        <button
          aria-label={`Open ${payload.aiName}`}
          className="motion-avatar-companion__quick-action"
          onClick={(event) => {
            event.stopPropagation()
            onOpenAI?.(payload.aiInstanceId)
          }}
          onPointerDown={(event) => event.stopPropagation()}
          type="button"
        >
          <ExternalLink size={11} />
        </button>
        {payload.status === 'running' && <span className="motion-avatar-companion__status" aria-hidden />}
      </div>
    </div>
  )
}

export function MotionAvatarCompanionHost() {
  const {
    aiInstances,
    chatSubscriptionOrder,
    chatSubscriptions,
    currentAI,
    chatMessages,
    openAIInstanceEditor,
    setAiInstances,
  } = useStore((state) => ({
    aiInstances: state.aiInstances as unknown[],
    chatSubscriptionOrder: state.chatSubscriptionOrder as string[],
    chatSubscriptions: state.chatSubscriptions as Record<string, MotionAvatarSubscriptionLike>,
    currentAI: state.currentAI,
    chatMessages: state.chatMessages as Array<ActivityMessageLike> | undefined,
    openAIInstanceEditor: state.openAIInstanceEditor,
    setAiInstances: state.setAiInstances,
  }), shallow)

  const selectedPayload = useMemo(
    () => buildPayload(currentAI, aiInstances, 'idle'),
    [aiInstances, currentAI],
  )
  const runtimeStatus = useMemo(
    () => resolveMotionAvatarRuntimeStatus(selectedPayload.aiInstanceId, chatSubscriptions, chatSubscriptionOrder),
    [chatSubscriptionOrder, chatSubscriptions, selectedPayload.aiInstanceId],
  )
  const currentAIId = readAIInstanceId(asMotionAvatarAIRecord(currentAI))
  const messageStreaming = useMemo(
    () => Boolean(
      selectedPayload.aiInstanceId
      && selectedPayload.aiInstanceId === currentAIId
      && Array.isArray(chatMessages)
      && chatMessages.some((message) => Boolean(message?.isStreaming)),
    ),
    [chatMessages, currentAIId, selectedPayload.aiInstanceId],
  )
  const isStreaming = messageStreaming || runtimeStatus === 'streaming'

  // Richer pet reactions (codex notification model): the pet works while the AI
  // streams, asks when the canonical subscription is HITL, shows failure on an
  // execution error, then briefly reviews a completed turn before calming down.
  const reactionStatus = useMotionAvatarReaction({
    aiInstanceId: selectedPayload.aiInstanceId,
    isStreaming,
    runtimeStatus,
  })

  const status: CompanionStatus = runtimeStatus === 'hitl'
    ? 'waiting'
    : runtimeStatus === 'error'
      ? 'failed'
      : isStreaming
        ? 'running'
        : (reactionStatus ?? 'idle')

  // The activity axis is separate from the atlas status axis. `status` is the
  // closed five-value vocabulary the sprite rows use; `activity` is the open key
  // a slot answers for, derived from the live message blocks so thinking, tool
  // calls, browser work and corpus reads stop collapsing into one 'running'.
  const activityMessage = useMemo(() => {
    if (!Array.isArray(chatMessages) || chatMessages.length === 0) return null
    if (
      selectedPayload.aiInstanceId
      && currentAIId
      && selectedPayload.aiInstanceId !== currentAIId
    ) {
      return null
    }
    return selectActivityMessage(chatMessages)
  }, [chatMessages, currentAIId, selectedPayload.aiInstanceId])
  const activity = useMemo(
    () => resolveMotionActivity({ message: activityMessage, runtimeStatus, isStreaming }),
    [activityMessage, runtimeStatus, isStreaming],
  )

  const payload = useMemo(
    () => ({ ...selectedPayload, status, activity }),
    [selectedPayload, status, activity],
  )

  const desktopBridge = getKaitDesktopBridge()
  const desktopOverlay = desktopBridge?.motionAvatarOverlay
  const hostRole = desktopBridge?.hostWindow?.role
  const shouldUseDesktopOverlay = Boolean(desktopOverlay) && (hostRole === undefined || hostRole === 'main')
  const overlayOpenedRef = useRef(false)

  useEffect(() => {
    if (aiInstances.length > 0) return
    let cancelled = false
    loadAIInstancesCached().then((items) => {
      if (!cancelled) {
        setAiInstances(items.map((item) => ({
          ...item,
          name: typeof item.name === 'string' ? item.name : '',
        })))
      }
    }).catch(() => {
      // Companion is cosmetic; catalog load failure should not disturb the shell.
    })
    return () => {
      cancelled = true
    }
  }, [aiInstances.length, setAiInstances])

  // Open the desktop overlay exactly once, when an avatar first becomes available.
  // Re-running open() on every payload change is needless IPC and risks resetting a
  // window the user has already positioned.
  useEffect(() => {
    if (!shouldUseDesktopOverlay || !desktopOverlay || !payload.avatar || overlayOpenedRef.current) return
    overlayOpenedRef.current = true
    persistStorageBoolean(OVERLAY_ACTIVE_KEY, true)
    const saved = readSavedOverlayBounds()
    const size = overlayWindowSize(payload.avatar)
    // Position is user-owned; size is always re-derived from the avatar so a stale
    // oversized saved bound can't reintroduce the "big empty card" feel.
    const requestedBounds: Bounds = saved
      ? { x: saved.x, y: saved.y, width: size.width, height: size.height }
      : defaultOverlayBounds(payload.avatar)
    desktopOverlay.open(requestedBounds).then((result: { bounds?: Bounds } | undefined) => {
      if (result?.bounds) persistOverlayBounds(result.bounds)
      desktopOverlay.pushState(payload).catch(() => undefined)
    }).catch(() => {
      overlayOpenedRef.current = false
    })
  }, [desktopOverlay, payload, shouldUseDesktopOverlay])

  // Push live status/avatar updates to the already-open overlay renderer. On a
  // transient empty avatar (empty catalog mid-HMR, initial load) we skip the push
  // rather than closing, so the pet doesn't flicker away — the genuine-off case is
  // handled by the close effect below.
  useEffect(() => {
    if (!shouldUseDesktopOverlay || !desktopOverlay || !overlayOpenedRef.current || !payload.avatar) return
    desktopOverlay.pushState(payload).catch(() => undefined)
  }, [desktopOverlay, payload, shouldUseDesktopOverlay])

  // Close the overlay when the motion avatar is genuinely turned off. We can tell
  // "off" from a transient reset because the catalog is loaded (aiInstances is
  // non-empty) yet nothing resolves to a renderable avatar. An empty catalog is
  // treated as transient and keeps the pet, preserving the earlier no-auto-close fix.
  useEffect(() => {
    if (!shouldUseDesktopOverlay || !desktopOverlay || !overlayOpenedRef.current) return
    if (payload.avatar || aiInstances.length === 0) return
    overlayOpenedRef.current = false
    persistStorageBoolean(OVERLAY_ACTIVE_KEY, false)
    desktopOverlay.close().catch(() => undefined)
  }, [aiInstances.length, desktopOverlay, payload.avatar, shouldUseDesktopOverlay])

  // Read the latest payload from a ref inside the control listener so the listener
  // is registered once (not re-subscribed on every status change) yet always
  // reacts with current state.
  const payloadRef = useRef(payload)
  useEffect(() => {
    payloadRef.current = payload
  }, [payload])

  useEffect(() => {
    if (!shouldUseDesktopOverlay || !desktopOverlay) return undefined
    return desktopOverlay.onControl?.((event: any) => {
      if (event?.type === 'bounds' && event.bounds) {
        persistOverlayBounds(event.bounds as Bounds)
        return
      }
      if (event?.type === 'ready') {
        desktopOverlay.pushState(payloadRef.current).catch(() => undefined)
        return
      }
      if (event?.type === 'open-ai') {
        const aiInstanceId = typeof event.aiInstanceId === 'string' ? event.aiInstanceId : payloadRef.current.aiInstanceId
        if (aiInstanceId) openAIInstanceEditor(aiInstanceId)
      }
    })
  }, [desktopOverlay, openAIInstanceEditor, shouldUseDesktopOverlay])

  if (!payload.avatar) return null
  if (canUseDesktopOverlay()) return null

  return <MotionAvatarCompanionSurface payload={payload} onOpenAI={(aiInstanceId) => aiInstanceId && openAIInstanceEditor(aiInstanceId)} />
}

