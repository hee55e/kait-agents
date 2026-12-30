export type DesktopHostWindowRole =
  | 'main'
  | 'mini'
  | 'chatFull'
  | 'miniPopup'
  | 'authPopup'
  | 'devtools'
  | 'popup'
  | 'unknown'

const KNOWN_DESKTOP_HOST_ROLES = new Set<string>([
  'main',
  'mini',
  'chatFull',
  'miniPopup',
  'authPopup',
  'devtools',
  'popup',
  'unknown',
])

export function normalizeDesktopHostWindowRole(role?: string | null): DesktopHostWindowRole {
  const normalized = typeof role === 'string' ? role.trim() : ''
  if (normalized === 'chat') return 'chatFull'
  if (KNOWN_DESKTOP_HOST_ROLES.has(normalized)) return normalized as DesktopHostWindowRole
  return 'unknown'
}

export function readDesktopHostWindowRole(win: Window | undefined = typeof window === 'undefined' ? undefined : window): DesktopHostWindowRole {
  const desktopApi = win?.kaitDesktop as { hostWindow?: { role?: string | null } } | undefined
  return normalizeDesktopHostWindowRole(desktopApi?.hostWindow?.role)
}

export function isElectronHostWindow(win: Window | undefined = typeof window === 'undefined' ? undefined : window): boolean {
  return win?.kaitDesktop?.isElectron === true
}
