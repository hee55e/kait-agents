/**
 * HITL review surface — opened from the runtime status rail.
 *
 * Two shapes, not one. An approval gate asks "may I run this?" and answers with
 * approve/reject. A question asks "which of these?" and answers with a
 * selection; rendering it as the approval gate leaves the owner a card with the
 * options nowhere on screen and two buttons that cannot express the answer.
 */
import { useEffect, useRef, useState, type ChangeEvent } from 'react'
import { createPortal } from 'react-dom'
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Wrench,
  X,
} from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import { useModalLifecycle } from '../ui/modalLifecycle'
import AskQuestionForm from './blocks/hitl_request/AskQuestionForm'
import type { AskAnswer, AskQuestion } from './contracts/sse'
import IntentSummaryCard from './hitl/IntentSummaryCard'
import {
  HITL_INPUT_TYPE_QUESTION,
  buildHitlIntentSummary,
  normalizeHitlIntent,
  type HitlRiskLevel,
} from './hitl/intentSummary'

/** HITL request data */
export interface HITLRequest {
  checkpoint_id?: string
  checkpointId?: string
  execution_id?: string
  executionId?: string
  session_id?: string
  sessionId?: string
  message?: string
  prompt?: string
  interrupt_type?: string
  interruptType?: string
  input_type?: 'approval' | 'input' | 'choice' | 'question'
  inputType?: 'approval' | 'input' | 'choice' | 'question'
  choices?: string[]
  questions?: AskQuestion[]
  pending_output?: unknown
  pendingOutput?: unknown
  tool_name?: string
  toolName?: string
  risk_level?: HitlRiskLevel
  riskLevel?: HitlRiskLevel
  skeleton_args?: Record<string, unknown>
  skeletonArgs?: Record<string, unknown>
  tool_args?: Record<string, unknown> | string
  toolArgs?: Record<string, unknown> | string
  reason?: string
  resume_token?: string
  resumeToken?: string
  status?: string
  status_message?: string
  statusMessage?: string
}

/** Decision response */
export interface HITLDecision {
  approved: boolean
  userResponse?: {
    modified_input?: string
    /**
     * ASK answer payload. Separate from modified_input because the backend runs
     * modified input as tool arguments — an answer routed there gets executed.
     */
    answer?: { answers: AskAnswer[] }
  }
}

/** Component props */
export interface HITLPromptModalProps {
  open: boolean
  request?: HITLRequest | null
  onDecision: (decision: HITLDecision) => void
  onClose: () => void
  submitting?: boolean
}

