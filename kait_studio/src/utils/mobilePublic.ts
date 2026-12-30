export const PUBLIC_MOBILE_FLAG = '__kait_public_mobile__'
export const PUBLIC_MOBILE_NATIVE_PICKER_READY_FLAG = '__kait_public_mobile_native_picker_ready__'
export const PUBLIC_MOBILE_PENDING_NATIVE_UPLOAD_KEY = '__kait_public_mobile_pending_native_upload__'
export const MOBILE_PUBLIC_BACK_REQUEST_EVENT = 'kait:mobile-public-back-request'
export const MOBILE_PUBLIC_HISTORY_SENTINEL_KEY = '__kait_mobile_public_history__'
export const PUBLIC_MOBILE_NATIVE_PICKER_SCHEME = 'kaitmini'
export const PUBLIC_MOBILE_NATIVE_PICKER_HOST = 'pick-image'
const PUBLIC_MOBILE_HOST_SUFFIX = '.ts.net'
const PUBLIC_MOBILE_MODE = 'mini'
export const KAIT_MINI_CANONICAL_PATH = '/?mode=mini'
export const KAIT_MINI_UPDATE_PAGE_PATH = '/kait-mini-update.html'
export const KAIT_MINI_ANDROID_APK_LATEST_PATH = '/files/mobile-public/kait-mini-chatmini-canonical-tailscale.apk'

function normalizeOrigin(origin: string): string {
  return typeof origin === 'string' ? origin.trim() : ''
}

function readSearchParams(search?: string | null): URLSearchParams {
  return new URLSearchParams(search ?? '')
}

export function isPublicMobileHostname(hostname?: string | null): boolean {
  const normalized = typeof hostname === 'string' ? hostname.trim().toLowerCase() : ''
  return normalized.endsWith(PUBLIC_MOBILE_HOST_SUFFIX)
}

export function hasPublicMobileMode(search?: string | null): boolean {
  return readSearchParams(search).get('mode') === PUBLIC_MOBILE_MODE
}

export function hasPublicMobileNativeHandoff(search?: string | null): boolean {
  const params = readSearchParams(search)
  return params.get('native_picker_ready') === '1'
    || Boolean(params.get('native_uploaded_image_url')?.trim())
}

export function shouldBootstrapPublicMobileSession(params?: {
  search?: string | null
  hostname?: string | null
}): boolean {
  return isPublicMobileHostname(params?.hostname)
    || hasPublicMobileMode(params?.search)
    || hasPublicMobileNativeHandoff(params?.search)
}

export function readPersistedPublicMobileSession(
  sessionStorage?: Pick<Storage, 'getItem'> | null,
): boolean {
  try {
    return sessionStorage?.getItem(PUBLIC_MOBILE_FLAG) === 'true'
  } catch {
    return false
  }
}

export function buildAbsoluteMobilePublicUrl(path: string, origin: string): string {
  const normalizedOrigin = normalizeOrigin(origin)
  if (!normalizedOrigin) return path
  return new URL(path, normalizedOrigin).toString()
}

export function buildKaitMiniCanonicalUrl(origin: string): string {
  return buildAbsoluteMobilePublicUrl(KAIT_MINI_CANONICAL_PATH, origin)
}

export function buildKaitMiniUpdatePageUrl(origin: string): string {
  return buildAbsoluteMobilePublicUrl(KAIT_MINI_UPDATE_PAGE_PATH, origin)
}

export function buildKaitMiniLatestApkUrl(origin: string): string {
  return buildAbsoluteMobilePublicUrl(KAIT_MINI_ANDROID_APK_LATEST_PATH, origin)
}

export function resolveMobilePublicRuntimeOrigin(): string {
  if (typeof window === 'undefined') return ''
  return normalizeOrigin(window.location.origin)
}

export function openExternalWindow(url: string): void {
  if (typeof window === 'undefined') return
  const target = typeof url === 'string' ? url.trim() : ''
  if (!target) return
  window.open(target, '_blank', 'noopener,noreferrer')
}

export function isAndroidMobilePublicSession(): boolean {
  if (!isPublicMobileSession()) return false
  if (typeof navigator === 'undefined') return false
  return /Android/i.test(navigator.userAgent || '')
}

export interface MobilePublicNativeUploadPayload {
  url: string
  filename?: string | null
  mime?: string | null
}

