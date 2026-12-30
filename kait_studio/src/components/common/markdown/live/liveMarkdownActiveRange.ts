import { parseQuoteLine } from '../parser/lineParsers'
import {
  parseDisplayMathBlock,
  parseMarkdownTable,
  parseMarkdownTableRow,
} from '../parser/blockStructures'
import { getLineIndexAt, normalizeMarkdown } from './liveMarkdownSourceTransforms'
import type { ActiveLineRange } from './liveMarkdownTypes'

function rangesOverlap(
  left: ActiveLineRange,
  right: ActiveLineRange,
): boolean {
  return left.start <= right.end && right.start <= left.end
}

function isFenceLine(line: string): boolean {
  return line.startsWith('```')
}

function isFrontmatterDelimiter(line: string): boolean {
  return /^---\s*$/.test(line.trim())
}

function findCodeFenceRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  let fenceStart: number | null = null

  for (let index = 0; index < lines.length; index += 1) {
    if (!isFenceLine(lines[index])) continue

    if (fenceStart === null) {
      fenceStart = index
      continue
    }

    if (lineIndex >= fenceStart && lineIndex <= index) {
      return { start: fenceStart, end: index }
    }
    fenceStart = null
  }

  if (fenceStart !== null && lineIndex >= fenceStart) {
    return { start: fenceStart, end: lines.length - 1 }
  }

  return null
}

function findDisplayMathRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  for (let index = 0; index < lines.length; index += 1) {
    const block = parseDisplayMathBlock(lines, index)
    if (!block) continue

    const range = { start: index, end: Math.max(index, block.endIndex - 1) }
    if (lineIndex >= range.start && lineIndex <= range.end) {
      return range
    }

    index = range.end
  }

  return null
}

function findBlockquoteRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  if (!parseQuoteLine(lines[lineIndex] || '')) return null

  let start = lineIndex
  while (start > 0 && parseQuoteLine(lines[start - 1] || '')) {
    start -= 1
  }

  let end = lineIndex
  while (end + 1 < lines.length && parseQuoteLine(lines[end + 1] || '')) {
    end += 1
  }

  return { start, end }
}

function findTableRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  if (!parseMarkdownTableRow(lines[lineIndex] || '')) return null

  let start = lineIndex
  while (start > 0 && parseMarkdownTableRow(lines[start - 1] || '')) {
    start -= 1
  }

  const table = parseMarkdownTable(lines, start)
  if (!table) return null
  const end = Math.max(start, table.endIndex - 1)
  if (lineIndex > end) return null
  return { start, end }
}

function findFrontmatterRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  if (lineIndex < 0 || lines.length < 2) return null
  if (!isFrontmatterDelimiter(lines[0])) return null

  for (let index = 1; index < lines.length; index += 1) {
    if (!isFrontmatterDelimiter(lines[index])) continue
    const range = { start: 0, end: index }
    return lineIndex >= range.start && lineIndex <= range.end ? range : null
  }

  return lineIndex === 0 ? { start: 0, end: 0 } : null
}

function isFootnoteDefinitionLine(line: string): boolean {
  return /^\[\^[^\]]+\]:/.test(line)
}

function isReferenceDefinitionLine(line: string): boolean {
  return /^\[[^\]^\n]+\]:\s+\S/.test(line)
}

function isIndentedContinuationLine(line: string): boolean {
  return /^(?: {2,}|\t)\S/.test(line)
}

function findDefinitionRangeAtLine(
  lines: string[],
  lineIndex: number,
  predicate: (line: string) => boolean,
): ActiveLineRange | null {
  if (!predicate(lines[lineIndex] || '')) {
    let start = lineIndex
    while (start > 0 && isIndentedContinuationLine(lines[start] || '')) {
      if (predicate(lines[start - 1] || '')) break
      start -= 1
    }
    if (!predicate(lines[start - 1] || '')) return null
    lineIndex = start - 1
  }

  let end = lineIndex
  while (end + 1 < lines.length && isIndentedContinuationLine(lines[end + 1] || '')) {
    end += 1
  }

  return { start: lineIndex, end }
}

function findCalloutRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  const startsCallout = (line: string) => /^\s*>\s*\[![A-Za-z][A-Za-z0-9_-]*\]/.test(line)
  if (!startsCallout(lines[lineIndex] || '')) {
    const quoteRange = findBlockquoteRangeAtLine(lines, lineIndex)
    if (!quoteRange) return null
    return startsCallout(lines[quoteRange.start] || '') ? quoteRange : null
  }
  return findBlockquoteRangeAtLine(lines, lineIndex)
}

