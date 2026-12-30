import { mergeStreamingText } from './textMerger'

function stripOuterStrongMarkers(value: string): string {
  const trimmed = value.trim()
  if (trimmed.length > 4 && trimmed.startsWith('**') && trimmed.endsWith('**')) {
    return trimmed.slice(2, -2).trim()
  }
  return trimmed
}

function toComparable(value: string): string {
  const withoutStrong = stripOuterStrongMarkers(value)
  return withoutStrong
    .toLowerCase()
    .replace(/[^0-9a-z가-힣]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

type ThinkingSection = {
  headingKey: string | null
  text: string
}

function normalizeThinkingLineEndings(value: string): string {
  return String(value || '').replace(/\r\n?/g, '\n')
}

function normalizeThinkingBodySpacing(value: string): string {
  return normalizeThinkingLineEndings(value)
    .split('\n')
    .map((line) => line.trimEnd())
    .join('\n')
    .trim()
    .replace(/\n{3,}/g, '\n\n')
}

function collapseRepeatedFullThinkingSnapshot(value: string): string {
  const normalized = normalizeThinkingBodySpacing(value)
  if (normalized.length < 80) return normalized

  const lines = normalized.split('\n')
  for (let chunkSize = 1; chunkSize <= Math.floor(lines.length / 2); chunkSize += 1) {
    if (lines.length % chunkSize !== 0) continue
    const repetitions = lines.length / chunkSize
    if (repetitions < 2) continue

    const chunk = lines.slice(0, chunkSize).join('\n').trim()
    if (chunk.length < 80) continue

    let allEqual = true
    for (let index = 1; index < repetitions; index += 1) {
      const candidate = lines.slice(index * chunkSize, (index + 1) * chunkSize).join('\n').trim()
      if (candidate !== chunk) {
        allEqual = false
        break
      }
    }
    if (allEqual) return chunk
  }

  return normalized
}

function normalizeThinkingSectionText(value: string): string {
  const normalized = normalizeThinkingBodySpacing(value)
  const match = normalized.match(/^(\*\*[^*\n]+\*\*|#{1,6}\s+[^\n]+)([\s\S]*)$/)
  if (!match) return normalized

  const heading = (match[1] || '').trim()
  const body = normalizeThinkingBodySpacing(match[2] || '')
  return body ? `${heading}\n\n${body}` : heading
}

function thinkingSectionHasBody(value: string): boolean {
  return /^(?:\*\*[^*\n]+\*\*|#{1,6}\s+[^\n]+)\n\n\S/.test(value)
}


function joinThinkingSectionTexts(sections: ThinkingSection[]): string {
  const texts = sections
    .map((section) => normalizeThinkingSectionText(section.text))
    .filter(Boolean)

  let joined = ''
  for (const text of texts) {
    if (!joined) {
      joined = text
      continue
    }
    const separator = thinkingSectionHasBody(joined) || thinkingSectionHasBody(text) ? '\n\n' : '\n'
    joined = `${joined}${separator}${text}`
  }
  return joined
}

function normalizeHeadingLine(value: string): string {
  const trimmed = value.trim()
  const strongMatch = trimmed.match(/^\*\*([^*\n]+)\*\*$/)
  if (strongMatch) return toComparable(strongMatch[1] || '')
  const markdownHeadingMatch = trimmed.match(/^#{1,6}\s+(.+)$/)
  return markdownHeadingMatch ? toComparable(markdownHeadingMatch[1] || '') : ''
}

function splitThinkingSections(value: string): ThinkingSection[] {
  const raw = normalizeThinkingLineEndings(value)
  const headingMatches = Array.from(raw.matchAll(/(\*\*([^*\n]+)\*\*)|(?:^|\n)(#{1,6}\s+([^\n]+))/g))
  if (headingMatches.length === 0) {
    const text = raw.trim()
    return text ? [{ headingKey: null, text }] : []
  }

  const sections: ThinkingSection[] = []

  const firstHeadingStart = headingMatches[0].index ?? 0
  const preamble = raw.slice(0, firstHeadingStart).trim()
  if (preamble) {
    sections.push({ headingKey: null, text: preamble })
  }

  headingMatches.forEach((match, index) => {
    const start = match.index ?? 0
    const normalizedStart = raw[start] === '\n' ? start + 1 : start
    const end = headingMatches[index + 1]?.index ?? raw.length
    const text = raw.slice(normalizedStart, end).trim()
    if (!text) return
    const headingKey = normalizeHeadingLine(match[1] || match[3] || match[0] || '')
    if (headingKey) {
      sections.push({ headingKey, text })
    }
  })

  return sections
}

function headingKeys(value: string): string[] {
  return splitThinkingSections(value)
    .map((section) => section.headingKey)
    .filter((key): key is string => Boolean(key))
}

function tokenOverlapRatio(left: string, right: string): number {
  const leftTokens = new Set(left.split(' ').filter(Boolean))
  const rightTokens = new Set(right.split(' ').filter(Boolean))
  const minSize = Math.min(leftTokens.size, rightTokens.size)
  if (minSize === 0) return 0
  let overlap = 0
  leftTokens.forEach((token) => {
    if (rightTokens.has(token)) overlap += 1
  })
  return overlap / minSize
}

export function areThinkingTextsSemanticallyDuplicate(left: string, right: string): boolean {
  const leftComparable = toComparable(left)
  const rightComparable = toComparable(right)
  if (!leftComparable || !rightComparable) return false
  if (leftComparable === rightComparable) return true
  if (
    Math.min(leftComparable.length, rightComparable.length) >= 80 &&
    (leftComparable.includes(rightComparable) || rightComparable.includes(leftComparable))
  ) {
    return true
  }

  const leftHeadings = headingKeys(left)
  const rightHeadings = headingKeys(right)
  if (leftHeadings.length > 0 && rightHeadings.length > 0) {
    if (
      leftHeadings.length === rightHeadings.length &&
      leftHeadings.every((key, index) => key === rightHeadings[index])
    ) {
      return true
    }
    if (rightHeadings.every((key) => leftHeadings.includes(key))) {
      return true
    }
  }

  return tokenOverlapRatio(leftComparable, rightComparable) >= 0.75
}

function preferThinkingText(existing: string, incoming: string): string {
  const existingComparable = toComparable(existing)
  const incomingComparable = toComparable(incoming)
  if (existingComparable === incomingComparable) return existing
  return incomingComparable.length >= existingComparable.length ? incoming : existing
}

function replaceDuplicateHeadingSections(previous: string, incoming: string): string | null {
  const previousSections = splitThinkingSections(previous)
  const incomingSections = splitThinkingSections(incoming)
  if (previousSections.length === 0 || incomingSections.length === 0) return null
  if (!incomingSections.some((section) => section.headingKey)) return null

  const nextSections = [...previousSections]
  let replaced = false

  for (const incomingSection of incomingSections) {
    if (!incomingSection.headingKey) return null
    const existingIndex = nextSections.findIndex(
      (section) => section.headingKey === incomingSection.headingKey
    )
    if (existingIndex < 0) return null
    const existingSection = nextSections[existingIndex]
    if (!areThinkingTextsSemanticallyDuplicate(existingSection.text, incomingSection.text)) {
      return null
    }
    nextSections[existingIndex] = {
      ...existingSection,
      text: preferThinkingText(existingSection.text, incomingSection.text),
    }
    replaced = true
  }

  return replaced ? joinThinkingSectionTexts(nextSections) : null
}

function resolveThinkingBoundarySeparator(previous: string, incoming: string): string {
  if (!previous || !incoming) return ''
  if (/\s$/.test(previous) || /^\s/.test(incoming)) return ''

  const before = previous.replace(/\s+$/, '')
  const chunk = incoming.replace(/^\s+/, '')
  if (!before || !chunk) return ''

  if (/^\*\*[^*\n]+\*\*/.test(chunk)) return '\n'
  if (before.endsWith('**') && chunk.startsWith('**')) return '\n'

  const beforeComparable = toComparable(before)
  const chunkComparable = toComparable(chunk)
  if (beforeComparable.length < 8 || chunkComparable.length < 8) return ''

  const beforeHasWordTail = /[A-Za-z0-9](?:\*+)?$/.test(before)
  const chunkHasTitleCaseHead = /^(?:\*+)?[A-Z0-9]/.test(chunk)
  if (beforeHasWordTail && chunkHasTitleCaseHead) return '\n'
  return ''
}

export function mergeThinkingText(previous: string, incoming: string): string {
  const before = previous || ''
  const chunk = incoming || ''

  if (!chunk) return before
  if (!before) return chunk

  if (before === chunk || before.endsWith(chunk)) return before
  if (chunk.startsWith(before)) return chunk

  const beforeComparable = toComparable(before)
  const chunkComparable = toComparable(chunk)
  if (beforeComparable && beforeComparable === chunkComparable) {
    return before
  }
  if (chunkComparable && beforeComparable.endsWith(chunkComparable)) {
    return before
  }
  if (beforeComparable && chunkComparable.startsWith(beforeComparable)) {
    return chunk
  }

  const replacedSections = replaceDuplicateHeadingSections(before, chunk)
  if (replacedSections !== null) return replacedSections

  if (areThinkingTextsSemanticallyDuplicate(before, chunk)) {
    return preferThinkingText(before, chunk)
  }

  const merged = mergeStreamingText(before, chunk)
  if (merged !== `${before}${chunk}`) return merged

  const separator = resolveThinkingBoundarySeparator(before, chunk)
  if (!separator) return merged
  return `${before}${separator}${chunk.replace(/^\s+/, '')}`
}

/**
 * Normalize only snapshot-shaped chunks (two or more complete section
 * headings in one payload — provider phase replays). Incremental word deltas
 * own their whitespace ("The", " user", "word "): normalizing them trims the
 * inter-token spaces and the live thinking text glues into one run.
 */
export function normalizeSnapshotShapedThinkingChunk(value: string): string {
  const raw = String(value || '')
  if (!raw) return raw
  const headingMatches = raw.match(/(\*\*[^*\n]+\*\*)|(?:^|\n)#{1,6}\s+[^\n]+/g)
  if (!headingMatches || headingMatches.length < 2) return raw
  return normalizeThinkingText(raw)
}

export function normalizeThinkingText(value: string): string {
  const raw = collapseRepeatedFullThinkingSnapshot(value || '')
  if (!raw) return ''

  const sections = splitThinkingSections(raw)
  if (sections.length === 0) return raw
  if (!sections.some((section) => section.headingKey)) return raw

  const normalizedSections: ThinkingSection[] = []
  for (const section of sections) {
    if (!section.headingKey) {
      const previous = normalizedSections[normalizedSections.length - 1]
      if (!previous) {
        normalizedSections.push(section)
      } else {
        normalizedSections[normalizedSections.length - 1] = {
          ...previous,
          text: `${previous.text}\n${section.text}`,
        }
      }
      continue
    }

    const existingIndex = normalizedSections.findIndex(
      (candidate) => candidate.headingKey === section.headingKey
    )
    if (
      existingIndex >= 0 &&
      areThinkingTextsSemanticallyDuplicate(normalizedSections[existingIndex].text, section.text)
    ) {
      const existingSection = normalizedSections[existingIndex]
      normalizedSections[existingIndex] = {
        ...existingSection,
        text: preferThinkingText(existingSection.text, section.text),
      }
      continue
    }

    normalizedSections.push(section)
  }

  return joinThinkingSectionTexts(normalizedSections) || raw
}
