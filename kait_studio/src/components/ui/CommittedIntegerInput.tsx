import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type InputHTMLAttributes,
  type KeyboardEvent,
} from 'react'

interface CommittedIntegerInputProps extends Omit<
  InputHTMLAttributes<HTMLInputElement>,
  'type' | 'value' | 'defaultValue' | 'onChange' | 'step'
> {
  value: number | null | undefined
  onCommit: (value: number | null) => void
  emptyCommitValue?: number | null
  /**
   * Edit the value in a larger display unit (e.g. bytes shown as MB with
   * `displayScale={1024 * 1024}`). The draft may then hold decimals; the
   * committed value is still an integer in the stored unit, and `min`/`max`
   * stay in the stored unit.
   */
  displayScale?: number
  /** Reports whether a committed draft was rejected (not a number or out of range). */
  onInvalidChange?: (invalid: boolean) => void
}

const MAX_DISPLAY_FRACTION_DIGITS = 6

export default function CommittedIntegerInput({
  value,
  onCommit,
  emptyCommitValue = null,
  displayScale = 1,
  onInvalidChange,
  min,
  max,
  onBlur,
  onKeyDown,
  ...inputProps
}: CommittedIntegerInputProps) {
  const scale = Number.isFinite(displayScale) && displayScale > 0 ? displayScale : 1
  const format = (next: number | null | undefined) => formatIntegerDraft(next, scale)
  const focusedRef = useRef(false)
  const dirtyRef = useRef(false)
  const skipNextBlurRef = useRef(false)
  const latestValueRef = useRef(value)
  const editBaseDraftRef = useRef(format(value))
  const onInvalidChangeRef = useRef(onInvalidChange)
  const [draft, setDraft] = useState(() => format(value))
  const [invalid, setInvalid] = useState(false)
  // A rejected draft is kept until the person fixes it (or presses Escape):
  // focusing and leaving the field re-checks it, and a new `value` from the
  // parent does not replace it, so a rejected entry is never dropped silently.
  const invalidRef = useRef(false)
  const markInvalid = (next: boolean) => {
    invalidRef.current = next
    setInvalid(next)
  }

  useEffect(() => {
    onInvalidChangeRef.current = onInvalidChange
  })

  useEffect(() => {
    onInvalidChangeRef.current?.(invalid)
  }, [invalid])

  // A field that disappears while holding a rejected draft must not keep its
  // parent blocked.
  useEffect(() => () => onInvalidChangeRef.current?.(false), [])

  useEffect(() => {
    latestValueRef.current = value
    const nextDraft = formatIntegerDraft(value, scale)
    if (invalidRef.current) {
      // Keep the rejected draft; the next commit re-checks it against the new value's bounds.
      editBaseDraftRef.current = nextDraft
      return
    }
    if (!focusedRef.current || !dirtyRef.current) {
      setDraft(nextDraft)
      invalidRef.current = false
      setInvalid(false)
      dirtyRef.current = false
      editBaseDraftRef.current = nextDraft
    }
  }, [value, scale])

  const finishCommit = (nextDraft: string) => {
    setDraft(nextDraft)
    markInvalid(false)
    dirtyRef.current = false
    editBaseDraftRef.current = nextDraft
  }

  const commitDraft = () => {
    const latestDraft = format(latestValueRef.current)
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
      finishCommit(format(emptyCommitValue))
      return
    }

    const pattern = scale === 1 ? /^-?\d+$/ : /^-?(?:\d+(?:\.\d*)?|\.\d+)$/
    if (!pattern.test(raw)) {
      markInvalid(true)
      return
    }

    const parsed = scale === 1 ? Number(raw) : Math.round(Number(raw) * scale)
    const minimum = typeof min === 'number' ? min : undefined
    const maximum = typeof max === 'number' ? max : undefined
    if (
      !Number.isSafeInteger(parsed)
      || (minimum !== undefined && parsed < minimum)
      || (maximum !== undefined && parsed > maximum)
    ) {
      markInvalid(true)
      return
    }

    if (parsed !== latestValueRef.current) onCommit(parsed)
    finishCommit(format(parsed))
  }

  const restoreCommittedValue = () => {
    finishCommit(format(latestValueRef.current))
  }

  return (
    <input
      {...inputProps}
      type="number"
      inputMode={scale === 1 ? 'numeric' : 'decimal'}
      step={scale === 1 ? 1 : 'any'}
      value={draft}
      min={typeof min === 'number' && scale !== 1 ? min / scale : min}
      max={typeof max === 'number' && scale !== 1 ? max / scale : max}
      aria-invalid={invalid || undefined}
      onFocus={(event) => {
        focusedRef.current = true
        if (!invalidRef.current) {
          dirtyRef.current = false
          editBaseDraftRef.current = format(latestValueRef.current)
        }
        inputProps.onFocus?.(event)
      }}
      onChange={(event: ChangeEvent<HTMLInputElement>) => {
        const nextDraft = event.target.value
        setDraft(nextDraft)
        dirtyRef.current = nextDraft !== editBaseDraftRef.current
        if (invalidRef.current) markInvalid(false)
      }}
      onBlur={(event) => {
        focusedRef.current = false
        if (skipNextBlurRef.current) {
          skipNextBlurRef.current = false
        } else {
          commitDraft()
        }
        onBlur?.(event)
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
        onKeyDown?.(event)
      }}
    />
  )
}

function formatIntegerDraft(value: number | null | undefined, scale = 1): string {
  if (value === null || value === undefined) return ''
  if (scale === 1) return String(value)
  const scaled = value / scale
  return Number.isInteger(scaled)
    ? String(scaled)
    : scaled.toFixed(MAX_DISPLAY_FRACTION_DIGITS).replace(/0+$/, '').replace(/\.$/, '')
}
