import type { SessionPlanningProjection } from '../../../../api/conversationCorpus.contract'

function normalizeSessionKey(value: string | null | undefined): string {
  return typeof value === 'string' ? value.trim() : ''
}

export interface ResolveSessionPlanningProjectionInput {
  projections?: Record<string, SessionPlanningProjection> | null
  sessionId?: string | null
  activeSessionKey?: string | null
  currentSessionId?: string | null
  scopedSessionId?: string | null
  initialSessionId?: string | null
}

export function resolveSessionPlanningProjectionKey({
  projections,
  sessionId,
  activeSessionKey,
  currentSessionId,
  scopedSessionId,
  initialSessionId,
}: ResolveSessionPlanningProjectionInput): string | null {
  const candidates = [
    sessionId,
    currentSessionId,
    scopedSessionId,
    activeSessionKey,
    initialSessionId,
  ]
    .map(normalizeSessionKey)
    .filter(Boolean)

  if (projections) {
    const matched = candidates.find((candidate) => Object.prototype.hasOwnProperty.call(projections, candidate))
    if (matched) return matched
  }

  return candidates[0] || null
}

export function resolveSessionPlanningProjection(
  input: ResolveSessionPlanningProjectionInput,
): SessionPlanningProjection | null {
  const key = resolveSessionPlanningProjectionKey(input)
  return key && input.projections ? input.projections[key] ?? null : null
}
