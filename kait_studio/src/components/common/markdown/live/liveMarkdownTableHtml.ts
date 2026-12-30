import type { MarkdownAlignment, MarkdownTableLineInfo } from '../parser/blockStructures'
import type { MarkdownTableCellDescriptor, TableParseResult } from '../runtimeTypes'
import type { LiveMarkdownLineSelectionRange } from './liveMarkdownTypes'
import {
  convertInlineMarkdownToHtml,
  escapeHtml,
  injectLiveCaretMarkerHtml,
  LIVE_CARET_MARKER,
  LIVE_CARET_PLACEHOLDER,
  renderLiveSyntaxGhost,
} from './liveMarkdownInlineProjection'
import { insertLiveSelectionMarkers } from './liveMarkdownSelectionProjection'

type LiveTableCellRole = 'body' | 'header'

type LiveTableRowKind = MarkdownTableLineInfo['kind']

const MIN_TABLE_COLUMN_WIDTH_REM = 5.75

interface LiveTableLineRenderOptions {
  caretColumn?: number | null
  selectionRange?: LiveMarkdownLineSelectionRange
  sourceEditing?: boolean
}

function getTableAlignmentClass(alignment: MarkdownAlignment | undefined): string {
  if (alignment === 'center') return 'md-live-table-cell-align-center'
  if (alignment === 'right') return 'md-live-table-cell-align-right'
  return 'md-live-table-cell-align-left'
}

function getTableAlignmentValue(alignment: MarkdownAlignment | undefined): string {
  if (alignment === 'center') return 'center'
  if (alignment === 'right') return 'right'
  return 'left'
}

function getColumnCount(cells: readonly unknown[] = [], alignments: readonly unknown[] = [], explicitCount?: number): number {
  return Math.max(explicitCount ?? 0, cells.length, alignments.length, 1)
}

function createFallbackCellDescriptor(index: number): MarkdownTableCellDescriptor {
  return {
    endColumn: index,
    raw: '',
    startColumn: index,
    text: '',
    textEndColumn: index,
    textStartColumn: index,
  }
}

function normalizeDescriptorCells(
  cells: readonly MarkdownTableCellDescriptor[],
  columnCount: number,
): MarkdownTableCellDescriptor[] {
  return Array.from({ length: columnCount }, (_, index) => cells[index] ?? createFallbackCellDescriptor(index))
}

function normalizeTextCells(cells: readonly string[], columnCount: number): string[] {
  return Array.from({ length: columnCount }, (_, index) => cells[index] ?? '')
}

function renderCellBodyHtml(cellText: string): string {
  return convertInlineMarkdownToHtml(cellText || '') || '&nbsp;'
}

function renderColumnGroupHtml(columnCount: number): string {
  return `<colgroup>${Array.from({ length: columnCount }, (_column, index) => (
    `<col class="md-live-table-col" data-md-live-table-col="${index}" style="min-width:${MIN_TABLE_COLUMN_WIDTH_REM}rem" />`
  )).join('')}</colgroup>`
}

function renderTableCellDataAttributes(cell: MarkdownTableCellDescriptor, index: number): string {
  return [
    `data-md-live-table-cell="${index}"`,
    `data-md-live-table-cell-start="${cell.startColumn}"`,
    `data-md-live-table-cell-end="${cell.endColumn}"`,
    `data-md-live-table-text-start="${cell.textStartColumn}"`,
    `data-md-live-table-text-end="${cell.textEndColumn}"`,
  ].join(' ')
}

function renderTableElementCellHtml(
  cell: MarkdownTableCellDescriptor,
  alignment: MarkdownAlignment | undefined,
  role: LiveTableCellRole,
  index: number,
): string {
  const tag = role === 'header' ? 'th' : 'td'
  const scope = role === 'header' ? ' scope="col"' : ''
  const className = [
    'md-live-table-cell',
    role === 'header' ? 'md-live-table-cell-header' : 'md-live-table-cell-body',
    getTableAlignmentClass(alignment),
  ].join(' ')
  const bodyHtml = renderCellBodyHtml(cell.text)
  const innerHtml = role === 'header'
    ? `<strong class="md-live-table-cell-label">${bodyHtml}</strong>`
    : `<span class="md-live-table-cell-label">${bodyHtml}</span>`

  return `<${tag}${scope} class="${className}" align="${getTableAlignmentValue(alignment)}" ${renderTableCellDataAttributes(cell, index)}>${innerHtml}</${tag}>`
}

