import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { Bot, ExternalLink } from 'lucide-react'

import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'
import MotionAvatarCanvas, { type MotionAvatarPointerPoint } from './MotionAvatarCanvas'
import MotionSlotMedia from './MotionSlotMedia'
import { pickMotionSlotForStage } from './motionAvatarSlots'
import type { RuntimeActivity } from './motionAvatarActivity'
import { useResolvedContentRect } from './motionAvatarContentRect'
import { supportsMotionAvatarLook } from './motionAvatarLook'
import {
  chooseCompanionState,
  companionSize,
  overlayWindowSize,
  OVERLAY_MARGIN_BOTTOM,
  OVERLAY_MARGIN_TOP,
  OVERLAY_MARGIN_X,
  type CompanionStatus,
} from './motionAvatarLayout'

export interface MotionAvatarOverlayPayload {
  aiInstanceId: string | null
  aiName: string
  avatar: AiMotionAvatar | null
  status: CompanionStatus
  /** Open activity key pushed by the host; absent on older payloads. */
  activity?: RuntimeActivity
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

function getKaitDesktopBridge(): any {
  if (typeof window === 'undefined') return undefined
  return (window as unknown as { kaitDesktop?: any }).kaitDesktop
}

function MotionAvatarOverlaySurface({
  payload,
  pointerPoint,
  onOpenAI,
}: {
  payload: MotionAvatarOverlayPayload
  pointerPoint: MotionAvatarPointerPoint | null
  onOpenAI?: (aiInstanceId: string | null) => void
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<DragState | null>(null)
  const contentRect = useResolvedContentRect(payload.avatar)
  const size = companionSize(payload.avatar, contentRect)
  const state = chooseCompanionState(payload.avatar, payload.status)
  // Same rule as the in-page stage: a slot takes over only when it answers for
  // this activity AND is allowed on the overlay surface. A square video with a
  // solid background declares surface='profile' and never lands here.
  // `default_state` is not consulted; a slots-only avatar holds its last slot
  // rather than blanking the transparent window.
  const previousActivityRef = useRef<string | null>(null)
  const overlaySlot = pickMotionSlotForStage({
    avatar: payload.avatar,
    activity: payload.activity,
    surface: 'overlay',
    previousActivity: previousActivityRef.current,
  })
  useEffect(() => {
    if (overlaySlot?.activity) previousActivityRef.current = overlaySlot.activity
  }, [overlaySlot])

  const onPointerDown = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    if (!element || event.button !== 0) return
    dragRef.current = {
      dx: event.screenX - window.screenX,
      dy: event.screenY - window.screenY,
      x: window.screenX,
      y: window.screenY,
    }
    element.setPointerCapture(event.pointerId)
    element.style.cursor = 'grabbing'
  }, [])

  const onPointerMove = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    const drag = dragRef.current
    if (!element || !drag) return

