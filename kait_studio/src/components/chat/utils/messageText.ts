export interface MessageTextLike {
  content?: unknown
  blocks?: unknown
}

const STRUCTURED_FALLBACK_DEPTH_LIMIT = 3
const STRUCTURED_FALLBACK_ENTRY_LIMIT = 6
const SESSION_COMPACTION_STATE_KIND = 'session_compaction_state'

function normalizeTrimmedText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeScalar(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function appendUnique(target: string[], candidate: string): void {
  const normalized = candidate.trim()
  if (!normalized) return
  if (!target.includes(normalized)) {
    target.push(normalized)
  }
}

function extractVisibleTextFromContentPart(part: unknown): string {
  if (typeof part === 'string') return part
  if (!part || typeof part !== 'object') return ''

  const record = part as Record<string, unknown>
  const type = normalizeTrimmedText(record.type).toLowerCase()
  const kind = normalizeTrimmedText(record.kind).toLowerCase()

  if (kind === SESSION_COMPACTION_STATE_KIND) {
    return ''
  }

  if (
    type &&
    !['text', 'input_text', 'output_text', 'markdown'].includes(type) &&
    kind &&
    !['text', 'markdown', 'message'].includes(kind)
  ) {
    return ''
  }

  if (typeof record.text === 'string') return record.text
  if (typeof record.content === 'string') return record.content
  return ''
}

function extractFallbackTextFromContentPart(part: unknown): string {
  if (typeof part === 'string') return part
  if (!part || typeof part !== 'object') return ''

  const record = part as Record<string, unknown>
  return (
    normalizeTrimmedText(record.text) ||
    normalizeTrimmedText(record.content) ||
    normalizeTrimmedText(record.url) ||
    normalizeTrimmedText(record.file_url) ||
    normalizeTrimmedText(record.reference) ||
    normalizeTrimmedText((record.image_url as { url?: unknown } | undefined)?.url) ||
    normalizeTrimmedText(record.audio_url) ||
    normalizeTrimmedText(record.video_url)
  )
}

function extractPrimaryTextFromContentLikeValue(value: unknown): string {
  if (typeof value === 'string') return value
  if (!Array.isArray(value)) return ''

  return value
    .map((part) => extractVisibleTextFromContentPart(part))
    .filter((text) => text.length > 0)
    .join('')
}

function extractPrimaryTextFragmentsFromBlock(block: unknown): string[] {
  if (!block || typeof block !== 'object') return []

  const record = block as Record<string, unknown>
  const type = normalizeTrimmedText(record.type).toLowerCase()
  const renderSlot = (
    normalizeTrimmedText(record.renderSlot) || normalizeTrimmedText(record.render_slot)
  ).toLowerCase()

  if (type === 'parallel_container') {
    const slots = Array.isArray(record.slots) ? record.slots : []
    return slots.flatMap((slot) => {
      if (!slot || typeof slot !== 'object') return []
      const slotBlocks = (slot as Record<string, unknown>).blocks
      if (!Array.isArray(slotBlocks)) return []
      return slotBlocks.flatMap(extractPrimaryTextFragmentsFromBlock)
    })
  }

  if (!['content', 'text', 'markdown'].includes(type) && renderSlot !== 'content') {
    return []
  }

  const candidates = [
    extractPrimaryTextFromContentLikeValue(record.content),
    extractPrimaryTextFromContentLikeValue(record.text),
    extractPrimaryTextFromContentLikeValue(record.summary),
    extractPrimaryTextFromContentLikeValue(record.message),
  ]

  return candidates.filter((text) => text.trim().length > 0)
}

function extractPrimaryTextFromBlock(block: unknown): string {
  return extractPrimaryTextFragmentsFromBlock(block).join('\n\n').trim()
}

function extractTextFromStructuredValue(value: unknown, depth = 0): string[] {
  if (depth > STRUCTURED_FALLBACK_DEPTH_LIMIT || value == null) return []

  const scalar = normalizeScalar(value)
  if (scalar) return [scalar]

  if (Array.isArray(value)) {
    const collected: string[] = []
    value.slice(0, STRUCTURED_FALLBACK_ENTRY_LIMIT).forEach((entry) => {
      extractTextFromStructuredValue(entry, depth + 1).forEach((text) => {
        appendUnique(collected, text)
      })
    })
    return collected
  }

  if (typeof value !== 'object') return []

  const record = value as Record<string, unknown>
  const collected: string[] = []
  const preferredKeys = [
    'message',
    'summary',
    'text',
    'content',
    'error',
    'error_message',
    'statusMessage',
    'details',
    'answer',
  ]

  preferredKeys.forEach((key) => {
    extractTextFromStructuredValue(record[key], depth + 1).forEach((text) => {
      appendUnique(collected, text)
    })
  })

  if (collected.length > 0) return collected.slice(0, STRUCTURED_FALLBACK_ENTRY_LIMIT)

  const nestedKeys = ['result', 'output', 'data', 'payload', 'response', 'value']
  nestedKeys.forEach((key) => {
    extractTextFromStructuredValue(record[key], depth + 1).forEach((text) => {
      appendUnique(collected, text)
    })
  })

  return collected.slice(0, STRUCTURED_FALLBACK_ENTRY_LIMIT)
}

function extractFallbackTextFromBlock(block: unknown): string {
  if (!block || typeof block !== 'object') return ''

  const record = block as Record<string, unknown>
  const lines: string[] = []
  const toolName =
    normalizeTrimmedText(record.toolName) ||
    normalizeTrimmedText(record.tool_name) ||
    normalizeTrimmedText(record.processorName) ||
    normalizeTrimmedText(record.processor_name)
  const directContent = normalizeTrimmedText(record.content)
  const directSummary = normalizeTrimmedText(record.summary)
  const directMessage =
    normalizeTrimmedText(record.message) ||
    normalizeTrimmedText(record.error) ||
    normalizeTrimmedText(record.error_message)

  if (toolName) appendUnique(lines, toolName)
  if (directContent) appendUnique(lines, directContent)
  if (directSummary) appendUnique(lines, directSummary)
  if (directMessage) appendUnique(lines, directMessage)

  const structuredCandidates = [
    record.result,
    record.output,
    record.data,
    record.payload,
    record.response,
  ]

  structuredCandidates.forEach((candidate) => {
    extractTextFromStructuredValue(candidate).forEach((text) => {
      appendUnique(lines, text)
    })
  })

  return lines.slice(0, STRUCTURED_FALLBACK_ENTRY_LIMIT).join('\n').trim()
}

export function extractMessageText(message?: MessageTextLike): string {
  if (!message) return ''

  const { content, blocks } = message

  if (typeof content === 'string') {
    return content
  }

  if (Array.isArray(content)) {
    const joined = content
      .map((part) => extractVisibleTextFromContentPart(part))
      .filter((value) => value.length > 0)
      .join('')

    if (joined.trim().length > 0) {
      return joined
    }
  }

  if (Array.isArray(blocks)) {
    const joined = blocks
      .map((block) => extractPrimaryTextFromBlock(block))
      .filter((value) => value.length > 0)
      .join('\n\n')
      .trim()

    if (joined) {
      return joined
    }
  }

  return ''
}

export function extractFallbackMessageText(message?: MessageTextLike): string {
  const directText = extractMessageText(message)
  if (directText) return directText
  if (!message) return ''

  if (Array.isArray(message.content)) {
    const joined = message.content
      .map((part) => extractFallbackTextFromContentPart(part))
      .filter((value) => value.length > 0)
      .join('\n\n')
      .trim()

    if (joined) return joined
  }

  if (Array.isArray(message.blocks)) {
    const joined = message.blocks
      .map((block) => extractFallbackTextFromBlock(block))
      .filter((value) => value.length > 0)
      .join('\n\n')
      .trim()

    if (joined) return joined
  }

  return ''
}

const FINAL_RESPONSE_BLOCK_TYPES = new Set(['content', 'text', 'markdown'])
const FINAL_RESPONSE_ACTIVITY_BLOCK_TYPES = new Set([
  'thinking',
  'tool_call',
  'tool_output',
  'native_tool_call',
  'processor_start',
  'script_result',
  'api_response',
  'image_generation',
  'video_generation',
  'audio_generation',
  'perception_log',
  'hitl_request',
  'error',
])

function resolveFinalResponseBlockKind(block: unknown): 'answer' | 'activity' | 'neutral' {
  if (!block || typeof block !== 'object') return 'neutral'

  const record = block as Record<string, unknown>
  const type = normalizeTrimmedText(record.type).toLowerCase()
  const renderSlot = (
    normalizeTrimmedText(record.renderSlot) || normalizeTrimmedText(record.render_slot)
  ).toLowerCase()

  if (type === 'parallel_container') return 'answer'
  if (FINAL_RESPONSE_BLOCK_TYPES.has(type) || renderSlot === 'content') return 'answer'
  if (FINAL_RESPONSE_ACTIVITY_BLOCK_TYPES.has(type)) return 'activity'
  return 'neutral'
}

/**
 * Final response text only: the last contiguous answer run of a turn, without
 * the intermediate explanations, thinking spans, tool calls and receipts that
 * the full-trace copy keeps. Returns '' when the turn has no terminal answer
 * text (for example the turn ended on tool activity) so callers can fall back
 * to the full trace instead of copying a mid-turn explanation as the answer.
 */
export function extractFinalResponseText(message?: MessageTextLike): string {
  if (!message) return ''

  const blocks = Array.isArray(message.blocks) ? message.blocks : []

  if (blocks.length === 0) {
    return extractMessageText(message)
  }

  let runEnd = -1
  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    if (resolveFinalResponseBlockKind(blocks[index]) === 'answer') {
      runEnd = index
      break
    }
  }
  if (runEnd < 0) return ''

  // A turn that ends on tool/thinking activity has no written final answer yet.
  for (let index = runEnd + 1; index < blocks.length; index += 1) {
    if (resolveFinalResponseBlockKind(blocks[index]) === 'activity') return ''
  }

  const fragments: string[] = []
  for (let index = runEnd; index >= 0; index -= 1) {
    if (resolveFinalResponseBlockKind(blocks[index]) !== 'answer') break
    fragments.unshift(...extractPrimaryTextFragmentsFromBlock(blocks[index]))
  }

  return fragments
    .filter((text) => text.trim().length > 0)
    .join('\n\n')
    .trim()
}
