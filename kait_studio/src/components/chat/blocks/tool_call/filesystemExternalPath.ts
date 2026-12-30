export function isPhysicalFileSystemPath(value: string, platform?: string): boolean {
  const normalized = value.trim()
  if (!normalized || normalized.length > 4096) return false
  for (let index = 0; index < normalized.length; index += 1) {
    const codePoint = normalized.charCodeAt(index)
    if (codePoint <= 0x1f || codePoint === 0x7f) return false
  }
  if (/^\/workspace(?:\/|$)/i.test(normalized)) return false

  if (platform === 'win32') {
    return /^[A-Za-z]:[\\/]/.test(normalized) || normalized.startsWith('\\\\')
  }

  return normalized.startsWith('/') || /^[A-Za-z]:[\\/]/.test(normalized) || normalized.startsWith('\\\\')
}
