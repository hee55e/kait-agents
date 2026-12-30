import type { MouseEvent, ReactNode } from 'react'
import {
  decodeHtmlEntities,
  parseHtmlAttributes,
  sanitizeDimension,
  sanitizeHref,
  sanitizeSrc,
  sanitizeTarget,
} from './html/sanitize'
import { routeExternalLinkToBrowserViewport } from '../../browser/viewportBridge'
import { MARKDOWN_CLASS_HOOKS } from '../markdownClassHooks'
import { CitationStrip } from './MediaEmbedRenderer'
import { MarkdownTableBlock } from './TableRenderer'
import { decodeCarouselUrlsAttr } from '../urlUtils'

interface ParsedInlineHtml {
  node: ReactNode
  consumedLength: number
}

const BR_TAG_PATTERN = /^<br\s*\/?>/i
const DETAILS_TAG_PATTERN = /^<details\b([^>]*)>([\s\S]*?)<\/details>/i
const SUMMARY_TAG_PATTERN = /^\s*<summary\b[^>]*>([\s\S]*?)<\/summary>/i
const INLINE_WRAPPER_TAG_PATTERN = /^<(b|strong|i|em|u|code|kbd)\b[^>]*>([\s\S]*?)<\/\1>/i
const A_TAG_PATTERN = /^<a\b([^>]*)>([\s\S]*?)<\/a>/i
const IMG_TAG_PATTERN = /^<img\b([^>]*?)\/?>/i
const TABLE_TAG_PATTERN = /^<table\b[^>]*>[\s\S]*?<\/table>/i
const TABLE_ROW_PATTERN = /<tr\b[^>]*>([\s\S]*?)<\/tr>/gi
const TABLE_CELL_PATTERN = /<(th|td)\b([^>]*)>([\s\S]*?)<\/\1>/gi
const PRE_CODE_BLOCK_PATTERN = /^<pre\b[^>]*>\s*<code\b([^>]*)>([\s\S]*?)<\/code>\s*<\/pre>/i
const CITATION_STRIP_TAG_PATTERN = /^<kait-citation-strip\b([^>]*)>\s*<\/kait-citation-strip>/i

type ParseInline = (text: string) => ReactNode[]

interface ParseInlineHtmlOptions {
  parseInline: ParseInline
  onExternalUrl?: (url: string) => void
}

interface ParsedHtmlCell {
  tagName: 'th' | 'td'
  content: string
  align: 'left' | 'center' | 'right' | null
}

const isExternalHttpUrl = (url: string): boolean => /^https?:\/\//i.test(url)

const normalizeAlign = (value: string | undefined): 'left' | 'center' | 'right' | null => {
  if (!value) return null
  const normalized = value.trim().toLowerCase()
  if (normalized === 'left' || normalized === 'center' || normalized === 'right') {
    return normalized
  }
  return null
}

const parseDetails = (
  raw: string,
  parseInline: ParseInline
): ParsedInlineHtml | null => {
  const detailsMatch = raw.match(DETAILS_TAG_PATTERN)
  if (!detailsMatch) return null

  const attributes = parseHtmlAttributes(detailsMatch[1] || '')
  const isOpen = attributes.open === 'true'
  const inner = detailsMatch[2] || ''
  const summaryMatch = inner.match(SUMMARY_TAG_PATTERN)
  const summaryText = summaryMatch ? decodeHtmlEntities(summaryMatch[1]) : 'Details'
  const bodyText = summaryMatch ? inner.slice(summaryMatch[0].length).trim() : inner.trim()

  return {
    consumedLength: detailsMatch[0].length,
    node: (
      <details open={isOpen} className="my-2 rounded-lg border border-ide-border/70 p-2">
        <summary className="cursor-pointer select-none font-medium text-ide-text">
          {parseInline(summaryText)}
        </summary>
        {bodyText ? (
          <div className="mt-2 text-sm leading-relaxed text-ide-text">
            {parseInline(decodeHtmlEntities(bodyText))}
          </div>
        ) : null}
      </details>
    ),
  }
}

