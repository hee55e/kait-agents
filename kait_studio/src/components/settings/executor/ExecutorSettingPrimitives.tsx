import { useEffect, useId, useRef, useState, type ChangeEvent, type KeyboardEvent, type ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../../locales'

interface ExecutorSectionCardProps {
  icon: LucideIcon
  eyebrow: ReactNode
  title: ReactNode
  description?: ReactNode
  aside?: ReactNode
  children: ReactNode
  className?: string
}

export function ExecutorSectionCard({
  icon: Icon,
  eyebrow,
  title,
  description,
  aside,
  children,
  className,
}: ExecutorSectionCardProps) {
  return (
    <section className={clsx('settings-surface overflow-hidden rounded-2xl p-4 sm:p-5 space-y-4', className)}>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex min-w-0 items-center gap-2">
          <div className="flex shrink-0 items-center justify-center text-ide-muted">
            <Icon size={16} />
          </div>
          <div className="min-w-0">
            <p className="text-xs text-ide-muted">{eyebrow}</p>
            <h3 className="text-sm font-medium text-ide-text">{title}</h3>
            {description ? (
              <p className="mt-1 max-w-[62ch] text-xs leading-5 text-ide-muted">{description}</p>
            ) : null}
          </div>
        </div>
        {aside ? <div className="shrink-0">{aside}</div> : null}
      </div>
      <div>{children}</div>
    </section>
  )
}

interface ExecutorMetricProps {
  label: ReactNode
  value: ReactNode
  helper?: ReactNode
}

export function ExecutorMetric({ label, value, helper }: ExecutorMetricProps) {
  return (
    <div className="px-1 py-2">
      <div className="text-xs text-ide-muted">{label}</div>
      <div className="mt-0.5 truncate text-sm text-ide-text">{value}</div>
      {helper ? <div className="mt-0.5 truncate text-xs text-ide-muted">{helper}</div> : null}
    </div>
  )
}

interface ExecutorNumberFieldProps {
  label: ReactNode
  value: number | undefined | null
  onCommit: (value: number | null) => void
  emptyCommitValue?: number | null
  help?: ReactNode
  min?: number
  max?: number
  placeholder?: string
  className?: string
}

export function ExecutorNumberField({
  label,
  value,
  onCommit,
  emptyCommitValue,
  help,
  min,
  max,
  placeholder,
  className,
}: ExecutorNumberFieldProps) {
  const { t } = useTranslation()
  const inputId = useId()
  const errorId = `${inputId}-error`
  const focusedRef = useRef(false)
  const dirtyRef = useRef(false)
  const skipNextBlurRef = useRef(false)
  const latestValueRef = useRef(value)
  const editBaseDraftRef = useRef(formatNumberDraft(value))
  const [draft, setDraft] = useState(() => formatNumberDraft(value))
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    latestValueRef.current = value
    const nextDraft = formatNumberDraft(value)
    if (!focusedRef.current || !dirtyRef.current) {
      setDraft(nextDraft)
      setError(null)
      dirtyRef.current = false
      editBaseDraftRef.current = nextDraft
    }
  }, [value])

  const finishCommit = (nextDraft: string) => {
    setDraft(nextDraft)
    setError(null)
    dirtyRef.current = false
    editBaseDraftRef.current = nextDraft
  }

  const commitDraft = () => {
    const latestDraft = formatNumberDraft(latestValueRef.current)
    if (!dirtyRef.current) {
      finishCommit(latestDraft)
      return
    }

    if (latestDraft !== editBaseDraftRef.current) {
      finishCommit(latestDraft)
      return
    }

    const raw = draft.trim()
    if (!raw) {
      onCommit(null)
      finishCommit(formatNumberDraft(emptyCommitValue))
      return
    }

    if (!/^-?\d+$/.test(raw)) {
      setError('integer')
      return
    }

    const parsed = Number(raw)
    if (!Number.isSafeInteger(parsed)) {
      setError('integer')
      return
    }
    if (min !== undefined && parsed < min) {
      setError('minimum')
      return
    }
    if (max !== undefined && parsed > max) {
      setError('maximum')
      return
    }

    const parsedDraft = String(parsed)
    if (parsedDraft !== latestDraft) onCommit(parsed)
    finishCommit(parsedDraft)
  }

  const restoreCommittedValue = () => {
    finishCommit(formatNumberDraft(latestValueRef.current))
  }

  const validationMessage = error === 'integer'
    ? t('userSettings.executor.validation.integer')
    : error === 'minimum'
      ? t('userSettings.executor.validation.minimum', { min: min ?? '' })
      : error === 'maximum'
        ? t('userSettings.executor.validation.maximum', { max: max ?? '' })
        : null

  return (
    <div className={clsx('field min-w-0', className)}>
      <label htmlFor={inputId} className="field-label">{label}</label>
      <input
        id={inputId}
        type="number"
        inputMode="numeric"
        step={1}
        value={draft}
        min={min}
        max={max}
        placeholder={placeholder}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : undefined}
        onFocus={() => {
          focusedRef.current = true
          dirtyRef.current = false
          editBaseDraftRef.current = formatNumberDraft(latestValueRef.current)
        }}
        onChange={(event: ChangeEvent<HTMLInputElement>) => {
          const nextDraft = event.target.value
          setDraft(nextDraft)
          dirtyRef.current = nextDraft !== editBaseDraftRef.current
          if (error) setError(null)
        }}
        onBlur={() => {
          focusedRef.current = false
          if (skipNextBlurRef.current) {
            skipNextBlurRef.current = false
            return
          }
          commitDraft()
        }}
        onKeyDown={(event: KeyboardEvent<HTMLInputElement>) => {
          if (event.key === 'Enter') {
            event.preventDefault()
            skipNextBlurRef.current = true
            commitDraft()
            event.currentTarget.blur()
          } else if (event.key === 'Escape') {
            event.preventDefault()
            skipNextBlurRef.current = true
            restoreCommittedValue()
            event.currentTarget.blur()
          }
        }}
        className={clsx('input min-h-[42px]', error && 'border-ide-error focus:border-ide-error')}
      />
      {validationMessage ? (
        <p id={errorId} role="alert" className="mt-1.5 text-xs leading-5 text-ide-error">
          {validationMessage}
        </p>
      ) : help ? (
        <p className="mt-1.5 text-xs leading-5 text-ide-muted">{help}</p>
      ) : null}
    </div>
  )
}

function formatNumberDraft(value: number | undefined | null): string {
  return value === undefined || value === null ? '' : String(value)
}

interface ExecutorInlineBadgeProps {
  children: ReactNode
  tone?: 'accent' | 'neutral' | 'danger'
}

export function ExecutorInlineBadge({ children, tone = 'neutral' }: ExecutorInlineBadgeProps) {
  // Plain status text, not a pill. The reference has no rounded status chip;
  // the connectors tab made the same call. 'accent' means "on", which is a
  // state, not a highlight — so it reads as ordinary text. 'danger' keeps its
  // colour because that is a real warning, not decoration.
  return (
    <span
      className={clsx(
        'text-xs font-medium',
        tone === 'accent' && 'text-ide-text',
        tone === 'danger' && 'text-ide-error',
        tone === 'neutral' && 'text-ide-muted'
      )}
    >
      {children}
    </span>
  )
}
