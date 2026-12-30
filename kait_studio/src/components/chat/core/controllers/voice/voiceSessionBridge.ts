export interface MutableRef<T> {
  current: T
}

export interface VoiceSessionRefs {
  cancelRef: MutableRef<(() => void) | null>
  exitModeRef: MutableRef<(() => boolean) | null>
  isModeActiveRef: MutableRef<boolean>
  sessionSeedRef: MutableRef<string | null>
  sessionSeedPromiseRef: MutableRef<Promise<string | null> | null>
  turnSessionByIdRef: MutableRef<Map<string, string>>
  activeTurnIdRef: MutableRef<string | null>
  turnStartedRef: MutableRef<Set<string>>
  turnLastTranscriptRef: MutableRef<Map<string, string>>
}

export function resetVoiceSessionSeedState(refs: VoiceSessionRefs): void {
  refs.sessionSeedRef.current = null
  refs.sessionSeedPromiseRef.current = null
}

export function closeVoiceSessionBoundary(refs: VoiceSessionRefs): void {
  resetVoiceSessionSeedState(refs)
  try {
    // Hook-level exit is idempotent and reads its synchronous ref, avoiding the
    // projected React-state lag that previously made a fast session switch miss exit.
    const didExitVoiceMode = refs.exitModeRef.current?.() ?? false
    refs.isModeActiveRef.current = false
    if (didExitVoiceMode) return
    refs.cancelRef.current?.()
  } catch {
    // Ignore voice cancellation errors during session boundary transitions.
  }
}

export function resetVoiceSessionForOwnerChange(refs: VoiceSessionRefs): void {
  resetVoiceSessionSeedState(refs)
}
