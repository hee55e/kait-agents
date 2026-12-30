import type { CSSProperties } from 'react'
import { getLiveMarkdownLineMetric } from './liveMarkdownLineMetrics'
import {
  buildLiveEditorSharedStyle,
  LIVE_EDITOR_HORIZONTAL_PADDING_PX,
  LIVE_EDITOR_VERTICAL_PADDING_PX,
} from './liveMarkdownMetrics'
import type { LiveMarkdownLineMetric, MarkdownLivePreviewLine } from './liveMarkdownTypes'

export const LIVE_EDITOR_SHARED_TEXT_STYLE = buildLiveEditorSharedStyle()
export const LIVE_MARKDOWN_OVERLAY_TRAILING_SPACER_HEIGHT_PX = LIVE_EDITOR_VERTICAL_PADDING_PX

const LIVE_EDITOR_OVERLAY_PADDING_STYLE_BY_SCROLL_END_PADDING = new Map<number, CSSProperties>()
const PREVIEW_LINE_STYLE_BY_SIGNATURE = new Map<string, CSSProperties>()

export function getLiveEditorOverlayPaddingStyle(scrollEndPaddingPx: number): CSSProperties {
  const cached = LIVE_EDITOR_OVERLAY_PADDING_STYLE_BY_SCROLL_END_PADDING.get(scrollEndPaddingPx)
  if (cached) return cached

  const style = {
    paddingTop: `${LIVE_EDITOR_VERTICAL_PADDING_PX}px`,
    paddingLeft: `${LIVE_EDITOR_HORIZONTAL_PADDING_PX}px`,
    paddingRight: `${LIVE_EDITOR_HORIZONTAL_PADDING_PX}px`,
    paddingBottom: `${LIVE_EDITOR_VERTICAL_PADDING_PX + scrollEndPaddingPx}px`,
    boxSizing: 'border-box',
  } satisfies CSSProperties
  LIVE_EDITOR_OVERLAY_PADDING_STYLE_BY_SCROLL_END_PADDING.set(scrollEndPaddingPx, style)
  return style
}

function getPreviewLineStyleSignature(line: MarkdownLivePreviewLine, metric: LiveMarkdownLineMetric): string {
  const fontWeight = line.kind === 'heading'
    ? line.depth && line.depth <= 2 ? 760 : 700
    : 'normal'
  return [metric.caretHeightPx, metric.fontSizePx, metric.lineHeightPx, metric.minHeightPx, fontWeight].join('|')
}

export function buildPreviewLineStyle(line: MarkdownLivePreviewLine): CSSProperties {
  const metric = line.lineMetric ?? getLiveMarkdownLineMetric(line)
  const signature = getPreviewLineStyleSignature(line, metric)
  const cached = PREVIEW_LINE_STYLE_BY_SIGNATURE.get(signature)
  if (cached) return cached

  const style = {
    ...LIVE_EDITOR_SHARED_TEXT_STYLE,
    '--md-live-caret-font-size': `${metric.fontSizePx}px`,
    '--md-live-caret-height': `${metric.caretHeightPx}px`,
    fontSize: `${metric.fontSizePx}px`,
    fontWeight: line.kind === 'heading'
      ? line.depth && line.depth <= 2 ? 760 : 700
      : undefined,
    lineHeight: `${metric.lineHeightPx}px`,
    minHeight: `${metric.minHeightPx}px`,
  } as CSSProperties
  PREVIEW_LINE_STYLE_BY_SIGNATURE.set(signature, style)
  return style
}

export function getPreviewLineStyle(line: MarkdownLivePreviewLine): CSSProperties {
  return buildPreviewLineStyle(line)
}

export function getPreviewLineClassName(line: MarkdownLivePreviewLine): string {
  const base = 'md-live-preview-line relative whitespace-pre-wrap break-words'
  const metricClass = line.lineMetric?.cssClassName ? ` ${line.lineMetric.cssClassName}` : ''
  const activeClass = line.active ? ' md-live-preview-line-active' : ''

  let compatClass = ''
  if (line.kind === 'heading') {
    const level = line.depth ?? 1
    compatClass = ` markdown-heading markdown-h${level}`
  } else if (line.kind === 'paragraph') {
    compatClass = ' markdown-p'
  } else if (line.kind === 'blockquote' || line.kind === 'callout') {
    compatClass = ' markdown-blockquote'
  } else if (line.kind === 'code' || line.kind === 'code-fence' || line.kind === 'frontmatter' || line.kind === 'footnote-definition' || line.kind === 'reference-definition') {
    compatClass = ' markdown-code'
  } else if (line.kind === 'rule') {
    compatClass = ' markdown-hr'
  } else if (line.kind === 'task') {
    compatClass = ' markdown-task-item'
  } else if (line.kind === 'bullet' || line.kind === 'ordered') {
    compatClass = ' markdown-li'
  }

  const baseWithCompat = `${base}${compatClass}`
  if (line.kind === 'heading') return `${baseWithCompat}${activeClass} md-live-heading-line${metricClass}`
  if (line.kind === 'task') return `${baseWithCompat}${activeClass} md-live-task-line`
  if (line.kind === 'bullet') return `${baseWithCompat}${activeClass} md-live-bullet-line`
  if (line.kind === 'ordered') return `${baseWithCompat}${activeClass} md-live-ordered-line`
  if (line.kind === 'blockquote' || line.kind === 'callout') return `${baseWithCompat}${activeClass} md-live-blockquote-line`
  if (line.kind === 'code' || line.kind === 'code-fence' || line.kind === 'html') return `${baseWithCompat}${activeClass} md-live-code-line`
  if (line.kind === 'math') return `${baseWithCompat}${activeClass} md-live-math-line`
  if (line.kind === 'table-header') return `${baseWithCompat}${activeClass} md-live-table-header-line${metricClass}`
  if (line.kind === 'table-separator') return `${baseWithCompat}${activeClass} md-live-table-separator-line${metricClass}`
  if (line.kind === 'table-row') return `${baseWithCompat}${activeClass} md-live-table-row-line${metricClass}`
  if (line.kind === 'rule') return `${baseWithCompat}${activeClass} md-live-rule-line`
  if (line.kind === 'frontmatter' || line.kind === 'footnote-definition' || line.kind === 'reference-definition') return `${baseWithCompat}${activeClass} md-live-code-line`
  if (line.kind === 'empty') return `${baseWithCompat}${activeClass} md-live-empty-line${metricClass}`
  return `${baseWithCompat}${activeClass} md-live-paragraph-line`
}
