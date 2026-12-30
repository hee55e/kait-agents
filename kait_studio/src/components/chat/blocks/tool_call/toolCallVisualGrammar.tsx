import { memo, type ReactNode } from 'react'
import clsx from 'clsx'

import {
  buildToolCallRootClassName,
  resolveToolCallStatusTone,
  type ToolCallVisualStatus,
} from './segmentChrome'
import type { ToolCallSegmentChrome } from './segmentModes'
import type { ToolCallSegmentFamily } from './segmentModes'

interface FamilyTokens {
  rootClassName: string
  panelClassName: string
  chipClassName: string
  microStatClassName: string
  canvasShellClassName: string
  canvasColorClassName: string
}

const FAMILY_TOKENS: Record<ToolCallSegmentFamily, FamilyTokens> = {
  execution: {
    rootClassName: '[--tool-segment-surface:transparent] [--tool-segment-edge:transparent] [--tool-segment-edge-hover:transparent]',
    panelClassName: '[--tool-segment-panel-surface:var(--surface-control-inset)] [--tool-segment-panel-edge:var(--edge-hairline)]',
    chipClassName: '[--tool-segment-chip-surface:var(--status-info-surface)] [--tool-segment-chip-edge:var(--status-info-border)] [--tool-segment-chip-fg:var(--status-info-text)]',
    microStatClassName: 'text-[var(--status-info-text)] opacity-85',
    canvasShellClassName: 'bg-transparent',
    canvasColorClassName: 'text-[var(--status-info-text)] opacity-72',
  },
  inspector: {
    rootClassName: '[--tool-segment-surface:transparent] [--tool-segment-edge:transparent] [--tool-segment-edge-hover:transparent]',
    panelClassName: '[--tool-segment-panel-surface:var(--surface-control-inset)] [--tool-segment-panel-edge:var(--edge-hairline)]',
    chipClassName: '[--tool-segment-chip-surface:var(--surface-control-inset)] [--tool-segment-chip-edge:var(--edge-hairline)] [--tool-segment-chip-fg:var(--on-surface-control-muted)]',
    microStatClassName: 'text-[var(--on-surface-control-muted)] opacity-85',
    canvasShellClassName: 'bg-transparent',
    canvasColorClassName: 'text-[var(--on-surface-control-muted)] opacity-70',
  },
  mutator: {
    rootClassName: '[--tool-segment-surface:transparent] [--tool-segment-edge:transparent] [--tool-segment-edge-hover:transparent]',
    panelClassName: '[--tool-segment-panel-surface:var(--surface-control-inset)] [--tool-segment-panel-edge:var(--edge-hairline)]',
    chipClassName: '[--tool-segment-chip-surface:var(--surface-selected)] [--tool-segment-chip-edge:var(--edge-selected)] [--tool-segment-chip-fg:var(--on-surface-selected)]',
    microStatClassName: 'text-[var(--on-surface-selected)] opacity-86',
    canvasShellClassName: 'bg-transparent',
    canvasColorClassName: 'text-[var(--on-surface-selected)] opacity-76',
  },
  token: {
    rootClassName: '[--tool-segment-surface:transparent] [--tool-segment-edge:transparent] [--tool-segment-edge-hover:transparent]',
    panelClassName: '[--tool-segment-panel-surface:var(--surface-control-inset)] [--tool-segment-panel-edge:var(--edge-hairline)]',
    chipClassName: '[--tool-segment-chip-surface:var(--surface-control-inset)] [--tool-segment-chip-edge:var(--edge-hairline)] [--tool-segment-chip-fg:var(--on-surface-control-muted)]',
    microStatClassName: 'text-[var(--on-surface-control-muted)] opacity-75',
    canvasShellClassName: 'bg-transparent',
    canvasColorClassName: 'text-[var(--on-surface-control-muted)] opacity-65',
  },
}

export function buildToolCallFamilyRootClassName(
  chrome: ToolCallSegmentChrome,
  family: ToolCallSegmentFamily,
  status: ToolCallVisualStatus,
  options?: { interactive?: boolean }
): string {
  return clsx(
    'box-border w-full max-w-full min-w-0 overflow-hidden',
    buildToolCallRootClassName(chrome, status, options),
    FAMILY_TOKENS[family].rootClassName
  )
}

export function buildToolCallFamilyPanelClassName(
  chrome: ToolCallSegmentChrome,
  family: ToolCallSegmentFamily
): string {
  return clsx('box-border max-w-full min-w-0 overflow-hidden', chrome.panelClassName, FAMILY_TOKENS[family].panelClassName)
}

export function buildToolCallFamilySubtlePanelClassName(
  chrome: ToolCallSegmentChrome,
  family: ToolCallSegmentFamily
): string {
  return clsx('box-border max-w-full min-w-0 overflow-hidden', chrome.subtlePanelClassName, FAMILY_TOKENS[family].panelClassName)
}

export function buildToolCallFamilyChipClassName(
  chrome: ToolCallSegmentChrome,
  family: ToolCallSegmentFamily
): string {
  return clsx(chrome.staticChipClassName, FAMILY_TOKENS[family].chipClassName)
}

export function buildToolCallFamilyInteractiveChipClassName(
  chrome: ToolCallSegmentChrome,
  family: ToolCallSegmentFamily
): string {
  return clsx(chrome.interactiveChipClassName, FAMILY_TOKENS[family].chipClassName)
}

export function buildToolCallFamilyMicroStatClassName(family: ToolCallSegmentFamily): string {
  return clsx(
    'inline-flex min-w-0 max-w-full items-center gap-1 text-[10px] leading-none whitespace-nowrap overflow-hidden',
    FAMILY_TOKENS[family].microStatClassName
  )
}

