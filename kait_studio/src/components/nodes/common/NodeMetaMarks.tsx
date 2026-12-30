import { Star, Database, Radio } from 'lucide-react'
import clsx from 'clsx'
import type { CSSProperties } from 'react'

interface NodeEntryMarkProps {
  isEntry?: boolean
  className?: string
  title?: string
  placement?: 'corner-left' | 'corner-right' | 'inset-left' | 'inline'
  size?: 'default' | 'compact' | 'inline'
  iconSize?: number
}

interface NodeOutputModeBadgeProps {
  isTerminal?: boolean
  className?: string
  showLabel?: boolean
  terminalLabel?: string
  ipcLabel?: string
  terminalTitle?: string
  ipcTitle?: string
  framed?: boolean
  placement?: 'inline' | 'corner-bottom-right' | 'inset-top-right' | 'inset-bottom-right'
  size?: 'default' | 'compact'
  iconSize?: number
}

/**
 * Entry marker used by all node families.
 * Default style is a corner jewel for consistent visual language.
 */
export function NodeEntryMark({
  isEntry,
  className,
  title = 'Entry Point',
  placement = 'corner-left',
  size = 'default',
  iconSize,
}: NodeEntryMarkProps) {
  if (!isEntry) return null

  const entrySizeToken = (() => {
    if (size === 'compact') return 'var(--node-meta-entry-compact-size)'
    if (size === 'inline') return 'var(--node-meta-entry-inline-size)'
    return 'var(--node-meta-entry-size)'
  })()

  const entryIconToken = (() => {
    if (size === 'compact') return 'var(--node-meta-entry-compact-icon-size)'
    if (size === 'inline') return 'var(--node-meta-entry-inline-icon-size)'
    return 'var(--node-meta-entry-icon-size)'
  })()

  const placementStyle: CSSProperties = (() => {
    if (placement === 'corner-right') {
      return {
        position: 'absolute',
        top: 'var(--node-meta-corner-right-offset-y)',
        right: 'var(--node-meta-corner-right-offset-x)',
      }
    }

    if (placement === 'inset-left') {
      return {
        position: 'absolute',
        top: 'var(--node-meta-inset-offset-y)',
        left: 'var(--node-meta-inset-offset-x)',
      }
    }

    if (placement === 'inline') {
      return {
        position: 'relative',
      }
    }

    return {
      position: 'absolute',
      top: 'var(--node-meta-corner-offset-y)',
      left: 'var(--node-meta-corner-offset-x)',
    }
  })()

  const rootStyle: CSSProperties = {
    ...placementStyle,
    width: entrySizeToken,
    height: entrySizeToken,
  }

  const iconStyle: CSSProperties = {
    width: iconSize ? `${iconSize}px` : entryIconToken,
    height: iconSize ? `${iconSize}px` : entryIconToken,
  }

  return (
    <span
      className={clsx(
        'z-20 inline-flex items-center justify-center rounded-full',
        'bg-ide-bg border border-amber-500/50 text-amber-500',
        'shadow-[0_0_10px_rgba(251,191,36,0.4)] transition-transform hover:scale-110',
        placement === 'inline' && 'shrink-0',
        className
      )}
      title={title}
      style={rootStyle}
    >
      <Star className="fill-current" style={iconStyle} />
    </span>
  )
}

/**
 * Shared terminal/IPC mode badge for consistent semantics across nodes.
 */
export function NodeOutputModeBadge({
  isTerminal,
  className,
  showLabel = true,
  terminalLabel = 'DB',
  ipcLabel = 'IPC',
  terminalTitle = 'Terminal Output',
  ipcTitle = 'IPC Return',
  framed = true,
  placement = 'inline',
  size = 'default',
  iconSize,
}: NodeOutputModeBadgeProps) {
  if (typeof isTerminal !== 'boolean') return null
  const terminal = isTerminal

  const outputSizeToken =
    size === 'compact' ? 'var(--node-meta-output-compact-size)' : 'var(--node-meta-output-size)'
  const outputIconToken =
    size === 'compact'
      ? 'var(--node-meta-output-compact-icon-size)'
      : 'var(--node-meta-output-icon-size)'

  const placementStyle: CSSProperties = (() => {
    if (placement === 'corner-bottom-right') {
      return {
        position: 'absolute',
        bottom: 'var(--node-meta-corner-right-offset-y)',
        right: 'var(--node-meta-corner-right-offset-x)',
      }
    }

    if (placement === 'inset-top-right') {
      return {
        position: 'absolute',
        top: 'var(--node-meta-inset-offset-y)',
        right: 'var(--node-meta-inset-offset-x)',
      }
    }

    if (placement === 'inset-bottom-right') {
      return {
        position: 'absolute',
        bottom: 'var(--node-meta-inset-offset-y)',
        right: 'var(--node-meta-inset-offset-x)',
      }
    }

    return {}
  })()

  const rootStyle: CSSProperties = {
    ...placementStyle,
    gap: 'var(--node-meta-output-inline-gap)',
    ...(framed
      ? {
          paddingInline: 'var(--node-meta-output-inline-pad-x)',
          paddingBlock: 'var(--node-meta-output-inline-pad-y)',
        }
      : {}),
    ...(showLabel
      ? {}
      : {
          width: outputSizeToken,
          height: outputSizeToken,
          padding: 0,
        }),
  }

  const iconStyle: CSSProperties = {
    width: iconSize ? `${iconSize}px` : outputIconToken,
    height: iconSize ? `${iconSize}px` : outputIconToken,
  }

  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 text-[10px] font-medium',
        framed && 'rounded border border-ide-border bg-ide-bg',
        !showLabel && 'justify-center',
        terminal ? 'text-green-400' : 'text-cyan-400',
        className
      )}
      title={terminal ? terminalTitle : ipcTitle}
      style={rootStyle}
    >
      {terminal ? <Database style={iconStyle} /> : <Radio style={iconStyle} />}
      {showLabel && <span>{terminal ? terminalLabel : ipcLabel}</span>}
    </span>
  )
}
