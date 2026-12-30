/**
 * Live tool-argument projection from a streaming (incomplete) JSON argument string.
 *
 * Providers stream tool arguments token by token, so `partial_arguments` arrives
 * as a growing, still-unparseable JSON string. This decodes what is already
 * knowable — string fields whose closing quote has landed, plus the decoded
 * prefix of the one field still being written — so any tool style can show what
 * is actually happening instead of a blind skeleton.
 *
 * Split of responsibility: this module owns *decoding*, a `LiveArgumentSpec`
 * owns *meaning*. Each tool declares which fields are its identity and which
 * field carries its body, so one decoder serves write, artifact, app, and
 * whatever comes next without another private regex.
 *
 * Facts only: this projects backend-shipped arguments and never synthesizes
 * result semantics from them. A streamed draft is never parsed into a diff
 * payload — diffs stay canonical-result-owned (locked by
 * liveEditDiffStreaming.test.ts).
 */

/** Per-tool declaration of what its streaming arguments mean. */
export interface LiveArgumentSpec {
  /** Complete string fields lifted into the identity line, in declaration order. */
  headerKeys: readonly string[]
  /** Candidate body fields; the first one present in the stream wins. */
  bodyKeys: readonly string[]
}

/** The single argument field currently streaming in. */
export interface LiveArgumentBody {
  key: string
  text: string
  complete: boolean
}

export interface LiveArgumentProjection {
  /** Only fields whose value has fully arrived. Missing keys are simply absent. */
  header: Record<string, string>
  body: LiveArgumentBody | null
}

const JSON_ESCAPE_MAP: Record<string, string> = {
  '"': '"',
  '\\': '\\',
  '/': '/',
  b: '\b',
  f: '\f',
  n: '\n',
  r: '\r',
  t: '\t',
}

/**
 * Decode the prefix of a JSON string body (text after the opening quote).
 * Stops at the closing quote (complete) or at input end / an incomplete
 * escape sequence (incomplete) — a trailing lone backslash or partial \uXXXX
 * is dropped rather than corrupting the preview.
 */
export function decodeJsonStringPrefix(raw: string): { text: string; complete: boolean } {
  let out = ''
  let index = 0
  while (index < raw.length) {
    const char = raw[index]
    if (char === '"') return { text: out, complete: true }
    if (char === '\\') {
      if (index + 1 >= raw.length) break
      const escape = raw[index + 1]
      if (escape === 'u') {
        if (index + 6 > raw.length) break
        const hex = raw.slice(index + 2, index + 6)
        if (!/^[0-9a-fA-F]{4}$/.test(hex)) break
        out += String.fromCharCode(parseInt(hex, 16))
        index += 6
        continue
      }
      const mapped = JSON_ESCAPE_MAP[escape]
      if (mapped === undefined) break
      out += mapped
      index += 2
      continue
    }
    out += char
    index += 1
  }
  return { text: out, complete: false }
}

/** Read a string field only once its closing quote has arrived. */
export function readCompleteStringField(source: string, key: string): string | null {
  const match = source.match(new RegExp(`"${key}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`))
  if (!match) return null
  try {
    const parsed = JSON.parse(`"${match[1]}"`) as unknown
    return typeof parsed === 'string' && parsed.trim() ? parsed : null
  } catch {
    return null
  }
}

/** Read the decoded prefix of the first declared body field present in the stream. */
export function readStreamingBody(
  source: string,
  bodyKeys: readonly string[]
): LiveArgumentBody | null {
  for (const key of bodyKeys) {
    const keyMatch = source.match(new RegExp(`"${key}"\\s*:\\s*"`))
    if (!keyMatch || keyMatch.index === undefined) continue
    const bodyStart = keyMatch.index + keyMatch[0].length
    const { text, complete } = decodeJsonStringPrefix(source.slice(bodyStart))
    if (text || complete) return { key, text, complete }
  }
  return null
}

function projectFromArgumentsObject(
  args: Record<string, unknown>,
  spec: LiveArgumentSpec
): LiveArgumentProjection | null {
  const header: Record<string, string> = {}
  for (const key of spec.headerKeys) {
    const value = args[key]
    if (typeof value === 'string' && value.trim()) header[key] = value
  }
  for (const key of spec.bodyKeys) {
    const value = args[key]
    if (typeof value === 'string' && value) {
      return { header, body: { key, text: value, complete: true } }
    }
  }
  return Object.keys(header).length > 0 ? { header, body: null } : null
}

/**
 * Project a growing argument stream through a tool's spec.
 *
 * Returns null when nothing about this tool's declared fields is knowable yet,
 * so callers can keep their existing placeholder instead of rendering an empty
 * shell. `fallbackArguments` is used only when no partial stream exists (a
 * provider that delivers arguments whole, or a restored/completed block).
 */
export function projectLiveArguments(
  partialArguments: unknown,
  spec: LiveArgumentSpec,
  fallbackArguments?: unknown
): LiveArgumentProjection | null {
  const source =
    typeof partialArguments === 'string' && partialArguments.trim() ? partialArguments : null

  if (!source) {
    if (fallbackArguments && typeof fallbackArguments === 'object' && !Array.isArray(fallbackArguments)) {
      return projectFromArgumentsObject(fallbackArguments as Record<string, unknown>, spec)
    }
    return null
  }

  const header: Record<string, string> = {}
  for (const key of spec.headerKeys) {
    const value = readCompleteStringField(source, key)
    if (value !== null) header[key] = value
  }

  const body = readStreamingBody(source, spec.bodyKeys)
  if (body) return { header, body }
  return Object.keys(header).length > 0 ? { header, body: null } : null
}

