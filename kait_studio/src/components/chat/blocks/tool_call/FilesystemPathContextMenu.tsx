import { createPortal } from 'react-dom'
import { FolderOpen, PanelRightOpen } from 'lucide-react'
import { useEffect, useRef, type CSSProperties } from 'react'
import type { TranslationKey } from '../../../../locales'

interface FilesystemPathContextMenuProps {
  x: number
  y: number
  path: string
  isDirectory: boolean
  canOpenInKait: boolean
  canRevealInOS: boolean
  onOpenInKait: () => void
  onRevealInOS: () => void
  onClose: () => void
  t: (key: TranslationKey) => string
}

export default function FilesystemPathContextMenu({
  x,
  y,
  path,
  isDirectory,
  canOpenInKait,
  canRevealInOS,
  onOpenInKait,
  onRevealInOS,
  onClose,
  t,
}: FilesystemPathContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null)
  const menuWidth = 236
  const menuHeight = 88
  const style: CSSProperties = {
    position: 'fixed',
    left: `${Math.max(8, Math.min(x, window.innerWidth - menuWidth - 8))}px`,
    top: `${Math.max(8, Math.min(y, window.innerHeight - menuHeight - 8))}px`,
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
    'flex w-full items-center gap-2 px-3 py-2 text-left text-xs transition-colors',
    disabled
      ? 'cursor-not-allowed text-ide-muted/45'
      : 'text-ide-text hover:bg-ide-hover',
  ].join(' ')

  return createPortal(
    <div
      ref={menuRef}
      style={style}
      className="min-w-[236px] rounded-md border border-ide-border bg-ide-panel py-1 animate-scale-in"
      onContextMenu={(event) => event.preventDefault()}
      title={path}
    >
      <button
        type="button"
        className={itemClass(!canOpenInKait)}
        disabled={!canOpenInKait}
        onClick={() => {
          onOpenInKait()
          onClose()
        }}
      >
        <PanelRightOpen size={14} className="shrink-0 text-ide-muted" />
        <span>{t('toolSegments.filesystem.contextMenu.openInKait' as TranslationKey)}</span>
      </button>
      <div className="mx-2 my-1 h-px bg-ide-border" />
      <button
        type="button"
        className={itemClass(!canRevealInOS)}
        disabled={!canRevealInOS}
        onClick={() => {
          onRevealInOS()
          onClose()
        }}
      >
        <FolderOpen size={14} className="shrink-0 text-ide-muted" />
        <span>
          {isDirectory
            ? t('toolSegments.filesystem.contextMenu.openFolderInExplorer' as TranslationKey)
            : t('toolSegments.filesystem.contextMenu.revealInExplorer' as TranslationKey)}
        </span>
      </button>
    </div>,
    document.body
  )
}
