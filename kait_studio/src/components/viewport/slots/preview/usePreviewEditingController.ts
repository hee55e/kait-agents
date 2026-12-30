import {
  useCallback,
  useRef,
  type KeyboardEvent,
  type PointerEvent,
  type WheelEvent,
} from 'react'

import type { MediaType, PreviewCropPreset, PreviewDisplayMode } from './types'
import { usePreviewAnnotations, type PreviewAnnotationDraft } from './usePreviewAnnotations'
import { usePreviewEditHistory } from './usePreviewEditHistory'
import { usePreviewViewportEdits, type PreviewMediaOffset } from './usePreviewViewportEdits'

export function usePreviewEditingController() {
  const shellRef = useRef<HTMLDivElement | null>(null)
  const annotations = usePreviewAnnotations()
  const viewport = usePreviewViewportEdits()
  const history = usePreviewEditHistory({
    redoAnnotation: annotations.redoLastAnnotation,
    redoViewport: viewport.redoViewportEdit,
    undoAnnotation: annotations.removeLastAnnotation,
    undoViewport: viewport.undoViewportEdit,
  })

  const resetEditingHistory = useCallback(() => {
    viewport.resetViewportHistory()
    annotations.resetAnnotationHistory()
    history.clear()
  }, [annotations.resetAnnotationHistory, history.clear, viewport.resetViewportHistory])

  const commitAnnotationStroke = useCallback((stroke: PreviewAnnotationDraft) => {
    if (annotations.commitStroke(stroke)) history.pushAnnotationEdit()
  }, [annotations.commitStroke, history.pushAnnotationEdit])

  const clearAnnotations = useCallback(() => {
    if (annotations.clearAnnotations()) history.pushAnnotationEdit()
  }, [annotations.clearAnnotations, history.pushAnnotationEdit])

  const runViewportEdit = useCallback((edit: () => boolean) => {
    if (edit()) history.pushViewportEdit()
  }, [history.pushViewportEdit])

  const handleMediaOffsetCommit = useCallback((offset: PreviewMediaOffset) => {
    runViewportEdit(() => viewport.setMediaOffset(offset))
  }, [runViewportEdit, viewport.setMediaOffset])

  const handleMediaWheel = useCallback((event: WheelEvent<HTMLDivElement>, mediaType: MediaType) => {
    runViewportEdit(() => viewport.handleMediaWheel(event, mediaType))
  }, [runViewportEdit, viewport.handleMediaWheel])

  const focusPreviewShell = useCallback((event: PointerEvent<HTMLDivElement>) => {
    const target = event.target as HTMLElement
    if (target.closest('button, input, select, textarea, [contenteditable="true"]')) return
    shellRef.current?.focus({ preventScroll: true })
  }, [])

  const handlePreviewKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>) => {
    if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== 'z') return
    const target = event.target as HTMLElement
    if (target.closest('input, textarea, select, [contenteditable="true"]')) return
    event.preventDefault()
    event.stopPropagation()
    if (event.shiftKey) {
      history.redo()
      return
    }
    history.undo()
  }, [history.redo, history.undo])

  const setCropPreset = useCallback((preset: PreviewCropPreset) => {
    runViewportEdit(() => viewport.setCropPreset(preset))
  }, [runViewportEdit, viewport.setCropPreset])

  const setDisplayMode = useCallback((mode: PreviewDisplayMode) => {
    runViewportEdit(() => viewport.setDisplayMode(mode))
  }, [runViewportEdit, viewport.setDisplayMode])

  return {
    annotationColor: annotations.color,
    annotationSize: annotations.size,
    annotationStrokes: annotations.strokes,
    annotationTool: annotations.tool,
    canRedo: history.canRedo,
    canUndo: history.canUndo,
    cropPreset: viewport.cropPreset,
    displayMode: viewport.displayMode,
    flipX: viewport.flipX,
    flipY: viewport.flipY,
    hasAnnotations: annotations.hasAnnotations,
    isEdited: viewport.isEdited,
    mediaOffset: viewport.mediaOffset,
    rotation: viewport.rotation,
    shellRef,
    zoom: viewport.zoom,
    clearAnnotations,
    commitAnnotationStroke,
    focusPreviewShell,
    handleMediaOffsetCommit,
    handleMediaWheel,
    handlePreviewKeyDown,
    redo: history.redo,
    resetEditingHistory,
    setAnnotationColor: annotations.setColor,
    setAnnotationSize: annotations.setSize,
    setAnnotationTool: annotations.setTool,
    setCropPreset,
    setDisplayMode,
    undo: history.undo,
    flipHorizontal: () => runViewportEdit(viewport.handleFlipHorizontal),
    flipVertical: () => runViewportEdit(viewport.handleFlipVertical),
    resetView: () => runViewportEdit(viewport.handleResetView),
    rotate: () => runViewportEdit(viewport.handleRotate),
    zoomIn: () => runViewportEdit(viewport.handleZoomIn),
    zoomOut: () => runViewportEdit(viewport.handleZoomOut),
    zoomReset: () => runViewportEdit(viewport.handleZoomReset),
  }
}
