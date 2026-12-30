export function basenameFromPathLike(pathLike: string | null | undefined, fallback = 'Untitled file'): string {
  const normalized = (pathLike || '').replace(/\\+/g, '/')
  const segments = normalized.split('/').filter(Boolean)
  return segments[segments.length - 1] || normalized || fallback
}
