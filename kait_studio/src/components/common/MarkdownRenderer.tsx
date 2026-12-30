import { ResponseLoginMediaContext } from '../chat/contracts/responseLoginMedia'
import clsx from 'clsx'
import React, { memo, useEffect, useMemo, useState, type ErrorInfo, type ReactNode, type SyntheticEvent } from 'react'
import LinkPreview from '../common/LinkPreview'
import {
  extractCodeBlockProps,
  flattenReactNodeText,
  handleMarkdownFragmentClick,
  keepImageReferencePunctuationTogether,
  rehypeMarkdownHeadingIds,
  shouldRenderMarkdownLinkAsEmbeddedMedia,
  toMarkdownCodeText,
  transformMarkdownUrl,
} from './markdown/renderUtils'
import CodeBlockRenderer, {
  normalizeMarkdownCodeLanguage,
} from './markdown/renderers/CodeBlockRenderer'
import DefinitionListRenderer, { type DefinitionListEntry } from './markdown/renderers/DefinitionListRenderer'
import { FileReferenceLink } from './markdown/renderers/FileReferenceLink'
import { FootnoteReference, FootnotesSection, type FootnoteSectionItem } from './markdown/renderers/FootnoteRenderer'
import MermaidRenderer from './markdown/renderers/MermaidRenderer'
import {
  AudioCard,
  CitationStrip,
  DocumentCard,
  ImageCard,
  ImageUrlCarousel,
  MediaSourceLinkCard,
  SourcesCarousel,
  VideoCard,
  YouTubeEmbed,
} from './markdown/renderers/MediaEmbedRenderer'
import { parseInlineHtml, renderHtmlBlock } from './markdown/renderers/HtmlRenderer'
import { getMarkdownTableAlignClass, MARKDOWN_TABLE_BODY_CLASS, MARKDOWN_TABLE_CELL_CLASS, MARKDOWN_TABLE_CLASS, MARKDOWN_TABLE_HEAD_CLASS, MARKDOWN_TABLE_HEADER_CLASS, MARKDOWN_TABLE_ROW_CLASS, MarkdownTableBlock, MarkdownTableFrame } from './markdown/renderers/TableRenderer'
import { buildRehypeSanitizeSchema } from './markdown/renderers/html/schema'
import {
  getMarkdownHeadingClassName,
  MARKDOWN_CLASS_HOOKS,
} from './markdown/markdownClassHooks'
import {
  ensureMarkdownCustomProfileStyle,
  getMarkdownCustomProfileScopeClass,
} from './markdown/markdownCustomProfiles'
import { nextMarkdownHeadingId, parseInternalMarkdownHref } from './markdown/markdownLinkSyntax'
import { resolveMarkdownFileReference } from './markdown/fileReferences'
import {
  MAX_SEMANTIC_SECTION_DEPTH,
  parseSemanticMarkdownSections,
  type SemanticMarkdownSegment,
} from './markdown/semanticSections'
import { RICH_MEDIA_LANGUAGE } from './markdown/richMedia'
import { SemanticMarkdownSectionShell } from './markdown/renderers/SemanticSectionRenderer'
import { BlockMathRenderer, InlineMathRenderer } from './markdown/renderers/MathRenderer'
import {
  ALERT_MARKER_PATTERN,
  DEFINITION_LINE_PATTERN,
  FOOTNOTE_DEFINITION_PATTERN,
  HTML_BLOCK_START_PATTERN,
  parseListLine,
  parseQuoteLine,
  type ParsedQuoteLine,
} from './markdown/parser/lineParsers'
import {
  BARE_URL_AT_START_PATTERN,
  INLINE_BOLD_AT_START_PATTERN,
  INLINE_CODE_AT_START_PATTERN,
  INLINE_DOLLAR_MATH_AT_START_PATTERN,
  INLINE_ITALIC_AT_START_PATTERN,
  INLINE_PAREN_MATH_AT_START_PATTERN,
  INLINE_STRIKE_AT_START_PATTERN,
} from './markdown/parser/inlineStructures'
import {
  preprocessCitationStripBlocks,
  preprocessImageCarouselBlocks,
  preprocessInlineCitationLinks,
  preprocessLocalAssetReferences,
  stripMessageBreakLines,
} from './markdown/preprocess'
import {
  parseDelimitedMathBlock,
  parseDisplayMathBlock,
  parseMarkdownTable,
  parseMarkdownTableAlignments,
  parseMarkdownTableRow,
} from './markdown/parser/blockStructures'
import type {
  ParsedDefinitionListEntryRaw,
  ParsedListBlock,
  ParsedListItem,
  ParseResult,
  TableParseResult,
} from './markdown/runtimeTypes'
import {
  classifyUrl,
  extractExternalUrls,
  decodeCarouselUrlsAttr,
  isExternalHttpUrl,
  parseMarkdownImageAtStart,
  parseMarkdownLinkAtStart,
  parseStandaloneUrlLine,
} from './markdown/urlUtils'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { useMarkdownCustomProfileStore } from '../../stores/markdownCustomProfileStore'

interface InlineCodeProps {
  children: ReactNode
}

type UCFPart =
  | string
  | null
  | undefined
  | {
      type?: string
      text?: string
      image_url?: { url?: string }
      audio_url?: string
      video_url?: string
      url?: string
      src?: string
      mime_type?: string
      mime?: string
      data?: string
      base64?: string
      content_base64?: string
      content?: UCFContent
    }
  | Record<string, unknown>

type UCFContent = string | UCFPart[] | { text?: string; content?: UCFContent }

interface MarkdownRendererProps {
  content: UCFContent
  className?: string
  disableCustomProfile?: boolean
  showLinkCards?: boolean
  deferCodeHighlighting?: boolean
  manualCodeHighlighting?: boolean
  /**
   * Renderer-owned semantic markdown sections such as <design_plan>...</design_plan>.
   * This is intentionally not arbitrary HTML; only standalone balanced tags are parsed.
   */
  disableSemanticSections?: boolean
  /** Internal recursion guard for nested semantic sections. */
  semanticSectionDepth?: number
  /**
   * True while the response is still arriving. Only affects one thing: an unfinished boundary
   * marker at the very end of the text is held back instead of being drawn as literal text.
   * A completed response has no unfinished marker, so this is inert once streaming stops.
   */
  streaming?: boolean
}

interface RemarkRuntime {
  ReactMarkdown: React.ComponentType<any>
  remarkPlugins: any[]
  rehypePlugins: any[]
  allowRawHtml: boolean
}

let cachedRemarkRuntime: RemarkRuntime | null | undefined
let remarkRuntimePromise: Promise<RemarkRuntime | null> | null = null
let remarkRuntimeWarmupScheduled = false
let pendingRemarkRuntimeSubscriberCount = 0

const MAX_LEGACY_MARKDOWN_PARSE_CACHE_ENTRIES = 100
const MAX_LEGACY_MARKDOWN_PARSE_CACHE_TEXT_LENGTH = 50000

const OPTIONAL_REMARK_MODULES = {
  reactMarkdown: 'react-markdown',
  remarkGfm: 'remark-gfm',
  remarkMath: 'remark-math',
  remarkDeflist: 'remark-deflist',
  remarkAlert: 'remark-github-blockquote-alert',
  rehypeRaw: 'rehype-raw',
  rehypeSanitize: 'rehype-sanitize',
  rehypeKatex: 'rehype-katex',
} as const

async function importOptionalModule(specifier: string): Promise<Record<string, any> | null> {
  try {
    const moduleName = specifier
    const loaded = await import(/* @vite-ignore */ moduleName)
    return loaded as Record<string, any>
  } catch {
    return null
  }
}

function pickPlugin(mod: Record<string, any> | null, preferredKeys: string[] = []): any | null {
  if (!mod) return null

  for (const key of preferredKeys) {
    if (typeof mod[key] === 'function') return mod[key]
  }

  if (typeof mod.default === 'function') return mod.default

  const fallback = Object.values(mod).find((value) => typeof value === 'function')
  return fallback || null
}

async function loadRemarkRuntime(): Promise<RemarkRuntime | null> {
  if (cachedRemarkRuntime !== undefined) return cachedRemarkRuntime
  if (remarkRuntimePromise) return remarkRuntimePromise

  remarkRuntimePromise = (async () => {
    const [
      reactMarkdownMod,
      remarkGfmMod,
      remarkMathMod,
      remarkDeflistMod,
      remarkAlertMod,
      rehypeRawMod,
      rehypeSanitizeMod,
      rehypeKatexMod,
    ] = await Promise.all([
      importOptionalModule(OPTIONAL_REMARK_MODULES.reactMarkdown),
      importOptionalModule(OPTIONAL_REMARK_MODULES.remarkGfm),
      importOptionalModule(OPTIONAL_REMARK_MODULES.remarkMath),
      importOptionalModule(OPTIONAL_REMARK_MODULES.remarkDeflist),
      importOptionalModule(OPTIONAL_REMARK_MODULES.remarkAlert),
      importOptionalModule(OPTIONAL_REMARK_MODULES.rehypeRaw),
      importOptionalModule(OPTIONAL_REMARK_MODULES.rehypeSanitize),
      importOptionalModule(OPTIONAL_REMARK_MODULES.rehypeKatex),
    ])

    const ReactMarkdown = (reactMarkdownMod?.default || reactMarkdownMod?.ReactMarkdown) as React.ComponentType<any> | undefined
    const remarkGfm = pickPlugin(remarkGfmMod)
    if (!ReactMarkdown || !remarkGfm) {
      cachedRemarkRuntime = null
      return null
    }

    const remarkPlugins = [
      remarkGfm,
      pickPlugin(remarkMathMod),
      pickPlugin(remarkDeflistMod),
      pickPlugin(remarkAlertMod, ['remarkAlert']),
    ].filter(Boolean)

    const rehypeRaw = pickPlugin(rehypeRawMod)
    const rehypeSanitize = pickPlugin(rehypeSanitizeMod)
    const rehypeKatex = pickPlugin(rehypeKatexMod)

    const sanitizeSchema = buildRehypeSanitizeSchema(rehypeSanitizeMod?.defaultSchema)
    const rehypePlugins: any[] = []
    let allowRawHtml = false

    if (rehypeRaw && rehypeSanitize) {
      rehypePlugins.push(rehypeRaw)
      rehypePlugins.push([rehypeSanitize, sanitizeSchema])
      allowRawHtml = true
    }

    if (rehypeKatex) {
      rehypePlugins.push(rehypeKatex)
    }
    rehypePlugins.push(rehypeMarkdownHeadingIds)

    cachedRemarkRuntime = {
      ReactMarkdown,
      remarkPlugins,
      rehypePlugins,
      allowRawHtml,
    }

    return cachedRemarkRuntime
  })()

  return remarkRuntimePromise
}

