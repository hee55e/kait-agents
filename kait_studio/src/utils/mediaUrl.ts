import { readRuntimeBackendBaseUrl, shouldUseRelativeProxyUrlInDev, toBackendBaseUrl, toApiV1BaseUrl, trimTrailingSlash } from './runtimeOrigin'

const ABSOLUTE_SCHEME_PATTERN = /^[a-z][a-z0-9+.-]*:/i
const WINDOWS_ABSOLUTE_PATH_PATTERN = /^[a-zA-Z]:[\\/]/
const UNC_PATH_PATTERN = /^(?:\\\\|\/\/)[^\\/]+[\\/][^\\/]+/
const LEGACY_ASSET_PREFIX = '/assets/images/'
const API_ASSET_PREFIX = '/api/v1/assets/images/'
const RAW_ASSET_PREFIX = 'assets/images/'
const RAW_API_ASSET_PREFIX = 'api/v1/assets/images/'
const RAW_FILES_PREFIX = 'files/'
const RAW_API_PREFIX = 'api/'
const RAW_IMAGE_SEARCH_PREFIX = 'api/v1/image-search/assets/'
const RAW_VIDEO_SEARCH_PREFIX = 'api/v1/video-search/assets/'
const RAW_AUDIO_SEARCH_PREFIX = 'api/v1/audio-search/assets/'
const RAW_WORKBENCH_PREFIX = 'workbench/'
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1'])
const PROXYABLE_MEDIA_PATH_PREFIXES = ['/api/', '/files/']
const ASSET_URI_PREFIX = 'assets://'

function canonicalizeAssetUri(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed.toLowerCase().startsWith(ASSET_URI_PREFIX)) return null
  const remainder = trimmed.slice(ASSET_URI_PREFIX.length).replace(/^\/+/, '')
  if (!remainder) return null
  const parts = remainder.split('/').filter(Boolean)
  if (parts[0] === 'runtime' && parts.length >= 3) {
    const kind = parts[1]
    const id = parts.slice(2).join('/')
    if (kind === 'image') return `/api/v1/image-search/assets/${id}`
    if (kind === 'video') return `/api/v1/video-search/assets/${id}`
    if (kind === 'audio') return `/api/v1/audio-search/assets/${id}`
  }
  if (parts[0] === 'attachments') return `/files/${parts.join('/')}`
  return `/files/${remainder}`
}

function readElectronBridgeBackendOrigin(): string {
  if (typeof window === 'undefined') return ''
  const runtimeConfig = window.__KAIT_RUNTIME_CONFIG__ || {}
  const runtimeCandidate =
    (typeof runtimeConfig.backendOrigin === 'string' && runtimeConfig.backendOrigin.trim()) ||
    (typeof runtimeConfig.apiOrigin === 'string' && toBackendBaseUrl(toApiV1BaseUrl(runtimeConfig.apiOrigin))) ||
    (typeof runtimeConfig.apiBaseUrl === 'string' && toBackendBaseUrl(runtimeConfig.apiBaseUrl)) ||
    ''
  if (runtimeCandidate) return runtimeCandidate

  if (window.kaitDesktop?.isElectron !== true || typeof window.kaitDesktop.getAppInfo !== 'function') {
    return ''
  }

  void window.kaitDesktop.getAppInfo()
    .then((appInfo) => {
      const engineUrl = typeof appInfo?.engineUrl === 'string' ? appInfo.engineUrl.trim() : ''
      if (!engineUrl) return
      window.__KAIT_RUNTIME_CONFIG__ = {
        ...(window.__KAIT_RUNTIME_CONFIG__ || {}),
        apiBaseUrl: toApiV1BaseUrl(engineUrl),
      }
    })
    .catch(() => {})

  return ''
}

function readHttpSameOrigin(): string {
  if (typeof window === 'undefined') return ''
  const origin = typeof window.location?.origin === 'string' ? window.location.origin.trim() : ''
  if (!origin || origin === 'null') return ''
  return /^https?:\/\//i.test(origin) ? trimTrailingSlash(origin) : ''
}

