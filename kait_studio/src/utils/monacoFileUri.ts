export function toMonacoFileUri(filePath: string, variant?: string): string {
  const suffix = variant ? `?kait-${variant}=1` : ''
  if (/^file:\/\//i.test(filePath)) return `${filePath}${suffix}`

  const normalizedPath = filePath.replace(/\\/g, '/')
  if (/^[A-Za-z]:\//.test(normalizedPath)) {
    return `file:///${encodeURI(normalizedPath)}${suffix}`
  }
  if (normalizedPath.startsWith('/')) {
    return `file://${encodeURI(normalizedPath)}${suffix}`
  }
  return `inmemory://model/${encodeURIComponent(filePath)}${suffix}`
}