function scheduleRemarkRuntimeWarmup(): void {
  if (remarkRuntimeWarmupScheduled || typeof window === 'undefined') return

  remarkRuntimeWarmupScheduled = true
  const runWarmup = () => {
    if (pendingRemarkRuntimeSubscriberCount > 0) return
    void loadRemarkRuntime()
  }

  if (typeof window.requestIdleCallback === 'function') {
    window.requestIdleCallback(runWarmup, { timeout: 2000 })
    return
  }

  window.setTimeout(runWarmup, 1200)
}

scheduleRemarkRuntimeWarmup()

// ============================================================
// 인라인 렌더링 컴포넌트들
// ============================================================

// 콘텐츠를 문자열로 정규화
const toMarkdownString = (value: UCFContent): string => {
  if (value == null) return ''
  if (typeof value === 'string') return value

  if (Array.isArray(value)) {
    return value
      .map((part) => {
        if (part == null) return ''
        if (typeof part === 'string') return part
        if (typeof part !== 'object') return String(part)

        const partObj = part as Record<string, unknown>
        const type = typeof partObj.type === 'string' ? partObj.type.toLowerCase() : ''
        const mimeType =
          (typeof partObj.mime_type === 'string' && partObj.mime_type) ||
          (typeof partObj.mime === 'string' && partObj.mime) ||
          ''

        if (type === 'text' || (!type && typeof partObj.text === 'string')) {
          return (partObj.text as string) || ''
        }

        if (type === 'image_url' || type === 'image') {
          const imageUrlObj = partObj.image_url as { url?: string } | undefined
          const url = imageUrlObj?.url || (partObj.url as string) || (partObj.src as string) || ''
          return url ? `![image](${url})` : ''
        }

        if (type === 'video' || type === 'video_url') {
          const url =
            (partObj.video_url as string) ||
            (partObj.url as string) ||
            (partObj.src as string) ||
            ''
          return url ? `[Video Source](${url})` : ''
        }

        if (type === 'audio' || type === 'audio_url') {
          const url =
            (partObj.audio_url as string) ||
            (partObj.url as string) ||
            (partObj.src as string) ||
            ''
          return url ? `[Audio Source](${url})` : ''
        }

        if (type === 'inline_data' || type === 'file') {
          const rawData =
            (partObj.data as string) ||
            (partObj.content_base64 as string) ||
            (partObj.base64 as string) ||
            ''
          if (rawData && mimeType) {
            const normalizedData = rawData.startsWith('data:')
              ? rawData
              : `data:${mimeType};base64,${rawData.replace(/\s+/g, '')}`
            if (mimeType.toLowerCase().startsWith('image/')) {
              return `![image](${normalizedData})`
            }
            if (mimeType.toLowerCase().startsWith('video/')) {
              return `[Video Source](${normalizedData})`
            }
            if (mimeType.toLowerCase().startsWith('audio/')) {
              return `[Audio Source](${normalizedData})`
            }
            return '[binary omitted]'
          }
        }

        try {
          return JSON.stringify(part, null, 2)
        } catch {
          return String(part)
        }
      })
      .filter(Boolean)
      .join('\n\n')
  }

  if (typeof value === 'object') {
    const valueObj = value as Record<string, unknown>
    if (typeof valueObj.text === 'string') return valueObj.text
    if (Array.isArray(valueObj.content)) return toMarkdownString(valueObj.content as UCFPart[])
    try {
      return JSON.stringify(value, null, 2)
    } catch {
      return String(value)
    }
  }

  return String(value)
}

function buildMarkdownRenderFallbackText(content: UCFContent): string {
  try {
    const normalized = toMarkdownString(content)
    if (!normalized.trim()) return 'Unable to render rich markdown.'
    // Preserve provider-owned leading/trailing whitespace. The cold/runtime-error
    // fallback must not turn indented code or final newlines into a different
    // Markdown document before the rich parser becomes available.
    return normalized
  } catch {
    return 'Unable to render rich markdown.'
  }
}

interface MarkdownRenderErrorBoundaryProps {
  children: ReactNode
  className?: string
  fallbackText: string
  resetKey: string
}

interface MarkdownRenderErrorBoundaryState {
  hasError: boolean
}

class MarkdownRenderErrorBoundary extends React.Component<
  MarkdownRenderErrorBoundaryProps,
  MarkdownRenderErrorBoundaryState
> {
  state: MarkdownRenderErrorBoundaryState = { hasError: false }

  static getDerivedStateFromError(): MarkdownRenderErrorBoundaryState {
    return { hasError: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    console.error('[MarkdownRenderer] Rich render failed, falling back to plain text.', {
      error,
      componentStack: info.componentStack,
    })
  }

  componentDidUpdate(prevProps: MarkdownRenderErrorBoundaryProps): void {
    if (!this.state.hasError) return
    if (prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false })
    }
  }

  render(): ReactNode {
    if (this.state.hasError) {
      return (
        <LegacyMarkdownRenderer
          content={this.props.fallbackText}
          className={this.props.className}
          showLinkCards={false}
        />
      )
    }
    return this.props.children
  }
}

function isInlineCitationLabel(value: string): boolean {
  const normalized = value.trim()
  return /^\[\[\d+\]\]$/.test(normalized) || /^cite:\d+$/.test(normalized)
}

function getLinkClassName(href: string, className?: string): string {
  const internal = parseInternalMarkdownHref(href)
  return clsx(
    MARKDOWN_CLASS_HOOKS.link,
    internal?.type === 'tag' && MARKDOWN_CLASS_HOOKS.hashtag,
    'hover:underline inline-flex items-center gap-1',
    className
  )
}

// 인라인 코드
function InlineCode({ children }: InlineCodeProps) {
  const codeText = toMarkdownCodeText(children)
  const fileReference = resolveMarkdownFileReference(codeText)
  if (fileReference) {
    return <FileReferenceLink reference={fileReference} />
  }

  return (
    <code className={clsx(MARKDOWN_CLASS_HOOKS.inlineCode, 'font-mono text-[0.92em] tracking-[-0.01em]')}>
      {children}
    </code>
  )
}

// 마크다운 파서 클래스
class MarkdownParser {
  // 파싱 중 수집된 외부 URL들 (중복 방지용 Set)
  private collectedUrls: Set<string>
  private footnoteDefinitions: Map<string, string>
  private footnoteReferenceOrder: string[]
  private footnoteReferenceIndex: Map<string, number>
  private parseCache: Map<string, ParseResult>

  constructor() {
    this.collectedUrls = new Set()
    this.footnoteDefinitions = new Map()
    this.footnoteReferenceOrder = []
    this.footnoteReferenceIndex = new Map()
    this.parseCache = new Map()
  }

  /**
   * 파싱 세션 Reset - 매 parse 호출 전 URL 수집 리셋
   */
  resetSession(): void {
    this.collectedUrls.clear()
    this.footnoteDefinitions.clear()
    this.footnoteReferenceOrder = []
    this.footnoteReferenceIndex.clear()
  }

  /**
   * 외부 URL 수집 (중복 방지)
   */
  collectUrl(url: string): void {
    if (url && /^https?:\/\//i.test(url)) {
      this.collectedUrls.add(url)
    }
  }

  /**
   * 수집된 URL 목록 반환
   */
  getCollectedUrls(): string[] {
    return Array.from(this.collectedUrls)
  }

  buildParseCacheKey(text: string, deferCodeHighlighting: boolean, manualCodeHighlighting: boolean): string | null {
    if (!text || text.length > MAX_LEGACY_MARKDOWN_PARSE_CACHE_TEXT_LENGTH) return null
    return `${deferCodeHighlighting ? '1' : '0'}:${manualCodeHighlighting ? '1' : '0'}:${text}`
  }

  getCachedParseResult(text: string, deferCodeHighlighting: boolean, manualCodeHighlighting: boolean): ParseResult | null {
    const cacheKey = this.buildParseCacheKey(text, deferCodeHighlighting, manualCodeHighlighting)
    if (!cacheKey) return null

    const cached = this.parseCache.get(cacheKey)
    if (!cached) return null

    this.parseCache.delete(cacheKey)
    this.parseCache.set(cacheKey, cached)
    return cached
  }

  setCachedParseResult(text: string, deferCodeHighlighting: boolean, manualCodeHighlighting: boolean, result: ParseResult): void {
    const cacheKey = this.buildParseCacheKey(text, deferCodeHighlighting, manualCodeHighlighting)
    if (!cacheKey) return

    this.parseCache.set(cacheKey, result)
    while (this.parseCache.size > MAX_LEGACY_MARKDOWN_PARSE_CACHE_ENTRIES) {
      const oldestKey = this.parseCache.keys().next().value
      if (!oldestKey) break
      this.parseCache.delete(oldestKey)
    }
  }

  extractFootnoteDefinitions(lines: string[]): string[] {
    const remainingLines: string[] = []
    let i = 0
    let inCodeFence = false

    while (i < lines.length) {
      const line = lines[i]

      if (line.match(/^\s*```/)) {
        inCodeFence = !inCodeFence
        remainingLines.push(line)
        i++
        continue
      }

      if (inCodeFence) {
        remainingLines.push(line)
        i++
        continue
      }

      const definitionMatch = line.match(FOOTNOTE_DEFINITION_PATTERN)
      if (!definitionMatch) {
        remainingLines.push(line)
        i++
        continue
      }

      const id = definitionMatch[1].trim()
      const contentParts: string[] = [definitionMatch[2] || '']
      i++

      while (i < lines.length) {
        const continuationMatch = lines[i].match(/^(?: {2,}|\t)(.*)$/)
        if (!continuationMatch) break
        contentParts.push(continuationMatch[1] || '')
        i++
      }

      if (id) {
        this.footnoteDefinitions.set(id, contentParts.join('\n').trim())
      }
    }

    return remainingLines
  }

  registerFootnoteReference(rawId: string): number {
    const id = rawId.trim()
    if (!id) return 0

    const existing = this.footnoteReferenceIndex.get(id)
    if (existing) return existing

    const nextIndex = this.footnoteReferenceOrder.length + 1
    this.footnoteReferenceOrder.push(id)
    this.footnoteReferenceIndex.set(id, nextIndex)
    return nextIndex
  }

  buildFootnotesSection(): ReactNode | null {
    if (this.footnoteReferenceOrder.length === 0) return null

    const items: FootnoteSectionItem[] = this.footnoteReferenceOrder.map((id, idx) => {
      const definition = this.footnoteDefinitions.get(id)
      const fallback = `(missing footnote definition: ${id})`
      return {
        id,
        index: idx + 1,
        content: this.parseInline(definition && definition.trim() ? definition : fallback, {
          disableFootnoteRefs: true,
        }),
      }
    })

    return <FootnotesSection key={`footnotes-${items.length}`} items={items} />
  }

  isDefinitionTermCandidate(line: string): boolean {
    const trimmed = line.trim()
    if (!trimmed) return false

    if (trimmed.startsWith('<') || trimmed.startsWith('|')) return false
    if (trimmed.match(/^(#{1,6}\s+|>\s*|[*+-]\s+|\d+\.\s+|```|~~~)/)) return false
    if (trimmed.match(/^[\s]*[-*_]{3,}[\s]*$/)) return false
    if (trimmed.match(FOOTNOTE_DEFINITION_PATTERN)) return false

    return true
  }

