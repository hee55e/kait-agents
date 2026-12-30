import { useCallback, useEffect, useRef, type MutableRefObject } from 'react'

const MOBILE_SELECTION_AUTOSCROLL_EDGE_PX = 72
const MOBILE_SELECTION_AUTOSCROLL_MIN_STEP_PX = 8
const MOBILE_SELECTION_AUTOSCROLL_MAX_STEP_PX = 28

const getElementFromNode = (node: Node | null): Element | null => {
  if (!node) return null
  if (node.nodeType === Node.ELEMENT_NODE) {
    return node as Element
  }
  return node.parentElement
}

const hasActiveSelectionInside = (container: HTMLElement | null): boolean => {
  if (!container || typeof window === 'undefined' || typeof window.getSelection !== 'function') {
    return false
  }

  const selection = window.getSelection()
  if (!selection || selection.isCollapsed || String(selection).trim().length === 0) {
    return false
  }

  const anchorElement = getElementFromNode(selection.anchorNode)
  const focusElement = getElementFromNode(selection.focusNode)
  return Boolean(
    (anchorElement && container.contains(anchorElement)) ||
    (focusElement && container.contains(focusElement))
  )
}

const canScrollSelectionSurface = (container: HTMLElement, direction: -1 | 1): boolean => {
  if (direction < 0) {
    return container.scrollTop > 0
  }
  return container.scrollTop + container.clientHeight < container.scrollHeight - 1
}

const computeSelectionAutoscrollDelta = (touchClientY: number, rect: DOMRect): number => {
  const upperEdge = rect.top + MOBILE_SELECTION_AUTOSCROLL_EDGE_PX
  const lowerEdge = rect.bottom - MOBILE_SELECTION_AUTOSCROLL_EDGE_PX

  if (touchClientY < upperEdge) {
    const ratio = (upperEdge - touchClientY) / MOBILE_SELECTION_AUTOSCROLL_EDGE_PX
    return -Math.min(
      MOBILE_SELECTION_AUTOSCROLL_MAX_STEP_PX,
      Math.max(MOBILE_SELECTION_AUTOSCROLL_MIN_STEP_PX, Math.round(ratio * MOBILE_SELECTION_AUTOSCROLL_MAX_STEP_PX))
    )
  }

  if (touchClientY > lowerEdge) {
    const ratio = (touchClientY - lowerEdge) / MOBILE_SELECTION_AUTOSCROLL_EDGE_PX
    return Math.min(
      MOBILE_SELECTION_AUTOSCROLL_MAX_STEP_PX,
      Math.max(MOBILE_SELECTION_AUTOSCROLL_MIN_STEP_PX, Math.round(ratio * MOBILE_SELECTION_AUTOSCROLL_MAX_STEP_PX))
    )
  }

  return 0
}

const isTouchNearSelectionAutoscrollEdge = (touchClientY: number, rect: DOMRect): boolean => {
  return touchClientY < rect.top + MOBILE_SELECTION_AUTOSCROLL_EDGE_PX || touchClientY > rect.bottom - MOBILE_SELECTION_AUTOSCROLL_EDGE_PX
}

const resolveSelectionAutoscrollDirection = (delta: number): -1 | 1 | null => {
  if (delta < 0) return -1
  if (delta > 0) return 1
  return null
}

const stopEventDefaultIfPossible = (event: TouchEvent): void => {
  if (event.cancelable) {
    event.preventDefault()
  }
}

const getPrimaryTouch = (event: TouchEvent): Touch | null => {
  return event.touches[0] || event.changedTouches[0] || null
}

const isNodeInsideContainer = (target: EventTarget | null, container: HTMLElement | null): boolean => {
  return Boolean(container && target instanceof Node && container.contains(target))
}

const clearSelectionAutoscrollFrame = (frameRef: MutableRefObject<number | null>): void => {
  if (frameRef.current !== null) {
    window.cancelAnimationFrame(frameRef.current)
    frameRef.current = null
  }
}

