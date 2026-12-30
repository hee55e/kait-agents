import type { User } from '../api/client.meta.contract'

export const AUTH_ACCOUNTS_STORAGE_KEY = 'kait_auth_accounts_v1'
export const AUTH_ACTIVE_ACCOUNT_ID_STORAGE_KEY = 'kait_auth_active_account_id'
export const LEGACY_AUTH_TOKEN_STORAGE_KEY = 'kait_token'

export interface AuthAccountSummary {
  account_id: string
  user_id: string
  email: string
  username: string | null
  full_name: string | null
  profile_image_url: string | null
  user_snapshot: Record<string, unknown> | null
  last_used_at: string
}

export interface StoredAuthAccount extends AuthAccountSummary {
  token: string
}

export interface AuthAccountMutationResult {
  activeAccount: StoredAuthAccount | null
  activeAccountId: string | null
  accounts: StoredAuthAccount[]
}

type AuthUserLike = Record<string, unknown> | User

function getStorage(): Storage | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage
    }
    if (typeof globalThis !== 'undefined' && 'localStorage' in globalThis) {
      return (globalThis as { localStorage?: Storage }).localStorage ?? null
    }
  } catch {
    // ignore
  }
  return null
}

function readStorageItem(key: string): string | null {
  const storage = getStorage()
  if (!storage) return null
  try {
    return storage.getItem(key)
  } catch {
    return null
  }
}

function writeStorageItem(key: string, value: string | null): void {
  const storage = getStorage()
  if (!storage) return
  try {
    if (value === null) {
      storage.removeItem(key)
      return
    }
    storage.setItem(key, value)
  } catch {
    // ignore
  }
}

function trimString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeOptionalString(value: unknown): string | null {
  const trimmed = trimString(value)
  return trimmed || null
}

function normalizeUserSnapshot(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return null
  }
  return value as Record<string, unknown>
}

function normalizeTimestamp(value: unknown): string {
  const trimmed = trimString(value)
  if (!trimmed) return new Date().toISOString()
  const parsed = new Date(trimmed)
  return Number.isNaN(parsed.getTime()) ? new Date().toISOString() : parsed.toISOString()
}

function compareAccountsByRecency(a: StoredAuthAccount, b: StoredAuthAccount): number {
  const timeA = Date.parse(a.last_used_at) || 0
  const timeB = Date.parse(b.last_used_at) || 0
  if (timeA !== timeB) return timeB - timeA
  return a.email.localeCompare(b.email)
}

function sortAccounts(accounts: StoredAuthAccount[]): StoredAuthAccount[] {
  return [...accounts].sort(compareAccountsByRecency)
}

function normalizeStoredAuthAccount(value: unknown): StoredAuthAccount | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return null
  }

  const record = value as Record<string, unknown>
  const accountId = trimString(record.account_id)
  const userId = trimString(record.user_id)
  const email = trimString(record.email)
  const token = trimString(record.token)

  if (!accountId || !userId || !email || !token) {
    return null
  }

  return {
    account_id: accountId,
    user_id: userId,
    email,
    username: normalizeOptionalString(record.username),
    full_name: normalizeOptionalString(record.full_name),
    profile_image_url: normalizeOptionalString(record.profile_image_url),
    user_snapshot: normalizeUserSnapshot(record.user_snapshot),
    token,
    last_used_at: normalizeTimestamp(record.last_used_at),
  }
}

function dedupeAccounts(accounts: StoredAuthAccount[]): StoredAuthAccount[] {
  const map = new Map<string, StoredAuthAccount>()

  accounts.forEach((account) => {
    const existing = map.get(account.account_id)
    if (!existing || compareAccountsByRecency(account, existing) < 0) {
      map.set(account.account_id, account)
    }
  })

  return sortAccounts(Array.from(map.values()))
}

