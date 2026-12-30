/**
 * ASK question surface — the 'question' variant of a hitl_request card.
 *
 * This is NOT the approval gate. The approval gate asks "may I run this?" and a
 * rejection ends the turn. A question asks "which of these?" and dismissing it
 * only means nothing was decided; the turn continues either way.
 *
 * Selection is staged and submitted with one confirm, because a call can carry
 * up to four questions. The legacy `choices` chip row fires immediately on
 * click, which cannot express "answer all of these, then continue".
 *
 * Styling note: Tailwind opacity modifiers on ide-* colors are dead in this
 * repo — ide-* map to bare `var(--…)`, so `bg-ide-accent/10` emits nothing.
 * Tints here use color-mix on the underlying custom property instead.
 */
import { memo, useMemo, useState } from 'react'
import { Check, ChevronLeft, ChevronRight, Loader2, PenLine } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../../locales'
import type { AskAnswer, AskQuestion } from '../../contracts/sse'

const OTHER_KEY = '__other__'

export interface AskQuestionFormProps {
  questions: AskQuestion[]
  submitting: boolean
  actionable: boolean
  onSubmit: (answers: AskAnswer[]) => void | Promise<void>
  onDismiss: () => void | Promise<void>
}

interface QuestionSelection {
  selected: string[]
  other: string
  otherActive: boolean
}

function emptySelection(): QuestionSelection {
  return { selected: [], other: '', otherActive: false }
}

function isAnswered(selection: QuestionSelection): boolean {
  if (selection.otherActive) return selection.other.trim().length > 0
  return selection.selected.length > 0
}

