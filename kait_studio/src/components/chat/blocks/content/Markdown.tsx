/**
 * Markdown - Content block with markdown rendering
 *
 * Features:
 * - Rich markdown with syntax highlighting
 * - Streaming cursor when actively receiving
 */
import { memo } from 'react'
import MarkdownRenderer from '../../../common/MarkdownRenderer'

export interface UrlCitationAnnotation {
  type?: string
  url?: string
  title?: string
  start_index?: number
  end_index?: number
  [key: string]: unknown
}

/** Content block data */
export interface ContentBlock {
  content?: string
  annotations?: UrlCitationAnnotation[]
  [key: string]: unknown
}

function escapeMarkdownTitle(value: string): string {
  return value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')
}

function citationMarker(index: number): string {
  return `cite:${index}`
}

function citationMarkdown(index: number, citation: UrlCitationAnnotation): string {
  const title = typeof citation.title === 'string' && citation.title.trim()
    ? ` "${escapeMarkdownTitle(citation.title.trim())}"`
    : ''
  return `[${citationMarker(index)}](${citation.url}${title})`
}

function isCitationMarkdown(value: string): boolean {
  return /^\[\[\d+\]\]\(\s*<?https?:\/\//i.test(value.trim())
}

function normalizeUrlCitationAnnotations(
  content: string,
  annotations: UrlCitationAnnotation[] | undefined
): Array<Required<Pick<UrlCitationAnnotation, 'url' | 'start_index' | 'end_index'>> & UrlCitationAnnotation> {
  if (!Array.isArray(annotations) || annotations.length === 0) return []

  const normalized: Array<Required<Pick<UrlCitationAnnotation, 'url' | 'start_index' | 'end_index'>> & UrlCitationAnnotation> = []
  let lastEnd = -1

  annotations
    .filter((annotation) => annotation?.type === 'url_citation')
    .sort((left, right) => (left.start_index ?? 0) - (right.start_index ?? 0))
    .forEach((annotation) => {
      const start = annotation.start_index
      const end = annotation.end_index
      const url = typeof annotation.url === 'string' ? annotation.url.trim() : ''
      if (!url || typeof start !== 'number' || typeof end !== 'number') return
      if (!Number.isFinite(start) || !Number.isFinite(end)) return
      if (start < 0 || end <= start || end > content.length) return
      if (start < lastEnd) return
      normalized.push({
        ...annotation,
        url,
        start_index: start,
        end_index: end,
      })
      lastEnd = end
    })

  return normalized
}

function contentWithInlineCitations(block: ContentBlock): string {
  const content = block.content || ''
  const citations = normalizeUrlCitationAnnotations(content, block.annotations)
  if (citations.length === 0) return content

  let cursor = 0
  let rendered = ''
  citations.forEach((citation, citationIndex) => {
    const start = citation.start_index
    const end = citation.end_index
    rendered += content.slice(cursor, start)
    const citedText = content.slice(start, end)
    rendered += isCitationMarkdown(citedText)
      ? citedText
      : `${citedText}${citationMarkdown(citationIndex + 1, citation)}`
    cursor = end
  })
  rendered += content.slice(cursor)
  return rendered
}

/** Component props */
export interface MarkdownProps {
  block: ContentBlock
  isLast?: boolean
  isStreaming?: boolean
}

function Markdown({ block, isLast, isStreaming }: MarkdownProps) {
  const isActive = isLast && isStreaming

  return (
    <div
      className={isActive ? 'chat-streaming-markdown chat-streaming-markdown--active py-1' : 'chat-streaming-markdown py-1'}
      data-streaming={isActive ? 'true' : undefined}
    >
      <MarkdownRenderer
        content={contentWithInlineCitations(block)}
        className="text-sm"
        deferCodeHighlighting={isActive}
        manualCodeHighlighting
      />
    </div>
  )
}

export default memo(Markdown, (prev, next) => (
  prev.block === next.block &&
  prev.isLast === next.isLast &&
  prev.isStreaming === next.isStreaming
))
