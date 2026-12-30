import {
  classifyUrl,
  extractLocalAssetFromSourceLine,
  isExternalHttpUrl,
  parseStandaloneUrlLine,
  resolveMediaSourceLabelType,
  rewriteMarkdownDestinations,
} from './urlUtils'
import {
  resolveMarkdownFileReference,
  toMarkdownFileReferenceTransportHref,
} from './fileReferences'

const CITATION_RUN_MIN_URLS = 2
const CODE_FENCE_PATTERN = new RegExp('^\\s*(?:`{3,}|~{3,})')

function isLikelySourceLabel(text: string | null | undefined): boolean {
  const normalized = String(text || '').trim().replace(/[:：]$/, '')
  if (!normalized) return false
  return /^(?:url|uri|source|sources|ref|refs|reference|references|pdf|document|doc|file|image\s*url|image\s*source|media\s*url|media\s*source|notice|official|공식|출처|참고|자료|링크)$/i.test(normalized)
}

function parseCitationUrlLine(line: string): string | null {
  const trimmed = line.trim()
  if (!trimmed) return null

  const bulletMatch = trimmed.match(/^(?:[-*+]|\d+\.|\d+\))\s+(.+)$/)
  const body = bulletMatch ? bulletMatch[1].trim() : trimmed
  const prefixedSourceMatch = body.match(/^([^:：]{1,40})[:：]\s+(.+)$/)
  const candidate = prefixedSourceMatch && isLikelySourceLabel(prefixedSourceMatch[1])
    ? prefixedSourceMatch[2].trim()
    : body
  const parsed = parseStandaloneUrlLine(candidate)
  if (!parsed || !isExternalHttpUrl(parsed.url)) return null

  const classified = classifyUrl(parsed.url)
  if (classified.type !== 'link') return null

  if (prefixedSourceMatch && candidate !== body) return parsed.url
  if (!parsed.text) return parsed.url
  if (parsed.text === parsed.url) return parsed.url
  return isLikelySourceLabel(parsed.text) ? parsed.url : null
}

function consumeCitationEntry(lines: string[], startIndex: number): { url: string; endIndex: number; lines: string[] } | null {
  const line = lines[startIndex]
  if (line == null) return null

  const directUrl = parseCitationUrlLine(line)
  if (directUrl) {
    return { url: directUrl, endIndex: startIndex + 1, lines: [line] }
  }

  if (!isLikelySourceLabel(line)) return null

  const runLines = [line]
  let cursor = startIndex + 1
  while (cursor < lines.length && !lines[cursor].trim()) {
    runLines.push(lines[cursor])
    cursor++
  }

  if (cursor >= lines.length) return null
  const nextUrl = parseCitationUrlLine(lines[cursor])
  if (!nextUrl) return null

  runLines.push(lines[cursor])
  return { url: nextUrl, endIndex: cursor + 1, lines: runLines }
}

function toCitationStrip(urls: string[]): string {
  const encodedUrls = encodeURIComponent(JSON.stringify(urls))
  return `<kait-citation-strip data-urls="${encodedUrls}"></kait-citation-strip>`
}

