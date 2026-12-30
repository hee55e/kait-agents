import { withTimeout } from '../api/client.runtimeBaseUrl'
import {
  clearStoredActiveAuthSelection,
  readStoredActiveAuthAccountId,
  removeStoredAuthAccount,
  resolveStoredActiveAuthAccount,
  syncLegacyActiveTokenFromRegistry,
} from '../stores/authAccountsStorage'

export const STARTUP_AUTH_TIMEOUT_MS = 5000

interface StartupAuthState<TUser> {
  token: string | null
  user: TUser | null
  isAuthenticated: boolean
  didTimeout: boolean
}

function clearStoredToken(): void {
  try {
    clearStoredActiveAuthSelection()
  } catch (error) {
    console.warn('[StartupAuth] Failed to clear cached token:', error)
  }
}

function readStoredToken(): string | null {
  try {
    return syncLegacyActiveTokenFromRegistry()
  } catch (error) {
    console.warn('[StartupAuth] Failed to read cached token:', error)
    return null
  }
}

export function readStartupAuthToken(): string | null {
  return readStoredToken()
}

function isTimeoutError(error: unknown): boolean {
  return error instanceof Error && /timed out/i.test(error.message)
}

function isUnauthorizedError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const response = (error as { response?: { status?: number } }).response
  return response?.status === 401 || response?.status === 403
}

function readCachedUserSnapshot<TUser>(): TUser | null {
  try {
    return (resolveStoredActiveAuthAccount()?.user_snapshot as TUser | null | undefined) ?? null
  } catch (error) {
    console.warn('[StartupAuth] Failed to read cached user snapshot:', error)
    return null
  }
}

export async function resolveStartupAuthState<TUser>(params: {
  readCurrentUser: () => Promise<TUser>
  timeoutMs?: number
}): Promise<StartupAuthState<TUser>> {
  const { readCurrentUser, timeoutMs = STARTUP_AUTH_TIMEOUT_MS } = params
  const token = readStoredToken()

  if (!token) {
    return {
      token: null,
      user: null,
      isAuthenticated: false,
      didTimeout: false,
    }
  }

  try {
    const user = await withTimeout(readCurrentUser(), timeoutMs, 'Startup auth')
    return {
      token,
      user,
      isAuthenticated: true,
      didTimeout: false,
    }
  } catch (error) {
    const didTimeout = isTimeoutError(error)

    if (isUnauthorizedError(error)) {
      const activeAccountId = readStoredActiveAuthAccountId()
      if (activeAccountId) {
        removeStoredAuthAccount(activeAccountId)
      } else {
        clearStoredToken()
      }

      console.warn('[StartupAuth] Session bootstrap was rejected by the server. Clearing active token.', error)
      return {
        token: null,
        user: null,
        isAuthenticated: false,
        didTimeout,
      }
    }

    console.warn(
      didTimeout
        ? `[StartupAuth] Session bootstrap timed out after ${timeoutMs}ms. Preserving cached token to avoid a false logout.`
        : '[StartupAuth] Session bootstrap failed without an auth rejection. Preserving cached token.',
      error,
    )
    return {
      token,
      user: readCachedUserSnapshot<TUser>(),
      isAuthenticated: true,
      didTimeout,
    }
  }
}
