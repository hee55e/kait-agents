/**
 * BlockSkeleton - compact loading placeholder for lazy-loaded block templates.
 *
 * This fallback must stay cheap: no infinite animation and no card-sized reserve.
 */
import clsx from 'clsx'

/** Block type */
export type BlockType = 'thinking' | 'content' | 'tool_call' | 'error' | string

/** Style configuration */
interface TypeStyle {
  bg: string
  dot: string
  label: string
}

const TYPE_STYLES: Record<string, TypeStyle> = {
  thinking: {
    bg: 'bg-purple-500/[0.04]',
    dot: 'bg-purple-400/55',
    label: 'thinking',
  },
  content: {
    bg: 'bg-ide-bg/[0.14]',
    dot: 'bg-ide-accent/55',
    label: 'content',
  },
  tool_call: {
    bg: 'bg-green-500/[0.04]',
    dot: 'bg-green-400/55',
    label: 'tool',
  },
  error: {
    bg: 'bg-red-500/[0.04]',
    dot: 'bg-red-400/55',
    label: 'error',
  },
  default: {
    bg: 'bg-ide-bg/[0.12]',
    dot: 'bg-ide-muted/55',
    label: 'segment',
  },
}

/** Component props */
export interface BlockSkeletonProps {
  type?: BlockType
}

export default function BlockSkeleton({ type }: BlockSkeletonProps) {
  const style = TYPE_STYLES[type || 'default'] || TYPE_STYLES.default

  return (
    <div
      className={clsx(
        'inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1 text-[10px] leading-none',
        style.bg,
      )}
      aria-label={`Loading ${style.label} segment`}
    >
      <span className={clsx('h-1.5 w-1.5 shrink-0 rounded-full', style.dot)} />
      <span className="truncate">Loading {style.label} segment</span>
    </div>
  )
}
