import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
} from 'react'
import { createPortal } from 'react-dom'

import UniversalViewport from './UniversalViewport'
import { useGlobalViewportSurfaceContext } from './GlobalViewportSurfaceContext'
import { hasSidebarViewDrag } from '../sidebar/sidebarViewDrag'

interface SurfaceBounds {
  left: number
  top: number
  width: number
  height: number
}

export interface PersistentGlobalViewportSurfaceProps {
  viewportPanelOpen: boolean
  chatFullOpen: boolean
}

const MIN_SURFACE_WIDTH = 320
const MIN_SURFACE_HEIGHT = 240
const FALLBACK_SIZE = {
  width: 640,
  height: 480,
}

const sameBounds = (left: SurfaceBounds | null, right: SurfaceBounds | null): boolean => (
  left === right
  || Boolean(
    left
    && right
    && left.left === right.left
    && left.top === right.top
    && left.width === right.width
    && left.height === right.height,
  )
)

const readUsableBounds = (node: HTMLElement | null): SurfaceBounds | null => {
  if (!node) return null
  const rect = node.getBoundingClientRect()
  if (
    !Number.isFinite(rect.left)
    || !Number.isFinite(rect.top)
    || !Number.isFinite(rect.width)
    || !Number.isFinite(rect.height)
    || rect.width <= 0
    || rect.height <= 0
  ) {
    return null
  }
  return {
    left: rect.left,
    top: rect.top,
    width: rect.width,
    height: rect.height,
  }
}

const applyBoundsToSurface = (surface: HTMLDivElement | null, bounds: SurfaceBounds | null): void => {
  if (!surface || !bounds) return
  surface.style.left = `${bounds.left}px`
  surface.style.top = `${bounds.top}px`
  surface.style.width = `${bounds.width}px`
  surface.style.height = `${bounds.height}px`
}

