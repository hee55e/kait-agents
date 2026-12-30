import {
  buildOrderedContentBlocks,
  type ChatBlock,
  type ContentPart,
  type ContentValue,
} from '../../utils/messageHelpers'

const TERMINAL_CONTENT_KEYS = [
  'content',
  'text',
  'output',
  'output_content',
  'result',
  'message',
  'final_response',
] as const

const INPUT_ECHO_KEYS = [
  'input',
  'user_input',
  'input_text',
  'user_input_text',
  'original_input',
  'submitted_input',
] as const

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isEmptyCandidate(value: unknown): boolean {
  return (
    value === null ||
    value === undefined ||
    value === '' ||
    (Array.isArray(value) && value.length === 0)
  )
}

function hasRenderableBlocks(blocks: ChatBlock[]): boolean {
  return blocks.some((block) => {
    if (block.type === 'content') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content.trim().length > 0 : Boolean(content)
    }
    if (block.type === 'thinking') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content.trim().length > 0 : false
    }
    return true
  })
}

function hasRenderableContentValue(value: ContentValue | null | undefined): value is ContentValue {
  if (value === null || value === undefined) return false
  return hasRenderableBlocks(buildOrderedContentBlocks(value))
}

function normalizeComparableText(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

function collectRenderableText(value: ContentValue | null | undefined): string {
  if (!hasRenderableContentValue(value)) return ''
  return buildOrderedContentBlocks(value)
    .filter((block) => block.type === 'content')
    .map((block) => {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content : ''
    })
    .join('')
    .trim()
}

function isRenderableContentPartRecord(value: Record<string, unknown>): value is ContentPart {
  const type = typeof value.type === 'string' ? value.type.trim().toLowerCase() : ''
  if (type === 'text') return typeof value.text === 'string' && value.text.trim().length > 0
  if (type === 'thinking') return typeof value.text === 'string' && value.text.trim().length > 0
  if (type === 'image' || type === 'image_url') return true
  return Boolean(value.image || value.image_url)
}

function extractNestedRenderableContent(value: unknown, seen: Set<unknown>): ContentValue | null {
  if (isEmptyCandidate(value)) return null
  if (typeof value === 'string' || Array.isArray(value)) {
    return hasRenderableContentValue(value as ContentValue) ? (value as ContentValue) : null
  }
  if (!isRecord(value)) {
    const scalar = String(value)
    return hasRenderableContentValue(scalar) ? scalar : null
  }
  if (isRenderableContentPartRecord(value)) {
    return hasRenderableContentValue(value) ? value : null
  }
  if (seen.has(value)) return null
  seen.add(value)

  for (const key of TERMINAL_CONTENT_KEYS) {
    const candidate = value[key]
    if (isEmptyCandidate(candidate)) continue
    const extracted = extractNestedRenderableContent(candidate, seen)
    if (hasRenderableContentValue(extracted)) {
      return extracted
    }
  }

  return null
}

function addInputEchoCandidate(
  candidates: Set<string>,
  value: unknown
): void {
  const extracted = extractNestedRenderableContent(value, new Set())
  const text = normalizeComparableText(collectRenderableText(extracted))
  if (text) {
    candidates.add(text)
  }
}

function addInputEchoCandidatesFromRecord(
  candidates: Set<string>,
  record: Record<string, unknown> | null | undefined
): void {
  if (!record) return
  INPUT_ECHO_KEYS.forEach((key) => {
    if (key in record) {
      addInputEchoCandidate(candidates, record[key])
    }
  })
}

function addInputEchoCandidatesFromUserInputSegments(
  candidates: Set<string>,
  value: unknown
): void {
  if (!Array.isArray(value)) return
  value.forEach((segment) => {
    if (!isRecord(segment)) return
    addInputEchoCandidate(candidates, segment.content)
    addInputEchoCandidate(candidates, segment.text)
    addInputEchoCandidate(candidates, segment.input)
  })
}

function collectTerminalInputEchoTexts(data: Record<string, unknown>): Set<string> {
  const candidates = new Set<string>()
  addInputEchoCandidatesFromRecord(candidates, data)
  addInputEchoCandidatesFromRecord(candidates, isRecord(data.data) ? data.data : null)

  const metadata = isRecord(data.metadata) ? data.metadata : null
  const messageMetadata = isRecord(data.message_metadata) ? data.message_metadata : null
  addInputEchoCandidatesFromRecord(candidates, metadata)
  addInputEchoCandidatesFromRecord(candidates, messageMetadata)
  addInputEchoCandidatesFromUserInputSegments(candidates, metadata?.user_input_segments)
  addInputEchoCandidatesFromUserInputSegments(candidates, messageMetadata?.user_input_segments)
  return candidates
}

function isEchoOfTerminalInput(
  value: ContentValue | null,
  data: Record<string, unknown>
): boolean {
  if (!hasRenderableContentValue(value)) return false
  const renderedText = normalizeComparableText(collectRenderableText(value))
  if (!renderedText) return false
  return collectTerminalInputEchoTexts(data).has(renderedText)
}

function extractTerminalCandidate(
  value: unknown,
  data: Record<string, unknown>,
  options: { suppressInputEcho?: boolean } = {}
): ContentValue | null {
  const extracted = extractNestedRenderableContent(value, new Set())
  if (!hasRenderableContentValue(extracted)) return null
  if (options.suppressInputEcho && isEchoOfTerminalInput(extracted, data)) {
    return null
  }
  return extracted
}

function readCanonicalTurnTranscript(
  value: unknown
): Array<Record<string, unknown>> | null {
  if (!isRecord(value)) return null
  const transcript = value.canonical_turn_transcript
  if (!Array.isArray(transcript) || transcript.length === 0) return null
  const rows = transcript.filter(
    (row): row is Record<string, unknown> => isRecord(row)
  )
  return rows.length > 0 ? rows : null
}

function resolveCanonicalTurnTranscript(
  data: Record<string, unknown>
): Array<Record<string, unknown>> | null {
  const metadata = isRecord(data.metadata) ? data.metadata : null
  const responseMetadata = isRecord(metadata?.response_metadata) ? metadata.response_metadata : null
  const messageMetadata = isRecord(data.message_metadata) ? data.message_metadata : null
  const messageResponseMetadata = isRecord(messageMetadata?.response_metadata)
    ? messageMetadata.response_metadata
    : null

  const candidates = [
    metadata,
    responseMetadata,
    messageMetadata,
    messageResponseMetadata,
    data,
  ]

  for (const candidate of candidates) {
    const transcript = readCanonicalTurnTranscript(candidate)
    if (transcript) return transcript
  }
  return null
}

function extractFinalCanonicalTranscriptAssistantContent(
  data: Record<string, unknown>
): ContentValue | null {
  const transcript = resolveCanonicalTurnTranscript(data)
  if (!transcript || transcript.length === 0) return null

  for (let index = transcript.length - 1; index >= 0; index -= 1) {
    const row = transcript[index]
    const role = typeof row.role === 'string' ? row.role.trim().toLowerCase() : ''
    if (role !== 'assistant') {
      // A tool row at the end means the transcript has no post-tool final
      // assistant yet. Never promote an earlier pre-tool assistant slice into
      // the terminal response lane.
      return null
    }
    const content = extractNestedRenderableContent(row.content, new Set())
    return hasRenderableContentValue(content) ? content : null
  }

  return null
}

function isInputLikeTerminalProcessor(item: unknown): boolean {
  if (!isRecord(item)) return false
  const tokens = [
    item.role,
    item.sender_type,
    item.type,
    item.kind,
    item.processor_type,
    item.node_type,
    item.source,
    item.processor_name,
    item.name,
  ]
    .filter((value): value is string => typeof value === 'string')
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean)

  return tokens.some((token) => {
    const compact = token.replace(/[\s_-]+/g, '')
    return (
      compact === 'input' ||
      compact === 'userinput' ||
      compact === 'inputnode' ||
      compact === 'inputprocessor'
    )
  })
}

function extractLastProcessorOutput(
  items: unknown,
  data: Record<string, unknown>
): ContentValue | null {
  if (!Array.isArray(items) || items.length === 0) return null
  for (let index = items.length - 1; index >= 0; index -= 1) {
    if (isInputLikeTerminalProcessor(items[index])) continue
    const extracted = extractTerminalCandidate(items[index], data, { suppressInputEcho: true })
    if (hasRenderableContentValue(extracted)) {
      return extracted
    }
  }
  return null
}

export function resolveTerminalResponseContent(
  data: Record<string, unknown> | null | undefined
): ContentValue {
  if (!data) return ''

  const canonicalTranscriptContent = extractFinalCanonicalTranscriptAssistantContent(data)
  const pipelineFinalResponse = extractTerminalCandidate(data.final_response, data, {
    suppressInputEcho: true,
  })
  const lastTerminalProcessorOutput = extractLastProcessorOutput(data.terminal_processors, data)

  return (
    canonicalTranscriptContent ||
    pipelineFinalResponse ||
    lastTerminalProcessorOutput ||
    ''
  )
}