const parseInlineWrapper = (
  raw: string,
  parseInline: ParseInline
): ParsedInlineHtml | null => {
  const wrapperMatch = raw.match(INLINE_WRAPPER_TAG_PATTERN)
  if (!wrapperMatch) return null

  const tag = wrapperMatch[1].toLowerCase()
  const innerRaw = wrapperMatch[2] || ''
  const innerDecoded = decodeHtmlEntities(innerRaw)

  let node: ReactNode
  if (tag === 'b' || tag === 'strong') {
    node = <strong className="font-semibold">{parseInline(innerDecoded)}</strong>
  } else if (tag === 'i' || tag === 'em') {
    node = <em className="italic">{parseInline(innerDecoded)}</em>
  } else if (tag === 'u') {
    node = (
      <u className="underline underline-offset-2">
        {parseInline(innerDecoded)}
      </u>
    )
  } else if (tag === 'code') {
    node = (
      <code className={`${MARKDOWN_CLASS_HOOKS.inlineCode} font-mono text-[0.92em] tracking-[-0.01em]`}>
        {innerDecoded}
      </code>
    )
  } else {
    node = (
      <kbd className="mx-0.5 rounded border border-ide-border bg-ide-panel px-1.5 py-0.5 text-[0.8em] font-mono text-ide-text">
        {innerDecoded}
      </kbd>
    )
  }

  return {
    consumedLength: wrapperMatch[0].length,
    node,
  }
}

const parseAnchorTag = (
  raw: string,
  {
    parseInline,
    onExternalUrl,
  }: ParseInlineHtmlOptions
): ParsedInlineHtml | null => {
  const anchorMatch = raw.match(A_TAG_PATTERN)
  if (!anchorMatch) return null

  const attributes = parseHtmlAttributes(anchorMatch[1] || '')
  const href = sanitizeHref(attributes.href)
  const title = attributes.title ? decodeHtmlEntities(attributes.title) : undefined
  const innerText = decodeHtmlEntities(anchorMatch[2] || '')

  if (!href) {
    return {
      consumedLength: anchorMatch[0].length,
      node: <>{parseInline(innerText)}</>,
    }
  }

  const isExternal = isExternalHttpUrl(href)
  const target = sanitizeTarget(attributes.target) ?? (isExternal ? '_blank' : undefined)
  const rel = target === '_blank' ? 'noopener noreferrer nofollow' : undefined
  const handleClick = isExternal
    ? (event: MouseEvent<HTMLAnchorElement>) => {
      routeExternalLinkToBrowserViewport(href, event)
    }
    : undefined

  if (isExternal && onExternalUrl) {
    onExternalUrl(href)
  }

  return {
    consumedLength: anchorMatch[0].length,
    node: (
      <a
        href={href}
        title={title}
        target={target}
        rel={rel}
        onClick={handleClick}
        className="text-ide-accent hover:underline inline-flex items-center gap-1"
      >
        {innerText ? parseInline(innerText) : href}
      </a>
    ),
  }
}

const parseImageTag = (
  raw: string,
  { onExternalUrl }: ParseInlineHtmlOptions
): ParsedInlineHtml | null => {
  const imageMatch = raw.match(IMG_TAG_PATTERN)
  if (!imageMatch) return null

  const attributes = parseHtmlAttributes(imageMatch[1] || '')
  const src = sanitizeSrc(attributes.src)
  if (!src) return null

  if (isExternalHttpUrl(src) && onExternalUrl) {
    onExternalUrl(src)
  }

  const alt = decodeHtmlEntities(attributes.alt || '')
  const title = attributes.title ? decodeHtmlEntities(attributes.title) : undefined
  const width = sanitizeDimension(attributes.width)
  const height = sanitizeDimension(attributes.height)

  return {
    consumedLength: imageMatch[0].length,
    node: (
      <img
        src={src}
        alt={alt}
        title={title}
        width={width}
        height={height}
        className="max-w-full h-auto rounded-lg my-2"
        loading="lazy"
      />
    ),
  }
}

const parseTableCells = (rowRaw: string): ParsedHtmlCell[] => {
  const cells: ParsedHtmlCell[] = []

  TABLE_CELL_PATTERN.lastIndex = 0
  let cellMatch: RegExpExecArray | null
  while ((cellMatch = TABLE_CELL_PATTERN.exec(rowRaw)) !== null) {
    const tagName = cellMatch[1].toLowerCase() as 'th' | 'td'
    const attributes = parseHtmlAttributes(cellMatch[2] || '')
    const align = normalizeAlign(attributes.align)

    cells.push({
      tagName,
      content: cellMatch[3] || '',
      align,
    })
  }

  return cells
}

