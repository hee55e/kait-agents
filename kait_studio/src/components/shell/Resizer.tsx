import { useState, useCallback, useEffect, useRef, type CSSProperties, type PointerEvent } from 'react'
import clsx from 'clsx'
import { modalBodyStateAttrs } from '../ui/modalBodyState'

/**
 * Resizer Types
 */
type ResizerDirection = 'horizontal' | 'vertical'
type ResizeTarget = 'prev' | 'next' | 'both' | 'none'

interface ResizerProps {
  direction?: ResizerDirection
  onResize?: (delta: number) => void
  onResizeStart?: () => void
  onResizeEnd?: () => void
  className?: string
  style?: CSSProperties
  resizeTarget?: ResizeTarget
  ignoreInteractionBlockers?: boolean
}

const INTERACTION_BLOCKER_SELECTOR = [
  '.modal-overlay',
  '.modal-overlay-blur',
  '.modal-overlay-heavy',
  '.modal-backdrop',
  '.modal-backdrop-heavy',
  '.z-modal',
  '.z-portal',
  '.z-portal-backdrop',
  '[role="dialog"][aria-modal="true"]',
].join(', ')

function hasInteractionBlocker(root: ParentNode | null): boolean {
  if (!root) return false
  if (root instanceof HTMLElement && root.getAttribute(modalBodyStateAttrs.open) === 'true') {
    return true
  }
  return Boolean(root.querySelector(INTERACTION_BLOCKER_SELECTOR))
}

/**
 * Resizer - VSCode 스타일 드래그 리사이즈 핸들
 *
 * @param direction - 'horizontal' (좌우) | 'vertical' (상하)
 * @param onResize - (delta) => void - 드래그 델타값 전달
 * @param className - Add 클래스
 */
