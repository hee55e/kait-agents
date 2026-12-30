import { useEffect, useMemo, useRef, useState } from 'react'

import type { AiMotionAvatar } from '../../api/aiCore.contract'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import {
  motionAvatarEffectiveTransitionMs,
  motionAvatarFrameHoldMs,
  motionAvatarFrameOffset,
  motionAvatarTransitionProgress,
  readMotionAvatarFrameTransitionMs,
} from './motionAvatarAnimation'
import { useResolvedContentRect } from './motionAvatarContentRect'
import {
  motionAvatarLookFrameForTarget,
  readMotionAvatarLookDeadzone,
  sameMotionAvatarLookFrame,
  supportsMotionAvatarLook,
  type MotionAvatarLookFrame,
} from './motionAvatarLook'

export interface MotionAvatarPointerPoint {
  x: number
  y: number
  space: 'client' | 'screen'
}

interface MotionAvatarCanvasProps {
  avatar: AiMotionAvatar | null | undefined
  state?: string
  /**
   * Desktop overlays supply a global screen point. When omitted, the in-page
   * companion follows normal window pointer movement in client coordinates.
   * Passing null deliberately disables the in-page listener until a desktop
   * point is available.
   */
  pointerPoint?: MotionAvatarPointerPoint | null
  className?: string
  title?: string
}

function readPositiveNumber(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : fallback
}

function readNonNegativeNumber(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : fallback
}

// A list of positive per-frame hold times, or null when the state has no
// explicit timing and should fall back to a uniform loop_ms split.
function readDurationList(value: unknown): number[] | null {
  if (!Array.isArray(value) || value.length === 0) return null
  const list = value.map((entry) => (typeof entry === 'number' && Number.isFinite(entry) && entry > 0 ? entry : 0))
  return list.every((ms) => ms > 0) ? list : null
}

interface TimelineEntry {
  row: number
  col: number
  ms: number
}

interface RenderSpec {
  timeline: TimelineEntry[]
  loopStart: number
  fixedFrame: TimelineEntry | null
}

// Resolve a single state's row + per-frame hold times (explicit durations win and
// define the frame count, else a uniform loop_ms split of the row's frame count).
function stateFrameDurations(
  avatar: AiMotionAvatar,
  state: string,
  columns: number,
  rows: number,
  loopMs: number,
): { row: number; durations: number[] } {
  const stateRows = avatar.state_rows || {}
  const framesByRow = avatar.frames_by_row || {}
  const row = Math.min(
    Math.floor(readNonNegativeNumber(stateRows[state], readNonNegativeNumber(stateRows.idle, 0))),
    Math.max(rows - 1, 0),
  )
  const explicit = readDurationList((avatar.frame_durations_ms || {})[state])
  const count = explicit
    ? Math.max(1, Math.min(columns, explicit.length))
    : Math.max(1, Math.min(columns, Math.floor(readPositiveNumber(framesByRow[state], readPositiveNumber(framesByRow.idle, 1)))))
  const durations = (explicit ? explicit.slice(0, count) : Array.from({ length: count }, () => loopMs / count))
    .map(motionAvatarFrameHoldMs)
  return { row, durations }
}

// Build the codex pet timeline (tui/src/pets/model.rs app_state_animation):
// idle just loops; every other state plays its frames three times then settles
// into a looping idle, so a reaction reads as a reaction and then calms down.
function buildAnimationTimeline(
  avatar: AiMotionAvatar,
  renderState: string,
  columns: number,
  rows: number,
  loopMs: number,
): { timeline: TimelineEntry[]; loopStart: number } {
  const idleState = (typeof avatar.default_state === 'string' && avatar.default_state.trim()) || 'idle'
  const idleSpec = stateFrameDurations(avatar, idleState, columns, rows, loopMs)
  const idleEntries: TimelineEntry[] = idleSpec.durations.map((ms, col) => ({ row: idleSpec.row, col, ms }))
  const safeIdle = idleEntries.length ? idleEntries : [{ row: idleSpec.row, col: 0, ms: loopMs }]
  if (renderState === idleState) {
    return { timeline: safeIdle, loopStart: 0 }
  }
  const spec = stateFrameDurations(avatar, renderState, columns, rows, loopMs)
  const primary: TimelineEntry[] = spec.durations.map((ms, col) => ({ row: spec.row, col, ms }))
  if (!primary.length) return { timeline: safeIdle, loopStart: 0 }
  const reps = [...primary, ...primary, ...primary]
  return { timeline: [...reps, ...safeIdle], loopStart: reps.length }
}

