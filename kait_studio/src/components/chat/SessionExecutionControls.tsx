import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { Brain, Check, ChevronDown, Cpu, Search, ShieldCheck } from 'lucide-react'

import {
  buildAuxiliaryModelRows,
  filterAuxiliaryModelRows,
  type AuxiliaryModelRow,
} from '../../api/auxiliaryIntelligence.contract'
import type {
  SessionExecutionEffortOption,
  SessionExecutionModelOption,
  SessionExecutionOptionsResponse,
  SessionExecutionOverrideDocument,
} from '../../api/sessionExecutionOverride.contract'
import { readSessionExecutionOverrideConflict } from '../../api/sessionExecutionOverrideApi'
import { sessionExecutionOverrideResource } from '../../resources/sessionExecutionOverride'
import { useTranslation } from '../../locales'

const POPUP_MIN_WIDTH = 260
const POPUP_MAX_HEIGHT = 360
const POPUP_GAP = 6
const POPUP_VIEWPORT_MARGIN = 8

interface Anchor {
  top: number
  left: number
  width: number
  maxHeight: number
}

function computeAnchor(trigger: HTMLElement | null): Anchor | null {
  if (!trigger) return null
  const rect = trigger.getBoundingClientRect()
  const viewport = window.visualViewport
  const viewportWidth = viewport?.width ?? window.innerWidth
  const viewportTop = viewport?.offsetTop ?? 0
  const viewportHeight = viewport?.height ?? window.innerHeight
  const width = Math.min(Math.max(rect.width, POPUP_MIN_WIDTH), viewportWidth - POPUP_VIEWPORT_MARGIN * 2)
  const left = Math.min(
    Math.max(rect.left, POPUP_VIEWPORT_MARGIN),
    viewportWidth - width - POPUP_VIEWPORT_MARGIN,
  )
  const minTop = viewportTop + POPUP_VIEWPORT_MARGIN
  const maxBottom = viewportTop + viewportHeight - POPUP_VIEWPORT_MARGIN
  const spaceBelow = maxBottom - rect.bottom - POPUP_GAP
  const spaceAbove = rect.top - POPUP_GAP - minTop
  const openUpward = spaceBelow < 200 && spaceAbove > spaceBelow
  const maxHeight = Math.min(
    POPUP_MAX_HEIGHT,
    maxBottom - minTop,
    Math.max(160, openUpward ? spaceAbove : spaceBelow),
  )
  const desired = openUpward ? rect.top - POPUP_GAP - maxHeight : rect.bottom + POPUP_GAP
  const top = Math.max(minTop, Math.min(desired, maxBottom - maxHeight))
  return { top, left, width, maxHeight }
}

function ConnectionSuffix({ row }: { row: AuxiliaryModelRow }) {
  const suffix = row.ambiguousPair ? row.option.id.slice(0, 6) : ''
  const label = suffix ? row.secondary.replace(` · ${suffix}`, '') : row.secondary
  return (
    <span className="flex min-w-0 items-center gap-2 text-[11px] leading-4 text-ide-muted">
      <span className="truncate">{label}</span>
      {suffix && <span className="shrink-0 font-mono">{suffix}</span>}
    </span>
  )
}

export interface SessionExecutionController {
  options: SessionExecutionOptionsResponse | null
  document: SessionExecutionOverrideDocument | null
  saving: boolean
  error: string | null
  patch: (changes: {
    model_id?: string | null
    effort?: string | null
    approval_mode?: 'auto_approve' | null
  }) => Promise<void>
}

export interface SessionExecutionControllerOptions {
  /**
   * Issue/activate a server session seed when the composer is still a draft.
   * Without it a draft has no session to bind a selection to.
   */
  ensureSessionId?: () => Promise<string | null>
}

/**
 * One authoritative read of the session's execution override, shared by the
 * approval-mode control (left) and the model/effort controls (right) so both
 * write against the same revision.
 *
 * Nothing selected means "inherit": the chip shows the processor default from
 * `GET /conversation/execution-options` and the stored document stays empty.
 */
