export function normalizeSessionIdText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized.length > 0 ? normalized : null
}

export function normalizeViewportText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}