function writeStoredAuthAccountsInternal(accounts: StoredAuthAccount[]): void {
  const normalized = dedupeAccounts(accounts)
  if (normalized.length === 0) {
    writeStorageItem(AUTH_ACCOUNTS_STORAGE_KEY, null)
    return
  }
  writeStorageItem(AUTH_ACCOUNTS_STORAGE_KEY, JSON.stringify(normalized))
}

function resolveAccountIdFromUser(user: Record<string, unknown>): string | null {
  const userId = trimString(user.user_id ?? user.id)
  if (userId) return userId
  const email = trimString(user.email).toLowerCase()
  if (email) return `email:${email}`
  return null
}

function buildStoredAuthAccount(params: {
  token: string
  user: Record<string, unknown>
  lastUsedAt?: string
}): StoredAuthAccount | null {
  const token = trimString(params.token)
  const user = params.user
  const accountId = resolveAccountIdFromUser(user)
  const userId = trimString(user.user_id ?? user.id)
  const email = trimString(user.email)

  if (!token || !accountId || !userId || !email) {
    return null
  }

  return {
    account_id: accountId,
    user_id: userId,
    email,
    username: normalizeOptionalString(user.username),
    full_name: normalizeOptionalString(user.full_name),
    profile_image_url: normalizeOptionalString(user.profile_image_url),
    user_snapshot: user,
    token,
    last_used_at: normalizeTimestamp(params.lastUsedAt),
  }
}

function summarizeAccount(account: StoredAuthAccount): AuthAccountSummary {
  const { token: _token, ...summary } = account
  return summary
}

export function toAuthAccountSummaries(accounts: StoredAuthAccount[]): AuthAccountSummary[] {
  return accounts.map(summarizeAccount)
}

export function readStoredAuthAccounts(): StoredAuthAccount[] {
  const raw = readStorageItem(AUTH_ACCOUNTS_STORAGE_KEY)
  if (!raw) return []

  try {
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return dedupeAccounts(
      parsed
        .map((entry) => normalizeStoredAuthAccount(entry))
        .filter(Boolean) as StoredAuthAccount[],
    )
  } catch {
    return []
  }
}

export function readStoredAuthAccountSummaries(): AuthAccountSummary[] {
  return toAuthAccountSummaries(readStoredAuthAccounts())
}

export function readStoredActiveAuthAccountId(): string | null {
  return normalizeOptionalString(readStorageItem(AUTH_ACTIVE_ACCOUNT_ID_STORAGE_KEY))
}

export function writeStoredActiveAuthAccountId(accountId: string | null): void {
  writeStorageItem(AUTH_ACTIVE_ACCOUNT_ID_STORAGE_KEY, normalizeOptionalString(accountId))
}

export function readLegacyStoredAuthToken(): string | null {
  return normalizeOptionalString(readStorageItem(LEGACY_AUTH_TOKEN_STORAGE_KEY))
}

export function writeLegacyStoredAuthToken(token: string | null): void {
  writeStorageItem(LEGACY_AUTH_TOKEN_STORAGE_KEY, normalizeOptionalString(token))
}

export function clearStoredActiveAuthSelection(): void {
  writeStoredActiveAuthAccountId(null)
  writeLegacyStoredAuthToken(null)
}

export function peekStoredAuthAccount(accountId: string): StoredAuthAccount | null {
  const normalizedAccountId = trimString(accountId)
  if (!normalizedAccountId) return null
  return readStoredAuthAccounts().find((account) => account.account_id === normalizedAccountId) ?? null
}

export function resolveStoredActiveAuthAccount(): StoredAuthAccount | null {
  const activeAccountId = readStoredActiveAuthAccountId()
  if (!activeAccountId) return null
  return peekStoredAuthAccount(activeAccountId)
}

export function syncLegacyActiveTokenFromRegistry(): string | null {
  const directToken = readLegacyStoredAuthToken()
  if (directToken) return directToken

  const activeAccount = resolveStoredActiveAuthAccount()
  if (!activeAccount) {
    return null
  }

  writeLegacyStoredAuthToken(activeAccount.token)
  return activeAccount.token
}