function renderTableElementRowHtml({
  alignments,
  cells,
  kind,
  role,
  rowIndex,
  sourceLineIndex,
}: {
  alignments: readonly MarkdownAlignment[]
  cells: readonly MarkdownTableCellDescriptor[]
  kind: Exclude<LiveTableRowKind, 'table-separator'>
  role: LiveTableCellRole
  rowIndex: number
  sourceLineIndex: number
}): string {
  const columnCount = getColumnCount(cells, alignments)
  const normalizedCells = normalizeDescriptorCells(cells, columnCount)
  const cellHtml = normalizedCells.map((cell, index) => renderTableElementCellHtml(cell, alignments[index], role, index)).join('')
  const className = [
    'md-live-table-row',
    role === 'header' ? 'md-live-table-row-header' : 'md-live-table-row-body',
  ].join(' ')

  return `<tr class="${className}" data-md-live-table="${escapeHtml(kind)}" data-md-live-table-row-index="${rowIndex}" data-md-live-table-source-line="${sourceLineIndex}">${cellHtml}</tr>`
}

function renderLineCellHtml(
  cell: string,
  alignment: MarkdownAlignment | undefined,
  role: LiveTableCellRole,
  index: number,
): string {
  const tag = role === 'header' ? 'strong' : 'span'
  const className = [
    'md-live-table-cell',
    role === 'header' ? 'md-live-table-cell-header' : 'md-live-table-cell-body',
    getTableAlignmentClass(alignment),
  ].join(' ')
  const bodyHtml = renderCellBodyHtml(cell)
  return `<${tag} class="${className}" data-md-live-table-cell="${index}"><span class="md-live-table-cell-label">${bodyHtml}</span></${tag}>`
}

function renderLineSeparatorCellHtml(alignment: MarkdownAlignment | undefined, index: number): string {
  return `<span class="md-live-table-separator-cell ${getTableAlignmentClass(alignment)}" data-md-live-table-cell="${index}" aria-hidden="true"></span>`
}

function getSegmentSelectionRange(
  segmentStartColumn: number,
  segmentEndColumn: number,
  selectionRange?: LiveMarkdownLineSelectionRange,
): LiveMarkdownLineSelectionRange | undefined {
  if (!selectionRange) return undefined
  const startColumn = Math.max(segmentStartColumn, selectionRange.startColumn)
  const endColumn = Math.min(segmentEndColumn, selectionRange.endColumn)
  if (startColumn >= endColumn) return undefined
  return {
    endColumn: endColumn - segmentStartColumn,
    fullLine: false,
    startColumn: startColumn - segmentStartColumn,
  }
}

function renderCaretHtml(): string {
  return injectLiveCaretMarkerHtml(LIVE_CARET_PLACEHOLDER)
}

function renderEditableSourceGhostSegment(
  rawLine: string,
  segmentStartColumn: number,
  segmentEndColumn: number,
  caretColumn: number | null,
): string {
  const segment = rawLine.slice(segmentStartColumn, segmentEndColumn)
  const caretInside = caretColumn !== null
    && caretColumn >= segmentStartColumn
    && caretColumn <= segmentEndColumn
  if (!caretInside) return renderLiveSyntaxGhost(segment)

  const caretLocalColumn = caretColumn - segmentStartColumn
  return [
    renderLiveSyntaxGhost(segment.slice(0, caretLocalColumn)),
    renderCaretHtml(),
    renderLiveSyntaxGhost(segment.slice(caretLocalColumn)),
  ].join('')
}

function insertCaretMarker(text: string, column: number | null): string {
  if (column === null) return text
  const safeColumn = Math.max(0, Math.min(column, text.length))
  return `${text.slice(0, safeColumn)}${LIVE_CARET_MARKER}${text.slice(safeColumn)}`
}

