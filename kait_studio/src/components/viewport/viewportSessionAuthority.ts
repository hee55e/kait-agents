export interface ViewportSessionAuthoritySnapshot {
  ownerProfileId: string | null
  boundAiId: string | null
}

interface ViewportSessionAuthoritySource {
  owner_id?: unknown
  owner_profile_id?: unknown
  bound_ai_id?: unknown
}

function normalizeAuthorityText(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

export function createViewportSessionAuthoritySnapshot(
  ownerProfileId?: unknown,
  boundAiId?: unknown,
): ViewportSessionAuthoritySnapshot {
  return {
    ownerProfileId: normalizeAuthorityText(ownerProfileId),
    boundAiId: normalizeAuthorityText(boundAiId),
  }
}

export function resolveViewportSessionAuthoritySnapshot(
  source: ViewportSessionAuthoritySource | null | undefined,
  fallback: ViewportSessionAuthoritySnapshot,
): ViewportSessionAuthoritySnapshot {
  if (!source || typeof source !== 'object') return fallback

  const hasOwner = Object.prototype.hasOwnProperty.call(source, 'owner_profile_id')
    || Object.prototype.hasOwnProperty.call(source, 'owner_id')
  const hasBoundAi = Object.prototype.hasOwnProperty.call(source, 'bound_ai_id')

  return {
    ownerProfileId: hasOwner
      ? normalizeAuthorityText(source.owner_profile_id) || normalizeAuthorityText(source.owner_id)
      : fallback.ownerProfileId,
    boundAiId: hasBoundAi
      ? normalizeAuthorityText(source.bound_ai_id)
      : fallback.boundAiId,
  }
}
