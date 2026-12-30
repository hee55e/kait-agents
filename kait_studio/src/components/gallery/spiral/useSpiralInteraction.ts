import { useCallback, useEffect, useMemo, useRef } from 'react'
import {
  SPIRAL_AUTO_ROTATE_DEG_PER_SEC,
  SPIRAL_CLICK_DRAG_THRESHOLD_PX,
  SPIRAL_DRAG_DEG_PER_PX,
  SPIRAL_INERTIA_DECAY_PER_SEC,
  SPIRAL_MIN_INERTIA_DEG_PER_SEC,
  SPIRAL_SNAP_EASE_PER_SEC,
  SPIRAL_WHEEL_DEG_PER_DELTA,
  clampSpiralRotation,
  getSpiralSnapRotation,
} from './spiralMath'

interface SpiralInteractionOptions {
  itemCount: number
  stepDeg: number
  autoRotate: boolean
  onFrame: (rotationDeg: number) => void
}

export interface SpiralInteraction {
  rotationRef: React.MutableRefObject<number>
  isDraggingRef: React.MutableRefObject<boolean>
  stageRef: React.RefObject<HTMLDivElement | null>
  stageHandlers: {
    onPointerDown: (event: React.PointerEvent<HTMLDivElement>) => void
    onPointerMove: (event: React.PointerEvent<HTMLDivElement>) => void
    onPointerUp: (event: React.PointerEvent<HTMLDivElement>) => void
    onPointerCancel: (event: React.PointerEvent<HTMLDivElement>) => void
    onPointerLeave: (event: React.PointerEvent<HTMLDivElement>) => void
  }
  snapToIndex: (index: number) => void
  consumeDragClick: () => boolean
  requestFrame: () => void
}

