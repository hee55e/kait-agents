/**
 * v2 execution step row — DESIGN.md G3.
 * One grammar for every step: [node] [label] [detail] …… [trail].
 * Trail changes only by crossfade (spinner ↔ chevron); rows never re-animate.
 */
import { memo, useMemo, useState } from 'react'
import { AlertTriangle, ChevronDown, ChevronRight, Loader2 } from 'lucide-react'
import clsx from 'clsx'

import MarkdownRenderer from '../../common/MarkdownRenderer'
import BlockRenderer, { type BlockData } from '../BlockRenderer'
import { buildThinkingMarkdown } from '../blocks/thinking/phaseParser'
import { buildToolResultMarkdown, buildToolResultJsonDisplay } from '../blocks/tool_call/resultRender'
import { extractDetailText, type TimelineStep } from './timelineModel'
import { resolveRowPresentation } from './rowPresentation'
import { useTranslation, type TranslationKey } from '../../../locales'
import { getChatBlockRenderSignature } from '../../../utils/chatBlockIdentity'
import type { ChatBlock, ParallelContainerBlock } from '../utils/messageHelpers'
import { ToolPolicyTrigger } from '../ToolPolicyTrigger'
import { ToolPolicyRenderScope, useToolPolicyRenderScope } from '../ToolPolicyRenderScope'

interface TimelineRowProps {
  step: TimelineStep
  isStreaming?: boolean
  sessionId?: string | null
}

function ThinkingExpansion({ block }: { block: ChatBlock }) {
  const markdown = useMemo(
    () => buildThinkingMarkdown((block as unknown as Record<string, unknown>).content),
    [block]
  )
  if (!markdown) return null
  return (
    <div className="chat-tl2-subrail" data-testid="tl2-thinking-markdown">
      <MarkdownRenderer content={markdown} disableCustomProfile />
    </div>
  )
}

function ToolExpansion({ block }: { block: ChatBlock }) {
  const record = block as unknown as Record<string, unknown>
  const resultMarkdown = useMemo(() => buildToolResultMarkdown(record.result), [record.result])
  const resultJson = useMemo(
    () => (resultMarkdown ? null : buildToolResultJsonDisplay(record.result)),
    [record.result, resultMarkdown]
  )
  const argsJson = useMemo(() => {
    const args = record.arguments ?? record.toolArgs ?? record.data
    if (!args || typeof args !== 'object') return null
    try {
      const serialized = JSON.stringify(args, null, 2)
      return serialized === '{}' ? null : serialized
    } catch {
      return null
    }
  }, [record.arguments, record.data, record.toolArgs])

  if (!resultMarkdown && !resultJson && !argsJson) return null
  return (
    <div className="chat-tl2-subrail">
      {argsJson && (
        <details className="chat-tl2-subpanel">
          <summary>Request</summary>
          <pre>{argsJson}</pre>
        </details>
      )}
      {resultMarkdown && (
        <div className="chat-tl2-result">
          <MarkdownRenderer content={resultMarkdown} disableCustomProfile showLinkCards={false} />
        </div>
      )}
      {resultJson && (
        <details className="chat-tl2-subpanel" open>
          <summary>{resultJson.label}</summary>
          <pre>{resultJson.text}</pre>
        </details>
      )}
    </div>
  )
}

function ParallelExpansion({ block, isStreaming, sessionId }: { block: ChatBlock; isStreaming?: boolean; sessionId?: string | null }) {
  const container = block as ParallelContainerBlock
  if (!Array.isArray(container.slots) || container.slots.length === 0) return null
  return (
    <div className="chat-tl2-subrail">
      {container.slots.map((slot) => (
        <div key={slot.nodeId} className="chat-tl2-parallel-slot">
          <div className="chat-tl2-parallel-slot__title">{slot.title || slot.nodeId}</div>
          {slot.blocks.map((slotBlock, index) => (
            <BlockRenderer
              key={`${slot.nodeId}:${index}`}
              block={slotBlock as unknown as BlockData}
              isLast={false}
              isStreaming={isStreaming}
              sessionId={sessionId}
            />
          ))}
        </div>
      ))}
    </div>
  )
}

