import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { AlertCircle, Check, Loader2, Lock, LockOpen, RefreshCw, X } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation } from '../../locales'
import { promptPinsResource } from '../../resources/promptPins'
import {
  PROMPT_PIN_POLICY_LABEL_KEYS,
  PROMPT_PIN_SOURCE_LABEL_KEYS,
  PROMPT_PIN_SOURCE_STATE_LABEL_KEYS,
  type PromptPinProcessorStatus,
  type PromptPinSourceState,
} from './promptPinsModel'
import { usePromptPinsController } from './usePromptPinsController'

export interface PromptPinsTriggerProps {
  sessionId?: string | null
  busy?: boolean
  /**
   * `full` renders the labelled header affordance; `panel` renders the compact
   * icon chip used by the mini surface. Both open the same dialog.
   */
  variant: 'full' | 'panel'
  className?: string
}

const SLOT_STATE_TONE: Partial<Record<PromptPinSourceState, string>> = {
  pinned: 'text-[var(--status-success-text)]',
  changed: 'text-[var(--status-warning-text)]',
  unavailable: 'text-[var(--status-danger-text)]',
  suspended: 'text-[var(--status-danger-text)]',
}

function slotStateTone(state: PromptPinSourceState): string {
  return SLOT_STATE_TONE[state] || 'text-[var(--on-surface-control-muted)]'
}

function formatCapturedAt(value: string | null, locale: string): string | null {
  if (!value) return null
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return null
  try {
    return parsed.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' })
  } catch {
    return null
  }
}

