import { memo, useRef, type MutableRefObject, type RefObject } from 'react'

import { useCanvasDotGridBackdrop } from './useCanvasDotGridBackdrop'
import type { DotGridConfig, DotGridView } from './dotGridRenderer'

export interface WorkspaceCanvasBackdropProps {
  /** The pan/zoom viewport element that owns pointer/wheel events and the dot color tokens. */
  viewportRef: RefObject<HTMLElement | null>
  /** Live view transform, read every frame so the grid tracks imperative pans. */
  viewRef: MutableRefObject<DotGridView>
  /** Committed view state — its change re-wakes the loop for programmatic view moves. */
  view: DotGridView
  /** Imperative same-frame paint channel used by the parent's window-level pan rAF. */
  invalidateRef?: MutableRefObject<(() => void) | null>
  config?: DotGridConfig
}

/**
 * Subtle proximity dot-grid backdrop for the workspace canvas.
 *
 * Renders behind every canvas layer (z-index 0, pointer-events:none) and delegates all
 * behavior to `useCanvasDotGridBackdrop`. The probe span exists only so the hook can resolve
 * theme-token colors via `getComputedStyle` without disturbing layout.
 */
function WorkspaceCanvasBackdropComponent({ viewportRef, viewRef, view, invalidateRef, config }: WorkspaceCanvasBackdropProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const probeRef = useRef<HTMLSpanElement>(null)

  useCanvasDotGridBackdrop({
    canvasRef,
    probeRef,
    viewportRef,
    viewRef,
    viewSignal: view,
    invalidateRef,
    config,
  })

  return (
    <>
      <canvas ref={canvasRef} className="workspace-canvas-backdrop" aria-hidden="true" />
      <span ref={probeRef} className="workspace-canvas-backdrop-probe" aria-hidden="true" />
    </>
  )
}

export const WorkspaceCanvasBackdrop = memo(WorkspaceCanvasBackdropComponent)
