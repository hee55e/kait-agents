import clsx from 'clsx'
import { useMemo } from 'react'

import { useTranslation } from '../../locales'
import type { HITLRequest, StreamingPhase as CoreStreamingPhase } from './core/types'
import type { RuntimeResidue } from './utils/streaming/persistence'
import { HITL_INPUT_TYPE_QUESTION, normalizeHitlIntent } from './hitl/intentSummary'
import {
  StreamingIndicatorCompact,
  StreamingIndicatorMinimal,
  type StreamingPhase as IndicatorStreamingPhase,
} from './StreamingIndicator'
import {
  resolveSessionSubscription,
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  useSessionSubscriptionIndex,
} from './utils/sessionSubscriptions'

function resolveStreamingIndicatorPhase(
  effectiveStreamingPhase: CoreStreamingPhase,
  subscriptionStatus: string,
  streamingActive: boolean
): IndicatorStreamingPhase | null {
  const normalizedPhase = typeof effectiveStreamingPhase?.phase === 'string'
    ? effectiveStreamingPhase.phase.trim().toLowerCase()
    : 'idle'

  if (streamingActive && normalizedPhase !== 'idle') {
    return normalizedPhase as IndicatorStreamingPhase
  }

  if (subscriptionStatus === 'streaming' || subscriptionStatus === 'pending') {
    return 'connecting'
  }

  return null
}

function shouldShowSubscriptionStreaming(subscriptionStatus: string): boolean {
  return subscriptionStatus === 'streaming' || subscriptionStatus === 'pending'
}

export interface RuntimeStatusRailProps {
  variant: 'panel' | 'full'
  activeSessionKey: string
  sessionId?: string | null
  currentAIId?: string | null
  effectiveStreamingPhase: CoreStreamingPhase
  streamingActive: boolean
  hitlRequest: HITLRequest | null
  hasPendingHitl: boolean
  hitlVisible: boolean
  /**
   * Backend evidence that an execution stopped while an approval was
   * outstanding. This — not a subscription status that happens to still read
   * `hitl` — is what owns the non-actionable "parked" banner. A derived flag
   * cannot distinguish "still waiting" from "stopped and never cleaned up", so
   * driving the banner from it produced a permanent card with no button.
   */
  hitlResidue?: RuntimeResidue | null
  onReviewHitl?: () => void
}

