import { memo, useEffect } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { Trash2 } from 'lucide-react'

import { shallow } from 'zustand/shallow'

import { useTranslation } from '../../locales'
import useStore from '../../stores/useStore'

import AIIdentityAvatar from '../ui/AIIdentityAvatar'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import {
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  getSessionSubscriptionTone,
  type ActivityBarChatSubscriptionGroup,
  type SessionSubscriptionSummary,
  type SessionSubscriptionTone,
} from '../chat/utils/sessionSubscriptions'

interface MenuPosition {
  top: number
  left: number
}

export interface ActivityBarSubscriptionMenuProps {
  group: ActivityBarChatSubscriptionGroup | null
  position: MenuPosition | null
  onClose: () => void
  onOpenSubscription: (subscription: SessionSubscriptionSummary) => void
  onRemoveSubscription: (subscription: SessionSubscriptionSummary) => void
  onRemoveGroup: (group: ActivityBarChatSubscriptionGroup) => void
}

interface StoreState {
  aiInstances: Array<{
    ai_instance_id?: string
    name?: string
    profile_image_url?: string | null
    visual_identity?: unknown
  }>
}

function resolveSubscriptionProfileImageUrl(
  aiMeta: { profile_image_url?: string | null } | undefined,
  fallbackProfileImageUrl: string | null | undefined,
): string | null {
  if (aiMeta) {
    return toRenderableProfileImageUrl(aiMeta.profile_image_url)
  }
  return toRenderableProfileImageUrl(fallbackProfileImageUrl)
}

function getToneClasses(tone: SessionSubscriptionTone): {
  dot: string
  badge: string
  text: string
} {
  switch (tone) {
    case 'info':
      return {
        dot: 'bg-sky-400',
        badge: 'bg-sky-500/10 text-sky-600 ring-1 ring-sky-500/15',
        text: 'text-sky-600',
      }
    case 'warning':
      return {
        dot: 'bg-amber-400',
        badge: 'bg-amber-500/10 text-amber-700 ring-1 ring-amber-500/15',
        text: 'text-amber-700',
      }
    case 'success':
      return {
        dot: 'bg-emerald-400',
        badge: 'bg-emerald-500/10 text-emerald-700 ring-1 ring-emerald-500/15',
        text: 'text-emerald-700',
      }
    case 'error':
      return {
        dot: 'bg-rose-500',
        badge: 'bg-rose-500/10 text-rose-600 ring-1 ring-rose-500/15',
        text: 'text-rose-600',
      }
    default:
      return {
        dot: 'bg-ide-muted/55',
        badge: 'bg-ide-muted/10 text-ide-muted ring-1 ring-ide-border-subtle',
        text: 'text-ide-muted',
      }
  }
}

function formatSessionReference(subscription: SessionSubscriptionSummary, index: number, fallbackLabel: string): string {
  const sessionName = typeof subscription.sessionName === 'string' ? subscription.sessionName.trim() : ''
  if (sessionName) return sessionName

  return `${fallbackLabel} ${index + 1}`
}

