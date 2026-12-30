import type { Block } from '../model/types'

interface NodeNameState {
  nodeNameById: Map<string, string>
}

export function toOptionalNumber(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return undefined
}

export function resolveBlockSequence(block: Block): number | undefined {
  const sequence = toOptionalNumber((block as { sequence?: unknown }).sequence)
  if (sequence !== undefined) return sequence
  return toOptionalNumber(block.step)
}

export function resolveBlockStep(block: Block): number | undefined {
  return toOptionalNumber(block.step)
}

export function resolveNodeLabel(state: NodeNameState, nodeId?: string): string {
  if (!nodeId) return 'Unknown'
  return state.nodeNameById.get(nodeId) || shortenId(nodeId)
}

function shortenId(value: string): string {
  return value.length > 12 ? `${value.slice(0, 8)}...` : value
}
