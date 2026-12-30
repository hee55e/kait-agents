import React, { type ErrorInfo, type ReactNode } from 'react'

interface MessageLike {
  message_id?: unknown
  role?: unknown
  content?: unknown
  blocks?: unknown
}

interface ChatMessageRenderBoundaryProps {
  message?: MessageLike
  children: ReactNode
}

interface ChatMessageRenderBoundaryState {
  hasError: boolean
}

const STRUCTURED_FALLBACK_DEPTH_LIMIT = 3
const STRUCTURED_FALLBACK_ENTRY_LIMIT = 6

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeScalar(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function extractTextFromContentPart(part: unknown): string {
  if (!part || typeof part !== 'object') return ''
  const record = part as Record<string, unknown>
  return (
    normalizeText(record.text) ||
    normalizeText(record.content) ||
    normalizeText(record.url) ||
    normalizeText(record.file_url) ||
    normalizeText(record.reference) ||
    normalizeText((record.image_url as { url?: unknown } | undefined)?.url) ||
    normalizeText(record.audio_url) ||
    normalizeText(record.video_url)
  )
}

function appendUnique(target: string[], candidate: string): void {
  const normalized = candidate.trim()
  if (!normalized) return
  if (!target.includes(normalized)) {
    target.push(normalized)
  }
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

function extractTextFromBlock(block: unknown): string {
  if (!block || typeof block !== 'object') return ''
  const record = block as Record<string, unknown>
  const lines: string[] = []
  const toolName =
    normalizeText(record.toolName) ||
    normalizeText(record.tool_name) ||
    normalizeText(record.processorName) ||
    normalizeText(record.processor_name)
  const directContent = normalizeText(record.content)
  const directSummary = normalizeText(record.summary)
  const directMessage =
    normalizeText(record.message) ||
    normalizeText(record.error) ||
    normalizeText(record.error_message)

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

function extractFallbackText(message?: MessageLike): string {
  if (!message) return ''

  const content = message.content
  if (typeof content === 'string') {
    const normalized = content.trim()
    if (normalized) return normalized
  }

  if (Array.isArray(content)) {
    const joined = content
      .map((part) => extractTextFromContentPart(part))
      .filter((value) => value.length > 0)
      .join('\n\n')
      .trim()
    if (joined) return joined
  }

  if (Array.isArray(message.blocks)) {
    const joined = message.blocks
      .map((block) => extractTextFromBlock(block))
      .filter((value) => value.length > 0)
      .join('\n\n')
      .trim()
    if (joined) return joined
  }

  return ''
}

function buildMessageSignature(message?: MessageLike): string {
  if (!message) return ''

  const messageId = normalizeText(message.message_id)
  const role = normalizeText(message.role)
  const fallbackText = extractFallbackText(message)
  const blockSignature = Array.isArray(message.blocks)
    ? message.blocks
      .map((block) => {
        if (!block || typeof block !== 'object') return ''
        const record = block as Record<string, unknown>
        const type = normalizeText(record.type)
        const toolName = normalizeText(record.toolName) || normalizeText(record.tool_name)
        const status = normalizeText(record.status)
        const renderSlot = normalizeText(record.renderSlot)
        const blockText = extractTextFromBlock(block)
        return [type, toolName, status, renderSlot, blockText].join(':')
      })
      .join('|')
    : ''

  return `${messageId}|${role}|${blockSignature}|${fallbackText}`
}

function summarizeBlocks(blocks: unknown): Array<Record<string, unknown>> | undefined {
  if (!Array.isArray(blocks)) return undefined
  return blocks.slice(0, STRUCTURED_FALLBACK_ENTRY_LIMIT).map((block) => {
    if (!block || typeof block !== 'object') {
      return {}
    }
    const record = block as Record<string, unknown>
    const summary: Record<string, unknown> = {
      hasContent: normalizeText(record.content).length > 0,
      hasResult: record.result !== undefined,
    }
    const type = normalizeText(record.type)
    const toolName = normalizeText(record.toolName) || normalizeText(record.tool_name)
    const status = normalizeText(record.status)
    const renderSlot = normalizeText(record.renderSlot)
    if (type) summary.type = type
    if (toolName) summary.toolName = toolName
    if (status) summary.status = status
    if (renderSlot) summary.renderSlot = renderSlot
    return summary
  })
}

export default class ChatMessageRenderBoundary extends React.Component<
  ChatMessageRenderBoundaryProps,
  ChatMessageRenderBoundaryState
> {
  state: ChatMessageRenderBoundaryState = {
    hasError: false,
  }

  static getDerivedStateFromError(): ChatMessageRenderBoundaryState {
    return { hasError: true }
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    const payload: Record<string, unknown> = {
      error,
      componentStack: info.componentStack,
    }
    const messageId = normalizeText(this.props.message?.message_id)
    const role = normalizeText(this.props.message?.role)
    const blocks = summarizeBlocks(this.props.message?.blocks)
    if (messageId) payload.messageId = messageId
    if (role) payload.role = role
    if (blocks) payload.blocks = blocks
    console.error('[ChatMessageRenderBoundary] Message render failed:', payload)
  }

  componentDidUpdate(prevProps: ChatMessageRenderBoundaryProps): void {
    if (!this.state.hasError) return

    const previousSignature = buildMessageSignature(prevProps.message)
    const nextSignature = buildMessageSignature(this.props.message)
    if (previousSignature !== nextSignature) {
      this.setState({ hasError: false })
    }
  }

  render(): ReactNode {
    if (!this.state.hasError) {
      return this.props.children
    }

    const fallbackText = extractFallbackText(this.props.message)

    return (
      <div
        role="alert"
        className="my-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-ide-text"
      >
        <div className="font-medium text-amber-200">Message render failed</div>
        {fallbackText ? (
          <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-ide-text">
            {fallbackText}
          </pre>
        ) : (
          <div className="mt-2 text-xs text-ide-muted">No recoverable raw text was available.</div>
        )}
      </div>
    )
  }
}
