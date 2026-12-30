/**
 * HITL InlineStyle - Inline approval card in chat
 *
 * Supports both:
 * - Recursion-Level: Tool execution approval (tool_name, tool_args)
 * - Graph-Level: General approval/input/choice (prompt, input_type, choices)
 */
import { memo, useState, type ChangeEvent, type KeyboardEvent } from 'react'
import {
  Check,
  ChevronDown,
  ChevronRight,
  Loader2,
  Wrench,
  X,
} from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../../locales'
import IntentSummaryCard from '../../hitl/IntentSummaryCard'
import {
  HITL_INPUT_TYPE_QUESTION,
  buildHitlIntentSummary,
  normalizeHitlIntent,
  type HitlRiskLevel,
} from '../../hitl/intentSummary'
import type { AskAnswer, AskQuestion } from '../../contracts/sse'
import AskQuestionForm from './AskQuestionForm'
import BrowserAuthCard from './BrowserAuthCard'
import { parseBrowserAuthPrompt } from '../../contracts/browserAuth'

/** Risk level configuration */
interface RiskConfig {
  container: string
  headerDot: string
  badge: string
}

/** HITL decision handler */
type HITLDecisionHandler = (
  token: string,
  approved: boolean,
  data?: {
    modified_input?: string
    modified_args?: Record<string, unknown>
    /**
     * ASK answer payload. Deliberately separate from modified_args: the backend
     * executes modified_args as tool arguments, so an answer routed through it
     * would be run instead of read.
     */
    answer?: { answers: AskAnswer[] }
    session_id?: string
    execution_id?: string
  }
) => void | Promise<void>

/** HITL block data */
export interface HITLRequestBlock {
  status?: 'pending' | 'approved' | 'rejected' | 'timeout' | 'not_accepted'
  status_message?: string
  statusMessage?: string
  risk_level?: HitlRiskLevel
  riskLevel?: HitlRiskLevel
  interrupt_type?: 'approval' | 'input' | 'choice' | 'question'
  interruptType?: 'approval' | 'input' | 'choice' | 'question'
  input_type?: 'approval' | 'input' | 'choice' | 'question'
  inputType?: 'approval' | 'input' | 'choice' | 'question'
  checkpoint_id?: string
  checkpointId?: string
  resume_token?: string
  resumeToken?: string
  session_id?: string
  sessionId?: string
  execution_id?: string
  executionId?: string
  message?: string
  prompt?: string
  tool_name?: string
  toolName?: string
  tool_args?: Record<string, unknown> | string
  toolArgs?: Record<string, unknown> | string
  skeleton_args?: Record<string, unknown>
  skeletonArgs?: Record<string, unknown>
  reason?: string
  choices?: string[]
  questions?: AskQuestion[]
  [key: string]: unknown
}

/** Component props */
export interface InlineStyleProps {
  block: HITLRequestBlock
  onApprove?: HITLDecisionHandler
  onReject?: HITLDecisionHandler
  onInlineHitlDecision?: HITLDecisionHandler
}

