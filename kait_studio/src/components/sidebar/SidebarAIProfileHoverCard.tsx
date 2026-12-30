import { memo, type ReactNode } from 'react'
import { CheckCircle2, CircleDashed, Star } from 'lucide-react'
import clsx from 'clsx'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'

export interface SidebarAIProfileHoverCardProps {
  aiInstanceId: string
  name: string
  description?: string
  profileImage?: string
  categoryLabel?: string
  eyebrowLabel?: string
  selected?: boolean
  favorite?: boolean
  inactive?: boolean
  selectedLabel?: string
  favoriteLabel?: string
  inactiveLabel?: string
  fallbackDescription?: string
}

interface SidebarAIProfileHoverChip {
  key: string
  label: string
  tone: 'accent' | 'favorite' | 'neutral'
  icon?: ReactNode
}

function SidebarAIProfileHoverCard({
  aiInstanceId,
  name,
  description,
  profileImage,
  categoryLabel,
  eyebrowLabel,
  selected = false,
  favorite = false,
  inactive = false,
  selectedLabel,
  favoriteLabel,
  inactiveLabel,
  fallbackDescription,
}: SidebarAIProfileHoverCardProps) {
  const normalizedDescription = description?.trim()
  const resolvedDescription = normalizedDescription || fallbackDescription || ''
  const chips: SidebarAIProfileHoverChip[] = []

  if (selected && selectedLabel) {
    chips.push({
      key: 'selected',
      label: selectedLabel,
      tone: 'accent',
      icon: <CheckCircle2 size={11} aria-hidden="true" />,
    })
  }

  if (inactive && inactiveLabel) {
    chips.push({
      key: 'inactive',
      label: inactiveLabel,
      tone: 'neutral',
      icon: <CircleDashed size={11} aria-hidden="true" />,
    })
  }

  if (favorite && favoriteLabel) {
    chips.push({
      key: 'favorite',
      label: favoriteLabel,
      tone: 'favorite',
      icon: <Star size={11} fill="currentColor" aria-hidden="true" />,
    })
  }

  if (categoryLabel) {
    chips.push({
      key: 'category',
      label: categoryLabel,
      tone: 'neutral',
    })
  }

  return (
    <article className="sidebar-ai-hover-card" aria-label={name}>
      <div className="sidebar-ai-hover-card__header">
        <div className="sidebar-ai-hover-card__avatar" aria-hidden="true">
          <AIIdentityAvatar
            aiInstanceId={aiInstanceId}
            profileImageUrl={profileImage}
            alt={name}
            decorative
            size={40}
            inactive={inactive}
            imageShape="rounded"
          />
        </div>

        <div className="sidebar-ai-hover-card__identity">
          {eyebrowLabel && <div className="sidebar-ai-hover-card__eyebrow">{eyebrowLabel}</div>}
          <div className="sidebar-ai-hover-card__name">{name}</div>
        </div>
      </div>

      {resolvedDescription && (
        <p className={clsx(
          'sidebar-ai-hover-card__description',
          !normalizedDescription && 'sidebar-ai-hover-card__description--empty'
        )}>
          {resolvedDescription}
        </p>
      )}

      {chips.length > 0 && (
        <div className="sidebar-ai-hover-card__chips" aria-hidden="true">
          {chips.map((chip) => (
            <span
              key={chip.key}
              className={clsx(
                'sidebar-ai-hover-card__chip',
                `sidebar-ai-hover-card__chip--${chip.tone}`
              )}
            >
              {chip.icon}
              <span>{chip.label}</span>
            </span>
          ))}
        </div>
      )}
    </article>
  )
}

export default memo(SidebarAIProfileHoverCard)