// Which timeline entry is visible at `elapsedMs`. The prefix (before loop_start)
// plays once, then the suffix loops — the codex current_animation_frame model.
function timelineIndexForElapsed(timeline: TimelineEntry[], loopStart: number, elapsedMs: number): number {
  const n = timeline.length
  if (n <= 1) return 0
  const total = timeline.reduce((sum, entry) => sum + entry.ms, 0)
  if (total <= 0) return 0
  const ls = Math.min(Math.max(loopStart, 0), n - 1)
  const prefix = timeline.slice(0, ls).reduce((sum, entry) => sum + entry.ms, 0)
  const loop = total - prefix
  let effective = elapsedMs
  if (loop > 0 && elapsedMs >= total) {
    effective = prefix + ((elapsedMs - prefix) % loop)
  }
  let acc = 0
  for (let i = 0; i < n; i += 1) {
    acc += timeline[i].ms
    if (effective < acc) return i
  }
  return n - 1
}

export default function MotionAvatarCanvas({ avatar, state, pointerPoint, className = '', title }: MotionAvatarCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const imageUrl = useMemo(() => resolveMediaUrlForRender(avatar?.asset_url), [avatar?.asset_url])
  const renderState = state || avatar?.default_state || 'idle'
  const idleState = (typeof avatar?.default_state === 'string' && avatar.default_state.trim()) || 'idle'
  // Explicit content_rect, else an auto-detected character bbox, else full frame.
  const rect = useResolvedContentRect(avatar)
  const { x: rectX, y: rectY, width: rectW, height: rectH } = rect
  const canLook = supportsMotionAvatarLook(avatar)
  const lookDeadzone = readMotionAvatarLookDeadzone(avatar)
  const frameTransitionMs = readMotionAvatarFrameTransitionMs(avatar?.frame_transition_ms)
  const [localLookFrame, setLocalLookFrame] = useState<MotionAvatarLookFrame | null>(null)

  // The Studio-embedded pet can read normal client pointer events directly.
  // The desktop overlay passes pointerPoint explicitly because its transparent
  // BrowserWindow cannot observe the cursor once it leaves the overlay bounds.
  useEffect(() => {
    if (!canLook || renderState !== idleState || pointerPoint !== undefined || typeof window === 'undefined') {
      return undefined
    }
    const handlePointerMove = (event: PointerEvent) => {
      const canvas = canvasRef.current
      if (!canvas) return
      const bounds = canvas.getBoundingClientRect()
      const next = motionAvatarLookFrameForTarget(
        { x: bounds.left + bounds.width / 2, y: bounds.top + bounds.height / 2 },
        { x: event.clientX, y: event.clientY },
        lookDeadzone,
      )
      setLocalLookFrame((current) => (sameMotionAvatarLookFrame(current, next) ? current : next))
    }
    window.addEventListener('pointermove', handlePointerMove, { passive: true })
    return () => window.removeEventListener('pointermove', handlePointerMove)
  }, [canLook, idleState, lookDeadzone, pointerPoint, renderState])

  const [externalLookFrame, setExternalLookFrame] = useState<MotionAvatarLookFrame | null>(null)

  // Measuring a DOM ref during render can leave React with a stale projection.
  // Resolve the externally supplied screen point after commit; one animation
  // frame of latency is below the desktop bridge's 80ms cursor poll interval.
  useEffect(() => {
    if (typeof window === 'undefined') return undefined
    const animationFrame = window.requestAnimationFrame(() => {
      let next: MotionAvatarLookFrame | null = null
      const canvas = canvasRef.current
      if (canLook && pointerPoint && renderState === idleState && canvas) {
        const bounds = canvas.getBoundingClientRect()
        const clientOrigin = {
          x: bounds.left + bounds.width / 2,
          y: bounds.top + bounds.height / 2,
        }
        const origin = pointerPoint.space === 'screen'
          ? { x: window.screenX + clientOrigin.x, y: window.screenY + clientOrigin.y }
          : clientOrigin
        next = motionAvatarLookFrameForTarget(origin, pointerPoint, lookDeadzone)
      }
      setExternalLookFrame((current) => (sameMotionAvatarLookFrame(current, next) ? current : next))
    })
    return () => window.cancelAnimationFrame(animationFrame)
  }, [canLook, idleState, lookDeadzone, pointerPoint, renderState])

  const activeLookFrame = renderState === idleState && canLook
    ? (pointerPoint === undefined ? localLookFrame : externalLookFrame)
    : null
  const activeLookRow = activeLookFrame?.row ?? null
  const activeLookCol = activeLookFrame?.col ?? null

  const renderSpec = useMemo<RenderSpec>(() => {
    if (!avatar) {
      return { timeline: [{ row: 0, col: 0, ms: 900 }], loopStart: 0, fixedFrame: null }
    }
    const columns = Math.floor(readPositiveNumber(avatar.columns, 1))
    const rows = Math.floor(readPositiveNumber(avatar.rows, 1))
    const loopMs = readPositiveNumber(avatar.loop_ms, 900)
    const animation = buildAnimationTimeline(avatar, renderState, columns, rows, loopMs)
    return {
      ...animation,
      fixedFrame: activeLookRow !== null && activeLookCol !== null
        ? { row: activeLookRow, col: activeLookCol, ms: 0 }
        : null,
    }
  }, [activeLookCol, activeLookRow, avatar, renderState])
  const renderSpecRef = useRef(renderSpec)
  const renderRevisionRef = useRef(0)

  useEffect(() => {
    renderSpecRef.current = renderSpec
    renderRevisionRef.current += 1
  }, [renderSpec])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !avatar || !imageUrl) return

    const frameWidth = Math.floor(readPositiveNumber(avatar.frame_width, 192))
    const frameHeight = Math.floor(readPositiveNumber(avatar.frame_height, 208))
    // Sample only the character crop inside each cell, not the padded full frame.
    const rect = { x: rectX, y: rectY, width: rectW, height: rectH }
    const context = canvas.getContext('2d')
    if (!context) return

    const image = new Image()
    image.decoding = 'async'
    image.src = imageUrl

    let animationFrame = 0
    let disposed = false
    let ready = false
    let startTime = -1
    let seenRevision = -1
    let lastFrameKey = ''
    let lastEntry: TimelineEntry | null = null
    let transitionFrom: TimelineEntry | null = null
    let transitionStartedAt = -1
    let activeTransitionMs = 0
    const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true

    const syncCanvasBackingStore = () => {
      const cssWidth = Math.max(1, canvas.clientWidth || Math.round(rect.width))
      const cssHeight = Math.max(1, canvas.clientHeight || Math.round(rect.height))
      const dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 2))
      const width = Math.max(1, Math.round(cssWidth * dpr))
      const height = Math.max(1, Math.round(cssHeight * dpr))
      if (canvas.width === width && canvas.height === height) return false
      canvas.width = width
      canvas.height = height
      return true
    }

    const drawEntry = (entry: TimelineEntry, alpha = 1) => {
      const stateRow = Math.floor(readNonNegativeNumber(avatar.state_rows?.[renderState], -1))
      const offset = entry.row === stateRow
        ? motionAvatarFrameOffset(avatar.frame_offsets_by_state, renderState, entry.col)
        : { x: 0, y: 0 }
      context.globalAlpha = alpha
      context.drawImage(
        image,
        entry.col * frameWidth + rect.x,
        entry.row * frameHeight + rect.y,
        rect.width,
        rect.height,
        offset.x * (canvas.width / rect.width),
        offset.y * (canvas.height / rect.height),
        canvas.width,
        canvas.height,
      )
    }

    const paint = (entry: TimelineEntry, previous: TimelineEntry | null = null, progress = 1) => {
      syncCanvasBackingStore()
      context.clearRect(0, 0, canvas.width, canvas.height)
      // Smooth resampling: these are anti-aliased illustrations, not blocky pixel
      // art, so bilinear scaling reads far cleaner than nearest-neighbor.
      context.imageSmoothingEnabled = true
      context.imageSmoothingQuality = 'high'
      if (previous && progress < 1) {
        // Keep the outgoing silhouette fully opaque while the next pose eases
        // in. A symmetric opacity crossfade exposes the transparent canvas
        // between differently shaped poses and reads as a rapid blink.
        drawEntry(previous)
        drawEntry(entry, progress)
      } else {
        drawEntry(entry)
      }
      context.globalAlpha = 1
    }

    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => {
        if (!ready || !lastEntry) return
        if (syncCanvasBackingStore()) paint(lastEntry)
      })
    resizeObserver?.observe(canvas)

    const draw = (time: number) => {
      if (disposed) return
      if (ready) {
        const revision = renderRevisionRef.current
        const spec = renderSpecRef.current
        if (revision !== seenRevision) {
          seenRevision = revision
          startTime = time
          lastFrameKey = ''
        }
        const index = spec.timeline.length > 1
          ? timelineIndexForElapsed(spec.timeline, spec.loopStart, Math.max(0, time - startTime))
          : 0
        const entry = spec.fixedFrame || spec.timeline[index]
        const frameKey = `${entry.row}:${entry.col}`
        // A short opt-in crossfade softens the generated non-pixel pose handoff.
        // Outside that bounded transition, long holds still avoid canvas work.
        if (frameKey !== lastFrameKey) {
          const previous = lastEntry
          lastFrameKey = frameKey
          lastEntry = entry
          if (
            !reducedMotion
            && frameTransitionMs > 0
            && previous
            && (previous.row !== entry.row || previous.col !== entry.col)
          ) {
            activeTransitionMs = motionAvatarEffectiveTransitionMs({
              configuredMs: frameTransitionMs,
              fixedFrame: Boolean(spec.fixedFrame),
              frameHoldMs: entry.ms,
              reducedMotion,
            })
            transitionFrom = previous
            transitionStartedAt = time
            if (activeTransitionMs > 0) {
              paint(entry, transitionFrom, 0)
            } else {
              transitionFrom = null
              paint(entry)
            }
          } else {
            transitionFrom = null
            transitionStartedAt = -1
            activeTransitionMs = 0
            paint(entry)
          }
        } else if (transitionFrom && lastEntry) {
          const elapsed = Math.max(0, time - transitionStartedAt)
          const progress = motionAvatarTransitionProgress(elapsed, activeTransitionMs)
          paint(lastEntry, transitionFrom, progress)
          if (progress >= 1) {
            transitionFrom = null
            transitionStartedAt = -1
            activeTransitionMs = 0
          }
        }
      }
      animationFrame = window.requestAnimationFrame(draw)
    }

    image.onload = () => {
      if (disposed) return
      ready = true
      startTime = -1
      seenRevision = -1
      lastFrameKey = ''
      lastEntry = null
      transitionFrom = null
      transitionStartedAt = -1
      activeTransitionMs = 0
      animationFrame = window.requestAnimationFrame(draw)
    }
    image.onerror = () => {
      context.clearRect(0, 0, canvas.width, canvas.height)
    }

    return () => {
      disposed = true
      resizeObserver?.disconnect()
      if (animationFrame) window.cancelAnimationFrame(animationFrame)
    }
  }, [avatar, frameTransitionMs, imageUrl, rectX, rectY, rectW, rectH])

  if (!avatar || avatar.enabled === false || !imageUrl) return null

  // Backing store matches the character crop so its aspect ratio drives the
  // element and the sprite is never letterboxed or stretched.
  return (
    <canvas
      ref={canvasRef}
      width={Math.max(1, Math.round(rectW * readPositiveNumber(avatar.scale, 1)))}
      height={Math.max(1, Math.round(rectH * readPositiveNumber(avatar.scale, 1)))}
      className={className}
      title={title}
      aria-label={title || 'AI motion avatar'}
      role="img"
    />
  )
}