/** Line count of a growing draft, for the live `+N` meter. */
export function countDraftLines(text: string): number {
  if (!text) return 0
  return text.split('\n').length
}

/** `18432` → `18.4k`. Keeps a live counter readable as it climbs. */
export function formatCompactCount(value: number): string {
  if (value < 1_000) return String(value)
  if (value < 1_000_000) {
    const thousands = value / 1_000
    return `${thousands < 10 ? thousands.toFixed(1) : Math.round(thousands)}k`
  }
  return `${(value / 1_000_000).toFixed(1)}M`
}

/**
 * Meter for a growing draft: lines first (it matches the `+N` the finished diff
 * shows), then size.
 *
 * Lines alone stall on content the model writes as few long lines — minified
 * CSS, a one-line JSON blob — so the meter looked frozen while kilobytes were
 * still arriving. The size term always moves.
 */
export function formatDraftMeter(text: string): string {
  const lines = countDraftLines(text)
  if (!text) return '+0'
  return `+${lines} · ${formatCompactCount(text.length)}`
}

/* ===================== Structured (array-shaped) arguments ===================== */

/**
 * Some tools do not stream a single text body. `file_ops` edit streams an
 * `edits` array of objects, batch_edit streams a `files` array of those. To
 * show those growing the way write shows its content, the draft has to be
 * parsed as a *structure*, not a string prefix.
 *
 * `parsePartialJson` returns the largest meaningful prefix of an incomplete
 * JSON document: open containers are closed, an unterminated string is closed,
 * and a dangling separator or orphan key is dropped. Values already complete
 * are exact; the one value still being written may be truncated. It never
 * throws — an undecodable draft returns undefined so callers keep their
 * placeholder.
 */

const MAX_PARTIAL_JSON_BACKOFFS = 64

interface ScanState {
  stack: string[]
  inString: boolean
  escaped: boolean
  /** Index of the last top-level-safe truncation point (a comma outside a string). */
  lastCommaIndex: number
}

function scanJson(text: string): ScanState {
  const stack: string[] = []
  let inString = false
  let escaped = false
  let lastCommaIndex = -1

  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]
    if (inString) {
      if (escaped) escaped = false
      else if (char === '\\') escaped = true
      else if (char === '"') inString = false
      continue
    }
    if (char === '"') inString = true
    else if (char === '{') stack.push('}')
    else if (char === '[') stack.push(']')
    else if (char === '}' || char === ']') stack.pop()
    else if (char === ',') lastCommaIndex = index
  }

  return { stack, inString, escaped, lastCommaIndex }
}

/** Drop a trailing token that cannot survive truncation (partial escape, half-written literal). */
function trimDanglingTail(text: string, inString: boolean, escaped: boolean): string {
  let out = text
  if (inString) {
    if (escaped) out = out.slice(0, -1)
    const incompleteUnicode = out.match(/\\u[0-9a-fA-F]{0,3}$/)
    if (incompleteUnicode) out = out.slice(0, out.length - incompleteUnicode[0].length)
    return `${out}"`
  }
  // A bare token still being typed (`tru`, `12.`, `-`) is not yet a value.
  out = out.replace(/(?:[-+]?[0-9]*\.?[0-9]*(?:[eE][-+]?[0-9]*)?|[a-zA-Z]+)$/, (match, offset: number) => {
    const remainder = out.slice(offset)
    if (remainder === 'true' || remainder === 'false' || remainder === 'null') return match
    if (/^-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$/.test(remainder)) return match
    return ''
  })
  return out
}

function repairPartialJson(text: string): string | null {
  const { stack, inString, escaped } = scanJson(text)
  let out = trimDanglingTail(text, inString, escaped)

  // A dangling separator, or a key whose value never arrived.
  out = out.replace(/\s+$/, '')
  out = out.replace(/,\s*$/, '')
  out = out.replace(/"(?:[^"\\]|\\.)*"\s*:\s*$/, '')
  out = out.replace(/,\s*$/, '')
  // An orphan key with no colon yet (`{"a":1,"b`) — the closing quote was added above.
  out = out.replace(/,?\s*"(?:[^"\\]|\\.)*"\s*$/, (match, offset: number) => {
    const before = out.slice(0, offset).replace(/\s+$/, '')
    return before.endsWith('{') || match.trimStart().startsWith(',') ? '' : match
  })
  out = out.replace(/,\s*$/, '')

  if (!out) return null
  return out + stack.slice().reverse().join('')
}

export function parsePartialJson(source: unknown): unknown {
  if (typeof source !== 'string') return undefined
  let text = source.trim()
  if (!text) return undefined

  try {
    return JSON.parse(text)
  } catch {
    // fall through to repair
  }

  for (let attempt = 0; attempt < MAX_PARTIAL_JSON_BACKOFFS; attempt += 1) {
    const repaired = repairPartialJson(text)
    if (repaired) {
      try {
        return JSON.parse(repaired)
      } catch {
        // repair was not enough — drop the trailing element and retry
      }
    }
    const { lastCommaIndex } = scanJson(text)
    if (lastCommaIndex < 0) return undefined
    text = text.slice(0, lastCommaIndex)
  }

  return undefined
}

/**
 * Parse a streaming argument document into whatever is knowable so far.
 * Falls back to complete arguments when no partial stream exists.
 */
export function parsePartialArguments(
  partialArguments: unknown,
  fallbackArguments?: unknown
): Record<string, unknown> | null {
  const parsed = parsePartialJson(partialArguments)
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    return parsed as Record<string, unknown>
  }
  if (fallbackArguments && typeof fallbackArguments === 'object' && !Array.isArray(fallbackArguments)) {
    return fallbackArguments as Record<string, unknown>
  }
  return null
}
