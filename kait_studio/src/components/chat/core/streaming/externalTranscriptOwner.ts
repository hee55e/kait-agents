import { isSyntheticSubscriptionSessionKey } from '../session/sessionKeyIdentity'

export type StreamTranscriptOwner = 'chat' | 'activity'
export type ScopedExternalTranscriptOwnerOverride = 'auto' | StreamTranscriptOwner

export const EXTERNAL_EXECUTION_TRANSCRIPT_SOURCES = new Set<string>()

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeLowerText(value: unknown): string {
  return normalizeText(value).toLowerCase()
}

export function isExternalTranscriptOwnerSource(source: unknown): boolean {
  return EXTERNAL_EXECUTION_TRANSCRIPT_SOURCES.has(normalizeLowerText(source))
}

export function normalizeScopedExternalTranscriptOwnerOverride(
  value: unknown
): ScopedExternalTranscriptOwnerOverride {
  return value === 'chat' || value === 'activity' ? value : 'auto'
}

export function resolveEffectiveStreamTranscriptOwner({
  refOwner,
  declaredOwner,
  source,
  resolvedSessionKey,
  streamSessionKey,
  override,
}: {
  refOwner?: StreamTranscriptOwner | null
  declaredOwner?: StreamTranscriptOwner | null
  source?: unknown
  resolvedSessionKey: string
  streamSessionKey?: string | null
  override?: ScopedExternalTranscriptOwnerOverride
}): StreamTranscriptOwner {
  if (override === 'chat' || override === 'activity') return override

  // An owner already established for this stream wins over source policy. The ref
  // map is only filled by streams this client started, so a stream adopted from
  // store sync has to fall back to the owner the backend declared on the
  // subscription (sessions.ts: delegation/trigger -> 'chat'). Without that
  // fallback a real-key delegation stream resolved to 'activity' and every
  // content event was discarded, which is what hid the transcript.
  const establishedOwner = refOwner || declaredOwner
  if (establishedOwner === 'chat' || establishedOwner === 'activity') return establishedOwner

  return resolveExternalStreamTranscriptOwner({
    source,
    resolvedSessionKey,
    streamSessionKey,
    override,
  })
}

export function resolveExternalStreamTranscriptOwner({
  source,
  resolvedSessionKey,
  streamSessionKey,
  override,
}: {
  source?: unknown
  resolvedSessionKey: string
  streamSessionKey?: string | null
  override?: ScopedExternalTranscriptOwnerOverride
}): StreamTranscriptOwner {
  if (override === 'chat' || override === 'activity') return override

  const normalizedSource = normalizeLowerText(source)
  const streamSessionIsSynthetic =
    isSyntheticSubscriptionSessionKey(resolvedSessionKey) ||
    Boolean(streamSessionKey && isSyntheticSubscriptionSessionKey(streamSessionKey))

  if (normalizedSource === 'trigger') {
    return streamSessionIsSynthetic ? 'activity' : 'chat'
  }

  if (isExternalTranscriptOwnerSource(normalizedSource)) {
    return 'activity'
  }

  if (normalizedSource === 'delegation' && !streamSessionIsSynthetic) {
    return 'activity'
  }

  return 'chat'
}
