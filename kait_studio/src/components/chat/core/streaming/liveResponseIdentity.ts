import type { ChatMessage } from '../types'
import {
  applyTraceIdentityToMetadata,
  resolveTraceIdentityFromUnknown,
} from '../../contracts/traceIdentity'
import { extractMessageExecutionId } from '../session/sessionMessageExecutionIdentity'

/**
 * The single rule for attaching a live execution identity to the assistant message that is
 * currently streaming.
 *
 * Why this file exists: `kait-login` was the first surface that needed to know *which* live turn
 * its card belonged to, so the binding was written inside the `response_login_offer_ready` branch
 * of the stream event dispatcher. Every later surface that needed the same identity (`kait-secret`,
 * and whatever is added next) inherited nothing, because the rule lived inside one event handler
 * instead of in the stream lifecycle. Each surface then re-derived the same requirement on its own
 * and hit the same failure: a card that only appears after the turn completes, or never — the
 * fence falling back to a raw code block while the reply is still streaming.
 *
 * The identity itself was never missing. The transport knows the execution id before the first
 * token arrives. What was missing was a shared place that decides how that identity lands on a
 * live message. Callers now supply identity — the event dispatcher when the server sends a hint,
 * the stream transport the moment it learns the execution id — and this function owns the decision.
 *
 * Contract: adding a surface must not require editing this file. A surface that needs the live
 * turn identity declares `requiresLoginScope` in the surface catalog and receives the scope that
 * this binding makes readable; it does not get its own binding path.
 */
export interface LiveResponseIdentity {
  executionId: string
  turnId?: string
}

/**
 * Returns the metadata patch that binds `identity` to `message`, or `null` when nothing should
 * change. `null` is the answer for every case that is not "this live assistant message, not yet
 * bound, and not owned by a different turn" — callers therefore need no guards of their own.
 */
export function buildLiveResponseIdentityPatch(
  message: ChatMessage | null | undefined,
  identity: LiveResponseIdentity,
): Partial<ChatMessage> | null {
  if (!message || message.role !== 'assistant' || !message.isStreaming) return null
  const executionId = typeof identity.executionId === 'string' ? identity.executionId.trim() : ''
  if (!executionId) return null
  const turnId = typeof identity.turnId === 'string' ? identity.turnId.trim() : ''

  const existingExecution = extractMessageExecutionId(message)
  const existingTurn =
    resolveTraceIdentityFromUnknown({ metadata: message.metadata })?.turnId || ''

  // Never rewrite a message that already belongs to a different execution or turn. A late or
  // foreign hint must not steal the live owner of another turn.
  if (existingExecution && existingExecution !== executionId) return null
  if (turnId && existingTurn && existingTurn !== turnId) return null

  // Already bound to this identity (including the turn, when one is known): nothing to do.
  if (existingExecution === executionId && (!turnId || existingTurn === turnId)) return null

  return {
    metadata: applyTraceIdentityToMetadata(
      message.metadata,
      resolveTraceIdentityFromUnknown({ execution_id: executionId, turn_id: turnId || undefined }),
    ),
  }
}