function parseHtmlBlockStart(line: string): string | null {
  const match = /^\s*<([A-Za-z][\w:-]*)(?:\s|>|$)/.exec(line)
  if (!match || /^\s*<br\s*\/?>\s*$/i.test(line)) return null
  return match[1].toLowerCase()
}

function findHtmlBlockRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  let start: number | null = null
  let tag: string | null = null

  for (let index = 0; index <= lineIndex; index += 1) {
    const startTag = parseHtmlBlockStart(lines[index] || '')
    if (startTag) {
      start = index
      tag = startTag
    }

    if (start === null || !tag) continue

    const closePattern = new RegExp(`</${tag}>`, 'i')
    if (closePattern.test(lines[index])) {
      if (lineIndex >= start && lineIndex <= index) {
        return { start, end: index }
      }
      start = null
      tag = null
    } else if (index > start && !lines[index].trim()) {
      if (lineIndex >= start && lineIndex < index) {
        return { start, end: index - 1 }
      }
      start = null
      tag = null
    }
  }

  if (start === null || !tag || lineIndex < start) return null
  const closePattern = new RegExp(`</${tag}>`, 'i')
  for (let index = lineIndex; index < lines.length; index += 1) {
    if (closePattern.test(lines[index])) return { start, end: index }
    if (index > start && !lines[index].trim()) return { start, end: index - 1 }
  }
  return { start, end: lineIndex }
}

function isListLine(line: string): boolean {
  return /^(\s*)(?:[-*+]\s+|[-*+]\s+\[(?: |x|X)\]\s+|\d+\.\s+)/.test(line)
}

function getIndentWidth(line: string): number {
  const indent = /^(\s*)/.exec(line)?.[1] || ''
  return indent.replace(/\t/g, '    ').length
}

function findNestedListRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  if (!isListLine(lines[lineIndex] || '')) return null
  const baseIndent = getIndentWidth(lines[lineIndex] || '')
  let start = lineIndex
  let end = lineIndex

  while (start > 0 && isListLine(lines[start - 1] || '') && getIndentWidth(lines[start - 1] || '') >= baseIndent) {
    start -= 1
  }
  while (end + 1 < lines.length && isListLine(lines[end + 1] || '') && getIndentWidth(lines[end + 1] || '') >= baseIndent) {
    end += 1
  }

  return start === end ? null : { start, end }
}

function findStructuralRangeAtLine(lines: string[], lineIndex: number): ActiveLineRange | null {
  return findCodeFenceRangeAtLine(lines, lineIndex)
    || findDisplayMathRangeAtLine(lines, lineIndex)
    || findTableRangeAtLine(lines, lineIndex)
    || findCalloutRangeAtLine(lines, lineIndex)
    || findBlockquoteRangeAtLine(lines, lineIndex)
    || findFrontmatterRangeAtLine(lines, lineIndex)
    || findDefinitionRangeAtLine(lines, lineIndex, isFootnoteDefinitionLine)
    || findDefinitionRangeAtLine(lines, lineIndex, isReferenceDefinitionLine)
    || findHtmlBlockRangeAtLine(lines, lineIndex)
    || findNestedListRangeAtLine(lines, lineIndex)
}

export function getActiveLineRange(
  value: string,
  selectionStart: number,
  selectionEnd: number
): ActiveLineRange {
  const normalized = normalizeMarkdown(value)
  const lines = normalized.length > 0 ? normalized.split('\n') : ['']
  const baseRange = {
    start: getLineIndexAt(value, selectionStart),
    end: getLineIndexAt(value, selectionEnd),
  }

  const expanded = { ...baseRange }
  let changed = true
  while (changed) {
    changed = false
    for (let index = expanded.start; index <= expanded.end; index += 1) {
      const structuralRange = findStructuralRangeAtLine(lines, index)

      if (structuralRange && rangesOverlap(expanded, structuralRange)) {
        const nextStart = Math.min(expanded.start, structuralRange.start)
        const nextEnd = Math.max(expanded.end, structuralRange.end)
        if (nextStart !== expanded.start || nextEnd !== expanded.end) {
          expanded.start = nextStart
          expanded.end = nextEnd
          changed = true
        }
      }
    }
  }

  return expanded
}