function Resizer({
  direction = 'horizontal',
  onResize,
  onResizeStart,
  onResizeEnd,
  className,
  style,
  resizeTarget = 'both',
  ignoreInteractionBlockers = false,
}: ResizerProps) {
  const [isDragging, setIsDragging] = useState(false)
  const [isInteractionBlocked, setIsInteractionBlocked] = useState(false)
  const lastPosRef = useRef<number | null>(null)
  const pendingDeltaRef = useRef<number>(0)
  const frameRef = useRef<number | null>(null)
  const pointerIdRef = useRef<number | null>(null)
  const dragActivatedRef = useRef(false)
  const monitorCleanupRef = useRef<(() => void) | null>(null)
  const resizerRef = useRef<HTMLDivElement>(null)
  const resizeActiveRef = useRef(false)
  const resizeTargetsRef = useRef<HTMLElement[]>([])
  const didNotifyResizeStartRef = useRef(false)
  const RESIZE_START_THRESHOLD = 2
  const effectiveInteractionBlocked = !ignoreInteractionBlockers && isInteractionBlocked

  const notifyResizeStart = useCallback(() => {
    if (didNotifyResizeStartRef.current) return
    didNotifyResizeStartRef.current = true
    onResizeStart?.()
  }, [onResizeStart])

  const notifyResizeEnd = useCallback(() => {
    if (!didNotifyResizeStartRef.current) return
    didNotifyResizeStartRef.current = false
    onResizeEnd?.()
  }, [onResizeEnd])

  const collectResizeTargets = useCallback(() => {
    const resizerEl = resizerRef.current
    if (!resizerEl) return []
    if (resizeTarget === 'none') return []
    const targets: HTMLElement[] = []
    const prev = resizerEl.previousElementSibling
    const next = resizerEl.nextElementSibling
    if ((resizeTarget === 'prev' || resizeTarget === 'both') && prev instanceof HTMLElement) targets.push(prev)
    if ((resizeTarget === 'next' || resizeTarget === 'both') && next instanceof HTMLElement) targets.push(next)
    return targets
  }, [resizeTarget])

  const flushPendingDelta = useCallback(() => {
    frameRef.current = null
    if (!pendingDeltaRef.current) return
    const delta = pendingDeltaRef.current
    pendingDeltaRef.current = 0
    onResize?.(delta)
  }, [onResize])

  const stopDragging = useCallback(() => {
    monitorCleanupRef.current?.()
    if (frameRef.current !== null) {
      cancelAnimationFrame(frameRef.current)
      frameRef.current = null
    }
    if (pendingDeltaRef.current) {
      const delta = pendingDeltaRef.current
      pendingDeltaRef.current = 0
      onResize?.(delta)
    }
    if (pointerIdRef.current !== null) {
      try {
        resizerRef.current?.releasePointerCapture(pointerIdRef.current)
      } catch {
        // Ignore pointer capture errors
      }
    }
    pointerIdRef.current = null
    dragActivatedRef.current = false
    setIsDragging(false)
    lastPosRef.current = null

    if (resizeActiveRef.current) {
      resizeActiveRef.current = false
      resizeTargetsRef.current.forEach((target) => {
        target.removeAttribute('data-resizing')
      })
      resizeTargetsRef.current = []
    }
    notifyResizeEnd()
  }, [notifyResizeEnd, onResize])

  useEffect(() => {
    if (ignoreInteractionBlockers) {
      setIsInteractionBlocked(false)
      return
    }
    if (typeof document === 'undefined') return

    const updateInteractionBlocked = () => {
      setIsInteractionBlocked(hasInteractionBlocker(document.body))
    }

    updateInteractionBlocked()

    const observer = new MutationObserver(() => {
      updateInteractionBlocked()
    })

    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['class', 'role', 'aria-modal', modalBodyStateAttrs.open],
    })

    return () => observer.disconnect()
  }, [ignoreInteractionBlockers])

  useEffect(() => {
    if (!effectiveInteractionBlocked) return
    stopDragging()
  }, [effectiveInteractionBlocked, stopDragging])

  /* 
   * Optimize: Defer heavy state updates until actual movement occurs.
   * This prevents layout thrashing/style recalcs on simple clicks.
   */
  const handlePointerDown = useCallback(
    (e: PointerEvent<HTMLDivElement>) => {
      if (effectiveInteractionBlocked) return
      if (e.button !== 0) return
      e.preventDefault()
      e.stopPropagation()

      const id = e.pointerId
      const startPos = direction === 'horizontal' ? e.clientX : e.clientY

      monitorCleanupRef.current?.()

      // Initialize refs
      pointerIdRef.current = id
      lastPosRef.current = startPos
      pendingDeltaRef.current = 0
      dragActivatedRef.current = false

      // Capture pointer immediately
      try {
        e.currentTarget.setPointerCapture(id)
      } catch {
        // Ignore errors
      }

      // Define optimized pre-drag monitor
      // We only switch to 'isDragging' state (and incur the cost of body styles)
      // if the user actually moves the mouse more than the threshold.
      const initialPos = startPos

      const cleanupMonitor = () => {
        window.removeEventListener('pointermove', onMonitorMove)
        window.removeEventListener('pointerup', onMonitorUp)
        window.removeEventListener('pointercancel', onMonitorUp)
        if (monitorCleanupRef.current === cleanupMonitor) {
          monitorCleanupRef.current = null
        }
      }

      const onMonitorMove = (me: globalThis.PointerEvent) => {
        if (me.pointerId !== id) return
        const current = direction === 'horizontal' ? me.clientX : me.clientY
        const diff = Math.abs(current - initialPos)

        if (diff > RESIZE_START_THRESHOLD && !dragActivatedRef.current) {
          dragActivatedRef.current = true
          notifyResizeStart()
          // Threshold crossed - Activate full drag mode
          // Keep monitor listeners alive until pointerup/cancel so a fast release
          // cannot leave dragging state stuck before effect listeners attach.
          setIsDragging(true)
        }
      }

      const onMonitorUp = (ue: globalThis.PointerEvent) => {
        if (ue.pointerId !== id) return
        const wasDragActivated = dragActivatedRef.current
        cleanupMonitor()
        pointerIdRef.current = null
        dragActivatedRef.current = false
        pendingDeltaRef.current = 0
        lastPosRef.current = null
        try {
          resizerRef.current?.releasePointerCapture(id)
        } catch {
          // Ignore pointer capture release errors.
        }
        // Reset state even if the release happened before drag listeners mounted.
        setIsDragging(false)
        if (wasDragActivated) {
          notifyResizeEnd()
        }
      }

      // Attach lightweight monitor listeners
      window.addEventListener('pointermove', onMonitorMove, { passive: true })
      window.addEventListener('pointerup', onMonitorUp, { passive: true })
      window.addEventListener('pointercancel', onMonitorUp, { passive: true })
      monitorCleanupRef.current = cleanupMonitor
    },
    [direction, effectiveInteractionBlocked, notifyResizeStart, notifyResizeEnd]
  )

  useEffect(() => {
    if (!isDragging) return

    // Initialize Resize attributes immediately as valid drag has started
    const startResizing = () => {
      if (resizeActiveRef.current) return
      resizeActiveRef.current = true
      resizeTargetsRef.current = collectResizeTargets()
      resizeTargetsRef.current.forEach((target) => {
        target.setAttribute('data-resizing', 'true')
      })
    }

    // Start immediately since we deferred entry until threshold
    startResizing()

    const handlePointerMove = (e: globalThis.PointerEvent) => {
      if (pointerIdRef.current !== null && e.pointerId !== pointerIdRef.current) return
      const currentPos = direction === 'horizontal' ? e.clientX : e.clientY

      if (lastPosRef.current !== null) {
        pendingDeltaRef.current += currentPos - lastPosRef.current

        if (frameRef.current === null) {
          frameRef.current = requestAnimationFrame(flushPendingDelta)
        }
      }
      lastPosRef.current = currentPos
    }

    window.addEventListener('pointermove', handlePointerMove, { passive: true })
    window.addEventListener('pointerup', stopDragging, { passive: true })
    window.addEventListener('pointercancel', stopDragging, { passive: true })
    window.addEventListener('blur', stopDragging)

    // Apply global styles only during active drag
    document.body.style.userSelect = 'none'
    document.body.style.cursor = direction === 'horizontal' ? 'col-resize' : 'row-resize'

    return () => {
      window.removeEventListener('pointermove', handlePointerMove)
      window.removeEventListener('pointerup', stopDragging)
      window.removeEventListener('pointercancel', stopDragging)
      window.removeEventListener('blur', stopDragging)
      document.body.style.userSelect = ''
      document.body.style.cursor = ''

      // Ensure cleanup if component unmounts while dragging
      if (resizeActiveRef.current) {
        resizeActiveRef.current = false
        resizeTargetsRef.current.forEach((target) => {
          target.removeAttribute('data-resizing')
        })
        resizeTargetsRef.current = []
      }
      notifyResizeEnd()
    }
  }, [isDragging, direction, flushPendingDelta, collectResizeTargets, stopDragging])

  return (
    <div
      ref={resizerRef}
      onPointerDown={handlePointerDown}
      data-state={isDragging ? 'dragging' : undefined}
      style={style}
      className={clsx(
        'resizer',
        direction === 'horizontal' ? 'resizer--horizontal' : 'resizer--vertical',
        isDragging && 'resizer--active',
        effectiveInteractionBlocked && 'resizer--blocked',
        className
      )}
    />
  )
}

export default Resizer
