import { SURFACE_DECLARATIONS } from '@kait/surface/surfaceCatalog'

export type SemanticSectionTone = 'planning' | 'verification' | 'decision' | 'warning' | 'danger' | 'technical' | 'neutral'

interface SemanticSectionDefinition {
  label: string
  tone: SemanticSectionTone
}

export interface SemanticMarkdownTextSegment {
  kind: 'text'
  content: string
}

export interface SemanticMarkdownSectionSegment {
  kind: 'section'
  tagName: string
  label: string
  tone: SemanticSectionTone
  content: string
}

interface RichMediaSegment {
  kind: 'rich-media'
  content: string
}

/**
 * A declared utterance boundary: the model said "this message unit ends here".
 *
 * It carries no payload on purpose. A boundary is a fact about the transcript, not a card, so it
 * gets no schema, no component and no authority. Surfaces decide how to draw it; the transcript
 * only records that it exists.
 */
export interface SemanticMarkdownMessageBreakSegment {
  kind: 'message-break'
}

export type SemanticMarkdownSegment = SemanticMarkdownTextSegment | SemanticMarkdownSectionSegment | RichMediaSegment |
  SemanticMarkdownMessageBreakSegment |
  { kind: 'response-login'; content: string }

export const MAX_SEMANTIC_SECTION_DEPTH = 2

const MAX_SEMANTIC_SECTION_COUNT = 24
const SEMANTIC_SECTION_TAG_PATTERN = /^[a-z][a-z0-9_-]{0,40}$/
const SEMANTIC_OPEN_TAG_LINE_PATTERN = /^\s*<([a-z][a-z0-9_-]{0,40})>\s*$/
const MEDIA_OPEN = /^ {0,3}<kait-media>[ \t]*\r?$/
const MEDIA_CLOSE = /^ {0,3}<\/kait-media>[ \t]*\r?$/

/**
 * Utterance boundary marker, e.g. `<kait-message />` on a line of its own.
 *
 * Deliberately a self-closing tag line rather than a fenced block. A fence needs a closing line,
 * and a stream that dies between open and close swallows the rest of the response into a code
 * block — a boundary that can corrupt the message it was meant to divide. A tag line has no
 * closing half, so that failure mode does not exist.
 */
export const MESSAGE_BREAK_TAG = 'kait-message'
const MESSAGE_BREAK_LINE_PATTERN = /^ {0,3}<kait-message\s*\/?>[ \t]*\r?$/
/**
 * A closing half of the container spelling. The contract is a separator, but a model that writes
 * `<kait-message>` / `</kait-message>` means the same boundary, and the closing line must not
 * survive as visible text. Both halves fold to one boundary each, and the fold rule collapses them.
 */
const MESSAGE_BREAK_CLOSE_LINE_PATTERN = /^ {0,3}<\/kait-message\s*>[ \t]*\r?$/
const MESSAGE_BREAK_COMPLETE_FORMS = [`<${MESSAGE_BREAK_TAG} />`, `<${MESSAGE_BREAK_TAG}>`]

/**
 * True when a line is an unfinished boundary marker, e.g. `<kait-mess` mid-stream.
 *
 * Rendering it as text would flash the marker for a few frames before it completes. Holding the
 * line until the next chunk resolves it costs nothing: a completed marker becomes a boundary, and
 * anything that stops matching is drawn as ordinary text on the next pass.
 */
function isPartialMessageBreakLine(line: string): boolean {
  const trimmed = line.trim()
  if (!trimmed.startsWith('<')) return false
  return MESSAGE_BREAK_COMPLETE_FORMS.some(
    (form) => form.startsWith(trimmed) && trimmed.length < form.length
  )
}

// A shorter fence or a different marker is literal content, not a close.
function nextFence(line: string, current: string | null): string | null {
  const match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line.replace(/\r$/, ''))
  if (!match) return current
  const [, marker, rest] = match
  if (!current) return marker[0] === '`' && rest.includes('`') ? null : marker
  return marker[0] === current[0] && marker.length >= current.length && !rest.trim() ? null : current
}

