import { useCallback, useLayoutEffect, useRef, useState, type RefCallback } from 'react'

interface UseBottomOverlayInsetOptions {
  enabled?: boolean
  /**
   * When false, the hook measures and reports overlay height without updating
   * React state. Use this for large parents where overlay measurement should
   * not re-render the whole chat surface.
   */
  stateful?: boolean
  onHeightChange?: (height: number) => void
  /**
   * Defer the first DOM measurement to the next animation frame. This keeps
   * canvas-hosted chat surfaces from forcing synchronous layout during the
   * interaction frame that reveals a heavy bottom overlay.
   */
  deferInitialMeasure?: boolean
  /**
   * Preserve the legacy imperative re-apply behavior for surfaces that need an
   * unchanged measurement callback after remount/re-render. Hot chat panel
   * paths can disable this so ResizeObserver duplicate payloads do not trigger
   * extra container reads and scroll recovery work.
   */
  notifyOnUnchangedHeight?: boolean
}

export const MAX_BOTTOM_OVERLAY_SCROLL_INSET_PX = 192
export const MIN_BOTTOM_OVERLAY_REMAINING_VIEWPORT_PX = 96

interface ResolveBottomOverlayScrollInsetOptions {
  /**
   * Optional product-surface cap. Pass null when the visible chrome itself is
   * the owner and the scroll surface must reserve the full measured height.
   */
  maxInset?: number | null
  /**
   * Keeps pathological/tiny viewport states from letting bottom chrome consume
   * the entire scroll viewport. Normal full-height chat surfaces never hit this.
   */
  minViewportRemainder?: number
}

export function resolveBottomOverlayScrollInset(
  height: number,
  container?: HTMLElement | null,
  options: ResolveBottomOverlayScrollInsetOptions = {}
): number {
  const measuredHeight = Number.isFinite(height) ? Math.max(0, Math.ceil(height)) : 0
  const cappedHeight = typeof options.maxInset === 'number'
    ? Math.min(measuredHeight, Math.max(0, Math.ceil(options.maxInset)))
    : measuredHeight

  const minViewportRemainder = options.minViewportRemainder ?? MIN_BOTTOM_OVERLAY_REMAINING_VIEWPORT_PX
  const containerHeight = container?.clientHeight || 0
  if (!container || containerHeight <= 0 || !Number.isFinite(minViewportRemainder)) {
    return cappedHeight
  }

  const viewportBound = Math.max(0, Math.floor(containerHeight) - Math.max(0, Math.ceil(minViewportRemainder)))
  return Math.min(cappedHeight, viewportBound)
}

export interface BottomOverlayInsetState {
  overlayRef: RefCallback<HTMLDivElement>
  overlayHeight: number
}

function readOverlayHeight(node: HTMLElement): number {
  return Math.ceil(node.getBoundingClientRect().height)
}

function extractResizeObserverHeight(entry: ResizeObserverEntry | undefined): number | null {
  if (!entry) return null
  const borderBoxSize = entry.borderBoxSize
  const firstBorderBoxSize = Array.isArray(borderBoxSize) ? borderBoxSize[0] : borderBoxSize
  if (firstBorderBoxSize && Number.isFinite(firstBorderBoxSize.blockSize)) {
    return Math.ceil(firstBorderBoxSize.blockSize)
  }
  if (entry.contentRect && Number.isFinite(entry.contentRect.height)) {
    return Math.ceil(entry.contentRect.height)
  }
  return null
}

