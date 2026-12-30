import { extractThinkingText } from '../../utils/thinkingContent'

const PHASE_MARKDOWN_REGEX = /\*\*([^*]+)\*\*/g

function normalizePhaseText(value: string): string {
  return value.replace(/\s+/g, ' ').trim()
}

export function extractThinkingPhases(content: unknown): string[] {
  const rawContent = extractThinkingText(content)
  if (!rawContent) return []

  const phases: string[] = []
  const seenPhases = new Set<string>()
  let match: RegExpExecArray | null
  while ((match = PHASE_MARKDOWN_REGEX.exec(rawContent)) !== null) {
    const phase = normalizePhaseText(match[1] || '')
    if (!phase) continue
    // Phase labels are a compact index, not the raw body. Dedupe labels without
    // normalizing or semantically merging the displayed thinking content.
    if (seenPhases.has(phase)) continue
    seenPhases.add(phase)
    phases.push(phase)
  }

  return phases
}

/** A single reasoning step: a bold `**heading**` plus the prose that follows it. */
export interface ThinkingSection {
  heading: string
  body: string
}

/**
 * Split thinking content into ordered `{ heading, body }` sections so the
 * expanded view can render a consistent markdown timeline instead of a bare
 * heading list. Headings are deduped the same way the compact index is (first
 * occurrence keeps its slot); when a heading repeats we keep the richest body.
 * A leading preamble before the first heading becomes a headingless section so
 * no reasoning prose is silently dropped.
 */
export function extractThinkingSections(content: unknown): ThinkingSection[] {
  const rawContent = extractThinkingText(content)
  if (!rawContent.trim()) return []

  const marks: Array<{ heading: string; start: number; end: number }> = []
  const headingRegex = new RegExp(PHASE_MARKDOWN_REGEX.source, 'g')
  let match: RegExpExecArray | null
  while ((match = headingRegex.exec(rawContent)) !== null) {
    const heading = normalizePhaseText(match[1] || '')
    if (!heading) continue
    marks.push({ heading, start: match.index, end: headingRegex.lastIndex })
  }

  if (marks.length === 0) {
    return [{ heading: '', body: rawContent.trim() }]
  }

  const sections: ThinkingSection[] = []
  const indexByHeading = new Map<string, number>()

  const preamble = rawContent.slice(0, marks[0].start).trim()
  if (preamble) sections.push({ heading: '', body: preamble })

  marks.forEach((mark, i) => {
    const bodyEnd = i + 1 < marks.length ? marks[i + 1].start : rawContent.length
    const body = rawContent.slice(mark.end, bodyEnd).trim()
    const existingIndex = indexByHeading.get(mark.heading)
    if (existingIndex === undefined) {
      indexByHeading.set(mark.heading, sections.length)
      sections.push({ heading: mark.heading, body })
    } else if (body.length > sections[existingIndex].body.length) {
      sections[existingIndex].body = body
    }
  })

  return sections
}

/**
 * Rebuild a deduped thinking timeline as a single markdown document so it can
 * flow through the shared MarkdownRenderer, keeping presentation consistent
 * with assistant answer text (bold step headings, prose, inline code chips).
 */
export function buildThinkingMarkdown(content: unknown): string {
  return extractThinkingSections(content)
    .map((section) => {
      if (!section.heading) return section.body
      return section.body ? `**${section.heading}**\n\n${section.body}` : `**${section.heading}**`
    })
    .filter(Boolean)
    .join('\n\n')
}
