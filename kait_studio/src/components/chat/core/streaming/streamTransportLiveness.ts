/**
 * Stream transport liveness.
 *
 * A registered AbortController proves a stream was *started*, never that it is
 * still delivering. Every runtime-convergence gate used to read "a controller
 * is registered" as "the stream is alive", so a transport that stopped
 * delivering without a terminal event permanently disabled the recovery that
 * exists to clean up exactly that case — the composer stayed locked until the
 * session was reopened.
 *
 * Liveness is therefore registration *plus* recent delivery. The silence window
 * only decides when the client re-asks the backend; the backend's active
 * execution count still decides whether anything is finalized. Misjudging a
 * slow-but-healthy transport as silent costs one extra status GET and nothing
 * else, which is why the unknown case below resolves toward asking.
 */

export const STREAM_TRANSPORT_SILENCE_LIMIT_MS = 20000

export function markStreamTransportActivity(
  activityBySession: Record<string, number>,
  sessionKey: string,
  now: number = Date.now()
): void {
  if (!sessionKey) return
  activityBySession[sessionKey] = now
}

export function clearStreamTransportActivity(
  activityBySession: Record<string, number>,
  sessionKey: string
): void {
  if (!sessionKey) return
  delete activityBySession[sessionKey]
}

/**
 * True only while the transport has delivered something recently.
 *
 * An unstamped session resolves to `false` on purpose. Stamping happens on
 * delivered events alone, so "registered but never delivered" — a transport
 * registered by a path that predates this stamp, or one whose session key was
 * migrated — must not inherit the old "registered means alive" verdict that
 * produced the permanent lock.
 */
export function isStreamTransportDelivering(
  activityBySession: Record<string, number>,
  sessionKey: string,
  options?: { now?: number; silenceLimitMs?: number }
): boolean {
  if (!sessionKey) return false

  const lastActivityAt = activityBySession[sessionKey]
  if (typeof lastActivityAt !== 'number' || !Number.isFinite(lastActivityAt)) {
    return false
  }

  const now = options?.now ?? Date.now()
  const silenceLimitMs = options?.silenceLimitMs ?? STREAM_TRANSPORT_SILENCE_LIMIT_MS
  return now - lastActivityAt < silenceLimitMs
}
