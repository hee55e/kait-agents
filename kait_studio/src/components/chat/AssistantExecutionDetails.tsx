import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { ChevronDown, ChevronRight, ListTree, Timer } from 'lucide-react'
import clsx from 'clsx'
import {
  areChatBlocksRenderEquivalent,
  reconcileChatBlockReferences,
} from '../../utils/chatBlockIdentity'
import BlockRenderer from './BlockRenderer'
import {
  buildExecutionDetailSummary,
  isCountedExecutionDetailCandidate,
  type AssistantExecutionRenderEntry,
} from './utils/assistantExecutionPresentation'
import { useTranslation } from '../../locales'
interface MessageBlock {
  type: string
  [key: string]: unknown
}

function useStableExecutionBlocks(blocks: MessageBlock[]): MessageBlock[] {
  const previousRef = useRef<readonly MessageBlock[] | null>(null)
  const stableBlocks = useMemo(
    () => reconcileChatBlockReferences(previousRef.current, blocks),
    [blocks]
  )

  useEffect(() => {
    previousRef.current = stableBlocks
  }, [stableBlocks])

  return stableBlocks
}

interface AssistantExecutionDetailsProps {
  entry: AssistantExecutionRenderEntry
  blocks: MessageBlock[]
  renderKeys: string[]
  isStreaming?: boolean
  autoExpandStreaming?: boolean
  onInlineHitlDecision?: (decision: string, data?: Record<string, unknown>) => void
  sessionId?: string | null
}

function extractProcessorLabel(blocks: MessageBlock[], indices: number[]): string | null {
  for (let i = 0; i < indices.length; i += 1) {
    const record = blocks[indices[i]] as Record<string, unknown> | undefined
    const type = String(record?.type || '').trim().toLowerCase()
    if (type !== 'processor_start') continue
    const processorName = typeof record?.processorName === 'string'
      ? record.processorName.trim()
      : (typeof record?.processor_name === 'string' ? record.processor_name.trim() : '')
    if (processorName) return processorName
  }
  return null
}

function countExecutionDetailLeaves(blocks: MessageBlock[], indices: number[]): number {
  let count = 0
  indices.forEach((index) => {
    const block = blocks[index]
    if (!isCountedExecutionDetailCandidate(block)) return
    count += 1
  })
  return count
}

function isToolExecutionSegment(block: MessageBlock): boolean {
  const type = String(block?.type || '').trim().toLowerCase()
  const renderSlot = String(block?.renderSlot || '').trim().toLowerCase()
  if (type === 'tool_output' || renderSlot === 'tool_output') return true
  return type === 'tool_call' || type === 'native_tool_call' || renderSlot === 'tool_call'
}

function countTraceToolSegments(blocks: MessageBlock[], indices: number[]): number {
  let count = 0
  indices.forEach((index) => {
    const block = blocks[index]
    if (block && isToolExecutionSegment(block)) count += 1
  })
  return count
}

function isProcessorOnlyTraceGroup(blocks: MessageBlock[], indices: number[]): boolean {
  if (indices.length === 0) return false
  return indices.every((index) => {
    const record = blocks[index] as Record<string, unknown> | undefined
    return String(record?.type || '').trim().toLowerCase() === 'processor_start'
  })
}

function isTraceGroup(entry: AssistantExecutionRenderEntry): boolean {
  return entry.presentation === 'trace'
}

function isThinkingBlock(block: MessageBlock | null | undefined): boolean {
  const type = String(block?.type || '').trim().toLowerCase()
  const renderSlot = String(block?.renderSlot || '').trim().toLowerCase()
  return type === 'thinking' || renderSlot === 'thinking'
}

function toFiniteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

function readDurationMsFromRecord(record: Record<string, unknown>): number | null {
  const directDuration = toFiniteNumber(record.duration_ms) ?? toFiniteNumber(record.durationMs)
  if (directDuration !== null && directDuration > 0) return directDuration

  const executionTime = toFiniteNumber(record.executionTime) ?? toFiniteNumber(record.execution_time_ms)
  if (executionTime !== null && executionTime > 0) return executionTime

  const result = record.result
  if (result && typeof result === 'object' && !Array.isArray(result)) {
    const resultDuration = readDurationMsFromRecord(result as Record<string, unknown>)
    if (resultDuration !== null) return resultDuration
  }

  const metadata = record.metadata
  if (metadata && typeof metadata === 'object' && !Array.isArray(metadata)) {
    const metadataDuration = readDurationMsFromRecord(metadata as Record<string, unknown>)
    if (metadataDuration !== null) return metadataDuration
  }

  return null
}

