import { Children, isValidElement, useId, type ReactNode } from 'react'
import { AlertCircle, ChevronDown, ChevronRight, Loader2, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'

import { DisclosureMotion } from '../../../ui/DisclosureMotion'
import { ToolPolicyTrigger } from '../../ToolPolicyTrigger'
import { useToolPolicyRenderScope } from '../../ToolPolicyRenderScope'
export type InlineProcessTone = 'neutral' | 'running' | 'complete' | 'failed'

export interface InlineProcessSegmentProps {
  icon: LucideIcon
  label: string
  summary?: string | null
  statusLabel?: string | null
  expanded: boolean
  onToggle: () => void
  children?: ReactNode
  tone?: InlineProcessTone
  className?: string
  ariaLabel?: string
}

export interface InlineProcessRowProps {
  icon?: LucideIcon
  title: ReactNode
  meta?: ReactNode
  detail?: ReactNode
  href?: string
  titleText?: string
  className?: string
  button?: {
    onClick: () => void
    ariaExpanded?: boolean
    ariaLabel?: string
  }
}

function InlineProcessLeadingIcon({ icon: Icon, tone }: { icon: LucideIcon; tone: InlineProcessTone }) {
  if (tone === 'running') {
    return <Loader2 size={13} className="chat-inline-process__leading-icon chat-inline-process__leading-icon--running" />
  }
  if (tone === 'failed') {
    return <AlertCircle size={13} className="chat-inline-process__leading-icon chat-inline-process__leading-icon--failed" />
  }
  return <Icon size={13} className="chat-inline-process__leading-icon" />
}

function getRenderableChildren(children: ReactNode): ReactNode[] {
  return Children.toArray(children).filter((child) => {
    if (typeof child === 'string') return child.trim().length > 0
    if (isValidElement<InlineProcessRowProps>(child) && child.type === InlineProcessRow) {
      return child.props.title !== null && child.props.title !== undefined && child.props.title !== ''
    }
    return true
  })
}

export function InlineProcessSegment({
  icon,
  label,
  summary,
  statusLabel,
  expanded,
  onToggle,
  children,
  tone = 'neutral',
  className,
  ariaLabel,
}: InlineProcessSegmentProps) {
  const policyTarget = useToolPolicyRenderScope()
  const renderableChildren = getRenderableChildren(children)
  const hasChildren = renderableChildren.length > 0
  const detailId = useId()
  const disclosureContent = (
    <>
      <span className="chat-inline-process__label">{label}</span>
      {summary ? <span className="chat-inline-process__summary">{summary}</span> : null}
      {statusLabel ? <span className="chat-inline-process__status-label">{statusLabel}</span> : null}
      {hasChildren ? (
        <span className="chat-inline-process__chevron" aria-hidden="true">
          {expanded ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
      ) : null}
    </>
  )

  return (
    <section className={clsx('chat-inline-process', `chat-inline-process--${tone}`, className)} data-segment-family="inline-process">
      <div className="chat-inline-process__header">
        <ToolPolicyTrigger
          {...policyTarget}
          className="chat-inline-process__policy-trigger"
          label={`Open current-session policy for ${label}`}
        >
          <span className="chat-inline-process__icon" aria-hidden="true">
            <InlineProcessLeadingIcon icon={icon} tone={tone} />
          </span>
        </ToolPolicyTrigger>
        {hasChildren ? (
          <button
            type="button"
            className="chat-inline-process__disclosure"
            aria-expanded={expanded}
            aria-controls={detailId}
            aria-label={ariaLabel || (expanded ? `Collapse ${label} details` : `Expand ${label} details`)}
            onClick={onToggle}
          >
            {disclosureContent}
          </button>
        ) : (
          <div className="chat-inline-process__disclosure">
            {disclosureContent}
          </div>
        )}
      </div>
      {hasChildren ? (
        <DisclosureMotion open={expanded} id={detailId}>
          <div className="chat-inline-process__body">{renderableChildren}</div>
        </DisclosureMotion>
      ) : null}
    </section>
  )
}

export function InlineProcessRow({
  icon: Icon,
  title,
  meta,
  detail,
  href,
  titleText,
  className,
  button,
}: InlineProcessRowProps) {
  const content = (
    <>
      <span className="chat-inline-process__row-icon" aria-hidden="true">
        {Icon ? <Icon size={12} /> : <span className="chat-inline-process__row-dot" />}
      </span>
      <span className="chat-inline-process__row-copy">
        <span className="chat-inline-process__row-title">{title}</span>
        {meta ? <span className="chat-inline-process__row-meta">{meta}</span> : null}
        {detail ? <span className="chat-inline-process__row-detail">{detail}</span> : null}
      </span>
    </>
  )

  if (button) {
    return (
      <button
        type="button"
        className={clsx('chat-inline-process__row chat-inline-process__row--button', className)}
        title={titleText}
        onClick={button.onClick}
        aria-expanded={button.ariaExpanded}
        aria-label={button.ariaLabel}
      >
        {content}
      </button>
    )
  }

  if (href) {
    return (
      <a
        className={clsx('chat-inline-process__row chat-inline-process__row--link', className)}
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        title={titleText || href}
      >
        {content}
      </a>
    )
  }

  return <div className={clsx('chat-inline-process__row', className)} title={titleText}>{content}</div>
}
