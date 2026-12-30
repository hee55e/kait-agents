import type { CSSProperties, ElementType } from 'react'
import {
  AlertTriangle,
  Brain,
  CheckCircle,
  Cpu,
  GitMerge,
  Globe,
  Hand,
  Image,
  Layers,
  Loader2,
  MessageSquare,
  PauseCircle,
  Sparkles,
  Terminal,
  Wrench,
  XCircle,
} from 'lucide-react'
import type { useTranslation } from '../../../locales'
import { isRunningTraceNode } from '../trace/status'
import type { Trace, TraceNode, TraceNodeChild } from '../trace'
import type { TimelineLaneId } from './timelineProjection'

export type TimelineStateTone = 'success' | 'error' | 'warning' | 'streaming' | 'muted'

export interface TimelineState {
  tone: TimelineStateTone
  label: string
  icon: typeof CheckCircle
}

type Translator = ReturnType<typeof useTranslation>['t']

const STATUS_PILL_STYLE: Record<TimelineStateTone, CSSProperties> = {
  success: {
    color: 'color-mix(in srgb, var(--color-green) 84%, white)',
    background: 'color-mix(in srgb, var(--color-green) 13%, var(--bg-tertiary))',
    borderColor: 'color-mix(in srgb, var(--color-green) 42%, transparent)',
    boxShadow: 'inset 0 0 0 1px color-mix(in srgb, var(--color-green) 10%, transparent)',
    fontWeight: 650,
  },
  error: {
    color: 'color-mix(in srgb, var(--color-red) 86%, white)',
    background: 'color-mix(in srgb, var(--color-red) 17%, var(--bg-tertiary))',
    borderColor: 'color-mix(in srgb, var(--color-red) 52%, transparent)',
    boxShadow: 'inset 0 0 0 1px color-mix(in srgb, var(--color-red) 14%, transparent)',
    fontWeight: 650,
  },
  warning: {
    color: 'color-mix(in srgb, var(--color-yellow) 84%, white)',
    background: 'color-mix(in srgb, var(--color-yellow) 13%, var(--bg-tertiary))',
    borderColor: 'color-mix(in srgb, var(--color-yellow) 44%, transparent)',
    fontWeight: 650,
  },
  streaming: {
    color: 'color-mix(in srgb, var(--color-orange) 86%, white)',
    background: 'color-mix(in srgb, var(--color-orange) 13%, var(--bg-tertiary))',
    borderColor: 'color-mix(in srgb, var(--color-orange) 42%, transparent)',
    fontWeight: 650,
  },
  muted: {},
}

export function getStatusPillStyle(tone: TimelineStateTone): CSSProperties {
  return STATUS_PILL_STYLE[tone]
}

/* Literal class maps — tone classes built with template literals get
   tree-shaken by Tailwind's content scan (@layer components), which is why
   the old icon/stripe tone styling silently died. Never template these. */
export const TONE_PILL_CLASS: Record<TimelineStateTone, string> = {
  success: 'debug-status-pill--success',
  error: 'debug-status-pill--error',
  warning: 'debug-status-pill--warning',
  streaming: 'debug-status-pill--streaming',
  muted: 'debug-status-pill--muted',
}

export const TONE_NODE_CLASS: Record<TimelineStateTone, string> = {
  success: 'debug-timeline-node--success',
  error: 'debug-timeline-node--error',
  warning: 'debug-timeline-node--warning',
  streaming: 'debug-timeline-node--streaming',
  muted: 'debug-timeline-node--muted',
}

export const TONE_ICON_CLASS: Record<TimelineStateTone, string> = {
  success: 'debug-node-icon--success',
  error: 'debug-node-icon--error',
  warning: 'debug-node-icon--warning',
  streaming: 'debug-node-icon--streaming',
  muted: 'debug-node-icon--muted',
}

export const TONE_SOMA_CLASS: Record<TimelineStateTone, string> = {
  success: 'dbgtl-soma--success',
  error: 'dbgtl-soma--error',
  warning: 'dbgtl-soma--warning',
  streaming: 'dbgtl-soma--streaming',
  muted: 'dbgtl-soma--muted',
}

/* Lane identity: one hue per node family, shared by chain icons, scope
   spikes, and lane clips so the three modes read as the same system. */
export const TIMELINE_LANE_COLOR: Record<TimelineLaneId, string> = {
  llm: 'var(--color-purple)',
  tool: 'var(--color-orange)',
  script: 'var(--color-blue)',
  merge: 'var(--color-green)',
  other: 'var(--text-muted)',
}