const resetSelectionAutoscrollState = (
  activeRef: MutableRefObject<boolean>,
  touchYRef: MutableRefObject<number | null>,
  frameRef: MutableRefObject<number | null>,
): void => {
  activeRef.current = false
  touchYRef.current = null
  clearSelectionAutoscrollFrame(frameRef)
}

const scheduleSelectionAutoscrollFrame = (
  frameRef: MutableRefObject<number | null>,
  callback: () => void,
): void => {
  if (frameRef.current !== null) return
  frameRef.current = window.requestAnimationFrame(() => {
    frameRef.current = null
    callback()
  })
}

const scrollSelectionSurfaceByDelta = (container: HTMLElement, delta: number): boolean => {
  const previousScrollTop = container.scrollTop
  container.scrollTop += delta
  return container.scrollTop !== previousScrollTop
}

const shouldPreventOuterSelectionDrag = (
  container: HTMLElement,
  touchClientY: number,
  delta: number,
  eventTarget: EventTarget | null,
): boolean => {
  if (!hasActiveSelectionInside(container)) return false

  const targetInsideSelectionSurface = isNodeInsideContainer(eventTarget, container)
  if (!targetInsideSelectionSurface) return true

  const direction = resolveSelectionAutoscrollDirection(delta)
  if (!direction) return false
  const rect = container.getBoundingClientRect()
  if (!isTouchNearSelectionAutoscrollEdge(touchClientY, rect)) return false
  return canScrollSelectionSurface(container, direction)
}

const hasSelectionAutoscrollTarget = (container: HTMLElement | null, touchClientY: number | null): container is HTMLElement => {
  return Boolean(container && touchClientY != null && hasActiveSelectionInside(container))
}

const getSelectionAutoscrollDeltaForSurface = (container: HTMLElement, touchClientY: number): number => {
  return computeSelectionAutoscrollDelta(touchClientY, container.getBoundingClientRect())
}

const shouldKeepSelectionAutoscrolling = (container: HTMLElement, touchClientY: number | null, touchActive: boolean): boolean => {
  if (!touchActive || touchClientY == null) return false
  if (!hasActiveSelectionInside(container)) return false
  const delta = getSelectionAutoscrollDeltaForSurface(container, touchClientY)
  const direction = resolveSelectionAutoscrollDirection(delta)
  if (!direction) return false
  return canScrollSelectionSurface(container, direction)
}

const maybeStopSelectionAutoscroll = (
  container: HTMLElement | null,
  touchClientY: number | null,
  touchActive: boolean,
  frameRef: MutableRefObject<number | null>,
): boolean => {
  if (!container || shouldKeepSelectionAutoscrolling(container, touchClientY, touchActive)) {
    return false
  }
  clearSelectionAutoscrollFrame(frameRef)
  return true
}

interface UseChatMiniMobileTextSelectionOptions {
  enabled: boolean
  scrollContainerRef: MutableRefObject<HTMLDivElement | null>
}