export default function RuntimeStatusRail({
  variant,
  activeSessionKey,
  sessionId = null,
  currentAIId = null,
  effectiveStreamingPhase,
  streamingActive,
  hitlRequest,
  hasPendingHitl,
  hitlVisible,
  hitlResidue = null,
  onReviewHitl,
}: RuntimeStatusRailProps) {
  const { t } = useTranslation()
  const subscriptionIndex = useSessionSubscriptionIndex()

  const subscription = useMemo(
    () => resolveSessionSubscription(subscriptionIndex, sessionId, activeSessionKey, currentAIId),
    [activeSessionKey, currentAIId, sessionId, subscriptionIndex]
  )

  // 질문과 승인은 오너가 할 행위가 다르다. 한 문구로 뭉개면 질문에도
  // "승인 대기"가 붙어서 승인/거절만 있는 카드처럼 읽힌다.
  const hitlIntent = useMemo(
    () => normalizeHitlIntent((hitlRequest as unknown as Record<string, unknown>) || null),
    [hitlRequest]
  )
  const isQuestionHitl =
    hitlIntent.inputType === HITL_INPUT_TYPE_QUESTION && hitlIntent.questions.length > 0

  const subscriptionStatus = subscription?.status || 'idle'
  const hasSubscriptionStreaming = shouldShowSubscriptionStreaming(subscriptionStatus)
  // 배너는 두 사실 중 하나에만 근거한다: 지금 이행 가능한 요청이 있거나(hasPendingHitl),
  // 백엔드가 "승인 대기 중 멈췄다"고 보고했거나(residue). subscription 상태는
  // 파생값이라 해결·종료 뒤에도 'hitl'로 남을 수 있고, 그게 유령 배너였다.
  const hasHitlResidue = Boolean(hitlResidue)
  // Retain the server failure as information, never as a fresh answer obligation.
  const hasUnacceptedHitl = hitlIntent.status === 'not_accepted'
  const hasActionableHitl = hasPendingHitl && !hasUnacceptedHitl
  // The modal is the sole decision surface while open. Keeping the rail visible
  // underneath repeats the same owner obligation and makes one request look like
  // multiple pending decisions. Once the modal closes, the compact rail returns
  // as the durable re-entry affordance.
  const shouldShowHitl = !hitlVisible && (hasActionableHitl || hasUnacceptedHitl || hasHitlResidue)
  const streamingIndicatorPhase = resolveStreamingIndicatorPhase(
    effectiveStreamingPhase,
    subscriptionStatus,
    streamingActive
  )
  const shouldShowStreaming = !shouldShowHitl && streamingIndicatorPhase !== null
  const railVisible = shouldShowHitl || shouldShowStreaming

  const sourceLabel = subscription?.sourceKind
    ? SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]
      ? t(SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]!)
      : null
    : null

  const statusLabel = hasUnacceptedHitl
    ? t('chat.hitl.notAccepted')
    : isQuestionHitl && hasActionableHitl
      ? t('chat.hitl.status.question')
      : t(
        SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[
          shouldShowHitl ? 'hitl' : hasSubscriptionStreaming ? subscriptionStatus as 'streaming' | 'pending' : 'pending'
        ]
      )

  // 질문 카드의 제목은 질문 그 자체여야 한다. 메시지가 비어 있을 때만
  // 첫 질문 본문으로 대체한다.
  const promptText = (hitlRequest?.message || '').trim()
  const questionFallback = isQuestionHitl ? hitlIntent.questions[0]?.question || '' : ''
  const residueText = (hitlResidue?.message || '').trim()
  const title = hasActionableHitl || hasUnacceptedHitl
    ? promptText || questionFallback || t('chat.hitl.pendingTitle')
    : residueText || t('chat.hitl.restoringTitle')

  // 보류 중일 때는 부연 설명을 붙이지 않는다. "이 요청은 세션에 묶여 있고
  // 해결될 때까지 복구된다" 같은 문장은 오너가 할 행위를 알려주지 않는다.
  const detail = hasUnacceptedHitl
    ? hitlIntent.statusMessage || t('chat.hitl.notAcceptedDetail')
    : hasActionableHitl
      ? (isQuestionHitl && hitlIntent.questions.length > 1
        ? t('chat.hitl.question.count', { count: hitlIntent.questions.length })
        : null)
      : t('chat.hitl.restoringDetail')

  if (!railVisible) {
    return null
  }

  const shellClassName = clsx(
    'chat-streaming-rail-shell',
    variant === 'panel' ? 'chat-streaming-rail-shell--panel' : 'chat-streaming-rail-shell--full'
  )

  return (
    <div className={shellClassName}>
      <div
        className={clsx('chat-streaming-rail', !railVisible && 'chat-streaming-rail--hidden')}
        aria-hidden={!railVisible}
      >
        {shouldShowHitl ? (
          <div className="flex w-full min-w-0 max-w-full items-center gap-2.5 rounded-lg border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-3 py-2 text-[color:var(--status-warning-text)]">
            <div className="min-w-0 flex-1">
              <div className="flex min-w-0 items-center gap-1">
                <span
                  className="h-1.5 w-1.5 flex-shrink-0 rounded-full bg-[color:var(--status-warning-text)]"
                  aria-hidden="true"
                />
                <span className="flex-shrink-0 text-[10px] font-medium text-[color:var(--status-warning-text-muted)]">
                  {statusLabel}
                </span>
                {sourceLabel ? (
                  <span className="truncate text-[10px] text-[color:var(--status-warning-text-muted)]">
                    · {sourceLabel}
                  </span>
                ) : null}
              </div>
              {/* 승인 문구는 잘리면 판단 근거가 사라진다. 줄바꿈은 허용하고
                  상한만 둔다 — truncate는 쓰지 않는다. */}
              <div className="line-clamp-3 whitespace-normal break-words text-[12px] font-medium leading-snug text-[color:var(--status-warning-text)]">
                {title}
              </div>
              {detail ? (
                <div className="truncate text-[10.5px] leading-snug text-[color:var(--status-warning-text-muted)]">
                  {detail}
                </div>
              ) : null}
            </div>
            {/* 리뷰 표면이 이미 열려 있으면 같은 행위를 두 번 제안하지 않는다. */}
            {hasActionableHitl && onReviewHitl && !hitlVisible ? (
              <button
                type="button"
                onClick={onReviewHitl}
                className="flex-shrink-0 rounded-full border border-[color:var(--status-warning-border)] px-3 py-1 text-[11px] font-medium text-[color:var(--status-warning-text)] transition-colors hover:bg-[color:var(--status-warning-surface-hover)]"
              >
                {isQuestionHitl ? t('chat.hitl.review.answer') : t('chat.hitl.review.approval')}
              </button>
            ) : null}
          </div>
        ) : shouldShowStreaming ? (
          variant === 'panel' ? (
            <StreamingIndicatorCompact
              phase={streamingIndicatorPhase}
              toolName={effectiveStreamingPhase.toolName}
              processorName={effectiveStreamingPhase.processorName}
              startTime={effectiveStreamingPhase.startTime}
              summaryProgress={effectiveStreamingPhase.summaryProgress}
            />
          ) : (
            <StreamingIndicatorMinimal
              phase={streamingIndicatorPhase}
              toolName={effectiveStreamingPhase.toolName}
              processorName={effectiveStreamingPhase.processorName}
              startTime={effectiveStreamingPhase.startTime}
              summaryProgress={effectiveStreamingPhase.summaryProgress}
            />
          )
        ) : null}
      </div>
    </div>
  )
}
