function isWindowsDriveRoot(path: string): boolean {
  return /^[A-Za-z]:[\\/]?$/.test(path)
}

function detectSeparator(path: string): '/' | '\\' {
  return path.includes('\\') ? '\\' : '/'
}

/**
 * Normalizes file browser paths for comparison while preserving root semantics.
 */
export function normalizeFileBrowserPath(path: string): string {
  if (!path) return ''

  let normalized = path.replace(/\\/g, '/').replace(/\/+/g, '/')
  if (normalized.length > 1 && normalized.endsWith('/')) {
    normalized = normalized.slice(0, -1)
  }
  return normalized
}

export function isSameOrDescendantFileBrowserPath(candidatePath: string, basePath: string): boolean {
  const candidate = normalizeFileBrowserPath(candidatePath)
  const base = normalizeFileBrowserPath(basePath)

  if (!base) return true
  if (candidate === base) return true
  if (base === '/') return candidate.startsWith('/')
  return candidate.startsWith(`${base}/`)
}

export function sanitizeFileBrowserRoots(paths: readonly string[]): string[] {
  const sanitizedRoots: string[] = []
  const seenNormalizedRoots = new Set<string>()

  for (const rawPath of paths) {
    const trimmedPath = typeof rawPath === 'string' ? rawPath.trim() : ''
    if (!trimmedPath) continue

    const normalizedPath = normalizeFileBrowserPath(trimmedPath)
    if (!normalizedPath || seenNormalizedRoots.has(normalizedPath)) continue

    seenNormalizedRoots.add(normalizedPath)
    sanitizedRoots.push(trimmedPath)
  }

  return sanitizedRoots
}

export function isFileBrowserPathWithinRoots(candidatePath: string, allowedRoots: readonly string[]): boolean {
  return allowedRoots.some((rootPath) => isSameOrDescendantFileBrowserPath(candidatePath, rootPath))
}

export function findClosestContainingFileBrowserRoot(
  candidatePath: string,
  allowedRoots: readonly string[],
): string | null {
  let closestRoot: string | null = null
  let closestDepth = -1

  for (const rootPath of allowedRoots) {
    if (!isSameOrDescendantFileBrowserPath(candidatePath, rootPath)) continue

    const normalizedRootPath = normalizeFileBrowserPath(rootPath)
    if (normalizedRootPath.length <= closestDepth) continue

    closestRoot = rootPath
    closestDepth = normalizedRootPath.length
  }

  return closestRoot
}

/**
 * Prefer the backend parent contract and only fall back to local derivation when absent.
 */
export function resolveFileBrowserParentPath(
  currentPath: string,
  backendParentPath?: string | null
): string | null {
  if (typeof backendParentPath === 'string' && backendParentPath.trim()) {
    return backendParentPath
  }

  if (!currentPath) return null
  if (currentPath === '/') return null
  if (isWindowsDriveRoot(currentPath)) return null

  const separator = detectSeparator(currentPath)
  const trimmed = currentPath.length > 1 && /[\\/]$/.test(currentPath)
    ? currentPath.slice(0, -1)
    : currentPath

  const lastSeparatorIndex = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'))
  if (lastSeparatorIndex < 0) return null

  const head = trimmed.slice(0, lastSeparatorIndex)
  if (!head) {
    return separator === '\\' ? '\\' : '/'
  }

  if (/^[A-Za-z]:$/.test(head)) {
    return `${head}${separator}`
  }

  return head
}

export function resolveAllowedFileBrowserParentPath(
  currentPath: string,
  backendParentPath: string | null | undefined,
  allowedRoots: readonly string[],
): string | null {
  const resolvedParentPath = resolveFileBrowserParentPath(currentPath, backendParentPath)
  if (!resolvedParentPath) return null

  return isFileBrowserPathWithinRoots(resolvedParentPath, allowedRoots)
    ? resolvedParentPath
    : null
}

export function resolveFileBrowserAllowedHomePath(
  currentPath: string,
  allowedRoots: readonly string[],
): string | null {
  return findClosestContainingFileBrowserRoot(currentPath, allowedRoots) ?? allowedRoots[0] ?? null
}