export function useSessionExecutionController(
  sessionId: string | null | undefined,
  currentAIId: string | null | undefined,
  controllerOptions?: SessionExecutionControllerOptions,
): SessionExecutionController {
  const { t } = useTranslation()
  const [options, setOptions] = useState<SessionExecutionOptionsResponse | null>(null)
  const [document, setDocument] = useState<SessionExecutionOverrideDocument | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ensureSessionId = controllerOptions?.ensureSessionId

  useEffect(() => {
    if (!currentAIId) {
      setOptions(null)
      return
    }
    let cancelled = false
    sessionExecutionOverrideResource
      .loadOptions(currentAIId)
      .then((response) => {
        if (!cancelled) setOptions(response)
      })
      .catch(() => {
        if (!cancelled) setOptions(null)
      })
    return () => {
      cancelled = true
    }
  }, [currentAIId])

  useEffect(() => {
    if (!sessionId) {
      setDocument(null)
      return
    }
    let cancelled = false
    sessionExecutionOverrideResource
      .load(sessionId)
      .then((response) => {
        if (!cancelled) setDocument(response)
      })
      .catch(() => {
        if (!cancelled) setDocument(null)
      })
    return () => {
      cancelled = true
    }
  }, [sessionId])

  const patch = useCallback(
    async (changes: {
      model_id?: string | null
      effort?: string | null
      approval_mode?: 'auto_approve' | null
    }) => {
      setSaving(true)
      setError(null)
      let targetSessionId = sessionId ?? null
      try {
        // A draft composer has no session yet: the first selection issues the
        // server seed so the choice binds to the session the first turn will use.
        if (!targetSessionId) {
          targetSessionId = (await ensureSessionId?.()) ?? null
        }
        if (!targetSessionId) {
          setError(t('chatInput.execution.saveFailed'))
          return
        }
        const write = (base: SessionExecutionOverrideDocument | null) =>
          sessionExecutionOverrideResource.update(
            targetSessionId as string,
            {
              expected_revision: base?.revision ?? 0,
              model_id: 'model_id' in changes ? changes.model_id ?? null : base?.model_id ?? null,
              effort: 'effort' in changes ? changes.effort ?? null : base?.effort ?? null,
              approval_mode:
                'approval_mode' in changes
                  ? changes.approval_mode ?? null
                  : base?.approval_mode ?? null,
            },
            { aiInstanceId: currentAIId ?? null },
          )

        const base =
          sessionExecutionOverrideResource.peek(targetSessionId) ??
          (targetSessionId === sessionId ? document : null)
        try {
          setDocument(await write(base))
        } catch (caught) {
          const conflict = readSessionExecutionOverrideConflict(caught)
          if (!conflict?.current) throw caught
          // A concurrent writer (for example the other composer control) moved
          // the revision. Retry once on the authoritative revision so the
          // selection just made is not silently dropped.
          sessionExecutionOverrideResource.adopt(targetSessionId, conflict.current)
          setDocument(await write(conflict.current))
        }
      } catch (caught) {
        const conflict = readSessionExecutionOverrideConflict(caught)
        if (conflict?.current && targetSessionId) {
          sessionExecutionOverrideResource.adopt(targetSessionId, conflict.current)
          setDocument(conflict.current)
        } else {
          setError(t('chatInput.execution.saveFailed'))
        }
      } finally {
        setSaving(false)
      }
    },
    [sessionId, document, currentAIId, ensureSessionId, t],
  )

  return { options, document, saving, error, patch }
}

/** Left-side composer control: "approve for me" (session approval mode). */
export function SessionApprovalModeControl({
  controller,
}: {
  controller: SessionExecutionController
}) {
  const { t } = useTranslation()
  const { document, saving, patch } = controller
  const active = document?.approval_mode === 'auto_approve'
  return (
    <button
      type="button"
      disabled={saving}
      onClick={() => {
        void patch({ approval_mode: active ? null : 'auto_approve' })
      }}
      title={`${active ? t('chatInput.execution.approvalAuto') : t('chatInput.execution.approvalDefault')} · ${t('chatInput.execution.approvalModeHint')}`}
      aria-pressed={active}
      className={clsx('chat-execution-chip', 'chat-execution-chip--approval', active && 'chat-execution-chip--active')}
    >
      <ShieldCheck size={13} aria-hidden="true" />
      <span className="chat-execution-chip__label">
        {active
          ? t('chatInput.execution.approvalAuto')
          : t('chatInput.execution.approvalDefault')}
      </span>
    </button>
  )
}