function ProcessorRow({
  processor,
  locale,
}: {
  processor: PromptPinProcessorStatus
  locale: string
}) {
  const { t } = useTranslation()
  return (
    <div className="mt-2 rounded-lg bg-[var(--surface-control-inset)] px-2 py-1.5">
      <div className="flex min-w-0 items-center gap-1">
        <span className="truncate font-mono text-[11px] text-[var(--on-surface-control-muted)]">
          {processor.awaitingFirstCapture
            ? t('chat.promptPins.nextRun')
            : processor.processorId || t('chat.promptPins.processorUnknown')}
        </span>
      </div>
      <ul className="mt-1 space-y-0.5">
        {processor.sources.map((source) => {
          const capturedAt = formatCapturedAt(source.capturedAt, locale)
          const stateKey = PROMPT_PIN_SOURCE_STATE_LABEL_KEYS[source.state]
          return (
            <li key={source.source} className="flex min-w-0 items-baseline gap-1.5 text-xs">
              <span className="min-w-0 flex-1 truncate text-[var(--on-surface-control)]">
                {t(PROMPT_PIN_SOURCE_LABEL_KEYS[source.source])}
              </span>
              {source.lane === 'late' ? (
                <span className="shrink-0 rounded px-1 text-[11px] text-[var(--on-surface-control-muted)]">
                  {t('chat.promptPins.laneLate')}
                </span>
              ) : null}
              {source.empty ? (
                <span className="shrink-0 text-[11px] text-[var(--on-surface-control-muted)]">
                  {t('chat.promptPins.empty')}
                </span>
              ) : null}
              <span className={clsx('shrink-0 font-medium', slotStateTone(source.state))}>
                {stateKey ? t(stateKey) : t('chat.promptPins.states.unknown')}
              </span>
              {capturedAt ? (
                <span className="shrink-0 text-[11px] text-[var(--on-surface-control-muted)]">{capturedAt}</span>
              ) : null}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function PromptPinsTrigger({ sessionId: rawSessionId, busy = false, variant, className }: PromptPinsTriggerProps) {
  const { t, locale } = useTranslation()
  const sessionId = typeof rawSessionId === 'string' ? rawSessionId.trim() : ''
  const disabled = sessionId.length === 0
  const dialogId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const [position, setPosition] = useState({ top: 0, left: 0, ready: false })
  const controller = usePromptPinsController({ sessionId, resource: promptPinsResource, eager: true })
  const { opened, open, close, reload, dirty, saving, loading } = controller
  const previousRun = useRef({ busy, sessionId })
  const active = Boolean(controller.document?.filters.length)
  useEffect(() => {
    const ended = previousRun.current.sessionId === sessionId && previousRun.current.busy && !busy
    previousRun.current = { busy, sessionId }
    if (ended && active && !dirty && !saving && !loading) void reload()
  }, [busy, sessionId, active, dirty, saving, loading, reload])

  const pinnedCount = controller.summary.pinnedCount
  const hasAttention = controller.summary.changedCount > 0 || controller.summary.problemCount > 0
  // The default policy pins the system lane without any Owner action, so the
  // trigger must not read as "5 filters pinned by you".
  const isDefaultPolicy = controller.isDefaultPolicy
  const triggerLabel = disabled
    ? t('chat.promptPins.unavailable')
    : isDefaultPolicy
      ? t('chat.promptPins.openDefault')
      : pinnedCount > 0
        ? t('chat.promptPins.openPinned', { count: pinnedCount })
        : t('chat.promptPins.openUnpinned')

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current
    const dialog = dialogRef.current
    if (!trigger || !dialog) return
    const triggerRect = trigger.getBoundingClientRect()
    const dialogRect = dialog.getBoundingClientRect()
    const margin = 8
    const viewportWidth = window.innerWidth
    const viewportHeight = window.innerHeight
    const left = Math.min(
      Math.max(margin, triggerRect.left),
      Math.max(margin, viewportWidth - dialogRect.width - margin),
    )
    const below = triggerRect.bottom + 6
    const above = triggerRect.top - dialogRect.height - 6
    const top = below + dialogRect.height <= viewportHeight - margin || above < margin ? below : above
    const clamped = Math.max(margin, Math.min(top, viewportHeight - dialogRect.height - margin))
    setPosition((prev) => prev.ready && prev.left === left && prev.top === clamped
      ? prev : { top: clamped, left, ready: true })
  }, [])

  const closeDialog = useCallback((restoreFocus = true) => {
    close()
    if (restoreFocus) triggerRef.current?.focus()
  }, [close])

  useLayoutEffect(() => {
    if (!opened) return
    updatePosition()
    const onViewportChange = () => updatePosition()
    window.addEventListener('resize', onViewportChange)
    window.addEventListener('scroll', onViewportChange, true)
    return () => {
      window.removeEventListener('resize', onViewportChange)
      window.removeEventListener('scroll', onViewportChange, true)
    }
  }, [loading, opened, controller.document, controller.pendingRelease, controller.error, updatePosition])

  useEffect(() => {
    if (!opened) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (dialogRef.current?.contains(target) || triggerRef.current?.contains(target)) return
      closeDialog(false)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        closeDialog()
        return
      }
      if (event.key !== 'Tab' || !dialogRef.current) return
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>('button:not(:disabled), [href], input:not(:disabled), [tabindex]:not([tabindex="-1"])'),
      )
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    window.requestAnimationFrame(() => dialogRef.current?.querySelector<HTMLElement>('button:not(:disabled)')?.focus())
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [closeDialog, opened])

  const document_ = controller.document
  const selected = controller.draft.filters
  const corpusSelected = selected.includes('corpus_filter')
  const canSubmit = Boolean(document_) && !saving && !loading && !controller.pendingRelease && controller.error !== 'load'
  const canSave = canSubmit && selected.length > 0 && (controller.dirty || pinnedCount > 0)

  const statusText = (() => {
    if (disabled) return t('chat.promptPins.noSession')
    if (controller.error === 'noSession') return t('chat.promptPins.noSession')
    if (controller.loading) return t('chat.promptPins.status.loading')
    if (controller.saving) return t('chat.promptPins.status.saving')
    if (controller.error === 'conflict') return t(document_ ? 'chat.promptPins.status.conflict' : 'chat.promptPins.status.loadFailed')
    if (controller.error === 'load') return t('chat.promptPins.status.loadFailed')
    if (controller.error === 'save') return t('chat.promptPins.status.saveFailed')
    if (controller.pendingRelease) {
      return t('chat.promptPins.status.releaseConfirm', {
        sources: controller.pendingRelease.map((source) => t(PROMPT_PIN_SOURCE_LABEL_KEYS[source])).join(', '),
      })
    }
    if (controller.dirty) return t('chat.promptPins.status.unsaved')
    if (hasAttention) return t('chat.promptPins.status.attention')
    if (isDefaultPolicy) return t('chat.promptPins.status.defaultPolicy')
    if (controller.awaitingFirstCapture) return t('chat.promptPins.status.awaitingCapture')
    if (pinnedCount > 0) return t('chat.promptPins.status.active', { count: pinnedCount })
    return t('chat.promptPins.status.inactive')
  })()

  const statusIcon: ReactNode = controller.loading || controller.saving
    ? <Loader2 size={10} className="shrink-0 animate-spin" />
    : controller.error
      ? <AlertCircle size={10} className="shrink-0 text-[var(--status-danger-text)]" />
      : pinnedCount > 0
        ? <Lock size={10} className="shrink-0" />
        : <LockOpen size={10} className="shrink-0" />

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={clsx(
          variant === 'full'
            ? 'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-2 text-[11px] transition-colors'
            : 'btn-icon-sm shrink-0',
          pinnedCount > 0
            ? 'text-[var(--accent-palette-tag-fg)]'
            : 'text-ide-muted',
          hasAttention && 'ring-1 ring-inset ring-[color:var(--status-warning-border)]',
          disabled ? 'cursor-default opacity-60' : 'cursor-pointer',
          className,
        )}
        aria-label={triggerLabel}
        aria-haspopup="dialog"
        aria-expanded={opened}
        aria-controls={opened ? dialogId : undefined}
        disabled={disabled}
        onClick={(event) => {
          event.stopPropagation()
          if (disabled) return
          if (opened) closeDialog(false)
          else open()
        }}
      >
        {pinnedCount > 0 ? <Lock size={variant === 'full' ? 12 : 16} /> : <LockOpen size={variant === 'full' ? 12 : 16} />}
        {variant === 'full' ? (
          <span className="truncate">
            {isDefaultPolicy
              ? t('chat.promptPins.badgeDefault')
              : pinnedCount > 0
                ? t('chat.promptPins.badgePinned', { count: pinnedCount })
                : t('chat.promptPins.badgeUnpinned')}
          </span>
        ) : null}
        {hasAttention ? (
          <span
            className="h-1.5 w-1.5 shrink-0 rounded-full bg-[color:var(--status-warning-text)]"
            aria-hidden="true"
          />
        ) : null}
      </button>

      {opened && typeof document !== 'undefined' ? createPortal(
        <div
          ref={dialogRef}
          id={dialogId}
          role="dialog"
          aria-modal="false"
          aria-label={t('chat.promptPins.dialogTitle')}
          className="fixed z-[1200] max-h-[calc(100dvh-1rem)] w-[min(23rem,calc(100vw-1rem))] overflow-y-auto overscroll-contain rounded-xl bg-[var(--surface-control)] p-2.5 text-[var(--on-surface-control)] shadow-[0_16px_42px_rgba(0,0,0,0.28)] ring-1 ring-inset ring-[var(--edge-control-inset)]"
          style={{ top: position.top, left: position.left, visibility: position.ready ? 'visible' : 'hidden' }}
          onClick={(event) => event.stopPropagation()}
        >
          <div className="flex min-w-0 items-start gap-2">
            <span className="mt-0.5 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)]">
              <Lock size={13} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[11px] font-semibold">{t('chat.promptPins.dialogTitle')}</div>
              <div className="mt-0.5 break-words text-xs text-[var(--on-surface-control-muted)]">
                {t('chat.promptPins.dialogSubtitle')}
              </div>
              {controller.policy ? (
                <div className="mt-1 inline-flex max-w-full items-center gap-1 rounded px-1 py-0.5 text-[11px] text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--edge-control-inset)]">
                  <span className="shrink-0">{t('chat.promptPins.policyLabel')}</span>
                  <span className="min-w-0 truncate font-medium text-[var(--on-surface-control)]">
                    {t(PROMPT_PIN_POLICY_LABEL_KEYS[controller.policy])}
                  </span>
                </div>
              ) : null}
            </div>
            <button
              type="button"
              onClick={() => closeDialog()}
              className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[var(--on-surface-control-muted)] hover:bg-[var(--surface-control-hover)] hover:text-[var(--on-surface-control)]"
              aria-label={t('chat.promptPins.close')}
            >
              <X size={12} />
            </button>
          </div>

          <div className="mt-2" role="group" aria-label={t('chat.promptPins.sourcesLabel')}>
            {controller.supported.map((source) => {
              const checked = selected.includes(source)
              return (
                <button
                  key={source}
                  type="button"
                  disabled={controller.loading || controller.saving || !document_}
                  aria-pressed={checked}
                  onClick={() => controller.toggleSource(source)}
                  className={clsx(
                    'mt-1 flex w-full min-w-0 items-center gap-1.5 rounded-lg px-2 py-1.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]',
                    checked
                      ? 'bg-[var(--accent-palette-tag-bg)] text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--accent-palette-tag-border)]'
                      : 'bg-[var(--surface-control-inset)] text-[var(--on-surface-control)] hover:bg-[var(--surface-control-hover)]',
                    (controller.loading || controller.saving || !document_) && 'opacity-60',
                  )}
                >
                  <span className="inline-flex h-3.5 w-3.5 shrink-0 items-center justify-center">
                    {checked ? <Check size={11} /> : null}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-xs font-medium">
                    {t(PROMPT_PIN_SOURCE_LABEL_KEYS[source])}
                  </span>
                </button>
              )
            })}
          </div>

          <label
            className={clsx(
              'mt-2 flex min-w-0 items-start gap-1.5 rounded-lg px-2 py-1.5 text-xs',
              corpusSelected
                ? 'bg-[var(--surface-control-inset)] text-[var(--on-surface-control)]'
                : 'cursor-not-allowed bg-[var(--surface-control-inset)] text-[var(--on-surface-control-muted)] opacity-60',
            )}
          >
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              checked={corpusSelected && controller.draft.corpusSystem}
              disabled={!corpusSelected || controller.loading || controller.saving || !document_}
              onChange={(event) => controller.setCorpusSystem(event.target.checked)}
            />
            <span className="min-w-0 flex-1">
              <span className="block font-medium">{t('chat.promptPins.corpusSystem.label')}</span>
              <span className="mt-0.5 block leading-3.5 text-[var(--on-surface-control-muted)]">
                {corpusSelected ? t('chat.promptPins.corpusSystem.help') : t('chat.promptPins.corpusSystem.disabled')}
              </span>
            </span>
          </label>

          {controller.processors.length > 0 ? (
            <div className="mt-2">
              <div className="text-[11px] font-medium uppercase tracking-[0.12em] text-[var(--on-surface-control-muted)]">
                {t('chat.promptPins.processorsLabel')}
              </div>
              {controller.processors.map((processor, index) => (
                <ProcessorRow
                  key={processor.processorId || `pending-${index}`}
                  processor={processor}
                  locale={locale}
                />
              ))}
            </div>
          ) : null}

          <div className="mt-2 flex min-w-0 items-start gap-1.5 text-[11px] text-[var(--on-surface-control-muted)]">
            {statusIcon}
            <span className="min-w-0 flex-1 break-words" role="status">{statusText}</span>
            {!controller.dirty || controller.error ? (
              <button
                type="button"
                disabled={controller.loading || controller.saving}
                onClick={() => void controller.reload()}
                className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 font-medium text-[var(--on-surface-control)] hover:bg-[var(--surface-control-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
              >
                <RefreshCw size={9} />
                {t('chat.promptPins.reload')}
              </button>
            ) : null}
          </div>

          {controller.pendingRelease ? (
            <div className="mt-2 rounded-lg border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-2 py-1.5 text-xs text-[color:var(--status-warning-text)]">
              <div className="font-medium">{t('chat.promptPins.release.title')}</div>
              <div className="mt-0.5 leading-3.5 text-[color:var(--status-warning-text-muted)]">
                {t('chat.promptPins.release.body', {
                  sources: controller.pendingRelease.map((source) => t(PROMPT_PIN_SOURCE_LABEL_KEYS[source])).join(', '),
                })}
              </div>
              <div className="mt-1.5 flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={controller.confirmRelease}
                  className="rounded-md bg-[color:var(--status-warning-surface-hover)] px-2 py-0.5 font-medium text-[color:var(--status-warning-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
                >
                  {t('chat.promptPins.release.confirm')}
                </button>
                <button
                  type="button"
                  onClick={controller.cancelRelease}
                  className="rounded-md px-2 py-0.5 font-medium text-[color:var(--status-warning-text)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]"
                >
                  {t('chat.promptPins.release.cancel')}
                </button>
              </div>
            </div>
          ) : null}

          <div className="mt-2 flex items-center gap-1.5">
            <button
              type="button"
              disabled={!canSave}
              onClick={() => void controller.save()}
              className={clsx(
                'flex-1 rounded-lg px-2 py-1 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)]',
                canSave
                  ? 'bg-[var(--accent-palette-tag-bg)] text-[var(--on-surface-control)] hover:bg-[var(--surface-control-hover)]'
                  : 'bg-[var(--surface-control-inset)] text-[var(--on-surface-control-muted)] opacity-60',
              )}
            >
              {controller.saving
                ? t('chat.promptPins.saving')
                : pinnedCount === 0
                  ? t('chat.promptPins.pin')
                  : isDefaultPolicy
                    ? t('chat.promptPins.pinExplicit')
                    : t('chat.promptPins.repin')}
            </button>
            {pinnedCount > 0 && (
              <button type="button" disabled={!canSubmit} onClick={controller.requestRelease}
                className="shrink-0 rounded-lg px-2 py-1 text-xs font-medium text-[var(--status-warning-text)] hover:bg-[var(--surface-control-hover)] disabled:opacity-50">
                {t('chat.promptPins.unpin')}
              </button>
            )}
            <button
              type="button"
              disabled={!controller.dirty || controller.saving || controller.loading}
              onClick={controller.resetDraft}
              className="rounded-lg px-2 py-1 text-xs font-medium text-[var(--on-surface-control-muted)] hover:bg-[var(--surface-control-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--edge-focus)] disabled:opacity-50"
            >
              {t('chat.promptPins.reset')}
            </button>
          </div>

          <p className="mt-1.5 text-[11px] leading-3.5 text-[var(--on-surface-control-muted)]">
            {t('chat.promptPins.footnote')}
          </p>
          {isDefaultPolicy && corpusSelected && !controller.draft.corpusSystem ? (
            <p className="mt-1 text-[11px] leading-3.5 text-[var(--on-surface-control-muted)]">
              {t('chat.promptPins.defaultPolicyHint')}
            </p>
          ) : null}
        </div>,
        document.body,
      ) : null}
    </>
  )
}

export default PromptPinsTrigger
