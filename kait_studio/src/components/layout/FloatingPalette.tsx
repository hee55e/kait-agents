import React, { memo, useCallback, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { PanelRightOpen, X } from 'lucide-react'
import { useTranslation } from '../../locales'


import type { ViewportShellRoleOrder } from '../viewport/viewportShellRoles'

export interface FloatingPaletteLayout {
  x: number
  y: number
  width: number
  height: number
  z: number
}

interface FloatingPaletteProps {
  id: string
  icon: React.ElementType
  title: string
  layout: FloatingPaletteLayout
  boundsRef: RefObject<HTMLElement | null>
  minWidth: number
  minHeight: number
  disableBoundsClamp?: boolean
  coordinateScale?: number
  coordinateScaleRef?: RefObject<number>
  visualScale?: number
  windowClassName?: string
  windowStyle?: React.CSSProperties

  viewportShellRoleOrder?: ViewportShellRoleOrder
  interactionLocked?: boolean
  onFocus: (panelId: string) => void
  onDock?: (panelId: string) => void
  onClose: (panelId: string) => void
  onLayoutChange: (panelId: string, next: FloatingPaletteLayout) => void
  onLayoutCommit?: (panelId: string, next: FloatingPaletteLayout) => void
  showDockButton?: boolean
  headerActions?: ReactNode
  showHeader?: boolean
  allowResize?: boolean
  dragDisabled?: boolean
  lockAspectRatio?: boolean
  dragOnWindow?: boolean
  dragLayoutCommitMode?: 'realtime' | 'end'
  resizeLayoutCommitMode?: 'realtime' | 'end'
  onPointerEnter?: React.PointerEventHandler<HTMLElement>
  onPointerLeave?: React.PointerEventHandler<HTMLElement>
  onPointerDownCapture?: React.PointerEventHandler<HTMLElement>
  onHeaderWheel?: React.WheelEventHandler<HTMLElement>
  onContextMenu?: React.MouseEventHandler<HTMLElement>
  children: ReactNode
}

const EDGE_PADDING = 8

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))

const hasLostMouseButtonPress = (event: PointerEvent): boolean => (
  event.pointerType === 'mouse' && event.buttons === 0
)

const areLayoutsEqual = (a: FloatingPaletteLayout, b: FloatingPaletteLayout): boolean => (
  a.x === b.x
  && a.y === b.y
  && a.width === b.width
  && a.height === b.height
  && a.z === b.z
)

const clampLayoutToBounds = (
  next: FloatingPaletteLayout,
  bounds: HTMLElement | null,
  minWidth: number,
  minHeight: number,
  disableBoundsClamp: boolean
): FloatingPaletteLayout => {
  if (disableBoundsClamp) {
    return {
      ...next,
      width: Math.max(minWidth, next.width),
      height: Math.max(minHeight, next.height),
    }
  }

  if (!bounds) return next

  const boundsWidth = bounds.clientWidth
  const boundsHeight = bounds.clientHeight

  const maxWidth = Math.max(minWidth, boundsWidth - EDGE_PADDING * 2)
  const maxHeight = Math.max(minHeight, boundsHeight - EDGE_PADDING * 2)

  const width = clamp(next.width, minWidth, maxWidth)
  const height = clamp(next.height, minHeight, maxHeight)

  const maxX = Math.max(EDGE_PADDING, boundsWidth - width - EDGE_PADDING)
  const maxY = Math.max(EDGE_PADDING, boundsHeight - height - EDGE_PADDING)

  return {
    ...next,
    width,
    height,
    x: clamp(next.x, EDGE_PADDING, maxX),
    y: clamp(next.y, EDGE_PADDING, maxY),
  }
}

