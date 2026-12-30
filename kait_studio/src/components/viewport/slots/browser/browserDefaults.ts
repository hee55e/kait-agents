/**
 * Browser first-open contract.
 *
 * The Electron webview still needs a safe loadable substrate, so the runtime
 * source remains `about:blank`. The Studio surface must not visually present a
 * blank browser as the first-open state; UI chrome maps the same substrate to a
 * branded internal start page.
 */
export const DEFAULT_BROWSER_LANDING_URL = 'about:blank'
export const KAIT_BROWSER_HOME_DISPLAY_URL = 'kait://start'
export const KAIT_BROWSER_HOME_TITLE = 'KAIT Start'

/**
 * Settings is a page, not a dialog. Edge and Chrome both serve settings as a full
 * page (`edge://settings`, `chrome://settings`) with a sidebar and search, and
 * Electron ships no such internal page, so Studio draws it as an overlay over the
 * same blank substrate the start page uses.
 */
export const KAIT_BROWSER_SETTINGS_DISPLAY_URL = 'kait://settings'
export const KAIT_BROWSER_SETTINGS_TITLE = '설정'

/**
 * The store the landing page links to. Desktop installs store extensions into the
 * signed-in account's profile, so this is the real Chrome Web Store rather than a
 * curated in-app list.
 */
export const KAIT_BROWSER_EXTENSION_MARKET_URL = 'https://chromewebstore.google.com/'

export function isKaitBrowserHomeUrl(value: unknown): boolean {
  if (typeof value !== 'string') return false
  const normalized = value.trim().toLowerCase()
  return normalized === DEFAULT_BROWSER_LANDING_URL
    || normalized === KAIT_BROWSER_HOME_DISPLAY_URL
}

export function isKaitBrowserSettingsUrl(value: unknown): boolean {
  if (typeof value !== 'string') return false
  return value.trim().toLowerCase() === KAIT_BROWSER_SETTINGS_DISPLAY_URL
}

/** Every Studio-owned internal page. These never reach the Electron webview. */
export function isKaitBrowserInternalUrl(value: unknown): boolean {
  return isKaitBrowserHomeUrl(value) || isKaitBrowserSettingsUrl(value)
}

export function toKaitBrowserDisplayUrl(value: unknown): string {
  if (isKaitBrowserSettingsUrl(value)) return KAIT_BROWSER_SETTINGS_DISPLAY_URL
  return isKaitBrowserHomeUrl(value) ? KAIT_BROWSER_HOME_DISPLAY_URL : String(value || '').trim()
}

export function toKaitBrowserNavigationUrl(value: unknown): string {
  return isKaitBrowserInternalUrl(value) ? DEFAULT_BROWSER_LANDING_URL : String(value || '').trim()
}

export function toKaitBrowserDisplayTitle(title: unknown, url: unknown): string {
  const normalizedTitle = typeof title === 'string' ? title.trim() : ''
  if (isKaitBrowserSettingsUrl(url)) {
    return normalizedTitle || KAIT_BROWSER_SETTINGS_TITLE
  }
  if (isKaitBrowserHomeUrl(url)) {
    return normalizedTitle || KAIT_BROWSER_HOME_TITLE
  }
  return normalizedTitle
}
