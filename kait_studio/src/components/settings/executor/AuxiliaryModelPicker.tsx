import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { Check, ChevronDown, Search } from 'lucide-react'

import {
  filterAuxiliaryModelRows,
  findAuxiliaryModelRow,
  type AuxiliaryModelRow,
} from '../../../api/auxiliaryIntelligence.contract'
import { useTranslation } from '../../../locales'

const POPUP_MIN_WIDTH = 320
const POPUP_MAX_HEIGHT = 420
const POPUP_GAP = 6
const POPUP_VIEWPORT_MARGIN = 8

interface AuxiliaryModelPickerProps {
  rows: AuxiliaryModelRow[]
  value: string | null
  onChange: (modelId: string | null) => void
  ariaLabel: string
  /** Shown on the trigger when nothing is selected. */
  emptyLabel: string
  /** Offer null to clear a default or return a task to inheritance. */
  allowInherit?: boolean
  disabled?: boolean
  className?: string
}

type PickerEntry =
  | { key: string; kind: 'inherit' }
  | { key: string; kind: 'model'; row: AuxiliaryModelRow }

interface PickerAnchor {
  top: number
  left: number
  width: number
  maxHeight: number
}

// The distinguishing suffix must not disappear when the processor name truncates.
function ConnectionLabel({ row }: { row: AuxiliaryModelRow }) {
  const suffix = row.ambiguousPair ? row.option.id.slice(0, 6) : ''
  const label = suffix ? row.secondary.replace(` · ${suffix}`, '') : row.secondary
  return (
    <span className="flex min-w-0 items-center gap-2 text-[11px] leading-4 text-ide-muted">
      <span className="truncate">{label}</span>
      {suffix && <span className="shrink-0 font-mono">{suffix}</span>}
    </span>
  )
}
const INHERIT_KEY = '__inherit__'

function buildPickerEntries(
  rows: AuxiliaryModelRow[],
  query: string,
  allowInherit: boolean,
): PickerEntry[] {
  const entries: PickerEntry[] = filterAuxiliaryModelRows(rows, query).map((row) => ({
    key: row.option.id,
    kind: 'model',
    row,
  }))
  if (allowInherit && query.trim().length === 0) {
    entries.unshift({ key: INHERIT_KEY, kind: 'inherit' })
  }
  return entries
}

/**
 * Searchable single-model picker for the auxiliary-intelligence settings.
 *
 * A native `<select>` cannot carry this list: an account can hold dozens of
 * connections, and several of them legitimately share one provider+model pair
 * (three custom DeepSeek connections, for example), so the choice needs a
 * search box, a readable second line and keyboard traversal.
 *
 * The popup is portalled to `document.body`. That is deliberate: the settings
 * content column scrolls (`overflow-y-auto`) and the settings stylesheet strips
 * `border`/`border-radius`/`background` from card-shaped divs with `!important`
 * on every page except profile. A body-level portal is outside that scope, so
 * the list keeps its own surface instead of being flattened into the page.
 */
