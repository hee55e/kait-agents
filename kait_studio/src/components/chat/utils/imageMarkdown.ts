export const CANONICAL_IMAGE_MARKDOWN_ALT_TEXT = 'image'

const STANDALONE_IMAGE_MARKDOWN_BLOCK_PATTERN = /^\s*(?:!\[[^\]]*\]\([^)]+\)\s*)+$/

function sanitizeAltText(value: string): string {
  const normalized = String(value || '').trim().replace(/[\r\n]+/g, ' ')
  if (!normalized) return CANONICAL_IMAGE_MARKDOWN_ALT_TEXT
  return normalized.replace(/\]/g, '\\]')
}

export function buildImageMarkdown(url: string, altText: string = CANONICAL_IMAGE_MARKDOWN_ALT_TEXT): string {
  const normalizedUrl = String(url || '').trim()
  if (!normalizedUrl) {
    throw new Error('image markdown url must be a non-empty string')
  }
  return `![${sanitizeAltText(altText)}](${normalizedUrl})`
}

export function isStandaloneImageMarkdownContent(content: unknown): boolean {
  if (typeof content !== 'string') return false
  const trimmed = content.trim()
  if (!trimmed) return false
  return STANDALONE_IMAGE_MARKDOWN_BLOCK_PATTERN.test(trimmed)
}
