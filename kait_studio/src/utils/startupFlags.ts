const TRUE_VALUES = new Set(['1', 'true', 'on', 'yes'])
const FALSE_VALUES = new Set(['0', 'false', 'off', 'no'])

export function parseBooleanLike(value: unknown): boolean | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (!normalized) return null
  if (TRUE_VALUES.has(normalized)) return true
  if (FALSE_VALUES.has(normalized)) return false
  return null
}

export function readQueryBoolean(keys: readonly string[]): boolean | null {
  if (typeof window === 'undefined') return null
  const params = new URLSearchParams(window.location.search)
  for (const key of keys) {
    if (!params.has(key)) continue
    const value = params.get(key) ?? ''
    if (!value) return true
    const parsed = parseBooleanLike(value)
    if (parsed !== null) return parsed
  }
  return null
}

export function isStartupSafeModeEnabled(): boolean {
  return readQueryBoolean(['safeMode', 'safe']) === true
}

export function shouldRestorePersistedCanvasWorkspace(): boolean {
  const explicit = readQueryBoolean(['restoreCanvas', 'canvasRestore'])
  if (explicit !== null) return explicit
  return !isStartupSafeModeEnabled()
}
