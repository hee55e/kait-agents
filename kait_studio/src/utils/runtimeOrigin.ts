export interface KAITRuntimeConfig {
  apiOrigin?: string | null
  apiBaseUrl?: string | null
  backendOrigin?: string | null
}

declare global {
  interface Window {
    __KAIT_RUNTIME_CONFIG__?: KAITRuntimeConfig
  }
}

const ABSOLUTE_HTTP_URL_PATTERN = /^https?:\/\//i
const API_V1_SUFFIX_PATTERN = /\/api\/v1\/?$/i
const API_SUFFIX_PATTERN = /\/api\/?$/i
const META_RUNTIME_CONFIG_NAMES = [
  'kait:api-base-url',
  'kait:api-origin',
  'kait:backend-origin',
] as const
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1'])

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

export function trimTrailingSlash(value: string): string {
  return value.replace(/\/+$/, '')
}

export function isAbsoluteHttpUrl(value: string): boolean {
  return ABSOLUTE_HTTP_URL_PATTERN.test(normalizeText(value))
}

function isLoopbackHost(value: string): boolean {
  return LOOPBACK_HOSTS.has(normalizeText(value).toLowerCase())
}

function isLoopbackApiUrl(value: string): boolean {
  const normalized = normalizeText(value)
  if (!normalized) return false

  try {
    const parsed = new URL(normalized)
    return isLoopbackHost(parsed.hostname)
  } catch {
    return /^(https?:\/\/)?(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/i.test(normalized)
  }
}

function readRuntimeConfigCandidate(): string {
  if (typeof window === 'undefined') return ''

  const runtimeConfig = window.__KAIT_RUNTIME_CONFIG__ || {}
  const runtimeCandidates = [
    runtimeConfig.apiBaseUrl,
    runtimeConfig.apiOrigin,
    runtimeConfig.backendOrigin,
  ]

  for (const candidate of runtimeCandidates) {
    const normalized = normalizeText(candidate)
    if (normalized) return normalized
  }

  if (typeof document !== 'undefined') {
    for (const metaName of META_RUNTIME_CONFIG_NAMES) {
      const content = normalizeText(document.querySelector(`meta[name="${metaName}"]`)?.getAttribute('content'))
      if (content) return content
    }
  }

  return ''
}

function readEnvCandidate(): string {
  const envCandidates = [
    normalizeText(import.meta.env.VITE_API_URL),
    normalizeText(import.meta.env.VITE_BACKEND_URL),
  ]

  return envCandidates.find(Boolean) || ''
}

function normalizeApiBaseCandidate(value: string): string | null {
  const normalized = trimTrailingSlash(normalizeText(value))
  if (!normalized) return null
  if (!normalized.startsWith('/') && !isAbsoluteHttpUrl(normalized)) return null

  if (API_V1_SUFFIX_PATTERN.test(normalized)) return normalized.replace(/\/+$/, '')
  if (API_SUFFIX_PATTERN.test(normalized)) return `${normalized.replace(/\/+$/, '')}/v1`
  return `${normalized}/api/v1`
}

export function toApiV1BaseUrl(value: string): string {
  return normalizeApiBaseCandidate(value) || '/api/v1'
}

export function toBackendBaseUrl(apiBaseUrl: string): string {
  const normalized = trimTrailingSlash(normalizeText(apiBaseUrl))
  if (!normalized) return ''
  return normalized.replace(API_V1_SUFFIX_PATTERN, '').replace(API_SUFFIX_PATTERN, '')
}

export function readRuntimeConfiguredApiBaseUrl(): string | null {
  const runtimeCandidate = readRuntimeConfigCandidate()
  if (runtimeCandidate) {
    return normalizeApiBaseCandidate(runtimeCandidate)
  }

  const envCandidate = readEnvCandidate()
  if (envCandidate) {
    return normalizeApiBaseCandidate(envCandidate)
  }

  return null
}

export function readRuntimeBackendBaseUrl(): string {
  const apiBaseUrl = readRuntimeConfiguredApiBaseUrl()
  if (!apiBaseUrl) return ''
  return toBackendBaseUrl(apiBaseUrl)
}

export function shouldForceSameOriginApi(configuredApiUrl: string): boolean {
  if (typeof window === 'undefined') return false

  try {
    const currentHost = normalizeText(window.location.hostname)
    if (!currentHost || isLoopbackHost(currentHost)) return false

    const params = new URLSearchParams(window.location.search)
    const isPublicMobile = params.get('mode') === 'mini'
      || window.sessionStorage.getItem('__kait_public_mobile__') === 'true'

    return isPublicMobile && isLoopbackApiUrl(configuredApiUrl)
  } catch {
    return false
  }
}

export function shouldUseRelativeProxyUrlInDev(apiBaseUrl: string | null = readRuntimeConfiguredApiBaseUrl()): boolean {
  if (!import.meta.env.DEV) return false
  if (!apiBaseUrl) return true
  if (!isAbsoluteHttpUrl(apiBaseUrl)) return true
  if (isLoopbackApiUrl(apiBaseUrl)) return true
  return shouldForceSameOriginApi(apiBaseUrl)
}

export function buildRuntimeWebSocketUrl(path: string): string {
  const normalizedPath = normalizeText(path)
  if (!normalizedPath.startsWith('/')) {
    throw new Error('WebSocket path must start with /')
  }

  let baseUrl = ''
  const configuredApiBaseUrl = readRuntimeConfiguredApiBaseUrl()
  const configuredBackendBaseUrl = configuredApiBaseUrl ? toBackendBaseUrl(configuredApiBaseUrl) : ''
  if (configuredBackendBaseUrl && !shouldForceSameOriginApi(configuredApiBaseUrl || configuredBackendBaseUrl)) {
    baseUrl = configuredBackendBaseUrl
  } else if (typeof window !== 'undefined' && window.location?.origin) {
    baseUrl = window.location.origin
  } else {
    baseUrl = 'http://127.0.0.1:17801'
  }

  const endpoint = new URL(normalizedPath, trimTrailingSlash(baseUrl) + '/')
  endpoint.protocol = endpoint.protocol === 'https:' ? 'wss:' : 'ws:'
  return endpoint.toString()
}
