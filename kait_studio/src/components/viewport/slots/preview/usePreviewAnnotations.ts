import { useCallback, useMemo, useRef, useState } from 'react'

export type PreviewAnnotationTool = 'pen' | 'highlighter' | 'eraser'

export interface PreviewAnnotationPoint {
  x: number
  y: number
}

export interface PreviewAnnotationStroke {
  id: string
  tool: PreviewAnnotationTool
  color: string
  size: number
  points: PreviewAnnotationPoint[]
}

export type PreviewAnnotationDraft = PreviewAnnotationStroke

export interface PreviewAnnotationState {
  tool: PreviewAnnotationTool
  color: string
  size: number
  strokes: PreviewAnnotationStroke[]
}

export interface PreviewAnnotationController extends PreviewAnnotationState {
  canRedo: boolean
  canUndo: boolean
  hasAnnotations: boolean
  clearAnnotations: () => boolean
  removeLastAnnotation: () => boolean
  redoLastAnnotation: () => boolean
  resetAnnotationHistory: () => void
  setColor: (color: string) => void
  setSize: (size: number) => void
  setTool: (tool: PreviewAnnotationTool) => void
  commitStroke: (stroke: PreviewAnnotationDraft) => boolean
}

const DEFAULT_COLOR = '#f97316'
const DEFAULT_SIZE = 5
const MAX_STROKES = 300
const MAX_HISTORY_STATES = 100
const MIN_BRUSH_SIZE = 2
const MAX_BRUSH_SIZE = 48

function clampBrushSize(size: number): number {
  if (!Number.isFinite(size)) return DEFAULT_SIZE
  return Math.max(MIN_BRUSH_SIZE, Math.min(MAX_BRUSH_SIZE, Math.round(size)))
}

function normalizeStroke(stroke: PreviewAnnotationDraft): PreviewAnnotationStroke | null {
  if (stroke.points.length < 2) return null
  return {
    ...stroke,
    size: clampBrushSize(stroke.size),
  }
}

interface PreviewAnnotationHistory {
  past: PreviewAnnotationStroke[][]
  present: PreviewAnnotationStroke[]
  future: PreviewAnnotationStroke[][]
}

const INITIAL_HISTORY: PreviewAnnotationHistory = {
  past: [],
  present: [],
  future: [],
}

function pushHistorySnapshot(
  current: PreviewAnnotationHistory,
  nextStrokes: PreviewAnnotationStroke[],
): PreviewAnnotationHistory {
  return {
    past: [...current.past.slice(-(MAX_HISTORY_STATES - 1)), current.present],
    present: nextStrokes,
    future: [],
  }
}

export function usePreviewAnnotations(): PreviewAnnotationController {
  const [tool, setTool] = useState<PreviewAnnotationTool>('pen')
  const [color, setColor] = useState(DEFAULT_COLOR)
  const [size, setSizeState] = useState(DEFAULT_SIZE)
  const [history, setHistory] = useState<PreviewAnnotationHistory>(INITIAL_HISTORY)
  const historyRef = useRef(history)

  const updateHistory = useCallback((nextHistory: PreviewAnnotationHistory) => {
    historyRef.current = nextHistory
    setHistory(nextHistory)
  }, [])

  const clearAnnotations = useCallback((): boolean => {
    const current = historyRef.current
    if (current.present.length === 0) return false
    updateHistory(pushHistorySnapshot(current, []))
    return true
  }, [updateHistory])

  const removeLastAnnotation = useCallback((): boolean => {
    const current = historyRef.current
    const previous = current.past[current.past.length - 1]
    if (!previous) return false
    updateHistory({
      past: current.past.slice(0, -1),
      present: previous,
      future: [current.present, ...current.future].slice(0, MAX_HISTORY_STATES),
    })
    return true
  }, [updateHistory])

  const redoLastAnnotation = useCallback((): boolean => {
    const current = historyRef.current
    const next = current.future[0]
    if (!next) return false
    updateHistory({
      past: [...current.past.slice(-(MAX_HISTORY_STATES - 1)), current.present],
      present: next,
      future: current.future.slice(1),
    })
    return true
  }, [updateHistory])

  const resetAnnotationHistory = useCallback(() => {
    updateHistory(INITIAL_HISTORY)
  }, [updateHistory])

  const setSize = useCallback((nextSize: number) => {
    setSizeState(clampBrushSize(nextSize))
  }, [])

  const commitStroke = useCallback((stroke: PreviewAnnotationDraft): boolean => {
    const normalized = normalizeStroke(stroke)
    if (!normalized) return false
    const current = historyRef.current
    updateHistory(pushHistorySnapshot(current, [
      ...current.present.slice(Math.max(0, current.present.length - MAX_STROKES + 1)),
      normalized,
    ]))
    return true
  }, [updateHistory])

  return useMemo(() => ({
    tool,
    color,
    size,
    strokes: history.present,
    canRedo: history.future.length > 0,
    canUndo: history.past.length > 0,
    hasAnnotations: history.present.length > 0,
    clearAnnotations,
    removeLastAnnotation,
    redoLastAnnotation,
    resetAnnotationHistory,
    setColor,
    setSize,
    setTool,
    commitStroke,
  }), [clearAnnotations, color, commitStroke, history, redoLastAnnotation, removeLastAnnotation, resetAnnotationHistory, size, tool, setSize])
}
