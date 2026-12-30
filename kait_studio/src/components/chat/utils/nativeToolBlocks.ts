import type { ChatBlock, NativeToolCallBlock } from './messageHelpers'

export type NativeToolEventData = {
  tool_name?: unknown
  provider?: unknown
  native_tool_provider?: unknown
  provider_native_tool_name?: unknown
  attribution_provider?: unknown
  usage_observability?: unknown
  tool_call_id?: unknown
  call_id?: unknown
  approval_request_id?: unknown
  id?: unknown
}

export function pickNativeToolString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined
}

function stableStringify(value: unknown): string {
  if (value === undefined) {
    return 'undefined'
  }
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value) || ''
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stableStringify(item)).join(',')}]`
  }
  const record = value as Record<string, unknown>
  return `{${Object.keys(record)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`)
    .join(',')}}`
}

function normalizeIdentityLabel(value: unknown): string {
  return typeof value === 'string' && value.trim()
    ? value.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^_+|_+$/g, '') || 'tool'
    : 'tool'
}

function stableHash(value: string): string {
  let hash = 2166136261
  for (let i = 0; i < value.length; i += 1) {
    hash ^= value.charCodeAt(i)
    hash = Math.imul(hash, 16777619) >>> 0
  }
  return hash.toString(36)
}

export function resolveNativeToolIdentity(
  eventData: NativeToolEventData | undefined,
  dataPayload: Record<string, unknown> | undefined
): string | undefined {
  return (
    pickNativeToolString(dataPayload?.item_id) ||
    pickNativeToolString(dataPayload?.tool_id) ||
    pickNativeToolString(dataPayload?.tool_use_id) ||
    pickNativeToolString(dataPayload?.call_id) ||
    pickNativeToolString(dataPayload?.approval_request_id) ||
    pickNativeToolString(dataPayload?.id) ||
    pickNativeToolString(eventData?.tool_call_id) ||
    pickNativeToolString(eventData?.call_id) ||
    pickNativeToolString(eventData?.approval_request_id) ||
    pickNativeToolString(eventData?.id)
  )
}

export function buildNativeToolFallbackId(
  eventData: NativeToolEventData | undefined,
  dataPayload: Record<string, unknown> | undefined
): string {
  const toolName = normalizeIdentityLabel(eventData?.tool_name)
  const provider = normalizeIdentityLabel(eventData?.provider || eventData?.native_tool_provider)
  const payloadSignature = stableHash(stableStringify(dataPayload || {}))
  return `native_${provider}_${toolName}_${payloadSignature}`
}

export function buildRunningNativeToolBlock(
  eventData: NativeToolEventData | undefined,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined,
  statusMessage?: string
): NativeToolCallBlock {
  return {
    type: 'native_tool_call',
    toolName: pickNativeToolString(eventData?.tool_name) || '',
    provider: pickNativeToolString(eventData?.provider),
    nativeToolProvider: pickNativeToolString(eventData?.native_tool_provider),
    providerNativeToolName: pickNativeToolString(eventData?.provider_native_tool_name),
    attributionProvider: pickNativeToolString(eventData?.attribution_provider),
    usageObservability: pickNativeToolString(eventData?.usage_observability),
    data: dataPayload || {},
    callId: nativeCallId,
    timestamp: new Date().toISOString(),
    status: 'running',
    startTime: Date.now(),
    completed: false,
    statusMessage,
  }
}

export function mergeNativeToolCallStartBlock(
  block: NativeToolCallBlock,
  eventData: NativeToolEventData | undefined,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined
): NativeToolCallBlock {
  return {
    ...block,
    data: {
      ...(block.data || {}),
      ...(dataPayload || {}),
    },
    provider: pickNativeToolString(eventData?.provider) || block.provider,
    nativeToolProvider: pickNativeToolString(eventData?.native_tool_provider) || block.nativeToolProvider,
    providerNativeToolName: pickNativeToolString(eventData?.provider_native_tool_name) || block.providerNativeToolName,
    attributionProvider: pickNativeToolString(eventData?.attribution_provider) || block.attributionProvider,
    usageObservability: pickNativeToolString(eventData?.usage_observability) || block.usageObservability,
    toolName: pickNativeToolString(eventData?.tool_name) || block.toolName,
    callId: block.callId || nativeCallId,
    status: block.completed ? block.status : 'running',
    completed: block.completed || false,
  }
}

