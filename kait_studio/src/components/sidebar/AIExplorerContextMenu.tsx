import { createPortal } from 'react-dom'
import { Copy, Download, Edit3, Trash2 } from 'lucide-react'
import {
  memo,
  useEffect,
  useRef,
  type CSSProperties,
} from 'react'
import { useTranslation } from '../../locales'

export interface AIExplorerContextMenuState {
  x: number
  y: number
  aiInstanceId: string
  aiName: string
}

interface AIExplorerContextMenuProps {
  contextMenu: AIExplorerContextMenuState
  busy?: boolean
  onClose: () => void
  onDuplicate: (aiInstanceId: string) => void
  onEdit: (aiInstanceId: string) => void
  onExport: (aiInstanceId: string) => void
  onDelete: (aiInstanceId: string) => void
}

function AIExplorerContextMenu({
  contextMenu,
  busy = false,
  onClose,
  onDuplicate,
  onEdit,
  onExport,
  onDelete,
}: AIExplorerContextMenuProps) {
  const { t } = useTranslation()
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const handlePointerDown = (event: globalThis.MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        onClose()
      }
    }
    const handleEscape = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleEscape)
    window.addEventListener('blur', onClose)
    window.addEventListener('resize', onClose)

    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleEscape)
      window.removeEventListener('blur', onClose)
      window.removeEventListener('resize', onClose)
    }
  }, [onClose])

  const menuWidth = 208
  const menuHeight = 176
  const gutter = 8
  const left = Math.min(
    Math.max(gutter, contextMenu.x),
    Math.max(gutter, window.innerWidth - menuWidth - gutter),
  )
  const top = Math.min(
    Math.max(gutter, contextMenu.y),
    Math.max(gutter, window.innerHeight - menuHeight - gutter),
  )
  const style: CSSProperties = {
    position: 'fixed',
    left,
    top,
    zIndex: 70,
  }

  const invoke = (action: (aiInstanceId: string) => void) => {
    action(contextMenu.aiInstanceId)
    onClose()
  }

  const itemClassName = 'w-full flex items-center gap-2 px-3 py-2 text-xs text-left text-ide-text hover:bg-ide-hover disabled:text-ide-muted/45 disabled:cursor-wait transition-colors'

  return createPortal(
    <div
      ref={menuRef}
      style={style}
      role="menu"
      aria-label={t('aiExplorer.contextMenu.aria', { name: contextMenu.aiName })}
      className="min-w-[208px] overflow-hidden rounded-lg border border-ide-border bg-ide-panel py-1 animate-scale-in"
      onContextMenu={(event) => {
        event.preventDefault()
        event.stopPropagation()
      }}
    >
      <div className="truncate px-3 py-1.5 text-2xs font-medium text-ide-muted" title={contextMenu.aiName}>
        {contextMenu.aiName}
      </div>
      <div className="mx-2 h-px" />
      <button
        type="button"
        role="menuitem"
        disabled={busy}
        className={itemClassName}
        onClick={() => invoke(onDuplicate)}
      >
        <Copy size={14} className="text-ide-accent" />
        <span>{busy ? t('aiExplorer.contextMenu.duplicating') : t('aiExplorer.contextMenu.duplicate')}</span>
      </button>
      <button
        type="button"
        role="menuitem"
        disabled={busy}
        className={itemClassName}
        onClick={() => invoke(onEdit)}
      >
        <Edit3 size={14} className="text-ide-muted" />
        <span>{t('aiExplorer.grid.actions.edit')}</span>
      </button>
      <button
        type="button"
        role="menuitem"
        disabled={busy}
        className={itemClassName}
        onClick={() => invoke(onExport)}
      >
        <Download size={14} className="text-ide-muted" />
        <span>{t('aiExplorer.grid.actions.export')}</span>
      </button>
      <div className="mx-2 h-px" />
      <button
        type="button"
        role="menuitem"
        disabled={busy}
        className={`${itemClassName} hover:!bg-red-500/15 hover:!text-red-400`}
        onClick={() => invoke(onDelete)}
      >
        <Trash2 size={14} />
        <span>{t('aiExplorer.grid.actions.delete')}</span>
      </button>
    </div>,
    document.body,
  )
}

export default memo(AIExplorerContextMenu)
