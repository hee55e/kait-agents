export interface ParsedListLine {
  indent: number
  content: string
  isOrdered: boolean
  orderNumber: number | null
}

export interface ParsedQuoteLine {
  depth: number
  content: string
}

export const LIST_LINE_PATTERN = /^(\s*)([*+-]|(\d+)\.)\s+(.*)$/
export const DEFINITION_LINE_PATTERN = /^\s*:\s+(.*)$/
export const FOOTNOTE_DEFINITION_PATTERN = /^\[\^([^\]]+)\]:\s*(.*)$/
export const HTML_BLOCK_START_PATTERN = /^<(details|table|pre|img|a|code|kbd|b|strong|i|em|u|kait-citation-strip)\b/i
export const ALERT_MARKER_PATTERN = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*$/i

export function parseListLine(line: string): ParsedListLine | null {
  const match = line.match(LIST_LINE_PATTERN)
  if (!match) return null

  const orderNumber = match[3] ? Number(match[3]) : null
  return {
    indent: match[1].length,
    content: match[4],
    isOrdered: orderNumber !== null,
    orderNumber,
  }
}

export function parseQuoteLine(line: string): ParsedQuoteLine | null {
  const trimmedStart = line.trimStart()
  if (!trimmedStart.startsWith('>')) return null

  let depth = 0
  let index = 0

  while (index < trimmedStart.length && trimmedStart[index] === '>') {
    depth++
    index++
    while (index < trimmedStart.length && trimmedStart[index] === ' ') {
      index++
    }
  }

  if (depth === 0) return null

  return {
    depth,
    content: trimmedStart.slice(index),
  }
}
