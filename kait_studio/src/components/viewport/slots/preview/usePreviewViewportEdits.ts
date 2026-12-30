import { useCallback, useMemo, useRef, useState, type WheelEvent } from 'react'

import type { MediaType, PreviewCropPreset, PreviewDisplayMode } from './types'

const MIN_ZOOM = 25
const MAX_ZOOM = 400
const MAX_HISTORY_STATES = 100

export interface PreviewMediaOffset {
  x: number
  y: number
}

interface PreviewViewportEditState {
  zoom: number
  rotation: number
  flipX: boolean
  flipY: boolean
  displayMode: PreviewDisplayMode
  cropPreset: PreviewCropPreset
  mediaOffset: PreviewMediaOffset
}

interface PreviewViewportHistory {
  past: PreviewViewportEditState[]
  present: PreviewViewportEditState
  future: PreviewViewportEditState[]
}

const INITIAL_STATE: PreviewViewportEditState = {
  zoom: 100,
  rotation: 0,
  flipX: false,
  flipY: false,
  displayMode: 'fit',
  cropPreset: 'none',
  mediaOffset: { x: 0, y: 0 },
}

function clampZoom(nextZoom: number): number {
  return Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, Math.round(nextZoom)))
}

function sameState(left: PreviewViewportEditState, right: PreviewViewportEditState): boolean {
  return left.zoom === right.zoom
    && left.rotation === right.rotation
    && left.flipX === right.flipX
    && left.flipY === right.flipY
    && left.displayMode === right.displayMode
    && left.cropPreset === right.cropPreset
    && left.mediaOffset.x === right.mediaOffset.x
    && left.mediaOffset.y === right.mediaOffset.y
}

export function usePreviewViewportEdits() {
  const initialHistory = useMemo<PreviewViewportHistory>(() => ({
    past: [],
    present: INITIAL_STATE,
    future: [],
  }), [])
  const [history, setHistory] = useState<PreviewViewportHistory>(initialHistory)
  const historyRef = useRef(history)

  const commitState = useCallback((resolveNext: (current: PreviewViewportEditState) => PreviewViewportEditState): boolean => {
    const currentHistory = historyRef.current
    const nextState = resolveNext(currentHistory.present)
    if (sameState(currentHistory.present, nextState)) return false

    const nextHistory: PreviewViewportHistory = {
      past: [...currentHistory.past.slice(-(MAX_HISTORY_STATES - 1)), currentHistory.present],
      present: nextState,
      future: [],
    }
    historyRef.current = nextHistory
    setHistory(nextHistory)
    return true
  }, [])

  const undoViewportEdit = useCallback((): boolean => {
    const currentHistory = historyRef.current
    const previous = currentHistory.past[currentHistory.past.length - 1]
    if (!previous) return false
    const nextHistory: PreviewViewportHistory = {
      past: currentHistory.past.slice(0, -1),
      present: previous,
      future: [currentHistory.present, ...currentHistory.future].slice(0, MAX_HISTORY_STATES),
    }
    historyRef.current = nextHistory
    setHistory(nextHistory)
    return true
  }, [])

  const redoViewportEdit = useCallback((): boolean => {
    const currentHistory = historyRef.current
    const next = currentHistory.future[0]
    if (!next) return false
    const nextHistory: PreviewViewportHistory = {
      past: [...currentHistory.past.slice(-(MAX_HISTORY_STATES - 1)), currentHistory.present],
      present: next,
      future: currentHistory.future.slice(1),
    }
    historyRef.current = nextHistory
    setHistory(nextHistory)
    return true
  }, [])

  const resetViewportEdits = useCallback(() => commitState(() => INITIAL_STATE), [commitState])
  const resetViewportHistory = useCallback(() => {
    const nextHistory: PreviewViewportHistory = {
      past: [],
      present: INITIAL_STATE,
      future: [],
    }
    historyRef.current = nextHistory
    setHistory(nextHistory)
  }, [])
  const setCropPreset = useCallback((cropPreset: PreviewCropPreset) => commitState((current) => ({ ...current, cropPreset })), [commitState])
  const setDisplayMode = useCallback((displayMode: PreviewDisplayMode) => commitState((current) => ({ ...current, displayMode })), [commitState])
  const setMediaOffset = useCallback((mediaOffset: PreviewMediaOffset) => commitState((current) => ({ ...current, mediaOffset })), [commitState])
  const handleZoomIn = useCallback(() => commitState((current) => ({ ...current, zoom: clampZoom(current.zoom + 25) })), [commitState])
  const handleZoomOut = useCallback(() => commitState((current) => ({ ...current, zoom: clampZoom(current.zoom - 25) })), [commitState])
  const handleZoomReset = useCallback(() => commitState((current) => ({ ...current, zoom: 100 })), [commitState])
  const handleRotate = useCallback(() => commitState((current) => ({ ...current, rotation: (current.rotation + 90) % 360 })), [commitState])
  const handleFlipHorizontal = useCallback(() => commitState((current) => ({ ...current, flipX: !current.flipX })), [commitState])
  const handleFlipVertical = useCallback(() => commitState((current) => ({ ...current, flipY: !current.flipY })), [commitState])
  const handleResetView = useCallback(() => resetViewportEdits(), [resetViewportEdits])

  const handleMediaWheel = useCallback((event: WheelEvent<HTMLDivElement>, mediaType: MediaType) => {
    if (mediaType !== 'image' && mediaType !== 'video') return false
    // Plain wheel/touchpad movement belongs to the preview surface. Modifier +
    // wheel is the explicit zoom gesture and is recorded as one reversible edit.
    if (!event.ctrlKey && !event.metaKey) return false
    event.preventDefault()
    event.stopPropagation()
    return commitState((current) => ({
      ...current,
      zoom: clampZoom(current.zoom + (event.deltaY < 0 ? 25 : -25)),
    }))
  }, [commitState])

  const state = history.present
  const isEdited = state.zoom !== 100
    || state.rotation !== 0
    || state.flipX
    || state.flipY
    || state.displayMode !== 'fit'
    || state.cropPreset !== 'none'
    || state.mediaOffset.x !== 0
    || state.mediaOffset.y !== 0

  return {
    ...state,
    canRedoViewport: history.future.length > 0,
    canUndoViewport: history.past.length > 0,
    isEdited,
    setCropPreset,
    setDisplayMode,
    setMediaOffset,
    resetViewportEdits,
    resetViewportHistory,
    redoViewportEdit,
    undoViewportEdit,
    handleFlipHorizontal,
    handleFlipVertical,
    handleMediaWheel,
    handleResetView,
    handleRotate,
    handleZoomIn,
    handleZoomOut,
    handleZoomReset,
  }
}
