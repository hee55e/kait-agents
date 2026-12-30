/**
 * StreamingIndicator - 동적 스트리밍 상태 표시기
 *
 * SSE 이벤트에 따라 현재 AI가 무엇을 하고 있는지 동적으로 표시합니다.
 * 정적인 "응답 Creating..." 대신 실제 진행 상황을 보여줍니다.
 *
 * Phases:
 * - idle: Waiting (표시 안 함)
 * - connecting: Connecting
 * - thinking: AI가 생각 중 (extended thinking)
 * - tool_call: Running tools (도구 이름 표시)
 * - writing: Writing response
 * - processing: 프로세서 실행 중
 */

import { memo, useEffect, useState, type ReactNode } from 'react'
import {
  Brain,
  Pencil,
  Plug,
  Search,
  Sparkles,
  Terminal,
  Wrench,
  Zap,
  type LucideIcon,
} from 'lucide-react'

import { useTranslation } from '../../locales'
import type { SummaryProgress } from './utils/sessionCompaction'

/** Streaming phase type */
export type StreamingPhase = 'connecting' | 'thinking' | 'tool_call' | 'native_tool' | 'writing' | 'processing'

/** Phase configuration */
interface PhaseConfig {
  icon: LucideIcon
  baseMessage: string
  color: string
  bgColor: string
  animate: 'pulse' | 'spin-slow' | 'typing'
}

/**
 * 스트리밍 단계별 Settings
 */
const PHASE_CONFIG: Record<StreamingPhase, PhaseConfig> = {
  connecting: {
    icon: Plug,
    baseMessage: 'Connecting',
    color: 'text-ide-muted',
    bgColor: 'bg-ide-elevated/50',
    animate: 'pulse',
  },
  thinking: {
    icon: Brain,
    baseMessage: 'Thinking',
    color: 'text-purple-400',
    bgColor: 'bg-purple-500/10',
    animate: 'pulse',
  },
  tool_call: {
    icon: Wrench,
    baseMessage: 'Using tools',
    color: 'text-amber-400',
    bgColor: 'bg-amber-500/10',
    animate: 'spin-slow',
  },
  native_tool: {
    icon: Search,
    baseMessage: 'Searching',
    color: 'text-blue-400',
    bgColor: 'bg-blue-500/10',
    animate: 'pulse',
  },
  writing: {
    icon: Pencil,
    baseMessage: 'Typing',
    color: 'text-emerald-400',
    bgColor: 'bg-emerald-500/10',
    animate: 'typing',
  },
  processing: {
    icon: Zap,
    baseMessage: 'Processing',
    color: 'text-cyan-400',
    bgColor: 'bg-cyan-500/10',
    animate: 'pulse',
  },
}

/** Tool name mapping */
const toolNameMap: Record<string, string> = {
  web_search: 'Web search',
  code_interpreter: 'Run code',
  read_file: 'Read file',
  write_file: 'Write file',
  edit_file: 'Edit file',
  list_directory: 'Browse folder',
  create_directory: 'Create folder',
  delete_file: 'Delete file',
  search_files: 'Search files',
  grep: 'Text search',
  glob: 'Pattern search',
  http_request: 'API call',
  execute_script: 'Run script',
  add_node: 'Add node',
  update_node: 'Update node',
  remove_node: 'Delete node',
  get_graph: 'Get graph',
}

/**
 * 도구 이름을 사용자 친화적으로 변환
 */
function formatToolName(toolName: string | null | undefined): string {
  if (!toolName) return ''

  if (toolNameMap[toolName]) {
    return toolNameMap[toolName]
  }

  // snake_case를 사람이 읽기 쉽게 변환
  return toolName
    .replace(/_/g, ' ')
    .replace(/\b\w/g, c => c.toUpperCase())
}

/**
 * 타이핑 점 애니메이션
 */
function TypingDots(): ReactNode {
  return (
    <span className="inline-flex gap-0.5 ml-1">
      <span className="typing-dot" style={{ animationDelay: '0ms' }}>.</span>
      <span className="typing-dot" style={{ animationDelay: '150ms' }}>.</span>
      <span className="typing-dot" style={{ animationDelay: '300ms' }}>.</span>
    </span>
  )
}