    const bounds = {
      height: window.outerHeight,
      width: window.outerWidth,
      x: Math.round(event.screenX - drag.dx),
      y: Math.round(event.screenY - drag.dy),
    }
    getKaitDesktopBridge()?.motionAvatarOverlay?.setBounds(bounds)
  }, [])

  const onPointerUp = useCallback((event: ReactPointerEvent) => {
    const element = containerRef.current
    const drag = dragRef.current
    dragRef.current = null
    if (element) {
      element.style.cursor = 'grab'
      element.releasePointerCapture?.(event.pointerId)
    }
    if (!drag) return

    getKaitDesktopBridge()?.motionAvatarOverlay?.control({
      bounds: {
        height: window.outerHeight,
        width: window.outerWidth,
        x: Math.round(event.screenX - drag.dx),
        y: Math.round(event.screenY - drag.dy),
      },
      type: 'bounds',
    })
  }, [])

  if (!payload.avatar) return null

  return (
    <div
      aria-label={`${payload.aiName} motion avatar companion`}
      className="motion-avatar-companion"
      data-overlay="true"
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
      style={{
        alignItems: 'flex-end',
        background: 'transparent',
        boxSizing: 'border-box',
        display: 'flex',
        height: '100vh',
        justifyContent: 'center',
        padding: `${OVERLAY_MARGIN_TOP}px ${OVERLAY_MARGIN_X}px ${OVERLAY_MARGIN_BOTTOM}px`,
        pointerEvents: 'auto',
        width: '100vw',
      }}
    >
      <div className="motion-avatar-companion__stage" style={{ height: size.height, pointerEvents: 'auto', width: size.width }}>
        {overlaySlot ? (
          <MotionSlotMedia
            avatar={payload.avatar}
            activity={payload.activity}
            surface="overlay"
            className="motion-avatar-companion__canvas"
            title={`${payload.aiName} ${payload.activity ?? payload.status}`}
            pointerPoint={pointerPoint}
          />
        ) : (
          <MotionAvatarCanvas
            avatar={payload.avatar}
            state={state}
            pointerPoint={pointerPoint}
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

export function MotionAvatarOverlayRoute() {
  const [payload, setPayload] = useState<MotionAvatarOverlayPayload>({
    aiInstanceId: null,
    aiName: 'AI Companion',
    avatar: null,
    status: 'idle',
  })
  const [pointerPoint, setPointerPoint] = useState<MotionAvatarPointerPoint | null>(null)

  useEffect(() => {
    const api = getKaitDesktopBridge()?.motionAvatarOverlay
    if (!api) return undefined
    document.documentElement.style.background = 'transparent'
    document.body.style.background = 'transparent'
    const root = document.getElementById('root')
    if (root) root.style.background = 'transparent'
    api.setIgnoreMouse?.(false).catch(() => undefined)
    api.control({ type: 'ready' }).catch(() => undefined)
    return api.onState((next: MotionAvatarOverlayPayload) => setPayload(next))
  }, [])

  // A transparent overlay only receives DOM pointer events while the cursor is
  // inside its own small bounds. Query Electron's global cursor point at a
  // modest cadence so v2 look cells keep following the pointer across the
  // desktop without adding a main-process timer.
  useEffect(() => {
    const api = getKaitDesktopBridge()?.motionAvatarOverlay
    const shouldPoll = payload.status === 'idle' && supportsMotionAvatarLook(payload.avatar)
    if (typeof api?.getCursorPoint !== 'function' || !shouldPoll) {
      setPointerPoint((current) => current === null ? current : null)
      return undefined
    }
    let disposed = false
    let pending = false
    const poll = async () => {
      if (pending || disposed) return
      pending = true
      try {
        const point = await api.getCursorPoint()
        if (disposed || !Number.isFinite(point?.x) || !Number.isFinite(point?.y)) return
        const next: MotionAvatarPointerPoint = { x: point.x, y: point.y, space: 'screen' }
        setPointerPoint((current) => (
          current?.x === next.x && current.y === next.y ? current : next
        ))
      } catch {
        // Pointer look is cosmetic; clear stale direction and use normal idle.
        if (!disposed) setPointerPoint((current) => current === null ? current : null)
      } finally {
        pending = false
      }
    }
    void poll()
    const interval = window.setInterval(() => void poll(), 80)
    return () => {
      disposed = true
      window.clearInterval(interval)
    }
  }, [payload.avatar, payload.status])

  // Resolve the crop here too so the window snaps tight once auto-detection lands
  // (for avatars that ship no explicit content_rect).
  const contentRect = useResolvedContentRect(payload.avatar)
  const rectW = contentRect.width
  const rectH = contentRect.height

  useEffect(() => {
    if (!payload.avatar) return
    const { width, height } = overlayWindowSize(payload.avatar, { x: 0, y: 0, width: rectW, height: rectH })
    if (window.outerWidth === width && window.outerHeight === height) return
    const bounds: Bounds = {
      x: window.screenX,
      y: window.screenY,
      width,
      height,
    }
    const api = getKaitDesktopBridge()?.motionAvatarOverlay
    api?.setBounds?.(bounds).catch(() => undefined)
    api?.control?.({ bounds, type: 'bounds' }).catch(() => undefined)
  }, [payload.avatar, rectW, rectH])

  if (!payload.avatar) {
    return (
      <div className="motion-avatar-overlay-empty" aria-hidden>
        <Bot size={18} />
      </div>
    )
  }

  return (
    <MotionAvatarOverlaySurface
      payload={payload}
      pointerPoint={pointerPoint}
      onOpenAI={(aiInstanceId) => getKaitDesktopBridge()?.motionAvatarOverlay?.control({ aiInstanceId, type: 'open-ai' })}
    />
  )
}
