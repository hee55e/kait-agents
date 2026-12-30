import type { HITLRequest, StreamingPhase } from '../types'
import type { RuntimeResidue } from '../../utils/streaming/persistence'
import type { TokenGridState } from '../../utils/tokenGrid'
import type { TokenSessionState } from '../../utils/tokenSession'

type Listener = () => void

export type ChatRuntimeMutationType =
  | 'streaming_phase'
  | 'token_grid'
  | 'token_session'
  | 'hitl'
  | 'session_key_migration'
  | 'reset'
  | 'manual'

export interface ChatRuntimeMutation {
  type: ChatRuntimeMutationType
  sessionKey?: string | null
  previousSessionKey?: string | null
  reason?: string | null
}

export interface ChatRuntimeState {
  /**
   * Monotonic live-projection clock. This is intentionally not a durable history
   * clock; backend journal/canonical_turn_transcript remains the completed-history SSOT.
   */
  revision: number
  lastMutation: ChatRuntimeMutation | null
  streamingPhaseBySession: Record<string, StreamingPhase>
  tokenGridBySession: Record<string, TokenGridState | null>
  tokenSessionBySession: Record<string, TokenSessionState | null>
  hitlRequestBySession: Record<string, HITLRequest | null>
  hitlVisibleBySession: Record<string, boolean>
  /**
   * What the backend reports about an execution that stopped *while* an approval
   * was outstanding. This is not an actionable request — the capability is gone —
   * but it is the only evidence the owner has that a turn is waiting to be
   * recovered rather than silently finished. Without a home here it was computed
   * end to end and then dropped, so a refresh showed nothing at all.
   */
  hitlResidueBySession: Record<string, RuntimeResidue | null>
}

export type ChatRuntimeStateUpdater = (prev: ChatRuntimeState) => ChatRuntimeState

export type OnChangeChatRuntimeState = (args: {
  newState: ChatRuntimeState
  oldState: ChatRuntimeState
  mutation: ChatRuntimeMutation | null
}) => void

export interface ChatRuntimeStore {
  getState: () => ChatRuntimeState
  setState: (updater: ChatRuntimeStateUpdater, mutation?: ChatRuntimeMutation | null) => void
  subscribe: (listener: Listener) => () => void
}

export const IDLE_STREAMING_PHASE: StreamingPhase = Object.freeze({
  phase: 'idle',
  toolName: null,
  processorName: null,
  step: null,
  startTime: null,
})

export function createDefaultChatRuntimeState(): ChatRuntimeState {
  return {
    revision: 0,
    lastMutation: null,
    streamingPhaseBySession: {},
    tokenGridBySession: {},
    tokenSessionBySession: {},
    hitlRequestBySession: {},
    hitlVisibleBySession: {},
    hitlResidueBySession: {},
  }
}

export function createChatRuntimeStore(
  initialState: ChatRuntimeState = createDefaultChatRuntimeState(),
  onChange: OnChangeChatRuntimeState = onChangeChatRuntimeState,
): ChatRuntimeStore {
  let state = initialState
  const listeners = new Set<Listener>()

  return {
    getState: () => state,
    setState: (updater, mutation = null) => {
      const previous = state
      const next = updater(previous)
      if (Object.is(next, previous)) return
      state = next
      onChange({ newState: next, oldState: previous, mutation })
      for (const listener of listeners) listener()
    },
    subscribe: (listener) => {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}

/**
 * Live runtime side-effect chokepoint.
 *
 * Deliberately no-ops today: frontend runtime state may drive UI projection side
 * effects through explicit subscribers, but it must never persist completed
 * conversation history or mint canonical transcript/tool rows. Those remain owned
 * by backend journal/projection contracts.
 */
export function onChangeChatRuntimeState(_args: {
  newState: ChatRuntimeState
  oldState: ChatRuntimeState
  mutation: ChatRuntimeMutation | null
}): void {
  // Reserved for live-projection-only observers. Do not write durable history here.
}

export const chatRuntimeStore = createChatRuntimeStore()

const clearRecord = <T>(record: Record<string, T>): void => {
  Object.keys(record).forEach((key) => {
    delete record[key]
  })
}

export function notifyChatRuntimeMutation(mutation: ChatRuntimeMutation): void {
  chatRuntimeStore.setState(
    (previous) => ({
      ...previous,
      revision: previous.revision + 1,
      lastMutation: mutation,
    }),
    mutation,
  )
}

export function clearChatRuntimeLiveProjectionState(reason: string = 'test_reset'): void {
  const state = chatRuntimeStore.getState()
  clearRecord(state.streamingPhaseBySession)
  clearRecord(state.tokenGridBySession)
  clearRecord(state.tokenSessionBySession)
  clearRecord(state.hitlRequestBySession)
  clearRecord(state.hitlVisibleBySession)
  clearRecord(state.hitlResidueBySession)
  notifyChatRuntimeMutation({ type: 'reset', reason })
}

export function readStreamingPhaseForSession(
  state: Pick<ChatRuntimeState, 'streamingPhaseBySession'>,
  sessionKey: string | null | undefined,
): StreamingPhase {
  if (!sessionKey) return IDLE_STREAMING_PHASE
  return state.streamingPhaseBySession[sessionKey] || IDLE_STREAMING_PHASE
}

export function readTokenGridForSession(
  state: Pick<ChatRuntimeState, 'tokenGridBySession'>,
  sessionKey: string | null | undefined,
): TokenGridState | null {
  if (!sessionKey) return null
  return state.tokenGridBySession[sessionKey] || null
}

export function readTokenSessionForSession(
  state: Pick<ChatRuntimeState, 'tokenSessionBySession'>,
  sessionKey: string | null | undefined,
): TokenSessionState | null {
  if (!sessionKey) return null
  return state.tokenSessionBySession[sessionKey] || null
}

export function readHitlRequestForSession(
  state: Pick<ChatRuntimeState, 'hitlRequestBySession'>,
  sessionKey: string | null | undefined,
): HITLRequest | null {
  if (!sessionKey) return null
  return state.hitlRequestBySession[sessionKey] || null
}

export function readHitlVisibleForSession(
  state: Pick<ChatRuntimeState, 'hitlVisibleBySession'>,
  sessionKey: string | null | undefined,
): boolean {
  if (!sessionKey) return false
  return Boolean(state.hitlVisibleBySession[sessionKey])
}

export function readHitlResidueForSession(
  state: Pick<ChatRuntimeState, 'hitlResidueBySession'>,
  sessionKey: string | null | undefined,
): RuntimeResidue | null {
  if (!sessionKey) return null
  return state.hitlResidueBySession[sessionKey] || null
}
