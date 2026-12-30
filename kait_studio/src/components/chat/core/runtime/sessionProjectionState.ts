import type { RuntimeResidue } from '../../utils/streaming/persistence'
import type { TokenGridState } from '../../utils/tokenGrid'
import type { TokenSessionState } from '../../utils/tokenSession'
import { resolveSessionAliasChain } from '../session/sessionAliasResolution'
import { areHitlRequestsEquivalent } from '../session/sessionHitlRequestPolicy'
import type { HITLRequest, StreamingPhase } from '../types'
import { areStreamingPhasesEqual } from './streamingPhaseEquality'

export function shouldProjectSessionUpdateToActiveSession(params: {
  activeSessionKey: string | null | undefined
  sessionKey: string
  sessionAliases?: ReadonlyMap<string, string> | null
}): boolean {
  const { activeSessionKey, sessionKey, sessionAliases } = params
  if (activeSessionKey === sessionKey) return true
  if (!activeSessionKey || !sessionKey || !sessionAliases) return false
  return activeSessionKey === resolveSessionAliasChain(sessionAliases, sessionKey)
}

export function updateStreamingPhaseProjectionState(
  streamingPhaseBySession: Record<string, StreamingPhase>,
  sessionKey: string,
  phase: StreamingPhase,
): boolean {
  const previous = streamingPhaseBySession[sessionKey]
  if (areStreamingPhasesEqual(previous, phase)) return false
  streamingPhaseBySession[sessionKey] = phase
  return true
}

function updateNullableSessionProjectionState<T>(
  projectionBySession: Record<string, T | null>,
  sessionKey: string,
  next: T | null,
): boolean {
  const previous = projectionBySession[sessionKey] || null
  if (Object.is(previous, next)) return false
  if (next) {
    projectionBySession[sessionKey] = next
  } else {
    delete projectionBySession[sessionKey]
  }
  return true
}

export function updateTokenGridProjectionState(
  tokenGridBySession: Record<string, TokenGridState | null>,
  sessionKey: string,
  next: TokenGridState | null,
): boolean {
  return updateNullableSessionProjectionState(tokenGridBySession, sessionKey, next)
}

export function updateTokenSessionProjectionState(
  tokenSessionBySession: Record<string, TokenSessionState | null>,
  sessionKey: string,
  next: TokenSessionState | null,
): boolean {
  return updateNullableSessionProjectionState(tokenSessionBySession, sessionKey, next)
}

/**
 * Residue arrives freshly deserialized on every poll, so reference equality would
 * report a change every tick and re-render the rail ~40 times a minute for a
 * banner whose content never moved. Compare what the rail actually reads.
 */
function areHitlResiduesEquivalent(
  previous: RuntimeResidue | null,
  next: RuntimeResidue | null,
): boolean {
  if (!previous && !next) return true
  if (!previous || !next) return false
  return (
    (previous.execution_id || '') === (next.execution_id || '') &&
    (previous.checkpoint_id || '') === (next.checkpoint_id || '') &&
    (previous.message || '') === (next.message || '') &&
    (previous.tool_name || '') === (next.tool_name || '') &&
    (previous.reason || '') === (next.reason || '') &&
    Boolean(previous.recoverable) === Boolean(next.recoverable)
  )
}

export function updateHitlResidueProjectionState(
  hitlResidueBySession: Record<string, RuntimeResidue | null>,
  sessionKey: string,
  next: RuntimeResidue | null,
): boolean {
  const previous = hitlResidueBySession[sessionKey] || null
  if (areHitlResiduesEquivalent(previous, next)) return false
  if (next) {
    hitlResidueBySession[sessionKey] = next
  } else {
    delete hitlResidueBySession[sessionKey]
  }
  return true
}

export function updateHitlProjectionState(params: {
  hitlRequestBySession: Record<string, HITLRequest | null>
  hitlVisibleBySession: Record<string, boolean>
  sessionKey: string
  request: HITLRequest | null
  visible: boolean
}): boolean {
  const {
    hitlRequestBySession,
    hitlVisibleBySession,
    sessionKey,
    request,
    visible,
  } = params
  const previousRequest = hitlRequestBySession[sessionKey] || null
  const previousVisible = Boolean(hitlVisibleBySession[sessionKey])
  if (areHitlRequestsEquivalent(previousRequest, request) && previousVisible === visible) return false
  hitlRequestBySession[sessionKey] = request
  hitlVisibleBySession[sessionKey] = visible
  return true
}