export function useChatMiniMobileTextSelection({
  enabled,
  scrollContainerRef,
}: UseChatMiniMobileTextSelectionOptions): void {
  const mobileSelectionTouchActiveRef = useRef(false)
  const mobileSelectionTouchClientYRef = useRef<number | null>(null)
  const mobileSelectionAutoscrollFrameRef = useRef<number | null>(null)

  const stopMobileSelectionAutoscroll = useCallback(() => {
    resetSelectionAutoscrollState(
      mobileSelectionTouchActiveRef,
      mobileSelectionTouchClientYRef,
      mobileSelectionAutoscrollFrameRef,
    )
  }, [])

  const driveMobileSelectionAutoscroll = useCallback(() => {
    const container = scrollContainerRef.current
    const touchClientY = mobileSelectionTouchClientYRef.current

    if (!container) {
      stopMobileSelectionAutoscroll()
      return
    }

    if (touchClientY == null || !hasSelectionAutoscrollTarget(container, touchClientY)) {
      stopMobileSelectionAutoscroll()
      return
    }

    const delta = getSelectionAutoscrollDeltaForSurface(container, touchClientY)
    const direction = resolveSelectionAutoscrollDirection(delta)

    if (!direction || !canScrollSelectionSurface(container, direction)) {
      maybeStopSelectionAutoscroll(
        container,
        touchClientY,
        mobileSelectionTouchActiveRef.current,
        mobileSelectionAutoscrollFrameRef,
      )
      return
    }

    const didScroll = scrollSelectionSurfaceByDelta(container, delta)

    if (!didScroll) {
      maybeStopSelectionAutoscroll(
        container,
        touchClientY,
        mobileSelectionTouchActiveRef.current,
        mobileSelectionAutoscrollFrameRef,
      )
      return
    }

    if (shouldKeepSelectionAutoscrolling(container, touchClientY, mobileSelectionTouchActiveRef.current)) {
      scheduleSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef, driveMobileSelectionAutoscroll)
      return
    }

    maybeStopSelectionAutoscroll(
      container,
      touchClientY,
      mobileSelectionTouchActiveRef.current,
      mobileSelectionAutoscrollFrameRef,
    )
  }, [scrollContainerRef, stopMobileSelectionAutoscroll])

  useEffect(() => {
    if (!enabled || typeof document === 'undefined') {
      stopMobileSelectionAutoscroll()
      return
    }

    const touchMoveOptions = { passive: false, capture: true } as const
    const touchStartOptions = { passive: true, capture: true } as const

    const handleSelectionChange = () => {
      const container = scrollContainerRef.current
      if (!hasActiveSelectionInside(container)) {
        clearSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef)
        return
      }
      scheduleSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef, driveMobileSelectionAutoscroll)
    }

    const handleTouchStart = (event: TouchEvent) => {
      const container = scrollContainerRef.current
      const touch = getPrimaryTouch(event)

      mobileSelectionTouchActiveRef.current = isNodeInsideContainer(event.target, container)
      mobileSelectionTouchClientYRef.current = touch?.clientY ?? null

      if (!container || !mobileSelectionTouchActiveRef.current) return
      if (!hasActiveSelectionInside(container)) return

      scheduleSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef, driveMobileSelectionAutoscroll)
    }

    const handleTouchMove = (event: TouchEvent) => {
      const container = scrollContainerRef.current
      const touch = getPrimaryTouch(event)

      if (!container || !touch) return

      if (!mobileSelectionTouchActiveRef.current) {
        mobileSelectionTouchActiveRef.current = isNodeInsideContainer(event.target, container)
      }
      if (!mobileSelectionTouchActiveRef.current) return

      mobileSelectionTouchClientYRef.current = touch.clientY

      if (!hasActiveSelectionInside(container)) {
        clearSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef)
        return
      }

      const delta = getSelectionAutoscrollDeltaForSurface(container, touch.clientY)
      if (shouldPreventOuterSelectionDrag(container, touch.clientY, delta, event.target)) {
        stopEventDefaultIfPossible(event)
      }

      scheduleSelectionAutoscrollFrame(mobileSelectionAutoscrollFrameRef, driveMobileSelectionAutoscroll)
    }

    const handleTouchEnd = () => {
      stopMobileSelectionAutoscroll()
    }

    document.addEventListener('selectionchange', handleSelectionChange)
    document.addEventListener('touchstart', handleTouchStart, touchStartOptions)
    document.addEventListener('touchmove', handleTouchMove, touchMoveOptions)
    document.addEventListener('touchend', handleTouchEnd, true)
    document.addEventListener('touchcancel', handleTouchEnd, true)

    return () => {
      document.removeEventListener('selectionchange', handleSelectionChange)
      document.removeEventListener('touchstart', handleTouchStart, touchStartOptions)
      document.removeEventListener('touchmove', handleTouchMove, touchMoveOptions)
      document.removeEventListener('touchend', handleTouchEnd, true)
      document.removeEventListener('touchcancel', handleTouchEnd, true)
      stopMobileSelectionAutoscroll()
    }
  }, [driveMobileSelectionAutoscroll, enabled, scrollContainerRef, stopMobileSelectionAutoscroll])
}
