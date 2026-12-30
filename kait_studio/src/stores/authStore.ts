/**
 * Auth Store - 인증 상태 관리
 */
import type { StateCreator } from 'zustand'

import type { AuthAccountSummary } from './authAccountsStorage'
import { clearViewportPersistenceForAccount } from './viewportStore'
import {
  activateStoredAuthAccount,
  persistAuthenticatedAccountSession,
  readStoredActiveAuthAccountId,
  readStoredAuthAccountSummaries,
  removeStoredAuthAccount,
  syncLegacyActiveTokenFromRegistry,
  toAuthAccountSummaries,
  writeLegacyStoredAuthToken,
} from './authAccountsStorage'

// ============================================
// Types
// ============================================

export interface AuthData {
  token: string | null
  user: Record<string, unknown> | null
  isAuthenticated: boolean
  accountId?: string | null
}

export interface AuthState {
  auth: AuthData
  authAccounts: AuthAccountSummary[]
  activeAuthAccountId: string | null
  authError: string | null
}

export interface AuthActions {
  setAuth: (auth: Partial<AuthData>) => void
  setAuthError: (message: string | null) => void
  logout: (message?: string | null) => void
  activateAuthAccount: (accountId: string) => boolean
  removeAuthAccount: (accountId: string) => boolean
}

export type AuthStore = AuthState & AuthActions

function normalizeToken(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed || null
}

// ============================================
// Slice Creator
// ============================================

export const createAuthSlice: StateCreator<AuthStore, [], [], AuthStore> = (set, get) => {
  const initialActiveAccountId = readStoredActiveAuthAccountId()
  const initialToken = syncLegacyActiveTokenFromRegistry()

  return {
    // 인증 상태
    auth: {
      token: initialToken,
      user: null,
      isAuthenticated: false,
      accountId: initialActiveAccountId,
    },
    authAccounts: readStoredAuthAccountSummaries(),
    activeAuthAccountId: initialActiveAccountId,
    authError: null,

    setAuth: (auth) => set((state) => {
      const nextAuth: AuthData = {
        ...state.auth,
        ...auth,
        token: auth.token !== undefined ? normalizeToken(auth.token) : state.auth.token,
        accountId: auth.accountId !== undefined ? auth.accountId ?? null : state.auth.accountId ?? null,
      }

      const hasAuthenticatedSession = Boolean(
        nextAuth.isAuthenticated === true &&
        nextAuth.token &&
        nextAuth.user &&
        typeof nextAuth.user === 'object'
      )

      if (hasAuthenticatedSession) {
        const result = persistAuthenticatedAccountSession({
          token: nextAuth.token as string,
          user: nextAuth.user as Record<string, unknown>,
        })

        return {
          auth: {
            token: result.activeAccount?.token ?? nextAuth.token,
            user: (result.activeAccount?.user_snapshot ?? nextAuth.user) as Record<string, unknown> | null,
            isAuthenticated: true,
            accountId: result.activeAccountId,
          },
          authAccounts: toAuthAccountSummaries(result.accounts),
          activeAuthAccountId: result.activeAccountId,
          authError: null,
        }
      }

      if (auth.token !== undefined) {
        writeLegacyStoredAuthToken(nextAuth.token)
      }

      const syncedActiveAccountId = readStoredActiveAuthAccountId()

      return {
        auth: {
          ...nextAuth,
          accountId: nextAuth.accountId ?? syncedActiveAccountId,
        },
        authAccounts: readStoredAuthAccountSummaries(),
        activeAuthAccountId: syncedActiveAccountId,
      }
    }),

    setAuthError: (message) => set({ authError: message || null }),

    logout: (message = null) => {
      const activeAccountId = get().activeAuthAccountId || get().auth.accountId || null
      if (activeAccountId) {
        removeStoredAuthAccount(activeAccountId)
      } else {
        writeLegacyStoredAuthToken(null)
      }

      set({
        auth: { token: null, user: null, isAuthenticated: false, accountId: null },
        authAccounts: readStoredAuthAccountSummaries(),
        activeAuthAccountId: null,
        authError: message || null,
      })
    },

    activateAuthAccount: (accountId) => {
      const result = activateStoredAuthAccount(accountId)
      if (!result.activated || !result.activeAccount) {
        set({
          authAccounts: readStoredAuthAccountSummaries(),
          activeAuthAccountId: readStoredActiveAuthAccountId(),
        })
        return false
      }

      set({
        auth: {
          token: result.activeAccount.token,
          user: result.activeAccount.user_snapshot,
          isAuthenticated: true,
          accountId: result.activeAccount.account_id,
        },
        authAccounts: toAuthAccountSummaries(result.accounts),
        activeAuthAccountId: result.activeAccount.account_id,
        authError: null,
      })
      return true
    },

    removeAuthAccount: (accountId) => {
      const result = removeStoredAuthAccount(accountId)
      if (!result.removed) {
        set({
          authAccounts: readStoredAuthAccountSummaries(),
          activeAuthAccountId: readStoredActiveAuthAccountId(),
        })
        return false
      }

      // Forgetting an account on this device also forgets the tabs it left behind.
      clearViewportPersistenceForAccount(accountId)

      if (result.wasActive) {
        set({
          auth: { token: null, user: null, isAuthenticated: false, accountId: null },
          authAccounts: toAuthAccountSummaries(result.accounts),
          activeAuthAccountId: null,
        })
        return true
      }

      set({
        authAccounts: toAuthAccountSummaries(result.accounts),
        activeAuthAccountId: readStoredActiveAuthAccountId(),
      })
      return true
    },
  }
}
