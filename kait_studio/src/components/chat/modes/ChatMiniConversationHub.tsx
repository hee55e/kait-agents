import clsx from 'clsx'
import { ChevronRight, Loader2, Maximize2, Menu, MoreHorizontal, Play, Plus, X, Zap } from 'lucide-react'
import { memo, useMemo, type CSSProperties, type RefObject, type ReactNode } from 'react'
import { shallow } from 'zustand/shallow'

import { useTranslation, type Locale } from '../../../locales'
import type { AIInstance } from '../../../api/aiCore.contract'
import useStore from '../../../stores/useStore'
import AIIdentityAvatar from '../../ui/AIIdentityAvatar'
import type { Session } from '../core/types'
import { resolveSessionDisplayMessageCount } from '../utils/sessionMessageCount'
import {
  getOrderedChatSubscriptions,
  resolveSessionAttentionSubscription,
  resolveSessionSubscription,
  useSessionSubscriptionIndex,
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  type SessionSubscriptionSummary,
} from '../utils/sessionSubscriptions'
import ChatMiniConversationFilters from './ChatMiniConversationFilters'
import ChatMiniConversationRow from './ChatMiniConversationRow'
import SessionGroupHeader from '../SessionGroupHeader'
import { useSessionGroupCollapse } from '../core/session/sessionGroupCollapse'

const TITLE_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

const SINGLE_LINE_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 1,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

export type ConversationHubScope = 'all' | 'active'

type SessionGroupId = 'pinned' | 'today' | 'recent' | 'older' | 'other'

interface SessionGroup {
  id: SessionGroupId
  sessions: Session[]
}

interface ActionTileProps {
  eyebrow: string
  title: string
  subtitle?: string | null
  icon: ReactNode
  onClick?: () => void
  disabled?: boolean
  compact?: boolean
  showIndicator?: boolean
  indicatorToneClass?: string
  liveToneClass?: string
  pulseLive?: boolean
}

