export interface LiveMarkdownOverlayScrollMapping {
  scale: number
}

export interface LiveMarkdownOverlayScrollMeasurement {
  overlayContentHeightPx: number
  previousScale: number
  scrollEndPaddingPx: number
  scrollTopPx: number
  textareaClientHeightPx: number
  textareaScrollHeightPx: number
  verticalPaddingPx: number
}

export interface LiveMarkdownOverlayScrollCommit {
  scale: number
  // Non-null when the textarea must be re-scrolled to cancel the mapping shift.
  scrollTopPx: number | null
}

// A scale change only matters because it repositions the overlay, and its
// largest effect is at max scroll, so the smallest change worth committing is
// the one that moves the document bottom by half a pixel there. The previous
// guard was a dimensionless 0.001 that gets multiplied by scrollTop at paint
// time, so it silently tolerated multi-pixel drift in long documents.
const MIN_BOTTOM_SHIFT_PX = 0.5
const MIN_COMPENSATION_PX = 0.5

function resolveOverlayScrollScale(measurement: LiveMarkdownOverlayScrollMeasurement): number {
  const textScrollRangePx = measurement.textareaScrollHeightPx - measurement.textareaClientHeightPx
  if (textScrollRangePx <= 0) return 1
  const overlayNeededRangePx = (measurement.verticalPaddingPx * 2) + measurement.overlayContentHeightPx
    + measurement.scrollEndPaddingPx - measurement.textareaClientHeightPx
  return Math.max(1, overlayNeededRangePx / textScrollRangePx)
}

// The overlay's on-screen position is exactly `scrollTop * scale`, so
// re-deriving the scale mid-edit translates everything the reader is looking at
// by `scrollTop * Δscale` even though they never scrolled — the "view jumps
// while typing" symptom. Solving `next * nextScale === scrollTop *
// previousScale` pins the rendered content, and the visible overlay caret
// inside it, exactly where it already was. Layout growth caused by the edit
// itself still flows through normally; only the mapping artifact is cancelled.
export function resolveOverlayScrollMappingCommit(
  measurement: LiveMarkdownOverlayScrollMeasurement,
): LiveMarkdownOverlayScrollCommit | null {
  const { previousScale, scrollTopPx } = measurement
  const textScrollRangePx = measurement.textareaScrollHeightPx - measurement.textareaClientHeightPx
  const scale = resolveOverlayScrollScale(measurement)
  const scaleDelta = Math.abs(previousScale - scale)

  if (textScrollRangePx <= 0) return scaleDelta > 0 ? { scale, scrollTopPx: null } : null
  if (scaleDelta * textScrollRangePx < MIN_BOTTOM_SHIFT_PX) return null
  if (scrollTopPx <= 0 || scale <= 0) return { scale, scrollTopPx: null }

  const compensatedScrollTopPx = (scrollTopPx * previousScale) / scale
  return {
    scale,
    scrollTopPx: Math.abs(scrollTopPx - compensatedScrollTopPx) < MIN_COMPENSATION_PX
      ? null
      : compensatedScrollTopPx,
  }
}
