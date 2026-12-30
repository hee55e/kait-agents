function normalizeComparableBrowserUrl(rawUrl: string): string {
  const trimmed = String(rawUrl || '').trim()
  if (!trimmed) return ''
  try {
    return new URL(trimmed).toString()
  } catch {
    return trimmed
  }
}

export function shouldApplyRequestedBrowserUrl(
  requestedUrl: string,
  currentUrl: string
): boolean {
  const normalizedRequestedUrl = normalizeComparableBrowserUrl(requestedUrl)
  if (!normalizedRequestedUrl) return false

  const normalizedCurrentUrl = normalizeComparableBrowserUrl(currentUrl)
  if (!normalizedCurrentUrl) return true

  return normalizedRequestedUrl !== normalizedCurrentUrl
}
