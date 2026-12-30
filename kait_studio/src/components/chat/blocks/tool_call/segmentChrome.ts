import clsx from 'clsx'
import { resolveToolCallSegmentChrome, type ToolCallSegmentChrome, type ToolCallSegmentFamily, type ToolCallSegmentMode } from './segmentModes'
import { useToolCallSegmentModeStore } from '../../../../stores/toolCallSegmentModeStore'

export type ToolCallVisualStatus = 'running' | 'done' | 'error' | 'interrupted'

interface ToolCallStatusTone {
  indicatorClassName: string
  iconShellClassName: string
  statusGlyphClassName: string
  fallbackToolIconClassName: string
}

const STATUS_TONES: Record<ToolCallVisualStatus, ToolCallStatusTone> = {
  done: {
    indicatorClassName: 'ring-[var(--edge-selected)]',
    iconShellClassName: '',
    statusGlyphClassName: 'text-[var(--on-surface-control-muted)]',
    fallbackToolIconClassName: 'text-[var(--on-surface-control-muted)]',
  },
  running: {
    indicatorClassName: 'ring-[var(--status-warning-border)]',
    iconShellClassName: '',
    statusGlyphClassName: 'text-[var(--status-warning-text)]',
    fallbackToolIconClassName: 'text-[var(--status-warning-text)]',
  },
  error: {
    indicatorClassName: 'ring-[var(--edge-danger)]',
    iconShellClassName: '',
    statusGlyphClassName: 'text-[var(--status-danger-text)]',
    fallbackToolIconClassName: 'text-[var(--status-danger-text)]',
  },
  // A call cut off before a durable result: not a success, not a confirmed
  // failure. Muted tone so it reads as "did not finish" rather than "failed".
  interrupted: {
    indicatorClassName: 'ring-[var(--edge-selected)]',
    iconShellClassName: '',
    statusGlyphClassName: 'text-[var(--on-surface-control-muted)]',
    fallbackToolIconClassName: 'text-[var(--on-surface-control-muted)]',
  },
}

export function useToolCallSegmentChrome(family: ToolCallSegmentFamily): { mode: ToolCallSegmentMode; chrome: ToolCallSegmentChrome } {
  const mode = useToolCallSegmentModeStore((state) => state.modes[family])
  return {
    mode,
    chrome: resolveToolCallSegmentChrome(mode),
  }
}

export function resolveToolCallStatusTone(status: ToolCallVisualStatus): ToolCallStatusTone {
  return STATUS_TONES[status]
}

export function buildToolCallRootClassName(
  chrome: ToolCallSegmentChrome,
  status: ToolCallVisualStatus,
  options?: { interactive?: boolean }
): string {
  const tone = resolveToolCallStatusTone(status)
  return clsx(
    chrome.rootBaseClassName,
    chrome.rootSurfaceClassName,
    options?.interactive !== false && status !== 'running' && chrome.hoverClassName,
    chrome.indicator === 'line' && tone.indicatorClassName
  )
}

export function buildToolCallIconShellClassName(
  chrome: ToolCallSegmentChrome,
  status: ToolCallVisualStatus,
  className?: string
): string {
  return clsx(chrome.iconShellClassName, resolveToolCallStatusTone(status).iconShellClassName, className)
}

export function buildToolCallIconGraphicClassName(
  chrome: ToolCallSegmentChrome,
  status: ToolCallVisualStatus,
  className?: string
): string {
  return clsx(chrome.iconGraphicClassName, resolveToolCallStatusTone(status).fallbackToolIconClassName, className)
}

export function buildToolCallStatusDotClassName(
  chrome: ToolCallSegmentChrome,
  className?: string
): string {
  return clsx(chrome.statusDotClassName, className)
}

export function buildToolCallStatusGlyphClassName(
  status: ToolCallVisualStatus,
  className?: string
): string {
  return clsx(resolveToolCallStatusTone(status).statusGlyphClassName, className)
}

export function buildToolCallErrorRowClassName(
  chrome: ToolCallSegmentChrome,
  className?: string
): string {
  return clsx(chrome.panelClassName, 'text-[var(--status-danger-text)] ring-[var(--edge-danger)]', className)
}

export function buildToolCallExpandButtonClassName(
  chrome: ToolCallSegmentChrome,
  expanded: boolean
): string {
  return clsx(
    chrome.expandButtonBaseClassName,
    expanded ? chrome.expandButtonExpandedClassName : chrome.expandButtonCollapsedClassName
  )
}

export function buildToolCallBadgeClassName(
  chrome: ToolCallSegmentChrome,
  tone: 'add' | 'remove' | 'neutral'
): string {
  return clsx(
    chrome.badgeBaseClassName,
    tone === 'add' && 'text-[var(--status-success-text)]',
    tone === 'remove' && 'text-[var(--status-danger-text)]',
    tone === 'neutral' && 'text-[var(--on-surface-control-muted)]'
  )
}
