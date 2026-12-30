import clsx from 'clsx'
import { ChevronRight } from 'lucide-react'
import { memo } from 'react'

export interface SessionGroupHeaderProps {
  label: string
  count: number
  expanded: boolean
  /** Omit to render a static header (e.g. while a search query forces groups open). */
  onToggle?: () => void
  /** id of the group body; aria-controls is only set while the body is mounted. */
  bodyId?: string
  className?: string
  labelClassName?: string
  countClassName?: string
}

function SessionGroupHeader({
  label,
  count,
  expanded,
  onToggle,
  bodyId,
  className,
  labelClassName,
  countClassName,
}: SessionGroupHeaderProps) {
  const content = (
    <>
      <span className="flex min-w-0 items-center gap-1">
        <ChevronRight
          size={11}
          aria-hidden="true"
          className={clsx(
            'shrink-0 text-ide-muted transition-transform duration-150',
            expanded && 'rotate-90',
          )}
        />
        <span className={clsx('truncate', labelClassName)}>{label}</span>
      </span>
      <span className={clsx('shrink-0', countClassName)}>{count}</span>
    </>
  )

  if (!onToggle) {
    return (
      <div className={clsx('flex w-full items-center justify-between gap-2', className)}>
        {content}
      </div>
    )
  }

  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={expanded}
      aria-controls={expanded ? bodyId : undefined}
      className={clsx(
        'flex w-full items-center justify-between gap-2 rounded-md text-left transition-colors hover:bg-ide-hover focus:outline-none focus-visible:ring-2',
        className,
      )}
    >
      {content}
    </button>
  )
}

export default memo(SessionGroupHeader)
