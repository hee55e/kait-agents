/**
 * v2 turn timeline — DESIGN.md G1/G2.
 * Renders the unit sequence: execution cards (spine-threaded step rows),
 * answer prose flowing full-width outside cards, and passthrough blocks.
 * Fed only by the canonical block list — identical for live and history.
 */
import { memo, useMemo } from 'react'

import BlockRenderer, { type BlockData } from '../BlockRenderer'
import { TimelineRow } from './TimelineRow'
import { buildTurnTimeline, type TimelineUnit } from './timelineModel'
import type { ChatBlock } from '../utils/messageHelpers'

interface TurnTimelineProps {
  blocks: ChatBlock[]
  isStreaming?: boolean
  onInlineHitlDecision?: (decision: string, data?: Record<string, unknown>) => void
  sessionId?: string | null
}

function renderUnit(
  unit: TimelineUnit,
  blocks: ChatBlock[],
  isStreaming: boolean | undefined,
  onInlineHitlDecision: TurnTimelineProps['onInlineHitlDecision'],
  sessionId: string | null | undefined,
) {
  if (unit.kind === 'execution_card') {
    return (
      <div key={unit.key} className="chat-tl2-card" data-testid="tl2-card">
        <div className="chat-tl2-card__spine">
          {unit.steps.map((step) => (
            <TimelineRow
              key={`step:${step.blockIndex}`}
              step={step}
              isStreaming={isStreaming}
              sessionId={sessionId}
            />
          ))}
        </div>
      </div>
    )
  }

  // Answers and passthrough blocks reuse the registry renderer: markdown,
  // streaming caret, citations, HITL, and errors keep their single owner.
  return (
    <div
      key={unit.key}
      className={unit.kind === 'answer' ? 'chat-tl2-answer' : 'chat-tl2-passthrough'}
    >
      <BlockRenderer
        block={unit.block as unknown as BlockData}
        isLast={unit.blockIndex === blocks.length - 1}
        isStreaming={isStreaming}
        onInlineHitlDecision={onInlineHitlDecision as never}
        sessionId={sessionId}
      />
    </div>
  )
}

function TurnTimelineComponent({ blocks, isStreaming, onInlineHitlDecision, sessionId }: TurnTimelineProps) {
  const units = useMemo(
    () => buildTurnTimeline(blocks, Boolean(isStreaming)),
    [blocks, isStreaming]
  )
  if (units.length === 0) return null
  return (
    <div className="chat-tl2-feed" data-testid="tl2-feed">
      {units.map((unit) => renderUnit(unit, blocks, isStreaming, onInlineHitlDecision, sessionId))}
    </div>
  )
}

export const TurnTimeline = memo(TurnTimelineComponent)
export default TurnTimeline
