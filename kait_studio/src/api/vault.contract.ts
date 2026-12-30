/**
 * Login vault contract — the Owner's saved site sign-ins.
 *
 * A vault entry is not a connector and not an environment variable. It is one saved sign-in
 * for one account on one exact HTTPS origin. There is no expiry, no lease and no execution
 * binding, so this shape deliberately carries no `expires_at` / `status` / `session` field:
 * the Owner either saved it or did not, and "connected" here means "it is in the vault",
 * never "a live session is open".
 *
 * A site is not an identity: one origin may hold several entries, because the Owner's primary
 * and secondary accounts for the same site are both real. Every entry is therefore addressed
 * by `credential_id`, and `label` / `description` are the Owner's own bookkeeping — optional,
 * editable later, and never part of the secret.
 *
 * The password half is a fixed mask. The API has no endpoint that returns it in the clear —
 * filling a password into a browser is a separate recipient-only path.
 */

export interface VaultEntry {
  credential_id: string
  /** Exact HTTPS origin, e.g. `https://nid.naver.com`. Never a path or wildcard. */
  origin: string
  /** The Owner's own name for this account. Optional; empty is normal. */
  label: string
  /** The Owner's own short note for this account. Optional; empty is normal. */
  description: string
  identifier: string
  /** False when the sealed row cannot be opened under the current master key. */
  identifier_readable: boolean
  password_masked: string
  created_at?: string | null
  updated_at?: string | null
  last_used_at?: string | null
}

export interface VaultListData {
  entries: VaultEntry[]
  total: number
}

export interface VaultEntryUpsertData {
  origin: string
  identifier: string
  password: string
  label?: string
  description?: string
}

/**
 * Rename or describe one saved sign-in.
 *
 * A name is the Owner's bookkeeping, not a credential, so changing it must not require
 * re-entering the password. `null`/omitted leaves a field alone; `''` clears it.
 */
export interface VaultEntryMetadataData {
  credential_id: string
  label?: string | null
  description?: string | null
}

/** Display host for an origin, falling back to the raw string if it is not parseable. */
export function vaultOriginHost(origin: string): string {
  try {
    return new URL(origin).host || origin
  } catch {
    return origin
  }
}

/**
 * Whether an entry has ever been used to fill a browser.
 *
 * This is a fact about the past, not a connection state. An unused entry is still saved.
 */
export function isVaultEntryUsed(entry: VaultEntry): boolean {
  return typeof entry.last_used_at === 'string' && entry.last_used_at.length > 0
}
