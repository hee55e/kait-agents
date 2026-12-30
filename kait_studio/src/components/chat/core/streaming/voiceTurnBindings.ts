interface MutableRef<T> {
  current: T
}

export interface VoiceTurnBindingState {
  voiceTurnSessionById: Map<string, string>
  voiceTurnStarted: Set<string>
  voiceTurnLastTranscript: Map<string, string>
  activeVoiceTurnIdRef: MutableRef<string | null>
}

export function clearVoiceTurnBindingState(
  state: VoiceTurnBindingState,
  sessionKey?: string | null,
): void {
  if (!sessionKey) {
    state.voiceTurnSessionById.clear()
    state.activeVoiceTurnIdRef.current = null
    state.voiceTurnStarted.clear()
    state.voiceTurnLastTranscript.clear()
    return
  }

  for (const [turnId, boundSessionKey] of state.voiceTurnSessionById.entries()) {
    if (boundSessionKey !== sessionKey) continue
    state.voiceTurnSessionById.delete(turnId)
    state.voiceTurnStarted.delete(turnId)
    state.voiceTurnLastTranscript.delete(turnId)
    if (state.activeVoiceTurnIdRef.current === turnId) {
      state.activeVoiceTurnIdRef.current = null
    }
  }
}

export type VoiceTranscriptResolution =
  | {
      accepted: true
      transcript: string
      sessionKey: string
      activeTurnId: string
    }
  | {
      accepted: false
      reason: 'missing_active_turn' | 'turn_not_started' | 'empty_transcript' | 'duplicate_transcript' | 'stale_shorter_transcript'
    }

export function resolveActiveVoiceTranscript(params: {
  activeTurnId: string | null | undefined
  voiceTurnStarted: Set<string>
  voiceTurnLastTranscript: Map<string, string>
  voiceTurnSessionById: Map<string, string>
  text: string
  fallbackSessionKey: string
}): VoiceTranscriptResolution {
  const activeTurnId = params.activeTurnId || ''
  if (!activeTurnId) return { accepted: false, reason: 'missing_active_turn' }
  if (!params.voiceTurnStarted.has(activeTurnId)) return { accepted: false, reason: 'turn_not_started' }

  const transcript = params.text.trim()
  if (!transcript) return { accepted: false, reason: 'empty_transcript' }

  const lastTranscript = params.voiceTurnLastTranscript.get(activeTurnId) || ''
  if (lastTranscript === transcript) return { accepted: false, reason: 'duplicate_transcript' }
  if (lastTranscript && transcript.length < lastTranscript.length) {
    return { accepted: false, reason: 'stale_shorter_transcript' }
  }

  params.voiceTurnLastTranscript.set(activeTurnId, transcript)
  return {
    accepted: true,
    transcript,
    activeTurnId,
    sessionKey: params.voiceTurnSessionById.get(activeTurnId) || params.fallbackSessionKey,
  }
}