const SEMANTIC_SECTION_REGISTRY: Record<string, SemanticSectionDefinition> = {
  design_plan: { label: 'Design plan', tone: 'planning' },
  plan: { label: 'Plan', tone: 'planning' },
  execution_plan: { label: 'Execution plan', tone: 'planning' },
  implementation_plan: { label: 'Implementation plan', tone: 'planning' },
  diagnosis: { label: 'Diagnosis', tone: 'technical' },
  rationale: { label: 'Rationale', tone: 'technical' },
  decision: { label: 'Decision', tone: 'decision' },
  verification: { label: 'Verification', tone: 'verification' },
  validation: { label: 'Validation', tone: 'verification' },
  result: { label: 'Result', tone: 'verification' },
  results: { label: 'Results', tone: 'verification' },
  summary: { label: 'Summary', tone: 'neutral' },
  note: { label: 'Note', tone: 'neutral' },
  notes: { label: 'Notes', tone: 'neutral' },
  implementation_notes: { label: 'Implementation notes', tone: 'technical' },
  constraints: { label: 'Constraints', tone: 'technical' },
  checklist: { label: 'Checklist', tone: 'technical' },
  next_steps: { label: 'Next steps', tone: 'planning' },
  warning: { label: 'Warning', tone: 'warning' },
  error: { label: 'Error', tone: 'danger' },
}

const SEMANTIC_SECTION_DENYLIST = new Set([
  'a',
  'abbr',
  'article',
  'aside',
  'b',
  'blockquote',
  'body',
  'br',
  'button',
  'canvas',
  'code',
  'dd',
  'details',
  'div',
  'dl',
  'dt',
  'em',
  'footer',
  'form',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'head',
  'header',
  'hr',
  'html',
  'i',
  'iframe',
  'img',
  'input',
  'kbd',
  'li',
  'main',
  'nav',
  'ol',
  'p',
  'pre',
  'script',
  'section',
  'span',
  'strong',
  'style',
  'svg',
  'table',
  'tbody',
  'td',
  'textarea',
  'tfoot',
  'th',
  'thead',
  'time',
  'tr',
  'u',
  'ul',
  'xml',
  'user',
  'assistant',
  'system',
  'tool',
  'kait-media',
  // The boundary marker is a delimiter, never a semantic section. Without this, the container
  // spelling would open a titled section and swallow the rest of the reply into it.
  'kait-message',
  // Every declared surface language is a fence, never a semantic section. A model that writes
  // `<kait-ui>` instead of a ```kait-ui fence would otherwise get a section titled from its own tag
  // name — `humanizeSemanticSectionLabel` renders "Kait ui" and the shell uppercases it to
  // "KAIT UI" — and the payload would be swallowed into prose under a label no app declares.
  // Derived from the catalog so a new surface cannot silently miss this list.
  ...SURFACE_DECLARATIONS.map((entry) => entry.language),
  'user_input',
  'ingress_actor',
])

function normalizeSemanticSectionTagName(tagName: string): string | null {
  const normalized = tagName.trim().toLowerCase()
  if (!SEMANTIC_SECTION_TAG_PATTERN.test(normalized)) return null
  if (SEMANTIC_SECTION_DENYLIST.has(normalized)) return null

  const isRegistered = Boolean(SEMANTIC_SECTION_REGISTRY[normalized])
  const followsSemanticConvention = normalized.includes('_') || normalized.includes('-')
  if (!isRegistered && !followsSemanticConvention) return null

  return normalized
}

function humanizeSemanticSectionLabel(tagName: string): string {
  const words = tagName
    .split(/[_-]+/)
    .map((word) => word.trim())
    .filter(Boolean)

  if (words.length === 0) return 'Section'

  return words
    .map((word, index) => {
      const lower = word.toLowerCase()
      return index === 0
        ? `${lower.slice(0, 1).toUpperCase()}${lower.slice(1)}`
        : lower
    })
    .join(' ')
}

function trimSemanticSectionContent(content: string): string {
  return content.replace(/^\n+|\n+$/g, '')
}

function buildSemanticCloseTagLinePattern(tagName: string): RegExp {
  return new RegExp(`^\\s*</${tagName}>\\s*$`, 'i')
}

function findSemanticSectionCloseIndex(lines: string[], openIndex: number, tagName: string): number | null {
  const closePattern = buildSemanticCloseTagLinePattern(tagName)
  let fence: string | null = null

  for (let index = openIndex + 1; index < lines.length; index += 1) {
    const line = lines[index]
    fence = nextFence(line, fence)
    if (!fence && closePattern.test(line)) {
      return index
    }
  }

  return null
}

