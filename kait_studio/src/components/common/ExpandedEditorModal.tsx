import clsx from 'clsx'
import { Maximize2, Minimize2 } from 'lucide-react'
import { useId, type ReactNode } from 'react'
import Modal, { type ModalSize } from '../ui/Modal'

export interface ExpandedEditorModalProps {
  open: boolean
  onClose: () => void
  title: string
  subtitle?: string
  size?: ModalSize
  className?: string
  bodyClassName?: string
  closeLabel?: string
  trapFocus?: boolean
  headerActions?: ReactNode
  children: ReactNode
}

function ExpandedEditorModal({
  open,
  onClose,
  title,
  subtitle,
  size = '4xl',
  className,
  bodyClassName,
  closeLabel = 'Close',
  trapFocus = true,
  headerActions,
  children,
}: ExpandedEditorModalProps) {

  const titleId = `expanded-editor-title-${useId().replace(/:/g, '')}`
  return (
    <Modal
      open={open}
      onClose={onClose}
      size={size}
      blur
      showCloseButton={false}
      trapFocus={trapFocus}
      aria-labelledby={titleId}
      className={clsx(
        '!max-w-[1080px] w-[min(96vw,1080px)] h-[min(88vh,920px)] flex flex-col overflow-hidden',
        className
      )}
    >
      <div className="flex items-center justify-between border-b border-ide-border/60 px-4 py-3">
        <div className="min-w-0">
          <h3 id={titleId} className="text-base font-semibold text-ide-text truncate">{title}</h3>
          {subtitle && <p className="text-xs text-ide-muted truncate">{subtitle}</p>}
        </div>
        <div className="ml-3 flex shrink-0 items-center gap-2">
          {headerActions}
          <button
            type="button"
            className="btn-icon-sm"
            onClick={onClose}
            title={closeLabel}
            aria-label={closeLabel}
          >
            <Minimize2 size={14} />
          </button>
        </div>
      </div>

      <div className={clsx('flex-1 min-h-0 p-4', bodyClassName)}>
        {children}
      </div>
    </Modal>
  )
}

export function ExpandEditorButton({
  onClick,
  title = 'Expand editor',
  className,
}: {
  onClick: () => void
  title?: string
  className?: string
}) {
  return (
    <button
      type="button"
      className={clsx('btn-icon-sm', className)}
      onClick={onClick}
      title={title}
      aria-label={title}
    >
      <Maximize2 size={14} />
    </button>
  )
}

export default ExpandedEditorModal