export function useBottomOverlayInset(
  options: UseBottomOverlayInsetOptions = {}
): BottomOverlayInsetState {
  const {
    enabled = true,
    stateful = true,
    onHeightChange,
    deferInitialMeasure = false,
    notifyOnUnchangedHeight = true,
  } = options
  const overlayNodeRef = useRef<HTMLDivElement | null>(null)
  const bindingCleanupRef = useRef<() => void>(() => {})
  const bindingSignatureRef = useRef('')
  const onHeightChangeRef = useRef(onHeightChange)
  const lastMeasuredHeightRef = useRef(0)
  const enabledRef = useRef(enabled)
  const statefulRef = useRef(stateful)
  const deferInitialMeasureRef = useRef(deferInitialMeasure)
  const notifyOnUnchangedHeightRef = useRef(notifyOnUnchangedHeight)
  const [overlayHeight, setOverlayHeight] = useState(0)

  onHeightChangeRef.current = onHeightChange
  enabledRef.current = enabled
  statefulRef.current = stateful
  deferInitialMeasureRef.current = deferInitialMeasure
  notifyOnUnchangedHeightRef.current = notifyOnUnchangedHeight

  const commitHeight = useCallback((nextHeight: number, forceNotify = false): void => {
    const changed = lastMeasuredHeightRef.current !== nextHeight
    lastMeasuredHeightRef.current = nextHeight

    if (changed || forceNotify || notifyOnUnchangedHeightRef.current) {
      onHeightChangeRef.current?.(nextHeight)
    }

    if (!statefulRef.current) return
    setOverlayHeight((current) => (current === nextHeight ? current : nextHeight))
  }, [])

  const bindOverlayNode = useCallback((node: HTMLDivElement): void => {
    const bindingSignature = [
      enabledRef.current,
      statefulRef.current,
      deferInitialMeasureRef.current,
      notifyOnUnchangedHeightRef.current,
    ].join(':')
    bindingSignatureRef.current = bindingSignature

    if (!enabledRef.current) {
      commitHeight(0, true)
      return
    }

    let frameId: number | null = null
    let scheduledMeasuredHeight: number | null = null
    let forceNextNotification = true

    const commitMeasure = (measuredHeight: number | null = null) => {
      if (overlayNodeRef.current !== node) return
      const nextHeight = measuredHeight ?? readOverlayHeight(node)
      commitHeight(nextHeight, forceNextNotification)
      forceNextNotification = false
    }

    const scheduleMeasure = (measuredHeight: number | null = null) => {
      scheduledMeasuredHeight = measuredHeight
      if (frameId !== null) return
      frameId = window.requestAnimationFrame(() => {
        frameId = null
        const nextMeasuredHeight = scheduledMeasuredHeight
        scheduledMeasuredHeight = null
        commitMeasure(nextMeasuredHeight)
      })
    }

    if (deferInitialMeasureRef.current) {
      scheduleMeasure()
    } else {
      commitMeasure()
    }

    const resizeObserver =
      typeof ResizeObserver !== 'undefined'
        ? new ResizeObserver((entries) => {
            scheduleMeasure(extractResizeObserverHeight(entries[0]))
          })
        : null
    const scheduleWindowMeasure = () => scheduleMeasure()

    resizeObserver?.observe(node)
    window.addEventListener('resize', scheduleWindowMeasure)
    window.visualViewport?.addEventListener('resize', scheduleWindowMeasure)

    bindingCleanupRef.current = () => {
      if (frameId !== null) {
        cancelAnimationFrame(frameId)
      }
      resizeObserver?.disconnect()
      window.removeEventListener('resize', scheduleWindowMeasure)
      window.visualViewport?.removeEventListener('resize', scheduleWindowMeasure)
    }
  }, [commitHeight])

  const overlayRef = useCallback<RefCallback<HTMLDivElement>>((node) => {
    if (overlayNodeRef.current === node) return

    bindingCleanupRef.current()
    bindingCleanupRef.current = () => {}
    bindingSignatureRef.current = ''
    overlayNodeRef.current = node

    if (node) {
      bindOverlayNode(node)
    }
  }, [bindOverlayNode])

  useLayoutEffect(() => {
    const node = overlayNodeRef.current
    const nextBindingSignature = [
      enabled,
      stateful,
      deferInitialMeasure,
      notifyOnUnchangedHeight,
    ].join(':')

    if (!node) {
      if (!enabled) commitHeight(0, true)
      return
    }
    if (bindingSignatureRef.current === nextBindingSignature) return

    bindingCleanupRef.current()
    bindingCleanupRef.current = () => {}
    bindOverlayNode(node)
  }, [bindOverlayNode, commitHeight, deferInitialMeasure, enabled, notifyOnUnchangedHeight, stateful])

  useLayoutEffect(() => () => {
    bindingCleanupRef.current()
    bindingCleanupRef.current = () => {}
    overlayNodeRef.current = null
  }, [])

  return {
    overlayRef,
    overlayHeight,
  }
}