  parseDefinitionList(
    lines: string[],
    startIndex: number
  ): { entries: ParsedDefinitionListEntryRaw[]; endIndex: number } | null {
    const entries: ParsedDefinitionListEntryRaw[] = []
    let i = startIndex

    while (i < lines.length) {
      const termLine = lines[i]
      if (!this.isDefinitionTermCandidate(termLine)) break

      if (i + 1 >= lines.length || !DEFINITION_LINE_PATTERN.test(lines[i + 1])) break

      const term = termLine.trim()
      const definitions: string[] = []
      i++

      while (i < lines.length) {
        const definitionMatch = lines[i].match(DEFINITION_LINE_PATTERN)
        if (!definitionMatch) break

        let currentDefinition = definitionMatch[1]
        i++

        while (i < lines.length) {
          const continuationLine = lines[i]
          if (!continuationLine.trim()) {
            currentDefinition += '\n'
            i++
            continue
          }

          if (continuationLine.match(/^(?: {2,}|\t)(?!:)(.*)$/)) {
            currentDefinition += `\n${continuationLine.trim()}`
            i++
            continue
          }

          break
        }

        definitions.push(currentDefinition.trimEnd())
      }

      if (definitions.length === 0) break

      entries.push({ term, definitions })

      while (i < lines.length && !lines[i].trim()) {
        i++
      }
    }

    if (entries.length === 0) return null
    return { entries, endIndex: i }
  }

  parseDelimitedMathBlock(
    lines: string[],
    startIndex: number,
    openToken: string,
    closeToken: string
  ): { latex: string; endIndex: number } | null {
    return parseDelimitedMathBlock(lines, startIndex, openToken, closeToken)
  }

  parseDisplayMath(lines: string[], startIndex: number): { latex: string; endIndex: number } | null {
    return parseDisplayMathBlock(lines, startIndex)
  }

  /**
   * 테이블 행에서 셀 추출
   */
  parseTableRow(line: string): string[] | null {
    return parseMarkdownTableRow(line)
  }

  /**
   * 구분선에서 정렬 Info 추출
   */
  parseTableAlignment(separatorLine: string): ('left' | 'center' | 'right')[] | null {
    return parseMarkdownTableAlignments(separatorLine)
  }

  /**
   * 테이블 파싱 (헤더, 정렬, 본문)
   */
  parseTable(lines: string[], startIndex: number): TableParseResult | null {
    return parseMarkdownTable(lines, startIndex)
  }

  /**
   * 연속된 단독 이미지 URL 줄들을 수집
   * 조건: 중간 텍스트 없이 URL 줄이 이어질 때만 캐러셀로 처리
   * - 공백/빈 줄은 텍스트로 보지 않고 무시
   */
  collectConsecutiveImageUrls(lines: string[], startIndex: number): { urls: string[]; endIndex: number } {
    const urls: string[] = []
    let i = startIndex

    while (i < lines.length) {
      // 공백 줄은 텍스트가 아니므로 스킵
      if (!lines[i].trim()) {
        i++
        continue
      }

      const standaloneUrl = parseStandaloneUrlLine(lines[i])
      if (!standaloneUrl) break

      const classified = classifyUrl(standaloneUrl.url)
      if (classified.type !== 'image') break

      urls.push(standaloneUrl.url)
      i++
    }

    return { urls, endIndex: i }
  }

  parseListItemContent(rawContent: string): Pick<ParsedListItem, 'content' | 'checked'> {
    const checkboxMatch = rawContent.match(/^\[([ xX])\]\s+(.*)/)
    if (checkboxMatch) {
      return {
        checked: checkboxMatch[1].toLowerCase() === 'x',
        content: checkboxMatch[2],
      }
    }
    return {
      checked: null,
      content: rawContent,
    }
  }

  parseNestedListBlocks(
    lines: string[],
    startIndex: number,
    parentIndent: number
  ): { blocks: ParsedListBlock[]; endIndex: number } {
    const blocks: ParsedListBlock[] = []
    let i = startIndex

    while (i < lines.length) {
      const nestedLine = parseListLine(lines[i])
      if (!nestedLine || nestedLine.indent <= parentIndent) break

      const parsedBlock = this.parseSingleListBlock(lines, i, nestedLine.indent, nestedLine.isOrdered)
      if (!parsedBlock) break

      blocks.push(parsedBlock.block)
      i = parsedBlock.endIndex
    }

    return { blocks, endIndex: i }
  }

  parseSingleListBlock(
    lines: string[],
    startIndex: number,
    targetIndent: number,
    targetOrdered: boolean
  ): { block: ParsedListBlock; endIndex: number } | null {
    const firstLine = parseListLine(lines[startIndex])
    if (!firstLine) return null
    if (firstLine.indent !== targetIndent || firstLine.isOrdered !== targetOrdered) return null

    const block: ParsedListBlock = {
      indent: targetIndent,
      isOrdered: targetOrdered,
      startNumber: firstLine.orderNumber ?? 1,
      items: [],
    }

    let i = startIndex
    while (i < lines.length) {
      const currentLine = parseListLine(lines[i])
      if (!currentLine) break

      if (currentLine.indent < targetIndent) break

      if (currentLine.indent > targetIndent) {
        if (block.items.length === 0) break

        const nested = this.parseNestedListBlocks(lines, i, targetIndent)
        if (nested.blocks.length === 0) break

        const lastItem = block.items[block.items.length - 1]
        lastItem.children.push(...nested.blocks)
        i = nested.endIndex
        continue
      }

      if (currentLine.isOrdered !== targetOrdered) break

      const parsedItem = this.parseListItemContent(currentLine.content)
      block.items.push({
        ...parsedItem,
        children: [],
      })
      i++
    }

    if (block.items.length === 0) return null
    return { block, endIndex: i }
  }

  parseListBlocks(lines: string[], startIndex: number): { blocks: ParsedListBlock[]; endIndex: number } | null {
    const firstLine = parseListLine(lines[startIndex])
    if (!firstLine) return null

    const rootIndent = firstLine.indent
    const blocks: ParsedListBlock[] = []
    let i = startIndex

    while (i < lines.length) {
      const currentLine = parseListLine(lines[i])
      if (!currentLine || currentLine.indent !== rootIndent) break

      const parsedBlock = this.parseSingleListBlock(
        lines,
        i,
        rootIndent,
        currentLine.isOrdered
      )
      if (!parsedBlock) break

      blocks.push(parsedBlock.block)
      i = parsedBlock.endIndex
    }

    if (blocks.length === 0) return null
    return { blocks, endIndex: i }
  }

  renderListItem(item: ParsedListItem, keyPrefix: string): ReactNode {
    const contentNode = item.checked === null
      ? this.parseInline(item.content)
      : (
        <div className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={item.checked}
            disabled
            className={clsx(MARKDOWN_CLASS_HOOKS.checkbox, 'w-3.5 h-3.5 rounded border-ide-border bg-ide-bg accent-ide-accent')}
          />
          <span>{this.parseInline(item.content)}</span>
        </div>
      )

    return (
      <li
        key={`${keyPrefix}-item`}
        className={clsx(
          MARKDOWN_CLASS_HOOKS.li,
          item.checked !== null && MARKDOWN_CLASS_HOOKS.taskItem,
          'text-ide-text leading-relaxed',
          item.checked !== null && 'list-none'
        )}
      >
        {contentNode}
        {item.children.length > 0 && (
          <div className="mt-1 space-y-1">
            {item.children.map((childBlock, childIdx) =>
              this.renderListBlock(childBlock, `${keyPrefix}-child-${childIdx}`)
            )}
          </div>
        )}
      </li>
    )
  }

  renderListBlock(block: ParsedListBlock, keyPrefix: string): ReactNode {
    if (block.isOrdered) {
      return (
        <ol
          key={keyPrefix}
          start={block.startNumber}
          className={clsx(MARKDOWN_CLASS_HOOKS.ol, 'my-2 ml-6 list-outside list-decimal space-y-1 marker:text-ide-muted')}
        >
          {block.items.map((item, idx) => this.renderListItem(item, `${keyPrefix}-${idx}`))}
        </ol>
      )
    }

    return (
      <ul
        key={keyPrefix}
        className={clsx(
          MARKDOWN_CLASS_HOOKS.ul,
          block.items.some((item) => item.checked !== null) && MARKDOWN_CLASS_HOOKS.taskList,
          'my-2 ml-6 list-outside list-disc space-y-1 marker:text-ide-accent'
        )}
      >
        {block.items.map((item, idx) => this.renderListItem(item, `${keyPrefix}-${idx}`))}
      </ul>
    )
  }

  collectQuoteLines(lines: string[], startIndex: number): { quoteLines: ParsedQuoteLine[]; endIndex: number } {
    const quoteLines: ParsedQuoteLine[] = []
    let i = startIndex

    while (i < lines.length) {
      const quoteLine = parseQuoteLine(lines[i])
      if (!quoteLine) break
      quoteLines.push(quoteLine)
      i++
    }

    return { quoteLines, endIndex: i }
  }

