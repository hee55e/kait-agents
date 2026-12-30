/**
 * ProcessorStart MinimalStyle - Icon-only status indicator
 */
import { memo } from 'react'
import { Check, Loader2 } from 'lucide-react'
import clsx from 'clsx'

/** ProcessorStart block data */
export interface ProcessorStartBlock {
  processorName?: string
  completed?: boolean
  [key: string]: unknown
}

/** Component props */
export interface MinimalStyleProps {
  block: ProcessorStartBlock
}

function MinimalStyle({ block }: MinimalStyleProps) {
  return (
    <div className="flex items-center gap-1.5 py-0.5">
      <div
        className={clsx(
          'w-4 h-4 rounded-full flex items-center justify-center',
          block.completed ? 'status-bg-success' : 'status-bg-info'
        )}
      >
        {block.completed ? (
          <Check size={10} className="status-text-success" />
        ) : (
          <Loader2 size={10} className="status-text-info animate-spin" />
        )}
      </div>
      <span className="text-[11px] text-ide-muted truncate max-w-[100px]">
        {block.processorName}
      </span>
    </div>
  )
}

export default memo(MinimalStyle)
