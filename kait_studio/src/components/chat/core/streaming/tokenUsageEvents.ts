import type { MessageMetadata } from '../../utils/messageHelpers'
import {
  normalizeTokenGridFromEvent,
  normalizeTokenGridFromUsageEvent,
  type TokenGridState,
} from '../../utils/tokenGrid'
import {
  applyTokenUsageEventToSession,
  createEmptyTokenSessionState,
  type TokenSessionState,
} from '../../utils/tokenSession'
import type { ChatMessage, SSEEventData } from '../types'
import type { CurrentTurnProjectionMessageUpdater } from './currentTurnProjection'

interface HandleTokenUsageEventParams {
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  tokenGridBySession: Record<string, TokenGridState | null>
  tokenSessionBySession: Record<string, TokenSessionState | null>
  setTokenGridForSession: (sessionKey: string, next: TokenGridState | null) => void
  setTokenSessionForSession: (sessionKey: string, next: TokenSessionState | null) => void
  updateLastChatMessage: (updater: unknown, sessionKey?: string | null) => void
  applyCurrentTurnProjectionAction?: CurrentTurnProjectionMessageUpdater
}

function handleTokenGridUpdate({
  data,
  resolvedSessionKey,
  tokenGridBySession,
  setTokenGridForSession,
  updateLastChatMessage,
  applyCurrentTurnProjectionAction,
}: HandleTokenUsageEventParams): boolean {
  const nextGrid = normalizeTokenGridFromEvent(
    data,
    tokenGridBySession[resolvedSessionKey] || null
  )
  if (nextGrid) {
    setTokenGridForSession(resolvedSessionKey, nextGrid)
  }

  // token_grid_update is often the only live event emitted for the final
  // provider request footprint. Patch the active message too so the live
  // projection and later history reload resolve the same token_usage.tool_context
  // shape instead of showing a transient tools segment without per-tool details.
  const tokenUsage = data?.token_usage
  const promptSnapshot = data?.prompt_snapshot
  const contextTokenTrace = data?.context_token_trace
  const toolContextTrace = data?.tool_context_trace
  if (tokenUsage || promptSnapshot || contextTokenTrace || toolContextTrace) {
    const patchGridMetadata = (prev: Partial<ChatMessage>) => ({
      metadata: {
        ...(prev.metadata || {}),
        ...(tokenUsage ? { token_usage: tokenUsage } : {}),
        ...(promptSnapshot ? { prompt_snapshot: promptSnapshot } : {}),
        ...(contextTokenTrace ? { context_token_trace: contextTokenTrace } : {}),
        ...(toolContextTrace ? { tool_context_trace: toolContextTrace } : {}),
      } as MessageMetadata,
    })
    if (applyCurrentTurnProjectionAction) {
      applyCurrentTurnProjectionAction(
        'patchUsageMetadata',
        patchGridMetadata,
        resolvedSessionKey,
        { eventType: 'token_usage', source: 'token_grid_update_events' }
      )
    } else {
      updateLastChatMessage(patchGridMetadata, resolvedSessionKey)
    }
  }
  return true
}

function handleTokenUsage({
  data,
  resolvedSessionKey,
  tokenGridBySession,
  tokenSessionBySession,
  setTokenGridForSession,
  setTokenSessionForSession,
  updateLastChatMessage,
  applyCurrentTurnProjectionAction,
}: HandleTokenUsageEventParams): boolean {
  const nextGrid = normalizeTokenGridFromUsageEvent(
    data,
    tokenGridBySession[resolvedSessionKey] || null
  )
  if (nextGrid) {
    setTokenGridForSession(resolvedSessionKey, nextGrid)
  }

  const nextSession = applyTokenUsageEventToSession(
    data,
    tokenSessionBySession[resolvedSessionKey] || createEmptyTokenSessionState()
  )
  if (nextSession) {
    setTokenSessionForSession(resolvedSessionKey, nextSession)
  }

  const usage = data?.usage
  const tokenUsage = data?.token_usage
  const contextTokenTrace = data?.context_token_trace
  const toolContextTrace = data?.tool_context_trace
  if (usage || tokenUsage || contextTokenTrace || toolContextTrace) {
    const patchUsageMetadata = (prev: Partial<ChatMessage>) => ({
      metadata: {
        ...(prev.metadata || {}),
        ...(usage ? { usage } : {}),
        ...(tokenUsage ? { token_usage: tokenUsage } : {}),
        ...(contextTokenTrace ? { context_token_trace: contextTokenTrace } : {}),
        ...(toolContextTrace ? { tool_context_trace: toolContextTrace } : {}),
      } as MessageMetadata,
    })
    if (applyCurrentTurnProjectionAction) {
      applyCurrentTurnProjectionAction(
        'patchUsageMetadata',
        patchUsageMetadata,
        resolvedSessionKey,
        { eventType: 'token_usage', source: 'token_usage_events' }
      )
    } else {
      updateLastChatMessage(patchUsageMetadata, resolvedSessionKey)
    }
  }
  return true
}

export function handleTokenUsageStreamEvent(
  params: HandleTokenUsageEventParams
): boolean {
  switch (params.eventType) {
    case 'token_grid_update':
      return handleTokenGridUpdate(params)
    case 'token_usage':
      return handleTokenUsage(params)
    default:
      return false
  }
}