function renderEditableCellTextHtml(
  rawLine: string,
  cell: MarkdownTableCellDescriptor,
  caretColumn: number | null,
  selectionRange?: LiveMarkdownLineSelectionRange,
): string {
  const text = rawLine.slice(cell.textStartColumn, cell.textEndColumn)
  const textSelectionRange = getSegmentSelectionRange(cell.textStartColumn, cell.textEndColumn, selectionRange)
  const textCaretColumn = caretColumn !== null
    && caretColumn >= cell.textStartColumn
    && caretColumn <= cell.textEndColumn
      ? caretColumn - cell.textStartColumn
      : null
  const markedText = insertCaretMarker(insertLiveSelectionMarkers(text, textSelectionRange), textCaretColumn)
  return convertInlineMarkdownToHtml(markedText, { syntaxVisibility: 'visible' }) || '&nbsp;'
}

function renderEditableLineCellHtml({
  alignment,
  caretColumn,
  cell,
  index,
  previousTextEndColumn,
  rawLine,
  role,
  selectionRange,
  trailingSyntaxHtml = '',
}: {
  alignment: MarkdownAlignment | undefined
  caretColumn: number | null
  cell: MarkdownTableCellDescriptor
  index: number
  previousTextEndColumn: number
  rawLine: string
  role: LiveTableCellRole
  selectionRange?: LiveMarkdownLineSelectionRange
  trailingSyntaxHtml?: string
}): string {
  const tag = role === 'header' ? 'strong' : 'span'
  const className = [
    'md-live-table-cell',
    'md-live-table-cell-editing',
    role === 'header' ? 'md-live-table-cell-header' : 'md-live-table-cell-body',
    getTableAlignmentClass(alignment),
  ].join(' ')
  const sourceBeforeHtml = renderEditableSourceGhostSegment(rawLine, previousTextEndColumn, cell.textStartColumn, caretColumn)
  const bodyHtml = renderEditableCellTextHtml(rawLine, cell, caretColumn, selectionRange)
  const trailingHtml = trailingSyntaxHtml
    ? `<span class="md-live-table-cell-trailing-source">${trailingSyntaxHtml}</span>`
    : ''

  return `<${tag} class="${className}" ${renderTableCellDataAttributes(cell, index)}><span class="md-live-table-cell-label" data-md-live-table-cell-editable="true">${sourceBeforeHtml}${bodyHtml}${trailingHtml}</span></${tag}>`
}

function renderEditableLineTrailingSyntaxHtml(
  rawLine: string,
  cells: readonly MarkdownTableCellDescriptor[],
  caretColumn: number | null,
): string {
  const lastCell = cells[cells.length - 1]
  const trailingStart = lastCell?.textEndColumn ?? rawLine.length
  return renderEditableSourceGhostSegment(rawLine, trailingStart, rawLine.length, caretColumn)
}

function renderTableLineGridHtml(
  cells: readonly string[],
  alignments: readonly MarkdownAlignment[],
  kind: LiveTableRowKind,
  role: LiveTableCellRole,
  sourceRowIndex: number,
  columnCountOverride?: number,
): string {
  const columnCount = getColumnCount(cells, alignments, columnCountOverride)
  const normalizedCells = normalizeTextCells(cells, columnCount)
  const cellHtml = kind === 'table-separator'
    ? normalizedCells.map((_cell, index) => renderLineSeparatorCellHtml(alignments[index], index)).join('')
    : normalizedCells.map((cell, index) => renderLineCellHtml(cell, alignments[index], role, index)).join('')

  return `<span class="md-live-table-grid" data-md-live-table="${escapeHtml(kind)}" data-md-live-table-row-index="${sourceRowIndex}" style="--md-live-table-cols:${columnCount}">${cellHtml}</span>`
}