function TimelineRowContent({ step, isStreaming, sessionId }: TimelineRowProps) {
  const { t } = useTranslation()
  const policyTarget = useToolPolicyRenderScope()
  const [expanded, setExpanded] = useState(false)
  const { block, status, isActive } = step
  const type = String(block.type || '')

  const presentation = useMemo(
    () => resolveRowPresentation(block, {
      thinkingActive: t('toolSegments.thinking.labels.active' as TranslationKey),
      thinkingDone: t('toolSegments.thinking.labels.completed' as TranslationKey),
    }),
    [block, t]
  )
  const detail = useMemo(() => extractDetailText(block), [block])
  const Icon = presentation.icon
  const label = isActive ? presentation.activeLabel : presentation.label

  const isToolRow = type === 'tool_call' || type === 'native_tool_call'
  const canExpand = type === 'thinking' || isToolRow || type === 'parallel_container'

  return (
    <div
      className={clsx('chat-tl2-row', isActive && 'chat-tl2-row--active', status === 'error' && 'chat-tl2-row--error')}
      data-tl2-status={status}
    >
      <div className="chat-tl2-row__line">
        {isToolRow ? (
          <ToolPolicyTrigger {...policyTarget} className="chat-tl2-row__policy-trigger" label={`Open current-session policy for ${label}`}>
            <span className="chat-tl2-row__node" aria-hidden="true">
              {presentation.node === 'icon' ? <Icon size={15} className="chat-tl2-row__node-icon" /> : <span className="chat-tl2-row__node-dot" />}
            </span>
          </ToolPolicyTrigger>
        ) : (
          <span className="chat-tl2-row__node" aria-hidden="true">
            {presentation.node === 'icon' ? <Icon size={15} className="chat-tl2-row__node-icon" /> : <span className="chat-tl2-row__node-dot" />}
          </span>
        )}

        <button
          type="button"
          className="chat-tl2-row__disclosure"
          onClick={canExpand ? () => setExpanded((value) => !value) : undefined}
          aria-expanded={canExpand ? expanded : undefined}
          aria-label={label}
          disabled={!canExpand}
        >
          <span className="chat-tl2-row__body">
            <span className="chat-tl2-row__label">{label}</span>
            {detail && <span className="chat-tl2-row__detail">{detail}</span>}
          </span>

          <span className="chat-tl2-row__trail" aria-hidden="true">
            {status === 'error' ? (
              <AlertTriangle size={14} className="chat-tl2-row__trail-error" />
            ) : (
              <>
                <span className="chat-tl2-row__trail-spin"><Loader2 size={15} /></span>
                {canExpand && <span className="chat-tl2-row__trail-chevron">{expanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}</span>}
              </>
            )}
          </span>
        </button>
      </div>

      {expanded && type === 'thinking' && <ThinkingExpansion block={block} />}
      {expanded && (type === 'tool_call' || type === 'native_tool_call') && <ToolExpansion block={block} />}
      {expanded && type === 'parallel_container' && <ParallelExpansion block={block} isStreaming={isStreaming} sessionId={sessionId} />}
    </div>
  )
}

function TimelineRowComponent(props: TimelineRowProps) {
  return (
    <ToolPolicyRenderScope block={props.step.block as unknown as BlockData} sessionId={props.sessionId}>
      <TimelineRowContent {...props} />
    </ToolPolicyRenderScope>
  )
}

export const TimelineRow = memo(TimelineRowComponent, (prev, next) => (
  prev.step.status === next.step.status &&
  prev.step.isActive === next.step.isActive &&
  prev.isStreaming === next.isStreaming &&
  prev.sessionId === next.sessionId &&
  (prev.step.block === next.step.block ||
    getChatBlockRenderSignature(prev.step.block as never) === getChatBlockRenderSignature(next.step.block as never))
))