const renderTableBlock = (
  raw: string,
  parseInline: ParseInline
): ReactNode | null => {
  const tableMatch = raw.match(TABLE_TAG_PATTERN)
  if (!tableMatch) return null

  const rows: ParsedHtmlCell[][] = []
  const tableRaw = tableMatch[0]

  TABLE_ROW_PATTERN.lastIndex = 0
  let rowMatch: RegExpExecArray | null
  while ((rowMatch = TABLE_ROW_PATTERN.exec(tableRaw)) !== null) {
    const rowCells = parseTableCells(rowMatch[1] || '')
    if (rowCells.length > 0) {
      rows.push(rowCells)
    }
  }

  if (rows.length === 0) return null

  const firstRow = rows[0]
  const hasHeader = firstRow.some(cell => cell.tagName === 'th')
  const headerCells = hasHeader ? firstRow : null
  const bodyRows = hasHeader ? rows.slice(1) : rows
  const alignments = (headerCells || bodyRows[0] || []).map((cell) => cell.align || 'left')

  return (
    <MarkdownTableBlock
      headers={(headerCells || []).map((cell) => parseInline(decodeHtmlEntities(cell.content.trim())))}
      alignments={alignments}
      rows={bodyRows.map((row) => row.map((cell) => parseInline(decodeHtmlEntities(cell.content.trim()))))}
    />
  )
}

const renderCitationStrip = (raw: string): ReactNode | null => {
  const citationMatch = raw.match(CITATION_STRIP_TAG_PATTERN)
  if (!citationMatch) return null

  const attributes = parseHtmlAttributes(citationMatch[1] || '')
  const urls = decodeCarouselUrlsAttr(attributes['data-urls'] ?? attributes.dataUrls)
  if (!urls.length) return null
  return <CitationStrip urls={urls} />
}

const renderPreCodeBlock = (raw: string): ReactNode | null => {
  const preCodeMatch = raw.match(PRE_CODE_BLOCK_PATTERN)
  if (!preCodeMatch) return null

  const codeAttributes = parseHtmlAttributes(preCodeMatch[1] || '')
  const className = codeAttributes.class || 'language-text'
  const codeContent = decodeHtmlEntities((preCodeMatch[2] || '').replace(/^\n+|\n+$/g, ''))

  return (
    <div className="my-3 rounded-lg overflow-hidden border border-ide-border bg-ide-bg">
      <div className="px-3 py-1.5 bg-ide-panel border-b border-ide-border text-xs text-ide-muted font-mono">
        {className}
      </div>
      <pre className="overflow-x-auto p-4 text-sm leading-relaxed text-ide-text font-mono">
        <code>{codeContent}</code>
      </pre>
    </div>
  )
}

/**
 * parseInline 대상 문자열에서 지원하는 HTML Tags를 파싱한다.
 * rehype-sanitize 스키마와 유사한 화이트리스트 기반으로 안전한 Tags만 허용한다.
 */
export function parseInlineHtml(
  raw: string,
  options: ParseInlineHtmlOptions
): ParsedInlineHtml | null {
  if (!raw) return null

  const brMatch = raw.match(BR_TAG_PATTERN)
  if (brMatch) {
    return {
      consumedLength: brMatch[0].length,
      node: <br />,
    }
  }

  const details = parseDetails(raw, options.parseInline)
  if (details) return details

  const anchor = parseAnchorTag(raw, options)
  if (anchor) return anchor

  const image = parseImageTag(raw, options)
  if (image) return image

  const wrapper = parseInlineWrapper(raw, options.parseInline)
  if (wrapper) return wrapper

  return null
}

/**
 * block-level HTML Tags(details/table/pre>code)를 렌더링용 ReactNode로 변환
 */
export function renderHtmlBlock(
  raw: string,
  { parseInline, onExternalUrl }: ParseInlineHtmlOptions
): ReactNode | null {
  const details = parseDetails(raw, parseInline)
  if (details && details.consumedLength === raw.length) {
    return details.node
  }

  const tableNode = renderTableBlock(raw, parseInline)
  if (tableNode) return tableNode

  const citationStrip = renderCitationStrip(raw)
  if (citationStrip) return citationStrip

  const preCodeNode = renderPreCodeBlock(raw)
  if (preCodeNode) return preCodeNode

  const anchor = parseAnchorTag(raw, { parseInline, onExternalUrl })
  if (anchor && anchor.consumedLength === raw.length) {
    return anchor.node
  }

  const image = parseImageTag(raw, { parseInline, onExternalUrl })
  if (image && image.consumedLength === raw.length) {
    return image.node
  }

  const wrapper = parseInlineWrapper(raw, parseInline)
  if (wrapper && wrapper.consumedLength === raw.length) {
    return wrapper.node
  }

  return null
}
