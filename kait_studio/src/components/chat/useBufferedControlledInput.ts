import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { schedulePostPaintIdle } from '../../utils/postPaintIdle'

export interface BufferedValueOptions {
  commit?: boolean
}

export interface UseBufferedControlledInputOptions {
  value: string
  onCommit: (next: string) => void
  debounceMs?: number
  scopeKey?: string
}

export interface UseBufferedControlledInputResult {
  bufferedValue: string
  setBufferedValue: (next: string, options?: BufferedValueOptions) => void
  clearBufferedValue: (options?: BufferedValueOptions) => void
  flushBufferedValue: () => void
  cancelPendingCommit: () => void
  beginComposition: () => void
  endComposition: (nextValue?: string) => void
}

const DEFAULT_BUFFER_SCOPE_KEY = '__default__'

const normalizeBufferedInputScopeKey = (scopeKey?: string): string => {
  const normalized = typeof scopeKey === 'string' ? scopeKey.trim() : ''
  return normalized || DEFAULT_BUFFER_SCOPE_KEY
}

export function useBufferedControlledInput({
  value,
  onCommit,
  debounceMs = 30,
  scopeKey,
}: UseBufferedControlledInputOptions): UseBufferedControlledInputResult {
  const normalizedScopeKey = normalizeBufferedInputScopeKey(scopeKey)
  const [bufferedValueState, setBufferedValueState] = useState(value)
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const deferredCommitCancelRef = useRef<(() => void) | null>(null)
  const internalSyncRef = useRef(false)
  const compositionActiveRef = useRef(false)
  const latestBufferedValueRef = useRef(value)
  const latestExternalValueRef = useRef(value)
  const latestOnCommitRef = useRef(onCommit)
  const latestScopeKeyRef = useRef(normalizedScopeKey)

  useEffect(() => {
    latestBufferedValueRef.current = bufferedValueState
  }, [bufferedValueState])

  const cancelPendingCommit = useCallback(() => {
    if (debounceTimerRef.current) {
      clearTimeout(debounceTimerRef.current)
      debounceTimerRef.current = null
    }
    if (deferredCommitCancelRef.current) {
      deferredCommitCancelRef.current()
      deferredCommitCancelRef.current = null
    }
  }, [])

  useLayoutEffect(() => {
    const previousScopeKey = latestScopeKeyRef.current
    const scopeChanged = previousScopeKey !== normalizedScopeKey

    if (scopeChanged) {
      const previousBufferedValue = latestBufferedValueRef.current
      const previousExternalValue = latestExternalValueRef.current
      const previousOnCommit = latestOnCommitRef.current

      cancelPendingCommit()
      compositionActiveRef.current = false
      if (previousBufferedValue !== previousExternalValue) {
        internalSyncRef.current = true
        previousOnCommit(previousBufferedValue)
      }

      latestScopeKeyRef.current = normalizedScopeKey
      latestOnCommitRef.current = onCommit
      latestExternalValueRef.current = value
      if (value !== latestBufferedValueRef.current) {
        latestBufferedValueRef.current = value
        setBufferedValueState(value)
      }
      return
    }

    latestOnCommitRef.current = onCommit
    latestExternalValueRef.current = value
    if (value !== latestBufferedValueRef.current) {
      cancelPendingCommit()
      latestBufferedValueRef.current = value
      setBufferedValueState(value)
    }
  }, [cancelPendingCommit, normalizedScopeKey, onCommit, value])

  const commitValue = useCallback((next: string) => {
    cancelPendingCommit()
    if (latestExternalValueRef.current === next) return
    internalSyncRef.current = true
    latestOnCommitRef.current(next)
  }, [cancelPendingCommit])

  const scheduleCommit = useCallback((next: string) => {
    cancelPendingCommit()

    if (debounceMs <= 0) {
      commitValue(next)
      return
    }

    debounceTimerRef.current = setTimeout(() => {
      debounceTimerRef.current = null
      deferredCommitCancelRef.current = schedulePostPaintIdle(() => {
        deferredCommitCancelRef.current = null
        if (latestExternalValueRef.current === next) return
        internalSyncRef.current = true
        latestOnCommitRef.current(next)
      })
    }, debounceMs)
  }, [cancelPendingCommit, commitValue, debounceMs])

  const setBufferedValue = useCallback((next: string, options?: BufferedValueOptions) => {
    latestBufferedValueRef.current = next
    setBufferedValueState(next)

    if (options?.commit) {
      commitValue(next)
      return
    }

    if (compositionActiveRef.current) {
      cancelPendingCommit()
      return
    }

    scheduleCommit(next)
  }, [cancelPendingCommit, commitValue, scheduleCommit])

  const clearBufferedValue = useCallback((options?: BufferedValueOptions) => {
    setBufferedValue('', options)
  }, [setBufferedValue])

  const flushBufferedValue = useCallback(() => {
    commitValue(latestBufferedValueRef.current)
  }, [commitValue])

  const beginComposition = useCallback(() => {
    compositionActiveRef.current = true
    cancelPendingCommit()
  }, [cancelPendingCommit])

  const endComposition = useCallback((nextValue?: string) => {
    if (typeof nextValue === 'string' && nextValue !== latestBufferedValueRef.current) {
      latestBufferedValueRef.current = nextValue
      setBufferedValueState(nextValue)
    }
    compositionActiveRef.current = false
    scheduleCommit(latestBufferedValueRef.current)
  }, [scheduleCommit])

  useEffect(() => {
    if (internalSyncRef.current) {
      internalSyncRef.current = false
      return
    }

    if (value !== latestBufferedValueRef.current) {
      latestBufferedValueRef.current = value
      setBufferedValueState(value)
    }
  }, [value])

  useEffect(() => {
    return () => {
      cancelPendingCommit()
    }
  }, [cancelPendingCommit])

  return {
    bufferedValue: bufferedValueState,
    setBufferedValue,
    clearBufferedValue,
    flushBufferedValue,
    cancelPendingCommit,
    beginComposition,
    endComposition,
  }
}