export const FloatingPalette = memo(function FloatingPalette({
  id,
  icon: Icon,
  title,
  layout,
  boundsRef,
  minWidth,
  minHeight,
  disableBoundsClamp = false,
  coordinateScale,
  coordinateScaleRef,
  visualScale = 1,
  windowClassName = '',
  windowStyle,

  viewportShellRoleOrder,
  interactionLocked = false,
  onFocus,
  onDock,
  onClose,
  onLayoutChange,
  onLayoutCommit,
  showDockButton = true,
  headerActions = null,
  showHeader = true,
  allowResize = true,
  dragDisabled = false,
  lockAspectRatio = false,
  dragOnWindow = false,
  dragLayoutCommitMode = 'realtime',
  resizeLayoutCommitMode = 'realtime',
  onPointerEnter,
  onPointerLeave,
  onPointerDownCapture,
  onHeaderWheel,
  onContextMenu,
  children,
}: FloatingPaletteProps) {
  const { t } = useTranslation()
  const windowRef = useRef<HTMLElement | null>(null)
  const dragCleanupRef = useRef<(() => void) | null>(null)
  const resizeCleanupRef = useRef<(() => void) | null>(null)
  const dragFrameRef = useRef<number | null>(null)
  const resizeFrameRef = useRef<number | null>(null)
  const pendingDragLayoutRef = useRef<FloatingPaletteLayout | null>(null)
  const pendingResizeLayoutRef = useRef<FloatingPaletteLayout | null>(null)
  const visualLayoutRef = useRef<FloatingPaletteLayout | null>(null)
  const [isDragging, setIsDragging] = useState(false)
  const [isResizing, setIsResizing] = useState(false)
  const resolvedVisualScale = Number.isFinite(visualScale) && visualScale > 0
    ? Math.min(visualScale, 1)
    : 1
  const visualScaleActive = resolvedVisualScale < 0.999
  const visualLayerStyle: React.CSSProperties | undefined = visualScaleActive
    ? {
        flex: 'none',
        width: `${100 / resolvedVisualScale}%`,
        height: `${100 / resolvedVisualScale}%`,
        transform: `scale(${resolvedVisualScale})`,
      }
    : undefined
  const visualScaleWindowStyle = {
    '--floating-palette-visual-scale': resolvedVisualScale,
  } as React.CSSProperties

  const applyLayoutToWindow = useCallback((next: FloatingPaletteLayout) => {
    const node = windowRef.current
    if (!node) return
    node.style.left = `${next.x}px`
    node.style.top = `${next.y}px`
    node.style.width = `${next.width}px`
    node.style.height = `${next.height}px`
    node.style.zIndex = `${next.z}`
  }, [])

  useLayoutEffect(() => {
    const visualLayout = visualLayoutRef.current
    if (!visualLayout) return
    if (isDragging || !areLayoutsEqual(visualLayout, layout)) {
      applyLayoutToWindow(visualLayout)
      return
    }
    visualLayoutRef.current = null
  }, [applyLayoutToWindow, isDragging, layout])

  const stopDrag = useCallback(() => {
    dragCleanupRef.current?.()
    dragCleanupRef.current = null
    if (dragFrameRef.current !== null) {
      cancelAnimationFrame(dragFrameRef.current)
      dragFrameRef.current = null
    }
    pendingDragLayoutRef.current = null
    visualLayoutRef.current = null
    setIsDragging(false)
  }, [])

  const stopResize = useCallback(() => {
    resizeCleanupRef.current?.()
    resizeCleanupRef.current = null
    if (resizeFrameRef.current !== null) {
      cancelAnimationFrame(resizeFrameRef.current)
      resizeFrameRef.current = null
    }
    pendingResizeLayoutRef.current = null
    visualLayoutRef.current = null
    setIsResizing(false)
  }, [])

  useLayoutEffect(() => {
    if (!dragDisabled) return
    stopDrag()
  }, [dragDisabled, stopDrag])

  const resolveCoordinateScale = useCallback((): number => {
    if (typeof coordinateScale === 'number' && Number.isFinite(coordinateScale) && coordinateScale > 0) {
      return coordinateScale
    }
    const refScale = coordinateScaleRef?.current
    if (typeof refScale === 'number' && Number.isFinite(refScale) && refScale > 0) {
      return refScale
    }
    return 1
  }, [coordinateScale, coordinateScaleRef])

  const startDrag = useCallback((event: React.PointerEvent<HTMLElement>) => {
    if (interactionLocked || event.button !== 0) return

    event.preventDefault()
    event.stopPropagation()
    onFocus(id)
    setIsDragging(true)

    const pointerId = event.pointerId
    const startX = event.clientX
    const startY = event.clientY
    const startLayout = layout
    const scale = resolveCoordinateScale()

    const commitDrag = () => {
      const committedLayout = pendingDragLayoutRef.current || visualLayoutRef.current
      if (pendingDragLayoutRef.current) {
        onLayoutChange(id, pendingDragLayoutRef.current)
        pendingDragLayoutRef.current = null
      }
      if (committedLayout) {
        onLayoutCommit?.(id, committedLayout)
      }
      stopDrag()
    }

    const onMove = (moveEvent: PointerEvent) => {
      if (moveEvent.pointerId !== pointerId) return
      if (hasLostMouseButtonPress(moveEvent)) {
        commitDrag()
        return
      }

      const deltaX = (moveEvent.clientX - startX) / scale
      const deltaY = (moveEvent.clientY - startY) / scale

      const rawNext: FloatingPaletteLayout = {
        ...startLayout,
        x: startLayout.x + deltaX,
        y: startLayout.y + deltaY,
      }

      const clamped = clampLayoutToBounds(rawNext, boundsRef.current, minWidth, minHeight, disableBoundsClamp)
      visualLayoutRef.current = clamped
      applyLayoutToWindow(clamped)
      pendingDragLayoutRef.current = clamped
      if (dragLayoutCommitMode !== 'realtime') {
        return
      }
      if (dragFrameRef.current !== null) return
      dragFrameRef.current = requestAnimationFrame(() => {
        dragFrameRef.current = null
        const next = pendingDragLayoutRef.current
        if (!next) return
        pendingDragLayoutRef.current = null
        onLayoutChange(id, next)
      })
    }

    const onUp = (upEvent: PointerEvent) => {
      if (upEvent.pointerId !== pointerId) return
      commitDrag()
    }

    const onBlur = () => {
      commitDrag()
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('blur', onBlur)
      setIsDragging(false)
    }

    dragCleanupRef.current = cleanup
    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerup', onUp, { passive: true })
    window.addEventListener('pointercancel', onUp, { passive: true })
    window.addEventListener('blur', onBlur)
  }, [applyLayoutToWindow, boundsRef, disableBoundsClamp, dragLayoutCommitMode, id, interactionLocked, layout, minHeight, minWidth, onFocus, onLayoutChange, resolveCoordinateScale, stopDrag])

  const startResize = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (interactionLocked || event.button !== 0) return

    event.preventDefault()
    event.stopPropagation()
    onFocus(id)
    setIsResizing(true)

    const pointerId = event.pointerId
    const startX = event.clientX
    const startY = event.clientY
    const startLayout = layout
    const scale = resolveCoordinateScale()

    const commitResize = () => {
      const committedLayout = pendingResizeLayoutRef.current || visualLayoutRef.current
      if (pendingResizeLayoutRef.current) {
        onLayoutChange(id, pendingResizeLayoutRef.current)
        pendingResizeLayoutRef.current = null
      }
      if (committedLayout) {
        onLayoutCommit?.(id, committedLayout)
      }
      stopResize()
    }

    const onMove = (moveEvent: PointerEvent) => {
      if (moveEvent.pointerId !== pointerId) return
      if (hasLostMouseButtonPress(moveEvent)) {
        commitResize()
        return
      }

      const deltaX = (moveEvent.clientX - startX) / scale
      const deltaY = (moveEvent.clientY - startY) / scale

      const rawNext: FloatingPaletteLayout = lockAspectRatio
        ? (() => {
            const dominantDelta = Math.abs(deltaX) >= Math.abs(deltaY) ? deltaX : deltaY
            const nextWidth = startLayout.width + dominantDelta
            const aspectRatio = startLayout.width > 0 && startLayout.height > 0
              ? (startLayout.width / startLayout.height)
              : 1
            return {
              ...startLayout,
              width: nextWidth,
              height: nextWidth / aspectRatio,
            }
          })()
        : {
            ...startLayout,
            width: startLayout.width + deltaX,
            height: startLayout.height + deltaY,
          }

      const clamped = clampLayoutToBounds(rawNext, boundsRef.current, minWidth, minHeight, disableBoundsClamp)
      visualLayoutRef.current = clamped
      applyLayoutToWindow(clamped)
      pendingResizeLayoutRef.current = clamped
      if (resizeLayoutCommitMode !== 'realtime') return
      if (resizeFrameRef.current !== null) return
      resizeFrameRef.current = requestAnimationFrame(() => {
        resizeFrameRef.current = null
        const next = pendingResizeLayoutRef.current
        if (!next) return
        pendingResizeLayoutRef.current = null
        onLayoutChange(id, next)
      })
    }

    const onUp = (upEvent: PointerEvent) => {
      if (upEvent.pointerId !== pointerId) return
      commitResize()
    }

    const onBlur = () => {
      commitResize()
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('blur', onBlur)
    }

    resizeCleanupRef.current = cleanup
    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerup', onUp, { passive: true })
    window.addEventListener('pointercancel', onUp, { passive: true })
    window.addEventListener('blur', onBlur)
  }, [applyLayoutToWindow, boundsRef, disableBoundsClamp, id, interactionLocked, layout, lockAspectRatio, minHeight, minWidth, onFocus, onLayoutChange, resizeLayoutCommitMode, resolveCoordinateScale, stopResize])

  const handleDock = useCallback(() => {
    if (interactionLocked || !onDock) return
    onDock(id)
  }, [id, interactionLocked, onDock])

  const handleClose = useCallback(() => {
    if (interactionLocked) return
    onClose(id)
  }, [id, interactionLocked, onClose])

  return (
    <section
      ref={windowRef}
      className={`floating-palette-window ${windowClassName}`.trim()}
      style={{
        left: `${layout.x}px`,
        top: `${layout.y}px`,
        width: `${layout.width}px`,
        height: `${layout.height}px`,
        zIndex: layout.z,
        ...visualScaleWindowStyle,
        ...windowStyle,
      }}
      data-layout-interactive
      data-resizing={isResizing ? 'true' : undefined}
      data-visual-scale={resolvedVisualScale}
      data-visual-scale-active={visualScaleActive ? 'true' : undefined}

      data-viewport-shell-role-order={viewportShellRoleOrder}
      onPointerDown={dragOnWindow && !dragDisabled ? startDrag : undefined}
      onPointerDownCapture={onPointerDownCapture}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onContextMenu={showHeader ? undefined : onContextMenu}
    >
      <div className="floating-palette-visual-layer" style={visualLayerStyle}>
        {showHeader && (
          <header
            className={[
              'floating-palette-header',
              !dragDisabled ? 'window-header' : '',
              isDragging ? 'window-header--dragging' : '',
            ].filter(Boolean).join(' ')}
            onPointerDown={dragDisabled ? undefined : startDrag}
            onWheel={onHeaderWheel}
            onContextMenu={onContextMenu}
          >
            <div className="floating-palette-title-wrap">
              <Icon size={14} className="floating-palette-icon" />
              <span className="floating-palette-title">{title}</span>
            </div>
            <div
              className="floating-palette-actions"
              onPointerDown={(event) => event.stopPropagation()}
              onWheel={(event) => event.stopPropagation()}
            >
              {headerActions}
              {showDockButton && onDock && (
                <button
                  type="button"
                  className="floating-palette-btn"
                  onClick={handleDock}
                  title={t('workspaceCanvas.dockBack')}
                  aria-label={`Dock ${title}`}
                >
                  <PanelRightOpen size={14} />
                </button>
              )}
              <button
                type="button"
                className="floating-palette-btn floating-palette-btn-danger"
                onClick={handleClose}
                title={t('workspaceCanvas.closePanel')}
                aria-label={`Close ${title}`}
              >
                <X size={14} />
              </button>
            </div>
          </header>
        )}

        <div
          className="floating-palette-content"
          onPointerDown={(event) => {
            if (!dragOnWindow) {
              event.stopPropagation()
              return
            }
            onFocus(id)
          }}
        >
          {children}
        </div>
      </div>

      {allowResize && (
        <div
          className="floating-palette-resize-handle"
          onPointerDown={startResize}
          role="presentation"
        />
      )}
    </section>
  )
})

export default FloatingPalette