export function persistAuthenticatedAccountSession(params: {
  token: string
  user: AuthUserLike
}): AuthAccountMutationResult {
  const user = normalizeUserSnapshot(params.user)
  const nextAccount = user
    ? buildStoredAuthAccount({
        token: params.token,
        user,
        lastUsedAt: new Date().toISOString(),
      })
    : null

  const existingAccounts = readStoredAuthAccounts()
  if (!nextAccount) {
    const activeAccount = resolveStoredActiveAuthAccount()
    return {
      activeAccount,
      activeAccountId: activeAccount?.account_id ?? null,
      accounts: existingAccounts,
    }
  }

  const accounts = sortAccounts([
    nextAccount,
    ...existingAccounts.filter((account) => account.account_id !== nextAccount.account_id),
  ])

  writeStoredAuthAccountsInternal(accounts)
  writeStoredActiveAuthAccountId(nextAccount.account_id)
  writeLegacyStoredAuthToken(nextAccount.token)

  return {
    activeAccount: nextAccount,
    activeAccountId: nextAccount.account_id,
    accounts,
  }
}

export function activateStoredAuthAccount(accountId: string): AuthAccountMutationResult & { activated: boolean } {
  const matched = peekStoredAuthAccount(accountId)
  const existingAccounts = readStoredAuthAccounts()

  if (!matched) {
    const activeAccount = resolveStoredActiveAuthAccount()
    return {
      activated: false,
      activeAccount,
      activeAccountId: activeAccount?.account_id ?? null,
      accounts: existingAccounts,
    }
  }

  const nextAccount: StoredAuthAccount = {
    ...matched,
    last_used_at: new Date().toISOString(),
  }
  const accounts = sortAccounts([
    nextAccount,
    ...existingAccounts.filter((account) => account.account_id !== nextAccount.account_id),
  ])

  writeStoredAuthAccountsInternal(accounts)
  writeStoredActiveAuthAccountId(nextAccount.account_id)
  writeLegacyStoredAuthToken(nextAccount.token)

  return {
    activated: true,
    activeAccount: nextAccount,
    activeAccountId: nextAccount.account_id,
    accounts,
  }
}

export function removeStoredAuthAccount(accountId: string): AuthAccountMutationResult & {
  removed: boolean
  wasActive: boolean
} {
  const normalizedAccountId = trimString(accountId)
  if (!normalizedAccountId) {
    const activeAccount = resolveStoredActiveAuthAccount()
    return {
      removed: false,
      wasActive: false,
      activeAccount,
      activeAccountId: activeAccount?.account_id ?? null,
      accounts: readStoredAuthAccounts(),
    }
  }

  const existingAccounts = readStoredAuthAccounts()
  const target = existingAccounts.find((account) => account.account_id === normalizedAccountId) ?? null
  if (!target) {
    const activeAccount = resolveStoredActiveAuthAccount()
    return {
      removed: false,
      wasActive: false,
      activeAccount,
      activeAccountId: activeAccount?.account_id ?? null,
      accounts: existingAccounts,
    }
  }

  const accounts = sortAccounts(existingAccounts.filter((account) => account.account_id !== normalizedAccountId))
  writeStoredAuthAccountsInternal(accounts)

  const wasActive = readStoredActiveAuthAccountId() === normalizedAccountId
  if (wasActive) {
    clearStoredActiveAuthSelection()
    return {
      removed: true,
      wasActive: true,
      activeAccount: null,
      activeAccountId: null,
      accounts,
    }
  }

  return {
    removed: true,
    wasActive: false,
    activeAccount: resolveStoredActiveAuthAccount(),
    activeAccountId: readStoredActiveAuthAccountId(),
    accounts,
  }
}
