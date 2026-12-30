import { REHYPE_WHITELIST_SCHEMA } from './schema'

const ATTRIBUTE_PATTERN = /([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/g
const BOOLEAN_ATTRIBUTE_PATTERN = /\b(open)\b/gi

const SAFE_TARGETS: Set<string> = new Set(['_blank', '_self'])
const HREF_PROTOCOLS: Set<string> = new Set(REHYPE_WHITELIST_SCHEMA.protocols.href)
const SRC_PROTOCOLS: Set<string> = new Set(REHYPE_WHITELIST_SCHEMA.protocols.src)

function parseUrlProtocol(value: string): string | null {
  if (!value) return null
  const match = value.trim().match(/^([a-zA-Z][a-zA-Z0-9+.-]*):/)
  if (!match) return null
  return match[1].toLowerCase()
}

function isRelativeUrl(value: string): boolean {
  return /^([#/.]|\.{2}\/)/.test(value)
}

function isDataImage(value: string): boolean {
  return /^data:image\/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$/i.test(value)
}

export function parseHtmlAttributes(raw: string): Record<string, string> {
  const attributes: Record<string, string> = {}
  if (!raw) return attributes

  ATTRIBUTE_PATTERN.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = ATTRIBUTE_PATTERN.exec(raw)) !== null) {
    const [, key, v1, v2, v3] = match
    attributes[key.toLowerCase()] = (v1 ?? v2 ?? v3 ?? '').trim()
  }

  BOOLEAN_ATTRIBUTE_PATTERN.lastIndex = 0
  let boolMatch: RegExpExecArray | null
  while ((boolMatch = BOOLEAN_ATTRIBUTE_PATTERN.exec(raw)) !== null) {
    attributes[boolMatch[1].toLowerCase()] = 'true'
  }

  return attributes
}

export function sanitizeHref(rawHref: string | undefined): string | null {
  if (!rawHref) return null
  const href = rawHref.trim()
  if (!href) return null

  if (isRelativeUrl(href)) return href

  const protocol = parseUrlProtocol(href)
  if (!protocol) return null
  if (!HREF_PROTOCOLS.has(protocol)) return null

  return href
}

export function sanitizeSrc(rawSrc: string | undefined): string | null {
  if (!rawSrc) return null
  const src = rawSrc.trim()
  if (!src) return null

  if (isRelativeUrl(src)) return src

  if (src.toLowerCase().startsWith('data:')) {
    return isDataImage(src) ? src : null
  }

  const protocol = parseUrlProtocol(src)
  if (!protocol) return null
  if (!SRC_PROTOCOLS.has(protocol)) return null

  return src
}

export function sanitizeTarget(rawTarget: string | undefined): '_blank' | '_self' | undefined {
  if (!rawTarget) return undefined
  const normalized = rawTarget.trim().toLowerCase()
  if (!SAFE_TARGETS.has(normalized)) return undefined
  return normalized as '_blank' | '_self'
}

export function sanitizeDimension(rawValue: string | undefined): number | undefined {
  if (!rawValue) return undefined
  const numeric = Number(rawValue)
  if (!Number.isFinite(numeric)) return undefined
  if (numeric <= 0 || numeric > 4096) return undefined
  return Math.floor(numeric)
}

export function decodeHtmlEntities(value: string): string {
  if (!value || typeof window === 'undefined' || typeof document === 'undefined') return value

  const textarea = document.createElement('textarea')
  textarea.innerHTML = value
  return textarea.value
}
