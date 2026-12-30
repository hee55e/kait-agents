export const INTELLIGENCE_CATEGORY = {
  UNCATEGORIZED: '_uncategorized',
} as const

const UNCATEGORIZED_ALIASES = new Set<string>([
  '',
  'none',
  'null',
  'uncategorized',
  INTELLIGENCE_CATEGORY.UNCATEGORIZED,
])

const CATEGORY_PATH_PATTERN = /^[a-z0-9_-]+(?:\.[a-z0-9_-]+)*$/

function canonicalizeCategoryPath(value: unknown): string {
  if (value === null || value === undefined) {
    return INTELLIGENCE_CATEGORY.UNCATEGORIZED
  }

  let text = String(value).trim()
  if (UNCATEGORIZED_ALIASES.has(text.toLowerCase())) {
    return INTELLIGENCE_CATEGORY.UNCATEGORIZED
  }

  text = text.replace(/\\/g, '/')
  text = text.replace(/^\/+|\/+$/g, '')
  text = text.replace(/\//g, '.')
  text = text.replace(/\s+/g, '_')
  text = text.replace(/\.+/g, '.').replace(/^\.+|\.+$/g, '')
  text = text.toLowerCase()

  return text || INTELLIGENCE_CATEGORY.UNCATEGORIZED
}

export function normalizeIntelligenceCategoryPath(value: unknown): string {
  const normalized = canonicalizeCategoryPath(value)
  if (normalized === INTELLIGENCE_CATEGORY.UNCATEGORIZED) {
    return normalized
  }
  if (!CATEGORY_PATH_PATTERN.test(normalized)) {
    throw new Error(
      "Invalid category path. Use dot-separated tokens (a-z, 0-9, '_', '-') or '_uncategorized'."
    )
  }
  return normalized
}

export function normalizeIntelligenceCategoryOrUncategorized(value: unknown): string {
  try {
    return normalizeIntelligenceCategoryPath(value)
  } catch {
    return INTELLIGENCE_CATEGORY.UNCATEGORIZED
  }
}


export interface IntelligenceCategoryCarrier {
  category?: unknown
  intelligence_category?: unknown
  profile?: {
    category?: unknown
  } | null
  [key: string]: unknown
}

function isIntelligenceCategoryCarrier(value: unknown): value is IntelligenceCategoryCarrier {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function readNonEmptyCategoryValue(value: unknown): unknown {
  return typeof value === 'string' && value.trim().length > 0 ? value : null
}

export function extractIntelligenceCategoryValue(value: unknown): unknown {
  if (!isIntelligenceCategoryCarrier(value)) return value

  const directCategory = readNonEmptyCategoryValue(value.category)
  if (directCategory !== null) return directCategory

  const intelligenceCategory = readNonEmptyCategoryValue(value.intelligence_category)
  if (intelligenceCategory !== null) return intelligenceCategory

  const profileCategory = value.profile && typeof value.profile === 'object'
    ? readNonEmptyCategoryValue(value.profile.category)
    : null
  if (profileCategory !== null) return profileCategory

  return value.category
}

export function resolveIntelligenceCategoryPathOrUncategorized(value: unknown): string {
  return normalizeIntelligenceCategoryOrUncategorized(extractIntelligenceCategoryValue(value))
}

export function validateIntelligenceCategoryPath(value: unknown): boolean {
  try {
    normalizeIntelligenceCategoryPath(value)
    return true
  } catch {
    return false
  }
}

export function parseIntelligenceCategoryPath(value: unknown): string[] {
  const normalized = normalizeIntelligenceCategoryPath(value)
  if (normalized === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return []
  return normalized.split('.')
}

function humanizeCategoryToken(token: string): string {
  return token
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => {
      if (/^[a-z0-9]+$/.test(part) && part.length <= 3) {
        return part.toUpperCase()
      }
      return part.charAt(0).toUpperCase() + part.slice(1)
    })
    .join(' ')
}

export function formatIntelligenceCategoryLabel(value: unknown): string {
  const normalized = normalizeIntelligenceCategoryOrUncategorized(value)
  if (normalized === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return 'Uncategorized'
  return normalized
    .split('.')
    .map((segment) => humanizeCategoryToken(segment))
    .join(' / ')
}

export function formatCompactIntelligenceCategoryLabel(value: unknown): string {
  const normalized = normalizeIntelligenceCategoryOrUncategorized(value)
  if (normalized === INTELLIGENCE_CATEGORY.UNCATEGORIZED) return 'Uncategorized'

  const parts = parseIntelligenceCategoryPath(normalized)
  const trimmed = parts[0] === 'ai_os'
    ? (parts[1] === 'hq' && parts[2] === 'kait' ? parts.slice(3) : parts.slice(1))
    : parts

  const displayParts = trimmed.length >= 2
    ? trimmed.slice(-2)
    : trimmed

  return displayParts
    .map((segment) => humanizeCategoryToken(segment))
    .join(' / ')
}
