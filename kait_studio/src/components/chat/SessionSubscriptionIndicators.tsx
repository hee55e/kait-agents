import clsx from 'clsx'
import { useMemo } from 'react'
import { shallow } from 'zustand/shallow'

import { useTranslation } from '../../locales'
import { resolveSemanticIconComponent, type IconOverrideMap } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'
import useStore from '../../stores/useStore'
import {
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  getSessionSubscriptionTone,
  type SessionSubscriptionSummary,
  type SessionSubscriptionTone,
} from './utils/sessionSubscriptions'

interface StoreState {
  texture: TextureMode
  iconOverrides: IconOverrideMap
}

export interface SessionSubscriptionIndicatorsProps {
  subscription: SessionSubscriptionSummary | null
  showStatusLabel?: boolean
  className?: string
  presentation?: 'default' | 'quiet'
}

function getToneClasses(tone: SessionSubscriptionTone): {
  dot: string
  quietDot: string
  badge: string
  text: string
} {
  switch (tone) {
    case 'info':
      return {
        dot: 'bg-sky-400 ring-2 ring-sky-500/20 animate-pulse',
        quietDot: 'bg-sky-400 animate-pulse',
        badge: 'bg-sky-500/10 text-sky-600 ring-1 ring-sky-500/15',
        text: 'text-sky-600',
      }
    case 'warning':
      return {
        dot: 'bg-amber-400 ring-2 ring-amber-500/20',
        quietDot: 'bg-amber-400',
        badge: 'bg-amber-500/10 text-amber-700 ring-1 ring-amber-500/15',
        text: 'text-amber-700',
      }
    case 'success':
      return {
        dot: 'bg-emerald-400 ring-2 ring-emerald-500/20',
        quietDot: 'bg-emerald-400',
        badge: 'bg-emerald-500/10 text-emerald-700 ring-1 ring-emerald-500/15',
        text: 'text-emerald-700',
      }
    case 'error':
      return {
        dot: 'bg-rose-500 ring-2 ring-rose-500/20',
        quietDot: 'bg-rose-500',
        badge: 'bg-rose-500/10 text-rose-600 ring-1 ring-rose-500/15',
        text: 'text-rose-600',
      }
    default:
      return {
        dot: 'bg-ide-muted/55 ring-2 ring-ide-border-subtle',
        quietDot: 'bg-ide-muted/55',
        badge: 'bg-[var(--accent-palette-surface-soft)] text-ide-muted ring-1 ring-[var(--accent-palette-border)]',
        text: 'text-ide-muted',
      }
  }
}

export default function SessionSubscriptionIndicators({
  subscription,
  showStatusLabel = true,
  className,
  presentation = 'default',
}: SessionSubscriptionIndicatorsProps) {
  const { t } = useTranslation()
  const { texture, iconOverrides } = useStore((state) => ({
    texture: (state as any).texture as TextureMode,
    iconOverrides: (state as any).iconOverrides as IconOverrideMap,
  }), shallow) as StoreState

  const icons = useMemo(() => ({
    trigger: resolveSemanticIconComponent('activity.subscription.trigger', texture, iconOverrides),
    delegation: resolveSemanticIconComponent('activity.subscription.delegation', texture, iconOverrides),
  }), [iconOverrides, texture])

  if (!subscription) return null

  const tone = getSessionSubscriptionTone(subscription.status)
  const toneClasses = getToneClasses(tone)
  const compact = !showStatusLabel
  const quiet = presentation === 'quiet'
  const sourceBadgeClasses = quiet
    ? 'text-ide-muted/80 opacity-90'
    : compact
      ? 'bg-[var(--accent-palette-surface-soft)] text-ide-muted ring-1 ring-ide-border-subtle opacity-85'
      : toneClasses.badge
  const statusLabel = t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[subscription.status])
  const sourceLabelKey = SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]
  const sourceLabel = sourceLabelKey ? t(sourceLabelKey) : null
  const sourceWithId = subscription.sourceKind === 'trigger'
    ? subscription.triggerId
    : subscription.sourceKind === 'delegation'
      ? subscription.delegationExecutionId
      : null
  const SourceIcon = subscription.sourceKind === 'trigger'
    ? icons.trigger
    : subscription.sourceKind === 'delegation'
      ? icons.delegation
      : null
  const sourceTitle = sourceLabel
    ? sourceWithId
      ? t('activityBar.subscriptions.sourceWithId', { source: sourceLabel, id: sourceWithId })
      : sourceLabel
    : null

  return (
    <div
      data-subscription-presentation={presentation}
      className={clsx('relative flex shrink-0 flex-col items-end', compact ? 'gap-0.5' : 'gap-1', className)}
    >
      <div className={clsx('flex items-center', compact ? 'gap-1.5' : 'gap-1.5')}>
        {SourceIcon && sourceTitle ? (
          <span
            className={clsx(
              'inline-flex items-center justify-center',
              quiet ? 'rounded-none shadow-none' : 'rounded-md',
              compact ? 'order-2 h-4 w-4' : 'h-5 w-5',
              sourceBadgeClasses
            )}
            title={sourceTitle}
            aria-label={sourceTitle}
          >
            <SourceIcon size={compact ? 9 : 11} />
          </span>
        ) : null}
        <span
          className={clsx(
            'relative inline-flex rounded-full',
            compact ? 'order-1 h-2.5 w-2.5' : 'h-2.5 w-2.5',
            quiet ? toneClasses.quietDot : toneClasses.dot,
          )}
          title={statusLabel}
          aria-label={statusLabel}
        >
          {subscription.notify ? (
            <span className={clsx(
              'absolute rounded-full bg-ide-accent animate-pulse ring-2 ring-ide-bg',
              compact ? '-right-0.5 -top-0.5 h-[5px] w-[5px]' : '-right-0.5 -top-0.5 h-1.5 w-1.5'
            )} />
          ) : null}
        </span>
      </div>
      {showStatusLabel ? (
        <span className={clsx('text-[10px] font-medium leading-none', toneClasses.text)}>
          {statusLabel}
        </span>
      ) : null}
    </div>
  )
}