export interface IntelligencePulseGlyphProps {
  className?: string
}

export function IntelligencePulseGlyph({ className = '' }: IntelligencePulseGlyphProps): ReactNode {
  return (
    <span className={className ? `intelligence-glyph ${className}` : 'intelligence-glyph'} aria-hidden="true">
      <span className="intelligence-glyph__ring" />
      <span className="intelligence-glyph__core" />
      <span className="intelligence-glyph__orbit intelligence-glyph__orbit--a">
        <span className="intelligence-glyph__node intelligence-glyph__node--a" />
      </span>
      <span className="intelligence-glyph__orbit intelligence-glyph__orbit--b">
        <span className="intelligence-glyph__node intelligence-glyph__node--b" />
      </span>
      <span className="intelligence-glyph__orbit intelligence-glyph__orbit--c">
        <span className="intelligence-glyph__node intelligence-glyph__node--c" />
      </span>
    </span>
  )
}

/** Main component props */
export interface StreamingIndicatorProps {
  phase?: StreamingPhase
  toolName?: string | null
  processorName?: string | null
  step?: number | null
  startTime?: number | null
  className?: string
}


export const SESSION_COMPACTION_PROCESSOR_NAME = 'Session compaction'
export const SESSION_COMPACTION_HEARTBEAT_INTERVAL_MS = 5_000

export function isSessionCompactionActivity(
  phase: StreamingPhase,
  processorName: string | null | undefined
): boolean {
  return phase === 'processing' && processorName === SESSION_COMPACTION_PROCESSOR_NAME
}

function resolveSessionCompactionHeartbeatStartTime(
  phase: StreamingPhase,
  processorName: string | null | undefined,
  startTime: number | null | undefined
): number | null {
  return isSessionCompactionActivity(phase, processorName)
    && typeof startTime === 'number'
    && Number.isFinite(startTime)
    ? startTime
    : null
}

function useSessionCompactionHeartbeat(
  phase: StreamingPhase,
  processorName: string | null | undefined,
  startTime: number | null | undefined
): number | null {
  const heartbeatStartTime = resolveSessionCompactionHeartbeatStartTime(
    phase,
    processorName,
    startTime
  )
  const [, setHeartbeatTick] = useState(0)

  useEffect(() => {
    if (heartbeatStartTime === null) return

    const timerId = window.setInterval(() => {
      setHeartbeatTick((current) => current + 1)
    }, SESSION_COMPACTION_HEARTBEAT_INTERVAL_MS)
    return () => window.clearInterval(timerId)
  }, [heartbeatStartTime])

  return heartbeatStartTime !== null ? Date.now() : null
}

export interface SessionCompactionActivityProps {
  summaryProgress?: SummaryProgress
  phase?: StreamingPhase
  processorName?: string | null
  startTime?: number | null
  className?: string
}

export function SessionCompactionActivity({
  summaryProgress,
  phase = 'processing',
  processorName = null,
  startTime = null,
  className = '',
}: SessionCompactionActivityProps): ReactNode {
  const { t } = useTranslation()
  const heartbeatNow = useSessionCompactionHeartbeat(phase, processorName, startTime)

  if (!isSessionCompactionActivity(phase, processorName)) return null

  const elapsedSeconds = heartbeatNow !== null && typeof startTime === 'number'
    ? Math.max(0, Math.floor((heartbeatNow - startTime) / 1000))
    : null
  let detail = t('chat.compactionActivity.description')
  switch (summaryProgress?.stage) {
    case 'preparing': detail = t('chat.compactionActivity.preparing'); break
    case 'awaiting_summary': detail = t('chat.compactionActivity.awaiting'); break
    case 'receiving':
      detail = t('chat.compactionActivity.receiving', { count: summaryProgress.characters.toLocaleString() })
      break
    case 'validating': detail = t('chat.compactionActivity.validating'); break
  }
  const rootClassName = className
    ? `session-compaction-activity ${className}`
    : 'session-compaction-activity'

  return (
    <span
      className={rootClassName}
      data-testid="session-compaction-activity"
      data-session-compaction-activity="true"
    >
      <span className="session-compaction-activity__copy">
        <span className="session-compaction-activity__title">
          {t('chat.compactionActivity.title')}
        </span>
        <span className="session-compaction-activity__description">
          {detail}
        </span>
      </span>
      {elapsedSeconds !== null ? (
        <span
          className="session-compaction-activity__elapsed"
          data-testid="session-compaction-heartbeat"
          role="timer"
          aria-label={t('chat.compactionActivity.elapsedAria', { seconds: elapsedSeconds })}
        >
          {t('chat.compactionActivity.elapsed', { seconds: elapsedSeconds })}
        </span>
      ) : null}
    </span>
  )
}

