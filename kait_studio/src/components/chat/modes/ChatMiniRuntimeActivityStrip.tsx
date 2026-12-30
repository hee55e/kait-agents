import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import clsx from 'clsx'
import { ChevronDown, ChevronUp, List, Radio, X } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import { useTranslation } from '../../../locales'
import useStore from '../../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { AIIdentityAvatar } from '../../ui/AIIdentityAvatar'
import {
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  getActivityBarChatSubscriptionGroups,
  getSessionSubscriptionTone,
  isSessionAttentionStatus,
  type ActivityBarChatSubscriptionGroup,
  type SessionSubscriptionSummary,
  type SessionSubscriptionTone,
} from '../utils/sessionSubscriptions'

const MAX_VISIBLE_RUNTIME_GROUPS = 4
export const COMPLETED_RUNTIME_RECEIPT_MS = 60_000

interface StoreState {
  chatSubscriptions: Record<string, unknown>
  chatSubscriptionOrder: string[]
  aiInstances: Array<{ ai_instance_id?: string; name?: string; profile_image_url?: string | null }>
  markChatSubscriptionSeen?: (sessionKey: string) => void
  requestChatSessionOpen?: (payload: {
    sessionKey: string
    sessionId?: string | null
    aiInstanceId?: string | null
    aiName?: string | null
    profileImageUrl?: string | null
  }) => void
  unsubscribeChatSession?: (sessionKey: string) => void
}