export function getNodeIcon(type: string | undefined): ElementType {
  switch (type?.toLowerCase()) {
    case 'llm':
    case 'llm_node':
    case 'llm_output':
      return MessageSquare
    case 'tool':
    case 'tool_node':
      return Wrench
    case 'native_tool':
      return Wrench
    case 'script':
    case 'script_node':
      return Terminal
    case 'hitl':
    case 'hitl_node':
    case 'human':
    case 'approval':
      return Hand
    case 'merge':
    case 'merge_node':
    case 'aggregator':
      return GitMerge
    case 'edge':
    case 'graph_edge':
      return GitMerge
    case 'api':
    case 'api_node':
    case 'http':
      return Globe
    case 'subgraph':
    case 'subgraph_node':
    case 'pipeline':
      return Layers
    case 'parallel':
    case 'parallel_group':
    case 'parallel_container':
      return Layers
    case 'thinking':
      return Brain
    case 'perception':
      return Sparkles
    case 'visual':
      return Image
    case 'error':
      return AlertTriangle
    default:
      return Cpu
  }
}

export function getTraceTimelineStatus(trace: Trace, t: Translator): TimelineState {
  if (trace.isStreaming) {
    return { tone: 'streaming', label: t('debugPanel.summary.status.streaming'), icon: Loader2 }
  }

  let hasAwaitingInput = false
  let hasInterruptedNode = false
  for (const node of trace.nodes) {
    hasAwaitingInput = hasAwaitingInput || Boolean(node.awaitingInput)
    hasInterruptedNode = hasInterruptedNode || Boolean(node.interrupted)
    if (hasAwaitingInput && hasInterruptedNode) break
  }

  if (hasAwaitingInput) {
    return { tone: 'warning', label: t('debugPanel.summary.status.awaiting'), icon: PauseCircle }
  }
  if (hasInterruptedNode) {
    return { tone: 'warning', label: t('debugPanel.summary.status.interrupted'), icon: AlertTriangle }
  }
  if (!trace.success) {
    return { tone: 'error', label: t('debugPanel.summary.status.failed'), icon: XCircle }
  }
  return { tone: 'success', label: t('debugPanel.summary.status.success'), icon: CheckCircle }
}

export function getTimelineNodeState(
  node: TraceNode,
  isTailStreaming: boolean,
  t: Translator
): TimelineState {
  if (node.awaitingInput) {
    return { tone: 'warning', label: t('debugPanel.summary.status.awaiting'), icon: PauseCircle }
  }
  if (isRunningTraceNode(node)) {
    return { tone: 'streaming', label: t('debugPanel.summary.status.streaming'), icon: Loader2 }
  }
  if (node.interrupted) {
    return { tone: 'warning', label: t('debugPanel.summary.status.interrupted'), icon: AlertTriangle }
  }
  if (isTailStreaming) {
    return { tone: 'streaming', label: t('debugPanel.summary.status.streaming'), icon: Loader2 }
  }
  if (!node.success) {
    return { tone: 'error', label: t('debugPanel.summary.status.failed'), icon: XCircle }
  }
  return { tone: 'success', label: t('debugPanel.summary.status.success'), icon: CheckCircle }
}

const CHILD_PREVIEW_MAX_CHARS = 1200

/* Children can carry arbitrarily large payloads; the old JSON.stringify
   fallback dumped them wholesale into the DOM. Previews are bounded. */
export function buildChildPreview(child: TraceNodeChild): string {
  const direct = typeof child.content === 'string' ? child.content : ''
  if (direct) {
    return direct.length > CHILD_PREVIEW_MAX_CHARS ? `${direct.slice(0, CHILD_PREVIEW_MAX_CHARS)}…` : direct
  }
  try {
    const serialized = JSON.stringify(child)
    if (!serialized) return ''
    return serialized.length > CHILD_PREVIEW_MAX_CHARS ? `${serialized.slice(0, CHILD_PREVIEW_MAX_CHARS)}…` : serialized
  } catch {
    return String(child.type || '')
  }
}

export function readChildDurationMs(child: TraceNodeChild): number | null {
  const raw = (child as { executionTime?: unknown }).executionTime
  const value = typeof raw === 'number' ? raw : Number(raw)
  return Number.isFinite(value) && value > 0 ? value : null
}

export function readCognitiveChip(node: TraceNode): string | null {
  const intent = node.cognitiveState?.primary_intent
  if (typeof intent !== 'string' || !intent.trim()) return null
  const confidence = node.cognitiveState?.confidence
  const confidenceLabel = typeof confidence === 'number' && Number.isFinite(confidence)
    ? ` · ${confidence.toFixed(2)}`
    : ''
  return `${intent.trim()}${confidenceLabel}`
}