export default function AuxiliaryModelPicker({
  rows,
  value,
  onChange,
  ariaLabel,
  emptyLabel,
  allowInherit = false,
  disabled = false,
  className,
}: AuxiliaryModelPickerProps) {
  const { t } = useTranslation()
  const baseId = useId().replace(/:/g, '')
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  const popupRef = useRef<HTMLDivElement | null>(null)
  const searchRef = useRef<HTMLInputElement | null>(null)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [highlight, setHighlight] = useState(0)
  const [anchor, setAnchor] = useState<PickerAnchor | null>(null)

  const selectedRow = useMemo(() => findAuxiliaryModelRow(rows, value), [rows, value])
  const unfilteredEntries = useMemo(
    () => buildPickerEntries(rows, '', allowInherit),
    [allowInherit, rows],
  )
  const entries = useMemo(
    () => (query.length === 0 ? unfilteredEntries : buildPickerEntries(rows, query, allowInherit)),
    [allowInherit, query, rows, unfilteredEntries],
  )

  const updateAnchor = useCallback(() => {
    const trigger = triggerRef.current
    if (!trigger) return
    const rect = trigger.getBoundingClientRect()
    const viewport = window.visualViewport
    const viewportWidth = viewport?.width ?? window.innerWidth
    const viewportTop = viewport?.offsetTop ?? 0
    const viewportHeight = viewport?.height ?? window.innerHeight
    const width = Math.min(
      Math.max(rect.width, POPUP_MIN_WIDTH),
      viewportWidth - POPUP_VIEWPORT_MARGIN * 2,
    )
    const left = Math.min(
      Math.max(rect.left, POPUP_VIEWPORT_MARGIN),
      viewportWidth - width - POPUP_VIEWPORT_MARGIN,
    )
    const minTop = viewportTop + POPUP_VIEWPORT_MARGIN
    const maxBottom = viewportTop + viewportHeight - POPUP_VIEWPORT_MARGIN
    const spaceBelow = maxBottom - rect.bottom - POPUP_GAP
    const spaceAbove = rect.top - POPUP_GAP - minTop
    const openUpward = spaceBelow < 220 && spaceAbove > spaceBelow
    const maxHeight = Math.min(POPUP_MAX_HEIGHT, maxBottom - minTop, Math.max(180, openUpward ? spaceAbove : spaceBelow))
    const desired = openUpward ? rect.top - POPUP_GAP - maxHeight : rect.bottom + POPUP_GAP
    const top = Math.max(minTop, Math.min(desired, maxBottom - maxHeight))
    setAnchor({ top, left, width, maxHeight })
  }, [])

  const openPicker = useCallback(() => {
    if (disabled) return
    updateAnchor()
    setQuery('')
    const currentIndex = unfilteredEntries.findIndex((entry) =>
      entry.kind === 'model' ? entry.row.option.id === value : value === null,
    )
    setHighlight(currentIndex >= 0 ? currentIndex : 0)
    setOpen(true)
  }, [disabled, unfilteredEntries, updateAnchor, value])

  const closePicker = useCallback((restoreFocus: boolean) => {
    setOpen(false)
    if (restoreFocus) triggerRef.current?.focus()
  }, [])

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (popupRef.current?.contains(target)) return
      if (triggerRef.current?.contains(target)) return
      setOpen(false)
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
      triggerRef.current?.focus()
    }
    const handleReflow = (event: Event) => {
      if (event.target instanceof Node && popupRef.current?.contains(event.target)) return
      updateAnchor()
    }
    const viewport = window.visualViewport
    viewport?.addEventListener('resize', handleReflow)
    viewport?.addEventListener('scroll', handleReflow)
    document.addEventListener('pointerdown', handlePointerDown, true)
    document.addEventListener('keydown', handleKeyDown, true)
    window.addEventListener('scroll', handleReflow, true)
    window.addEventListener('resize', handleReflow)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true)
      document.removeEventListener('keydown', handleKeyDown, true)
      window.removeEventListener('scroll', handleReflow, true)
      window.removeEventListener('resize', handleReflow)
      viewport?.removeEventListener('resize', handleReflow)
      viewport?.removeEventListener('scroll', handleReflow)
    }
  }, [open, updateAnchor])

  useEffect(() => {
    if (!open) return
    const frame = window.requestAnimationFrame(() => searchRef.current?.focus())
    return () => window.cancelAnimationFrame(frame)
  }, [open])

  useEffect(() => {
    setHighlight((previous) => (entries.length === 0 ? 0 : Math.min(previous, entries.length - 1)))
  }, [entries.length])

  const commitEntry = useCallback(
    (entry: PickerEntry) => {
      onChange(entry.kind === 'inherit' ? null : entry.row.option.id)
      closePicker(true)
    },
    [closePicker, onChange],
  )

  const handleSearchKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing) return
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (entries.length === 0) return
      setHighlight((previous) => {
        const next = event.key === 'ArrowDown' ? previous + 1 : previous - 1
        return (next + entries.length) % entries.length
      })
      return
    }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault()
      if (entries.length === 0) return
      setHighlight(event.key === 'Home' ? 0 : entries.length - 1)
      return
    }
    if (event.key === 'Enter') {
      event.preventDefault()
      const entry = entries[highlight]
      if (entry) commitEntry(entry)
      return
    }
    if (event.key === 'Tab') {
      setOpen(false)
    }
  }

  const listboxId = `${baseId}-listbox`
  const activeOptionId = entries[highlight] ? `${baseId}-option-${highlight}` : undefined

  useLayoutEffect(() => {
    if (!open || !activeOptionId) return
    const active = document.getElementById(activeOptionId)
    active?.scrollIntoView?.({ block: 'nearest' })
  }, [open, activeOptionId, query])

  return (
    <div className={clsx('min-w-0', className)}>
      <button
        ref={triggerRef}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-controls={open ? listboxId : undefined}
        aria-expanded={open}
        title={selectedRow ? `${selectedRow.primary} — ${selectedRow.secondary}` : undefined}
        aria-label={ariaLabel}
        onClick={() => (open ? closePicker(false) : openPicker())}
        className={clsx(
          'flex min-h-[42px] w-full min-w-0 items-center justify-between gap-2 rounded-[10px] border px-3 py-2 text-left transition-colors',
          'border-ide-border/60 hover:border-ide-border focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ide-accent',
          'disabled:cursor-not-allowed disabled:opacity-50',
          open && 'border-ide-accent',
        )}
      >
        <span className="min-w-0 flex-1">
          {selectedRow ? (
            <>
              <span className="block truncate text-[13px] text-ide-text">{selectedRow.primary}</span>
              <ConnectionLabel row={selectedRow} />
            </>
          ) : (
            <span className="block truncate text-sm text-ide-muted">
              {value ? t('settings.auxiliary.staleModel') : emptyLabel}
            </span>
          )}
        </span>
        <ChevronDown size={16} aria-hidden="true" className="shrink-0 text-ide-muted" />
      </button>

      {open && anchor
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
              <div className="flex shrink-0 items-center gap-2 border-b border-ide-border/40 px-3 py-2.5">
                <Search size={14} aria-hidden="true" className="shrink-0 text-ide-muted" />
                <input
                  ref={searchRef}
                  type="text"
                  role="combobox"
                  aria-expanded
                  aria-controls={listboxId}
                  aria-autocomplete="list"
                  aria-activedescendant={activeOptionId}
                  aria-label={t('settings.auxiliary.picker.search')}
                  value={query}
                  onChange={(event) => {
                    setQuery(event.target.value)
                    setHighlight(0)
                  }}
                  onKeyDown={handleSearchKeyDown}
                  placeholder={t('settings.auxiliary.picker.searchPlaceholder')}
                  className="min-w-0 flex-1 bg-transparent text-sm text-ide-text outline-none placeholder:text-ide-muted"
                />
              </div>

              <div
                id={listboxId}
                role="listbox"
                aria-label={ariaLabel}
                className="min-h-0 flex-1 overflow-y-auto py-1"
              >
                {entries.length === 0 ? (
                  <p className="px-3 py-4 text-xs leading-5 text-ide-muted">
                    {t('settings.auxiliary.picker.empty')}
                  </p>
                ) : (
                  entries.map((entry, index) => {
                    const isSelected = entry.kind === 'inherit'
                      ? value === null
                      : entry.row.option.id === value
                    return (
                      <button
                        key={entry.key}
                        id={`${baseId}-option-${index}`}
                        type="button"
                        role="option"
                        aria-selected={isSelected}
                        tabIndex={-1}
                        onMouseDown={event => event.preventDefault()}
                        onClick={() => commitEntry(entry)}
                        onMouseMove={() => setHighlight(index)}
                        className={clsx(
                          'flex w-full items-start gap-2 px-3 py-2 text-left transition-colors',
                          index === highlight && 'bg-[var(--surface-selected)]',
                        )}
                      >
                        <span className="min-w-0 flex-1">
                          {entry.kind === 'inherit' ? (
                            <span className="block truncate text-sm text-ide-text">
                              {emptyLabel}
                            </span>
                          ) : (
                            <>
                              <span className="block break-words text-[13px] text-ide-text [overflow-wrap:anywhere]">
                                {entry.row.primary}
                              </span>
                              <ConnectionLabel row={entry.row} />
                            </>
                          )}
                        </span>
                        {isSelected ? (
                          <Check size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-ide-accent" />
                        ) : null}
                      </button>
                    )
                  })
                )}
              </div>

              <div className="hidden shrink-0 border-t border-ide-border/40 px-3 py-1.5 text-[11px] text-ide-muted md:block">
                {t('settings.auxiliary.picker.hint')}
              </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  )
}