  renderQuoteLines(quoteLines: ParsedQuoteLine[], keyPrefix: string): ReactNode {
    const firstLine = quoteLines[0]
    const alertMatch = firstLine && firstLine.depth === 1
      ? firstLine.content.trim().match(ALERT_MARKER_PATTERN)
      : null

    if (alertMatch) {
      const alertType = alertMatch[1].toLowerCase()
      const alertBodyLines = quoteLines.slice(1)

      return (
        <div
          key={keyPrefix}
          className={clsx(
            MARKDOWN_CLASS_HOOKS.blockquote,
            'my-2 rounded-lg border px-3 py-2 text-sm text-ide-text',
            alertType === 'note' && 'border-sky-500/40 bg-sky-500/10',
            alertType === 'tip' && 'border-emerald-500/40 bg-emerald-500/10',
            alertType === 'important' && 'border-violet-500/40 bg-violet-500/10',
            alertType === 'warning' && 'border-amber-500/50 bg-amber-500/10',
            alertType === 'caution' && 'border-rose-500/50 bg-rose-500/10',
          )}
        >
          <p
            className="mb-1 font-semibold tracking-wide uppercase text-ide-text"
          >
            {alertMatch[1]}
          </p>
          <div className="space-y-1 leading-relaxed">
            {alertBodyLines.length === 0 ? (
              <span className="text-xs opacity-70">No details</span>
            ) : (
              alertBodyLines.map((line, idx) => {
                const normalizedDepth = Math.max(0, line.depth - 1)
                const isBlank = line.content.trim().length === 0
                return (
                  <div key={`${keyPrefix}-alert-${idx}`} className="flex items-start gap-2">
                    {normalizedDepth > 0 && (
                      <div className="flex min-h-[1rem] shrink-0 items-stretch gap-1 pt-[2px]" aria-hidden>
                        {Array.from({ length: normalizedDepth }).map((_, depthIdx) => (
                          <span
                            key={`${keyPrefix}-alert-${idx}-d-${depthIdx}`}
                            className="w-px bg-current/35"
                          />
                        ))}
                      </div>
                    )}
                    <div className="min-w-0">
                      {isBlank ? <span className="block h-4" /> : this.parseInline(line.content)}
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>
      )
    }

    return (
      <blockquote
        key={keyPrefix}
        className={clsx(MARKDOWN_CLASS_HOOKS.blockquote, 'my-2 space-y-1 border-l-2 border-ide-accent pl-3 text-ide-muted')}
      >
        {quoteLines.map((quoteLine, idx) => {
          const nestedDepth = Math.max(0, quoteLine.depth - 1)
          const isBlank = quoteLine.content.trim().length === 0

          return (
            <div key={`${keyPrefix}-${idx}`} className="flex items-start gap-2">
              {nestedDepth > 0 && (
                <div className="flex min-h-[1rem] shrink-0 items-stretch gap-1 pt-[2px]" aria-hidden>
                  {Array.from({ length: nestedDepth }).map((_, depthIdx) => (
                    <span
                      key={`${keyPrefix}-${idx}-d-${depthIdx}`}
                      className="w-px"
                    />
                  ))}
                </div>
              )}
              <div className="min-w-0 leading-relaxed">
                {isBlank ? <span className="block h-4" /> : this.parseInline(quoteLine.content)}
              </div>
            </div>
          )
        })}
      </blockquote>
    )
  }

  parse(text: string, options?: { deferCodeHighlighting?: boolean; manualCodeHighlighting?: boolean }): ParseResult {
    if (!text) return { elements: null, urls: [] }
    const deferCodeHighlighting = options?.deferCodeHighlighting === true
    const manualCodeHighlighting = options?.manualCodeHighlighting === true
    const cachedResult = this.getCachedParseResult(text, deferCodeHighlighting, manualCodeHighlighting)
    if (cachedResult) return cachedResult

    // 세션 Reset
    this.resetSession()

    const lines = this.extractFootnoteDefinitions(text.split('\n'))
    const elements: ReactNode[] = []
    const headingIds = new Set<string>()
    let i = 0

    while (i < lines.length) {
      const line = lines[i]

      // 코드 블록 (```) - 들여쓰기 허용, 정확한 Close 감지
      const codeBlockMatch = line.match(/^[\s]*```(.*)$/)
      if (codeBlockMatch) {
        const lang = codeBlockMatch[1].trim()
        const rawCodeLines: string[] = []
        i++

        // 닫는 ``` 찾기 (앞뒤 공백만 허용, 다른 문자 없음)
        while (i < lines.length && !lines[i].match(/^[\s]*```[\s]*$/)) {
          rawCodeLines.push(lines[i])
          i++
        }
        if (i < lines.length) i++ // 닫는 ``` 스킵

        // 최소 공통 들여쓰기 계산 및 제거
        let minIndent = Infinity
        for (const codeLine of rawCodeLines) {
          if (codeLine.trim()) { // 빈 줄 제외
            const leadingMatch = codeLine.match(/^(\s*)/)
            const leadingSpaces = leadingMatch ? leadingMatch[1].length : 0
            minIndent = Math.min(minIndent, leadingSpaces)
          }
        }

        // 들여쓰기 정규화
        const normalizedLines = (minIndent !== Infinity && minIndent > 0)
          ? rawCodeLines.map(codeLine => codeLine.trim() ? codeLine.slice(minIndent) : codeLine)
          : rawCodeLines

        const code = normalizedLines.join('\n')
        const normalizedLang = normalizeMarkdownCodeLanguage(lang)
        if (normalizedLang === 'mermaid') {
          elements.push(
            <MermaidRenderer
              key={`mermaid-${elements.length}`}
              chart={code}
            />
          )
        } else {
          elements.push(
            <CodeBlockRenderer
              key={`code-${elements.length}`}
              language={lang}
              code={code}
              deferHighlighting={deferCodeHighlighting}
              manualHighlighting={manualCodeHighlighting}
            />
          )
        }
        continue
      }

      // 블록 수식 ($$...$$ 또는 \\[...\\])
      const displayMath = this.parseDisplayMath(lines, i)
      if (displayMath) {
        elements.push(
          <BlockMathRenderer
            key={`math-${elements.length}`}
            latex={displayMath.latex}
          />
        )
        i = displayMath.endIndex
        continue
      }

      // 블록 HTML (details/table/pre/img/a/code 등)
      const htmlBlockStartMatch = line.trimStart().match(HTML_BLOCK_START_PATTERN)
      if (htmlBlockStartMatch) {
        const tagName = htmlBlockStartMatch[1].toLowerCase()
        const htmlLines: string[] = [line]
        const isSelfClosingTag = tagName === 'img'
        const closingTagPattern = new RegExp(`</${tagName}>`, 'i')
        const hasClosingInSameLine = isSelfClosingTag || closingTagPattern.test(line)

        i++
        if (!hasClosingInSameLine) {
          while (i < lines.length && !closingTagPattern.test(lines[i])) {
            htmlLines.push(lines[i])
            i++
          }
          if (i < lines.length) {
            htmlLines.push(lines[i])
            i++
          }
        }

        const htmlRaw = htmlLines.join('\n')
        const htmlNode = renderHtmlBlock(htmlRaw, {
          parseInline: (value) => this.parseInline(value),
          onExternalUrl: (url) => this.collectUrl(url),
        })

        if (htmlNode) {
          elements.push(<React.Fragment key={`html-block-${elements.length}`}>{htmlNode}</React.Fragment>)
        } else {
          elements.push(
            <p key={`p-${elements.length}`} className={clsx(MARKDOWN_CLASS_HOOKS.p, 'text-ide-text mt-1 mb-2 last:mb-0 leading-relaxed')}>
              {this.parseInline(htmlRaw)}
            </p>
          )
        }
        continue
      }

      // 헤딩 (#)
      const headingMatch = line.match(/^(#{1,6})\s+(.*)/)
      if (headingMatch) {
        const level = headingMatch[1].length as 1 | 2 | 3 | 4 | 5 | 6
        const content = headingMatch[2]
        const HeadingTag = `h${level}` as keyof React.JSX.IntrinsicElements
        const headingContent = this.parseInline(content.replace(/\s+#+\s*$/, ''))
        elements.push(
          React.createElement(
            HeadingTag as any,

            {
              key: `h-${elements.length}`,
              id: `kait-user-content-${nextMarkdownHeadingId(flattenReactNodeText(headingContent), headingIds)}`,
              className: getMarkdownHeadingClassName(level)
            },
            headingContent
          )
        )
        i++
        continue
      }

      // 정의 목록 (Definition List)
      const definitionList = this.parseDefinitionList(lines, i)
      if (definitionList) {
        const entries: DefinitionListEntry[] = definitionList.entries.map((entry) => ({
          term: this.parseInline(entry.term),
          definitions: entry.definitions.map((definition) => this.parseInline(definition)),
        }))
        elements.push(
          <DefinitionListRenderer
            key={`definition-list-${elements.length}`}
            entries={entries}
          />
        )
        i = definitionList.endIndex
        continue
      }

      // 리스트 (*, -, + 또는 숫자) + 체크리스트 + 중첩 트리 렌더링
      const parsedListBlocks = this.parseListBlocks(lines, i)
      if (parsedListBlocks) {
        parsedListBlocks.blocks.forEach((block, idx) => {
          elements.push(this.renderListBlock(block, `list-${elements.length}-${idx}`))
        })
        i = parsedListBlocks.endIndex
        continue
      }

      // 인용구 (>, >>, > >, > 단독 라인 포함)
      const firstQuoteLine = parseQuoteLine(line)
      if (firstQuoteLine) {
        const { quoteLines, endIndex } = this.collectQuoteLines(lines, i)
        elements.push(this.renderQuoteLines(quoteLines, `quote-${elements.length}`))
        i = endIndex
        continue
      }

      // 수평선 (---, ***, ___)
      if (line.match(/^[\s]*[-*_]{3,}[\s]*$/)) {
        elements.push(
          <hr key={`hr-${elements.length}`} className={clsx(MARKDOWN_CLASS_HOOKS.hr, 'my-5 border-0 border-t border-ide-border/80 sm:my-8')} />
        )
        i++
        continue
      }

      // 테이블 (| ... | 형식)
      if (line.trim().startsWith('|') && line.trim().endsWith('|')) {
        const tableResult = this.parseTable(lines, i)
        if (tableResult) {
          const { headers, alignments, rows, endIndex } = tableResult
          elements.push(
            <MarkdownTableBlock
              key={`table-${elements.length}`}
              headers={headers.map((header) => this.parseInline(header))}
              alignments={alignments}
              rows={rows.map(row => row.map(cell => this.parseInline(cell)))}
            />
          )
          i = endIndex
          continue
        }
      }

      // 단독 URL 줄 → 타입별 인라인 렌더링
      const standaloneUrl = parseStandaloneUrlLine(line)
      if (standaloneUrl) {
        const imageRun = this.collectConsecutiveImageUrls(lines, i)

        // 이미지 URL이 2개 이상 연속될 때만 캐러셀로 묶음
        if (imageRun.urls.length >= 2) {
          elements.push(
            <ImageUrlCarousel key={`img-carousel-${elements.length}`} urls={imageRun.urls} />
          )
          i = imageRun.endIndex
          continue
        }

        const url = standaloneUrl.url
        const linkText = standaloneUrl.text ?? url
        const classified = classifyUrl(url)
        const allowMediaEmbedFromLinkText = (
          classified.type === 'image' || classified.type === 'video' || classified.type === 'audio'
            ? shouldRenderMarkdownLinkAsEmbeddedMedia(standaloneUrl.text, classified.type, url)
            : false
        )
        const allowDocumentEmbedFromLinkText = classified.type === 'pdf' || classified.type === 'document'

        // YouTube → 임베드로 인라인 렌더링
        if (classified.type === 'youtube' && classified.videoId) {
          elements.push(
            <YouTubeEmbed key={`yt-${elements.length}`} videoId={classified.videoId} />
          )
          i++
          continue
        }

        // 단독 이미지 URL은 본문 이미지가 중복되지 않도록 compact source card로 렌더링한다.
        // 명시적 ![alt](url) 문법만 큰 ImageCard를 소유한다.
        if (classified.type === 'image' && (standaloneUrl.text === null || allowMediaEmbedFromLinkText || standaloneUrl.text)) {
          elements.push(
            <MediaSourceLinkCard key={`img-source-${elements.length}`} url={url} type="image" label={linkText} />
          )
          i++
          continue
        }

        // 비디오 단일 URL은 비디오 카드로 렌더링
        if (classified.type === 'video' && (standaloneUrl.text === null || allowMediaEmbedFromLinkText)) {
          elements.push(
            <VideoCard key={`video-${elements.length}`} url={url} />
          )
          i++
          continue
        }

        if (classified.type === 'audio' && (standaloneUrl.text === null || allowMediaEmbedFromLinkText)) {
          elements.push(
            <AudioCard key={`audio-${elements.length}`} url={url} />
          )
          i++
          continue
        }

        if ((classified.type === 'pdf' || classified.type === 'document') && allowDocumentEmbedFromLinkText) {
          elements.push(
            <MediaSourceLinkCard key={`document-source-${elements.length}`} url={url} type={classified.type === 'pdf' ? 'pdf' : 'document'} label={linkText} />
          )
          i++
          continue
        }

        // 일반 링크 → 수집 후 링크로 표시
        if (isExternalHttpUrl(url)) {
          this.collectUrl(url)
          elements.push(
            <p key={`p-${elements.length}`} className={clsx(MARKDOWN_CLASS_HOOKS.p, 'text-ide-text mt-1 mb-2 last:mb-0 leading-relaxed')}>
              <LinkPreview url={url} showIcon={true}>
                {linkText}
              </LinkPreview>
            </p>
          )
        } else {
          elements.push(
            <p key={`p-${elements.length}`} className={clsx(MARKDOWN_CLASS_HOOKS.p, 'text-ide-text mt-1 mb-2 last:mb-0 leading-relaxed')}>
              <a
                href={url}
                className={getLinkClassName(url)}
              >
                {linkText}
              </a>
            </p>
          )
        }
        i++
        continue
      }

      // 일반 텍스트/문단
      if (line.trim()) {
        elements.push(
          <p key={`p-${elements.length}`} className={clsx(MARKDOWN_CLASS_HOOKS.p, 'text-ide-text mt-1 mb-2 last:mb-0 leading-relaxed')}>
            {this.parseInline(line)}
          </p>
        )
      }
      i++
    }

    const footnotesSection = this.buildFootnotesSection()
    if (footnotesSection) {
      elements.push(footnotesSection)
    }

    const result = {
      elements: elements.length > 0 ? elements : null,
      urls: this.getCollectedUrls()
    }

    this.setCachedParseResult(text, deferCodeHighlighting, manualCodeHighlighting, result)
    return result
  }

  parseInline(
    text: string,
    options: { disableFootnoteRefs?: boolean } = {}
  ): ReactNode[] {
    if (!text) return []

    const disableFootnoteRefs = Boolean(options.disableFootnoteRefs)
    const elements: ReactNode[] = []
    let remaining = text
    let key = 0

    while (remaining) {
      let matched = false

      // Escape Characters: \* \_ \` \[ \] 등
      if (!matched) {
        const escapedCharMatch = remaining.match(/^\\([\\`*_[\](){}#+\-.!~^|<>])/)
        if (escapedCharMatch) {
          elements.push(<span key={`escape-${key++}`}>{escapedCharMatch[1]}</span>)
          remaining = remaining.slice(escapedCharMatch[0].length)
          matched = true
        }
      }

      // 이미지 ![alt](url)
      const imageMatch = parseMarkdownImageAtStart(remaining)
      if (imageMatch) {
        const alt = imageMatch.alt
        let src = imageMatch.url

        // API 및 File path 처리 (srcdoc iframe에서 상대 Path 접근 위해)
        const resolvedSrc = resolveMediaUrlForRender(src)
        if (resolvedSrc) {
          src = resolvedSrc
        }

        const fileReference = resolveMarkdownFileReference(imageMatch.url, { syntax: 'markdown-destination' })
        const classified = classifyUrl(fileReference?.href || src)
        if (classified.type === 'video') {
          elements.push(
            <VideoCard key={`video-${key++}`} url={src} />
          )
          remaining = remaining.slice(imageMatch.consumedLength)
          matched = true
          continue
        }
        if (classified.type === 'audio') {
          elements.push(
            <AudioCard key={`audio-${key++}`} url={src} />
          )
          remaining = remaining.slice(imageMatch.consumedLength)
          matched = true
          continue
        }
        if (classified.type === 'image') {
          elements.push(
            <ImageCard
              key={`img-${key++}`}
              url={fileReference?.href || src}
              filePath={fileReference?.path}
              fileName={fileReference?.fileName}
              alt={alt}
              className="my-2"
            />
          )
          remaining = remaining.slice(imageMatch.consumedLength)
          matched = true
          continue
        }

        elements.push(
          <img
            key={`img-${key++}`}
            src={src}
            alt={alt}
            className="max-w-full h-auto rounded-lg my-2"
            loading="lazy"
            onError={(e: SyntheticEvent<HTMLImageElement>) => {
              e.currentTarget.style.display = 'none'
            }}
          />
        )
        remaining = remaining.slice(imageMatch.consumedLength)
        matched = true
      }

      // 각주 참조 [^id]
      if (!matched && !disableFootnoteRefs) {
        const footnoteRefMatch = remaining.match(/^\[\^([^\]]+)\]/)
        if (footnoteRefMatch) {
          const id = footnoteRefMatch[1].trim()
          const index = this.registerFootnoteReference(id)
          if (index > 0) {
            elements.push(
              <FootnoteReference
                key={`footnote-ref-${key++}`}
                id={id}
                index={index}
              />
            )
          } else {
            elements.push(<span key={`footnote-raw-${key++}`}>{footnoteRefMatch[0]}</span>)
          }
          remaining = remaining.slice(footnoteRefMatch[0].length)
          matched = true
        }
      }

      // 링크 [text](url) - 타입별 인라인 렌더링 + URL 수집
      if (!matched) {
        const linkMatch = parseMarkdownLinkAtStart(remaining)
        if (linkMatch) {
          const linkText = linkMatch.text
          const linkUrl = linkMatch.url
          const fileReference = resolveMarkdownFileReference(linkUrl, {
            syntax: 'markdown-destination',
          })
          const effectiveLinkUrl = fileReference?.href || linkUrl
          const isExternalUrl = isExternalHttpUrl(effectiveLinkUrl)
          const classified = classifyUrl(effectiveLinkUrl)
          const allowMediaEmbedFromLinkText =
            classified.type === 'image' ||
            classified.type === 'video' ||
            classified.type === 'audio'
              ? shouldRenderMarkdownLinkAsEmbeddedMedia(linkText, classified.type, effectiveLinkUrl)
              : false

          // YouTube → 임베드로 인라인 렌더링
          if (classified.type === 'youtube' && classified.videoId) {
            elements.push(
              <YouTubeEmbed key={`yt-link-${key++}`} videoId={classified.videoId} />
            )
          }
          // 링크 문법의 이미지 URL은 원본 참조 의도로 보고 compact source card로 렌더링한다.
          else if (classified.type === 'image') {
            if (fileReference?.kind === 'image') {
              elements.push(
                <FileReferenceLink key={`file-link-${key++}`} reference={fileReference} label={linkText} />
              )
            } else {
              elements.push(
                <MediaSourceLinkCard key={`img-link-source-${key++}`} url={effectiveLinkUrl} type="image" label={linkText} compact />
              )
            }
          }
          // 비디오 → 비디오 카드로 인라인 렌더링
          else if (classified.type === 'video' && allowMediaEmbedFromLinkText) {
            elements.push(
              <VideoCard key={`video-link-${key++}`} url={effectiveLinkUrl} />
            )
          }
          else if (classified.type === 'audio' && allowMediaEmbedFromLinkText) {
            elements.push(
              <AudioCard key={`audio-link-${key++}`} url={effectiveLinkUrl} />
            )
          }
          // 일반 링크 → 수집 후 LinkPreview
          else if (isExternalUrl) {
            this.collectUrl(effectiveLinkUrl)
            elements.push(
              <LinkPreview
                key={`link-${key++}`}
                url={effectiveLinkUrl}
                showIcon={!isInlineCitationLabel(linkText)}
                citation={isInlineCitationLabel(linkText)}
              >
                {linkText}
              </LinkPreview>
            )
          } else {
            if (fileReference) {
              elements.push(
                <FileReferenceLink
                  key={`file-link-${key++}`}
                  reference={fileReference}
                  label={linkText}
                />
              )
            } else {
              // 내부 링크: 기존 방식 유지
              elements.push(
                <a
                  key={`link-${key++}`}
                  href={linkUrl}
                  className={getLinkClassName(linkUrl)}
                >
                  {linkText}
                </a>
              )
            }
          }
          remaining = remaining.slice(linkMatch.consumedLength)
          matched = true
        }
      }

      // HTML 인라인 Tags (<br>, <details>)
      if (!matched) {
        const inlineHtml = parseInlineHtml(remaining, {
          parseInline: (value) => this.parseInline(value, options),
          onExternalUrl: (url) => this.collectUrl(url),
        })
        if (inlineHtml) {
          elements.push(
            <React.Fragment key={`html-${key++}`}>
              {inlineHtml.node}
            </React.Fragment>
          )
          remaining = remaining.slice(inlineHtml.consumedLength)
          matched = true
        }
      }

      // 인라인 코드 `code`
      if (!matched) {
        const codeMatch = remaining.match(INLINE_CODE_AT_START_PATTERN)
        if (codeMatch) {
          elements.push(
            <InlineCode key={`code-${key++}`}>{codeMatch[1]}</InlineCode>
          )
          remaining = remaining.slice(codeMatch[0].length)
          matched = true
        }
      }

      // 인라인 수식 \\( ... \\)
      if (!matched) {
        const parenMathMatch = remaining.match(INLINE_PAREN_MATH_AT_START_PATTERN)
        if (parenMathMatch) {
          elements.push(
            <InlineMathRenderer key={`math-paren-${key++}`} latex={parenMathMatch[1].trim()} />
          )
          remaining = remaining.slice(parenMathMatch[0].length)
          matched = true
        }
      }

      // 인라인 수식 $ ... $
      if (!matched) {
        const inlineMathMatch = remaining.match(INLINE_DOLLAR_MATH_AT_START_PATTERN)
        if (inlineMathMatch) {
          elements.push(
            <InlineMathRenderer key={`math-inline-${key++}`} latex={inlineMathMatch[1].trim()} />
          )
          remaining = remaining.slice(inlineMathMatch[0].length)
          matched = true
        }
      }

      // Superscript: ^text^
      if (!matched) {
        const superscriptMatch = remaining.match(/^\^([^^\n]+)\^/)
        if (superscriptMatch) {
          elements.push(
            <sup key={`sup-${key++}`} className="align-super text-[0.78em] text-ide-accent">
              {this.parseInline(superscriptMatch[1], options)}
            </sup>
          )
          remaining = remaining.slice(superscriptMatch[0].length)
          matched = true
        }
      }

      // Subscript: ~text~ (~~strikethrough~~와 충돌 방지)
      if (!matched && !remaining.startsWith('~~')) {
        const subscriptMatch = remaining.match(/^~([^~\n]+)~/)
        if (subscriptMatch) {
          elements.push(
            <sub key={`sub-${key++}`} className="align-sub text-[0.78em] text-ide-muted">
              {this.parseInline(subscriptMatch[1], options)}
            </sub>
          )
          remaining = remaining.slice(subscriptMatch[0].length)
          matched = true
        }
      }

      // 키보드 단축 표기 ++Ctrl+K++
      if (!matched) {
        const keyboardShortcutMatch = remaining.match(/^\+\+([^+\n][^+\n]*?)\+\+/)
        if (keyboardShortcutMatch) {
          elements.push(
            <kbd
              key={`kbd-shortcut-${key++}`}
              className="mx-0.5 rounded border border-ide-border bg-ide-panel px-1.5 py-0.5 text-[0.8em] font-mono text-ide-text"
            >
              {keyboardShortcutMatch[1].trim()}
            </kbd>
          )
          remaining = remaining.slice(keyboardShortcutMatch[0].length)
          matched = true
        }
      }

      // 굵은 글씨 **bold**
      if (!matched) {
        const boldMatch = remaining.match(INLINE_BOLD_AT_START_PATTERN)
        if (boldMatch) {
          elements.push(
            <strong key={`bold-${key++}`} className="font-semibold">
              {this.parseInline(boldMatch[1], options)}
            </strong>
          )
          remaining = remaining.slice(boldMatch[0].length)
          matched = true
        }
      }

      // 기울임 *italic*
      if (!matched) {
        const italicMatch = remaining.match(INLINE_ITALIC_AT_START_PATTERN)
        if (italicMatch) {
          elements.push(
            <em key={`italic-${key++}`} className="italic">
              {this.parseInline(italicMatch[1], options)}
            </em>
          )
          remaining = remaining.slice(italicMatch[0].length)
          matched = true
        }
      }

      // Cancel선 ~~text~~
      if (!matched) {
        const strikeMatch = remaining.match(INLINE_STRIKE_AT_START_PATTERN)
        if (strikeMatch) {
          elements.push(
            <del key={`strike-${key++}`} className="line-through text-ide-muted">
              {strikeMatch[1]}
            </del>
          )
          remaining = remaining.slice(strikeMatch[0].length)
          matched = true
        }
      }

      // 컬러 Span <span style="color: #ff2a6d">text</span>
      if (!matched) {
        const spanMatch = remaining.match(/^<span\s+style="color:\s*([^"]+)"\s*>([\s\S]*?)<\/span>/i)
        if (spanMatch) {
          const color = spanMatch[1]
          const innerContent = spanMatch[2]
          elements.push(
            <span key={`span-${key++}`} style={{ color }}>
              {this.parseInline(innerContent, options)}
            </span>
          )
          remaining = remaining.slice(spanMatch[0].length)
          matched = true
        }
      }

      // 줄바꿈
      if (!matched && remaining.startsWith('\n')) {
        elements.push(<br key={`br-${key++}`} />)
        remaining = remaining.slice(1)
        matched = true
      }

      // Bare URL (http:// 또는 https://로 시작하는 URL) - 타입별 인라인 렌더링
      if (!matched) {
        // 더 관대한 매칭 후 후처리로 정제
        const bareUrlMatch = remaining.match(BARE_URL_AT_START_PATTERN)
        if (bareUrlMatch) {
          let url = bareUrlMatch[1]
          let trailing = ''

          // URL 끝의 구두점 및 괄호 제거 로직
          while (true) {
            const lastChar = url[url.length - 1]
            if (/[.,;:!?)]/.test(lastChar) || lastChar === ']') {
              // 닫는 괄호 ) 또는 ] 인 경우, URL 내에 대응하는 여는 괄호가 없으면 제거
              if (lastChar === ')' || lastChar === ']') {
                const openChar = lastChar === ')' ? '(' : '['
                const closeChar = lastChar

                const openCount = (url.match(new RegExp('\\' + openChar, 'g')) || []).length
                const closeCount = (url.match(new RegExp('\\' + closeChar, 'g')) || []).length

                if (closeCount > openCount) {
                  url = url.slice(0, -1)
                  trailing = lastChar + trailing
                  continue
                }
              } else {
                // 다른 구두점은 무조건 제거 (URL 끝에 오는 경우)
                url = url.slice(0, -1)
                trailing = lastChar + trailing
                continue
              }
            }
            break
          }

          const classified = classifyUrl(url)


          // UX 개선: (URL) 형태이고 프리뷰로 변환될 때, 앞뒤 괄호를 제거
          if (
            classified.type === 'youtube' ||
            classified.type === 'image' ||
            classified.type === 'video' ||
            classified.type === 'audio'
          ) {
            // 앞 문자가 '(' 인지 Confirm
            // 주의: elements의 마지막 요소가 '(' 텍스트인지 Confirm해야 함
            const lastElement = elements[elements.length - 1]
            if (
              lastElement &&
              typeof lastElement === 'object' &&
              'key' in lastElement &&
              (lastElement as any).props?.children === '(' &&
              trailing.startsWith(')')
            ) {
              // 앞의 '(' 제거
              elements.pop()
              // _consumedLeading = true

              // 뒤의 ')' 제거 (trailing에서 첫 번째 ')' 제거)
              trailing = trailing.substring(1)
            }
            // 또는 remaining의 바로 앞이 '(' 였던 경우 (이미 처리됨)
            // parseInline 구조상 elements에 이미 들어갔으므로 위 로직이 맞음.
            // 단, elements의 마지막이 <span>(</span> 형태여야 함.
          }

          // YouTube → 임베드로 인라인 렌더링
          if (classified.type === 'youtube' && classified.videoId) {
            elements.push(
              <YouTubeEmbed key={`yt-inline-${key++}`} videoId={classified.videoId} />
            )
          }
          // Bare 이미지 URL은 compact source card로 표시한다. 큰 이미지는 ![alt](url)에서만 렌더링한다.
          else if (classified.type === 'image') {
            elements.push(
              <MediaSourceLinkCard key={`img-source-inline-${key++}`} url={url} type="image" />
            )
          }
          // 비디오 → 비디오 카드로 인라인 렌더링
          else if (classified.type === 'video') {
            elements.push(
              <VideoCard key={`video-inline-${key++}`} url={url} />
            )
          }
          else if (classified.type === 'audio') {
            elements.push(
              <AudioCard key={`audio-inline-${key++}`} url={url} />
            )
          }
          // 일반 링크 → 수집 후 링크로 표시
          else {
            this.collectUrl(url)
            elements.push(
              <LinkPreview
                key={`bareurl-${key++}`}
                url={url}
                showIcon={true}
              >
                {url}
              </LinkPreview>
            )
          }

          // 후처리: Trailing 문자 텍스트로 Add
          if (trailing) {
            elements.push(<span key={`text-trail-${key++}`}>{trailing}</span>)
          }

          // 원본 매칭 문자열 길이만큼만 소비
          remaining = remaining.slice(bareUrlMatch[0].length)
          matched = true
        }
      }

      // 일반 텍스트
      if (!matched) {
        // HTML/수식/URL/단축 표기 시작 토큰을 기준으로 분할
        const nextSpecial = remaining.search(/[\\`*[!\n~<$+^]|https?:\/\//)
        const textToAdd = nextSpecial === -1 ? remaining : remaining.slice(0, nextSpecial)

        if (textToAdd) {
          // Emit plain-text runs as bare string children (React text nodes) rather
          // than wrapping each run in an unstyled <span>. A className-less span
          // renders identically to a text node but materializes an extra DOM
          // element per run; on a large assistant turn that is hundreds of needless
          // elements to reconcile, style-recalc, lay out and paint. Strings inside a
          // children array reconcile positionally and require no key.
          elements.push(textToAdd)
          remaining = remaining.slice(textToAdd.length)
        } else {
          elements.push(remaining[0])
          remaining = remaining.slice(1)
        }
      }
    }

    return keepImageReferencePunctuationTogether(elements)
  }
}

// 싱글톤 파서 인스턴스 - 매 렌더링마다 new 방지
const markdownParserInstance = new MarkdownParser()

function RemarkPipelineRenderer({
  content,
  className = '',
  showLinkCards = true,
  deferCodeHighlighting = false,
  manualCodeHighlighting = false,
  runtime,
}: MarkdownRendererProps & { runtime: RemarkRuntime }) {
  const markdownSource = useMemo(() => toMarkdownString(content), [content])
  const normalizedMarkdownSource = useMemo(
    () => stripMessageBreakLines(preprocessLocalAssetReferences(markdownSource)),
    [markdownSource]
  )
  const preprocessedSource = useMemo(
    () => preprocessCitationStripBlocks(
      preprocessImageCarouselBlocks(preprocessInlineCitationLinks(normalizedMarkdownSource))
    ),
    [normalizedMarkdownSource]
  )
  const collectedUrls = useMemo(
    () => extractExternalUrls(preprocessedSource),
    [preprocessedSource]
  )

  const markdownComponents = useMemo(() => {
    const components: Record<string, any> = {
      h1: ({ className: headingClassName, children, ...props }: any) => (
        <h1 className={getMarkdownHeadingClassName(1, headingClassName)} {...props}>{children}</h1>
      ),
      h2: ({ className: headingClassName, children, ...props }: any) => (
        <h2 className={getMarkdownHeadingClassName(2, headingClassName)} {...props}>{children}</h2>
      ),
      h3: ({ className: headingClassName, children, ...props }: any) => (
        <h3 className={getMarkdownHeadingClassName(3, headingClassName)} {...props}>{children}</h3>
      ),
      h4: ({ className: headingClassName, children, ...props }: any) => (
        <h4 className={getMarkdownHeadingClassName(4, headingClassName)} {...props}>{children}</h4>
      ),
      h5: ({ className: headingClassName, children, ...props }: any) => (
        <h5 className={getMarkdownHeadingClassName(5, headingClassName)} {...props}>{children}</h5>
      ),
      h6: ({ className: headingClassName, children, ...props }: any) => (
        <h6 className={getMarkdownHeadingClassName(6, headingClassName)} {...props}>{children}</h6>
      ),
      a: ({ href = '', className: anchorClassName, children }: any) => {
        const safeHref = String(href || '')
        if (!safeHref) return <>{children}</>

        const fileReference = resolveMarkdownFileReference(safeHref)
        const classified = classifyUrl(fileReference?.href || safeHref)
        const linkText = flattenReactNodeText(children)
        const allowMediaEmbedFromLinkText =
          classified.type === 'image' ||
          classified.type === 'video' ||
          classified.type === 'audio'
            ? shouldRenderMarkdownLinkAsEmbeddedMedia(linkText, classified.type, fileReference?.href || safeHref)
            : false
        const allowDocumentEmbed = classified.type === 'pdf' || classified.type === 'document'
        if (classified.type === 'youtube' && classified.videoId) {
          return <YouTubeEmbed videoId={classified.videoId} />
        }
        if (classified.type === 'image') {
          if (fileReference?.kind === 'image') {
            return <FileReferenceLink reference={fileReference} label={children || linkText || fileReference.displayPath} />
          }
          return <MediaSourceLinkCard url={safeHref} type="image" label={linkText} compact />
        }
        if (classified.type === 'video' && allowMediaEmbedFromLinkText) {
          return <VideoCard url={fileReference?.href || safeHref} />
        }
        if (classified.type === 'audio' && allowMediaEmbedFromLinkText) {
          return <AudioCard url={fileReference?.href || safeHref} />
        }
        if (allowDocumentEmbed) {
          return <MediaSourceLinkCard url={fileReference?.href || safeHref} type={classified.type === 'pdf' ? 'pdf' : 'document'} label={linkText} />
        }
        if (safeHref.startsWith('data:')) {
          return <>{children || safeHref}</>
        }
        if (fileReference) {
          return <FileReferenceLink reference={fileReference} label={children || linkText || fileReference.displayPath} />
        }
        if (!isExternalHttpUrl(safeHref)) {
          return (
            <a
              href={safeHref}
              className={getLinkClassName(safeHref, anchorClassName)}
            >
              {children || safeHref}
            </a>
          )
        }

        const inlineCitation = isInlineCitationLabel(linkText)
        return (
          <LinkPreview
            url={safeHref}
            showIcon={!inlineCitation}
            citation={inlineCitation}
          >
            {children || safeHref}
          </LinkPreview>
        )
      },
      img: ({ src = '', alt = '' }: any) => {
        const safeSrc = String(src || '')
        if (!safeSrc) return null
        const fileReference = resolveMarkdownFileReference(safeSrc)
        if (fileReference?.kind === 'image') {
          return (
            <ImageCard
              url={fileReference.href}
              filePath={fileReference.path}
              fileName={fileReference.fileName}
              alt={String(alt || fileReference.fileName)}
              className="my-2"
            />
          )
        }
        const classified = classifyUrl(safeSrc)
        if (classified.type === 'video') {
          return <VideoCard url={safeSrc} className="my-2" />
        }
        if (classified.type === 'audio') {
          return <AudioCard url={safeSrc} className="my-2" />
        }
        return <ImageCard url={safeSrc} alt={String(alt || 'Embedded image')} className="my-2" />
      },
      pre: ({ children }: any) => {
        const codeBlock = extractCodeBlockProps(children)
        if (!codeBlock) {
          return <pre>{children}</pre>
        }

        const languageMatch = codeBlock.className.match(/language-([a-zA-Z0-9_+-]+)/)
        const language = languageMatch ? languageMatch[1] : ''
        const normalizedLang = normalizeMarkdownCodeLanguage(language)

        if (normalizedLang === 'mermaid') {
          return <MermaidRenderer chart={codeBlock.raw} />
        }

        return (
          <CodeBlockRenderer
            language={language}
            code={codeBlock.raw}
            deferHighlighting={deferCodeHighlighting}
            manualHighlighting={manualCodeHighlighting}
          />
        )
      },
      code: ({ children }: any) => {
        return <InlineCode>{toMarkdownCodeText(children)}</InlineCode>
      },
      span: ({ className: spanClassName, children, ...props }: any) => {
        const classes = String(spanClassName || '')
        const isMathDisplay = classes.includes('katex-display')

        if (isMathDisplay) {
          return (
            <span
              className={clsx(
                MARKDOWN_CLASS_HOOKS.mathBlock,
                'my-3 block w-full overflow-x-auto rounded-xl border border-ide-border/60 px-4 py-3 text-ide-text',
                spanClassName
              )}
              {...props}
            >
              {children}
            </span>
          )
        }

        return <span className={spanClassName} {...props}>{children}</span>
      },
      table: ({ className: tableClassName, children, ...props }: any) => (
        <MarkdownTableFrame>
          <table className={clsx(MARKDOWN_CLASS_HOOKS.table, MARKDOWN_TABLE_CLASS, tableClassName)} {...props}>
            {children}
          </table>
        </MarkdownTableFrame>
      ),
      thead: ({ className: theadClassName, children, ...props }: any) => (
        <thead className={clsx(MARKDOWN_CLASS_HOOKS.tableHead, MARKDOWN_TABLE_HEAD_CLASS, theadClassName)} {...props}>
          {children}
        </thead>
      ),
      tbody: ({ className: tbodyClassName, children, ...props }: any) => (
        <tbody className={clsx(MARKDOWN_CLASS_HOOKS.tableBody, MARKDOWN_TABLE_BODY_CLASS, tbodyClassName)} {...props}>
          {children}
        </tbody>
      ),
      tr: ({ className: trClassName, children, ...props }: any) => (
        <tr className={clsx(MARKDOWN_CLASS_HOOKS.tableRow, MARKDOWN_TABLE_ROW_CLASS, trClassName)} {...props}>
          {children}
        </tr>
      ),
      th: ({ align, className: thClassName, children, ...props }: any) => (
        <th className={clsx(MARKDOWN_CLASS_HOOKS.tableHeader, MARKDOWN_TABLE_HEADER_CLASS, getMarkdownTableAlignClass(align), thClassName)} align={align} {...props}>
          {children}
        </th>
      ),
      td: ({ align, className: tdClassName, children, ...props }: any) => (
        <td className={clsx(MARKDOWN_CLASS_HOOKS.tableCell, MARKDOWN_TABLE_CELL_CLASS, getMarkdownTableAlignClass(align), tdClassName)} align={align} {...props}>
          {children}
        </td>
      ),
      hr: ({ className: hrClassName, ...props }: any) => (
        <hr className={clsx(MARKDOWN_CLASS_HOOKS.hr, 'my-5 border-0 border-t border-ide-border/80 sm:my-8', hrClassName)} {...props} />
      ),
      ul: ({ className: ulClassName, children, ...props }: any) => (
        <ul className={clsx(MARKDOWN_CLASS_HOOKS.ul, 'my-2 ml-6 list-outside list-disc space-y-1 marker:text-ide-accent', ulClassName)} {...props}>
          {children}
        </ul>
      ),
      ol: ({ className: olClassName, children, ...props }: any) => (
        <ol className={clsx(MARKDOWN_CLASS_HOOKS.ol, 'my-2 ml-6 list-outside list-decimal space-y-1 marker:text-ide-muted', olClassName)} {...props}>
          {children}
        </ol>
      ),
      li: ({ className: liClassName, children, ...props }: any) => (
        <li className={clsx(MARKDOWN_CLASS_HOOKS.li, 'text-ide-text leading-relaxed', liClassName)} {...props}>
          {children}
        </li>
      ),
      blockquote: ({ className: blockquoteClassName, children, ...props }: any) => {
        const classes = String(blockquoteClassName || '')
        const alertType = classes.includes('markdown-alert-note')
          ? 'note'
          : classes.includes('markdown-alert-tip')
            ? 'tip'
            : classes.includes('markdown-alert-important')
              ? 'important'
              : classes.includes('markdown-alert-warning')
                ? 'warning'
                : classes.includes('markdown-alert-caution')
                  ? 'caution'
                  : null

        if (classes.includes('markdown-alert')) {
          return (
            <blockquote
              className={clsx(
                MARKDOWN_CLASS_HOOKS.blockquote,
                'my-2 rounded-lg border px-3 py-2 text-sm text-ide-text',
                alertType === 'note' && 'border-sky-500/40 bg-sky-500/10',
                alertType === 'tip' && 'border-emerald-500/40 bg-emerald-500/10',
                alertType === 'important' && 'border-violet-500/40 bg-violet-500/10',
                alertType === 'warning' && 'border-amber-500/50 bg-amber-500/10',
                alertType === 'caution' && 'border-rose-500/50 bg-rose-500/10',
              )}
              {...props}
            >
              {children}
            </blockquote>
          )
        }

        return (
          <blockquote className={clsx(MARKDOWN_CLASS_HOOKS.blockquote, 'my-2 border-l-2 border-ide-accent pl-3 text-ide-muted', blockquoteClassName)} {...props}>
            {children}
          </blockquote>
        )
      },
      dl: ({ className: dlClassName, children, ...props }: any) => (
        <dl className={clsx('my-3 rounded-lg border border-ide-border/70 p-3', dlClassName)} {...props}>
          {children}
        </dl>
      ),
      dt: ({ className: dtClassName, children, ...props }: any) => (
        <dt className={clsx('mt-2 first:mt-0 font-semibold text-ide-text', dtClassName)} {...props}>
          {children}
        </dt>
      ),
      dd: ({ className: ddClassName, children, ...props }: any) => (
        <dd className={clsx('ml-4 mt-1 leading-relaxed text-ide-muted', ddClassName)} {...props}>
          {children}
        </dd>
      ),
      kbd: ({ className: kbdClassName, children, ...props }: any) => (
        <kbd
          className={clsx(
            'mx-0.5 rounded border border-ide-border bg-ide-panel px-1.5 py-0.5 text-[0.8em] font-mono text-ide-text',
            kbdClassName
          )}
          {...props}
        >
          {children}
        </kbd>
      ),
      sup: ({ className: supClassName, children, ...props }: any) => (
        <sup className={clsx('align-super text-[0.78em] text-ide-accent', supClassName)} {...props}>
          {children}
        </sup>
      ),
      sub: ({ className: subClassName, children, ...props }: any) => (
        <sub className={clsx('align-sub text-[0.78em] text-ide-muted', subClassName)} {...props}>
          {children}
        </sub>
      ),
      input: ({ type, checked, ...props }: any) => {
        if (type === 'checkbox') {
          return (
            <input
              type="checkbox"
              checked={Boolean(checked)}
              disabled
              className={clsx(MARKDOWN_CLASS_HOOKS.checkbox, 'mr-2 h-3.5 w-3.5 rounded border-ide-border bg-ide-bg accent-ide-accent')}
              {...props}
            />
          )
        }
        return <input type={type} {...props} />
      },
      div: ({ className: divClassName, children, ...props }: any) => {
        const classes = String(divClassName || '')
        if (classes.includes('markdown-alert')) {
          return (
            <div
              className={clsx(
                MARKDOWN_CLASS_HOOKS.blockquote,
                'my-2 rounded-lg border px-3 py-2 text-sm text-ide-text',
                classes.includes('markdown-alert-note') && 'border-sky-500/40 bg-sky-500/10',
                classes.includes('markdown-alert-tip') && 'border-emerald-500/40 bg-emerald-500/10',
                classes.includes('markdown-alert-important') && 'border-violet-500/40 bg-violet-500/10',
                classes.includes('markdown-alert-warning') && 'border-amber-500/50 bg-amber-500/10',
                classes.includes('markdown-alert-caution') && 'border-rose-500/50 bg-rose-500/10'
              )}
              {...props}
            >
              {children}
            </div>
          )
        }

        return <div className={divClassName} {...props}>{children}</div>
      },
      p: ({ className: paragraphClassName, children, ...props }: any) => {
        const classes = String(paragraphClassName || '')
        const paragraphChildren = React.Children.toArray(children)
        const isStandaloneMathParagraph = paragraphChildren.length === 1
          && paragraphChildren.every((child) => {
            if (!React.isValidElement(child)) return false
            const childProps = child.props as { className?: string }
            return String(childProps.className || '').includes('katex')
          })
        if (classes.includes('markdown-alert-title')) {
          return (
            <p className="mb-1 font-semibold tracking-wide text-ide-text">
              {children}
            </p>
          )
        }

        return (
          <p
            className={clsx(
              MARKDOWN_CLASS_HOOKS.p,
              isStandaloneMathParagraph && MARKDOWN_CLASS_HOOKS.mathBlock,
              'mt-1 mb-2 last:mb-0 leading-relaxed text-ide-text',
              paragraphClassName
            )}
            {...props}
          >
            {keepImageReferencePunctuationTogether(children)}
          </p>
        )
      },
      'kait-citation-strip': ({ node: _node, ...props }: any) => {
        const urls = decodeCarouselUrlsAttr((props as any)['data-urls'] ?? (props as any).dataUrls)
        if (!urls.length) return null
        return <CitationStrip urls={urls} />
      },
      'kait-image-carousel': ({ node: _node, ...props }: any) => {
        const urls = decodeCarouselUrlsAttr((props as any)['data-urls'] ?? (props as any).dataUrls)
        if (!urls.length) return null
        return <ImageUrlCarousel urls={urls} />
      },
    }

    return components
  }, [deferCodeHighlighting, manualCodeHighlighting])

  return (
    <div className={clsx(MARKDOWN_CLASS_HOOKS.root, 'w-full break-words', className)} onClickCapture={handleMarkdownFragmentClick}>
      <runtime.ReactMarkdown
        remarkPlugins={runtime.remarkPlugins}
        rehypePlugins={runtime.rehypePlugins}
        skipHtml={!runtime.allowRawHtml}
        components={markdownComponents}
        urlTransform={transformMarkdownUrl}
      >
        {preprocessedSource}
      </runtime.ReactMarkdown>

      {showLinkCards && <SourcesCarousel urls={collectedUrls} />}
    </div>
  )
}

function LegacyMarkdownRenderer({
  content,
  className = '',
  showLinkCards = true,
  deferCodeHighlighting = false,
  manualCodeHighlighting = false,
}: MarkdownRendererProps) {
  const markdownSource = useMemo(() => toMarkdownString(content), [content])
  const normalizedMarkdownSource = useMemo(
    () => stripMessageBreakLines(preprocessLocalAssetReferences(markdownSource)),
    [markdownSource]
  )
  const preprocessedSource = useMemo(
    () => preprocessCitationStripBlocks(preprocessInlineCitationLinks(normalizedMarkdownSource)),
    [normalizedMarkdownSource]
  )

  const parseResult = useMemo(() => {
    return markdownParserInstance.parse(preprocessedSource, { deferCodeHighlighting, manualCodeHighlighting })
  }, [deferCodeHighlighting, manualCodeHighlighting, preprocessedSource])

  const { elements: renderedContent, urls: collectedUrls } = parseResult

  return (
    <div className={clsx(MARKDOWN_CLASS_HOOKS.root, 'w-full break-words', className)} onClickCapture={handleMarkdownFragmentClick}>
      {Array.isArray(renderedContent)
        ? renderedContent.map((element, index) =>
          React.isValidElement(element)
            ? React.cloneElement(element, { key: element.key || index })
            : element
        )
        : renderedContent}

      {showLinkCards && <SourcesCarousel urls={collectedUrls} />}
    </div>
  )
}

function MarkdownBaseRenderer({
  runtime,
  ...props
}: MarkdownRendererProps & { runtime: RemarkRuntime | null | undefined }) {
  return runtime ? (
    <RemarkPipelineRenderer {...props} runtime={runtime} />
  ) : (
    <LegacyMarkdownRenderer {...props} />
  )
}

function SemanticMarkdownSectionsRenderer({
  baseProps,
  className,
  runtime,
  segments,
  semanticSectionDepth,
}: {
  baseProps: MarkdownRendererProps
  className?: string
  runtime: RemarkRuntime | null | undefined
  segments: SemanticMarkdownSegment[]
  semanticSectionDepth: number
}) {
  return (
    <div className={clsx(MARKDOWN_CLASS_HOOKS.root, 'w-full break-words', className)}>
      {segments.map((segment, index) => {
        if (segment.kind === 'message-break') {
          // Studio is a document surface, not a messenger: the boundary becomes a light rule so the
          // reader sees where one utterance ended, without pretending this is a chat bubble. The
          // messenger surface renders the same fact as a separate bubble, and a voice surface as a
          // pause — the boundary is shared, the drawing is not.
          return (
            <div
              key={`message-break-${index}`}
              className={clsx(MARKDOWN_CLASS_HOOKS.messageBreak, 'my-3 flex items-center gap-2')}
              role="separator"
              aria-label="Message break"
            >
              <span className="h-px flex-1 bg-ide-border/40" />
            </div>
          )
        }

        if (segment.kind === 'text') {
          return (
            <MarkdownBaseRenderer
              key={`semantic-text-${index}`}
              {...baseProps}
              content={segment.content}
              className=""
              disableSemanticSections
              runtime={runtime}
            />
          )
        }

        if (segment.kind === 'response-login') {
          return <CodeBlockRenderer key={`response-login-${index}`} language="kait-login" code={segment.content} responseLoginDeclaration />
        }
        if (segment.kind === 'rich-media') {
          return <CodeBlockRenderer key={`rich-media-${index}`} language={RICH_MEDIA_LANGUAGE} code={segment.content} deferHighlighting={baseProps.deferCodeHighlighting} />
        }

        return (
          <SemanticMarkdownSectionShell
            key={`semantic-section-${segment.tagName}-${index}`}
            segment={segment}
          >
            <MarkdownRenderer
              {...baseProps}
              content={segment.content}
              className=""
              showLinkCards={false}
              semanticSectionDepth={semanticSectionDepth + 1}
            />
          </SemanticMarkdownSectionShell>
        )
      })}
    </div>
  )
}

function MarkdownRenderer(props: MarkdownRendererProps) {
  const { className, disableCustomProfile = false } = props
  const [runtime, setRuntime] = useState<RemarkRuntime | null | undefined>(cachedRemarkRuntime)
  const activeProfileId = useMarkdownCustomProfileStore((state) => state.activeProfileId)
  const profiles = useMarkdownCustomProfileStore((state) => state.profiles)
  const activeProfile = useMemo(
    () => disableCustomProfile
      ? null
      : profiles.find((profile) => profile.id === activeProfileId) ?? null,
    [activeProfileId, disableCustomProfile, profiles]
  )
  const mergedClassName = useMemo(
    () => clsx(className, activeProfile && getMarkdownCustomProfileScopeClass(activeProfile.id)),
    [activeProfile, className]
  )
  const fallbackText = useMemo(() => buildMarkdownRenderFallbackText(props.content), [props.content])
  const semanticSectionDepth = props.semanticSectionDepth ?? 0
  const allowResponseLogin = React.useContext(ResponseLoginMediaContext) !== null && semanticSectionDepth === 0
  const semanticSegments = useMemo(() => {
    if (props.disableSemanticSections || semanticSectionDepth >= MAX_SEMANTIC_SECTION_DEPTH) return null
    return parseSemanticMarkdownSections(toMarkdownString(props.content), allowResponseLogin, {
      streaming: props.streaming === true,
    })
  }, [props.content, props.disableSemanticSections, props.streaming, semanticSectionDepth, allowResponseLogin])
  const resetKey = useMemo(() => {
    const runtimeKey = runtime === undefined ? 'loading' : (runtime ? 'remark' : 'legacy')
    const semanticKey = semanticSegments ? `semantic:${semanticSegments.length}` : 'plain-text'
    return `${runtimeKey}|${disableCustomProfile ? 'plain' : (activeProfile?.id || 'default')}|${semanticKey}|${fallbackText}`
  }, [activeProfile?.id, disableCustomProfile, fallbackText, runtime, semanticSegments])

  useEffect(() => {
    if (!disableCustomProfile) {
      ensureMarkdownCustomProfileStyle(activeProfile)
    }
  }, [activeProfile, disableCustomProfile])

  useEffect(() => {
    if (runtime !== undefined) return

    let mounted = true
    pendingRemarkRuntimeSubscriberCount += 1
    loadRemarkRuntime()
      .then((loadedRuntime) => {
        if (mounted) setRuntime(loadedRuntime)
      })
      .catch(() => {
        if (mounted) setRuntime(null)
      })
      .finally(() => {
        pendingRemarkRuntimeSubscriberCount = Math.max(0, pendingRemarkRuntimeSubscriberCount - 1)
      })

    return () => {
      mounted = false
    }
  }, [runtime])

  return (
    <MarkdownRenderErrorBoundary
      className={mergedClassName}
      fallbackText={fallbackText}
      resetKey={resetKey}
    >
      {semanticSegments ? (
        <SemanticMarkdownSectionsRenderer
          baseProps={props}
          className={mergedClassName}
          runtime={runtime}
          segments={semanticSegments}
          semanticSectionDepth={semanticSectionDepth}
        />
      ) : runtime === undefined ? (
        <LegacyMarkdownRenderer {...props} content={fallbackText} className={mergedClassName} showLinkCards={false} />
      ) : runtime ? (
        <RemarkPipelineRenderer {...props} className={mergedClassName} runtime={runtime} />
      ) : (
        <LegacyMarkdownRenderer {...props} className={mergedClassName} />
      )}
    </MarkdownRenderErrorBoundary>
  )
}
export default memo(MarkdownRenderer)
