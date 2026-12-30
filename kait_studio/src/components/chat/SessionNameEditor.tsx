import { Loader2 } from 'lucide-react'
import {
  memo,
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import clsx from 'clsx'

export interface SessionNameEditorProps {
  initialValue: string
  saving?: boolean
  className?: string
  autoFocus?: boolean
  onSubmit: (value: string) => void
  onCancel: () => void
}

function SessionNameEditor({
  initialValue,
  saving = false,
  className,
  autoFocus = true,
  onSubmit,
  onCancel,
}: SessionNameEditorProps) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const canSubmitRef = useRef(false)
  const [canSubmit, setCanSubmit] = useState(false)

  const trimmedInitialValue = initialValue.trim()

  const resolveCanSubmit = useCallback((nextDraftValue: string) => {
    const trimmedDraftValue = nextDraftValue.trim()
    return (
      !saving &&
      trimmedDraftValue.length > 0 &&
      trimmedDraftValue !== trimmedInitialValue
    )
  }, [saving, trimmedInitialValue])

  const syncCanSubmit = useCallback((nextDraftValue: string) => {
    const nextCanSubmit = resolveCanSubmit(nextDraftValue)
    if (canSubmitRef.current !== nextCanSubmit) {
      canSubmitRef.current = nextCanSubmit
      setCanSubmit(nextCanSubmit)
    }
    return nextCanSubmit
  }, [resolveCanSubmit])

  // Keep typing on the browser's native input path. React Scan reported this
  // interaction as JS-handler bound rather than render-bound, so the editor only
  // re-enters React when the submit eligibility flips or external props change.
  useLayoutEffect(() => {
    const input = inputRef.current
    if (input && input.value !== initialValue) {
      input.value = initialValue
    }
  }, [initialValue])

  useLayoutEffect(() => {
    syncCanSubmit(inputRef.current?.value ?? initialValue)
  }, [initialValue, saving, syncCanSubmit])

  const handleChange = useCallback((event: ChangeEvent<HTMLInputElement>) => {
    syncCanSubmit(event.currentTarget.value)
  }, [syncCanSubmit])

  const handleSubmit = useCallback(() => {
    const nextDraftValue = inputRef.current?.value ?? ''
    const trimmedDraftValue = nextDraftValue.trim()
    if (!syncCanSubmit(nextDraftValue)) return
    onSubmit(trimmedDraftValue)
  }, [onSubmit, syncCanSubmit])

  const handleKeyDown = useCallback((event: KeyboardEvent<HTMLInputElement>) => {
    event.stopPropagation()

    if (event.key === 'Enter') {
      event.preventDefault()
      handleSubmit()
      return
    }

    if (event.key === 'Escape') {
      event.preventDefault()
      onCancel()
    }
  }, [handleSubmit, onCancel])

  const handleSurfacePointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    event.stopPropagation()
  }, [])

  const handleSurfaceClick = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
    event.stopPropagation()
  }, [])

  return (
    <div
      className={clsx('w-full rounded-2xl border border-ide-border bg-ide-panel p-3', className)}
      onPointerDown={handleSurfacePointerDown}
      onClick={handleSurfaceClick}
    >
      <div className="mb-1 text-[10px] font-semibold uppercase tracking-[0.08em] text-ide-muted">
        Session name
      </div>
      <input
        ref={inputRef}
        defaultValue={initialValue}
        onChange={handleChange}
        onKeyDown={handleKeyDown}
        className="h-10 w-full rounded-xl border border-ide-border bg-ide-bg-input px-3 text-sm font-medium text-ide-text outline-none transition-[border-color,box-shadow,background-color] focus:ring-1"
        maxLength={120}
        autoFocus={autoFocus}
        placeholder="Name this conversation"
      />
      <div className="mt-3 flex items-center justify-end gap-2">
        <button
          type="button"
          onClick={onCancel}
          className="inline-flex h-8 items-center rounded-full px-3 text-xs font-medium text-ide-muted transition hover:text-ide-text"
        >
          Cancel
        </button>
        <button
          type="button"
          onClick={handleSubmit}
          disabled={!canSubmit}
          className="inline-flex h-8 items-center gap-1.5 rounded-full bg-ide-accent px-3 text-xs font-semibold text-[color:var(--on-accent-fill)] transition hover:opacity-95 disabled:opacity-45"
        >
          {saving ? <Loader2 size={12} className="animate-spin" /> : null}
          {saving ? 'Saving' : 'Save'}
        </button>
      </div>
    </div>
  )
}

export default memo(SessionNameEditor)
