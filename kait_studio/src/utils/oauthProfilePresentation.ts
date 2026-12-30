export interface OAuthProfilePresentation {
  id: string
  label: string
  display_name?: string | null
  account_id?: string | null
  provider_email?: string | null
  enabled?: boolean
  reauth_required?: boolean
  expired?: boolean
}

function normalizedDisplayName(profile: OAuthProfilePresentation): string {
  return String(profile.display_name || profile.label || profile.id).trim() || profile.id
}

function accountHint(accountId: string | null | undefined): string | null {
  const normalized = String(accountId || '').trim()
  if (!normalized) return null
  return normalized.length > 10 ? `…${normalized.slice(-6)}` : normalized
}

function identityHint(profile: OAuthProfilePresentation): string | null {
  const email = String(profile.provider_email || '').trim()
  if (email) return email
  return accountHint(profile.account_id) || String(profile.id || '').trim() || null
}

export function duplicateOAuthProfileIds(profiles: OAuthProfilePresentation[]): Set<string> {
  const idsByName = new Map<string, string[]>()
  for (const profile of profiles) {
    const key = normalizedDisplayName(profile).toLocaleLowerCase()
    const ids = idsByName.get(key) || []
    ids.push(profile.id)
    idsByName.set(key, ids)
  }

  return new Set(
    Array.from(idsByName.values())
      .filter((ids) => ids.length > 1)
      .flat(),
  )
}

export function formatOAuthProfileLabel(
  profile: OAuthProfilePresentation,
  duplicateProfileIds?: ReadonlySet<string>,
): string {
  const displayName = normalizedDisplayName(profile)
  if (!duplicateProfileIds?.has(profile.id)) return displayName

  const hint = identityHint(profile)
  return hint && hint !== displayName ? `${displayName} · ${hint}` : displayName
}

export function formatOAuthProfileOptionLabel(
  profile: OAuthProfilePresentation,
  duplicateProfileIds?: ReadonlySet<string>,
): string {
  const label = formatOAuthProfileLabel(profile, duplicateProfileIds)
  const status = profile.enabled === false
    ? 'Disabled'
    : profile.reauth_required
      ? 'Re-auth required'
      : profile.expired
        ? 'Expired'
        : null
  return status ? `${label} (${status})` : label
}