function configuredBackendOrigin(): string {
  const runtimeBackendOrigin = trimTrailingSlash(readRuntimeBackendBaseUrl())
  if (runtimeBackendOrigin) return runtimeBackendOrigin

  const bridgeBackendOrigin = trimTrailingSlash(readElectronBridgeBackendOrigin())
  if (bridgeBackendOrigin) return bridgeBackendOrigin

  if (import.meta.env.DEV) {
    const devBackendUrl = String(import.meta.env.VITE_BACKEND_URL || '').trim()
    if (devBackendUrl) return trimTrailingSlash(devBackendUrl)
    return `http://${window.location.hostname}:17801`
  }

  const sameOrigin = readHttpSameOrigin()
  if (sameOrigin) return sameOrigin

  if (typeof window !== 'undefined' && window.kaitDesktop?.isElectron === true) {
    return 'http://127.0.0.1:17801'
  }

  return ''
}

function isWindowsAbsolutePath(value: string): boolean {
  return WINDOWS_ABSOLUTE_PATH_PATTERN.test(value)
}

function isUncPath(value: string): boolean {
  return UNC_PATH_PATTERN.test(value)
}

function toLocalFileUri(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  if (/^file:/i.test(trimmed)) return trimmed

  if (isWindowsAbsolutePath(trimmed)) {
    const normalizedPath = trimmed.replace(/\\/g, '/')
    return `file:///${encodeURI(normalizedPath)}`
  }

  if (isUncPath(trimmed)) {
    const normalizedPath = trimmed
      .replace(/\\/g, '/')
      .replace(/^\/\//, '')
    return `file://${encodeURI(normalizedPath)}`
  }

  return null
}

export function canonicalizeAssetPath(value: string): string {
  const trimmed = value.trim()
  if (!trimmed) return trimmed

  const assetUri = canonicalizeAssetUri(trimmed)
  if (assetUri) return assetUri

  if (isWindowsAbsolutePath(trimmed) || isUncPath(trimmed)) {
    return trimmed
  }

  if (ABSOLUTE_SCHEME_PATTERN.test(trimmed)) {
    try {
      const parsed = new URL(trimmed)
      if (LOOPBACK_HOSTS.has(parsed.hostname)) {
        const relativeCandidate = canonicalizeAssetPath(`${parsed.pathname}${parsed.search}${parsed.hash}`)
        if (relativeCandidate.startsWith('/')) {
          return relativeCandidate
        }
      }
    } catch {
      // Keep original absolute URL when parsing fails.
    }
    return trimmed
  }

  if (trimmed.startsWith(RAW_ASSET_PREFIX)) {
    return `/${API_ASSET_PREFIX}${trimmed.slice(RAW_ASSET_PREFIX.length)}`
  }

  if (trimmed.startsWith(RAW_API_ASSET_PREFIX)) {
    return `/${trimmed}`
  }

  if (trimmed.startsWith(RAW_FILES_PREFIX)) {
    return `/${trimmed}`
  }

  if (trimmed.startsWith(RAW_IMAGE_SEARCH_PREFIX)) {
    return `/${trimmed}`
  }

  if (trimmed.startsWith(RAW_VIDEO_SEARCH_PREFIX)) {
    return `/${trimmed}`
  }

  if (trimmed.startsWith(RAW_AUDIO_SEARCH_PREFIX)) {
    return `/${trimmed}`
  }

  if (trimmed.startsWith(RAW_WORKBENCH_PREFIX)) {
    return `/files/${trimmed}`
  }

  if (trimmed.startsWith(LEGACY_ASSET_PREFIX)) {
    return `${API_ASSET_PREFIX}${trimmed.slice(LEGACY_ASSET_PREFIX.length)}`
  }

  if (trimmed.startsWith(RAW_API_PREFIX) && trimmed.startsWith('api/v1/')) {
    return `/${trimmed}`
  }

  return trimmed
}

export function resolveMediaUrlForRender(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = canonicalizeAssetPath(value.trim())
  if (!normalized) return null

  if (normalized.startsWith('data:') || normalized.startsWith('blob:')) {
    return normalized
  }

  const localFileUri = toLocalFileUri(normalized)
  if (localFileUri) {
    return localFileUri
  }

  if (ABSOLUTE_SCHEME_PATTERN.test(normalized)) {
    return normalized
  }

  if (normalized.startsWith('/')) {
    if (
      PROXYABLE_MEDIA_PATH_PREFIXES.some((prefix) => normalized.startsWith(prefix))
      && shouldUseRelativeProxyUrlInDev()
    ) {
      return normalized
    }
    const backendOrigin = configuredBackendOrigin()
    return backendOrigin ? `${backendOrigin}${normalized}` : normalized
  }

  if (normalized.startsWith('./') || normalized.startsWith('../')) {
    return normalized
  }

  return normalized
}
