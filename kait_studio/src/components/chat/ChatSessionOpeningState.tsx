import { memo } from 'react'
import { Loader2 } from 'lucide-react'
import clsx from 'clsx'

interface ChatSessionOpeningStateProps {
  sessionName?: string | null
  compact?: boolean
  className?: string
}

function resolveSessionLabel(sessionName?: string | null): string {
  const label = typeof sessionName === 'string' ? sessionName.trim() : ''
  return label || 'conversation'
}

function ChatSessionOpeningState({
  sessionName,
  compact = false,
  className,
}: ChatSessionOpeningStateProps) {
  const label = resolveSessionLabel(sessionName)

  return (
    <div
      role="status"
      aria-live="polite"
      aria-busy="true"
      className={clsx(
        'flex min-h-[220px] flex-col items-center justify-center text-center text-ide-muted',
        compact ? 'px-4 py-8' : 'px-6 py-12',
        className
      )}
    >
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/70 text-ide-accent">
        <Loader2 size={16} className="loading-spinner" aria-hidden="true" />
      </div>
      <p className={clsx('font-medium text-ide-text', compact ? 'text-sm' : 'text-base')}>
        Opening {label}
      </p>
      <p className={clsx('mt-1 max-w-[26rem] leading-5', compact ? 'text-xs' : 'text-sm')}>
        Syncing messages before this thread becomes usable.
      </p>
    </div>
  )
}

export default memo(ChatSessionOpeningState)