/**
 * 메인 스트리밍 인디케이터 컴포넌트
 */
function StreamingIndicator({
  phase = 'connecting',
  toolName = null,
  processorName = null,
  step = null,
  className = '',
}: StreamingIndicatorProps) {
  const config = PHASE_CONFIG[phase] || PHASE_CONFIG.connecting
  const Icon = config.icon

  // 메시지 결정
  let message = config.baseMessage
  if (phase === 'tool_call' && toolName) {
    message = formatToolName(toolName)
  } else if (phase === 'native_tool' && toolName) {
    message = formatToolName(toolName)
  } else if (phase === 'processing' && processorName) {
    message = processorName
  } else if (phase === 'connecting' && processorName) {
    message = processorName
  }

  // 스텝 표시
  const stepIndicator = step ? (
    <span className="text-xs text-ide-muted ml-1">
      (Step {step})
    </span>
  ) : null

  return (
    <div
      className={`
        streaming-indicator
        flex items-center gap-2.5 px-3 py-2 rounded-lg
        ${config.bgColor}
        animate-fade-in
        ${className}
      `}
    >
      {/* 아이콘 컨테이너 */}
      <div className="relative flex items-center justify-center w-5 h-5">
        <Icon
          size={16}
          className={`
            ${config.color}
            ${config.animate === 'spin-slow' ? 'animate-spin-slow' : ''}
            ${config.animate === 'pulse' ? 'animate-pulse' : ''}
            ${config.animate === 'typing' ? 'animate-bounce-gentle' : ''}
          `}
        />
        {config.animate === 'pulse' && (
          <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-current" />
        )}
      </div>

      {/* 메시지 */}
      <span className={`text-sm font-medium ${config.color}`}>
        {message}
        {stepIndicator}
        <TypingDots />
      </span>
    </div>
  )
}

/** Compact component props */
export interface StreamingIndicatorCompactProps {
  summaryProgress?: SummaryProgress
  phase?: StreamingPhase
  toolName?: string | null
  processorName?: string | null
  startTime?: number | null
}

/**
 * 컴팩트 버전 (인라인 표시용)
 */
export function StreamingIndicatorCompact({
  summaryProgress,
  phase = 'connecting',
  toolName = null,
  processorName = null,
  startTime = null,
}: StreamingIndicatorCompactProps): ReactNode {
  const config = PHASE_CONFIG[phase] || PHASE_CONFIG.connecting
  const Icon = config.icon

  let message = config.baseMessage
  if ((phase === 'tool_call' || phase === 'native_tool') && toolName) {
    message = formatToolName(toolName)
  } else if (phase === 'processing' && processorName) {
    message = processorName
  }

  if (isSessionCompactionActivity(phase, processorName)) {
    return (
      <div
        className="session-compaction-indicator streaming-contrast-status inline-flex min-w-0 max-w-full items-start gap-2 px-0 py-0 text-[13px] animate-fade-in"
        data-streaming-phase={phase}
      >
        <Icon size={14} className="mt-0.5 shrink-0 opacity-95 animate-pulse" />
        <SessionCompactionActivity
          summaryProgress={summaryProgress}
          phase={phase}
          processorName={processorName}
          startTime={startTime}
        />
      </div>
    )
  }

  return (
    <div className="streaming-contrast-status inline-flex min-w-0 max-w-full items-center gap-1.5 px-0 py-0 text-[13px] animate-fade-in" data-streaming-phase={phase}>
      <Icon size={14} className="shrink-0 opacity-95 animate-pulse" />
      <span className="truncate font-bold tracking-[-0.015em]">{message}</span>
      <span className="opacity-70"><TypingDots /></span>
    </div>
  )
}