function normalizeNativeToolResultStatus(
  dataPayload: Record<string, unknown> | undefined
): 'completed' | 'error' {
  const rawStatus = pickNativeToolString(dataPayload?.status)?.toLowerCase()
  if (
    rawStatus === 'failed' ||
    rawStatus === 'failure' ||
    rawStatus === 'error' ||
    rawStatus === 'incomplete' ||
    rawStatus === 'cancelled' ||
    rawStatus === 'canceled'
  ) {
    return 'error'
  }
  if (dataPayload?.error) return 'error'
  return 'completed'
}

function resolveNativeToolError(dataPayload: Record<string, unknown> | undefined): string | undefined {
  const rawError = dataPayload?.error
  if (typeof rawError === 'string' && rawError.trim()) return rawError.trim()
  if (rawError && typeof rawError === 'object') {
    const errorRecord = rawError as Record<string, unknown>
    const message = pickNativeToolString(errorRecord.message) || pickNativeToolString(errorRecord.code)
    if (message) return message
    try {
      return JSON.stringify(rawError)
    } catch {
      return 'native tool failed'
    }
  }
  return pickNativeToolString(dataPayload?.message)
}

export function buildCompletedNativeToolBlock(
  eventData: NativeToolEventData | undefined,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined
): NativeToolCallBlock {
  const status = normalizeNativeToolResultStatus(dataPayload)
  const error = status === 'error' ? resolveNativeToolError(dataPayload) : undefined
  return {
    type: 'native_tool_call',
    toolName: pickNativeToolString(eventData?.tool_name) || '',
    provider: pickNativeToolString(eventData?.provider),
    nativeToolProvider: pickNativeToolString(eventData?.native_tool_provider),
    providerNativeToolName: pickNativeToolString(eventData?.provider_native_tool_name),
    attributionProvider: pickNativeToolString(eventData?.attribution_provider),
    usageObservability: pickNativeToolString(eventData?.usage_observability),
    data: dataPayload || {},
    result: dataPayload || {},
    callId: nativeCallId,
    timestamp: new Date().toISOString(),
    status,
    completed: true,
    ...(error ? { error } : {}),
  }
}

export function mergeNativeToolUpdateBlock(
  block: NativeToolCallBlock,
  dataPayload: Record<string, unknown> | undefined
): NativeToolCallBlock {
  return {
    ...block,
    data: {
      ...(block.data || {}),
      ...(dataPayload || {}),
    },
    statusMessage: pickNativeToolString(dataPayload?.status),
  }
}

export function mergeNativeToolResultBlock(
  block: NativeToolCallBlock,
  eventData: NativeToolEventData | undefined,
  nativeCallId: string,
  dataPayload: Record<string, unknown> | undefined,
  replaceCallId = false
): NativeToolCallBlock {
  const status = normalizeNativeToolResultStatus(dataPayload)
  const error = status === 'error' ? resolveNativeToolError(dataPayload) : undefined
  return {
    ...block,
    nativeToolProvider: pickNativeToolString(eventData?.native_tool_provider) || block.nativeToolProvider,
    providerNativeToolName: pickNativeToolString(eventData?.provider_native_tool_name) || block.providerNativeToolName,
    attributionProvider: pickNativeToolString(eventData?.attribution_provider) || block.attributionProvider,
    usageObservability: pickNativeToolString(eventData?.usage_observability) || block.usageObservability,
    provider: pickNativeToolString(eventData?.provider) || block.provider,
    toolName: pickNativeToolString(eventData?.tool_name) || block.toolName,
    callId: replaceCallId ? nativeCallId : block.callId || nativeCallId,
    data: {
      ...(block.data || {}),
      ...(dataPayload || {}),
    },
    result: dataPayload || {},
    completed: true,
    status,
    error,
  }
}

export function findNativeToolCallIndex(
  blocks: ChatBlock[],
  nativeCallId: string | undefined,
  toolName: unknown,
  allowToolNameFallback = false
): number {
  if (nativeCallId) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i]
      if (block.type !== 'native_tool_call') continue
      const nativeBlock = block as NativeToolCallBlock
      const blockIdentity = resolveNativeToolIdentity(
        { tool_call_id: nativeBlock.callId },
        nativeBlock.data
      )
      if (blockIdentity === nativeCallId) return i
    }
  }

  const normalizedToolName = pickNativeToolString(toolName)
  if (allowToolNameFallback && normalizedToolName) {
    for (let i = blocks.length - 1; i >= 0; i -= 1) {
      const block = blocks[i]
      if (block.type !== 'native_tool_call') continue
      const nativeBlock = block as NativeToolCallBlock
      if (nativeBlock.toolName === normalizedToolName && !nativeBlock.completed) return i
    }
  }

  return -1
}
