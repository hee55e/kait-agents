import { isValidElement, memo, type ReactElement, type ReactNode } from 'react'
import { AlertTriangle, Check, ChevronDown, ChevronRight, CircleSlash2, Loader2, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'

import {
  buildToolCallExpandButtonClassName,
  buildToolCallIconGraphicClassName,
  buildToolCallIconShellClassName,
  buildToolCallStatusDotClassName,
  buildToolCallStatusGlyphClassName,
  type ToolCallVisualStatus,
} from './segmentChrome'
import type { ToolCallSegmentChrome } from './segmentModes'
import { ToolPolicyTrigger } from '../../ToolPolicyTrigger'
import { useToolPolicyRenderScope } from '../../ToolPolicyRenderScope'

interface ToolCallSegmentHeaderProps {
  chrome: ToolCallSegmentChrome
  status: ToolCallVisualStatus
  icon?: LucideIcon
  renderIcon?: (options: { className: string; size: number }) => ReactNode
  iconAriaLabel?: string
  label: ReactNode
  title?: string
  children?: ReactNode
  after?: ReactNode
  className?: string
  canExpand?: boolean
  expanded?: boolean
  onToggleExpanded?: () => void
  expandLabel?: string
  collapseLabel?: string
  expandTitle?: string
  collapseTitle?: string
  expandIconSize?: number
}

function StatusGlyph({ status, chrome }: { status: ToolCallVisualStatus; chrome: ToolCallSegmentChrome }) {
  if (status === 'error') {
    return <AlertTriangle size={chrome.statusDotIconSize} className={buildToolCallStatusGlyphClassName(status)} />
  }
  if (status === 'running') {
    return <Loader2 size={chrome.statusDotIconSize} className={buildToolCallStatusGlyphClassName(status, 'animate-spin')} />
  }
  // Interrupted before a durable result: a slashed circle, not a completed check.
  if (status === 'interrupted') {
    return <CircleSlash2 size={chrome.statusDotIconSize} className={buildToolCallStatusGlyphClassName(status)} />
  }
  return <Check size={chrome.statusDotIconSize} className={buildToolCallStatusGlyphClassName(status)} />
}

function ToolCallSegmentHeaderComponent({
  chrome,
  status,
  icon: Icon,
  renderIcon,
  iconAriaLabel,
  label,
  title,
  children,
  after,
  className,
  canExpand = false,
  expanded = false,
  onToggleExpanded,
  expandLabel = 'Show details',
  collapseLabel = 'Hide details',
  expandTitle,
  collapseTitle,
  expandIconSize = 13,
}: ToolCallSegmentHeaderProps) {
  const policyTarget = useToolPolicyRenderScope()
  const actionLabel = expanded ? collapseLabel : expandLabel
  const actionTitle = expanded ? (collapseTitle || collapseLabel) : (expandTitle || expandLabel)

  return (
    <div className={clsx('box-border flex w-full max-w-full min-w-0 items-start gap-2 overflow-hidden', className)}>
      <div className={chrome.iconWrapClassName}>
        <ToolPolicyTrigger
          {...policyTarget}
          className="relative h-full w-full"
          label={`Open current-session policy for ${typeof label === 'string' ? label : policyTarget.toolName || 'tool'}`}
        >
          <span
            className={buildToolCallIconShellClassName(chrome, status)}
            title={title || (typeof label === 'string' ? label : undefined)}
            aria-label={iconAriaLabel}
          >
            {renderIcon
              ? renderIcon({
                className: buildToolCallIconGraphicClassName(chrome, status),
                size: chrome.iconGraphicSize,
              })
              : Icon
                ? <Icon size={chrome.iconGraphicSize} className={buildToolCallIconGraphicClassName(chrome, status)} />
                : null}
          </span>
        </ToolPolicyTrigger>
        {chrome.showStatusDot && (
          <span className={buildToolCallStatusDotClassName(chrome)}>
            <StatusGlyph status={status} chrome={chrome} />
          </span>
        )}
      </div>

      <div className="min-w-0 flex flex-1 flex-wrap items-center gap-1.5 overflow-hidden">
        <span className={chrome.labelClassName}>{label}</span>
        {children}
      </div>

      {after ? <div className="shrink-0">{after}</div> : null}

      {canExpand && onToggleExpanded && (
        <button
          type="button"
          onClick={onToggleExpanded}
          aria-label={actionLabel}
          title={actionTitle}
          className={clsx(buildToolCallExpandButtonClassName(chrome, expanded), 'shrink-0')}
        >
          {expanded ? <ChevronDown size={expandIconSize} /> : <ChevronRight size={expandIconSize} />}
        </button>
      )}
    </div>
  )
}

function getReactNodeSignature(node: ReactNode): string {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number' || typeof node === 'bigint') return String(node)
  if (Array.isArray(node)) return `[${node.map(getReactNodeSignature).join('|')}]`
  if (!isValidElement(node)) return typeof node

  const element = node as ReactElement<Record<string, unknown>>
  const props = element.props || {}
  const signatureProps: Record<string, string> = {}
  ;[
    'aria-label',
    'children',
    'className',
    'data-segment-family',
    'href',
    'role',
    'title',
    'type',
  ].forEach((key) => {
    const value = props[key]
    if (value === undefined || typeof value === 'function') return
    signatureProps[key] = getReactNodeSignature(value as ReactNode)
  })

  const typeName = typeof element.type === 'string'
    ? element.type
    : ((element.type as { displayName?: string; name?: string }).displayName || (element.type as { name?: string }).name || 'component')
  return `${typeName}:${element.key ?? ''}:${JSON.stringify(signatureProps)}`
}

function areToolCallSegmentHeaderPropsEqual(prev: ToolCallSegmentHeaderProps, next: ToolCallSegmentHeaderProps): boolean {
  return (
    prev.chrome === next.chrome &&
    prev.status === next.status &&
    prev.icon === next.icon &&
    prev.renderIcon === next.renderIcon &&
    prev.iconAriaLabel === next.iconAriaLabel &&
    prev.title === next.title &&
    prev.className === next.className &&
    prev.canExpand === next.canExpand &&
    prev.expanded === next.expanded &&
    Boolean(prev.onToggleExpanded) === Boolean(next.onToggleExpanded) &&
    prev.expandLabel === next.expandLabel &&
    prev.collapseLabel === next.collapseLabel &&
    prev.expandTitle === next.expandTitle &&
    prev.collapseTitle === next.collapseTitle &&
    prev.expandIconSize === next.expandIconSize &&
    getReactNodeSignature(prev.label) === getReactNodeSignature(next.label) &&
    getReactNodeSignature(prev.children) === getReactNodeSignature(next.children) &&
    getReactNodeSignature(prev.after) === getReactNodeSignature(next.after)
  )
}

export const ToolCallSegmentHeader = memo(ToolCallSegmentHeaderComponent, areToolCallSegmentHeaderPropsEqual)