/** Minimal component props */
export interface StreamingIndicatorMinimalProps {
  summaryProgress?: SummaryProgress
  phase?: StreamingPhase
  toolName?: string | null
  processorName?: string | null
  startTime?: number | null
  className?: string
}

/**
 * 최소 버전 (스피너 + 동적 텍스트)
 */
export function StreamingIndicatorMinimal({
  summaryProgress,
  phase = 'connecting',
  toolName = null,
  processorName = null,
  startTime = null,
  className = '',
}: StreamingIndicatorMinimalProps): ReactNode {
  const config = PHASE_CONFIG[phase] || PHASE_CONFIG.connecting
  const messages: Record<StreamingPhase, string> = {
    connecting: processorName || 'Connecting',
    thinking: 'Thinking',
    tool_call: toolName ? formatToolName(toolName) : 'Running tools',
    native_tool: toolName ? formatToolName(toolName) : 'Searching',
    writing: 'Typing',
    processing: processorName || 'Processing',
  }

  const message = messages[phase] || 'Processing'

  if (isSessionCompactionActivity(phase, processorName)) {
    return (
      <div
        className={`session-compaction-indicator loading-text loading-text--stream streaming-contrast-status intelligence-stream ${className}`}
        data-streaming-phase={phase}
      >
        <IntelligencePulseGlyph />
        <SessionCompactionActivity
          summaryProgress={summaryProgress}
          phase={phase}
          processorName={processorName}
          startTime={startTime}
        />
      </div>
    )
  }

  return (
    <div className={`loading-text loading-text--stream streaming-contrast-status intelligence-stream ${className}`} data-streaming-phase={phase}>
      <IntelligencePulseGlyph />
      <span className="intelligence-stream__label">
        {message}
        <TypingDots />
      </span>
    </div>
  )
}

/** Rich component props */
export interface StreamingIndicatorRichProps {
  phase?: StreamingPhase
  toolName?: string | null
  processorName?: string | null
  step?: number | null
  elapsedTime?: number
  startTime?: number | null
}

/**
 * 풍부한 버전 (카드 스타일)
 */
export function StreamingIndicatorRich({
  phase = 'connecting',
  toolName = null,
  processorName = null,
  step = null,
}: StreamingIndicatorRichProps): ReactNode {
  const config = PHASE_CONFIG[phase] || PHASE_CONFIG.connecting
  const Icon = config.icon

  let message = config.baseMessage
  if ((phase === 'tool_call' || phase === 'native_tool') && toolName) {
    message = formatToolName(toolName)
  } else if (phase === 'processing' && processorName) {
    message = processorName
  } else if (phase === 'connecting' && processorName) {
    message = processorName
  }

  return (
    <div
      className={`
        streaming-indicator-rich
        flex items-center gap-3 px-4 py-3 rounded-xl
        ${config.bgColor}
        border border-white/5
        backdrop-blur-sm
        animate-fade-in
      `}
    >
      {/* 아이콘 */}
      <div
        className={`
          relative flex items-center justify-center
          w-10 h-10 rounded-full
          ${config.bgColor}
          ring-2 ring-white/10
        `}
      >
        <Icon size={20} className={config.color} />
        <span className="absolute inset-0 rounded-full animate-ping opacity-20 bg-current" />
      </div>

      {/* 텍스트 영역 */}
      <div className="flex flex-col gap-0.5">
        <span className={`text-sm font-semibold ${config.color}`}>
          {message}
          <TypingDots />
        </span>
        {step ? (
          <span className="text-xs text-ide-muted">Step {step}</span>
        ) : null}
      </div>

      {/* 프로그레스 바 */}
      <div className="flex-1 h-1 bg-white/5 rounded-full overflow-hidden ml-2">
        <div
          className={`h-full ${config.color.replace('text-', 'bg-')} rounded-full animate-progress`}
          style={{ width: '60%' }}
        />
      </div>
    </div>
  )
}

export default memo(StreamingIndicator)