function ActivityBarSubscriptionMenu({
  group,
  position,
  onClose,
  onOpenSubscription,
  onRemoveSubscription,
  onRemoveGroup,
}: ActivityBarSubscriptionMenuProps) {
  const { t } = useTranslation()
  const { aiInstances } = useStore((state) => ({
    aiInstances: (state as any).aiInstances || [],
  }), shallow) as StoreState

  useEffect(() => {
    if (!group || !position) return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose()
      }
    }

    const handleResize = () => onClose()

    window.addEventListener('keydown', handleKeyDown)
    window.addEventListener('resize', handleResize)

    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      window.removeEventListener('resize', handleResize)
    }
  }, [group, onClose, position])

  if (!group || !position) return null
  if (typeof document === 'undefined') return null

  const aiMeta = group.aiInstanceId
    ? aiInstances.find((ai) => ai.ai_instance_id === group.aiInstanceId)
    : undefined
  const displayName = (
    group.aiName ||
    (typeof aiMeta?.name === 'string' ? aiMeta.name : '') ||
    t('activityBar.subscriptions.defaultName')
  ).trim() || t('activityBar.subscriptions.defaultName')
  const countLabel = t('activityBar.subscriptions.menu.count', { count: group.sessionCount })
  const clearAllLabel = t('activityBar.subscriptions.menu.clearAll', { count: group.sessionCount })
  const fallbackSessionLabel = t('activityBar.subscriptions.menu.sessionFallback')
  const representativeSessionKey = group.dominant.sessionKey
  const profileImageUrl = resolveSubscriptionProfileImageUrl(aiMeta, group.profileImageUrl)

  return createPortal(
    <>
      <div
        className="fixed inset-0 z-portal-backdrop"
        onMouseDown={onClose}
        onContextMenu={(event) => {
          event.preventDefault()
          onClose()
        }}
      />
      <div
        className="fixed z-portal w-[280px] overflow-hidden rounded-2xl popup-surface"
        style={{
          top: `${position.top}px`,
          left: `${position.left}px`,
          maxHeight: 'min(340px, calc(100vh - 24px))',
        }}
        role="menu"
        aria-label={t('activityBar.subscriptions.menu.title', { aiName: displayName })}
        onMouseDown={(event) => event.stopPropagation()}
        onContextMenu={(event) => event.preventDefault()}
      >
        <div className="surface-chrome-header px-3 py-3">
          <div className="flex items-start gap-3">
            <div className="relative h-10 w-10 shrink-0 overflow-hidden rounded-2xl border border-ide-border/70">
              <AIIdentityAvatar
                ai={aiMeta}
                aiInstanceId={group.aiInstanceId}
                profileImageUrl={profileImageUrl}
                alt={displayName}
                decorative
                size={40}
                state={group.dominant.status === 'streaming' ? 'streaming' : 'idle'}
                imageShape="rounded"
              />
              {group.notify ? (
                <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-ide-accent animate-pulse ring-2 ring-ide-bg" />
              ) : null}
            </div>

            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-semibold text-ide-text">{displayName}</div>
              <div className="mt-1 text-[11px] text-ide-muted">{countLabel}</div>
            </div>

            <button
              type="button"
              onClick={() => onRemoveGroup(group)}
              className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-ide-border/70 text-ide-muted transition-colors hover:border-status-error/30 hover:bg-status-error/10 hover:text-status-error"
              aria-label={clearAllLabel}
              title={clearAllLabel}
            >
              <Trash2 size={14} />
            </button>
          </div>
        </div>

        <div className="max-h-[272px] overflow-y-auto p-2">
          <div className="flex flex-col gap-2">
            {group.subscriptions.map((subscription, index) => {
              const tone = getSessionSubscriptionTone(subscription.status)
              const toneClasses = getToneClasses(tone)
              const statusLabel = t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[subscription.status])
              const sourceLabelKey = SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]
              const sourceLabel = sourceLabelKey ? t(sourceLabelKey) : null
              const sessionReference = formatSessionReference(subscription, index, fallbackSessionLabel)
              const isRepresentative = subscription.sessionKey === representativeSessionKey
              const sourceDescription = sourceLabel
                ? t('activityBar.subscriptions.menu.sourceStatus', {
                    source: sourceLabel,
                    status: statusLabel,
                  })
                : statusLabel
              const rowRemoveLabel = t('activityBar.subscriptions.menu.removeOne', {
                reference: sessionReference,
              })

              return (
                <div
                  key={`${subscription.sessionKey}:${subscription.sessionId || 'none'}`}
                  className="interactive-row-surface flex items-center gap-2 rounded-2xl px-2.5 py-2"
                >
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => onOpenSubscription(subscription)}
                    className="flex min-w-0 flex-1 items-center gap-2 text-left"
                    title={sessionReference}
                  >
                    <span className={clsx('h-2.5 w-2.5 shrink-0 rounded-full', toneClasses.dot)} aria-hidden="true" />
                    <span className="min-w-0 flex-1">
                      <span className="flex min-w-0 items-center gap-1.5">
                        <span className="truncate text-[12px] font-medium text-ide-text">{sessionReference}</span>
                        {isRepresentative ? (
                          <span className="shrink-0 rounded-full border border-ide-border/70 px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-[0.08em] text-ide-muted">
                            {t('activityBar.subscriptions.menu.representative')}
                          </span>
                        ) : null}
                      </span>
                      <span className="mt-1 flex items-center gap-1.5 text-[10px] leading-none text-ide-muted">
                        {sourceLabel ? (
                          <span className={clsx('rounded-full px-1.5 py-0.5 font-medium', toneClasses.badge)}>
                            {sourceLabel}
                          </span>
                        ) : null}
                        <span className={clsx('truncate', toneClasses.text)}>{sourceDescription}</span>
                      </span>
                    </span>
                  </button>

                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => onRemoveSubscription(subscription)}
                    className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-ide-border/70 text-ide-muted transition-colors hover:border-status-error/30 hover:bg-status-error/10 hover:text-status-error"
                    aria-label={rowRemoveLabel}
                    title={rowRemoveLabel}
                  >
                    <Trash2 size={13} />
                  </button>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </>,
    document.body,
  )
}

export default memo(ActivityBarSubscriptionMenu)
