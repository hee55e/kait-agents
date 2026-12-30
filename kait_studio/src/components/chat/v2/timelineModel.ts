/**
 * v2 timeline model — DESIGN.md "Chat Session Rendering Grammar" (G0/G1).
 *
 * Pure data rules only. The frontend applies zero intelligence here: the unit
 * sequence is a deterministic fold over the canonical block list, so the same
 * blocks — whether accumulated live or rebuilt from history — always produce
 * the same timeline (G0 first invariant, by construction).
 */
import type { ChatBlock } from '../utils/messageHelpers'

/** Block types rendered as execution-card step rows. */
const STEP_BLOCK_TYPES = new Set([
  'thinking',
  'tool_call',
  'native_tool_call',
  'processor_start',
  'parallel_container',
])

export type TimelineRowStatus = 'running' | 'done' | 'error'

export interface TimelineStep {
  block: ChatBlock
  blockIndex: number
  status: TimelineRowStatus
  /** True only for the live tail step while the turn is still streaming. */
  isActive: boolean
}

export interface ExecutionCardUnit {
  kind: 'execution_card'
  key: string
  steps: TimelineStep[]
}

/** Assistant text flowing outside any card (intermediate or final answer). */
export interface AnswerUnit {
  kind: 'answer'
  key: string
  block: ChatBlock
  blockIndex: number
}

/** Full-width non-step blocks (errors, HITL, visuals) rendered between cards. */
export interface PassthroughUnit {
  kind: 'passthrough'
  key: string
  block: ChatBlock
  blockIndex: number
}

export type TimelineUnit = ExecutionCardUnit | AnswerUnit | PassthroughUnit

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/**
 * Step status from block facts alone. When the stream has ended nothing can be
 * running, so the non-streaming fallback settles every unfinished step.
 */
export function resolveStepStatus(block: ChatBlock, isStreaming: boolean): TimelineRowStatus {
  const record = block as unknown as Record<string, unknown>
  const status = typeof record.status === 'string' ? record.status : ''
  if (status === 'error' || Boolean(record.error)) return 'error'
  if (record.completed === true || status === 'completed') return 'done'
  if (record.result !== undefined && record.result !== null) return 'done'
  if (block.type === 'processor_start' && record.completed !== false) return 'done'
  return isStreaming ? 'running' : 'done'
}

export function buildTurnTimeline(blocks: ChatBlock[], isStreaming: boolean): TimelineUnit[] {
  const units: TimelineUnit[] = []
  let openCard: ExecutionCardUnit | null = null

  const closeCard = () => {
    if (openCard && openCard.steps.length > 0) units.push(openCard)
    openCard = null
  }

  blocks.forEach((block, blockIndex) => {
    const type = String(block?.type || '')
    if (!type) return

    if (type === 'content') {
      closeCard()
      units.push({ kind: 'answer', key: `answer:${blockIndex}`, block, blockIndex })
      return
    }

    if (STEP_BLOCK_TYPES.has(type)) {
      if (!openCard) {
        openCard = { kind: 'execution_card', key: `card:${blockIndex}`, steps: [] }
      }
      const isLastBlock = blockIndex === blocks.length - 1
      const status = resolveStepStatus(block, isStreaming)
      openCard.steps.push({
        block,
        blockIndex,
        status,
        isActive: isStreaming && isLastBlock && status === 'running',
      })
      return
    }

    closeCard()
    units.push({ kind: 'passthrough', key: `pass:${blockIndex}`, block, blockIndex })
  })

  closeCard()
  return units
}

export function isRenderableTimelineBlockType(type: string): boolean {
  return Boolean(type.trim())
}

export { STEP_BLOCK_TYPES }

export function timelineHasVisibleUnits(units: TimelineUnit[]): boolean {
  return units.length > 0
}

/** Stable render signature for memoization at the unit level. */
export function buildTimelineUnitKey(unit: TimelineUnit): string {
  if (unit.kind === 'execution_card') {
    return `${unit.key}:${unit.steps.length}:${unit.steps[unit.steps.length - 1]?.status ?? ''}`
  }
  return unit.key
}

export function extractDetailText(block: ChatBlock): string | null {
  const record = block as unknown as Record<string, unknown>
  const args = isRecord(record.arguments)
    ? record.arguments
    : isRecord(record.toolArgs)
      ? record.toolArgs
      : isRecord(record.data)
        ? record.data
        : null
  if (!args) return null
  for (const key of ['command', 'path', 'query', 'q', 'url', 'action', 'name', 'source']) {
    const value = args[key]
    if (typeof value === 'string' && value.trim()) {
      const singleLine = value.replace(/\s+/g, ' ').trim()
      return singleLine.length > 96 ? `${singleLine.slice(0, 95)}…` : singleLine
    }
  }
  return null
}
