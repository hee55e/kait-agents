export interface LiveMarkdownOverlayPointerSelection {
  anchor: number
  active: boolean
  dragging: boolean
  originX: number
  originY: number
}

const LIVE_MARKDOWN_DRAG_START_DISTANCE_PX = 5

export function createLiveMarkdownOverlayPointerSelection(
  anchor: number,
  origin: { clientX: number; clientY: number },
): LiveMarkdownOverlayPointerSelection {
  return {
    active: true,
    anchor,
    dragging: false,
    originX: origin.clientX,
    originY: origin.clientY,
  }
}

export function markLiveMarkdownDragStarted(
  selection: LiveMarkdownOverlayPointerSelection,
  point: { clientX: number; clientY: number },
): boolean {
  if (selection.dragging) return true
  const deltaX = point.clientX - selection.originX
  const deltaY = point.clientY - selection.originY
  const movedEnoughToDrag = (deltaX * deltaX) + (deltaY * deltaY) >= LIVE_MARKDOWN_DRAG_START_DISTANCE_PX ** 2
  if (!movedEnoughToDrag) return false
  selection.dragging = true
  return true
}