function formatUnknownValue(value: unknown): string {
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function HITLPromptModal({ open, request, onDecision, onClose, submitting }: HITLPromptModalProps) {
  const { t, locale } = useTranslation()
  const [inputValue, setInputValue] = useState('')
  const [showTechnicalDetails, setShowTechnicalDetails] = useState(false)
  const dialogRef = useRef<HTMLDivElement>(null)
  useModalLifecycle({
    open,
    containerRef: dialogRef,
    onEscape: submitting ? undefined : onClose,
    trapFocus: true,
  })

  const normalized = normalizeHitlIntent((request as Record<string, unknown> | null | undefined) || null, locale)
  const summary = buildHitlIntentSummary(normalized, locale)
  const prompt = normalized.prompt
  const interruptType = normalized.inputType
  const choices = normalized.choices
  const pendingOutput = normalized.pendingOutput
  const toolName = normalized.toolName
  const riskLevel = normalized.riskLevel
  const toolArgs = normalized.toolArgs
  const questions = normalized.questions
  // 선택지가 없는 질문은 답할 수 없다. 그때는 승인 게이트로 떨어뜨려 최소한
  // 계속 진행할 수단은 남긴다 — 인라인 카드와 같은 규칙이다.
  const isQuestion = interruptType === HITL_INPUT_TYPE_QUESTION && questions.length > 0
  // 재수화된 요청은 status가 'live'라 pending 검사로 막으면 안 된다.
  // 답을 되돌려 보낼 토큰이 있는지만 본다.
  const canAnswer =
    normalized.status !== 'not_accepted' &&
    Boolean(normalized.resumeToken || normalized.checkpointId)
  // 질문 본문이 제목과 같으면 같은 문장을 두 번 읽게 된다.
  const questionHeading = questions.some((question) => question.question.trim() === prompt.trim())
    ? null
    : prompt

  const riskBadgeClass: Record<HitlRiskLevel, string> = {
    high: 'border-red-500/20 bg-red-500/10',
    moderate: 'border-amber-500/20 bg-amber-500/10',
    safe: 'border-blue-500/20 bg-blue-500/10',
  }

  const riskIconClass: Record<HitlRiskLevel, string> = {
    high: 'border-red-500/18 bg-red-500/10 text-red-500',
    moderate: 'border-amber-500/18 bg-amber-500/10 text-amber-500',
    safe: 'border-blue-500/18 bg-blue-500/10 text-blue-500',
  }

  const riskPanelClass: Record<HitlRiskLevel, string> = {
    high: 'border-red-500/18',
    moderate: 'border-amber-500/18',
    safe: 'border-blue-500/18',
  }

  useEffect(() => {
    if (open) {
      setInputValue('')
      setShowTechnicalDetails(false)
    }
  }, [open, normalized.checkpointId])

  if (!open) return null


  if (normalized.status === 'not_accepted') {
    return createPortal(
      <div ref={dialogRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label={prompt} className="modal-overlay-heavy modal-overlay-responsive modal-overlay-dialog">
        <div className="modal-shell-responsive relative w-full max-w-[26rem] overflow-hidden rounded-2xl border border-amber-500/25 bg-ide-bg animate-scale-in">
          <button
            type="button"
            onClick={onClose}
            className="absolute right-2 top-2 flex h-8 w-8 items-center justify-center rounded-full text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
            aria-label={t('common.close')}
          >
            <X size={14} />
          </button>
          <div className="space-y-2 px-4 pb-4 pt-4 pr-12">
            <p className="text-[10px] font-medium uppercase tracking-[0.08em] text-amber-500">
              {t('chat.hitl.notAccepted')}
            </p>
            <p className="text-[12px] leading-snug text-ide-text">
              {normalized.statusMessage || t('chat.hitl.notAcceptedDetail')}
            </p>
          </div>
        </div>
      </div>,
      document.body
    )
  }

  const handleReject = () => {
    onDecision({ approved: false })
  }

  const handleAnswer = (answers: AskAnswer[]) => {
    onDecision({ approved: true, userResponse: { answer: { answers } } })
  }

  const handleApprove = () => {
    if (interruptType === 'input') {
      onDecision({
        approved: true,
        userResponse: { modified_input: inputValue },
      })
      return
    }

    onDecision({ approved: true })
  }

  const handleChoice = (choice: string) => {
    onDecision({
      approved: true,
      userResponse: { modified_input: choice },
    })
  }

  if (isQuestion) {
    return createPortal(
      <div ref={dialogRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label={prompt} className="modal-overlay-heavy modal-overlay-responsive modal-overlay-dialog">
        <div className="modal-shell-responsive relative flex w-full max-w-[26rem] flex-col overflow-hidden rounded-2xl border border-ide-border bg-ide-bg animate-scale-in">
          <button
            type="button"
            onClick={onClose}
            className="absolute right-1.5 top-1.5 flex h-10 w-10 items-center justify-center rounded-full text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text sm:right-2 sm:top-2 sm:h-8 sm:w-8"
            disabled={submitting}
            aria-label={t('common.close')}
          >
            <X size={14} />
          </button>

          <div className="flex min-h-0 flex-1 flex-col px-4 pb-3.5 pt-3.5">
            <div className="flex min-h-10 shrink-0 items-center gap-1.5 pr-10">
              <CircleHelp size={12} className="shrink-0 text-ide-accent" />
              <span className="text-[10px] font-medium uppercase tracking-[0.08em] text-ide-muted">
                {t('chat.hitl.question.label')}
              </span>
            </div>

            {questionHeading ? (
              <p className="mt-2 shrink-0 break-words text-[13px] font-semibold leading-snug text-ide-text">
                {questionHeading}
              </p>
            ) : null}

            {normalized.statusMessage && (
              <p role="alert" className="mt-2 shrink-0 break-words text-[12px] leading-snug text-amber-500">
                {normalized.statusMessage}
              </p>
            )}
            <div className="mt-2 flex min-h-0 flex-1 flex-col overflow-hidden">
              <AskQuestionForm
                key={normalized.resumeToken || normalized.checkpointId || 'question'}
                questions={questions}
                submitting={Boolean(submitting)}
                actionable={canAnswer}
                onSubmit={handleAnswer}
                onDismiss={handleReject}
              />
            </div>
          </div>
        </div>
      </div>,
      document.body
    )
  }

  return createPortal(
    <div ref={dialogRef} tabIndex={-1} role="dialog" aria-modal="true" aria-label={prompt} className="modal-overlay-heavy">
      <div
        className={clsx(
          'relative mx-3 w-full max-w-[28rem] overflow-hidden rounded-2xl border bg-ide-bg animate-scale-in',
          riskPanelClass[riskLevel || 'safe']
        )}
      >
        <button
          type="button"
          onClick={onClose}
          className="absolute right-2.5 top-2.5 rounded-full p-1.5 text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text"
          disabled={submitting}
          aria-label={t('common.close')}
        >
          <X size={14} />
        </button>

        <div className="space-y-3 p-3.5 sm:space-y-3.5 sm:p-4">
          <div className="flex items-start justify-between gap-2">
            <div className="flex min-w-0 items-start gap-2">
              <div
                className={clsx(
                  'mt-0.5 flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-md border border-ide-border/60 sm:h-6 sm:w-6',
                  riskIconClass[riskLevel || 'safe']
                )}
              >
                <AlertTriangle size={12} className="sm:h-[13px] sm:w-[13px]" />
              </div>
              <div className="min-w-0">
                <p className="text-[9px] font-medium uppercase tracking-[0.08em] sm:text-[10px]">
                  {t('chat.hitl.approvalLabel')}
                </p>
                <h3 className="mt-0.5 break-words text-[12px] font-semibold leading-snug text-ide-text sm:text-[13px]">
                  {prompt}
                </h3>
                <p className="mt-1 text-[10px] leading-snug sm:text-[11px]">
                  {t('chat.hitl.confirmSession')}
                </p>
              </div>
            </div>
            {riskLevel && (
              <span
                className={clsx(
                  'inline-flex h-5 flex-shrink-0 items-center rounded-full border px-2 text-[9px] font-semibold uppercase tracking-[0.08em]',
                  riskBadgeClass[riskLevel]
                )}
              >
                {t(`chat.hitl.risk.${riskLevel}`)}
              </span>
            )}
          </div>

          {normalized.statusMessage && (
            <p role="alert" className="break-words text-[12px] leading-snug text-amber-500">
              {normalized.statusMessage}
            </p>
          )}
          <IntentSummaryCard
            summary={summary}
            compact
            embedded
            hideTitle
            tone={riskLevel || 'safe'}
            className="border-t border-ide-border/60 pt-2"
          />

          {pendingOutput != null && (
            <div className="space-y-1.5 border-t border-ide-border/60 pt-2">
              <div className="flex items-center gap-1.5 text-[9px] font-medium uppercase tracking-[0.08em] sm:text-[10px]">
                <CircleHelp size={10} className="sm:h-[11px] sm:w-[11px]" />
                <span>{t('chat.hitl.pendingOutput')}</span>
              </div>
              <pre className="max-h-36 overflow-y-auto whitespace-pre-wrap break-all rounded-md border border-ide-border/60 p-2 text-[10px] leading-snug sm:max-h-40">
                {formatUnknownValue(pendingOutput)}
              </pre>
            </div>
          )}

          {(toolName || toolArgs) && (
            <div className="border-t border-ide-border/60 pt-2">
              <button
                type="button"
                onClick={() => setShowTechnicalDetails(!showTechnicalDetails)}
                aria-expanded={showTechnicalDetails}
                className="flex w-full min-w-0 items-center justify-between gap-2 px-0 py-0.5 text-left text-[10px] text-ide-muted transition-colors hover:text-ide-text"
              >
                <div className="flex min-w-0 items-center gap-1.5">
                  <Wrench size={10} className="shrink-0 text-ide-accent sm:h-[11px] sm:w-[11px]" />
                  <span className="font-medium uppercase tracking-[0.08em]">
                    {t('chat.hitl.technicalPayload')}
                  </span>
                  {toolName && (
                    <code className="max-w-[150px] truncate sm:max-w-[180px]">
                      {toolName}
                    </code>
                  )}
                </div>
                {toolArgs && (showTechnicalDetails ? <ChevronDown size={11} /> : <ChevronRight size={11} />)}
              </button>

              {showTechnicalDetails && toolArgs && (
                <pre className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-all rounded-md border border-ide-border/60 p-2 text-[10px] leading-snug sm:max-h-44">
                  {typeof toolArgs === 'object'
                    ? JSON.stringify(toolArgs, null, 2)
                    : toolArgs}
                </pre>
              )}
            </div>
          )}

          {interruptType === 'choice' && choices.length > 0 && (
            <div className="space-y-1.5 border-t border-ide-border/60 pt-2">
              <p className="text-[9px] font-medium uppercase tracking-[0.08em] sm:text-[10px]">
                {t('chat.hitl.chooseOne')}
              </p>
              <div className="flex flex-wrap gap-1">
                {choices.map((choice) => (
                  <button
                    key={choice}
                    type="button"
                    className="rounded-full border border-ide-border/70 px-2 py-1 text-[10px] font-medium transition-colors hover:bg-ide-hover sm:px-2.5"
                    onClick={() => handleChoice(choice)}
                    disabled={submitting}
                  >
                    {choice}
                  </button>
                ))}
              </div>
            </div>
          )}

          {interruptType === 'input' && (
            <div className="space-y-1 border-t border-ide-border/60 pt-2">
              <label className="text-[9px] font-medium uppercase tracking-[0.08em] sm:text-[10px]">
                {t('chat.hitl.input')}
              </label>
              <textarea
                value={inputValue}
                onChange={(event: ChangeEvent<HTMLTextAreaElement>) => setInputValue(event.target.value)}
                className="min-h-[72px] w-full rounded-md border border-ide-border/80 px-2.5 py-1.5 text-[11px] text-ide-text focus:border-ide-accent focus:outline-none focus:ring-1 sm:min-h-[84px]"
                placeholder={t('chat.hitl.responsePlaceholder')}
                disabled={submitting}
              />
            </div>
          )}

          <div className="border-t border-ide-border/70 pt-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                className="flex h-8 min-w-[calc(50%-0.375rem)] flex-1 items-center justify-center rounded-full border border-ide-border/70 px-3 text-[10px] font-medium transition-colors hover:bg-ide-hover hover:text-ide-text sm:h-9 sm:text-[11px]"
                onClick={handleReject}
                disabled={submitting}
              >
                {t('chat.hitl.reject')}
              </button>
              <button
                type="button"
                className="flex h-8 min-w-[calc(50%-0.375rem)] flex-1 items-center justify-center rounded-full border border-ide-accent/30 px-3 text-[10px] font-medium text-ide-text transition-colors disabled:opacity-50 sm:h-9 sm:text-[11px]"
                onClick={interruptType === 'choice' ? undefined : handleApprove}
                disabled={submitting || interruptType === 'choice' || (interruptType === 'input' && !inputValue.trim())}
              >
                {t('chat.hitl.approve')}
              </button>
              <button
                type="button"
                className="h-8 rounded-full px-3 text-[10px] text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text sm:ml-auto sm:h-9"
                onClick={onClose}
                disabled={submitting}
              >
                {t('chat.hitl.later')}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>,
    document.body
  )
}

export default HITLPromptModal
