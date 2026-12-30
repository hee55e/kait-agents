export const WIKI_LINK_PATTERN = /\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g
export const HASH_TAG_PATTERN = /(^|[\s(])#([a-zA-Z0-9_\u3131-\u318E\uAC00-\uD7A3-]+)/g
export const LIVE_MARKDOWN_LINK_PATTERN = /\[([^\]]+)\]\(([^)]+)\)/g

export type InternalMarkdownLinkTarget =
  | { type: 'wiki'; value: string }
  | { type: 'tag'; value: string }

export function safeDecodeURIComponent(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch {
    return value
  }
}

export function rewriteWikiAndTagsToMarkdownLinks(markdown: string): string {
  const withHashtags = markdown.replace(HASH_TAG_PATTERN, (match, prefix: string, tag: string) => {
    const normalizedTag = String(tag || '').trim()
    if (!normalizedTag) return match
    return `${prefix}[#${normalizedTag}](#tag:${encodeURIComponent(normalizedTag)})`
  })

  return withHashtags.replace(WIKI_LINK_PATTERN, (match, link: string, label?: string) => {
    const target = String(link || '').trim()
    const display = String(label || link || '').trim()
    if (!target || !display) return match
    return `[${display}](#wiki:${encodeURIComponent(target)})`
  })
}

export function parseInternalMarkdownHref(href: string): InternalMarkdownLinkTarget | null {
  if (href.startsWith('#wiki:')) {
    const decoded = safeDecodeURIComponent(href.slice('#wiki:'.length))
    return decoded ? { type: 'wiki', value: decoded } : null
  }

  if (href.startsWith('#tag:')) {
    const decoded = safeDecodeURIComponent(href.slice('#tag:'.length))
    return decoded ? { type: 'tag', value: decoded } : null
  }

  return null
}

/** Local document IDs shared with the offline docs navigation contract. */
export function nextMarkdownHeadingId(text: string, seen: Set<string>): string {
  const base = text.toLowerCase().replace(/[^\p{L}\p{N}_\- ]/gu, '').replace(/ /g, '-')
  let id = base
  let suffix = 0
  while (seen.has(id)) id = `${base}-${++suffix}`
  seen.add(id)
  return id
}

/** Only a local file consumer may turn a relative href into another local file. */
export function resolveMarkdownDocumentLink(href: string, sourcePath: string): { path: string; fragment: string; name: string } | null {
  if (href.startsWith('#kait-file:')) {
    try { href = decodeURIComponent(href.slice('#kait-file:'.length)) } catch { return null }
    // Auto-linked code locators retain the existing repository-path consumer.
    if (/^(?:kait_os_main|kait_studio|kait_core|kait_core_desktop)\//.test(href)) return null
  }
  if (!href || /^[#/?\\]|^[a-z][a-z\d+.-]*:/i.test(href)) return null
  const source = sourcePath.replace(/\\/g, '/')
  if (!source.startsWith('/') && !/^[a-z]:\//i.test(source)) return null
  try {
    const target = new URL(href, `file://${source.startsWith('/') ? '' : '/'}${source.split('/').map(encodeURIComponent).join('/')}`)
    if (target.protocol !== 'file:' || target.host) return null
    let path = decodeURIComponent(target.pathname)
    if (/^[a-z]:\//i.test(source)) path = path.replace(/^\//, '')
    if (path.endsWith('/')) return null
    return { path, fragment: decodeURIComponent(target.hash.slice(1)), name: path.split('/').pop() || path }
  } catch { return null }
}