function summarizeExecutionDurationMs(blocks: MessageBlock[], indices: number[]): number | null {
  let total = 0
  let found = false
  indices.forEach((index) => {
    const block = blocks[index]
    if (!block || typeof block !== 'object') return
    const duration = readDurationMsFromRecord(block as Record<string, unknown>)
    if (duration === null) return
    total += duration
    found = true
  })
  return found && total > 0 ? total : null
}

function formatDurationLabel(ms: number | null): string | null {
  if (ms === null || !Number.isFinite(ms) || ms <= 0) return null
  const totalSeconds = Math.max(1, Math.round(ms / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  if (minutes <= 0) return `${seconds}s`
  return `${minutes}m ${seconds}s`
}

function formatLiveDurationLabel(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000))
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  if (minutes <= 0) return `${seconds}s`
  return `${minutes}m ${seconds}s`
}

function useLiveElapsedLabel(active: boolean): string | null {
  const startedAtRef = useRef<number | null>(null)
  const [elapsedMs, setElapsedMs] = useState(0)

  useEffect(() => {
    if (!active) {
      startedAtRef.current = null
      setElapsedMs(0)
      return
    }

    if (startedAtRef.current === null) startedAtRef.current = Date.now()
    const updateElapsed = () => setElapsedMs(Date.now() - (startedAtRef.current ?? Date.now()))
    updateElapsed()
    const intervalId = window.setInterval(updateElapsed, 1000)
    return () => window.clearInterval(intervalId)
  }, [active])

  return active ? formatLiveDurationLabel(elapsedMs) : null
}

function areIndexListsEqual(previous: number[], next: number[]): boolean {
  if (previous === next) return true
  if (previous.length !== next.length) return false
  for (let i = 0; i < previous.length; i += 1) {
    if (previous[i] !== next[i]) return false
  }
  return true
}

function areRenderKeysEqualForIndices(
  previousRenderKeys: string[],
  nextRenderKeys: string[],
  indices: number[]
): boolean {
  for (let i = 0; i < indices.length; i += 1) {
    const index = indices[i]
    if ((previousRenderKeys[index] || `detail:${index}`) !== (nextRenderKeys[index] || `detail:${index}`)) {
      return false
    }
  }
  return true
}

function areExecutionDetailBlocksEquivalent(
  previousBlocks: MessageBlock[],
  nextBlocks: MessageBlock[],
  indices: number[]
): boolean {
  for (let i = 0; i < indices.length; i += 1) {
    const index = indices[i]
    if ((index === previousBlocks.length - 1) !== (index === nextBlocks.length - 1)) return false
    const previousBlock = previousBlocks[index]
    const nextBlock = nextBlocks[index]
    if (previousBlock === nextBlock) continue
    if (!previousBlock || !nextBlock) return false
    if (!areChatBlocksRenderEquivalent(previousBlock, nextBlock)) return false
  }
  return true
}

function areAssistantExecutionDetailsPropsEqual(
  previous: AssistantExecutionDetailsProps,
  next: AssistantExecutionDetailsProps
): boolean {
  if (previous.isStreaming !== next.isStreaming) return false
  if (previous.autoExpandStreaming !== next.autoExpandStreaming) return false
  if (previous.onInlineHitlDecision !== next.onInlineHitlDecision) return false
  if (previous.sessionId !== next.sessionId) return false
  if (previous.entry.key !== next.entry.key || previous.entry.kind !== next.entry.kind) return false
  if (previous.entry.diagnostic !== next.entry.diagnostic) return false
  if (previous.entry.presentation !== next.entry.presentation) return false
  if (!areIndexListsEqual(previous.entry.indices, next.entry.indices)) return false
  if (!areRenderKeysEqualForIndices(previous.renderKeys, next.renderKeys, next.entry.indices)) return false
  return areExecutionDetailBlocksEquivalent(previous.blocks, next.blocks, next.entry.indices)
}