export interface ChatMiniConversationHubProps {
  currentAI: AIInstance | null
  currentSession?: Session
  sessions: Session[]
  loading: boolean
  loadingMore?: boolean
  hasMore?: boolean
  onLoadMore?: () => void | Promise<void>
  scrollContainerRef: RefObject<HTMLDivElement | null>
  activeScope: ConversationHubScope
  onScopeChange: (scope: ConversationHubScope) => void
  onBack: () => void
  onNewConversation: () => void
  onSelectSession: (session: Session) => void
  onStartSessionRename: (session: Session) => void
  onCancelSessionRename: () => void
  onSubmitSessionRename: (sessionId: string, name: string) => void | Promise<void>
  onDeleteSession: (sessionId: string) => void | Promise<void>
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void | Promise<unknown>
  editingSessionId: string | null
  renamingSessionId: string | null
  onOpenTriggers?: () => void
  onOpenAIProfile?: () => void
  onOpenAIControls?: () => void
  onOpenSessionBrowse?: () => void
  onClose?: () => void
  showSizeCycle?: boolean
  sizeCycleLabel?: string
  sizeCycleIcon?: string
  onCycleSize?: () => void
  mobileFullscreen?: boolean
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function formatCategoryLabel(category: unknown): string | null {
  const normalized = normalizeText(category)
  if (!normalized) return null

  const leaf = normalized.split('.').pop() || normalized
  return leaf.replace(/[-_]+/g, ' ')
}

function buildInitials(name: string): string {
  const normalized = normalizeText(name)
  if (!normalized) return 'AI'

  const parts = normalized.split(/\s+/).filter(Boolean)
  if (parts.length === 1) {
    return parts[0].slice(0, 2).toUpperCase()
  }

  return parts
    .slice(0, 2)
    .map((part) => part.charAt(0).toUpperCase())
    .join('')
}

function getDateLocale(locale: Locale): string {
  return locale === 'en' ? 'en-US' : 'ko-KR'
}

function parseSessionDate(value: unknown): Date | null {
  const normalized = normalizeText(value)
  if (!normalized) return null
  const parsed = new Date(normalized)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

function resolveSessionDate(session: Session): Date | null {
  return parseSessionDate(session.updated_at) || parseSessionDate(session.created_at)
}

function formatRelativeSessionTime(locale: Locale, timestamp: Date | null, now: Date, fallbackNowLabel: string): string | null {
  if (!timestamp) return null

  const diffMs = timestamp.getTime() - now.getTime()
  const diffSeconds = Math.round(diffMs / 1000)
  const absSeconds = Math.abs(diffSeconds)

  if (absSeconds < 60) return fallbackNowLabel

  const rtf = new Intl.RelativeTimeFormat(getDateLocale(locale), {
    numeric: 'auto',
    style: 'short',
  })

  const absMinutes = Math.abs(diffSeconds / 60)
  if (absMinutes < 60) {
    return rtf.format(Math.round(diffSeconds / 60), 'minute')
  }

  const absHours = Math.abs(diffSeconds / (60 * 60))
  if (absHours < 24) {
    return rtf.format(Math.round(diffSeconds / (60 * 60)), 'hour')
  }

  const absDays = Math.abs(diffSeconds / (60 * 60 * 24))
  if (absDays < 7) {
    return rtf.format(Math.round(diffSeconds / (60 * 60 * 24)), 'day')
  }

  if (absDays < 30) {
    return rtf.format(Math.round(diffSeconds / (60 * 60 * 24 * 7)), 'week')
  }

  if (absDays < 365) {
    return rtf.format(Math.round(diffSeconds / (60 * 60 * 24 * 30)), 'month')
  }

  return rtf.format(Math.round(diffSeconds / (60 * 60 * 24 * 365)), 'year')
}

function formatAbsoluteSessionTime(locale: Locale, timestamp: Date | null): string | null {
  if (!timestamp) return null

  return new Intl.DateTimeFormat(getDateLocale(locale), {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(timestamp)
}

function isRuntimeActive(subscription: SessionSubscriptionSummary | null): boolean {
  return Boolean(
    subscription && (
      subscription.status === 'streaming' ||
      subscription.status === 'pending' ||
      subscription.status === 'hitl' ||
      subscription.status === 'error'
    )
  )
}

function compareSessions(left: Session, right: Session): number {
  const leftDate = resolveSessionDate(left)
  const rightDate = resolveSessionDate(right)

  if (leftDate && rightDate && leftDate.getTime() !== rightDate.getTime()) {
    return rightDate.getTime() - leftDate.getTime()
  }
  if (rightDate && !leftDate) return 1
  if (leftDate && !rightDate) return -1

  return (normalizeText(left.name) || left.session_id).localeCompare(normalizeText(right.name) || right.session_id)
}

function resolveSessionGroupId(timestamp: Date | null, now: Date): SessionGroupId {
  if (!timestamp) return 'other'

  const diffMs = now.getTime() - timestamp.getTime()
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24))

  if (diffDays <= 0) return 'today'
  if (diffDays < 7) return 'recent'
  return 'older'
}

function buildSessionGroups(params: {
  sessions: Session[]
  excludedSessionId: string
  now: Date
}): SessionGroup[] {
  const bucketed: Record<SessionGroupId, Session[]> = {
    pinned: [],
    today: [],
    recent: [],
    older: [],
    other: [],
  }

  params.sessions.forEach((session) => {
    if (params.excludedSessionId && session.session_id === params.excludedSessionId) return
    if (session.is_pinned) {
      bucketed.pinned.push(session)
      return
    }
    const groupId = resolveSessionGroupId(resolveSessionDate(session), params.now)
    bucketed[groupId].push(session)
  })

  return (['pinned', 'today', 'recent', 'older', 'other'] as const)
    .map((groupId) => ({
      id: groupId,
      sessions: bucketed[groupId].sort(compareSessions),
    }))
    .filter((group) => group.sessions.length > 0)
}

function getSessionGroupLabel(
  groupId: SessionGroupId,
  t: (key: 'chatMini.conversationHub.groups.pinned' | 'chatMini.conversationHub.groups.today' | 'chatMini.conversationHub.groups.recent' | 'chatMini.conversationHub.groups.older' | 'chatMini.conversationHub.groups.other') => string
): string {
  switch (groupId) {
    case 'pinned':
      return t('chatMini.conversationHub.groups.pinned')
    case 'today':
      return t('chatMini.conversationHub.groups.today')
    case 'recent':
      return t('chatMini.conversationHub.groups.recent')
    case 'older':
      return t('chatMini.conversationHub.groups.older')
    default:
      return t('chatMini.conversationHub.groups.other')
  }
}

interface SubscriptionVisualState {
  indicatorToneClass: string
  liveToneClass: string
  pulseLive: boolean
}

function getSubscriptionVisualState(subscription: SessionSubscriptionSummary | null): SubscriptionVisualState {
  if (!subscription) {
    return {
      indicatorToneClass: 'bg-[var(--accent-palette-surface-soft)] text-[var(--accent-palette-tag-fg)]',
      liveToneClass: 'bg-[var(--accent-palette-border)]',
      pulseLive: false,
    }
  }

  switch (subscription.status) {
    case 'streaming':
      return {
        indicatorToneClass: 'bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)]',
        liveToneClass: 'bg-[var(--accent-palette-tag-fg)]',
        pulseLive: true,
      }
    case 'pending':
    case 'hitl':
      return {
        indicatorToneClass: 'bg-status-warning/10 text-status-warning',
        liveToneClass: 'bg-status-warning',
        pulseLive: true,
      }
    case 'error':
      return {
        indicatorToneClass: 'bg-status-error/10 text-status-error',
        liveToneClass: 'bg-status-error',
        pulseLive: false,
      }
    case 'completed':
      return {
        indicatorToneClass: 'bg-[var(--accent-palette-support-a-muted)] text-[var(--accent-palette-tag-fg)]',
        liveToneClass: 'bg-[var(--accent-palette-tag-fg)]',
        pulseLive: false,
      }
    default:
      return {
        indicatorToneClass: 'bg-[var(--accent-palette-support-b-muted)] text-[var(--accent-palette-tag-fg)]',
        liveToneClass: 'bg-[var(--accent-palette-border)]',
        pulseLive: false,
      }
  }
}

function ActionTile({
  eyebrow,
  title,
  subtitle,
  icon,
  onClick,
  disabled = false,
  compact = false,
  showIndicator = false,
  indicatorToneClass = 'bg-[var(--accent-palette-surface-soft)] text-[var(--accent-palette-tag-fg)]',
  liveToneClass = 'bg-[var(--accent-palette-border)]',
  pulseLive = false,
}: ActionTileProps) {
  const interactive = Boolean(onClick) && !disabled

  return (
    <button
      type="button"
      onClick={interactive ? onClick : undefined}
      disabled={!interactive}
      className={clsx(
        'chat-mini-conversation-action-tile group flex min-w-[84px] shrink-0 flex-col items-center gap-2 rounded-[22px] px-3 py-2.5 text-center transition-colors',
        compact ? 'w-[92px]' : 'w-[108px]',
        interactive
          ? 'chat-mini-conversation-action-tile--interactive'
          : 'chat-mini-conversation-action-tile--disabled cursor-default opacity-75'
      )}
    >
      <span className={clsx('relative inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full', indicatorToneClass)}>
        {showIndicator ? (
          pulseLive ? (
            <span className={clsx('absolute -right-0.5 -top-0.5 flex h-2.5 w-2.5')}>
              <span className={clsx('absolute inset-0 rounded-full opacity-35 animate-ping', liveToneClass)} />
              <span className={clsx('relative h-2.5 w-2.5 rounded-full ring-2 ring-ide-bg', liveToneClass)} />
            </span>
          ) : (
            <span className={clsx('absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-ide-bg', liveToneClass)} />
          )
        ) : null}
        {icon}
      </span>

      <div className="min-w-0">
        <p className="text-[11px] font-semibold leading-4 text-ide-text" style={SINGLE_LINE_CLAMP_STYLE}>
          {title}
        </p>
        <p className="mt-0.5 text-[10px] font-medium leading-4 text-ide-muted" style={SINGLE_LINE_CLAMP_STYLE}>
          {eyebrow}
        </p>
        {subtitle ? (
          <p className="mt-1 text-[10px] leading-4" style={SINGLE_LINE_CLAMP_STYLE}>
            {subtitle}
          </p>
        ) : null}
      </div>
    </button>
  )
}

function ChatMiniConversationHub({
  currentAI,
  currentSession,
  sessions,
  loading,
  loadingMore = false,
  hasMore = false,
  onLoadMore,
  scrollContainerRef,
  activeScope,
  onScopeChange,
  onBack,
  onNewConversation,
  onSelectSession,
  onStartSessionRename,
  onCancelSessionRename,
  onSubmitSessionRename,
  onDeleteSession,
  onTogglePinSession,
  editingSessionId,
  renamingSessionId,
  onOpenTriggers,
  onOpenAIControls,
  onOpenSessionBrowse,
  onClose,
  showSizeCycle = false,
  sizeCycleLabel,
  sizeCycleIcon,
  onCycleSize,
  mobileFullscreen = false,
}: ChatMiniConversationHubProps) {
  const { t, locale } = useTranslation()
  const sessionSubscriptionIndex = useSessionSubscriptionIndex()
  const { chatSubscriptions, chatSubscriptionOrder } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
  }), shallow)
  const now = useMemo(() => new Date(), [sessions, currentSession?.session_id, activeScope])
  const { isGroupCollapsed, toggleGroup } = useSessionGroupCollapse()
  const aiDisplayName = normalizeText(currentAI?.name) || t('chatMini.conversationHub.row.aiFallback')
  const aiCategoryLabel = formatCategoryLabel(currentAI?.category) || t('chatMini.profileSheet.categoryFallback')

  const orderedSubscriptions = useMemo(
    () => getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions),
    [chatSubscriptionOrder, chatSubscriptions]
  )

  const currentSessionId = normalizeText(currentSession?.session_id)

  const currentAiOrderedSubscriptions = useMemo(() => {
    const currentAiId = normalizeText(currentAI?.ai_instance_id)
    const currentAiName = normalizeText(currentAI?.name).toLowerCase()
    if (!currentAiId && !currentAiName) return orderedSubscriptions

    return orderedSubscriptions.filter((subscription) => {
      const subscriptionAiId = normalizeText(subscription.aiInstanceId)
      const subscriptionAiName = normalizeText(subscription.aiName).toLowerCase()

      if (currentAiId && subscriptionAiId === currentAiId) return true
      if (currentAiName && subscriptionAiName === currentAiName) return true
      if (!subscriptionAiId && !subscriptionAiName) return true
      return false
    })
  }, [currentAI?.ai_instance_id, currentAI?.name, orderedSubscriptions])

  const activeRuntimeSubscriptions = useMemo(
    () => currentAiOrderedSubscriptions.filter((subscription) => isRuntimeActive(subscription)),
    [currentAiOrderedSubscriptions]
  )

  const mergedSessions = useMemo(() => {
    const sessionMap = new Map<string, Session>()

    if (currentSessionId && currentSession) {
      sessionMap.set(currentSessionId, {
        ...currentSession,
        session_id: currentSessionId,
      })
    }

    sessions.forEach((session) => {
      const sessionId = normalizeText(session?.session_id)
      if (!sessionId) return

      const previous = sessionMap.get(sessionId)
      sessionMap.set(sessionId, {
        ...previous,
        ...session,
        session_id: sessionId,
      })
    })

    currentAiOrderedSubscriptions.forEach((subscription) => {
      const rawSessionId = normalizeText(subscription.sessionId)
      const runtimeSessionKey = normalizeText(subscription.sessionKey)
      const displaySessionId = rawSessionId || (runtimeSessionKey ? `__runtime:${runtimeSessionKey}` : '')
      if (!displaySessionId) return

      const previous = sessionMap.get(displaySessionId)
      const fallbackUpdatedAt =
        typeof subscription.lastUpdatedAt === 'number' && Number.isFinite(subscription.lastUpdatedAt)
          ? new Date(subscription.lastUpdatedAt).toISOString()
          : undefined

      sessionMap.set(displaySessionId, {
        ...previous,
        session_id: displaySessionId,
        name: normalizeText(previous?.name) || normalizeText(subscription.sessionName) || previous?.name,
        updated_at: previous?.updated_at || fallbackUpdatedAt,
        __runtimeOnly: !rawSessionId,
        __runtimeSessionKey: runtimeSessionKey || undefined,
        __runtimeSessionId: rawSessionId || null,
      })
    })

    return Array.from(sessionMap.values()).sort(compareSessions)
  }, [currentAiOrderedSubscriptions, currentSession, currentSessionId, sessions])

  const activeSessionIds = useMemo(() => {
    const next = new Set<string>()

    activeRuntimeSubscriptions.forEach((subscription) => {
      const rawSessionId = normalizeText(subscription.sessionId)
      const runtimeSessionKey = normalizeText(subscription.sessionKey)
      const displaySessionId = rawSessionId || (runtimeSessionKey ? `__runtime:${runtimeSessionKey}` : '')
      if (!displaySessionId) return
      next.add(displaySessionId)
    })

    if (currentSessionId) {
      next.add(currentSessionId)
    }

    return next
  }, [activeRuntimeSubscriptions, currentSessionId])

  const scopeOptions = useMemo(() => ([
    {
      id: 'all' as ConversationHubScope,
      label: t('chatMini.conversationHub.scopes.all'),
      count: mergedSessions.length,
    },
    {
      id: 'active' as ConversationHubScope,
      label: t('chatMini.conversationHub.scopes.active'),
      count: activeRuntimeSubscriptions.length,
    },
  ]), [activeRuntimeSubscriptions.length, mergedSessions.length, t])

  const scopedSessions = useMemo(() => {
    if (activeScope === 'active') {
      return mergedSessions.filter((session) => activeSessionIds.has(session.session_id))
    }
    return mergedSessions
  }, [activeScope, activeSessionIds, mergedSessions])

  const focusSubscription = useMemo(() => {
    if (currentSessionId) {
      const currentSelectionSubscription = resolveSessionSubscription(
        sessionSubscriptionIndex,
        currentSessionId,
        currentSessionId,
        currentAI?.ai_instance_id || null
      )
      if (currentSelectionSubscription) return currentSelectionSubscription
    }

    return activeRuntimeSubscriptions[0] || currentAiOrderedSubscriptions[0] || null
  }, [activeRuntimeSubscriptions, currentAI?.ai_instance_id, currentSessionId, currentAiOrderedSubscriptions, sessionSubscriptionIndex])

  const focusSession = useMemo(() => {
    if (currentSessionId) {
      return mergedSessions.find((session) => session.session_id === currentSessionId) || currentSession
    }

    const focusSubscriptionSessionId = normalizeText(focusSubscription?.sessionId)
    const focusSubscriptionSessionKey = normalizeText(focusSubscription?.sessionKey)
    const focusDisplaySessionId = focusSubscriptionSessionId || (focusSubscriptionSessionKey ? `__runtime:${focusSubscriptionSessionKey}` : '')
    if (focusDisplaySessionId) {
      return mergedSessions.find((session) => session.session_id === focusDisplaySessionId) || {
        session_id: focusDisplaySessionId,
        name: normalizeText(focusSubscription?.sessionName) || undefined,
        updated_at:
          typeof focusSubscription?.lastUpdatedAt === 'number' && Number.isFinite(focusSubscription.lastUpdatedAt)
            ? new Date(focusSubscription.lastUpdatedAt).toISOString()
            : undefined,
        __runtimeOnly: !focusSubscriptionSessionId,
        __runtimeSessionKey: focusSubscriptionSessionKey || undefined,
        __runtimeSessionId: focusSubscriptionSessionId || null,
      }
    }

    return scopedSessions[0] || mergedSessions[0] || null
  }, [currentSession, currentSessionId, focusSubscription, mergedSessions, scopedSessions])

  const focusSessionDate = focusSession ? resolveSessionDate(focusSession) : null
  const focusRelativeTime = formatRelativeSessionTime(locale, focusSessionDate, now, t('chatMini.conversationHub.time.now'))
  const focusSubscriptionStatusLabel = focusSubscription
    ? t(SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[focusSubscription.status])
    : null
  const focusSubscriptionSourceKey =
    focusSubscription && (focusSubscription.sourceKind === 'trigger' || focusSubscription.sourceKind === 'delegation')
      ? SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[focusSubscription.sourceKind]
      : null
  const focusSubscriptionSourceLabel = focusSubscriptionSourceKey ? t(focusSubscriptionSourceKey) : null
  const focusIndicatorState = getSubscriptionVisualState(focusSubscription)

  const actionTiles: ActionTileProps[] = [
    {
      eyebrow: t('chatMini.conversationHub.tiles.continueEyebrow'),
      title: focusSession ? (normalizeText(focusSession.name) || t('chatMini.conversationHub.row.untitled')) : t('chatMini.conversationHub.tiles.continueEmpty'),
      subtitle: focusSession
        ? [focusRelativeTime, focusSubscriptionSourceLabel, focusSubscriptionStatusLabel].filter(Boolean).join(' · ') || t('chatMini.conversationHub.tiles.continueHint')
        : t('chatMini.conversationHub.tiles.continueEmptyHint'),
      icon: <Play size={16} />,
      onClick: focusSession ? () => onSelectSession(focusSession) : undefined,
      disabled: !focusSession,
      indicatorToneClass: focusIndicatorState.indicatorToneClass,
      liveToneClass: focusIndicatorState.liveToneClass,
      showIndicator: Boolean(focusSubscription),
      pulseLive: focusIndicatorState.pulseLive,
    },
    {
      eyebrow: t('header.newChat'),
      title: t('chatMini.conversationHub.tiles.newTitle'),
      subtitle: t('chatMini.conversationHub.tiles.newSubtitle'),
      icon: <Plus size={16} />,
      onClick: onNewConversation,
      compact: true,
    },
    {
      eyebrow: t('chatMini.conversationHub.tiles.triggerEyebrow'),
      title: t('chatMini.conversationHub.tiles.triggerTitle'),
      subtitle: t('chatMini.conversationHub.tiles.triggerSubtitle'),
      icon: <Zap size={16} />,
      onClick: onOpenTriggers,
      disabled: !onOpenTriggers,
      compact: true,
    },
  ]

  const listGroups = buildSessionGroups({
    sessions: scopedSessions,
    excludedSessionId: '',
    now,
  })

  const headerPaddingTop = mobileFullscreen ? 'calc(env(safe-area-inset-top) + 0.75rem)' : '0.75rem'
  const scrollPaddingBottom = mobileFullscreen ? 'calc(env(safe-area-inset-bottom) + 1rem)' : '1rem'

  return (
    <div className="chat-mini-conversation-hub absolute inset-0 flex flex-col bg-ide-bg">
      <div
        className="chat-mini-conversation-hub__header shrink-0 px-3 pb-3"
        style={{ paddingTop: headerPaddingTop }}
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-2.5">
            <button
              type="button"
              onClick={onBack}
              className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-full border text-ide-text transition-colors"
              aria-label={t('chatMini.conversationHub.actions.back')}
              title={t('chatMini.conversationHub.actions.back')}
            >
              <Menu size={18} />
            </button>

            <div className="min-w-0 pt-1">
              <h2 className="truncate text-base font-semibold text-ide-text">
                {t('header.conversations')}
              </h2>
              <p className="truncate text-xs text-ide-muted">
                {t('chatMini.conversationHub.headerSubtitle', { ai: aiDisplayName })}
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            {onOpenSessionBrowse ? (
              <button
                type="button"
                onClick={onOpenSessionBrowse}
                className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral inline-flex h-10 w-10 items-center justify-center rounded-full border text-ide-text transition-colors"
                aria-label={t('chat.sessionBrowse.expandAction')}
                title={t('chat.sessionBrowse.expandAction')}
              >
                <Maximize2 size={16} />
              </button>
            ) : null}

            {showSizeCycle && onCycleSize ? (
              <button
                type="button"
                onClick={onCycleSize}
                className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral inline-flex h-10 min-w-[2.5rem] items-center justify-center rounded-full border px-3 text-ide-text transition-colors"
                title={sizeCycleLabel || undefined}
                aria-label={sizeCycleLabel || undefined}
              >
                <span className="text-xs font-semibold text-ide-muted">{sizeCycleIcon || 'M'}</span>
              </button>
            ) : null}

            {onClose ? (
              <button
                type="button"
                onClick={onClose}
                className="chat-mini-ai-inline-action chat-mini-ai-inline-action--neutral inline-flex h-10 w-10 items-center justify-center rounded-full border text-ide-text transition-colors"
                aria-label={t('common.close')}
                title={t('common.close')}
              >
                <X size={17} />
              </button>
            ) : null}
          </div>
        </div>
      </div>

      <div ref={scrollContainerRef} className="flex-1 overflow-y-auto">
        <div className="space-y-3 px-3 pt-3" style={{ paddingBottom: scrollPaddingBottom }}>
          <button
            type="button"
            onClick={onOpenAIControls}
            disabled={!onOpenAIControls}
            aria-label={t('chatMini.aiControlSheet.title')}
            title={t('chatMini.aiControlSheet.title')}
            className={clsx(
              'chat-mini-conversation-ai-card w-full rounded-[26px] px-3.5 py-3 text-left transition-[background-color,transform,box-shadow]',
              onOpenAIControls
                ? 'hover:text-ide-text active:scale-[0.992]'
                : 'cursor-default opacity-90'
            )}
          >
            <div className="grid grid-cols-[auto_1fr_auto] items-start gap-3">
              <div className="shrink-0">
                {currentAI ? (
                  <AIIdentityAvatar
                    ai={currentAI}
                    alt={aiDisplayName}
                    decorative
                    size={44}
                    imageShape="rounded"
                  />
                ) : (
                  <div className="flex h-11 w-11 items-center justify-center rounded-[18px] bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)]">
                    <span className="text-xs font-semibold tracking-[0.08em]">{buildInitials(aiDisplayName)}</span>
                  </div>
                )}
              </div>

              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="chat-mini-ai-tag chat-mini-ai-tag--neutral inline-flex items-center rounded-full border px-2 py-1 text-[10px] font-semibold uppercase tracking-[0.14em] text-ide-muted">
                    {t('chatMini.conversationHub.contextEyebrow')}
                  </span>
                  <span className="chat-mini-ai-tag chat-mini-ai-tag--active inline-flex items-center rounded-full border px-2 py-1 text-[10px] font-medium leading-none text-ide-accent">
                    {aiCategoryLabel}
                  </span>
                </div>
                <h3 className="mt-1 truncate text-[15px] font-semibold text-ide-text">
                  {aiDisplayName}
                </h3>
                <p className="mt-1 text-xs leading-5 text-ide-muted" style={TITLE_CLAMP_STYLE}>
                  {t('chatMini.conversationHub.currentScope', { ai: aiDisplayName })}
                </p>
              </div>

              <div className="grid shrink-0 justify-items-end gap-1 text-right">
                <span className="chat-mini-ai-tag chat-mini-ai-tag--neutral inline-flex items-center justify-end rounded-full border px-2.5 py-1 text-[10px] font-medium leading-none text-ide-muted">
                  {t('chatMini.conversationHub.sessionCount', { count: mergedSessions.length })}
                </span>
                <span className="chat-mini-ai-tag border-[var(--accent-palette-tag-border)] bg-[var(--accent-palette-support-a-muted)] inline-flex items-center justify-end rounded-full border px-2.5 py-1 text-[10px] font-medium leading-none text-[var(--accent-palette-tag-fg)]">
                  {t('chatMini.conversationHub.activeCount', { count: activeSessionIds.size })}
                </span>
                <span className="inline-flex items-center gap-1 text-[11px] font-medium">
                  <span>{t('chatMini.aiControlSheet.title')}</span>
                  <ChevronRight size={14} />
                </span>
              </div>
            </div>
          </button>

          <section className="overflow-x-auto pb-1 [-ms-overflow-style:none] [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
            <div className="flex min-w-max gap-2.5">
              {actionTiles.map((item) => (
                <ActionTile
                  key={`${item.eyebrow}-${item.title}`}
                  {...item}
                />
              ))}
            </div>
          </section>

          <ChatMiniConversationFilters
            label={t('chatMini.conversationHub.scopeLabel')}
            options={scopeOptions}
            activeOptionId={activeScope}
            onChange={(nextScope) => onScopeChange(nextScope as ConversationHubScope)}
          />

          {loading && mergedSessions.length === 0 ? (
            <div className="rounded-[20px] px-4 py-8 text-center text-sm text-ide-muted">
              {t('common.loading')}
            </div>
          ) : listGroups.length > 0 ? (
            <div className="space-y-4">
              {listGroups.map((group) => {
                const expanded = !isGroupCollapsed(group.id)
                const bodyId = `chat-mini-session-group-${group.id}`
                return (
                  <section key={group.id} className="space-y-2">
                    <SessionGroupHeader
                      label={getSessionGroupLabel(group.id, t)}
                      count={group.sessions.length}
                      expanded={expanded}
                      onToggle={() => toggleGroup(group.id)}
                      bodyId={bodyId}
                      className="px-0.5"
                      labelClassName="text-[11px] font-semibold uppercase tracking-[0.14em] text-ide-muted"
                      countClassName="text-[11px] text-ide-muted"
                    />

                    {expanded ? (
                      <div id={bodyId} className="space-y-1.5">
                        {group.sessions.map((session) => {
                          const sessionDate = resolveSessionDate(session)
                          const sessionId = normalizeText(session.session_id)
                          const subscription = resolveSessionAttentionSubscription(
                            sessionSubscriptionIndex,
                            sessionId,
                            sessionId,
                            currentAI?.ai_instance_id || null
                          )
                          const preview = normalizeText(session.summary) || null
                          const displayMessageCount = resolveSessionDisplayMessageCount(session)
                          const messageCountLabel = displayMessageCount !== null
                            ? t('chatMini.conversationHub.row.messageCount', { count: displayMessageCount })
                            : null

                          return (
                            <ChatMiniConversationRow
                              key={session.session_id}
                              session={session}
                              ai={currentAI}
                              isCurrent={sessionId === currentSession?.session_id}
                              isRuntimeActive={isRuntimeActive(subscription)}
                              relativeTimeLabel={formatRelativeSessionTime(locale, sessionDate, now, t('chatMini.conversationHub.time.now'))}
                              absoluteTimeLabel={formatAbsoluteSessionTime(locale, sessionDate)}
                              preview={preview}
                              messageCountLabel={messageCountLabel}
                              subscription={subscription}
                              editing={editingSessionId === session.session_id}
                              renaming={renamingSessionId === session.session_id}
                              onSelect={onSelectSession}
                              onStartRename={onStartSessionRename}
                              onDelete={onDeleteSession}
                              onSubmitRename={onSubmitSessionRename}
                              onCancelRename={onCancelSessionRename}
                              onTogglePin={onTogglePinSession}
                            />
                          )
                        })}
                      </div>
                    ) : null}
                  </section>
                )
              })}
              {hasMore && onLoadMore && activeScope === 'all' ? (
                <button
                  type="button"
                  onClick={() => { void onLoadMore() }}
                  disabled={loadingMore}
                  className="w-full rounded-[20px] border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-4 py-3 text-sm font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)] disabled:cursor-wait disabled:opacity-70"
                >
                  <span className="inline-flex items-center justify-center gap-2">
                    {loadingMore ? (
                      <Loader2 size={15} className="animate-spin" />
                    ) : (
                      <MoreHorizontal size={15} />
                    )}
                    Load more conversations
                  </span>
                </button>
              ) : null}
            </div>
          ) : (
            <div className="rounded-[20px] px-4 py-8 text-center">
              <p className="text-sm font-semibold text-ide-text">
                {activeScope === 'active'
                  ? t('chatMini.conversationHub.emptyActiveTitle')
                  : t('chatMini.conversationHub.emptyTitle')}
              </p>
              <p className="mt-2 text-xs leading-5 text-ide-muted">
                {activeScope === 'active'
                  ? t('chatMini.conversationHub.emptyActiveDescription')
                  : t('chatMini.conversationHub.emptyDescription', { ai: aiDisplayName })}
              </p>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export default memo(ChatMiniConversationHub)
