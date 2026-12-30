import { createPortal } from 'react-dom'
import { Check, ListTree } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react'
import type { TranslationKey } from '../../locales'

export type ChatMessageCopyScope = 'final' | 'full'

interface ChatMessageCopyMenuProps {
  x: number
  y: number
  hasFinalResponse: boolean
  onSelect: (scope: ChatMessageCopyScope) => void
  onClose: () => void
  t: (key: TranslationKey) => string
}

export default function ChatMessageCopyMenu({
  x,
  y,
  hasFinalResponse,
  onSelect,
  onClose,
  t,
}: ChatMessageCopyMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null)
  // The menu wraps to two-line items, so its real box depends on the active
  // language and font metrics. Measure it instead of trusting a constant, or a
  // right-click near the bottom edge clips the second item off-screen.
  const [menuSize, setMenuSize] = useState<{ width: number; height: number } | null>(null)

  useLayoutEffect(() => {
    const el = menuRef.current
    if (!el) return
    // offsetWidth/offsetHeight are layout sizes and ignore the scale-in transform.
    // getBoundingClientRect would report the shrunken box mid-animation and the
    // clamp would then place the menu a few pixels past the viewport edge.
    setMenuSize({ width: el.offsetWidth, height: el.offsetHeight })
  }, [])

  const margin = 8
  const left = menuSize
    ? Math.max(margin, Math.min(x, window.innerWidth - menuSize.width - margin))
    : x
  const top = menuSize
    ? Math.max(margin, Math.min(y, window.innerHeight - menuSize.height - margin))
    : y

  const style: CSSProperties = {
    position: 'fixed',
    left: `${left}px`,
    top: `${top}px`,
    // Keep the first paint invisible until the measured position is applied so
    // the menu never flashes at the unclamped coordinates.
    visibility: menuSize ? 'visible' : 'hidden',
    zIndex: 80,
  }

  useEffect(() => {
    const handlePointerDown = (event: globalThis.MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) onClose()
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [onClose])

  const itemClass = (disabled: boolean) => [
    'flex w-full items-start gap-2 px-3 py-2 text-left text-xs transition-colors',
    disabled
      ? 'cursor-not-allowed text-ide-muted/45'
      : 'text-ide-text hover:bg-ide-hover',
  ].join(' ')

  return createPortal(
    <div
      ref={menuRef}
      style={style}
      className="min-w-[248px] rounded-md border border-ide-border bg-ide-panel py-1 animate-scale-in"
      onContextMenu={(event) => event.preventDefault()}
      role="menu"
      aria-label={t('chat.message.copyMenu.title' as TranslationKey)}
    >
      <button
        type="button"
        role="menuitem"
        className={itemClass(!hasFinalResponse)}
        disabled={!hasFinalResponse}
        title={hasFinalResponse ? undefined : t('chat.message.copyMenu.finalUnavailable' as TranslationKey)}
        onClick={() => {
          onSelect('final')
          onClose()
        }}
      >
        <Check size={14} className="mt-0.5 shrink-0 text-ide-muted" />
        <span className="flex flex-col gap-0.5">
          <span>{t('chat.message.copyMenu.final' as TranslationKey)}</span>
          <span className="text-[11px] text-ide-muted">
            {t('chat.message.copyMenu.finalHint' as TranslationKey)}
          </span>
        </span>
      </button>
      <div className="mx-2 my-1 h-px bg-ide-border" />
      <button
        type="button"
        role="menuitem"
        className={itemClass(false)}
        onClick={() => {
          onSelect('full')
          onClose()
        }}
      >
        <ListTree size={14} className="mt-0.5 shrink-0 text-ide-muted" />
        <span className="flex flex-col gap-0.5">
          <span>{t('chat.message.copyMenu.full' as TranslationKey)}</span>
          <span className="text-[11px] text-ide-muted">
            {t('chat.message.copyMenu.fullHint' as TranslationKey)}
          </span>
        </span>
      </button>
    </div>,
    document.body
  )
}