function renderEditableTableLineGridHtml(
  tableLine: MarkdownTableLineInfo,
  rawLine: string,
  options: LiveTableLineRenderOptions,
): string {
  const role = tableLine.kind === 'table-header' ? 'header' : 'body'
  const cellDescriptors = tableLine.cellDescriptors ?? []
  const columnCount = getColumnCount(cellDescriptors, tableLine.alignments, tableLine.columnCount)
  const normalizedCells = normalizeDescriptorCells(cellDescriptors, columnCount)
  const caretColumn = options.caretColumn ?? null
  const lastCellIndex = normalizedCells.length - 1
  // Fold the row's closing pipe syntax into the last cell instead of a separate
  // grid child. A trailing grid sibling exceeds the column count and auto-wraps
  // to a phantom second grid row, which injected an empty band under the edited
  // row. Keeping it inside the last cell preserves full source-column coverage
  // for hit-testing while keeping the row exactly one grid row tall.
  const trailingSyntaxHtml = renderEditableLineTrailingSyntaxHtml(rawLine, normalizedCells, caretColumn)
  const cellHtml = normalizedCells.map((cell, index) => renderEditableLineCellHtml({
    alignment: tableLine.alignments[index],
    caretColumn,
    cell,
    index,
    previousTextEndColumn: index === 0 ? 0 : normalizedCells[index - 1]?.textEndColumn ?? 0,
    rawLine,
    role,
    selectionRange: options.selectionRange,
    trailingSyntaxHtml: index === lastCellIndex ? trailingSyntaxHtml : '',
  })).join('')

  return `<span class="md-live-table-grid md-live-table-grid-editing" data-md-live-table="${escapeHtml(tableLine.kind)}" data-md-live-table-editing="true" data-md-live-table-row-index="${tableLine.sourceRowIndex}" style="--md-live-table-cols:${columnCount}">${cellHtml}</span>`
}

export function renderLiveTableLineHtml(
  tableLine: MarkdownTableLineInfo,
  rawLine: string,
  options: LiveTableLineRenderOptions = {},
): string {
  if (options.sourceEditing && tableLine.kind !== 'table-separator') {
    return renderEditableTableLineGridHtml(tableLine, rawLine, options)
  }

  const role = tableLine.kind === 'table-header' ? 'header' : 'body'
  // The table grid already owns the source row's visual and hit-test geometry.
  // A zero-width syntax ghost before this block-level grid still creates an
  // anonymous line box, doubling every non-editing row to roughly two lines.
  return renderTableLineGridHtml(
    tableLine.cells,
    tableLine.alignments,
    tableLine.kind,
    role,
    tableLine.sourceRowIndex,
    tableLine.columnCount,
  )
}

export function renderLiveTableBlockHtml(table: TableParseResult, rawSource: string): string {
  const columnCount = getColumnCount(table.headerCells, table.alignments, table.columnCount)
  const headerHtml = renderTableElementRowHtml({
    alignments: table.alignments,
    cells: normalizeDescriptorCells(table.headerCells, columnCount),
    kind: 'table-header',
    role: 'header',
    rowIndex: 0,
    sourceLineIndex: table.sourceStartIndex,
  })
  const bodyHtml = table.rowCells.map((row, index) => renderTableElementRowHtml({
    alignments: table.alignments,
    cells: normalizeDescriptorCells(row, columnCount),
    kind: 'table-row',
    role: 'body',
    rowIndex: index + 1,
    sourceLineIndex: table.sourceStartIndex + index + 2,
  })).join('')

  return [
    renderLiveSyntaxGhost(rawSource),
    `<div class="md-live-table-block md-live-table-wrapper md-live-table-wrapper-classic" data-md-live-table-block="true" data-md-live-table-column-count="${columnCount}" style="--md-live-table-cols:${columnCount}">`,
    '<div class="md-live-table-scroller" data-md-live-table-scroll="true">',
    '<table class="md-live-table md-live-table-real" data-md-live-table-real="true">',
    renderColumnGroupHtml(columnCount),
    `<thead class="md-live-table-head">${headerHtml}</thead>`,
    `<tbody class="md-live-table-body">${bodyHtml}</tbody>`,
    '</table>',
    '</div>',
    '</div>',
  ].join('')
}
