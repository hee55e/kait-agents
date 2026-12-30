import { useCallback, useMemo, useRef, useState } from 'react'

const MAX_EDIT_HISTORY_ENTRIES = 200

interface PreviewEditHistoryController {
  canRedo: boolean
  canUndo: boolean
  clear: () => void
  pushAnnotationEdit: () => void
  pushViewportEdit: () => void
  redo: () => boolean
  undo: () => boolean
}

interface PreviewEditHistoryActions {
  redoAnnotation: () => boolean
  redoViewport: () => boolean
  undoAnnotation: () => boolean
  undoViewport: () => boolean
}

type PreviewEditOwner = 'annotation' | 'viewport'

export function usePreviewEditHistory({
  redoAnnotation,
  redoViewport,
  undoAnnotation,
  undoViewport,
}: PreviewEditHistoryActions): PreviewEditHistoryController {
  const [past, setPast] = useState<PreviewEditOwner[]>([])
  const [future, setFuture] = useState<PreviewEditOwner[]>([])
  const pastRef = useRef(past)
  const futureRef = useRef(future)

  const updateHistory = useCallback((nextPast: PreviewEditOwner[], nextFuture: PreviewEditOwner[]) => {
    pastRef.current = nextPast
    futureRef.current = nextFuture
    setPast(nextPast)
    setFuture(nextFuture)
  }, [])

  const pushEdit = useCallback((owner: PreviewEditOwner) => {
    updateHistory(
      [...pastRef.current.slice(-(MAX_EDIT_HISTORY_ENTRIES - 1)), owner],
      [],
    )
  }, [updateHistory])

  const undo = useCallback((): boolean => {
    const owner = pastRef.current[pastRef.current.length - 1]
    if (!owner) return false
    const handled = owner === 'annotation' ? undoAnnotation() : undoViewport()
    if (!handled) return false
    updateHistory(
      pastRef.current.slice(0, -1),
      [owner, ...futureRef.current].slice(0, MAX_EDIT_HISTORY_ENTRIES),
    )
    return true
  }, [undoAnnotation, undoViewport, updateHistory])

  const redo = useCallback((): boolean => {
    const owner = futureRef.current[0]
    if (!owner) return false
    const handled = owner === 'annotation' ? redoAnnotation() : redoViewport()
    if (!handled) return false
    updateHistory(
      [...pastRef.current.slice(-(MAX_EDIT_HISTORY_ENTRIES - 1)), owner],
      futureRef.current.slice(1),
    )
    return true
  }, [redoAnnotation, redoViewport, updateHistory])

  const clear = useCallback(() => updateHistory([], []), [updateHistory])

  return useMemo(() => ({
    canRedo: future.length > 0,
    canUndo: past.length > 0,
    clear,
    pushAnnotationEdit: () => pushEdit('annotation'),
    pushViewportEdit: () => pushEdit('viewport'),
    redo,
    undo,
  }), [clear, future.length, past.length, pushEdit, redo, undo])
}
