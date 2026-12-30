import { resolveLiveMarkdownSourceColumnWithinElement } from './liveMarkdownRenderedDomHitTest'

// A rendered (inactive) table is projected as ONE preview line plus zero-height
// collapsed source lines, so the overlay-line-index === source-line-index rule
// that every other block relies on cannot resolve a click inside it: the whole
// table resolves to its header line. The renderer already stamps the missing
// mapping onto the DOM — `data-md-live-table-source-line` per row and the cell
// text's source column span per cell — and this module is its consumer.

export interface LiveMarkdownTableCellHit {
  column: number
  sourceLineIndex: number
}

interface LiveMarkdownTableCellHitRequest {
  clientX: number
  clientY: number
  element?: HTMLElement | null
  sourceLines: string[]
  viewportOffset?: { x: number; y: number }
}

function readIndexAttribute(element: Element, attributeName: string): number | null {
  const rawValue = element.getAttribute(attributeName)
  if (rawValue === null || rawValue === '') return null
  const parsed = Number.parseInt(rawValue, 10)
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null
}

function chooseByBand<T extends HTMLElement>(
  elements: T[],
  position: number,
  offset: number,
  readBand: (rect: DOMRect) => { end: number; start: number },
): T | null {
  let nearest: T | null = null
  let nearestDistance = Number.POSITIVE_INFINITY

  for (const element of elements) {
    const { end, start } = readBand(element.getBoundingClientRect())
    const bandStart = start - offset
    const bandEnd = end - offset
    if (position >= bandStart && position <= bandEnd) return element

    const distance = position < bandStart ? bandStart - position : position - bandEnd
    if (distance < nearestDistance) {
      nearestDistance = distance
      nearest = element
    }
  }

  return nearest
}

export function resolveLiveMarkdownTableCellHit({
  clientX,
  clientY,
  element,
  sourceLines,
  viewportOffset = { x: 0, y: 0 },
}: LiveMarkdownTableCellHitRequest): LiveMarkdownTableCellHit | null {
  if (!element) return null

  // Only the read-mode table needs re-routing. The per-line editing grid keeps
  // one source line per preview line, so the default mapping is already right.
  const table = element.querySelector<HTMLElement>('[data-md-live-table-real="true"]')
  if (!table) return null

  const rows = Array.from(table.querySelectorAll<HTMLElement>('tr[data-md-live-table-source-line]'))
  if (!rows.length) return null

  const row = chooseByBand(rows, clientY, viewportOffset.y, (rect) => ({ end: rect.bottom, start: rect.top }))
  if (!row) return null

  const sourceLineIndex = readIndexAttribute(row, 'data-md-live-table-source-line')
  if (sourceLineIndex === null || sourceLineIndex >= sourceLines.length) return null
  const lineText = sourceLines[sourceLineIndex] ?? ''

  const cells = Array.from(row.querySelectorAll<HTMLElement>('[data-md-live-table-text-start]'))
  const cell = cells.length
    ? chooseByBand(cells, clientX, viewportOffset.x, (rect) => ({ end: rect.right, start: rect.left }))
    : null
  if (!cell) return { column: lineText.length, sourceLineIndex }

  const textStart = readIndexAttribute(cell, 'data-md-live-table-text-start')
  const textEnd = readIndexAttribute(cell, 'data-md-live-table-text-end')
  if (textStart === null || textEnd === null) return { column: lineText.length, sourceLineIndex }

  // Clamp inside the cell's own text so the caret never lands on a `|`.
  const minColumn = Math.max(0, Math.min(textStart, lineText.length))
  const maxColumn = Math.max(minColumn, Math.min(textEnd, lineText.length))
  const label = cell.querySelector<HTMLElement>('.md-live-table-cell-label') ?? cell
  const column = resolveLiveMarkdownSourceColumnWithinElement({
    clientX,
    clientY,
    element: label,
    lineText,
    maxColumn,
    minColumn,
    viewportOffset,
  })

  return { column: column ?? maxColumn, sourceLineIndex }
}
