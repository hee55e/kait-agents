import { memo, type Dispatch, type SetStateAction } from 'react'
import DelegationBaseStyle, { type DelegationStyleBlock, type DelegationVariant } from './DelegationBaseStyle'
import { readCompleteStringField } from '../../utils/liveToolArguments'

interface AINetworkStyleProps {
  block: DelegationStyleBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseJsonRecord(value: unknown): Record<string, unknown> {
  if (isRecord(value)) return value
  if (typeof value !== 'string') return {}
  const text = value.trim()
  if (!text || !text.startsWith('{')) return {}
  try {
    const parsed = JSON.parse(text) as unknown
    return isRecord(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

function normalizeAction(value: unknown): string {
  return String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
}

/**
 * ai_network action -> card variant. Every action of the public schema
 * (utcp .../agent/ai_network.json action enum) has an explicit row; a parity
 * test keeps them in step. An action this Studio does not know yet falls to
 * the neutral `ai_network_action` card, never to a specific action's card.
 */
export const AI_NETWORK_ACTION_VARIANTS: Readonly<Record<string, DelegationVariant>> = {
  lookup: 'ai_network_lookup',
  delegate: 'ai_network_delegate',
  continue_ticket: 'ai_network_delegate',
  delegate_batch: 'ai_network_batch_launch',
  collect_batch: 'ai_network_batch_collect',
  fetch_result: 'ai_network_fetch_result',
  // Legacy spellings seen in older transcripts.
  fetch: 'ai_network_fetch_result',
  result: 'ai_network_fetch_result',
  open_tickets: 'ai_network_tickets',
  list_tickets: 'ai_network_tickets',
  list_queue: 'ai_network_queue',
  cancel: 'ai_network_cancel',
}

export function resolveAINetworkVariant(block: DelegationStyleBlock): DelegationVariant {
  const args = parseJsonRecord(block.arguments ?? (block as { toolArgs?: unknown; tool_args?: unknown }).toolArgs ?? (block as { tool_args?: unknown }).tool_args)
  const result = parseJsonRecord(block.result)
  const data = isRecord(result.data) ? result.data : {}
  const payload = isRecord(result.result) ? result.result : data
  const partialArguments = (block as { partialArguments?: unknown }).partialArguments
  // While arguments stream, the action is known as soon as its closing quote lands.
  const streamedAction = typeof partialArguments === 'string' ? readCompleteStringField(partialArguments, 'action') : null
  const action = normalizeAction(args.action)
    || normalizeAction(streamedAction)
    || normalizeAction(data.action)
    || normalizeAction(payload.action)
    || normalizeAction(result.action)

  if (!action) return 'ai_network_action'
  return AI_NETWORK_ACTION_VARIANTS[action] || 'ai_network_action'
}

function AINetworkStyle({ block, expanded, setExpanded }: AINetworkStyleProps) {
  return (
    <DelegationBaseStyle
      variant={resolveAINetworkVariant(block)}
      block={block}
      expanded={expanded}
      setExpanded={setExpanded}
    />
  )
}

export default memo(AINetworkStyle)