export interface ChatMiniRuntimeActivityStripProps {
  currentAIId?: string | null
  onOpenConversationList?: () => void
  className?: string
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function getToneClasses(tone: SessionSubscriptionTone): {
  dot: string
  ring: string
  chip: string
} {
  switch (tone) {
    case 'info':
      return {
        dot: 'bg-sky-400 animate-pulse',
        ring: 'ring-sky-500/25',
        chip: 'border-sky-500/20 bg-sky-500/10 text-sky-600',
      }
    case 'warning':
      return {
        dot: 'bg-amber-400',
        ring: 'ring-amber-500/25',
        chip: 'border-amber-500/20 bg-amber-500/10 text-amber-700',
      }
    case 'error':
      return {
        dot: 'bg-rose-500',
        ring: 'ring-rose-500/25',
        chip: 'border-rose-500/20 bg-rose-500/10 text-rose-600',
      }
    case 'success':
      return {
        dot: 'bg-emerald-400',
        ring: 'ring-emerald-500/25',
        chip: 'border-emerald-500/20 bg-emerald-500/10 text-emerald-700',
      }
    default:
      return {
        dot: 'bg-ide-muted/55',
        ring: 'ring-ide-border-subtle',
        chip: 'border-ide-border/60 bg-ide-bg/60 text-ide-muted',
      }
  }
}

function resolveGroupProfileImageUrl(
  group: ActivityBarChatSubscriptionGroup,
  aiMeta?: { profile_image_url?: string | null }
): string | null {
  return toRenderableProfileImageUrl(aiMeta?.profile_image_url || group.profileImageUrl || null)
}

function resolveGroupDisplayName(
  group: ActivityBarChatSubscriptionGroup,
  aiMeta: { name?: string | null } | undefined,
  fallbackName: string,
): string {
  return normalizeText(group.aiName) || normalizeText(aiMeta?.name) || fallbackName
}

export function isVisibleRuntimeGroup(
  group: ActivityBarChatSubscriptionGroup,
  now = Date.now(),
): boolean {
  return Boolean(
    group.notify ||
    group.subscriptions.some((subscription) => (
      isSessionAttentionStatus(subscription.status) ||
      (
        subscription.status === 'completed' &&
        now - subscription.lastUpdatedAt < COMPLETED_RUNTIME_RECEIPT_MS
      )
    ))
  )
}

function getTargetSession(subscription: SessionSubscriptionSummary): {
  sessionKey: string
  sessionId: string | null
} {
  const rawSessionKey = normalizeText(subscription.sessionKey)
  const rawSessionId = normalizeText(subscription.sessionId)
  const sessionKey = rawSessionKey || rawSessionId
  return {
    sessionKey,
    sessionId: rawSessionId || null,
  }
}

function ChatMiniRuntimeActivityStrip({
  currentAIId = null,
  onOpenConversationList,
  className,
}: ChatMiniRuntimeActivityStripProps) {
  const { t } = useTranslation()
  const [isExpanded, setIsExpanded] = useState(false)
  const [visibilityClock, setVisibilityClock] = useState(() => Date.now())
  const {
    chatSubscriptions,
    chatSubscriptionOrder,
    aiInstances,
    markChatSubscriptionSeen,
    requestChatSessionOpen,
    unsubscribeChatSession,
  } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
    aiInstances: ((state as any).aiInstances || []) as StoreState['aiInstances'],
    markChatSubscriptionSeen: (state as any).markChatSubscriptionSeen as StoreState['markChatSubscriptionSeen'],
    requestChatSessionOpen: (state as any).requestChatSessionOpen as StoreState['requestChatSessionOpen'],
    unsubscribeChatSession: (state as any).unsubscribeChatSession as StoreState['unsubscribeChatSession'],
  }), shallow) as StoreState

  const runtimeGroups = useMemo(() => (
    getActivityBarChatSubscriptionGroups(chatSubscriptionOrder, chatSubscriptions)
  ), [chatSubscriptionOrder, chatSubscriptions])

  const effectiveVisibilityClock = Math.max(
    visibilityClock,
    ...runtimeGroups.map((group) => group.lastUpdatedAt),
  )
  const activeGroups = useMemo(() => (
    runtimeGroups.filter((group) => isVisibleRuntimeGroup(group, effectiveVisibilityClock))
  ), [effectiveVisibilityClock, runtimeGroups])

  useEffect(() => {
    const now = Date.now()
    const nextCompletionExpiry = runtimeGroups
      .flatMap((group) => group.subscriptions)
      .filter((subscription) => subscription.status === 'completed')
      .map((subscription) => subscription.lastUpdatedAt + COMPLETED_RUNTIME_RECEIPT_MS)
      .filter((expiresAt) => expiresAt > now)
      .sort((left, right) => left - right)[0]

    if (!nextCompletionExpiry) return

    const timeoutId = window.setTimeout(() => {
      setVisibilityClock(Date.now())
    }, Math.max(250, nextCompletionExpiry - now + 50))

    return () => window.clearTimeout(timeoutId)
  }, [runtimeGroups, visibilityClock])

  const collapsedGroups = activeGroups.slice(0, MAX_VISIBLE_RUNTIME_GROUPS)
  const overflowCount = Math.max(0, activeGroups.length - collapsedGroups.length)
  const hasExpandedOverflow = isExpanded && overflowCount > 0
  const visibleGroups = hasExpandedOverflow ? activeGroups : collapsedGroups

  const defaultName = t('activityBar.subscriptions.defaultName')
  const removeLabel = t('activityBar.subscriptions.remove')
  const activityLabel = t('chatMini.runtimeActivity.ariaLabel')
  const overflowLabel = overflowCount > 0
    ? t('chatMini.runtimeActivity.overflowLabel', { count: overflowCount })
    : ''
  const collapseLabel = t('chatMini.runtimeActivity.collapseLabel')
  const conversationListLabel = t('chatMini.runtimeActivity.openConversationList')

  const handleOpenGroup = useCallback((group: ActivityBarChatSubscriptionGroup) => {
    const subscription = group.dominant
    const target = getTargetSession(subscription)
    if (!target.sessionKey) return

    markChatSubscriptionSeen?.(target.sessionKey)
    requestChatSessionOpen?.({
      sessionKey: target.sessionKey,
      sessionId: target.sessionId,
      aiInstanceId: normalizeText(subscription.aiInstanceId) || group.aiInstanceId || null,
      aiName: normalizeText(subscription.aiName) || group.aiName || null,
      profileImageUrl: normalizeText(subscription.profileImageUrl) || group.profileImageUrl || null,
    })
  }, [markChatSubscriptionSeen, requestChatSessionOpen])

  const handleDismissGroup = useCallback((group: ActivityBarChatSubscriptionGroup) => {
    if (!unsubscribeChatSession) return
    group.subscriptions.forEach((subscription) => {
      const sessionKey = normalizeText(subscription.sessionKey)
      if (sessionKey) unsubscribeChatSession(sessionKey)
    })
  }, [unsubscribeChatSession])

  if (activeGroups.length === 0) return null

  return (
    <section
      className={clsx(
        'chat-mini-runtime-activity-strip flex shrink-0 items-start gap-1.5 overflow-hidden rounded-2xl px-2 py-1.5 text-ide-text',
        className,
      )}
      aria-label={activityLabel}
      aria-live="polite"
      data-testid="chat-mini-runtime-activity-strip"
    >
      <div className="chat-mini-runtime-activity-strip__beacon flex h-8 w-8 shrink-0 items-center justify-center rounded-xl text-ide-accent" aria-hidden="true">
        <Radio size={13} />
      </div>

      <div className={clsx(
        'flex min-w-0 flex-1 items-center gap-1.5 scrollbar-thin',
        isExpanded
          ? 'max-h-28 flex-wrap overflow-y-auto pr-0.5'
          : 'overflow-x-auto',
      )}>
        {visibleGroups.map((group) => {
          const aiMeta = group.aiInstanceId
            ? aiInstances.find((ai) => ai.ai_instance_id === group.aiInstanceId)
            : undefined
          const displayName = resolveGroupDisplayName(group, aiMeta, defaultName)
          const profileImageUrl = resolveGroupProfileImageUrl(group, aiMeta)
          const tone = getSessionSubscriptionTone(group.dominant.status)
          const toneClasses = getToneClasses(tone)
          const statusLabel = t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[group.dominant.status])
          const sourceLabelKey = SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[group.dominant.sourceKind]
          const sourceLabel = sourceLabelKey ? t(sourceLabelKey) : ''
          const isCurrent = Boolean(currentAIId && group.aiInstanceId && currentAIId === group.aiInstanceId)
          const sessionCountLabel = group.sessionCount > 1
            ? t('chatMini.runtimeActivity.sessionCount', { count: group.sessionCount })
            : null
          const titleParts = [displayName, statusLabel]
          if (sourceLabel) titleParts.push(sourceLabel)
          if (sessionCountLabel) {
            titleParts.push(t('activityBar.subscriptions.menu.count', { count: group.sessionCount }))
          }
          const title = titleParts.join(' · ')

          return (
            <div key={group.profileKey} className="group/runtime relative flex shrink-0 items-center">
              <button
                type="button"
                onClick={() => handleOpenGroup(group)}
                className={clsx(
                  'inline-flex h-8 max-w-[124px] items-center gap-1.5 rounded-full border px-1.5 pr-2 text-left transition-colors duration-150 focus:outline-none focus-visible:ring-2',
                  isCurrent
                    ? 'border-ide-accent/35 text-ide-text'
                    : 'border-ide-border/60 bg-[var(--color-mantle)] text-ide-muted hover:text-ide-text',
                )}
                title={title}
                aria-label={title}
              >
                <span className="relative flex h-6 w-6 shrink-0 items-center justify-center overflow-visible rounded-xl border border-ide-border/50 bg-[var(--color-base)] text-[10px] font-semibold text-ide-text">
                  <AIIdentityAvatar
                    ai={aiMeta}
                    aiInstanceId={group.aiInstanceId}
                    profileImageUrl={profileImageUrl}
                    alt={displayName}
                    decorative
                    size={24}
                    imageShape="rounded"
                  />
                  <span
                    className={clsx(
                      'absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-[color:var(--color-base)]',
                      toneClasses.dot,
                      toneClasses.ring,
                    )}
                    aria-hidden="true"
                  />
                  {group.notify ? (
                    <span className="absolute -left-0.5 -top-0.5 h-2 w-2 rounded-full bg-ide-accent ring-2 ring-[color:var(--color-base)] animate-pulse" aria-hidden="true" />
                  ) : null}
                </span>
                <span className="min-w-0">
                  <span className="block truncate text-[11px] font-medium leading-3">{displayName}</span>
                  <span className={clsx('mt-0.5 block truncate rounded-full border px-1.5 py-0.5 text-[9px] font-semibold uppercase leading-none tracking-[0.08em]', toneClasses.chip)}>
                    {sourceLabel ? `${sourceLabel} · ${statusLabel}` : statusLabel}
                  </span>
                </span>
                {sessionCountLabel ? (
                  <span className="ml-0.5 inline-flex shrink-0 justify-center whitespace-nowrap rounded-full border border-ide-border/70 bg-[var(--color-base)] px-1.5 text-[9px] font-semibold text-ide-text">
                    {sessionCountLabel}
                  </span>
                ) : null}
              </button>

              {unsubscribeChatSession ? (
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation()
                    handleDismissGroup(group)
                  }}
                  className="absolute -right-1 -top-1 inline-flex h-4 w-4 items-center justify-center rounded-full border border-ide-border/70 bg-[var(--color-base)] text-ide-muted opacity-0 transition-opacity hover:text-status-error focus:opacity-100 group-hover/runtime:opacity-100"
                  aria-label={removeLabel}
                  title={removeLabel}
                >
                  <X size={9} />
                </button>
              ) : null}
            </div>
          )
        })}

        {overflowCount > 0 ? (
          <button
            type="button"
            onClick={() => setIsExpanded((expanded) => !expanded)}
            className="inline-flex h-8 shrink-0 items-center justify-center gap-1 rounded-full border px-2.5 text-[11px] font-semibold text-ide-accent transition-colors hover:border-ide-accent/45 focus:outline-none focus-visible:ring-2"
            aria-expanded={hasExpandedOverflow}
            aria-label={hasExpandedOverflow ? collapseLabel : overflowLabel}
            title={hasExpandedOverflow ? collapseLabel : overflowLabel}
          >
            {hasExpandedOverflow ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
            <span>{hasExpandedOverflow ? collapseLabel : `+${overflowCount}`}</span>
          </button>
        ) : null}

        {hasExpandedOverflow && onOpenConversationList ? (
          <button
            type="button"
            onClick={onOpenConversationList}
            className="inline-flex h-8 shrink-0 items-center justify-center gap-1 rounded-full border border-ide-border/60 bg-[var(--color-mantle)] px-2.5 text-[11px] font-medium text-ide-muted transition-colors hover:text-ide-text focus:outline-none focus-visible:ring-2"
            aria-label={conversationListLabel}
            title={conversationListLabel}
          >
            <List size={12} />
            <span>{conversationListLabel}</span>
          </button>
        ) : null}
      </div>
    </section>
  )
}

export default memo(ChatMiniRuntimeActivityStrip)
