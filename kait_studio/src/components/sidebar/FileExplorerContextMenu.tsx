import { createPortal } from 'react-dom'
import {
  memo,
  useEffect,
  useRef,
  type CSSProperties,
} from 'react'

import type { ContextMenuItem } from './fileExplorerContracts'

interface FileExplorerContextMenuProps {
  x: number
  y: number
  onClose: () => void
  items: ContextMenuItem[]
}

function FileExplorerContextMenu({
  x,
  y,
  onClose,
  items,
}: FileExplorerContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const handleClickOutside = (event: globalThis.MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        onClose()
      }
    }

    const handleEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose()
      }
    }

    document.addEventListener('mousedown', handleClickOutside)
    document.addEventListener('keydown', handleEscape)

    return () => {
      document.removeEventListener('mousedown', handleClickOutside)
      document.removeEventListener('keydown', handleEscape)
    }
  }, [onClose])

  const menuWidth = 180
  const menuHeight = items.length * 32 + 16
  let left = x
  let top = y

  if (left + menuWidth > window.innerWidth) {
    left = Math.max(0, x - menuWidth)
  }

  if (top + menuHeight > window.innerHeight) {
    top = Math.max(0, y - menuHeight)
  }

  const adjustedStyle: CSSProperties = {
    position: 'fixed',
    left: `${left}px`,
    top: `${top}px`,
    zIndex: 70,
  }

  return createPortal(
    <div
      ref={menuRef}
      style={adjustedStyle}
      className="bg-ide-panel border border-ide-border rounded-md py-1 min-w-[160px] animate-scale-in"
    >
      {items.map((item, index) => (
        item.separator ? (
          <div key={index} className="border-t border-ide-border my-1" />
        ) : (
          <button
            key={index}
            onClick={() => {
              item.onClick?.()
              onClose()
            }}
            disabled={item.disabled}
            className={`w-full flex items-center gap-2 px-3 py-1.5 text-xs text-left transition-colors
              ${item.disabled
                ? 'text-ide-muted/50 cursor-not-allowed'
                : 'text-ide-text hover:bg-ide-hover'
              }
              ${item.danger ? 'hover:bg-red-500/20 hover:text-red-400' : ''}
            `}
          >
            {item.icon && <item.icon size={14} className="flex-shrink-0" />}
            <span className="flex-1">{item.label}</span>
            {item.shortcut && (
              <span className="text-[10px]">{item.shortcut}</span>
            )}
          </button>
        )
      ))}
    </div>,
    document.body
  )
}

export default memo(FileExplorerContextMenu)