function AssistantExecutionDetails({
  entry,
  blocks,
  renderKeys,
  isStreaming,
  autoExpandStreaming = true,
  onInlineHitlDecision,
  sessionId,
}: AssistantExecutionDetailsProps) {
  const { t } = useTranslation()
  const stableBlocks = useStableExecutionBlocks(blocks)
  const traceGroup = isTraceGroup(entry)
  const groupContainsLatestBlock = entry.indices[entry.indices.length - 1] === stableBlocks.length - 1
  // A tool result that arrived before the next prose piece is no longer the last
  // block, but it is still the live result the owner is watching. Keep that trace
  // open until the turn stops streaming.
  const shouldAutoExpandStreaming = autoExpandStreaming && Boolean(isStreaming) && (
    groupContainsLatestBlock || entry.containsActiveToolResult === true
  )
  const [expanded, setExpanded] = useState(shouldAutoExpandStreaming)
  const [userControlledExpansion, setUserControlledExpansion] = useState(false)
  const effectiveExpanded = userControlledExpansion
    ? expanded
    : shouldAutoExpandStreaming && entry.containsActiveToolResult !== false
  const summaryLabel = useMemo(
    () => entry.diagnostic === 'thinking_only_completed'
      ? 'diagnostic: thinking only, no assistant answer'
      : buildExecutionDetailSummary(stableBlocks, entry.indices),
    [entry.diagnostic, entry.indices, stableBlocks]
  )
  const processorLabel = useMemo(
    () => extractProcessorLabel(stableBlocks, entry.indices),
    [entry.indices, stableBlocks]
  )
  const countedLeafCount = useMemo(
    () => traceGroup
      ? countTraceToolSegments(stableBlocks, entry.indices)
      : countExecutionDetailLeaves(stableBlocks, entry.indices),
    [entry.indices, stableBlocks, traceGroup]
  )
  const processorOnlyTrace = useMemo(
    () => traceGroup && isProcessorOnlyTraceGroup(stableBlocks, entry.indices),
    [entry.indices, stableBlocks, traceGroup]
  )
  const durationLabel = useMemo(
    () => formatDurationLabel(summarizeExecutionDurationMs(stableBlocks, entry.indices)),
    [entry.indices, stableBlocks]
  )
  const liveElapsedLabel = useLiveElapsedLabel(false)
  const visibleDurationLabel = liveElapsedLabel || durationLabel

  const latestTraceThinkingIndex = useMemo(() => {
    if (!traceGroup) return -1
    for (let position = entry.indices.length - 1; position >= 0; position -= 1) {
      const index = entry.indices[position]
      if (isThinkingBlock(stableBlocks[index])) return index
    }
    return -1
  }, [entry.indices, stableBlocks, traceGroup])
  const groupLabel = entry.diagnostic === 'thinking_only_completed'
    ? 'diagnostic'
    : t('chat.executionDetails.trace')
  return (
    <div
      className={clsx(
        'chat-execution-tree-row',
        effectiveExpanded && 'chat-execution-tree-row--expanded',
        processorOnlyTrace && 'chat-execution-tree-row--processor-only',
        traceGroup && 'chat-execution-tree-row--trace',
        entry.diagnostic === 'thinking_only_completed' && 'chat-execution-tree-row--diagnostic'
      )}
    >
      <button
        type="button"
        onClick={() => {
          setUserControlledExpansion(true)
          setExpanded(!effectiveExpanded)
        }}
        className="chat-execution-tree-row__button"
        aria-expanded={effectiveExpanded}
        aria-label={effectiveExpanded ? 'Collapse execution details' : 'Expand execution details'}
      >
        <span className="chat-execution-tree-row__icon" aria-hidden="true">
          {traceGroup ? (
            <ListTree size={13} />
          ) : (
            <Timer size={13} />
          )}
        </span>
        <div className="chat-execution-tree-row__content">
          <div className="chat-execution-tree-row__headline">
            <span className="chat-execution-tree-row__label">
              {groupLabel}
            </span>
            {typeof countedLeafCount === 'number' && countedLeafCount > 0 ? (
              <span className="chat-execution-tree-row__count">{countedLeafCount}</span>
            ) : null}
            {visibleDurationLabel ? (
              <span className="chat-execution-tree-row__meta chat-execution-tree-row__meta--duration">{visibleDurationLabel}</span>
            ) : processorLabel ? (
              <span className="chat-execution-tree-row__meta">{processorLabel}</span>
            ) : null}
          </div>
          {summaryLabel ? (
            <div className="chat-execution-tree-row__summary">{summaryLabel}</div>
          ) : null}
        </div>
        <span className="chat-execution-tree-row__chevron" aria-hidden="true">
          {effectiveExpanded ? (
            <ChevronDown size={12} className="text-ide-muted" />
          ) : (
            <ChevronRight size={12} className="text-ide-muted" />
          )}
        </span>
      </button>

      {effectiveExpanded && (
        <div className="chat-execution-tree-row__children">
          {entry.indices.map((index) => {
            const sourceBlock = stableBlocks[index]
            if (!sourceBlock) return null
            const isCurrentTraceThinking = Boolean(
              traceGroup &&
              isStreaming &&
              groupContainsLatestBlock &&
              index === latestTraceThinkingIndex
            )
            const renderKey = renderKeys[index] || `detail:${index}`
            return (
              <BlockRenderer
                key={renderKey}
                block={sourceBlock}
                isLast={index === stableBlocks.length - 1 || isCurrentTraceThinking}
                isStreaming={isStreaming}
                onInlineHitlDecision={onInlineHitlDecision}
                sessionId={sessionId}
              />
            )
          })}
        </div>
      )}
    </div>
  )
}

export default memo(AssistantExecutionDetails, areAssistantExecutionDetailsPropsEqual)