function InlineStyle({ block, onApprove, onReject, onInlineHitlDecision }: InlineStyleProps) {
  const { t, locale } = useTranslation()
  const [submitting, setSubmitting] = useState(false)
  const [showDetails, setShowDetails] = useState(false)
  const [inputValue, setInputValue] = useState('')

  const approveHandler = onApprove || onInlineHitlDecision
  const rejectHandler = onReject || onInlineHitlDecision

  const normalized = normalizeHitlIntent(block, locale)
  const summary = buildHitlIntentSummary(normalized, locale)

  const riskConfig: Record<HitlRiskLevel, RiskConfig> = {
    high: {
      container: 'border-red-500/18',
      headerDot: 'bg-red-500/80',
      badge: 'border-red-500/20 bg-red-500/10',
    },
    moderate: {
      container: 'border-amber-500/18',
      headerDot: 'bg-amber-500/80',
      badge: 'border-amber-500/20 bg-amber-500/10',
    },
    safe: {
      container: 'border-blue-500/18',
      headerDot: 'bg-blue-500/80',
      badge: 'border-blue-500/20 bg-blue-500/10',
    },
  }

  const riskLevel = normalized.riskLevel
  const risk = riskConfig[riskLevel || 'safe'] || riskConfig.safe

  const inputType = normalized.inputType
  // 질문 페이로드가 없으면 질문 카드를 그릴 수 없다. 선택지 없는 빈 모달을 띄우느니
  // 승인 카드로 떨어뜨려 최소한 계속 진행할 수단은 남긴다.
  const isQuestion =
    inputType === HITL_INPUT_TYPE_QUESTION && normalized.questions.length > 0
  const isGraphLevel = Boolean(normalized.checkpointId || normalized.prompt)
  const choices = normalized.choices
  const toolName = normalized.toolName
  const toolArgs = normalized.toolArgs
  const actionToken = normalized.resumeToken || ''
  const isActionable = actionToken.length > 0 && normalized.status === 'pending'
  const binding = {
    session_id: normalized.sessionId,
    execution_id: normalized.executionId,
  }

  if ('browser_auth' in block && block.browser_auth !== undefined && block.browser_auth !== null) {
    const prompt = parseBrowserAuthPrompt(block.browser_auth)
    return prompt ? <BrowserAuthCard key={prompt.challenge_id} prompt={prompt} status={block.status} /> : null
  }
  if (normalized.status === 'not_accepted') {
    return (
      <div className="my-1 rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-[11px] text-ide-text">
        <p className="font-semibold">{t('chat.hitl.notAccepted')}</p>
        <p className="mt-0.5 leading-snug text-ide-muted">
          {normalized.statusMessage || t('chat.hitl.notAcceptedDetail')}
        </p>
      </div>
    )
  }

  if (normalized.status === 'approved') {
    return (
      <div className="inline-flex items-center gap-1 rounded-full border border-emerald-500/22 bg-emerald-500/10 px-2 py-0.5 text-[10px] text-ide-text">
        <div className="flex h-3.5 w-3.5 flex-shrink-0 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-600">
          <Check size={9} />
        </div>
        <span className="font-medium text-ide-text">{t('chat.hitl.approved')}</span>
        {toolName && <code className="max-w-[120px] truncate text-ide-muted">{toolName}</code>}
      </div>
    )
  }

  if (normalized.status === 'rejected' || normalized.status === 'timeout') {
    return (
      <div className="inline-flex items-center gap-1 rounded-full border border-rose-500/22 bg-rose-500/10 px-2 py-0.5 text-[10px] text-ide-text">
        <div className="flex h-3.5 w-3.5 flex-shrink-0 items-center justify-center rounded-full bg-rose-500/15 text-rose-500">
          <X size={9} />
        </div>
        <span className="font-medium text-ide-text">
          {normalized.status === 'timeout' ? t('chat.hitl.timeout') : t('chat.hitl.rejected')}
        </span>
        {toolName && <code className="max-w-[120px] truncate text-ide-muted">{toolName}</code>}
      </div>
    )
  }

  const handleApprove = async () => {
    if (submitting || !isActionable) return
    setSubmitting(true)
    try {
      if (isGraphLevel && inputType === 'input') {
        await approveHandler?.(actionToken, true, {
          ...binding,
          modified_input: inputValue,
        })
      } else {
        await approveHandler?.(actionToken, true, binding)
      }
    } finally {
      setSubmitting(false)
    }
  }

  const handleReject = async () => {
    if (submitting || !isActionable) return
    setSubmitting(true)
    try {
      await rejectHandler?.(actionToken, false, binding)
    } finally {
      setSubmitting(false)
    }
  }

  const handleAnswer = async (answers: AskAnswer[]) => {
    if (submitting || !isActionable) return
    setSubmitting(true)
    try {
      await approveHandler?.(actionToken, true, {
        ...binding,
        answer: { answers },
      })
    } finally {
      setSubmitting(false)
    }
  }

  const handleChoice = async (choice: string) => {
    if (submitting || !isActionable) return
    setSubmitting(true)
    try {
      await approveHandler?.(actionToken, true, {
        ...binding,
        modified_input: choice,
      })
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      className={clsx(
        'my-1 space-y-1.5 overflow-hidden rounded-lg border bg-panel-bg/75 px-2.5 py-2 sm:space-y-2 sm:px-3 sm:py-2.5',
        risk.container
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 space-y-0.5">
          <div className="flex items-center gap-1.5">
            <div className={clsx('h-1.5 w-1.5 flex-shrink-0 rounded-full', risk.headerDot)} />
            <p className="text-[9px] font-medium uppercase tracking-[0.08em]">
              {isQuestion ? t('chat.hitl.question.label') : t('chat.hitl.approvalLabel')}
            </p>
          </div>
          <div className="min-w-0">
            <p className="break-words text-[12px] font-semibold leading-snug text-ide-text sm:text-[13px]">
              {summary.title}
            </p>
            <p className="mt-0.5 break-words text-[10px] leading-snug sm:text-[11px]">
              {summary.action}
            </p>
          </div>
        </div>
        {riskLevel && (
          <span
            className={clsx(
              'inline-flex h-5 shrink-0 items-center rounded-full border px-2 text-[9px] font-semibold uppercase tracking-[0.08em]',
              risk.badge
            )}
          >
            {t(`chat.hitl.risk.${riskLevel}`)}
          </span>
        )}
      </div>

      {/* "Execution Intent"는 승인 언어이고, 질문에서는 reason이 첫 질문과 같은 문장이라
          바로 아래 질문 본문을 그대로 한 번 더 보여주게 된다. */}
      {!isQuestion && (
        <IntentSummaryCard
          summary={summary}
          compact
          embedded
          hideTitle
          tone={riskLevel || 'safe'}
          className="border-t border-ide-border/60 pt-1.5"
        />
      )}

      {!isActionable && (
        <p className="border-t border-amber-500/20 pt-1.5 text-[10px] leading-snug">
          {t('chat.hitl.resumeUnavailable')}
        </p>
      )}

      {/* 질문 카드는 질문 자체가 본문이라 tool_args 접이식이 같은 내용을 두 번 보여준다. */}
      {!isQuestion && (toolName || toolArgs) && (
        <div className="border-t border-ide-border/60 pt-1.5">
          <button
            type="button"
            onClick={() => setShowDetails(!showDetails)}
            aria-expanded={showDetails}
            className="flex w-full min-w-0 items-center justify-between gap-1.5 px-0 py-0.5 text-[10px] text-ide-muted transition-colors hover:text-ide-text"
          >
            <div className="flex min-w-0 items-center gap-1.5">
              <Wrench size={10} className="shrink-0 text-ide-accent" />
              <span className="shrink-0 font-medium">{t('chat.hitl.technicalPayload')}</span>
              <code className="max-w-[120px] truncate sm:max-w-[140px]">
                {toolName || 'requested_tool'}
              </code>
            </div>
            {toolArgs && (showDetails ? <ChevronDown size={10} /> : <ChevronRight size={10} />)}
          </button>
          {showDetails && toolArgs && (
            <pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap break-all rounded-md border p-2 text-[10px] leading-snug sm:max-h-32">
              {typeof toolArgs === 'object'
                ? JSON.stringify(toolArgs, null, 2)
                : String(toolArgs)}
            </pre>
          )}
        </div>
      )}

      {isQuestion && (
        <AskQuestionForm
          key={actionToken || normalized.checkpointId || 'question'}
          questions={normalized.questions}
          submitting={submitting}
          actionable={isActionable}
          onSubmit={handleAnswer}
          onDismiss={handleReject}
        />
      )}

      {!isQuestion && inputType === 'input' && (
        <div className="space-y-1 border-t border-ide-border/60 pt-1.5">
          <label className="text-[9px] font-medium uppercase tracking-[0.08em]">
            {t('chat.hitl.requiredInput')}
          </label>
          <input
            type="text"
            value={inputValue}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setInputValue(e.target.value)}
            placeholder={t('chat.hitl.requiredInputPlaceholder')}
            className="w-full rounded-md border border-ide-border/80 px-2.5 py-1.5 text-[11px] text-ide-text focus:border-ide-accent focus:outline-none focus:ring-1"
            disabled={submitting}
            onKeyDown={(e: KeyboardEvent) => e.key === 'Enter' && inputValue.trim() && handleApprove()}
          />
        </div>
      )}

      {!isQuestion && inputType === 'choice' && choices.length > 0 && (
        <div className="flex flex-wrap gap-1 border-t border-ide-border/60 pt-1.5">
          {choices.map((choice, idx) => (
            <button
              key={idx}
              type="button"
              onClick={() => handleChoice(choice)}
              disabled={submitting || !isActionable}
              className="rounded-full border border-ide-border/70 px-2 py-1 text-[10px] font-medium transition-colors hover:bg-ide-hover disabled:opacity-50 sm:px-2.5"
            >
              {choice}
            </button>
          ))}
        </div>
      )}

      {/* 질문은 자체 제출/건너뛰기 액션을 갖는다. 승인 푸터를 같이 그리면
          오너에게 Approve와 Submit answer 두 개의 확정 버튼이 보인다. */}
      {!isQuestion && inputType !== 'choice' && (
        <div className="flex items-center gap-1.5 border-t border-ide-border/60 pt-1.5">
          <button
            type="button"
            onClick={handleApprove}
            disabled={submitting || !isActionable || (inputType === 'input' && !inputValue.trim())}
            className="flex h-7 flex-1 items-center justify-center gap-1 rounded-full border border-ide-accent/30 px-2 text-[10px] font-medium text-ide-text transition-colors disabled:cursor-not-allowed disabled:opacity-50 sm:h-8 sm:px-3 sm:text-[11px]"
          >
            <Check size={10} className="text-ide-accent" />
            {t('chat.hitl.approve')}
          </button>
          <button
            type="button"
            onClick={handleReject}
            disabled={submitting || !isActionable}
            className="flex h-7 flex-1 items-center justify-center gap-1 rounded-full border border-ide-border/70 px-2 text-[10px] font-medium transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50 sm:h-8 sm:px-3 sm:text-[11px]"
          >
            <X size={10} className="text-rose-500" />
            {t('chat.hitl.reject')}
          </button>
          {submitting && (
            <div className="flex items-center gap-1 text-[10px] text-ide-muted">
              <Loader2 size={10} className="animate-spin" />
              <span>{t('chat.hitl.applying')}</span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default memo(InlineStyle)