function areSignalItemsEqual(
  left: Array<string | null | undefined>,
  right: Array<string | null | undefined>
): boolean {
  if (left === right) return true
  if (left.length !== right.length) return false
  for (let index = 0; index < left.length; index += 1) {
    if (left[index] !== right[index]) return false
  }
  return true
}

export const ToolCallFamilySignals = memo(function ToolCallFamilySignals({
  family,
  items,
}: {
  family: ToolCallSegmentFamily
  items: Array<string | null | undefined>
}) {
  const filtered = items.filter((item): item is string => Boolean(item && item.trim()))
  if (filtered.length === 0) return null

  return (
    <div className="mt-0.5 flex min-w-0 max-w-full items-center gap-1.5 overflow-hidden whitespace-nowrap text-[10px] leading-none">
      {filtered.map((item, index) => (
        <span key={`${family}:${item}:${index}`} className={clsx(buildToolCallFamilyMicroStatClassName(family), index > 0 && 'before:content-["·"] before:mr-1')}>
          <span className="truncate">{item}</span>
        </span>
      ))}
    </div>
  )
}, (prevProps, nextProps) => (
  prevProps.family === nextProps.family &&
  areSignalItemsEqual(prevProps.items, nextProps.items)
))

function FamilyCanvasShape({ family }: { family: ToolCallSegmentFamily }) {
  if (family === 'execution') {
    return (
      <>
        <path d="M2.5 5.25h4.25M6.75 5.25v5M6.75 10.25h4.75" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" fill="none" />
        <circle cx="2.5" cy="5.25" r="0.8" fill="currentColor" />
        <circle cx="6.75" cy="5.25" r="0.8" fill="currentColor" />
        <circle cx="6.75" cy="10.25" r="0.8" fill="currentColor" />
      </>
    )
  }

  if (family === 'inspector') {
    return (
      <>
        <circle cx="6" cy="6" r="2.8" stroke="currentColor" strokeWidth="1.1" fill="none" />
        <path d="m8.4 8.4 2.2 2.2" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" fill="none" />
      </>
    )
  }

  if (family === 'mutator') {
    return (
      <>
        <path d="M2.25 8.25h6.5" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" fill="none" />
        <path d="m6.8 5.8 2.7 2.45-2.7 2.45" stroke="currentColor" strokeWidth="1.1" strokeLinecap="round" strokeLinejoin="round" fill="none" />
      </>
    )
  }

  return (
    <>
      <circle cx="3.1" cy="8" r="0.95" fill="currentColor" />
      <circle cx="6" cy="8" r="0.95" fill="currentColor" opacity="0.72" />
      <circle cx="8.9" cy="8" r="0.95" fill="currentColor" opacity="0.46" />
    </>
  )
}

export const SkillInvocationCanvas = memo(function SkillInvocationCanvas({
  status,
  className,
}: {
  status: ToolCallVisualStatus
  className?: string
}) {
  const statusTone = resolveToolCallStatusTone(status)
  return (
    <div
      aria-hidden="true"
      className={clsx(
        'relative h-4 w-4 shrink-0 overflow-visible text-[var(--status-info-text)] opacity-78',
        className
      )}
    >
      <svg
        viewBox="0 0 16 16"
        className="absolute inset-0 h-full w-full"
        fill="none"
        stroke="currentColor"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M4.25 3.75h5.5c1.1 0 2 .9 2 2v5.5" strokeWidth="1.15" opacity="0.82" />
        <path d="M6.25 5.75h3.15c.82 0 1.45.63 1.45 1.45v3.05" strokeWidth="1" opacity="0.52" />
        <path d="M4.15 7.85h3.4c.9 0 1.6.7 1.6 1.6v2.4" strokeWidth="1" opacity="0.7" />
        <circle cx="4.25" cy="3.75" r="0.8" fill="currentColor" stroke="none" />
        <circle cx="4.15" cy="7.85" r="0.65" fill="currentColor" stroke="none" opacity="0.72" />
        <circle cx="11.75" cy="11.25" r="0.75" fill="currentColor" stroke="none" opacity="0.9" />
      </svg>
      <span className={clsx('absolute -right-0.5 -top-0.5 h-1.5 w-1.5 rounded-full ring-2 ring-[var(--surface-control)]', statusTone.statusGlyphClassName, 'bg-current')} />
    </div>
  )
})

export const ToolCallFamilyCanvas = memo(function ToolCallFamilyCanvas({
  family,
  status,
  className,
}: {
  family: ToolCallSegmentFamily
  status: ToolCallVisualStatus
  className?: string
}) {
  const statusTone = resolveToolCallStatusTone(status)
  const tokens = FAMILY_TOKENS[family]
  return (
    <div
      aria-hidden="true"
      className={clsx(
        'relative h-4 w-4 shrink-0 overflow-visible',
        tokens.canvasShellClassName,
        className
      )}
    >
      <svg viewBox="0 0 12 12" className={clsx('absolute inset-0 h-full w-full', tokens.canvasColorClassName)}>
        <FamilyCanvasShape family={family} />
      </svg>
      <span className={clsx('absolute -right-0.5 -top-0.5 h-1.5 w-1.5 rounded-full ring-2 ring-[var(--surface-control)]', statusTone.statusGlyphClassName, 'bg-current')} />
    </div>
  )
})

export function ToolCallFamilyCard({
  family,
  chrome,
  children,
  className,
}: {
  family: ToolCallSegmentFamily
  chrome: ToolCallSegmentChrome
  children: ReactNode
  className?: string
}) {
  return <div className={clsx('box-border w-full max-w-full min-w-0 overflow-hidden', buildToolCallFamilyPanelClassName(chrome, family), className)}>{children}</div>
}
