export type ToolRenderSlot = 'tool_call' | 'skeleton' | 'tool_output'
export type ToolVisualStatus = 'running' | 'done' | 'error' | 'interrupted'
export type ToolSkeletonKind = 'image' | 'video' | 'audio' | 'default'

export interface ToolSkeletonStateInput {
  status?: string
  completed?: boolean
  renderSlot?: ToolRenderSlot | string
  outputType?: string
}

export interface ToolSkeletonState {
  status: ToolVisualStatus
  showSkeleton: boolean
  skeletonKind: ToolSkeletonKind
  isMedia: boolean
  slot: ToolRenderSlot | 'unknown'
}

const ERROR_STATUSES = new Set([
  'error',
  'failed',
  'failure',
  'cancelled',
  'canceled',
  'aborted',
  'timeout',
])
const DONE_STATUSES = new Set(['completed', 'complete', 'done', 'success', 'succeeded', 'ok'])
// A tool call cut off before it returned a durable result. It is neither a
// success nor a confirmed failure: the call may have started and its outcome is
// unknown, so it must not render as a completed check.
const INTERRUPTED_STATUSES = new Set(['interrupted', 'outcome_unknown', 'outcome-unknown'])
const RUNNING_STATUSES = new Set([
  'running',
  'generating',
  'pending',
  'in_progress',
  'in-progress',
  'processing',
  'active',
  'queued',
  'streaming',
  'downloading',
  'tool_calling',
])

function normalizeToken(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.trim().toLowerCase()
}

function normalizeSlot(slot: unknown): ToolRenderSlot | 'unknown' {
  const normalized = normalizeToken(slot)
  if (normalized === 'tool_call' || normalized === 'skeleton' || normalized === 'tool_output') {
    return normalized
  }
  return 'unknown'
}

export function resolveToolSkeletonKind(outputType: unknown): ToolSkeletonKind {
  const normalized = normalizeToken(outputType)
  if (!normalized) return 'default'
  if (normalized.includes('image')) return 'image'
  if (normalized.includes('video')) return 'video'
  if (normalized.includes('audio')) return 'audio'
  return 'default'
}

export function resolveToolVisualStatus(
  input: ToolSkeletonStateInput,
  hasError = false
): ToolVisualStatus {
  const normalizedStatus = normalizeToken(input.status)
  if (hasError || ERROR_STATUSES.has(normalizedStatus)) return 'error'
  if (INTERRUPTED_STATUSES.has(normalizedStatus)) return 'interrupted'
  if (input.completed === true || DONE_STATUSES.has(normalizedStatus)) return 'done'
  if (RUNNING_STATUSES.has(normalizedStatus)) return 'running'
  if (input.completed === false) return 'running'
  if (!normalizedStatus) return 'running'
  return 'done'
}

export function resolveToolSkeletonState(
  input: ToolSkeletonStateInput,
  hasError = false
): ToolSkeletonState {
  const status = resolveToolVisualStatus(input, hasError)
  const skeletonKind = resolveToolSkeletonKind(input.outputType)
  const slot = normalizeSlot(input.renderSlot)
  return {
    status,
    showSkeleton: status === 'running',
    skeletonKind,
    isMedia: skeletonKind !== 'default',
    slot,
  }
}
