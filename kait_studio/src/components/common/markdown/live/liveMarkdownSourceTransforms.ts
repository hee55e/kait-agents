import type { MarkdownTextEditResult, MarkdownWrapResult } from './liveMarkdownTypes'

export function normalizeMarkdown(markdown: string): string {
  return String(markdown || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n')
}

export function isFenceLine(line: string): boolean {
  return line.startsWith('```')
}

export function replaceMarkdownRange(
  value: string,
  from: number,
  to: number,
  insert: string,
  selectionFrom: number = from + insert.length,
  selectionTo: number = selectionFrom
): MarkdownTextEditResult {
  const safeFrom = Math.max(0, Math.min(from, value.length))
  const safeTo = Math.max(safeFrom, Math.min(to, value.length))
  return {
    value: `${value.slice(0, safeFrom)}${insert}${value.slice(safeTo)}`,
    selectionFrom,
    selectionTo,
  }
}

export function getLineBounds(value: string, position: number): { from: number; text: string; to: number } {
  const safePosition = Math.max(0, Math.min(position, value.length))
  const from = value.lastIndexOf('\n', Math.max(0, safePosition - 1)) + 1
  const nextBreak = value.indexOf('\n', safePosition)
  const to = nextBreak === -1 ? value.length : nextBreak
  return {
    from,
    to,
    text: value.slice(from, to),
  }
}

export function getLineIndexAt(value: string, position: number): number {
  const safePosition = Math.max(0, Math.min(position, value.length))
  let line = 0
  for (let index = 0; index < safePosition; index += 1) {
    if (value[index] === '\n') line += 1
  }
  return line
}

export function isInsideCodeFence(value: string, position: number): boolean {
  let insideCodeFence = false
  const lineIndex = getLineIndexAt(value, position)
  const lines = normalizeMarkdown(value).split('\n')
  for (let index = 0; index <= lineIndex && index < lines.length; index += 1) {
    if (isFenceLine(lines[index])) {
      insideCodeFence = !insideCodeFence
    }
  }
  return insideCodeFence
}


export function applyMarkdownWrap(
  value: string,
  from: number,
  to: number,
  prefix: string,
  suffix: string = ''
): MarkdownWrapResult {
  const safeFrom = Math.max(0, Math.min(from, value.length))
  const safeTo = Math.max(safeFrom, Math.min(to, value.length))
  const selectedText = value.slice(safeFrom, safeTo)
  const emptySelection = safeFrom === safeTo
  const supportsUnwrap = !emptySelection && prefix.length > 0 && suffix.length > 0

  if (supportsUnwrap) {
    const leading = value.slice(Math.max(0, safeFrom - prefix.length), safeFrom)
    const trailing = value.slice(safeTo, safeTo + suffix.length)
    if (leading === prefix && trailing === suffix) {
      return {
        value: `${value.slice(0, safeFrom - prefix.length)}${selectedText}${value.slice(safeTo + suffix.length)}`,
        selectionFrom: safeFrom - prefix.length,
        selectionTo: safeTo - prefix.length,
      }
    }
  }

  const insert = emptySelection && suffix
    ? `${prefix}${suffix}`
    : `${prefix}${selectedText}${suffix}`
  const nextValue = `${value.slice(0, safeFrom)}${insert}${value.slice(safeTo)}`

  if (emptySelection) {
    const cursor = safeFrom + prefix.length
    return {
      value: nextValue,
      selectionFrom: cursor,
      selectionTo: cursor,
    }
  }

  return {
    value: nextValue,
    selectionFrom: safeFrom + prefix.length,
    selectionTo: safeTo + prefix.length,
  }
}

export function insertMarkdownText(
  value: string,
  from: number,
  to: number,
  text: string
): MarkdownTextEditResult {
  const safeFrom = Math.max(0, Math.min(from, value.length))
  return replaceMarkdownRange(value, from, to, text, safeFrom + text.length, safeFrom + text.length)
}

export function handleMarkdownBracketKey(
  value: string,
  from: number,
  to: number,
  bracket: '[' | '('
): MarkdownTextEditResult {
  const closeBracket = bracket === '[' ? ']' : ')'
  const safeFrom = Math.max(0, Math.min(from, value.length))
  const safeTo = Math.max(safeFrom, Math.min(to, value.length))

  if (safeFrom !== safeTo) {
    return applyMarkdownWrap(value, safeFrom, safeTo, bracket, closeBracket)
  }

  const previousChar = value.slice(Math.max(0, safeFrom - 1), safeFrom)
  const nextChar = value.slice(safeFrom, safeFrom + 1)

  if (previousChar === bracket) {
    // Doubling an auto-paired bracket (`[|]` then `[`) upgrades it to the double
    // form. The closer that the first keystroke already paired must be consumed
    // by the replacement, otherwise it survives as a stray third `]` (`[[]]]`)
    // and the wiki-link completion multiplies it on every accept.
    const insert = `${bracket.repeat(2)}${closeBracket.repeat(2)}`
    const replaceTo = nextChar === closeBracket ? safeFrom + 1 : safeFrom
    return replaceMarkdownRange(value, safeFrom - 1, replaceTo, insert, safeFrom + 1, safeFrom + 1)
  }

  // Typing an OPENING bracket always inserts a pair. Type-over only applies to
  // closing brackets, which never reach this handler; skipping over the closer
  // here swallowed the keystroke instead of inserting it.
  return replaceMarkdownRange(value, safeFrom, safeFrom, `${bracket}${closeBracket}`, safeFrom + 1, safeFrom + 1)
}

export function handleMarkdownBackspace(
  value: string,
  from: number,
  to: number
): MarkdownTextEditResult | null {
  const safeFrom = Math.max(0, Math.min(from, value.length))
  const safeTo = Math.max(safeFrom, Math.min(to, value.length))
  if (safeFrom !== safeTo) return null

  const doublePairs: Array<[string, string]> = [
    ['[[', ']]'],
    ['((', '))'],
    ['**', '**'],
    ['~~', '~~'],
  ]

  for (const [open, close] of doublePairs) {
    const openSlice = value.slice(Math.max(0, safeFrom - open.length), safeFrom)
    const closeSlice = value.slice(safeFrom, safeFrom + close.length)
    if (openSlice === open && closeSlice === close) {
      return replaceMarkdownRange(
        value,
        safeFrom - open.length,
        safeFrom + close.length,
        '',
        safeFrom - open.length,
        safeFrom - open.length
      )
    }
  }

  const singlePairs: Array<[string, string]> = [
    ['[', ']'],
    ['(', ')'],
    ['`', '`'],
    ['*', '*'],
    ['_', '_'],
  ]

  for (const [open, close] of singlePairs) {
    if (value.slice(Math.max(0, safeFrom - 1), safeFrom) === open && value.slice(safeFrom, safeFrom + 1) === close) {
      return replaceMarkdownRange(value, safeFrom - 1, safeFrom + 1, '', safeFrom - 1, safeFrom - 1)
    }
  }

  return null
}

export function continueMarkdownStructure(
  value: string,
  from: number,
  to: number
): MarkdownTextEditResult | null {
  const safeFrom = Math.max(0, Math.min(from, value.length))
  const safeTo = Math.max(safeFrom, Math.min(to, value.length))
  if (safeFrom !== safeTo) return null

  const line = getLineBounds(value, safeFrom)
  if (safeFrom !== line.to) return null
  if (isInsideCodeFence(value, safeFrom) || line.text.startsWith('```')) return null

  const emptyTaskMatch = /^(\s*)[-*]\s+\[(?: |x|X)\]\s*$/.exec(line.text)
  if (emptyTaskMatch) {
    const replacement = line.to === value.length ? '' : ''
    return replaceMarkdownRange(value, line.from, line.to, replacement, line.from, line.from)
  }

  const emptyBulletMatch = /^(\s*)[-*]\s*$/.exec(line.text)
  if (emptyBulletMatch) {
    return replaceMarkdownRange(value, line.from, line.to, '', line.from, line.from)
  }

  const emptyOrderedMatch = /^(\s*)\d+\.\s*$/.exec(line.text)
  if (emptyOrderedMatch) {
    return replaceMarkdownRange(value, line.from, line.to, '', line.from, line.from)
  }

  const emptyQuoteMatch = /^(\s*)>\s?$/.exec(line.text)
  if (emptyQuoteMatch) {
    return replaceMarkdownRange(value, line.from, line.to, '', line.from, line.from)
  }

  const taskMatch = /^(\s*)[-*]\s+\[(?: |x|X)\]\s+(.+)$/.exec(line.text)
  if (taskMatch) {
    const indent = taskMatch[1]
    const insert = `\n${indent}- [ ] `
    return replaceMarkdownRange(value, safeFrom, safeFrom, insert, safeFrom + insert.length, safeFrom + insert.length)
  }

  const bulletMatch = /^(\s*)[-*]\s+(.+)$/.exec(line.text)
  if (bulletMatch) {
    const indent = bulletMatch[1]
    const insert = `\n${indent}- `
    return replaceMarkdownRange(value, safeFrom, safeFrom, insert, safeFrom + insert.length, safeFrom + insert.length)
  }

  const orderedMatch = /^(\s*)(\d+)\.\s+(.+)$/.exec(line.text)
  if (orderedMatch) {
    const indent = orderedMatch[1]
    const nextIndex = Number(orderedMatch[2]) + 1
    const insert = `\n${indent}${nextIndex}. `
    return replaceMarkdownRange(value, safeFrom, safeFrom, insert, safeFrom + insert.length, safeFrom + insert.length)
  }

  const blockquoteMatch = /^(\s*)>\s?(.+)$/.exec(line.text)
  if (blockquoteMatch) {
    const indent = blockquoteMatch[1]
    const insert = `\n${indent}> `
    return replaceMarkdownRange(value, safeFrom, safeFrom, insert, safeFrom + insert.length, safeFrom + insert.length)
  }

  return null
}
