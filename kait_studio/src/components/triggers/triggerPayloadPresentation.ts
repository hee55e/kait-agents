export type TriggerPayloadContentState = 'content' | 'empty' | 'raw-only' | 'invalid'

export interface TriggerPayloadPresentation {
  state: TriggerPayloadContentState
  userInput: string
  summary: string | null
  inputType: string | null
  attachmentCount: number
  extraFieldCount: number
  hasRawPayload: boolean
  rawPayload: unknown
}

const KNOWN_PAYLOAD_FIELDS = new Set(['user_input', 'input_type', 'attachments'])

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value && typeof value === 'object' && !Array.isArray(value))

const normalizeMarkdownLine = (line: string): string =>
  line
    .replace(/^\s{0,3}#{1,6}\s+/, '')
    .replace(/^\s*>\s?/, '')
    .replace(/^\s*(?:[-*+] |\d+[.)] )/, '')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/`{1,3}([^`]+)`{1,3}/g, '$1')
    .replace(/<[^>]+>/g, ' ')
    .replace(/[~*_]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()

const truncateSummary = (value: string, maxLength: number): string => {
  if (value.length <= maxLength) return value
  const clipped = value.slice(0, Math.max(1, maxLength - 1)).trimEnd()
  return `${clipped}…`
}

export const buildTriggerContentSummary = (content: string, maxLength = 180): string | null => {
  const lines = content.replace(/\r\n?/g, '\n').split('\n')
  const blocks: string[] = []
  let current: string[] = []
  let inFence = false

  const flush = () => {
    const block = current.join(' ').replace(/\s+/g, ' ').trim()
    if (block) blocks.push(block)
    current = []
  }

  for (const rawLine of lines) {
    const trimmed = rawLine.trim()
    if (/^(```|~~~)/.test(trimmed)) {
      flush()
      inFence = !inFence
      continue
    }
    if (inFence) continue
    if (!trimmed) {
      flush()
      if (blocks.length >= 2) break
      continue
    }

    const normalized = normalizeMarkdownLine(rawLine)
    if (!normalized) continue

    const isHeading = /^\s{0,3}#{1,6}\s+/.test(rawLine)
    if (isHeading) {
      flush()
      blocks.push(normalized)
      if (blocks.length >= 2) break
      continue
    }
    current.push(normalized)
  }

  if (blocks.length < 2) flush()
  const summary = blocks.slice(0, 2).join(blocks.length > 1 ? ' — ' : '').trim()
  return summary ? truncateSummary(summary, maxLength) : null
}

export const buildTriggerPayloadPresentation = (payload: unknown): TriggerPayloadPresentation => {
  if (payload == null) {
    return {
      state: 'empty',
      userInput: '',
      summary: null,
      inputType: null,
      attachmentCount: 0,
      extraFieldCount: 0,
      hasRawPayload: false,
      rawPayload: payload,
    }
  }

  if (!isRecord(payload)) {
    return {
      state: 'invalid',
      userInput: '',
      summary: null,
      inputType: null,
      attachmentCount: 0,
      extraFieldCount: 0,
      hasRawPayload: true,
      rawPayload: payload,
    }
  }

  const keys = Object.keys(payload)
  const rawUserInput = payload.user_input
  const hasUserInputField = Object.prototype.hasOwnProperty.call(payload, 'user_input')
  const userInput = typeof rawUserInput === 'string' ? rawUserInput : ''
  const normalizedUserInput = userInput.trim()
  const inputType = typeof payload.input_type === 'string' && payload.input_type.trim()
    ? payload.input_type.trim()
    : null
  const attachmentCount = Array.isArray(payload.attachments) ? payload.attachments.length : 0
  const extraFieldCount = keys.filter((key) => !KNOWN_PAYLOAD_FIELDS.has(key)).length
  const hasRawPayload = keys.length > 0

  let state: TriggerPayloadContentState = 'empty'
  if (hasUserInputField && typeof rawUserInput !== 'string') {
    state = 'invalid'
  } else if (normalizedUserInput) {
    state = 'content'
  } else if (hasRawPayload && (inputType || attachmentCount > 0 || extraFieldCount > 0)) {
    state = 'raw-only'
  }

  return {
    state,
    userInput,
    summary: normalizedUserInput ? buildTriggerContentSummary(userInput) : null,
    inputType,
    attachmentCount,
    extraFieldCount,
    hasRawPayload,
    rawPayload: payload,
  }
}

export const serializeTriggerPayload = (payload: unknown): string => {
  try {
    const serialized = JSON.stringify(payload, null, 2)
    return serialized ?? String(payload)
  } catch {
    return String(payload)
  }
}