/** Right-side composer controls: per-session model and reasoning effort. */
export function SessionModelEffortControls({
  controller,
}: {
  controller: SessionExecutionController
}) {
  const { t } = useTranslation()
  const baseId = useId()
  const { options, document: overrideDocument, saving, error, patch } = controller
  const [openPanel, setOpenPanel] = useState<'model' | 'effort' | null>(null)
  const [anchor, setAnchor] = useState<Anchor | null>(null)
  const [query, setQuery] = useState('')

  const modelTriggerRef = useRef<HTMLButtonElement | null>(null)
  const effortTriggerRef = useRef<HTMLButtonElement | null>(null)
  const popupRef = useRef<HTMLDivElement | null>(null)
  const searchRef = useRef<HTMLInputElement | null>(null)

  const activeTriggerRef = openPanel === 'model' ? modelTriggerRef : effortTriggerRef

  const closePanel = useCallback(() => setOpenPanel(null), [])

  useEffect(() => {
    if (!openPanel) return
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (popupRef.current?.contains(target)) return
      if (activeTriggerRef.current?.contains(target)) return
      setOpenPanel(null)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      setOpenPanel(null)
      activeTriggerRef.current?.focus()
    }
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('keydown', onKeyDown, true)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true)
      document.removeEventListener('keydown', onKeyDown, true)
    }
  }, [openPanel, activeTriggerRef])

  useLayoutEffect(() => {
    if (!openPanel) return
    setAnchor(computeAnchor(activeTriggerRef.current))
    const onReflow = () => setAnchor(computeAnchor(activeTriggerRef.current))
    window.addEventListener('resize', onReflow)
    window.addEventListener('scroll', onReflow, true)
    return () => {
      window.removeEventListener('resize', onReflow)
      window.removeEventListener('scroll', onReflow, true)
    }
  }, [openPanel, activeTriggerRef])

  useEffect(() => {
    if (openPanel !== 'model') return
    const frame = window.requestAnimationFrame(() => searchRef.current?.focus())
    return () => window.cancelAnimationFrame(frame)
  }, [openPanel])

  const models: SessionExecutionModelOption[] = useMemo(() => options?.models ?? [], [options])
  const efforts: SessionExecutionEffortOption[] = useMemo(() => options?.efforts ?? [], [options])
  const defaults = options?.defaults ?? null

  const rows = useMemo(
    () => buildAuxiliaryModelRows(models.map((option) => ({ ...option }))),
    [models],
  )
  const filteredRows = useMemo(() => filterAuxiliaryModelRows(rows, query), [rows, query])

  const selectedModelId = overrideDocument?.model_id ?? null
  const selectedEffort = overrideDocument?.effort ?? null

  const selectedModel = useMemo(
    () => models.find((option) => option.id === selectedModelId) ?? null,
    [models, selectedModelId],
  )

  // The chip shows the model name without its vendor prefix ("DeepSeek-V4.1-1214");
  // the full "vendor/model" stays in the tooltip. The prefix cost ~57px of a
  // toolbar that is only ~380px wide inside the chat panel.
  const fullModelLabel = selectedModel
    ? selectedModel.model
    : defaults?.model ?? t('chatInput.execution.defaultModel')
  const modelChipLabel = fullModelLabel.includes('/')
    ? fullModelLabel.slice(fullModelLabel.lastIndexOf('/') + 1)
    : fullModelLabel

  // The chip shows the short effort value ("xhigh"); the option list keeps the
  // full label with its token budget ("xhigh (32768)"). The budget in the chip
  // cost ~60px of composer width and pushed the toolbar over.
  const effortChipLabel = selectedEffort
    ? selectedEffort
    : defaults?.effort
      ? defaults.effort
      : t('chatInput.execution.defaultEffort')

  const togglePanel = (panel: 'model' | 'effort') => {
    setQuery('')
    setOpenPanel((current) => (current === panel ? null : panel))
  }

  const listboxId = `${baseId}-listbox`

  return (
    <>
      <button
        ref={modelTriggerRef}
        type="button"
        disabled={saving}
        aria-haspopup="listbox"
        aria-expanded={openPanel === 'model'}
        aria-controls={openPanel === 'model' ? listboxId : undefined}
        title={`${fullModelLabel} · ${t('chatInput.execution.modelHint')}`}
        onClick={() => togglePanel('model')}
        className={clsx('chat-execution-chip', 'chat-execution-chip--model', selectedModelId && 'chat-execution-chip--active')}
      >
        <Cpu size={13} aria-hidden="true" />
        <span className="chat-execution-chip__label">{modelChipLabel}</span>
        <ChevronDown size={12} aria-hidden="true" />
      </button>

      <button
        ref={effortTriggerRef}
        type="button"
        disabled={saving}
        aria-haspopup="listbox"
        aria-expanded={openPanel === 'effort'}
        aria-controls={openPanel === 'effort' ? listboxId : undefined}
        title={`${effortChipLabel} · ${t('chatInput.execution.effortHint')}`}
        onClick={() => togglePanel('effort')}
        className={clsx('chat-execution-chip', 'chat-execution-chip--effort', selectedEffort && 'chat-execution-chip--active')}
      >
        <Brain size={13} aria-hidden="true" />
        <span className="chat-execution-chip__label">{effortChipLabel}</span>
      </button>

      {openPanel && anchor
        ? createPortal(
            <div
              ref={popupRef}
              className="popup-surface-solid fixed z-[60] flex flex-col overflow-hidden rounded-[12px]"
              style={{
                top: anchor.top,
                left: anchor.left,
                width: anchor.width,
                maxHeight: anchor.maxHeight,
              }}
            >
              {openPanel === 'model' ? (
                <>
                  <div className="flex shrink-0 items-center gap-2 border-b border-ide-border/40 px-3 py-2.5">
                    <Search size={14} aria-hidden="true" className="shrink-0 text-ide-muted" />
                    <input
                      ref={searchRef}
                      type="text"
                      value={query}
                      onChange={(event) => setQuery(event.target.value)}
                      placeholder={t('settings.auxiliary.picker.searchPlaceholder')}
                      className="min-w-0 flex-1 bg-transparent text-sm text-ide-text outline-none placeholder:text-ide-muted"
                    />
                  </div>
                  <div id={listboxId} role="listbox" className="min-h-0 flex-1 overflow-y-auto py-1">
                    <button
                      type="button"
                      role="option"
                      aria-selected={selectedModelId === null}
                      onClick={() => {
                        closePanel()
                        void patch({ model_id: null })
                      }}
                      className="flex w-full items-start gap-2 px-3 py-2 text-left text-[13px] text-ide-text hover:bg-[var(--surface-selected)]"
                    >
                      <span className="min-w-0 flex-1 truncate">
                        {t('chatInput.execution.inheritModel', {
                          model: defaults?.model ?? t('chatInput.execution.defaultModel'),
                        })}
                      </span>
                      {selectedModelId === null ? (
                        <Check size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-ide-accent" />
                      ) : null}
                    </button>
                    {filteredRows.map((row) => (
                      <button
                        key={row.option.id}
                        type="button"
                        role="option"
                        aria-selected={row.option.id === selectedModelId}
                        onClick={() => {
                          closePanel()
                          void patch({ model_id: row.option.id })
                        }}
                        className="flex w-full items-start gap-2 px-3 py-2 text-left hover:bg-[var(--surface-selected)]"
                      >
                        <span className="min-w-0 flex-1">
                          <span className="block break-words text-[13px] text-ide-text [overflow-wrap:anywhere]">
                            {row.primary}
                          </span>
                          <ConnectionSuffix row={row} />
                        </span>
                        {row.option.id === selectedModelId ? (
                          <Check size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-ide-accent" />
                        ) : null}
                      </button>
                    ))}
                  </div>
                </>
              ) : (
                <div id={listboxId} role="listbox" className="min-h-0 flex-1 overflow-y-auto py-1">
                  <button
                    type="button"
                    role="option"
                    aria-selected={selectedEffort === null}
                    onClick={() => {
                      closePanel()
                      void patch({ effort: null })
                    }}
                    className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-ide-text hover:bg-[var(--surface-selected)]"
                  >
                    <span className="min-w-0 flex-1 truncate">
                      {t('chatInput.execution.inheritEffort', {
                        effort: defaults?.effort ?? t('chatInput.execution.defaultEffort'),
                      })}
                    </span>
                    {selectedEffort === null ? (
                      <Check size={14} aria-hidden="true" className="shrink-0 text-ide-accent" />
                    ) : null}
                  </button>
                  {efforts.map((option) => (
                    <button
                      key={option.value}
                      type="button"
                      role="option"
                      aria-selected={option.value === selectedEffort}
                      onClick={() => {
                        closePanel()
                        void patch({ effort: option.value })
                      }}
                      className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-ide-text hover:bg-[var(--surface-selected)]"
                    >
                      <span className="min-w-0 flex-1 truncate">{option.label}</span>
                      {option.value === selectedEffort ? (
                        <Check size={14} aria-hidden="true" className="shrink-0 text-ide-accent" />
                      ) : null}
                    </button>
                  ))}
                </div>
              )}
            </div>,
            document.body,
          )
        : null}

      {error ? (
        <span role="status" className="text-[11px] text-ide-error">
          {error}
        </span>
      ) : null}
    </>
  )
}
