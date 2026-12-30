import clsx from 'clsx'
import { ChevronDown } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'
import { formatShortcutLabel, useKeyboardShortcut } from '../../hooks/useKeyboardShortcut'

export interface RawJsonConfigEditorLabels {
  apply: string
  reset: string
  format: string
  invalidJson: string
  objectRequired: string
  unsaved: string
  shortcutHint: string
}

interface RawJsonConfigEditorProps {
  value: Record<string, unknown> | undefined
  onApply: (nextValue: Record<string, unknown>) => void
  title: string
  description: string
  labels: RawJsonConfigEditorLabels
  rows?: number
  className?: string
  onDraftStateChange?: (dirty: boolean) => void
}

type TranslationParams = Record<string, string | number>

export function buildRawJsonConfigEditorLabels<TKey extends string>(
  t: (key: TKey, params?: TranslationParams) => string
): RawJsonConfigEditorLabels {
  return {
    apply: t('modelCompat.rawJson.apply' as TKey),
    reset: t('modelCompat.rawJson.reset' as TKey),
    format: t('modelCompat.rawJson.format' as TKey),
    invalidJson: t('modelCompat.rawJson.invalid' as TKey),
    objectRequired: t('modelCompat.rawJson.objectRequired' as TKey),
    unsaved: t('modelCompat.rawJson.unsaved' as TKey),
    shortcutHint: t(
      'modelCompat.rawJson.shortcutHint' as TKey,
      { shortcut: formatShortcutLabel(STUDIO_SHORTCUTS.APPLY_ACTIVE_CONFIG) }
    ),
  }
}

function serializeConfig(value: Record<string, unknown> | undefined): string {
  if (!value || Object.keys(value).length === 0) {
    return '{}'
  }
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return '{}'
  }
}

function parseObjectConfig(
  draft: string,
  labels: Pick<RawJsonConfigEditorLabels, 'invalidJson' | 'objectRequired'>,
): { value?: Record<string, unknown>; error?: string } {
  let parsed: unknown
  try {
    parsed = JSON.parse(draft)
  } catch {
    return { error: labels.invalidJson }
  }

  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
    return { error: labels.objectRequired }
  }

  return { value: parsed as Record<string, unknown> }
}

function RawJsonConfigEditor({
  value,
  onApply,
  title,
  description,
  labels,
  rows = 12,
  className,
  onDraftStateChange,
}: RawJsonConfigEditorProps) {
  const serializedValue = useMemo(() => serializeConfig(value), [value])
  const [draft, setDraft] = useState<string>(serializedValue)
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const editorRootRef = useRef<HTMLDetailsElement | null>(null)

  useEffect(() => {
    setDraft(serializedValue)
    setError(null)
  }, [serializedValue])

  const isDirty = draft !== serializedValue
  useEffect(() => { onDraftStateChange?.(isDirty) }, [isDirty, onDraftStateChange])
  useEffect(() => () => onDraftStateChange?.(false), [onDraftStateChange])

  const applyDraft = useCallback(() => {
    const trimmed = draft.trim()
    const normalizedDraft = trimmed || '{}'
    const parsed = parseObjectConfig(normalizedDraft, labels)
    if (parsed.error || !parsed.value) {
      setError(parsed.error || labels.invalidJson)
      return
    }

    onApply(parsed.value)
    setError(null)
  }, [draft, labels, onApply])

  const formatDraft = useCallback(() => {
    const trimmed = draft.trim()
    const normalizedDraft = trimmed || '{}'
    const parsed = parseObjectConfig(normalizedDraft, labels)
    if (parsed.error || !parsed.value) {
      setError(parsed.error || labels.invalidJson)
      return
    }
    setDraft(JSON.stringify(parsed.value, null, 2))
    setError(null)
  }, [draft, labels])

  const resetDraft = useCallback(() => {
    setDraft(serializedValue)
    setError(null)
  }, [serializedValue])

  useKeyboardShortcut({
    shortcut: STUDIO_SHORTCUTS.APPLY_ACTIVE_CONFIG,
    onTrigger: () => applyDraft(),
    enabled: open && isDirty,
    scopeRef: editorRootRef,
    target: typeof document !== 'undefined' ? document : null,
    preventDefault: true,
    stopPropagation: false,
    capture: true,
  })

  return (
    <details
      ref={editorRootRef}
      open={open}
      onToggle={(event) => setOpen(event.currentTarget.open)}
      className={clsx('border border-ide-border rounded-lg', className)}
    >
      <summary className="flex items-center justify-between p-3 cursor-pointer select-none">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-ide-text">{title}</span>
          {isDirty && (
            <span className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 text-[10px]">
              {labels.unsaved}
            </span>
          )}
        </div>
        <ChevronDown size={14} className={clsx('transition-transform', open && 'rotate-180')} />
      </summary>
      {open && (
        <div className="p-3 pt-0 border-t border-ide-border/50 mt-2 space-y-2">
          <p className="text-xs">{description}</p>
          <textarea
            aria-label={title}
            value={draft}
            rows={rows}
            onChange={(event: ChangeEvent<HTMLTextAreaElement>) => setDraft(event.target.value)}
            className="w-full bg-ide-panel border border-ide-border rounded px-2.5 py-2 text-xs font-mono text-ide-text focus:outline-none focus:border-ide-accent resize-y"
          />
          {error && (
            <div className="text-xs text-red-400">{error}</div>
          )}
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px]">{labels.shortcutHint}</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={formatDraft}
                className="px-2 py-1 rounded border border-ide-border text-xs text-ide-text hover:bg-ide-hover transition-colors"
              >
                {labels.format}
              </button>
              <button
                type="button"
                onClick={resetDraft}
                disabled={!isDirty}
                className="px-2 py-1 rounded border border-ide-border text-xs text-ide-text hover:bg-ide-hover transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {labels.reset}
              </button>
              <button
                type="button"
                onClick={applyDraft}
                disabled={!isDirty}
                className="px-2 py-1 rounded border border-ide-accent text-xs text-ide-accent transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {labels.apply}
              </button>
            </div>
          </div>
        </div>
      )}
    </details>
  )
}

export default RawJsonConfigEditor
