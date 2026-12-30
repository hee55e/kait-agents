import clsx from 'clsx'
import type { ReactNode } from 'react'

import { Avatar } from '../../ui/Avatar'
import type { ActorInputPresentation } from './presentation'

export interface ActorInputBoundaryProps {
  presentation: ActorInputPresentation
  expanded: boolean
  onToggle: () => void
  children?: ReactNode
}

export default function ActorInputBoundary({
  presentation,
  expanded,
  onToggle,
  children,
}: ActorInputBoundaryProps) {
  const actionLabel = expanded
    ? `Hide ${presentation.accessibleName}`
    : `Show ${presentation.accessibleName}`

  const toggle = (
    <button
      type="button"
      className={clsx(
        'chat-message-actor-input-toggle nodrag nopan',
        expanded && 'chat-message-actor-input-toggle--expanded'
      )}
      onClick={onToggle}
      aria-expanded={expanded}
      aria-label={actionLabel}
      title={actionLabel}
    >
      <span aria-hidden="true" className="chat-message-actor-input-toggle__rule" />
      <span className="chat-message-actor-input-toggle__identity">
        {presentation.profileImage ? (
          <Avatar
            src={presentation.profileImage}
            alt={presentation.actorName}
            size="xs"
            className="chat-message-actor-input-toggle__avatar-image"
            containerClassName="chat-message-actor-input-toggle__avatar"
          />
        ) : null}
        <span className="chat-message-actor-input-toggle__copy">
          <span className="chat-message-actor-input-toggle__label">{presentation.label}</span>
          <span aria-hidden="true" className="chat-message-actor-input-toggle__separator">•</span>
          <span className="chat-message-actor-input-toggle__actor">{presentation.actorName}</span>
        </span>
      </span>
      <span aria-hidden="true" className="chat-message-actor-input-toggle__rule" />
    </button>
  )

  if (!expanded) return toggle

  return (
    <div className="chat-message-actor-input-panel">
      {toggle}
      {children ? (
        <div className="chat-message-actor-input-panel__body">
          {children}
        </div>
      ) : null}
    </div>
  )
}
