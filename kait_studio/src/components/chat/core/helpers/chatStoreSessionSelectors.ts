import type { ChatMessage as StoreChatMessage } from '../../../../stores/chatStore'
import type { StoreState } from '../../../../stores/useStore'

type SessionMessageState = Pick<StoreState, 'chatMessages' | 'chatMessagesBySession'>
type SessionLoadingState = Pick<StoreState, 'chatLoading' | 'chatLoadingBySession'>
type SessionDraftState = Pick<StoreState, 'chatInputDraft' | 'chatInputDraftBySession'>
type SessionIdentityState = Pick<StoreState, 'activeSessionKey' | 'sessionId'>

export function selectStoreSessionMessages(
  state: SessionMessageState,
  sessionKey: string
): StoreChatMessage[] {
  const sessionMessages = state.chatMessagesBySession[sessionKey]
  return Array.isArray(sessionMessages) ? sessionMessages : []
}

export function selectStoreMessagesBySessionKey(
  state: SessionMessageState,
  sessionKey: string
): StoreChatMessage[] {
  return state.chatMessagesBySession[sessionKey] || []
}

export function selectStoreSessionLoading(
  state: SessionLoadingState,
  sessionKey: string
): boolean {
  return Boolean(state.chatLoadingBySession[sessionKey] || false)
}

export function selectStoreLoadingBySessionKey(
  state: SessionLoadingState,
  sessionKey: string
): boolean {
  return Boolean(state.chatLoadingBySession[sessionKey] || false)
}

export function selectStoreSessionDraft(
  state: SessionDraftState,
  sessionKey: string
): string {
  const draftBySession = state.chatInputDraftBySession || {}
  const sessionDraft = draftBySession[sessionKey]
  return typeof sessionDraft === 'string' ? sessionDraft : ''
}

export function selectStoreDraftBySessionKey(
  state: SessionDraftState,
  sessionKey: string
): string {
  const draftBySession = state.chatInputDraftBySession || {}
  const sessionDraft = draftBySession[sessionKey]
  return typeof sessionDraft === 'string' ? sessionDraft : ''
}

export function selectStoreSessionKey(
  state: SessionIdentityState,
  fallbackSessionKey: string
): string {
  return state.activeSessionKey || fallbackSessionKey
}
