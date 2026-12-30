import type { PointerEvent, RefObject } from 'react'
import {
  createLiveMarkdownDragHitTestSession,
  resolveLiveMarkdownDragSelectionOffset,
  type LiveMarkdownDragHitTestSession,
} from './liveMarkdownDragHitTestSession'
import {
  createLiveMarkdownOverlayPointerSelection,
  markLiveMarkdownDragStarted,
  type LiveMarkdownOverlayPointerSelection,
} from './liveMarkdownPointerSelectionState'
import { isLiveMarkdownNativeScrollbarPointerDown } from './liveMarkdownScrollbarHitTest'
import { getLineRangeAtOffset, getWordRangeAtOffset } from './liveMarkdownPointerRange'
import type { MarkdownLivePreviewLine } from './liveMarkdownTypes'

interface LiveMarkdownPointerHandlersRequest {
  editorValue: string
  overlayInnerRef: RefObject<HTMLDivElement | null>
  overlayPointerSelectionRef: RefObject<LiveMarkdownOverlayPointerSelection | null>
  previewLines: MarkdownLivePreviewLine[]
  textareaRef: RefObject<HTMLTextAreaElement | null>
  useInteractionTextLayer: boolean
  commitOverlayPointerSelection: (anchor: number, focusOffset: number) => void
}

export function createLiveMarkdownPointerHandlers(request: LiveMarkdownPointerHandlersRequest) {
  let capturedTarget: HTMLTextAreaElement | null = null
  let capturedPointerId: number | null = null
  let dragHitTestSession: LiveMarkdownDragHitTestSession | null = null

  const resolvePointerSelectionOffset = (
    event: Pick<PointerEvent<HTMLTextAreaElement> | globalThis.PointerEvent, 'clientX' | 'clientY'>,
    session?: LiveMarkdownDragHitTestSession | null,
  ): number | null => resolveLiveMarkdownDragSelectionOffset(event, request, session)

  const commitDragSelection = (event: Pick<PointerEvent<HTMLTextAreaElement> | globalThis.PointerEvent, 'clientX' | 'clientY'>): boolean => {
    const activeSelection = request.overlayPointerSelectionRef.current
    if (!activeSelection?.active) return false
    if (!markLiveMarkdownDragStarted(activeSelection, event)) return false

    dragHitTestSession ??= createLiveMarkdownDragHitTestSession(request)
    const currentOffset = resolvePointerSelectionOffset(event, dragHitTestSession)
    if (currentOffset === null) return false

    if (
      dragHitTestSession.lastCommittedAnchor === activeSelection.anchor
      && dragHitTestSession.lastCommittedFocusOffset === currentOffset
    ) {
      return true
    }

    dragHitTestSession.lastCommittedAnchor = activeSelection.anchor
    dragHitTestSession.lastCommittedFocusOffset = currentOffset
    request.commitOverlayPointerSelection(activeSelection.anchor, currentOffset)
    return true
  }

  const releaseDragSelection = () => {
    request.overlayPointerSelectionRef.current = null
    dragHitTestSession = null
    if (!capturedTarget || capturedPointerId === null) return
    try {
      capturedTarget.releasePointerCapture(capturedPointerId)
    } catch {
      // Pointer capture may already be released by the browser/test environment.
    }
    capturedTarget = null
    capturedPointerId = null
  }

  const handlePointerDown = (event: PointerEvent<HTMLTextAreaElement>) => {
    if (request.useInteractionTextLayer || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey) return
    if (isLiveMarkdownNativeScrollbarPointerDown(event)) return

    const hitTestSession = createLiveMarkdownDragHitTestSession(request)
    const pointerOffset = resolvePointerSelectionOffset(event, hitTestSession)
    if (pointerOffset === null) return

    event.preventDefault()

    const target = event.currentTarget
    const pointerId = event.pointerId
    try {
      target.setPointerCapture(pointerId)
    } catch (e) {
      // Ignore if not supported (e.g. in test environment)
    }

    if (event.detail === 2) {
      const wordRange = getWordRangeAtOffset(request.editorValue, pointerOffset)
      request.commitOverlayPointerSelection(wordRange.from, wordRange.to)
      try {
        target.releasePointerCapture(pointerId)
      } catch {
        // Pointer capture may already be released by the browser/test environment.
      }
      return
    }

    if (event.detail >= 3) {
      const lineRange = getLineRangeAtOffset(request.editorValue, pointerOffset)
      request.commitOverlayPointerSelection(lineRange.from, lineRange.to)
      try {
        target.releasePointerCapture(pointerId)
      } catch {
        // Pointer capture may already be released by the browser/test environment.
      }
      return
    }

    capturedTarget = target
    capturedPointerId = pointerId
    dragHitTestSession = hitTestSession
    request.overlayPointerSelectionRef.current = createLiveMarkdownOverlayPointerSelection(pointerOffset, event)

    const onPointerMove = (moveEvent: globalThis.PointerEvent) => {
      commitDragSelection(moveEvent)
    }

    const onPointerUp = (upEvent: globalThis.PointerEvent) => {
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerup', onPointerUp)
      const activeSelection = request.overlayPointerSelectionRef.current
      const committedDragSelection = commitDragSelection(upEvent)
      if (activeSelection?.active && !committedDragSelection) {
        request.commitOverlayPointerSelection(activeSelection.anchor, activeSelection.anchor)
      }
      releaseDragSelection()
    }

    window.addEventListener('pointermove', onPointerMove)
    window.addEventListener('pointerup', onPointerUp)
  }

  const handlePointerMove = (event: PointerEvent<HTMLTextAreaElement>) => {
    if (!request.overlayPointerSelectionRef.current?.active) return
    event.preventDefault()
    commitDragSelection(event)
  }

  const handlePointerUp = (event: PointerEvent<HTMLTextAreaElement>) => {
    const activeSelection = request.overlayPointerSelectionRef.current
    if (!activeSelection?.active) return
    event.preventDefault()
    const committedDragSelection = commitDragSelection(event)
    if (!committedDragSelection) {
      request.commitOverlayPointerSelection(activeSelection.anchor, activeSelection.anchor)
    }
    releaseDragSelection()
  }

  return {
    handlePointerDown,
    handlePointerMove,
    handlePointerUp,
  }
}