export function preprocessInlineCitationLinks(markdown: string): string {
  if (!markdown || !markdown.includes('[[')) return markdown

  const lines = markdown.split('\n')
  let inCodeFence = false

  return lines.map((line) => {
    if (line.match(CODE_FENCE_PATTERN)) {
      inCodeFence = !inCodeFence
      return line
    }
    if (inCodeFence) return line

    return line.replace(/\[\[(\d+)\]\]\(\s*/g, '[cite:$1](')
  }).join('\n')
}

export function preprocessCitationStripBlocks(markdown: string): string {
  if (!markdown) return markdown

  const lines = markdown.split('\n')
  const output: string[] = []
  let inCodeFence = false
  let i = 0

  while (i < lines.length) {
    const line = lines[i]
    if (line.match(CODE_FENCE_PATTERN)) {
      inCodeFence = !inCodeFence
      output.push(line)
      i++
      continue
    }

    if (inCodeFence) {
      output.push(line)
      i++
      continue
    }

    const firstEntry = consumeCitationEntry(lines, i)
    if (!firstEntry) {
      output.push(line)
      i++
      continue
    }

    const firstClassified = classifyUrl(firstEntry.url)
    if (firstClassified.type === 'image' || firstClassified.type === 'video' || firstClassified.type === 'audio') {
      output.push(...firstEntry.lines)
      i = firstEntry.endIndex
      continue
    }

    const runLines: string[] = [...firstEntry.lines]
    const urls: string[] = [firstEntry.url]
    let j = firstEntry.endIndex

    while (j < lines.length) {
      const nextLine = lines[j]
      if (!nextLine.trim()) {
        runLines.push(nextLine)
        j++
        continue
      }

      const entry = consumeCitationEntry(lines, j)
      if (!entry) break

      runLines.push(...entry.lines)
      urls.push(entry.url)
      j = entry.endIndex
    }

    if (urls.length >= CITATION_RUN_MIN_URLS) {
      output.push(toCitationStrip(urls))
    } else {
      output.push(...runLines)
    }
    i = j
  }

  return output.join('\n')
}

function escapeMarkdownLinkLabel(value: string): string {
  return value.replace(/([\\[\]])/g, '\\$1')
}

function toStandaloneMarkdownLink(line: string, label: string, url: string): string {
  const leadingWhitespace = (line.match(/^\s*/) || [''])[0]
  return `${leadingWhitespace}[${escapeMarkdownLinkLabel(label)}](${url})`
}

function parseStandaloneImageUrl(line: string): string | null {
  const parsed = parseStandaloneUrlLine(line)
  if (!parsed) return null

  const classified = classifyUrl(parsed.url)
  if (classified.type !== 'image') return null
  return parsed.url
}

export function preprocessImageCarouselBlocks(markdown: string): string {
  if (!markdown) return markdown

  const lines = markdown.split('\n')
  const output: string[] = []
  let inCodeFence = false
  let i = 0

  while (i < lines.length) {
    const currentLine = lines[i]
    if (currentLine.match(CODE_FENCE_PATTERN)) {
      inCodeFence = !inCodeFence
      output.push(currentLine)
      i++
      continue
    }

    if (inCodeFence) {
      output.push(currentLine)
      i++
      continue
    }

    const firstImageUrl = parseStandaloneImageUrl(currentLine)
    if (!firstImageUrl) {
      output.push(lines[i])
      i++
      continue
    }

    const runLines: string[] = [lines[i]]
    const urls: string[] = [firstImageUrl]
    let j = i + 1

    while (j < lines.length) {
      const line = lines[j]
      if (!line.trim()) {
        runLines.push(line)
        j++
        continue
      }

      const imageUrl = parseStandaloneImageUrl(line)
      if (!imageUrl) break

      runLines.push(line)
      urls.push(imageUrl)
      j++
    }

    if (urls.length >= 2) {
      const encodedUrls = encodeURIComponent(JSON.stringify(urls))
      output.push(`<kait-image-carousel data-urls="${encodedUrls}"></kait-image-carousel>`)
    } else {
      output.push(...runLines)
    }

    i = j
  }

  return output.join('\n')
}

function normalizeMarkdownLocalFileDestinations(line: string): string {
  return rewriteMarkdownDestinations(line, (destination) => {
    const fileReference = resolveMarkdownFileReference(destination, {
      syntax: 'markdown-destination',
    })
    return fileReference
      ? toMarkdownFileReferenceTransportHref(fileReference)
      : null
  })
}

const MESSAGE_BREAK_ANY_LINE_PATTERN = /^ {0,3}<\/?kait-message\s*\/?>[ \t]*\r?$/

/**
 * Remove utterance-boundary marker lines from markdown that will not interpret them.
 *
 * The semantic-section parser turns a marker into a real boundary and drops the line. Every other
 * path — a nested section past the depth limit, `disableSemanticSections`, the plain-text fallback
 * after a render error — would otherwise show `<kait-message />` as literal text. A boundary must
 * never be visible as text, so this runs on those paths as the last line of defence.
 *
 * Code fences are skipped: a marker inside a code sample is content the response meant to show.
 */
export function stripMessageBreakLines(markdown: string): string {
  if (!markdown || (!markdown.includes('<kait-message') && !markdown.includes('</kait-message'))) return markdown

  const lines = markdown.split('\n')
  const output: string[] = []
  let inCodeFence = false

  for (const line of lines) {
    if (line.match(CODE_FENCE_PATTERN)) {
      inCodeFence = !inCodeFence
      output.push(line)
      continue
    }

    if (!inCodeFence && MESSAGE_BREAK_ANY_LINE_PATTERN.test(line)) continue
    output.push(line)
  }

  return output.join('\n')
}

export function preprocessLocalAssetReferences(markdown: string): string {
  if (!markdown) return markdown

  const lines = markdown.split('\n')
  const output: string[] = []
  let inCodeFence = false

  for (const line of lines) {
    if (line.match(CODE_FENCE_PATTERN)) {
      inCodeFence = !inCodeFence
      output.push(line)
      continue
    }

    if (inCodeFence) {
      output.push(line)
      continue
    }

    const normalizedLine = normalizeMarkdownLocalFileDestinations(line)
    const localAsset = extractLocalAssetFromSourceLine(normalizedLine)
    if (localAsset?.fromSourceLabel) {
      const leadingWhitespace = (normalizedLine.match(/^\s*/) || [''])[0]
      if (localAsset.type === 'video') {
        output.push(`${leadingWhitespace}[video](${localAsset.url})`)
        continue
      }
      if (localAsset.type === 'audio') {
        output.push(`${leadingWhitespace}[audio](${localAsset.url})`)
        continue
      }
      output.push(`${leadingWhitespace}![image](${localAsset.url})`)
      continue
    }

    const standaloneUrl = parseStandaloneUrlLine(normalizedLine)
    if (standaloneUrl?.text) {
      const classified = classifyUrl(standaloneUrl.url)
      if (classified.type === 'image') {
        output.push(toStandaloneMarkdownLink(normalizedLine, standaloneUrl.text, standaloneUrl.url))
        continue
      }
      if (
        classified.type === 'video'
        || classified.type === 'audio'
        || classified.type === 'pdf'
        || classified.type === 'document'
      ) {
        output.push(toStandaloneMarkdownLink(normalizedLine, standaloneUrl.text, standaloneUrl.url))
        continue
      }
    }

    output.push(normalizedLine)
  }

  return output.join('\n')
}