export function isMobilePublicNativePhotoPickerReady(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.sessionStorage.getItem(PUBLIC_MOBILE_NATIVE_PICKER_READY_FLAG) === 'true'
  } catch {
    return false
  }
}

export function stashPendingMobilePublicNativeUpload(payload: MobilePublicNativeUploadPayload): void {
  if (typeof window === 'undefined') return
  const url = typeof payload.url === 'string' ? payload.url.trim() : ''
  if (!url) return
  try {
    window.sessionStorage.setItem(PUBLIC_MOBILE_PENDING_NATIVE_UPLOAD_KEY, JSON.stringify({
      url,
      filename: typeof payload.filename === 'string' ? payload.filename : '',
      mime: typeof payload.mime === 'string' ? payload.mime : '',
    }))
  } catch {
    // Ignore session storage failures for native upload handoff.
  }
}

export function consumePendingMobilePublicNativeUpload(): MobilePublicNativeUploadPayload | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.sessionStorage.getItem(PUBLIC_MOBILE_PENDING_NATIVE_UPLOAD_KEY)
    if (!raw) return null
    window.sessionStorage.removeItem(PUBLIC_MOBILE_PENDING_NATIVE_UPLOAD_KEY)
    const parsed = JSON.parse(raw) as MobilePublicNativeUploadPayload | null
    if (!parsed || typeof parsed.url !== 'string' || !parsed.url.trim()) return null
    return {
      url: parsed.url.trim(),
      filename: typeof parsed.filename === 'string' ? parsed.filename : '',
      mime: typeof parsed.mime === 'string' ? parsed.mime : '',
    }
  } catch {
    return null
  }
}

export function buildMobilePublicNativePhotoPickerIntentUrl(returnUrl?: string, authToken?: string): string {
  const normalizedReturnUrl = typeof returnUrl === 'string' ? returnUrl.trim() : ''
  const normalizedAuthToken = typeof authToken === 'string' ? authToken.trim() : ''
  const fallbackUrl = normalizedReturnUrl || buildKaitMiniCanonicalUrl(resolveMobilePublicRuntimeOrigin()) || KAIT_MINI_CANONICAL_PATH
  const query = new URLSearchParams({ return_url: fallbackUrl })
  if (normalizedAuthToken) {
    query.set('auth_token', normalizedAuthToken)
  }
  return `intent://${PUBLIC_MOBILE_NATIVE_PICKER_HOST}?${query.toString()}#Intent;scheme=${PUBLIC_MOBILE_NATIVE_PICKER_SCHEME};package=com.kait.mobilepublic;end`
}

export function requestMobilePublicNativePhotoPicker(_returnUrl?: string): boolean {
  // Temporarily disabled.
  // The experimental Android native bridge currently regresses runtime behavior on
  // real devices, so we force the stable HTML image picker path until the native
  // handoff is reworked and device-verified.
  return false
}

export type MobilePublicBackRequestSource = 'button' | 'history'

export interface MobilePublicBackRequestDetail {
  source: MobilePublicBackRequestSource
}

export type BeforeInstallPromptEvent = Event & {
  readonly platforms?: string[]
  readonly userChoice?: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>
  prompt: () => Promise<void>
}

export function isPublicMobileSession(): boolean {
  if (typeof window === 'undefined') return false
  return shouldBootstrapPublicMobileSession({
    search: window.location.search,
    hostname: window.location.hostname,
  }) || readPersistedPublicMobileSession(window.sessionStorage)
}

export function isStandaloneDisplayMode(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.matchMedia('(display-mode: standalone)').matches
      || window.matchMedia('(display-mode: window-controls-overlay)').matches
      || ((window.navigator as Navigator & { standalone?: boolean }).standalone === true)
  } catch {
    return false
  }
}

export function createMobilePublicBackRequestEvent(
  source: MobilePublicBackRequestSource,
): CustomEvent<MobilePublicBackRequestDetail> {
  return new CustomEvent<MobilePublicBackRequestDetail>(MOBILE_PUBLIC_BACK_REQUEST_EVENT, {
    bubbles: true,
    cancelable: true,
    detail: { source },
  })
}

export function dispatchMobilePublicBackRequest(source: MobilePublicBackRequestSource): boolean {
  if (typeof window === 'undefined') return false
  return !window.dispatchEvent(createMobilePublicBackRequestEvent(source))
}
