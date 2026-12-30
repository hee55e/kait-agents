import { useCallback, useEffect, useRef, useState, type MutableRefObject, type RefObject } from 'react'

import { getLiveEditorVisualScrollEndPaddingPx, LIVE_EDITOR_VERTICAL_PADDING_PX } from './liveMarkdownMetrics'
import { LIVE_MARKDOWN_OVERLAY_TRAILING_SPACER_HEIGHT_PX } from './liveMarkdownOverlayPresentation'
import {
  resolveOverlayScrollMappingCommit,
  type LiveMarkdownOverlayScrollMapping,
} from './liveMarkdownScrollGeometry'
import type { MarkdownLivePreviewLine } from './liveMarkdownTypes'

interface UseLiveMarkdownScrollEndGeometryArgs {
  editorRootRef: RefObject<HTMLDivElement | null>
  editorValue: string
  minHeight: number
  onOverlayScrollMappingChange?: (nextScrollTop?: number) => void
  overlayInnerRef: RefObject<HTMLDivElement | null>
  overlayScrollMappingRef?: MutableRefObject<LiveMarkdownOverlayScrollMapping>
  previewLines: MarkdownLivePreviewLine[]
  textareaRef: RefObject<HTMLTextAreaElement | null>
}

// Padding stays at the base breathing room only: with border-box the vertical
// padding sum floors the textarea's own height, so a content-derived correction
// taller than the pane blows the textarea out of its clipped root instead of
// extending the scroll range. The overlay/source deficit is unbounded anyway
// (reading-measure wrap vs full-width wrap), so liveMarkdownScrollGeometry owns
// the range and this hook only applies what it decides.
export function useLiveMarkdownScrollEndGeometry({
  editorRootRef,
  editorValue,
  minHeight,
  onOverlayScrollMappingChange,
  overlayInnerRef,
  overlayScrollMappingRef,
  previewLines,
  textareaRef,
}: UseLiveMarkdownScrollEndGeometryArgs): number {
  const [scrollEndPaddingPx, setScrollEndPaddingPx] = useState(() => getLiveEditorVisualScrollEndPaddingPx(minHeight))
  const measurementFrameRef = useRef<number | null>(null)
  const scrollEndPaddingRef = useRef(scrollEndPaddingPx)
  const minHeightRef = useRef(minHeight)
  const onOverlayScrollMappingChangeRef = useRef(onOverlayScrollMappingChange)

  minHeightRef.current = minHeight
  onOverlayScrollMappingChangeRef.current = onOverlayScrollMappingChange

  const measureOverlayScrollMapping = useCallback(() => {
    measurementFrameRef.current = null

    const root = editorRootRef.current
    const mapping = overlayScrollMappingRef?.current
    const textarea = textareaRef.current
    const overlayInner = overlayInnerRef.current
    if (!root || !mapping || !textarea || !overlayInner) return

    const nextPadding = getLiveEditorVisualScrollEndPaddingPx(root.clientHeight || minHeightRef.current)
    if (scrollEndPaddingRef.current !== nextPadding) {
      scrollEndPaddingRef.current = nextPadding
      setScrollEndPaddingPx(nextPadding)
      return
    }

    const textareaClientHeight = textarea.clientHeight
    if (textareaClientHeight <= 0) return

    // One read per layout property per frame — the frame receipt counts these.
    const commit = resolveOverlayScrollMappingCommit({
      overlayContentHeightPx: overlayInner.scrollHeight - LIVE_MARKDOWN_OVERLAY_TRAILING_SPACER_HEIGHT_PX,
      previousScale: mapping.scale,
      scrollEndPaddingPx: scrollEndPaddingRef.current,
      scrollTopPx: textarea.scrollTop,
      textareaClientHeightPx: textareaClientHeight,
      textareaScrollHeightPx: textarea.scrollHeight,
      verticalPaddingPx: LIVE_EDITOR_VERTICAL_PADDING_PX,
    })
    if (!commit) return

    mapping.scale = commit.scale
    if (commit.scrollTopPx !== null) {
      // Hand the clamped read-back over so the transform and the scroll source
      // stay in the same frame; the programmatic scroll event is async.
      textarea.scrollTop = commit.scrollTopPx
      onOverlayScrollMappingChangeRef.current?.(textarea.scrollTop)
      return
    }
    onOverlayScrollMappingChangeRef.current?.()
  }, [editorRootRef, overlayInnerRef, overlayScrollMappingRef, textareaRef])

  const scheduleOverlayScrollMappingMeasurement = useCallback(() => {
    if (measurementFrameRef.current !== null) return
    measurementFrameRef.current = requestAnimationFrame(measureOverlayScrollMapping)
  }, [measureOverlayScrollMapping])

  useEffect(() => {
    // Source changes remain an explicit invalidation signal because a textarea's
    // scrollHeight can change without changing the element box observed by RO.
    scheduleOverlayScrollMappingMeasurement()
  }, [editorValue, minHeight, previewLines, scrollEndPaddingPx, scheduleOverlayScrollMappingMeasurement])

  useEffect(() => {
    const root = editorRootRef.current
    if (!root) return

    scheduleOverlayScrollMappingMeasurement()

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', scheduleOverlayScrollMappingMeasurement, { passive: true })
      return () => window.removeEventListener('resize', scheduleOverlayScrollMappingMeasurement)
    }

    const observer = new ResizeObserver(scheduleOverlayScrollMappingMeasurement)
    observer.observe(root)
    const textarea = textareaRef.current
    const overlayInner = overlayInnerRef.current
    if (textarea) observer.observe(textarea)
    if (overlayInner) observer.observe(overlayInner)
    return () => observer.disconnect()
  }, [editorRootRef, overlayInnerRef, scheduleOverlayScrollMappingMeasurement, textareaRef])

  useEffect(() => () => {
    if (measurementFrameRef.current === null) return
    cancelAnimationFrame(measurementFrameRef.current)
    measurementFrameRef.current = null
  }, [])

  return scrollEndPaddingPx
}
