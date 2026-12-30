/**
 * v2 status line — DESIGN.md G1.
 * Exactly one per live feed, at the bottom: mirrors the active step's icon and
 * label in a single accent tone. No per-phase rainbow, no pill shell.
 * Never rendered for history (the caller gates on isStreaming).
 */
import { memo } from 'react'
import { Brain, Loader2, Pencil, Zap, type LucideIcon } from 'lucide-react'

import {
  SessionCompactionActivity,
  isSessionCompactionActivity,
  type StreamingPhase,
} from '../StreamingIndicator'
import { resolveToolIcon, titleCaseToolName } from './rowPresentation'

export interface SessionStatusLineProps {
  phase?: StreamingPhase
  toolName?: string | null
  processorName?: string | null
  startTime?: number | null
  className?: string
}

const PHASE_FALLBACKS: Record<StreamingPhase, { icon: LucideIcon; label: string }> = {
  connecting: { icon: Loader2, label: 'Connecting' },
  thinking: { icon: Brain, label: 'Thinking' },
  tool_call: { icon: Zap, label: 'Running tools' },
  native_tool: { icon: Zap, label: 'Running tools' },
  writing: { icon: Pencil, label: 'Writing' },
  processing: { icon: Loader2, label: 'Processing' },
}

function SessionStatusLineComponent({
  phase = 'processing',
  toolName,
  processorName,
  startTime = null,
  className,
}: SessionStatusLineProps) {
  const fallback = PHASE_FALLBACKS[phase] || PHASE_FALLBACKS.processing

  let Icon = fallback.icon
  let label = fallback.label
  if ((phase === 'tool_call' || phase === 'native_tool') && toolName) {
    Icon = resolveToolIcon(toolName)
    label = titleCaseToolName(toolName)
  } else if ((phase === 'processing' || phase === 'connecting') && processorName) {
    label = processorName
  }

  if (isSessionCompactionActivity(phase, processorName)) {
    const compactionClassName = className
      ? `chat-tl2-status chat-tl2-status--compaction ${className}`
      : 'chat-tl2-status chat-tl2-status--compaction'
    return (
      <div
        className={compactionClassName}
        data-tl2-phase={phase}
        aria-live="polite"
      >
        <Icon size={14} className="chat-tl2-status__icon" aria-hidden="true" />
        <SessionCompactionActivity
          phase={phase}
          processorName={processorName}
          startTime={startTime}
        />
      </div>
    )
  }

  return (
    <div
      className={className ? `chat-tl2-status ${className}` : 'chat-tl2-status'}
      data-tl2-phase={phase}
      aria-live="polite"
    >
      <Icon size={14} className="chat-tl2-status__icon" aria-hidden="true" />
      <span className="chat-tl2-status__label">{label}…</span>
    </div>
  )
}

export const SessionStatusLine = memo(SessionStatusLineComponent)
export default SessionStatusLine
