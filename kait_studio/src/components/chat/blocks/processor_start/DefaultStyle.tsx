/**
 * ProcessorStart DefaultStyle - Compact node separator
 */
import { memo, useMemo, type ReactElement } from 'react'
import {
  Check,
  Loader2,
  Database,
  Terminal,
  Cpu,
  Globe,
  Wrench,
  Brain,
  Layers,
  RefreshCw,
  GitBranch,
  MousePointerClick,
  Zap,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'

/** ProcessorStart block data */
export interface ProcessorStartBlock {
  processorName?: string
  processorType?: string
  edgeType?: string
  completed?: boolean
  executionTime?: number
  statusMessage?: string
  [key: string]: unknown
}

/** Component props */
export interface DefaultStyleProps {
  block: ProcessorStartBlock
}

interface ProcessorMeta {
  Icon: LucideIcon
  toneClass: string
}

interface EdgeMeta {
  Icon: LucideIcon
  label: string
  toneClass: string
  badgeClass: string
}

function getProcessorMeta(type?: string): ProcessorMeta {
  const t = String(type || '').toLowerCase()

  if (t.includes('llm') || t.includes('gpt') || t.includes('claude') || t.includes('gemini')) {
    return { Icon: Brain, toneClass: 'text-violet-300' }
  }
  if (t.includes('embed') || t.includes('vec')) {
    return { Icon: Layers, toneClass: 'text-indigo-300' }
  }
  if (t.includes('db') || t.includes('store') || t.includes('memory') || t.includes('rag')) {
    return { Icon: Database, toneClass: 'text-blue-300' }
  }
  if (t.includes('term') || t.includes('shell') || t.includes('console') || t.includes('code')) {
    return { Icon: Terminal, toneClass: 'text-slate-300' }
  }
  if (t.includes('search') || t.includes('web') || t.includes('net')) {
    return { Icon: Globe, toneClass: 'text-cyan-300' }
  }
  if (t.includes('tool') || t.includes('func')) {
    return { Icon: Wrench, toneClass: 'text-orange-300' }
  }

  return { Icon: Cpu, toneClass: 'text-ide-accent' }
}

function getEdgeMeta(edgeType?: string): EdgeMeta | null {
  switch (edgeType) {
    case 'cyclic':
      return {
        Icon: RefreshCw,
        label: 'Loop',
        toneClass: 'text-indigo-300',
        badgeClass: 'border-indigo-500/30 bg-indigo-500/10',
      }
    case 'conditional':
      return {
        Icon: GitBranch,
        label: 'Branch',
        toneClass: 'text-amber-300',
        badgeClass: 'border-amber-500/30 bg-amber-500/10',
      }
    case 'selective':
      return {
        Icon: MousePointerClick,
        label: 'Select',
        toneClass: 'text-emerald-300',
        badgeClass: 'border-emerald-500/30 bg-emerald-500/10',
      }
    case 'parallel':
      return {
        Icon: Zap,
        label: 'Parallel',
        toneClass: 'text-pink-300',
        badgeClass: 'border-pink-500/30 bg-pink-500/10',
      }
    default:
      return null
  }
}

function formatDuration(ms: unknown): string | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms <= 0) return null
  return `${(ms / 1000).toFixed(2)}s`
}

function renderStatusIcon(isCompleted: boolean, toneClass: string): ReactElement {
  if (isCompleted) {
    return <Check size={9} className="text-emerald-300" />
  }
  return <Loader2 size={10} className={clsx('animate-spin', toneClass)} />
}

function DefaultStyle({ block }: DefaultStyleProps) {
  const processorMeta = useMemo(
    () => getProcessorMeta(block.processorType as string | undefined),
    [block.processorType]
  )
  const edgeMeta = useMemo(() => getEdgeMeta(block.edgeType as string | undefined), [block.edgeType])

  const isCompleted = block.completed === true
  const duration = formatDuration(block.executionTime)
  const name = String(block.processorName || 'Processor').trim() || 'Processor'
  const typeLabel = String(block.processorType || '').trim()
  const statusMessage = String(block.statusMessage || '').trim()
  const secondaryLabel = statusMessage || typeLabel

  const title = [name, edgeMeta?.label || secondaryLabel, isCompleted && duration ? duration : null]
    .filter((value): value is string => Boolean(value))
    .join(' · ')

  return (
    <div
      className={clsx(
        'inline-flex w-fit max-w-full items-center gap-1 py-0 text-[9px] leading-none opacity-55 transition-opacity duration-150 hover:opacity-90 select-none',
        isCompleted ? '' : ''
      )}
      title={title}
      aria-label={title || name}
    >
      <span className="inline-flex h-3 w-3 shrink-0 items-center justify-center rounded-full bg-transparent">
        {renderStatusIcon(isCompleted, processorMeta.toneClass)}
      </span>

      <processorMeta.Icon
        size={9}
        className={clsx(processorMeta.toneClass, 'shrink-0 opacity-55')}
        aria-hidden="true"
      />

      <span className="max-w-[150px] truncate font-medium" title={name}>
        {name}
      </span>

      {edgeMeta ? (
        <span className={clsx('truncate uppercase tracking-[0.08em] opacity-65 max-w-[72px]', edgeMeta.toneClass)}>
          {edgeMeta.label}
        </span>
      ) : secondaryLabel ? (
        <span
          className="truncate uppercase tracking-[0.08em] opacity-55 max-w-[96px]"
          title={secondaryLabel}
        >
          {secondaryLabel}
        </span>
      ) : null}

      {isCompleted && duration && (
        <span className="font-mono opacity-55">{duration}</span>
      )}
    </div>
  )
}

export default memo(DefaultStyle)
