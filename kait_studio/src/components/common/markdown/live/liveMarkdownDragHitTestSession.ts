import type { RefObject } from 'react'
import {
  collectLiveMarkdownHitLineBoxes,
  resolveLiveMarkdownPointerSourceOffset,
  type LiveMarkdownHitLineBox,
} from './liveMarkdownPointerHitTest'
import type { LiveMarkdownRenderedDomHitTestCache } from './liveMarkdownRenderedDomHitTest'
import type { MarkdownLivePreviewLine } from './liveMarkdownTypes'

export interface LiveMarkdownDragHitTestRequest {
  editorValue: string
  overlayInnerRef: RefObject<HTMLDivElement | null>
  previewLines: MarkdownLivePreviewLine[]
  textareaRef: RefObject<HTMLTextAreaElement | null>
}

export interface LiveMarkdownDragHitTestSession {
  domHitTestCache: LiveMarkdownRenderedDomHitTestCache
  initialScrollLeft: number
  initialScrollTop: number
  lastClientX: number | null
  lastClientY: number | null
  lastCommittedAnchor: number | null
  lastCommittedFocusOffset: number | null
  lastResolvedOffset: number | null
  lastViewportOffsetX: number | null
  lastViewportOffsetY: number | null
  lineBoxes: LiveMarkdownHitLineBox[]
}

export function createLiveMarkdownDragHitTestSession(
  request: LiveMarkdownDragHitTestRequest,
): LiveMarkdownDragHitTestSession {
  const textarea = request.textareaRef.current
  return {
    domHitTestCache: new WeakMap(),
    initialScrollLeft: textarea?.scrollLeft ?? 0,
    initialScrollTop: textarea?.scrollTop ?? 0,
    lastClientX: null,
    lastClientY: null,
    lastCommittedAnchor: null,
    lastCommittedFocusOffset: null,
    lastResolvedOffset: null,
    lastViewportOffsetX: null,
    lastViewportOffsetY: null,
    lineBoxes: collectLiveMarkdownHitLineBoxes(request.overlayInnerRef.current),
  }
}

function getDragSessionViewportOffset(
  request: Pick<LiveMarkdownDragHitTestRequest, 'textareaRef'>,
  session: LiveMarkdownDragHitTestSession,
): { x: number; y: number } {
  const textarea = request.textareaRef.current
  return {
    x: (textarea?.scrollLeft ?? session.initialScrollLeft) - session.initialScrollLeft,
    y: (textarea?.scrollTop ?? session.initialScrollTop) - session.initialScrollTop,
  }
}

export function resolveLiveMarkdownDragSelectionOffset(
  event: Pick<PointerEvent | React.PointerEvent<HTMLTextAreaElement>, 'clientX' | 'clientY'>,
  request: LiveMarkdownDragHitTestRequest,
  session?: LiveMarkdownDragHitTestSession | null,
): number | null {
  const viewportOffset = session ? getDragSessionViewportOffset(request, session) : { x: 0, y: 0 }
  if (
    session
    && session.lastClientX === event.clientX
    && session.lastClientY === event.clientY
    && session.lastViewportOffsetX === viewportOffset.x
    && session.lastViewportOffsetY === viewportOffset.y
  ) {
    return session.lastResolvedOffset
  }

  const resolvedOffset = resolveLiveMarkdownPointerSourceOffset({
    clientX: event.clientX,
    clientY: event.clientY,
    domHitTestCache: session?.domHitTestCache,
    lineBoxes: session?.lineBoxes ?? collectLiveMarkdownHitLineBoxes(request.overlayInnerRef.current),
    previewLines: request.previewLines,
    value: request.editorValue,
    viewportOffset,
  })

  if (session) {
    session.lastClientX = event.clientX
    session.lastClientY = event.clientY
    session.lastResolvedOffset = resolvedOffset
    session.lastViewportOffsetX = viewportOffset.x
    session.lastViewportOffsetY = viewportOffset.y
  }

  return resolvedOffset
}
