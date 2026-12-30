import { readStartupAuthToken } from '../services/startupAuth'

const LOCAL_DEV_HOSTS = new Set(['localhost', '127.0.0.1', '::1'])
const DEFAULT_AUTO_LOGIN_TIMEOUT_MS = 4000

export interface DevAutoLoginEnvironment {
  dev: boolean
  enabled?: string | null
  email?: string | null
  password?: string | null
  hostname?: string | null
}

export interface DevAutoLoginResult {
  status: 'disabled' | 'existing_session' | 'authenticated' | 'failed'
  error?: string
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function parseEnabled(value: unknown): boolean {
  return ['1', 'true', 'yes', 'on'].includes(normalizeText(value).toLowerCase())
}

export function isLocalDevAutoLoginEnabled(environment: DevAutoLoginEnvironment): boolean {
  const hostname = normalizeText(environment.hostname).toLowerCase()
  return Boolean(
    environment.dev
    && parseEnabled(environment.enabled)
    && LOCAL_DEV_HOSTS.has(hostname)
    && normalizeText(environment.email)
    && normalizeText(environment.password),
  )
}

function readDefaultEnvironment(): DevAutoLoginEnvironment {
  return {
    dev: import.meta.env.DEV,
    enabled: import.meta.env.VITE_KAIT_DEV_AUTO_LOGIN_ENABLED,
    email: import.meta.env.VITE_KAIT_DEV_AUTO_LOGIN_EMAIL,
    password: import.meta.env.VITE_KAIT_DEV_AUTO_LOGIN_PASSWORD,
    hostname: typeof window !== 'undefined' ? window.location.hostname : null,
  }
}

export function shouldAttemptDevAutoLogin(): boolean {
  return isLocalDevAutoLoginEnabled(readDefaultEnvironment()) && !readStartupAuthToken()
}

export async function ensureDevAutoLogin(options: {
  environment?: DevAutoLoginEnvironment
  fetchImpl?: typeof fetch
  storage?: Storage | null
  timeoutMs?: number
} = {}): Promise<DevAutoLoginResult> {
  const environment = options.environment ?? readDefaultEnvironment()
  if (!isLocalDevAutoLoginEnabled(environment)) {
    return { status: 'disabled' }
  }

  if (readStartupAuthToken()) {
    return { status: 'existing_session' }
  }

  const fetchImpl = options.fetchImpl ?? globalThis.fetch
  const storage = options.storage ?? (typeof window !== 'undefined' ? window.localStorage : null)
  if (!fetchImpl || !storage) {
    return { status: 'failed', error: 'Browser fetch or storage is unavailable.' }
  }

  const controller = new AbortController()
  const timeoutHandle = setTimeout(() => controller.abort(), options.timeoutMs ?? DEFAULT_AUTO_LOGIN_TIMEOUT_MS)

  try {
    const formData = new URLSearchParams()
    formData.set('username', normalizeText(environment.email))
    formData.set('password', normalizeText(environment.password))

    const response = await fetchImpl('/api/v1/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: formData,
      signal: controller.signal,
    })

    if (!response.ok) {
      throw new Error(`Local dev auto-login rejected with status ${response.status}.`)
    }

    const payload = await response.json() as { access_token?: unknown }
    const token = normalizeText(payload.access_token)
    if (!token) {
      throw new Error('Local dev auto-login response did not include an access token.')
    }

    storage.setItem('kait_token', token)
    return { status: 'authenticated' }
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error)
    console.warn('[DevAutoLogin] Automatic local session failed; falling back to the login screen.', message)
    return { status: 'failed', error: message }
  } finally {
    clearTimeout(timeoutHandle)
  }
}