// Rotation lives in refs and renders imperatively through onFrame; the rAF loop
// only runs while there is motion (drag, inertia, snap, auto-rotate) so an idle
// spiral costs nothing.
export function useSpiralInteraction(options: SpiralInteractionOptions): SpiralInteraction {
  const { itemCount, stepDeg, autoRotate, onFrame } = options

  const rotationRef = useRef(0)
  const velocityRef = useRef(0)
  const snapTargetRef = useRef<number | null>(null)
  const draggingRef = useRef(false)
  const capturedRef = useRef(false)
  const dragMovedRef = useRef(0)
  const dragWasDragRef = useRef(false)
  const lastPointerXRef = useRef(0)
  const lastPointerTsRef = useRef(0)
  const autoRotateDirRef = useRef(-1)
  const rafRef = useRef<number | null>(null)
  const lastFrameTsRef = useRef(0)
  const stageRef = useRef<HTMLDivElement>(null)

  const itemCountRef = useRef(itemCount)
  const stepDegRef = useRef(stepDeg)
  const autoRotateRef = useRef(autoRotate)
  const onFrameRef = useRef(onFrame)
  itemCountRef.current = itemCount
  stepDegRef.current = stepDeg
  autoRotateRef.current = autoRotate
  onFrameRef.current = onFrame

  const clampRotation = useCallback((value: number) => (
    clampSpiralRotation(value, itemCountRef.current, stepDegRef.current)
  ), [])

  const stopFrameLoop = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
  }, [])

  const ensureFrameLoop = useCallback(() => {
    if (rafRef.current !== null) return
    lastFrameTsRef.current = 0

    const tick = (ts: number) => {
      const dtSec = lastFrameTsRef.current === 0
        ? 1 / 60
        : Math.min((ts - lastFrameTsRef.current) / 1000, 0.05)
      lastFrameTsRef.current = ts

      let active = false

      if (draggingRef.current) {
        active = true
      } else if (snapTargetRef.current !== null) {
        const target = snapTargetRef.current
        const next = rotationRef.current + (target - rotationRef.current) * Math.min(1, dtSec * SPIRAL_SNAP_EASE_PER_SEC)
        if (Math.abs(target - next) < 0.05) {
          rotationRef.current = target
          snapTargetRef.current = null
        } else {
          rotationRef.current = next
          active = true
        }
      } else if (Math.abs(velocityRef.current) > SPIRAL_MIN_INERTIA_DEG_PER_SEC) {
        const before = rotationRef.current
        rotationRef.current = clampRotation(before + velocityRef.current * dtSec)
        if (rotationRef.current === before) {
          velocityRef.current = 0
        } else {
          velocityRef.current *= Math.exp(-SPIRAL_INERTIA_DECAY_PER_SEC * dtSec)
          active = true
        }
      } else if (autoRotateRef.current && itemCountRef.current > 1) {
        velocityRef.current = 0
        const drift = autoRotateDirRef.current * SPIRAL_AUTO_ROTATE_DEG_PER_SEC * dtSec
        const next = clampRotation(rotationRef.current + drift)
        if (next === rotationRef.current) {
          autoRotateDirRef.current *= -1
        } else {
          rotationRef.current = next
        }
        active = true
      }

      onFrameRef.current(rotationRef.current)

      if (active) {
        rafRef.current = requestAnimationFrame(tick)
      } else {
        rafRef.current = null
      }
    }

    rafRef.current = requestAnimationFrame(tick)
  }, [clampRotation])

  const onPointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 && event.pointerType === 'mouse') return
    draggingRef.current = true
    capturedRef.current = false
    dragMovedRef.current = 0
    dragWasDragRef.current = false
    velocityRef.current = 0
    snapTargetRef.current = null
    lastPointerXRef.current = event.clientX
    lastPointerTsRef.current = event.timeStamp
    event.currentTarget.classList.add('is-dragging')
    ensureFrameLoop()
  }, [ensureFrameLoop])

  const onPointerMove = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return
    const dxPx = event.clientX - lastPointerXRef.current
    const dtSec = Math.max((event.timeStamp - lastPointerTsRef.current) / 1000, 1 / 240)
    lastPointerXRef.current = event.clientX
    lastPointerTsRef.current = event.timeStamp

    dragMovedRef.current += Math.abs(dxPx)
    if (dragMovedRef.current > SPIRAL_CLICK_DRAG_THRESHOLD_PX) {
      dragWasDragRef.current = true
      // 캡처를 임계값 이후로 미룬다. pointerdown에서 즉시 캡처하면 click 이벤트가
      // 카드가 아니라 스테이지로 재타게팅되어 카드 선택이 불가능해진다.
      if (!capturedRef.current) {
        capturedRef.current = true
        try {
          event.currentTarget.setPointerCapture(event.pointerId)
        } catch {
          // pointer may already be released (synthetic events, stylus lift)
        }
      }
    }

    const deltaDeg = dxPx * SPIRAL_DRAG_DEG_PER_PX
    rotationRef.current = clampRotation(rotationRef.current + deltaDeg)
    velocityRef.current = deltaDeg / dtSec
  }, [clampRotation])

  const endDrag = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return
    draggingRef.current = false
    capturedRef.current = false
    event.currentTarget.classList.remove('is-dragging')
    ensureFrameLoop()
  }, [ensureFrameLoop])

  const onPointerLeave = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    // 캡처 전에 포인터가 스테이지를 벗어나면 pointerup을 받을 수 없으므로 여기서 정리한다.
    if (!capturedRef.current) endDrag(event)
  }, [endDrag])

  const snapToIndex = useCallback((index: number) => {
    velocityRef.current = 0
    snapTargetRef.current = clampRotation(getSpiralSnapRotation(index, stepDegRef.current))
    ensureFrameLoop()
  }, [clampRotation, ensureFrameLoop])

  const consumeDragClick = useCallback(() => {
    const wasDrag = dragWasDragRef.current
    dragWasDragRef.current = false
    return wasDrag
  }, [])

  const requestFrame = useCallback(() => {
    rotationRef.current = clampRotation(rotationRef.current)
    onFrameRef.current(rotationRef.current)
  }, [clampRotation])

  useEffect(() => {
    const stage = stageRef.current
    if (!stage) return
    // React attaches wheel listeners passively; a manual non-passive listener is
    // required so the spiral can consume scroll instead of the page.
    const onWheel = (event: WheelEvent) => {
      event.preventDefault()
      snapTargetRef.current = null
      rotationRef.current = clampRotation(rotationRef.current - event.deltaY * SPIRAL_WHEEL_DEG_PER_DELTA)
      velocityRef.current = 0
      ensureFrameLoop()
    }
    stage.addEventListener('wheel', onWheel, { passive: false })
    return () => stage.removeEventListener('wheel', onWheel)
  }, [clampRotation, ensureFrameLoop])

  useEffect(() => {
    if (autoRotate) ensureFrameLoop()
  }, [autoRotate, ensureFrameLoop])

  useEffect(() => {
    requestFrame()
  }, [itemCount, requestFrame])

  useEffect(() => stopFrameLoop, [stopFrameLoop])

  const stageHandlers = useMemo(() => ({
    onPointerDown,
    onPointerMove,
    onPointerUp: endDrag,
    onPointerCancel: endDrag,
    onPointerLeave,
  }), [endDrag, onPointerDown, onPointerLeave, onPointerMove])

  return {
    rotationRef,
    isDraggingRef: draggingRef,
    stageRef,
    stageHandlers,
    snapToIndex,
    consumeDragClick,
    requestFrame,
  }
}
