import type { TokenGridState } from '../../utils/tokenGrid'
import {
  beginTokenSessionRun,
  createEmptyTokenSessionState,
  type TokenSessionState,
} from '../../utils/tokenSession'
import {
  clearInputInjectionBoundarySessionState,
  type InputInjectionBoundaryRuntimeState,
} from './inputInjectionBoundary'

type ClearInputInjectionBoundaryOptions = NonNullable<
  Parameters<typeof clearInputInjectionBoundarySessionState>[2]
>

export interface StreamStartupResetParams {
  sessionKey: string
  streamingContentBySession: Record<string, string>
  nodeTerminalBySession: Record<string, boolean>
  inputInjectionBoundaryState: InputInjectionBoundaryRuntimeState
  tokenSessionBySession: Record<string, TokenSessionState | null>
  invalidateSessionHistoryCache: (sessionKey: string) => void
  flushPendingStreamBlocksForSession: (sessionKey: string) => void
  resetStreamBlocks: (sessionKey: string) => void
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  setTokenSessionForSession: (sessionKey: string, next: TokenSessionState) => void
  resetStreamingUrlDetector: () => void
  inputInjectionBoundaryOptions?: ClearInputInjectionBoundaryOptions
}

export function resetStreamStartupState({
  sessionKey,
  streamingContentBySession,
  nodeTerminalBySession,
  inputInjectionBoundaryState,
  tokenSessionBySession,
  invalidateSessionHistoryCache,
  flushPendingStreamBlocksForSession,
  resetStreamBlocks,
  setTokenGridForSession,
  setTokenSessionForSession,
  resetStreamingUrlDetector,
  inputInjectionBoundaryOptions,
}: StreamStartupResetParams): void {
  invalidateSessionHistoryCache(sessionKey)
  streamingContentBySession[sessionKey] = ''
  delete nodeTerminalBySession[sessionKey]
  clearInputInjectionBoundarySessionState(
    inputInjectionBoundaryState,
    sessionKey,
    inputInjectionBoundaryOptions
  )
  // Token deltas are paint-buffered. A restart/continuation can attach a new
  // execution before the next animation frame; resetStreamBlocks clears that
  // buffer, so flush it into the current assistant owner before resetting the
  // runtime accumulator. Otherwise only the last painted token (often one
  // Korean character) survives the handoff.
  flushPendingStreamBlocksForSession(sessionKey)
  resetStreamBlocks(sessionKey)
  setTokenGridForSession(sessionKey, null)
  setTokenSessionForSession(
    sessionKey,
    beginTokenSessionRun(tokenSessionBySession[sessionKey] || createEmptyTokenSessionState())
  )
  resetStreamingUrlDetector()
}