const PersistentGlobalViewportSurface = memo(function PersistentGlobalViewportSurface({
  viewportPanelOpen,
  chatFullOpen,
}: PersistentGlobalViewportSurfaceProps) {
  const surfaceContext = useGlobalViewportSurfaceContext()
  const shellPortalRoot = surfaceContext?.shellPortalRoot ?? null
  const activeHost = chatFullOpen
    ? surfaceContext?.chatFullHost ?? null
    : viewportPanelOpen
      ? surfaceContext?.dockHost ?? null
      : null
  const [visibleBounds, setVisibleBounds] = useState<SurfaceBounds | null>(null)
  const lastPositiveSizeRef = useRef(FALLBACK_SIZE)
  const frameRef = useRef<number | null>(null)

  const surfaceRef = useRef<HTMLDivElement>(null)
  const [sidebarDragging, setSidebarDragging] = useState(false)

  useEffect(() => {
    // Arm an overlay before entering an iframe/Electron guest: those documents
    // cannot bubble their drag events to the Studio viewport owner.
    const onStart = (event: DragEvent) => {
      if (hasSidebarViewDrag(event.dataTransfer)) setSidebarDragging(true)
    }
    const reset = () => setSidebarDragging(false)
    document.addEventListener('dragstart', onStart)
    document.addEventListener('dragend', reset, true)
    document.addEventListener('drop', reset, true)
    window.addEventListener('blur', reset)
    return () => {
      document.removeEventListener('dragstart', onStart)
      document.removeEventListener('dragend', reset, true)
      document.removeEventListener('drop', reset, true)
      window.removeEventListener('blur', reset)
    }
  }, [])

  const syncBounds = useCallback(() => {
    const nextBounds = readUsableBounds(activeHost)
    // Geometry is an imperative projection contract: update the portaled layer
    // inside the observer delivery, then mirror it into React state. Waiting for
    // a React commit can expose the previous bounds for one paint.
    applyBoundsToSurface(surfaceRef.current, nextBounds)
    if (nextBounds) {
      lastPositiveSizeRef.current = {
        width: nextBounds.width,
        height: nextBounds.height,
      }
    }
    setVisibleBounds((current) => sameBounds(current, nextBounds) ? current : nextBounds)
  }, [activeHost])

  const scheduleSyncBounds = useCallback(() => {
    if (frameRef.current !== null) return
    frameRef.current = window.requestAnimationFrame(() => {
      frameRef.current = null
      syncBounds()
    })
  }, [syncBounds])

  useLayoutEffect(() => {
    if (frameRef.current !== null) {
      window.cancelAnimationFrame(frameRef.current)
      frameRef.current = null
    }

    // Measure a newly selected host in the same commit. Deferring the first
    // read can leave a stale parking-frame callback holding the surface offscreen.
    syncBounds()
    if (!activeHost) return

    // ResizeObserver delivers after layout and before paint. Mirror the host in
    // that delivery so the body-level surface cannot paint one frame with the
    // previous panel bounds and overlap its newly positioned neighbor.
    const resizeObserver = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(syncBounds)
    resizeObserver?.observe(activeHost)

    const mutationObserver = typeof MutationObserver === 'undefined'
      ? null
      : new MutationObserver(scheduleSyncBounds)
    mutationObserver?.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-layout-resizing'],
    })

    window.addEventListener('resize', scheduleSyncBounds, { passive: true })
    window.addEventListener('scroll', scheduleSyncBounds, { passive: true, capture: true })

    return () => {
      resizeObserver?.disconnect()
      mutationObserver?.disconnect()
      window.removeEventListener('resize', scheduleSyncBounds)
      window.removeEventListener('scroll', scheduleSyncBounds, { capture: true })
      if (frameRef.current !== null) {
        window.cancelAnimationFrame(frameRef.current)
        frameRef.current = null
      }
    }
  }, [activeHost, scheduleSyncBounds, syncBounds])

  const isVisible = visibleBounds !== null
  const blockingSurfaceOpen = Boolean(surfaceContext?.blockingSurfaceOpen)
  const surfaceExposed = isVisible && !blockingSurfaceOpen
  const surfaceMode = chatFullOpen ? 'chat-full' : 'dock'
  const parkingSize = lastPositiveSizeRef.current
  const bounds = visibleBounds ?? {
    left: -12000,
    top: 0,
    width: Math.max(MIN_SURFACE_WIDTH, parkingSize.width),
    height: Math.max(MIN_SURFACE_HEIGHT, parkingSize.height),
  }
  const interactionBlocked = !surfaceExposed
  // Keep the browser presentation attached while blocking modals are open.
  // Electron guest frames can stall under display:none or visibility:hidden;
  // opacity removes the visual leak without destroying the retained surface.
  const style: CSSProperties = {
    left: `${bounds.left}px`,
    top: `${bounds.top}px`,
    width: `${bounds.width}px`,
    height: `${bounds.height}px`,
    opacity: surfaceExposed ? 1 : 0,
    pointerEvents: interactionBlocked ? 'none' : 'auto',
  }

  const surface = (
    <div
      ref={surfaceRef}
      className={`global-viewport-surface global-viewport-surface--${surfaceMode} ${isVisible ? 'global-viewport-surface--visible' : 'global-viewport-surface--parked'}`}
      style={style}
      aria-hidden={!surfaceExposed || undefined}
      inert={!surfaceExposed || undefined}
      data-global-viewport-surface={surfaceMode}
      data-global-viewport-surface-state={isVisible ? 'visible' : 'parked'}
      data-global-viewport-interaction={interactionBlocked ? 'blocked' : 'enabled'}
    >
      <UniversalViewport hideFullscreenButton={chatFullOpen} />
      {!chatFullOpen && (
        <div
          ref={surfaceContext?.registerDockOverlayHost}
          data-dock-overlay-host
          data-sidebar-drop-active={sidebarDragging || undefined}
          style={{
            position: 'absolute', inset: 0, zIndex: 1,
            pointerEvents: sidebarDragging ? 'auto' : 'none',
            boxShadow: sidebarDragging ? 'inset 0 0 0 2px var(--accent-primary)' : undefined,
          }}
        />
      )}
    </div>
  )

  if (!shellPortalRoot) return null
  return createPortal(surface, shellPortalRoot)
})

export default PersistentGlobalViewportSurface