export function parseSemanticMarkdownSections(
  source: string,
  responseLogin = false,
  options: { streaming?: boolean } = {},
): SemanticMarkdownSegment[] | null {
  if (!source || (!source.includes('</') && !source.includes('<kait-media>') &&
      // `<kait-m` rather than the full tag: a streaming chunk can end inside the marker, and the
      // guard must admit it so the hold below can hide it instead of drawing a half-written tag.
      !source.includes('<kait-m') &&
      !(responseLogin && source.includes('```kait-login')))) return null

  const lines = source.split('\n')
  const segments: SemanticMarkdownSegment[] = []
  const textBuffer: string[] = []
  let fence: string | null = null
  let sectionCount = 0
  let foundLogin = false
  let heldPartialMessageBreak = false
  let index = 0

  const flushTextBuffer = () => {
    const content = textBuffer.join('\n')
    textBuffer.length = 0
    if (content.trim().length === 0) return
    segments.push({ kind: 'text', content: trimSemanticSectionContent(content) })
  }

  while (index < lines.length) {
    const line = lines[index]

    if (responseLogin && !fence && /^```kait-login[ \t]*\r?$/.test(line)) {
      const body = lines[index + 1]
      const close = lines[index + 2]
      if (body !== undefined && close !== undefined && /^`{3,}[ \t]*\r?$/.test(close)) {
        flushTextBuffer()
        // Every declaration is its own card: a reply may need sign-in for several sites, and a
        // second destination is not a second claim on the first one.
        segments.push({ kind: 'response-login', content: body })
        foundLogin = true
        index += 3
        continue
      }
      // Markdown otherwise treats an open fence at EOF as a finished code block.
      if (index + 2 >= lines.length) {
        flushTextBuffer()
        return segments
      }
    }
    const previousFence = fence
    fence = nextFence(line, fence)
    if (previousFence || fence) {
      textBuffer.push(line)
      index += 1
      continue
    }

    if (MESSAGE_BREAK_LINE_PATTERN.test(line) || MESSAGE_BREAK_CLOSE_LINE_PATTERN.test(line)) {
      flushTextBuffer()
      // A leading or repeated boundary would render an empty bubble, so it is folded away
      // rather than preserved. The transcript keeps the fact; the surface keeps no blank unit.
      if (segments.length > 0 && segments[segments.length - 1].kind !== 'message-break') {
        segments.push({ kind: 'message-break' })
      }
      index += 1
      continue
    }

    if (sectionCount < MAX_SEMANTIC_SECTION_COUNT) {
      if (MEDIA_OPEN.test(line)) {
        let end = index + 1
        while (end < lines.length && !MEDIA_CLOSE.test(lines[end])) end += 1
        flushTextBuffer()
        // An unclosed wrapper is not a complete gallery, even when the JSON is
        // complete. Preserve its opening line for the shared pending/raw UI.
        const start = end === lines.length ? index : index + 1
        segments.push({ kind: 'rich-media', content: lines.slice(start, end).join('\n') })
        sectionCount += 1
        index = end + 1
        continue
      }
      const openMatch = line.match(SEMANTIC_OPEN_TAG_LINE_PATTERN)
      const normalizedTagName = openMatch ? normalizeSemanticSectionTagName(openMatch[1]) : null

      if (normalizedTagName && normalizedTagName !== 'kait-media') {
        const closeIndex = findSemanticSectionCloseIndex(lines, index, normalizedTagName)
        if (closeIndex !== null) {
          flushTextBuffer()
          const definition = SEMANTIC_SECTION_REGISTRY[normalizedTagName]
          const content = trimSemanticSectionContent(lines.slice(index + 1, closeIndex).join('\n'))
          segments.push({
            kind: 'section',
            tagName: normalizedTagName,
            label: definition?.label || humanizeSemanticSectionLabel(normalizedTagName),
            tone: definition?.tone || 'neutral',
            content,
          })
          sectionCount += 1
          index = closeIndex + 1
          continue
        }
      }
    }

    textBuffer.push(line)
    index += 1
  }

  if (options.streaming && !fence && textBuffer.length > 0) {
    const lastLine = textBuffer[textBuffer.length - 1]
    if (isPartialMessageBreakLine(lastLine)) {
      textBuffer.pop()
      // The hold must survive the null return below. Returning null means "render the original
      // text normally", which would draw the unfinished marker the hold exists to hide.
      heldPartialMessageBreak = true
    }
  }

  flushTextBuffer()

  // A trailing boundary has no next unit to introduce.
  while (segments.length > 0 && segments[segments.length - 1].kind === 'message-break') segments.pop()

  const hasMessageBreak = segments.some((segment) => segment.kind === 'message-break')
  return sectionCount > 0 || foundLogin || hasMessageBreak || heldPartialMessageBreak ? segments : null
}
