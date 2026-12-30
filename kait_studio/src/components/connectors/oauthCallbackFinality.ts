export interface AcceptedOAuthErrorCallback {
  connectorId: string
  oauthAttemptId: string
}

/**
 * A callback that already passed the modal's connector/attempt identity gate is
 * authoritative backend terminal evidence. Consume the exact local attempt;
 * do not issue a second backend cancellation for an already-consumed attempt.
 */
export function consumeAcceptedOAuthErrorCallback(
  callback: AcceptedOAuthErrorCallback,
  consumeLocalAttempt: (connectorId: string, oauthAttemptId: string) => boolean,
): boolean {
  const connectorId = callback.connectorId.trim()
  const oauthAttemptId = callback.oauthAttemptId.trim()
  if (!connectorId || !oauthAttemptId) return false
  return consumeLocalAttempt(connectorId, oauthAttemptId)
}