function AskQuestionForm({
  questions,
  submitting,
  actionable,
  onSubmit,
  onDismiss,
}: AskQuestionFormProps) {
  const { t } = useTranslation()
  const [selections, setSelections] = useState<Record<string, QuestionSelection>>({})
  const [currentIndex, setCurrentIndex] = useState(0)

  const safeIndex = Math.min(currentIndex, Math.max(questions.length - 1, 0))
  const currentQuestion = questions[safeIndex]
  const isPaginated = questions.length > 1
  const isFirst = safeIndex === 0
  const isLast = safeIndex === questions.length - 1

  const selectionFor = (header: string): QuestionSelection =>
    selections[header] || emptySelection()

  const update = (header: string, next: Partial<QuestionSelection>) => {
    setSelections((prev) => ({
      ...prev,
      [header]: { ...(prev[header] || emptySelection()), ...next },
    }))
  }

  const toggleOption = (question: AskQuestion, label: string) => {
    if (submitting || !actionable) return
    const current = selectionFor(question.header)
    if (question.multi_select) {
      const has = current.selected.includes(label)
      update(question.header, {
        selected: has
          ? current.selected.filter((item) => item !== label)
          : [...current.selected, label],
        otherActive: false,
      })
      return
    }
    // 단일 선택은 교체다. 같은 걸 다시 누르면 해제해서 "아무것도 안 고른" 상태로
    // 되돌아갈 수 있어야 한다 — 실수로 누른 뒤 빠져나갈 길이 없으면 안 된다.
    update(question.header, {
      selected: current.selected[0] === label ? [] : [label],
      otherActive: false,
    })
  }

  const activateOther = (question: AskQuestion) => {
    if (submitting || !actionable) return
    const current = selectionFor(question.header)
    update(question.header, {
      selected: [],
      otherActive: !current.otherActive,
    })
  }

  const complete = useMemo(
    () => questions.every((question) => isAnswered(selectionFor(question.header))),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [questions, selections]
  )

  const handleSubmit = () => {
    if (submitting || !actionable || !complete) return
    const answers: AskAnswer[] = questions.map((question) => {
      const selection = selectionFor(question.header)
      const answer: AskAnswer = { header: question.header, selected: selection.selected }
      if (selection.otherActive && selection.other.trim()) {
        answer.other = selection.other.trim()
      }
      return answer
    })
    void onSubmit(answers)
  }

  const handleNext = () => {
    if (!currentQuestion || !isAnswered(selectionFor(currentQuestion.header)) || isLast) return
    setCurrentIndex((index) => Math.min(index + 1, questions.length - 1))
  }

  if (!currentQuestion) return null

  const selection = selectionFor(currentQuestion.header)
  const currentAnswered = isAnswered(selection)
  const primaryDisabled = submitting || !actionable || !currentAnswered || (isLast && !complete)

  return (
    <div className="flex min-h-0 flex-1 flex-col border-t border-ide-border pt-2">
      {isPaginated && (
        <div className="mb-2 space-y-1.5" aria-label={t('chat.hitl.question.progress', { current: safeIndex + 1, total: questions.length })}>
          <div className="flex items-center justify-between gap-3 text-[10px] font-medium text-ide-muted">
            <span>{t('chat.hitl.question.progress', { current: safeIndex + 1, total: questions.length })}</span>
            <span>{currentQuestion.header}</span>
          </div>
          <div className="flex gap-1" aria-hidden="true">
            {questions.map((question, index) => {
              const answered = isAnswered(selectionFor(question.header))
              return (
                <span
                  key={`${question.header}-${index}`}
                  className={clsx(
                    'h-1 flex-1 rounded-full transition-colors',
                    index === safeIndex
                      ? 'bg-ide-accent'
                      : answered
                        ? 'bg-[color-mix(in_oklab,var(--accent-primary)_45%,transparent)]'
                        : 'bg-ide-border'
                  )}
                />
              )
            })}
          </div>
        </div>
      )}

      <div key={currentQuestion.header} className="min-h-0 flex-1 space-y-2 overflow-y-auto overscroll-contain pr-0.5">
        <div className="flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5">
          {!isPaginated && (
            <span className="inline-flex shrink-0 items-center rounded-full border border-ide-border bg-ide-elevated px-1.5 py-px text-[9px] font-semibold uppercase tracking-[0.06em] text-ide-muted">
              {currentQuestion.header}
            </span>
          )}
          {currentQuestion.multi_select && (
            <span className="text-[9px] uppercase tracking-[0.06em] text-ide-muted">
              {t('chat.hitl.question.multiple')}
            </span>
          )}
        </div>
        <p className="break-words text-[12px] font-semibold leading-snug text-ide-text sm:text-[13px]">
          {currentQuestion.question}
        </p>

        <div className="grid gap-1.5 pb-1">
          {currentQuestion.options.map((option) => {
            const picked = selection.selected.includes(option.label)
            return (
              <button
                key={option.label}
                type="button"
                role={currentQuestion.multi_select ? 'checkbox' : 'radio'}
                aria-checked={picked}
                onClick={() => toggleOption(currentQuestion, option.label)}
                disabled={submitting || !actionable}
                className={clsx(
                  'flex min-h-11 w-full items-start gap-2.5 rounded-lg border px-3 py-2.5 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60',
                  picked
                    ? 'border-ide-accent bg-[color-mix(in_oklab,var(--accent-primary)_12%,transparent)]'
                    : 'border-ide-border bg-ide-bg hover:bg-ide-hover'
                )}
              >
                <span
                  className={clsx(
                    'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center border',
                    currentQuestion.multi_select ? 'rounded-[4px]' : 'rounded-full',
                    picked
                      ? 'border-ide-accent bg-[color-mix(in_oklab,var(--accent-primary)_75%,transparent)] text-white'
                      : 'border-ide-border'
                  )}
                >
                  {picked && <Check size={10} strokeWidth={3} />}
                </span>
                <span className="min-w-0">
                  <span className="block break-words text-[12px] font-semibold leading-snug text-ide-text">
                    {option.label}
                  </span>
                  <span className="mt-0.5 block break-words text-[10px] leading-relaxed text-ide-muted sm:text-[11px]">
                    {option.description}
                  </span>
                </span>
              </button>
            )
          })}

          <button
            key={OTHER_KEY}
            type="button"
            aria-expanded={selection.otherActive}
            onClick={() => activateOther(currentQuestion)}
            disabled={submitting || !actionable}
            className={clsx(
              'flex min-h-10 w-full items-center gap-2 rounded-lg border px-3 py-2 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60',
              selection.otherActive
                ? 'border-ide-accent bg-[color-mix(in_oklab,var(--accent-primary)_12%,transparent)]'
                : 'border-ide-border bg-ide-bg hover:bg-ide-hover'
            )}
          >
            <PenLine size={13} className="shrink-0 text-ide-muted" />
            <span className="text-[11px] font-medium leading-snug text-ide-text">
              {t('chat.hitl.question.other')}
            </span>
          </button>

          {selection.otherActive && (
            <input
              type="text"
              autoFocus
              value={selection.other}
              onChange={(event) => update(currentQuestion.header, { other: event.target.value })}
              placeholder={t('chat.hitl.question.otherPlaceholder')}
              disabled={submitting || !actionable}
              className="min-h-10 w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-[12px] text-ide-text placeholder:text-ide-muted focus:border-ide-accent focus:outline-none"
            />
          )}
        </div>
      </div>

      <div className="mt-2 flex shrink-0 items-center gap-1.5 border-t border-ide-border pt-2">
        {isPaginated && (
          <button
            type="button"
            onClick={() => setCurrentIndex((index) => Math.max(index - 1, 0))}

            aria-label={t('chat.hitl.question.previous')}
            disabled={submitting || !actionable || isFirst}
            className="flex h-11 min-w-11 items-center justify-center gap-1 rounded-full border border-ide-border bg-ide-bg px-2.5 text-[10px] font-medium text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-not-allowed disabled:opacity-35 sm:h-10 sm:px-3 sm:text-[11px]"
          >
            <ChevronLeft size={13} />
            <span>{t('chat.hitl.question.previous')}</span>
          </button>
        )}
        <button
          type="button"
          onClick={() => void onDismiss()}
          disabled={submitting || !actionable}
          className="flex h-11 items-center justify-center rounded-full px-2.5 text-[10px] font-medium text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:opacity-50 sm:h-10 sm:px-3 sm:text-[11px]"
        >
          {t('chat.hitl.question.skip')}
        </button>
        <button
          type="button"
          onClick={isLast ? handleSubmit : handleNext}
          disabled={primaryDisabled}
          className="flex h-11 min-w-0 flex-1 items-center justify-center gap-1 rounded-full border border-ide-accent bg-[color-mix(in_oklab,var(--accent-primary)_14%,transparent)] px-3 text-[10px] font-medium text-ide-text transition-colors hover:bg-[color-mix(in_oklab,var(--accent-primary)_22%,transparent)] disabled:cursor-not-allowed disabled:opacity-50 sm:h-10 sm:text-[11px]"
        >
          {isLast ? <Check size={11} className="text-ide-accent" /> : null}
          <span className="truncate">
            {isLast
              ? complete
                ? t('chat.hitl.question.submit')
                : t('chat.hitl.question.incomplete')
              : t('chat.hitl.question.next')}
          </span>
          {!isLast ? <ChevronRight size={13} /> : null}
        </button>
        {submitting && (
          <div className="flex items-center gap-1 text-[10px] text-ide-muted">
            <Loader2 size={10} className="animate-spin" />
            <span className="sr-only">{t('chat.hitl.question.sending')}</span>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(AskQuestionForm)
