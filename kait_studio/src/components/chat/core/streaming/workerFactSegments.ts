import type { ChatBlock } from '../../utils/messageHelpers'
import type { SSEEventData } from '../types'

interface WorkerFactSegmentContext {
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  patchCurrentTurnAssistantBlocks: (
    sessionKey: string | null | undefined,
    updater: (blocks: ChatBlock[]) => ChatBlock[],
    options?: { allowCreate?: boolean; allowReuseCompletedCurrentTurnOwner?: boolean; eventType?: string | null }
  ) => void
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function candidatePayloads(data: SSEEventData | undefined): Record<string, unknown>[] {
  const out: Record<string, unknown>[] = []
  const seen = new Set<unknown>()
  const visit = (value: unknown, depth = 0) => {
    if (depth > 5 || seen.has(value)) return
    seen.add(value)
    const record = asRecord(value)
    if (!record) return
    out.push(record)
    ;['data', 'payload', 'result', 'output', 'message'].forEach((key) => visit(record[key], depth + 1))
  }
  visit(data)
  return out
}

function isWorkerFactEvent(eventType: string | null | undefined, data: SSEEventData | undefined): boolean {
  const normalized = String(eventType || data?.event || data?.type || '').trim().toLowerCase()
  if (normalized === 'worker_fact') return true
  return candidatePayloads(data).some((record) => String(record.event_type || record.type || '').trim().toLowerCase() === 'worker_fact')
}

function extractStudioSegments(data: SSEEventData | undefined): Record<string, unknown>[] {
  if (!data) return []
  for (const payload of candidatePayloads(data)) {
    const direct = payload.studio_segments
    if (Array.isArray(direct)) return direct.filter(Boolean) as Record<string, unknown>[]

    const nestedResult = asRecord(payload.result)
    const nestedData = asRecord(nestedResult?.data)
    const nestedSegments = nestedData?.studio_segments
    if (Array.isArray(nestedSegments)) return nestedSegments.filter(Boolean) as Record<string, unknown>[]

    const payloadData = asRecord(payload.data)
    const resultFromPayloadData = asRecord(payloadData?.result)
    const resultData = asRecord(resultFromPayloadData?.data)
    const resultSegments = resultData?.studio_segments
    if (Array.isArray(resultSegments)) return resultSegments.filter(Boolean) as Record<string, unknown>[]
  }
  return []
}

function segmentIdentity(segment: Record<string, unknown>): string {
  const type = String(segment.type || '')
  // Producers put the distinguishing value under different keys: image_generation
  // segments carry `image_url` (NOT `url`) and no `content`, video/file carry
  // `url` + `content.path`, audio carries `audio_url`, etc.  Reading only
  // `url`/`content.path` made every image_generation segment key to
  // "image_generation||||", so a batch of distinct images collapsed to one.
  const url = String(
    segment.url ||
      segment.image_url ||
      segment.audio_url ||
      segment.video_url ||
      segment.file_url ||
      segment.src ||
      ''
  )
  const content = asRecord(segment.content)
  const path = String(content?.path || '')
  const title = String(segment.title || '')
  const component = String(segment.component || '')
  // Last-resort disambiguator: when the segment carries no url/path, fall back to
  // its raw textual content so two distinct text-bearing segments never collide
  // on an all-empty key.
  const contentText = typeof segment.content === 'string' ? segment.content : ''
  return [type, url, path, title, component, contentText].join('|')
}

function segmentToBlock(segment: Record<string, unknown>): ChatBlock | null {
  const type = String(segment.type || '').trim()
  if (!type) return null
  const timestamp = typeof segment.timestamp === 'string' ? segment.timestamp : new Date().toISOString()
  if (type === 'visual_block') {
    return {
      type: 'visual_block',
      component: String(segment.component || ''),
      title: typeof segment.title === 'string' ? segment.title : undefined,
      data: segment.data ?? segment.content ?? segment,
      timestamp,
    } as ChatBlock
  }
  return {
    ...segment,
    type,
    timestamp,
    rawSegment: segment as any,
  } as unknown as ChatBlock
}

export function extractWorkerFactStudioBlocks(data: SSEEventData | undefined): ChatBlock[] {
  return extractStudioSegments(data)
    .map(segmentToBlock)
    .filter(Boolean) as ChatBlock[]
}

export function appendUniqueStudioBlocks(existing: ChatBlock[], incoming: ChatBlock[]): ChatBlock[] {
  if (!incoming.length) return existing
  const seen = new Set(
    existing.map((block) => segmentIdentity(block as unknown as Record<string, unknown>))
  )
  const additions = incoming.filter((block) => {
    const key = segmentIdentity(block as unknown as Record<string, unknown>)
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
  return additions.length ? [...existing, ...additions] : existing
}

function extractWorkerFactPayload(data: SSEEventData | undefined): Record<string, unknown> | null {
  const payloads = candidatePayloads(data)
  for (const payload of payloads) {
    if (payload.tool_call_id || payload.tool_use_id) {
      if ('result' in payload || 'output' in payload || 'content' in payload) return payload
    }
  }
  for (const payload of payloads) {
    const eventType = String(payload.event_type || payload.type || '').trim().toLowerCase()
    if (eventType === 'worker_fact') return payload
  }
  return null
}

function extractWorkerFactToolCallId(data: SSEEventData | undefined): string {
  const payload = extractWorkerFactPayload(data)
  return String(payload?.tool_call_id || payload?.tool_use_id || payload?.call_id || '').trim()
}

function isDelegationToolBlock(block: ChatBlock, toolCallId: string): boolean {
  if (block.type !== 'tool_call') return false
  const record = block as unknown as Record<string, unknown>
  const callId = String(record.callId || record.tool_call_id || '').trim()
  if (toolCallId && callId === toolCallId) return true
  if (toolCallId) return false
  const toolName = String(record.toolName || record.tool_name || '').trim()
  return toolName === 'delegate_task' || toolName === 'ai_network'
}

function patchWorkerFactToolResult(existing: ChatBlock[], data: SSEEventData | undefined): ChatBlock[] {
  const toolCallId = extractWorkerFactToolCallId(data)
  if (!toolCallId) return existing

  for (let index = existing.length - 1; index >= 0; index -= 1) {
    const block = existing[index]
    if (!isDelegationToolBlock(block, toolCallId)) continue

    // A worker_fact is a separate terminal-delivery surface.  It must not rewrite
    // the earlier delegate/ai_network tool row after that row already returned a
    // timeout/ack/status result; otherwise Studio appears to mutate the old tool
    // result and duplicates the same worker answer again beside fetch_result.
    return existing
  }
  return existing
}

export function handleWorkerFactStudioSegments(context: WorkerFactSegmentContext): boolean {
  if (!isWorkerFactEvent(context.eventType, context.data)) return false
  const blocks = extractWorkerFactStudioBlocks(context.data)
  context.patchCurrentTurnAssistantBlocks(
    context.resolvedSessionKey,
    (existing) => appendUniqueStudioBlocks(patchWorkerFactToolResult(existing, context.data), blocks),
    { allowCreate: false, allowReuseCompletedCurrentTurnOwner: true, eventType: context.eventType || 'worker_fact' }
  )
  return true
}
