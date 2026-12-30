import { memo, useEffect, useMemo, useRef, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { Check } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import type { ActivityBarVisibilityMode } from '../../stores/uiStore'
import { formatShortcutLabel } from '../../hooks/useKeyboardShortcut'
import { STUDIO_SHORTCUTS } from '../../features/shortcuts/registry'

interface MenuPosition {
  top: number
  left: number
}

export interface ActivityBarVisibilityMenuProps {
  position: MenuPosition | null
  mode: ActivityBarVisibilityMode
  onSelectMode: (mode: ActivityBarVisibilityMode) => void
  onClose: () => void
}

interface VisibilityOption {
  mode: ActivityBarVisibilityMode
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

const MENU_WIDTH_PX = 280
const MENU_HEIGHT_PX = 246
const MENU_MARGIN_PX = 8

const VISIBILITY_OPTIONS: readonly VisibilityOption[] = [
  {
    mode: 'pinned',
    labelKey: 'activityBar.visibility.modes.pinned.label',
    descriptionKey: 'activityBar.visibility.modes.pinned.description',
  },
  {
    mode: 'auto-hide',
    labelKey: 'activityBar.visibility.modes.autoHide.label',
    descriptionKey: 'activityBar.visibility.modes.autoHide.description',
  },
  {
    mode: 'hidden',
    labelKey: 'activityBar.visibility.modes.hidden.label',
    descriptionKey: 'activityBar.visibility.modes.hidden.description',
  },
]

function ActivityBarVisibilityMenu({
  position,
  mode,
  onSelectMode,
  onClose,
}: ActivityBarVisibilityMenuProps) {
  const { t } = useTranslation()
  const menuRef = useRef<HTMLDivElement>(null)

  const resolvedPosition = useMemo(() => {
    if (!position || typeof window === 'undefined') return null
    return {
      left: Math.max(
        MENU_MARGIN_PX,
        Math.min(position.left, window.innerWidth - MENU_WIDTH_PX - MENU_MARGIN_PX),
      ),
      top: Math.max(
        MENU_MARGIN_PX,
        Math.min(position.top, window.innerHeight - MENU_HEIGHT_PX - MENU_MARGIN_PX),
      ),
    }
  }, [position])

  useEffect(() => {
    if (!resolvedPosition) return

    const handlePointerDown = (event: globalThis.MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        onClose()
      }
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    const handleResize = () => onClose()

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    window.addEventListener('resize', handleResize)

    const focusCurrentMode = () => {
      const selectedItem = menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitemradio"][aria-checked="true"]')
      const firstItem = menuRef.current?.querySelector<HTMLButtonElement>('[role="menuitemradio"]')
      ;(selectedItem ?? firstItem)?.focus()
    }
    const focusFrame = typeof window.requestAnimationFrame === 'function'
      ? window.requestAnimationFrame(focusCurrentMode)
      : null
    if (focusFrame === null) focusCurrentMode()

    return () => {
      if (focusFrame !== null && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(focusFrame)
      }
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
      window.removeEventListener('resize', handleResize)
    }
  }, [onClose, resolvedPosition])

  if (!resolvedPosition || typeof document === 'undefined') return null

  const handleMenuKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return

    const items = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]'),
    )
    if (items.length === 0) return

    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement)
    let nextIndex = currentIndex
    if (event.key === 'ArrowDown') nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % items.length
    if (event.key === 'ArrowUp') nextIndex = currentIndex < 0 ? items.length - 1 : (currentIndex - 1 + items.length) % items.length
    if (event.key === 'Home') nextIndex = 0
    if (event.key === 'End') nextIndex = items.length - 1

    event.preventDefault()
    items[nextIndex]?.focus()
  }

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      aria-label={t('activityBar.visibility.menuLabel')}
      className="fixed z-portal w-[280px] overflow-hidden rounded-2xl popup-surface p-1.5"
      style={{
        top: `${resolvedPosition.top}px`,
        left: `${resolvedPosition.left}px`,
      }}
      onKeyDown={handleMenuKeyDown}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div className="px-2.5 pb-1.5 pt-1 text-[10px] font-semibold uppercase tracking-[0.12em] text-ide-muted">
        {t('activityBar.visibility.menuLabel')}
      </div>

      <div className="flex flex-col gap-0.5">
        {VISIBILITY_OPTIONS.map((option) => {
          const checked = option.mode === mode
          return (
            <button
              key={option.mode}
              type="button"
              role="menuitemradio"
              aria-checked={checked}
              className={clsx(
                'flex w-full items-start gap-2.5 rounded-xl px-2.5 py-2 text-left transition-colors',
                checked
                  ? 'bg-ide-accent/10 text-ide-text'
                  : 'text-ide-text hover:bg-ide-hover',
              )}
              onClick={() => {
                onSelectMode(option.mode)
                onClose()
              }}
            >
              <span
                className={clsx(
                  'mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                  checked
                    ? 'border-ide-accent bg-ide-accent text-[color:var(--on-accent-fill)]'
                    : 'border-ide-border text-transparent',
                )}
                aria-hidden="true"
              >
                <Check size={10} strokeWidth={2.5} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-xs font-medium leading-4">{t(option.labelKey)}</span>
                <span className="mt-0.5 block text-[10px] leading-4 text-ide-muted">
                  {t(option.descriptionKey)}
                </span>
              </span>
            </button>
          )
        })}
      </div>

      <div className="mx-2 my-1.5 h-px bg-ide-border/70" />
      <div className="flex items-center justify-between gap-3 px-2.5 py-1 text-[10px] text-ide-muted">
        <span>{t('activityBar.visibility.toggleShortcut')}</span>
        <kbd className="rounded-md border border-ide-border bg-ide-bg/70 px-1.5 py-0.5 font-mono text-[9px] text-ide-text">
          {formatShortcutLabel(STUDIO_SHORTCUTS.TOGGLE_ACTIVITY_BAR)}
        </kbd>
      </div>
    </div>,
    document.body,
  )
}

export default memo(ActivityBarVisibilityMenu)
