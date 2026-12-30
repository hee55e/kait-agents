import { canonicalizeAssetPath } from '../../../utils/mediaUrl'

export type UrlType = 'youtube' | 'image' | 'video' | 'audio' | 'pdf' | 'document' | 'link' | 'unknown'

export interface ClassifiedUrl {
  type: UrlType
  url: string
  videoId?: string
}

export interface StandaloneUrlLine {
  text: string | null
  url: string
}

interface MarkdownDestinationMatch {
  value: string
  destinationStartIndex: number
  destinationEndIndex: number
  endIndex: number
}

interface MarkdownInlineLinkMatch {
  text: string
  url: string
  consumedLength: number
}

interface MarkdownInlineImageMatch {
  alt: string
  url: string
  consumedLength: number
}

interface MarkdownUrlToken {
  url: string
  start: number
  end: number
}

interface MarkdownDestinationValueMatch {
  value: string
  rawStartIndex: number
  rawEndIndex: number
  nextIndex: number
}

const STANDALONE_BARE_URL_PATTERN = /^(https?:\/\/[^\s]+)$/
const STANDALONE_LABELED_URL_PATTERN = /^([^:：]{1,40})[:：]\s*(\S+)$/
const STANDALONE_MARKDOWN_LINK_PREFIX_PATTERN = /^\[([^\]]+)\]\(/
const IMAGE_ASSET_PATH_PATTERN = /^\/api\/v1\/image-search\/assets\/[a-z0-9-]+(?:\?[^\s]*)?$/i
const VIDEO_ASSET_PATH_PATTERN = /^\/api\/v1\/video-search\/assets\/[a-z0-9-]+(?:\?[^\s]*)?$/i
const AUDIO_ASSET_PATH_PATTERN = /^\/api\/v1\/audio-search\/assets\/[a-z0-9-]+(?:\?[^\s]*)?$/i
const FILES_IMAGE_PATH_PATTERN = /^\/files\/.+\.(?:jpg|jpeg|png|gif|webp|svg|bmp|ico)(?:\?[^#\s]*)?(?:#[^\s]*)?$/i
const FILES_VIDEO_PATH_PATTERN = /^\/files\/.+\.(?:mp4|mov|webm|m4v|ogv|ogg)(?:\?[^#\s]*)?(?:#[^\s]*)?$/i
const FILES_AUDIO_PATH_PATTERN = /^\/files\/.+\.(?:mp3|wav|m4a|aac|flac|oga|opus|weba)(?:\?[^#\s]*)?(?:#[^\s]*)?$/i
const PDF_URL_PATTERN = /\.pdf(?:\?.*)?$/i
const DOCUMENT_URL_PATTERN = /\.(doc|docx|xls|xlsx|ppt|pptx|rtf)(?:\?.*)?$/i
const MEDIA_SOURCE_LINE_PATTERN = /^\[\s*(?:Image|Video|Audio)\s+Source\s*:\s*([^\]]+?)\s*\]$/i
const MEDIA_SOURCE_LABEL_PATTERN = /^(image|video|audio)(?:\s+source)?$/i

export function extractYouTubeId(url: string | null | undefined): string | null {
  if (!url) return null
  const patterns = [
    /(?:youtube\.com\/watch\?v=|youtu\.be\/|youtube\.com\/embed\/)([a-zA-Z0-9_-]{11})/,
    /youtube\.com\/shorts\/([a-zA-Z0-9_-]{11})/,
  ]
  for (const pattern of patterns) {
    const match = url.match(pattern)
    if (match) return match[1]
  }
  return null
}

export function isExternalHttpUrl(url: string | null | undefined): boolean {
  return Boolean(url && /^https?:\/\//i.test(url))
}

function resolveAssetUrlCandidateByPathPattern(raw: string | null | undefined, pathPattern: RegExp): string | null {
  if (!raw) return null

  const candidate = canonicalizeAssetPath(String(raw).trim())
  if (!candidate) return null

  if (pathPattern.test(candidate)) {
    return candidate
  }

  if (!isExternalHttpUrl(candidate)) return null

  try {
    const parsed = new URL(candidate)
    const normalizedPath = `${parsed.pathname}${parsed.search || ''}`
    if (pathPattern.test(normalizedPath)) {
      return candidate
    }
  } catch {
    return null
  }

  return null
}

function resolveFilesMediaUrlCandidate(raw: string | null | undefined, pathPattern: RegExp): string | null {
  if (!raw) return null

  const candidate = canonicalizeAssetPath(String(raw).trim())
  if (!candidate) return null

  if (!pathPattern.test(candidate)) return null
  return candidate
}

export function resolveImageAssetUrlCandidate(raw: string | null | undefined): string | null {
  const filesCandidate = resolveFilesMediaUrlCandidate(raw, FILES_IMAGE_PATH_PATTERN)
  if (filesCandidate) return filesCandidate
  return resolveAssetUrlCandidateByPathPattern(raw, IMAGE_ASSET_PATH_PATTERN)
}

export function resolveVideoAssetUrlCandidate(raw: string | null | undefined): string | null {
  const filesCandidate = resolveFilesMediaUrlCandidate(raw, FILES_VIDEO_PATH_PATTERN)
  if (filesCandidate) return filesCandidate
  return resolveAssetUrlCandidateByPathPattern(raw, VIDEO_ASSET_PATH_PATTERN)
}

export function resolveAudioAssetUrlCandidate(raw: string | null | undefined): string | null {
  const filesCandidate = resolveFilesMediaUrlCandidate(raw, FILES_AUDIO_PATH_PATTERN)
  if (filesCandidate) return filesCandidate

  const byPathPattern = resolveAssetUrlCandidateByPathPattern(raw, AUDIO_ASSET_PATH_PATTERN)
  if (byPathPattern) return byPathPattern
  if (!raw) return null

  const candidate = canonicalizeAssetPath(String(raw).trim())
  if (!candidate) return null
  if (/^data:audio\/[a-z0-9.+-]+;base64,[a-z0-9+/=\s]+$/i.test(candidate)) return candidate
  if (/\.(mp3|wav|m4a|aac|flac|oga|opus|weba)(\?.*)?$/i.test(candidate)) return candidate
  return null
}

export function extractLocalAssetFromSourceLine(
  line: string
): { url: string; type: 'image' | 'video' | 'audio'; fromSourceLabel: boolean } | null {
  const trimmed = line.trim()
  if (!trimmed) return null

  const sourceMatch = trimmed.match(MEDIA_SOURCE_LINE_PATTERN)
  const candidate = sourceMatch ? sourceMatch[1] : trimmed

  const imageUrl = resolveImageAssetUrlCandidate(candidate)
  if (imageUrl) {
    return { url: imageUrl, type: 'image', fromSourceLabel: Boolean(sourceMatch) }
  }

  const videoUrl = resolveVideoAssetUrlCandidate(candidate)
  if (videoUrl) {
    return { url: videoUrl, type: 'video', fromSourceLabel: Boolean(sourceMatch) }
  }

  const audioUrl = resolveAudioAssetUrlCandidate(candidate)
  if (audioUrl) {
    return { url: audioUrl, type: 'audio', fromSourceLabel: Boolean(sourceMatch) }
  }

  return null
}

export function resolveMediaSourceLabelType(
  text: string | null | undefined
): 'image' | 'video' | 'audio' | null {
  if (!text) return null
  const normalized = String(text).trim()
  if (!normalized) return null

  const match = normalized.match(MEDIA_SOURCE_LABEL_PATTERN)
  if (!match) return null

  const type = match[1]?.toLowerCase()
  if (type === 'image' || type === 'video' || type === 'audio') {
    return type
  }
  return null
}

export function isImageUrl(url: string | null | undefined): boolean {
  if (!url) return false
  if (/^data:image\/[a-z0-9.+-]+;base64,[a-z0-9+/=\s]+$/i.test(url)) return true
  if (resolveImageAssetUrlCandidate(url)) return true
  const imageExtensions = /\.(jpg|jpeg|png|gif|webp|svg|bmp|ico)(\?.*)?$/i
  return imageExtensions.test(url)
}

export function isVideoUrl(url: string | null | undefined): boolean {
  if (!url) return false
  if (/^data:video\/[a-z0-9.+-]+;base64,[a-z0-9+/=\s]+$/i.test(url)) return true
  if (resolveVideoAssetUrlCandidate(url)) return true
  const videoExtensions = /\.(mp4|mov|webm|m4v|ogv|ogg)(\?.*)?$/i
  return videoExtensions.test(url)
}

export function isAudioUrl(url: string | null | undefined): boolean {
  if (!url) return false
  if (resolveAudioAssetUrlCandidate(url)) return true
  return false
}

export function isPdfUrl(url: string | null | undefined): boolean {
  if (!url) return false
  if (/^data:application\/pdf;base64,[a-z0-9+/=\s]+$/i.test(url)) return true
  const candidate = url.split('#')[0] || url
  return PDF_URL_PATTERN.test(candidate)
}

export function isDocumentUrl(url: string | null | undefined): boolean {
  if (!url) return false
  const candidate = url.split('#')[0] || url
  return DOCUMENT_URL_PATTERN.test(candidate)
}

export function classifyUrl(url: string | null | undefined): ClassifiedUrl {
  if (!url) return { type: 'unknown', url: url || '' }

  const youtubeId = extractYouTubeId(url)
  if (youtubeId) return { type: 'youtube', url, videoId: youtubeId }

  if (isImageUrl(url)) return { type: 'image', url }
  if (isVideoUrl(url)) return { type: 'video', url }
  if (isAudioUrl(url)) return { type: 'audio', url }
  if (isPdfUrl(url)) return { type: 'pdf', url }
  if (isDocumentUrl(url)) return { type: 'document', url }

  return { type: 'link', url }
}

function parseBalancedMarkdownDestination(source: string, openParenIndex: number): MarkdownDestinationMatch | null {
  if (openParenIndex < 0 || source[openParenIndex] !== '(') return null

  const max = source.length
  let cursor = openParenIndex + 1

  cursor = skipMarkdownLinkWhitespace(source, cursor)
  const destination = parseMarkdownDestinationValue(source, cursor)
  if (!destination) return null

  cursor = skipMarkdownLinkWhitespace(source, destination.nextIndex)
  const titleEndIndex = parseMarkdownTitleEndIndex(source, cursor)
  if (titleEndIndex !== null) {
    cursor = skipMarkdownLinkWhitespace(source, titleEndIndex)
  }

  if (cursor >= max || source[cursor] !== ')') return null

  return {
    value: destination.value,
    destinationStartIndex: destination.rawStartIndex,
    destinationEndIndex: destination.rawEndIndex,
    endIndex: cursor,
  }
}

function skipMarkdownLinkWhitespace(source: string, startIndex: number): number {
  let index = startIndex
  while (index < source.length) {
    const char = source[index]
    if (char !== ' ' && char !== '\t' && char !== '\n') break
    index++
  }
  return index
}

const MARKDOWN_ESCAPABLE_PUNCTUATION = new Set(
  "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~".split('')
)

function unescapeMarkdownDestination(value: string): string {
  if (/^(?:[A-Za-z]:\\|\\\\)/.test(value)) return value
  return value.replace(/\\(.)/g, (match, escaped: string) => (
    MARKDOWN_ESCAPABLE_PUNCTUATION.has(escaped) ? escaped : match
  ))
}

function isLegacyFilesystemMarkdownDestination(source: string, startIndex: number): boolean {
  const remaining = source.slice(startIndex)
  return /^(?:[A-Za-z]:[\\/]|\\\\|\/\/)/.test(remaining)
}

function isMarkdownTitleBoundaryAfterWhitespace(source: string, startIndex: number): boolean {
  const nextIndex = skipMarkdownLinkWhitespace(source, startIndex)
  if (source[nextIndex] === ')') return true

  const titleEndIndex = parseMarkdownTitleEndIndex(source, nextIndex)
  if (titleEndIndex === null) return false
  return source[skipMarkdownLinkWhitespace(source, titleEndIndex)] === ')'
}

function parseMarkdownDestinationValue(
  source: string,
  startIndex: number
): MarkdownDestinationValueMatch | null {
  if (startIndex >= source.length) return null

  if (source[startIndex] === '<') {
    let cursor = startIndex + 1

    while (cursor < source.length) {
      const char = source[cursor]

      if (char === '\n' || char === '<') return null
      if (char === '>') {
        const rawValue = source.slice(startIndex + 1, cursor)
        if (!rawValue.trim()) return null
        return {
          value: unescapeMarkdownDestination(rawValue.trim()),
          rawStartIndex: startIndex,
          rawEndIndex: cursor + 1,
          nextIndex: cursor + 1,
        }
      }
      if (char === '\\' && cursor + 1 < source.length) {
        cursor += 2
        continue
      }

      cursor++
    }

    return null
  }

  let cursor = startIndex
  let nestedDepth = 0

  const allowFilesystemSpaces = isLegacyFilesystemMarkdownDestination(source, startIndex)

  while (cursor < source.length) {
    const char = source[cursor]
    const charCode = source.charCodeAt(cursor)

    if (char === ' ') {
      if (!allowFilesystemSpaces || isMarkdownTitleBoundaryAfterWhitespace(source, cursor)) break
      cursor++
      continue
    }
    if (char === '\t' || char === '\n') break
    if (charCode < 0x20 || charCode === 0x7f) break

    if (char === '\\' && cursor + 1 < source.length) {
      if (source[cursor + 1] === ' ') break
      cursor += 2
      continue
    }

    if (char === '(') {
      nestedDepth++
      if (nestedDepth > 32) return null
      cursor++
      continue
    }

    if (char === ')') {
      if (nestedDepth === 0) break
      nestedDepth--
      cursor++
      continue
    }

    cursor++
  }

  if (cursor === startIndex || nestedDepth !== 0) return null

  const rawValue = source.slice(startIndex, cursor).trimEnd()
  if (!rawValue) return null

  return {
    value: unescapeMarkdownDestination(rawValue),
    rawStartIndex: startIndex,
    rawEndIndex: startIndex + rawValue.length,
    nextIndex: cursor,
  }
}

function parseMarkdownTitleEndIndex(source: string, startIndex: number): number | null {
  if (startIndex >= source.length) return null

  const opener = source[startIndex]
  let closer = opener
  if (opener !== '"' && opener !== "'" && opener !== '(') return null
  if (opener === '(') closer = ')'

  let cursor = startIndex + 1
  while (cursor < source.length) {
    const char = source[cursor]
    if (char === '\\' && cursor + 1 < source.length) {
      cursor += 2
      continue
    }
    if (char === closer) return cursor + 1
    if (char === '\n' && closer !== ')') return null
    if (char === '(' && closer === ')') return null
    cursor++
  }

  return null
}

export function parseMarkdownImageAtStart(source: string): MarkdownInlineImageMatch | null {
  const prefixMatch = source.match(/^!\[([^\]]*)\]\(/)
  if (!prefixMatch) return null

  const destination = parseBalancedMarkdownDestination(source, prefixMatch[0].length - 1)
  if (!destination) return null

  const url = destination.value.trim()
  if (!url) return null

  return {
    alt: prefixMatch[1] || 'image',
    url,
    consumedLength: destination.endIndex + 1,
  }
}

export function parseMarkdownLinkAtStart(source: string): MarkdownInlineLinkMatch | null {
  const prefixMatch = source.match(/^\[([^\]]+)\]\(/)
  if (!prefixMatch) return null

  const destination = parseBalancedMarkdownDestination(source, prefixMatch[0].length - 1)
  if (!destination) return null

  const url = destination.value.trim()
  if (!url) return null

  return {
    text: prefixMatch[1],
    url,
    consumedLength: destination.endIndex + 1,
  }
}


export function rewriteMarkdownDestinations(
  source: string,
  rewrite: (destination: string) => string | null
): string {
  if (!source || !source.includes('](')) return source

  let output = ''
  let sourceCursor = 0
  let scanIndex = 0
  let changed = false

  while (scanIndex < source.length) {
    const remaining = source.slice(scanIndex)
    // Literal code spans are not destinations, including spans delimited by multiple backticks.
    if (remaining[0] === '\\') {
      scanIndex += Math.min(2, remaining.length)
      continue
    }
    const codeDelimiter = remaining.match(/^`+/)?.[0]
    if (codeDelimiter) {
      const runs = /`+/g
      runs.lastIndex = scanIndex + codeDelimiter.length
      let closing: RegExpExecArray | null
      while ((closing = runs.exec(source)) && closing[0].length !== codeDelimiter.length) { /* find matching run */ }
      scanIndex = closing ? closing.index + closing[0].length : scanIndex + codeDelimiter.length
      continue
    }
    const prefixMatch = remaining.match(/^!?\[([^\]]*)\]\(/)
    if (!prefixMatch) {
      scanIndex++
      continue
    }

    const destination = parseBalancedMarkdownDestination(
      remaining,
      prefixMatch[0].length - 1
    )
    if (!destination) {
      scanIndex++
      continue
    }

    const replacement = rewrite(destination.value.trim())
    if (replacement) {
      const absoluteStart = scanIndex + destination.destinationStartIndex
      const absoluteEnd = scanIndex + destination.destinationEndIndex
      output += source.slice(sourceCursor, absoluteStart)
      output += replacement
      sourceCursor = absoluteEnd
      changed = true
    }

    scanIndex += destination.endIndex + 1
  }

  return changed ? output + source.slice(sourceCursor) : source
}

function collectMarkdownUrlTokens(source: string): MarkdownUrlToken[] {
  if (!source || !source.includes('](')) return []

  const tokens: MarkdownUrlToken[] = []
  let index = 0

  while (index < source.length) {
    const remaining = source.slice(index)
    const imageMatch = parseMarkdownImageAtStart(remaining)
    if (imageMatch) {
      if (/^https?:\/\//i.test(imageMatch.url)) {
        tokens.push({
          url: imageMatch.url,
          start: index,
          end: index + imageMatch.consumedLength,
        })
      }
      index += imageMatch.consumedLength
      continue
    }

    const linkMatch = parseMarkdownLinkAtStart(remaining)
    if (linkMatch) {
      if (/^https?:\/\//i.test(linkMatch.url)) {
        tokens.push({
          url: linkMatch.url,
          start: index,
          end: index + linkMatch.consumedLength,
        })
      }
      index += linkMatch.consumedLength
      continue
    }

    index++
  }

  return tokens
}

export function parseStandaloneUrlLine(line: string): StandaloneUrlLine | null {
  const trimmed = line.trim()
  if (!trimmed) return null

  const localAsset = extractLocalAssetFromSourceLine(trimmed)
  if (localAsset) {
    const mediaLabel =
      localAsset.type === 'video'
        ? 'Video'
        : localAsset.type === 'audio'
          ? 'Audio'
          : 'Image'
    return {
      text: localAsset.fromSourceLabel ? `${mediaLabel} Source` : null,
      url: localAsset.url,
    }
  }

  const bareUrlMatch = trimmed.match(STANDALONE_BARE_URL_PATTERN)
  if (bareUrlMatch) {
    return {
      text: null,
      url: bareUrlMatch[1],
    }
  }

  const labeledUrlMatch = trimmed.match(STANDALONE_LABELED_URL_PATTERN)
  if (labeledUrlMatch) {
    const label = labeledUrlMatch[1].trim()
    const candidateUrl = labeledUrlMatch[2]
    if (
      isExternalHttpUrl(candidateUrl)
      || resolveImageAssetUrlCandidate(candidateUrl)
      || resolveVideoAssetUrlCandidate(candidateUrl)
      || resolveAudioAssetUrlCandidate(candidateUrl)
    ) {
      return {
        text: label,
        url: candidateUrl,
      }
    }
  }

  const standaloneMarkdownLinkPrefix = trimmed.match(STANDALONE_MARKDOWN_LINK_PREFIX_PATTERN)
  if (standaloneMarkdownLinkPrefix) {
    const destination = parseBalancedMarkdownDestination(
      trimmed,
      standaloneMarkdownLinkPrefix[0].length - 1
    )
    if (!destination || destination.endIndex !== trimmed.length - 1) return null

    const url = destination.value.trim()
    if (
      !isExternalHttpUrl(url)
      && !resolveImageAssetUrlCandidate(url)
      && !resolveVideoAssetUrlCandidate(url)
      && !resolveAudioAssetUrlCandidate(url)
    ) return null

    return {
      text: standaloneMarkdownLinkPrefix[1],
      url,
    }
  }

  return null
}

export function extractExternalUrls(source: string): string[] {
  if (!source) return []

  const urls = new Set<string>()
  const markdownTokens = collectMarkdownUrlTokens(source)
  const markdownRanges = markdownTokens.map((token) => ({ start: token.start, end: token.end }))

  const htmlHrefPattern = /href\s*=\s*["'](https?:\/\/[^"']+)["']/gi
  const htmlSrcPattern = /src\s*=\s*["'](https?:\/\/[^"']+)["']/gi
  const bareUrlPattern = /https?:\/\/[^\s<>"')\]]+/gi

  for (const token of markdownTokens) {
    urls.add(token.url)
  }

  const collect = (pattern: RegExp): void => {
    let match: RegExpExecArray | null
    while ((match = pattern.exec(source)) !== null) {
      const matchIndex = match.index ?? -1
      const isInsideMarkdownToken = markdownRanges.some(
        (range) => matchIndex >= range.start && matchIndex < range.end
      )
      if (isInsideMarkdownToken) continue

      const url = (match[1] || match[0] || '').trim()
      if (url) urls.add(url)
    }
  }

  collect(htmlHrefPattern)
  collect(htmlSrcPattern)
  collect(bareUrlPattern)

  return Array.from(urls)
}

export function decodeCarouselUrlsAttr(rawValue: unknown): string[] {
  if (!rawValue) return []

  const value = String(rawValue).trim()
  if (!value) return []

  try {
    const decoded = decodeURIComponent(value)
    const parsed = JSON.parse(decoded)
    if (!Array.isArray(parsed)) return []

    return parsed
      .map((url) => String(url || '').trim())
      .filter((url) => isExternalHttpUrl(url) || Boolean(resolveImageAssetUrlCandidate(url)))
  } catch {
    return []
  }
}
