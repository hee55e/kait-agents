import type { MarkdownTableCellDescriptor, TableParseResult } from '../runtimeTypes'

export type MarkdownAlignment = 'left' | 'center' | 'right'

export interface ParsedDisplayMathBlock {
  latex: string
  endIndex: number
}

export interface MarkdownTableLineInfo {
  kind: 'table-header' | 'table-separator' | 'table-row'
  cells: string[]
  alignments: MarkdownAlignment[]
  cellDescriptors: MarkdownTableCellDescriptor[]
  columnCount: number
  sourceStartIndex: number
  sourceRowIndex: number
}

export function parseDelimitedMathBlock(
  lines: string[],
  startIndex: number,
  openToken: string,
  closeToken: string,
): ParsedDisplayMathBlock | null {
  const firstTrimmed = lines[startIndex]?.trim() || ''
  if (!firstTrimmed.startsWith(openToken)) return null

  const firstRemainder = firstTrimmed.slice(openToken.length)
  const closeIndexInFirstLine = firstRemainder.indexOf(closeToken)
  if (closeIndexInFirstLine >= 0) {
    return {
      latex: firstRemainder.slice(0, closeIndexInFirstLine).trim(),
      endIndex: startIndex + 1,
    }
  }

  const contentLines: string[] = []
  if (firstRemainder) contentLines.push(firstRemainder)

  let index = startIndex + 1
  while (index < lines.length) {
    const currentLine = lines[index]
    const closeIndex = currentLine.indexOf(closeToken)
    if (closeIndex >= 0) {
      contentLines.push(currentLine.slice(0, closeIndex))
      return {
        latex: contentLines.join('\n').trim(),
        endIndex: index + 1,
      }
    }

    contentLines.push(currentLine)
    index += 1
  }

  return {
    latex: contentLines.join('\n').trim(),
    endIndex: index,
  }
}

export function parseDisplayMathBlock(lines: string[], startIndex: number): ParsedDisplayMathBlock | null {
  const firstTrimmed = lines[startIndex]?.trim() || ''
  if (!firstTrimmed) return null

  if (firstTrimmed.startsWith('$$')) {
    return parseDelimitedMathBlock(lines, startIndex, '$$', '$$')
  }

  if (firstTrimmed.startsWith('\\[')) {
    return parseDelimitedMathBlock(lines, startIndex, '\\[', '\\]')
  }

  return null
}

export function parseMarkdownTableRowCells(line: string): MarkdownTableCellDescriptor[] | null {
  const firstPipe = line.indexOf('|')
  const lastPipe = line.lastIndexOf('|')
  if (firstPipe < 0 || lastPipe <= firstPipe) return null
  if (line.slice(0, firstPipe).trim()) return null
  if (line.slice(lastPipe + 1).trim()) return null

  const cells: MarkdownTableCellDescriptor[] = []
  let cellStart = firstPipe + 1
  for (let cursor = cellStart; cursor <= lastPipe; cursor += 1) {
    if (line[cursor] !== '|') continue
    const raw = line.slice(cellStart, cursor)
    const leadingTrim = raw.match(/^\s*/)?.[0].length ?? 0
    const trailingTrim = raw.match(/\s*$/)?.[0].length ?? 0
    const textStart = cellStart + leadingTrim
    const textEnd = Math.max(textStart, cursor - trailingTrim)
    cells.push({
      endColumn: cursor,
      raw,
      startColumn: cellStart,
      text: line.slice(textStart, textEnd),
      textEndColumn: textEnd,
      textStartColumn: textStart,
    })
    cellStart = cursor + 1
  }

  return cells.length > 0 ? cells : null
}

export function parseMarkdownTableRow(line: string): string[] | null {
  return parseMarkdownTableRowCells(line)?.map((cell) => cell.text) ?? null
}

export function isMarkdownTableSeparatorCell(cell: string): boolean {
  return /^:?-+:?$/.test(cell.trim())
}

export function parseMarkdownTableAlignments(separatorLine: string): MarkdownAlignment[] | null {
  const cells = parseMarkdownTableRow(separatorLine)
  if (!cells) return null

  const alignments: Array<MarkdownAlignment | null> = cells.map((cell) => {
    const trimmed = cell.trim()
    const hasLeft = trimmed.startsWith(':')
    const hasRight = trimmed.endsWith(':')

    if (!isMarkdownTableSeparatorCell(trimmed)) return null
    if (hasLeft && hasRight) return 'center'
    if (hasRight) return 'right'
    return 'left'
  })

  if (alignments.includes(null)) return null
  return alignments as MarkdownAlignment[]
}

export function parseMarkdownTable(lines: string[], startIndex: number): TableParseResult | null {
  if (startIndex + 1 >= lines.length) return null

  const headerCells = parseMarkdownTableRowCells(lines[startIndex])
  const headers = headerCells?.map((cell) => cell.text) ?? null
  if (!headerCells || !headers || headers.length === 0) return null

  const separatorCells = parseMarkdownTableRowCells(lines[startIndex + 1])
  const alignments = parseMarkdownTableAlignments(lines[startIndex + 1])
  if (!separatorCells || !alignments || alignments.length !== headers.length) return null

  const rows: string[][] = []
  const rowCells: MarkdownTableCellDescriptor[][] = []
  let index = startIndex + 2
  while (index < lines.length) {
    const cells = parseMarkdownTableRow(lines[index])
    const cellsWithRange = parseMarkdownTableRowCells(lines[index])
    if (!cells || !cellsWithRange) break

    while (cells.length < headers.length) cells.push('')
    while (cellsWithRange.length < headers.length) {
      const fallbackStart = lines[index]?.length ?? 0
      cellsWithRange.push({
        endColumn: fallbackStart,
        raw: '',
        startColumn: fallbackStart,
        text: '',
        textEndColumn: fallbackStart,
        textStartColumn: fallbackStart,
      })
    }
    rows.push(cells.slice(0, headers.length))
    rowCells.push(cellsWithRange.slice(0, headers.length))
    index += 1
  }

  return {
    headers,
    alignments,
    rows,
    endIndex: index,
    columnCount: headers.length,
    headerCells,
    rowCells,
    separatorCells,
    sourceStartIndex: startIndex,
  }
}

export function getMarkdownTableLineInfo(lines: string[], index: number): MarkdownTableLineInfo | null {
  let tableStart = index
  while (tableStart > 0 && parseMarkdownTableRow(lines[tableStart - 1])) {
    tableStart -= 1
  }

  const table = parseMarkdownTable(lines, tableStart)
  if (!table) return null
  const tableEnd = table.endIndex - 1
  if (index < tableStart || index > tableEnd) return null

  if (index === tableStart) {
    return {
      kind: 'table-header',
      cells: table.headers,
      alignments: table.alignments,
      cellDescriptors: table.headerCells,
      columnCount: table.columnCount,
      sourceStartIndex: tableStart,
      sourceRowIndex: 0,
    }
  }

  if (index === tableStart + 1) {
    return {
      kind: 'table-separator',
      cells: table.separatorCells.map((cell) => cell.text),
      alignments: table.alignments,
      cellDescriptors: table.separatorCells,
      columnCount: table.columnCount,
      sourceStartIndex: tableStart,
      sourceRowIndex: 1,
    }
  }

  const rowIndex = index - tableStart - 2
  const row = table.rows[rowIndex]
  if (!row) return null

  return {
    kind: 'table-row',
    cells: row,
    alignments: table.alignments,
    cellDescriptors: table.rowCells[rowIndex] ?? [],
    columnCount: table.columnCount,
    sourceStartIndex: tableStart,
    sourceRowIndex: index - tableStart,
  }
}
