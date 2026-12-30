import {
  getMarkdownTableLineInfo,
  parseMarkdownTable,
  parseMarkdownTableRow,
} from '../parser/blockStructures'
import type { LiveMarkdownLineSelectionRange, LiveMarkdownSelectionRange, MarkdownLivePreviewLine } from './liveMarkdownTypes'
import { getLiveMarkdownLineMetric } from './liveMarkdownLineMetrics'
import { renderLiveCollapsedBlockSourceHtml } from './liveMarkdownBlockProjection'
import { renderLiveTableBlockHtml, renderLiveTableLineHtml } from './liveMarkdownTableHtml'
function getTableEndOffset(lines: string[], startIndex: number, endIndex: number, lineOffset: number): number {
  let tableEndOffset = lineOffset
  for (let tableLineIndex = startIndex; tableLineIndex < endIndex; tableLineIndex += 1) {
    tableEndOffset += lines[tableLineIndex]?.length ?? 0
    if (tableLineIndex < endIndex - 1) tableEndOffset += 1
  }
  return tableEndOffset
}

function hasTableSourceEditing(
  lineOffset: number,
  tableEndOffset: number,
  caretOffset: number | null,
  selectionRange: LiveMarkdownSelectionRange | null,
): boolean {
  const selectionStart = selectionRange ? Math.min(selectionRange.from, selectionRange.to) : null
  const selectionEnd = selectionRange ? Math.max(selectionRange.from, selectionRange.to) : null
  return (caretOffset !== null && caretOffset >= lineOffset && caretOffset <= tableEndOffset)
    || (selectionStart !== null && selectionEnd !== null && selectionStart <= tableEndOffset && selectionEnd >= lineOffset)
}

function makeCollapsedTableSourceLine(line: string, lines: string[], index: number): MarkdownLivePreviewLine {
  const tableLineInfo = getMarkdownTableLineInfo(lines, index)
  const previewLine: MarkdownLivePreviewLine = {
    active: false,
    html: renderLiveCollapsedBlockSourceHtml(line),
    kind: tableLineInfo?.kind ?? 'table-row',
  }
  const lineMetric = getLiveMarkdownLineMetric(previewLine)
  previewLine.lineMetric = {
    ...lineMetric,
    caretHeightPx: 0,
    cssClassName: 'md-live-table-source-collapsed',
    lineHeightPx: 0,
    minHeightPx: 0,
  }
  return previewLine
}

export interface LiveTableProjectionContext {
  active: boolean
  caretOffset: number | null
  index: number
  caretColumn: number | null
  isSourceEditingLine: boolean
  line: string
  lineOffset: number
  lineSelectionRange?: LiveMarkdownLineSelectionRange
  lines: string[]
  rendered: MarkdownLivePreviewLine[]
  selectionRange: LiveMarkdownSelectionRange | null
}

export interface LiveTableProjectionResult {
  consumedUntilIndex: number
  lineOffset: number
}

export function projectLiveTable(ctx: LiveTableProjectionContext): LiveTableProjectionResult | null {
  const table = parseMarkdownTable(ctx.lines, ctx.index)
  if (table) {
    const tableEndOffset = getTableEndOffset(ctx.lines, ctx.index, table.endIndex, ctx.lineOffset)
    if (!hasTableSourceEditing(ctx.lineOffset, tableEndOffset, ctx.caretOffset, ctx.selectionRange)) {
      const rowCount = Math.max(1, table.rows.length + 1)
      const minTableHeightPx = 12 + rowCount * 34
      const previewLine: MarkdownLivePreviewLine = {
        active: ctx.active,
        html: renderLiveTableBlockHtml(table, ctx.lines.slice(ctx.index, table.endIndex).join('\n')),
        kind: 'table-header',
      }
      const lineMetric = getLiveMarkdownLineMetric(previewLine)
      previewLine.lineMetric = {
        ...lineMetric,
        caretHeightPx: 0,
        cssClassName: 'md-live-table-block-line',
        minHeightPx: Math.max(lineMetric.lineHeightPx * rowCount, minTableHeightPx),
      }
      ctx.rendered.push(previewLine)

      let nextLineOffset = ctx.lineOffset + ctx.line.length + 1
      for (let collapsedIndex = ctx.index + 1; collapsedIndex < table.endIndex; collapsedIndex += 1) {
        const collapsedLine = ctx.lines[collapsedIndex] ?? ''
        ctx.rendered.push(makeCollapsedTableSourceLine(collapsedLine, ctx.lines, collapsedIndex))
        nextLineOffset += collapsedLine.length + 1
      }

      return { consumedUntilIndex: table.endIndex - 1, lineOffset: nextLineOffset }
    }
  }

  const tableLine = getMarkdownTableLineInfo(ctx.lines, ctx.index)
  if (!tableLine) return null

  const previewLine: MarkdownLivePreviewLine = {
    active: ctx.active,
    html: renderLiveTableLineHtml(tableLine, ctx.line, {
      caretColumn: ctx.caretColumn,
      selectionRange: ctx.lineSelectionRange,
      sourceEditing: ctx.isSourceEditingLine,
    }),
    kind: tableLine.kind,
  }
  if (ctx.lineSelectionRange) previewLine.selectionRange = ctx.lineSelectionRange
  const lineMetric = getLiveMarkdownLineMetric(previewLine)
  const nextLine = ctx.lines[ctx.index + 1]
  const isLastTableRow = tableLine.kind !== 'table-separator'
    && (nextLine === undefined || !parseMarkdownTableRow(nextLine))
  if (tableLine.kind === 'table-separator' && !ctx.isSourceEditingLine) {
    previewLine.lineMetric = {
      ...lineMetric,
      caretHeightPx: 0,
      cssClassName: 'md-live-table-separator-collapsed',
      lineHeightPx: 0,
      minHeightPx: 0,
    }
  } else if (isLastTableRow) {
    // Marks the visually last per-line editing row so the grid frame rounds its
    // bottom corners. Replaces a `:last-of-type` CSS rule that never matched
    // (the overlay's trailing spacer div is the real last-of-type sibling).
    previewLine.lineMetric = { ...lineMetric, cssClassName: 'md-live-table-row-line-last' }
  } else {
    previewLine.lineMetric = lineMetric
  }
  ctx.rendered.push(previewLine)
  return { consumedUntilIndex: ctx.index, lineOffset: ctx.lineOffset + ctx.line.length + 1 }
}
