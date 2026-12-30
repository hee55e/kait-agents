import clsx from 'clsx'
import {
  Activity,
  Clock3,
  History,
  Loader2,
  MessageSquare,
  MoreHorizontal,
  Pencil,
  Pin,
  PinOff,
  Plus,
  Search,
  Trash2,
} from 'lucide-react'
import { memo, useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'
import { shallow } from 'zustand/shallow'

import { useTranslation, type Locale, type TranslationKey } from '../../locales'
import useStore from '../../stores/useStore'
import { Modal, ModalBody, ModalFooter, ModalHeader } from '../ui'
import type { Session } from './core/types'
import SessionNameEditor from './SessionNameEditor'
import SessionGroupHeader from './SessionGroupHeader'
import { useSessionGroupCollapse } from './core/session/sessionGroupCollapse'
import SessionSubscriptionIndicators from './SessionSubscriptionIndicators'
import { resolveSessionDisplayMessageCount } from './utils/sessionMessageCount'
import {
  buildSessionSubscriptionIndex,
  getOrderedChatSubscriptions,
  resolveSessionAttentionSubscription,
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  type SessionSubscriptionSummary,
} from './utils/sessionSubscriptions'

export type SessionBrowseScope = 'all' | 'active'

type SessionGroupId = 'pinned' | 'today' | 'recent' | 'older' | 'other'

interface SessionGroup {
  id: SessionGroupId
  sessions: Session[]
}

interface SessionRuntimeMetadata {
  __runtimeOnly?: boolean
  __runtimeSessionKey?: string
  __runtimeSessionId?: string | null
}

export interface SessionRuntimeOpenPayload {
  sessionKey: string
  sessionId?: string | null
  aiInstanceId?: string | null
  aiName?: string | null
  profileImageUrl?: string | null
}

export interface SessionBrowseAIContext {
  ai_instance_id?: string | null
  name?: unknown
  category?: unknown
  profile_image_url?: unknown
}

export interface SessionBrowseModalProps {
  open: boolean
  onClose: () => void
  sessions: Session[]
  currentSession?: Session | null
  currentAI?: SessionBrowseAIContext | null
  loadingSessions?: boolean
  loadingMoreSessions?: boolean
  hasMoreSessions?: boolean
  onLoadMoreSessions?: () => void | Promise<void>
  onSelectSession: (session: Session) => void | Promise<void>
  onNewSession: () => void
  onDeleteSession?: (sessionId: string) => void | Promise<void>
  onRenameSession?: (sessionId: string, name: string) => void | Promise<Session | null>
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void | Promise<unknown>
  onOpenRuntimeSession?: (payload: SessionRuntimeOpenPayload) => void
  initialScope?: SessionBrowseScope
}

const TITLE_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

const PREVIEW_CLAMP_STYLE: CSSProperties = {
  display: '-webkit-box',
  WebkitLineClamp: 2,
  WebkitBoxOrient: 'vertical',
  overflow: 'hidden',
}

const SESSION_CARD_CONTAIN_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  containIntrinsicSize: '148px',
}

const SESSION_BROWSE_INITIAL_RENDER_LIMIT = 60
const SESSION_BROWSE_RENDER_INCREMENT = 60

const GROUP_LABEL_KEYS: Record<SessionGroupId, TranslationKey> = {
  pinned: 'chatMini.conversationHub.groups.pinned',
  today: 'chatMini.conversationHub.groups.today',
  recent: 'chatMini.conversationHub.groups.recent',
  older: 'chatMini.conversationHub.groups.older',
  other: 'chatMini.conversationHub.groups.other',
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function getDateLocale(locale: Locale): string {
  return locale === 'en' ? 'en-US' : 'ko-KR'
}

function formatCategoryLabel(category: unknown): string | null {
  const normalized = normalizeText(category)
  if (!normalized) return null
  const leaf = normalized.split('.').pop() || normalized
  return leaf.replace(/[-_]+/g, ' ')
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

function formatRelativeSessionTime(
  formatter: Intl.RelativeTimeFormat,
  timestamp: Date | null,
  now: Date,
  fallbackNowLabel: string
): string | null {
  if (!timestamp) return null

  const diffMs = timestamp.getTime() - now.getTime()
  const diffSeconds = Math.round(diffMs / 1000)
  const absSeconds = Math.abs(diffSeconds)

  if (absSeconds < 60) return fallbackNowLabel

  const absMinutes = Math.abs(diffSeconds / 60)
  if (absMinutes < 60) return formatter.format(Math.round(diffSeconds / 60), 'minute')

  const absHours = Math.abs(diffSeconds / (60 * 60))
  if (absHours < 24) return formatter.format(Math.round(diffSeconds / (60 * 60)), 'hour')

  const absDays = Math.abs(diffSeconds / (60 * 60 * 24))
  if (absDays < 7) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24)), 'day')

  if (absDays < 30) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 7)), 'week')
  if (absDays < 365) return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 30)), 'month')
  return formatter.format(Math.round(diffSeconds / (60 * 60 * 24 * 365)), 'year')
}

function formatAbsoluteSessionTime(formatter: Intl.DateTimeFormat, timestamp: Date | null): string | null {
  if (!timestamp) return null
  return formatter.format(timestamp)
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

function buildSessionGroups(sessions: Session[], now: Date): SessionGroup[] {
  const bucketed: Record<SessionGroupId, Session[]> = {
    pinned: [],
    today: [],
    recent: [],
    older: [],
    other: [],
  }

  sessions.forEach((session) => {
    if (session.is_pinned) {
      bucketed.pinned.push(session)
      return
    }
    const groupId = resolveSessionGroupId(resolveSessionDate(session), now)
    bucketed[groupId].push(session)
  })

  return (['pinned', 'today', 'recent', 'older', 'other'] as const)
    .map((groupId) => ({
      id: groupId,
      sessions: bucketed[groupId].sort(compareSessions),
    }))
    .filter((group) => group.sessions.length > 0)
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

function isRuntimeOnlySession(session: Session): boolean {
  return Boolean((session as SessionRuntimeMetadata).__runtimeOnly)
}

function getRuntimeSessionKey(session: Session): string {
  return normalizeText((session as SessionRuntimeMetadata).__runtimeSessionKey)
}

function getRuntimeSessionId(session: Session): string | null {
  const runtimeSessionId = normalizeText((session as SessionRuntimeMetadata).__runtimeSessionId)
  return runtimeSessionId || null
}

function sessionMatchesQuery(session: Session, query: string, aiCategoryLabel: string | null): boolean {
  if (!query) return true
  const haystack = [
    session.name,
    session.summary,
    session.session_id,
    session.ai_instance_id,
    aiCategoryLabel,
  ]
    .map((value) => normalizeText(value).toLowerCase())
    .filter(Boolean)
    .join(' ')
  return haystack.includes(query)
}

function getSessionDisplayId(sessionId: string): string {
  if (!sessionId) return ''
  if (sessionId.startsWith('__runtime:')) return sessionId.replace('__runtime:', '')
  return sessionId
}

function buildRuntimeOpenPayload(
  session: Session,
  currentAI: SessionBrowseModalProps['currentAI']
): SessionRuntimeOpenPayload | null {
  const sessionKey = getRuntimeSessionKey(session)
  if (!sessionKey) return null
  return {
    sessionKey,
    sessionId: getRuntimeSessionId(session),
    aiInstanceId: normalizeText(currentAI?.ai_instance_id) || null,
    aiName: normalizeText(currentAI?.name) || null,
    profileImageUrl: normalizeText(currentAI?.profile_image_url) || null,
  }
}

function SessionBrowseModalContent({
  onClose,
  sessions,
  currentSession,
  currentAI,
  loadingSessions = false,
  loadingMoreSessions = false,
  hasMoreSessions = false,
  onLoadMoreSessions,
  onSelectSession,
  onNewSession,
  onDeleteSession,
  onRenameSession,
  onTogglePinSession,
  onOpenRuntimeSession,
  initialScope = 'all',
}: SessionBrowseModalProps) {
  const { t, locale } = useTranslation()
  const [query, setQuery] = useState('')
  const { isGroupCollapsed, toggleGroup } = useSessionGroupCollapse()
  const [activeScope, setActiveScope] = useState<SessionBrowseScope>(initialScope)
  const [visibleSessionLimit, setVisibleSessionLimit] = useState(SESSION_BROWSE_INITIAL_RENDER_LIMIT)
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null)
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null)
  const { chatSubscriptions, chatSubscriptionOrder } = useStore((state) => ({
    chatSubscriptions: ((state as any).chatSubscriptions || {}) as Record<string, unknown>,
    chatSubscriptionOrder: ((state as any).chatSubscriptionOrder || []) as string[],
  }), shallow)

  const now = useMemo(() => new Date(), [sessions, currentSession?.session_id, activeScope])
  const relativeTimeFormatter = useMemo(() => new Intl.RelativeTimeFormat(getDateLocale(locale), {
    numeric: 'auto',
    style: 'short',
  }), [locale])
  const absoluteTimeFormatter = useMemo(() => new Intl.DateTimeFormat(getDateLocale(locale), {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }), [locale])
  const aiDisplayName = normalizeText(currentAI?.name) || t('chatMini.conversationHub.row.aiFallback')
  const aiCategoryLabel = formatCategoryLabel(currentAI?.category)
  const currentAIId = normalizeText(currentAI?.ai_instance_id)
  const currentAIName = normalizeText(currentAI?.name).toLowerCase()

  const orderedSubscriptions = useMemo(
    () => getOrderedChatSubscriptions(chatSubscriptionOrder, chatSubscriptions),
    [chatSubscriptionOrder, chatSubscriptions]
  )

  const sessionSubscriptionIndex = useMemo(
    () => buildSessionSubscriptionIndex(orderedSubscriptions),
    [orderedSubscriptions]
  )

  const currentAiOrderedSubscriptions = useMemo(() => {
    if (!currentAIId && !currentAIName) return orderedSubscriptions

    return orderedSubscriptions.filter((subscription) => {
      const subscriptionAiId = normalizeText(subscription.aiInstanceId)
      const subscriptionAiName = normalizeText(subscription.aiName).toLowerCase()
      if (currentAIId && subscriptionAiId === currentAIId) return true
      if (currentAIName && subscriptionAiName === currentAIName) return true
      if (!subscriptionAiId && !subscriptionAiName) return true
      return false
    })
  }, [currentAIId, currentAIName, orderedSubscriptions])

  const activeRuntimeSubscriptions = useMemo(
    () => currentAiOrderedSubscriptions.filter((subscription) => isRuntimeActive(subscription)),
    [currentAiOrderedSubscriptions]
  )

  const mergedSessions = useMemo(() => {
    const sessionMap = new Map<string, Session>()
    const currentSessionId = normalizeText(currentSession?.session_id)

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
        ai_instance_id: previous?.ai_instance_id || subscription.aiInstanceId || undefined,
        __runtimeOnly: !rawSessionId,
        __runtimeSessionKey: runtimeSessionKey || undefined,
        __runtimeSessionId: rawSessionId || null,
      })
    })

    return Array.from(sessionMap.values()).sort(compareSessions)
  }, [currentAiOrderedSubscriptions, currentSession, sessions])

  const activeSessionIds = useMemo(() => {
    const next = new Set<string>()
    activeRuntimeSubscriptions.forEach((subscription) => {
      const rawSessionId = normalizeText(subscription.sessionId)
      const runtimeSessionKey = normalizeText(subscription.sessionKey)
      const displaySessionId = rawSessionId || (runtimeSessionKey ? `__runtime:${runtimeSessionKey}` : '')
      if (displaySessionId) next.add(displaySessionId)
    })
    const currentSessionId = normalizeText(currentSession?.session_id)
    if (currentSessionId) next.add(currentSessionId)
    return next
  }, [activeRuntimeSubscriptions, currentSession?.session_id])

  const normalizedQuery = query.trim().toLowerCase()

  useEffect(() => {
    setVisibleSessionLimit(SESSION_BROWSE_INITIAL_RENDER_LIMIT)
  }, [activeScope, normalizedQuery])

  const scopedSessions = useMemo(() => {
    const scopeFiltered = activeScope === 'active'
      ? mergedSessions.filter((session) => activeSessionIds.has(session.session_id))
      : mergedSessions
    return scopeFiltered.filter((session) => sessionMatchesQuery(session, normalizedQuery, aiCategoryLabel))
  }, [activeScope, activeSessionIds, aiCategoryLabel, mergedSessions, normalizedQuery])

  const visibleSessions = useMemo(
    () => scopedSessions.slice(0, visibleSessionLimit),
    [scopedSessions, visibleSessionLimit]
  )
  const hiddenLoadedSessionCount = Math.max(0, scopedSessions.length - visibleSessions.length)

  const listGroups = useMemo(() => buildSessionGroups(visibleSessions, now), [now, visibleSessions])

  const handleNewSession = useCallback(() => {
    onClose()
    onNewSession()
  }, [onClose, onNewSession])

  const handleSelectSession = useCallback((session: Session) => {
    const runtimePayload = buildRuntimeOpenPayload(session, currentAI)
    onClose()
    if (runtimePayload && onOpenRuntimeSession) {
      onOpenRuntimeSession(runtimePayload)
      return
    }
    if (isRuntimeOnlySession(session)) return
    void onSelectSession(session)
  }, [currentAI, onClose, onOpenRuntimeSession, onSelectSession])

  const handleSubmitRename = useCallback(async (sessionId: string, nextName: string) => {
    const trimmedName = normalizeText(nextName)
    if (!trimmedName || !onRenameSession || renamingSessionId === sessionId) return
    setRenamingSessionId(sessionId)
    try {
      await onRenameSession(sessionId, trimmedName)
      setEditingSessionId(null)
    } finally {
      setRenamingSessionId(null)
    }
  }, [onRenameSession, renamingSessionId])

  const handleDeleteSession = useCallback((sessionId: string) => {
    void onDeleteSession?.(sessionId)
  }, [onDeleteSession])

  const handleShowMoreLoadedSessions = useCallback(() => {
    setVisibleSessionLimit((currentLimit) => Math.min(
      currentLimit + SESSION_BROWSE_RENDER_INCREMENT,
      scopedSessions.length
    ))
  }, [scopedSessions.length])

  const totalCountLabel = t('chatMini.conversationHub.sessionCount', { count: mergedSessions.length })
  const activeCountLabel = t('chatMini.conversationHub.activeCount', { count: activeSessionIds.size })

  return (
    <>
      <ModalHeader
        title={t('chat.sessionBrowse.title')}
        subtitle={t('chat.sessionBrowse.subtitle', { count: mergedSessions.length, ai: aiDisplayName })}
        icon={<History size={18} />}
        onClose={onClose}
      />

      <ModalBody className="flex flex-col gap-4 overflow-hidden">
        <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-center">
          <div className="relative min-w-0">
            <Search size={15} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t('chat.sessionBrowse.searchPlaceholder')}
              className="h-11 w-full rounded-2xl border border-ide-border pl-9 pr-3 text-sm text-ide-text outline-none transition-colors placeholder:text-ide-muted focus:border-[var(--control-border-active)] focus:bg-ide-bg"
            />
          </div>

          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-2 rounded-full border border-ide-border/70 bg-ide-panel px-3 py-2 text-xs font-medium text-ide-muted">
              <MessageSquare size={13} />
              {totalCountLabel}
            </span>
            <span className="inline-flex items-center gap-2 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-3 py-2 text-xs font-semibold text-[var(--accent-palette-tag-fg)]">
              <Activity size={13} />
              {activeCountLabel}
            </span>
            <button
              type="button"
              onClick={handleNewSession}
              className="inline-flex h-10 items-center gap-2 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface)] px-3 text-xs font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)]"
            >
              <Plus size={14} />
              {t('header.newChat')}
            </button>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-2 rounded-2xl border border-ide-border/70 p-1">
          {([
            { id: 'all' as const, label: t('chatMini.conversationHub.scopes.all'), count: mergedSessions.length },
            { id: 'active' as const, label: t('chatMini.conversationHub.scopes.active'), count: activeSessionIds.size },
          ]).map((scope) => (
            <button
              key={scope.id}
              type="button"
              onClick={() => setActiveScope(scope.id)}
              className={clsx(
                'inline-flex flex-1 items-center justify-center gap-2 rounded-xl px-3 py-2 text-xs font-semibold transition-colors',
                activeScope === scope.id
                  ? 'bg-ide-bg text-ide-text'
                  : 'text-ide-muted hover:text-ide-text'
              )}
            >
              <span>{scope.label}</span>
              <span className="rounded-full bg-ide-panel px-1.5 py-0.5 text-[10px] text-ide-muted">{scope.count}</span>
            </button>
          ))}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto pr-1">
          {loadingSessions && mergedSessions.length === 0 ? (
            <div className="flex h-full min-h-[220px] items-center justify-center gap-2 text-sm text-ide-muted">
              <Loader2 size={17} className="animate-spin" />
              {t('common.loading')}
            </div>
          ) : listGroups.length > 0 ? (
            <div className="space-y-5 pb-2">
              {listGroups.map((group) => {
                const expanded = Boolean(normalizedQuery) || !isGroupCollapsed(group.id)
                const bodyId = `session-browse-group-${group.id}`
                return (
                  <section key={group.id} className="space-y-2.5">
                    <SessionGroupHeader
                      label={t(GROUP_LABEL_KEYS[group.id])}
                      count={group.sessions.length}
                      expanded={expanded}
                      onToggle={normalizedQuery ? undefined : () => toggleGroup(group.id)}
                      bodyId={bodyId}
                      className="px-1"
                      labelClassName="text-[11px] font-semibold uppercase tracking-[0.16em] text-ide-muted"
                      countClassName="text-[11px] text-ide-muted"
                    />

                    {expanded ? (
                    <div id={bodyId} className="grid gap-2 md:grid-cols-2">
                    {group.sessions.map((session) => {
                      const sessionId = normalizeText(session.session_id)
                      const sessionTitle = normalizeText(session.name) || t('chatMini.conversationHub.row.untitled')
                      const runtimeOnly = isRuntimeOnlySession(session)
                      const subscription = resolveSessionAttentionSubscription(
                        sessionSubscriptionIndex,
                        runtimeOnly ? getRuntimeSessionId(session) : sessionId,
                        runtimeOnly ? getRuntimeSessionKey(session) : sessionId,
                        currentAIId || null
                      )
                      const sessionDate = resolveSessionDate(session)
                      const relativeTimeLabel = formatRelativeSessionTime(relativeTimeFormatter, sessionDate, now, t('chatMini.conversationHub.time.now'))
                      const absoluteTimeLabel = formatAbsoluteSessionTime(absoluteTimeFormatter, sessionDate)
                      const displayMessageCount = resolveSessionDisplayMessageCount(session)
                      const messageCountLabel = displayMessageCount !== null
                        ? t('chatMini.conversationHub.row.messageCount', { count: displayMessageCount })
                        : t('chat.sessionBrowse.savedConversation')
                      const runtimeStatusKey = subscription
                        ? SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[subscription.status]
                        : null
                      const runtimeStatusLabel = runtimeStatusKey ? t(runtimeStatusKey) : null
                      const runtimeSourceKey =
                        subscription && (subscription.sourceKind === 'trigger' || subscription.sourceKind === 'delegation')
                          ? SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[subscription.sourceKind]
                          : null
                      const runtimeSourceLabel = runtimeSourceKey ? t(runtimeSourceKey) : null
                      const isCurrent = Boolean(currentSession?.session_id && currentSession.session_id === sessionId)
                      const editing = editingSessionId === sessionId
                      const canMutate = !runtimeOnly && Boolean(onRenameSession || onDeleteSession || onTogglePinSession)
                      const sessionSummary = normalizeText(session.summary)
                      const isPinned = Boolean(session.is_pinned)

                      return (
                        <article
                          key={session.session_id}
                          className={clsx(
                            'group relative overflow-hidden rounded-3xl border p-3.5 transition-[background-color,border-color,box-shadow,transform]',
                            isCurrent
                              ? 'border-[var(--control-border-active)] bg-[var(--accent-palette-surface)]'
                              : isRuntimeActive(subscription)
                                ? 'border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)]'
                                : 'border-ide-border/70 hover:border-[var(--control-border-hover)] hover:bg-ide-panel'
                          )}
                          style={editing ? undefined : SESSION_CARD_CONTAIN_STYLE}
                        >
                          {editing ? (
                            <SessionNameEditor
                              initialValue={sessionTitle}
                              saving={renamingSessionId === sessionId}
                              onSubmit={(nextName) => { void handleSubmitRename(sessionId, nextName) }}
                              onCancel={() => setEditingSessionId(null)}
                              className="border-none bg-transparent p-0 shadow-none"
                            />
                          ) : (
                            <button
                              type="button"
                              onClick={() => handleSelectSession(session)}
                              className="block w-full text-left"
                              aria-label={t('chat.sessionBrowse.selectAria', { name: sessionTitle })}
                            >
                              <div className="flex items-start gap-3">
                                <div className={clsx(
                                  'mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl border',
                                  isCurrent
                                    ? 'border-[var(--accent-palette-border)] bg-[var(--accent-palette-tag-bg)] text-[var(--accent-palette-tag-fg)]'
                                    : 'border-ide-border/70 bg-ide-bg text-ide-muted'
                                )}>
                                  <MessageSquare size={16} />
                                </div>

                                <div className="min-w-0 flex-1">
                                  <div className="flex min-w-0 items-start justify-between gap-3">
                                    <h4 className="min-w-0 text-sm font-semibold leading-5 text-ide-text" style={TITLE_CLAMP_STYLE}>
                                      {sessionTitle}
                                    </h4>
                                    {relativeTimeLabel ? (
                                      <span className="shrink-0 text-[11px] leading-5 text-ide-muted" title={absoluteTimeLabel || undefined}>
                                        {relativeTimeLabel}
                                      </span>
                                    ) : null}
                                  </div>

                                  <div className="mt-1.5 flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 text-[11px] leading-4 text-ide-muted">
                                    {aiCategoryLabel ? <span className="truncate">{aiCategoryLabel}</span> : null}
                                    {aiCategoryLabel ? <span aria-hidden="true">•</span> : null}
                                    <span className="truncate">{messageCountLabel}</span>
                                    {sessionId ? (
                                      <>
                                        <span aria-hidden="true">•</span>
                                        <span className="truncate font-mono text-[10px]">
                                          {getSessionDisplayId(sessionId).slice(0, 12)}
                                        </span>
                                      </>
                                    ) : null}
                                  </div>

                                  {sessionSummary ? (
                                    <p className="mt-2 text-[12px] leading-5 text-ide-muted" style={PREVIEW_CLAMP_STYLE}>
                                      {sessionSummary}
                                    </p>
                                  ) : null}

                                  <div className="mt-3 flex flex-wrap items-center gap-1.5">
                                    {isCurrent ? (
                                      <span className="inline-flex items-center rounded-full border border-[var(--accent-palette-border)] bg-ide-bg px-2 py-1 text-[10px] font-semibold leading-none text-[var(--accent-palette-tag-fg)]">
                                        {t('chatMini.conversationHub.row.current')}
                                      </span>
                                    ) : null}
                                    {isPinned ? (
                                      <span className="inline-flex items-center gap-1 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-2 py-1 text-[10px] font-semibold leading-none text-[var(--accent-palette-tag-fg)]">
                                        <Pin size={10} />
                                        {t('chat.pinnedSession')}
                                      </span>
                                    ) : null}
                                    {runtimeOnly ? (
                                      <span className="inline-flex items-center gap-1.5 rounded-full border border-status-warning/20 bg-status-warning/10 px-2 py-1 text-[10px] font-semibold leading-none text-status-warning">
                                        <Clock3 size={10} />
                                        {t('chat.sessionBrowse.runtimeOnly')}
                                      </span>
                                    ) : null}
                                    {runtimeSourceLabel ? (
                                      <span className="inline-flex items-center rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-2 py-1 text-[10px] font-medium leading-none text-[var(--accent-palette-tag-fg)]">
                                        {runtimeSourceLabel}
                                      </span>
                                    ) : null}
                                    {runtimeStatusLabel ? (
                                      <span className="inline-flex items-center rounded-full border border-ide-border/70 bg-ide-bg px-2 py-1 text-[10px] font-medium leading-none text-ide-muted">
                                        {runtimeStatusLabel}
                                      </span>
                                    ) : null}
                                    <SessionSubscriptionIndicators subscription={subscription} showStatusLabel={false} />
                                  </div>
                                </div>
                              </div>
                            </button>
                          )}

                          {!editing && canMutate ? (
                            <div className="pointer-events-none absolute bottom-3 right-3 flex gap-1 opacity-0 transition-opacity group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100">
                              {onTogglePinSession ? (
                                <button
                                  type="button"
                                  onClick={(event) => {
                                    event.stopPropagation()
                                    void onTogglePinSession(sessionId, !isPinned)
                                  }}
                                  className={clsx(
                                    'inline-flex h-8 w-8 items-center justify-center rounded-full border border-ide-border/70 transition-colors',
                                    isPinned
                                      ? 'bg-[var(--accent-palette-surface-soft)] text-[var(--accent-palette-tag-fg)]'
                                      : 'bg-ide-bg text-ide-muted hover:border-[var(--accent-palette-border)] hover:text-ide-accent'
                                  )}
                                  aria-label={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                                  aria-pressed={isPinned}
                                  title={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                                >
                                  {isPinned ? <PinOff size={12} /> : <Pin size={12} />}
                                </button>
                              ) : null}
                              {onRenameSession ? (
                                <button
                                  type="button"
                                  onClick={(event) => {
                                    event.stopPropagation()
                                    setEditingSessionId(sessionId)
                                  }}
                                  className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-ide-border/70 bg-ide-bg text-ide-muted transition-colors hover:border-[var(--accent-palette-border)] hover:text-ide-accent"
                                  aria-label={t('common.edit')}
                                  title={t('common.edit')}
                                >
                                  <Pencil size={12} />
                                </button>
                              ) : null}
                              {onDeleteSession ? (
                                <button
                                  type="button"
                                  onClick={(event) => {
                                    event.stopPropagation()
                                    handleDeleteSession(sessionId)
                                  }}
                                  className="inline-flex h-8 w-8 items-center justify-center rounded-full border border-ide-border/70 bg-ide-bg text-ide-muted transition-colors hover:border-status-error/25 hover:bg-status-error/10 hover:text-status-error"
                                  aria-label={t('common.delete')}
                                  title={t('common.delete')}
                                >
                                  <Trash2 size={12} />
                                </button>
                              ) : null}
                            </div>
                          ) : null}
                        </article>
                      )
                    })}
                    </div>
                    ) : null}
                  </section>
                )
              })}

              {hiddenLoadedSessionCount > 0 ? (
                <div className="flex justify-center pt-1">
                  <button
                    type="button"
                    onClick={handleShowMoreLoadedSessions}
                    className="inline-flex h-10 items-center gap-2 rounded-full border border-ide-border/70 bg-ide-bg px-4 text-xs font-semibold text-ide-text transition-colors hover:border-[var(--control-border-hover)] hover:bg-ide-panel"
                  >
                    <MoreHorizontal size={14} />
                    {t('chat.sessionBrowse.showMoreLoaded', { count: Math.min(SESSION_BROWSE_RENDER_INCREMENT, hiddenLoadedSessionCount) })}
                  </button>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="flex h-full min-h-[240px] flex-col items-center justify-center rounded-3xl border border-ide-border/70 px-6 text-center">
              <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-ide-border/70 bg-ide-bg text-ide-muted">
                <Search size={19} />
              </div>
              <h3 className="text-base font-semibold text-ide-text">
                {normalizedQuery ? t('chat.sessionBrowse.emptySearchTitle') : t('chatMini.conversationHub.emptyTitle')}
              </h3>
              <p className="mt-2 max-w-md text-sm leading-6 text-ide-muted">
                {normalizedQuery
                  ? t('chat.sessionBrowse.emptySearchDescription')
                  : t('chatMini.conversationHub.emptyDescription', { ai: aiDisplayName })}
              </p>
            </div>
          )}
        </div>
      </ModalBody>

      <ModalFooter align="between" className="flex-wrap">
        <div className="flex items-center gap-2 text-xs text-ide-muted">
          {loadingSessions && mergedSessions.length > 0 ? (
            <>
              <Loader2 size={13} className="animate-spin" />
              {t('common.loading')}
            </>
          ) : (
            <>
              <History size={13} />
              {t('chat.sessionBrowse.footerHint')}
            </>
          )}
        </div>
        <div className="flex items-center gap-2">
          {hasMoreSessions && onLoadMoreSessions ? (
            <button
              type="button"
              onClick={() => { void onLoadMoreSessions() }}
              disabled={loadingMoreSessions}
              className="inline-flex h-10 items-center gap-2 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-3 text-xs font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)] disabled:cursor-wait disabled:opacity-70"
            >
              {loadingMoreSessions ? <Loader2 size={14} className="animate-spin" /> : <MoreHorizontal size={14} />}
              {t('chat.sessionBrowse.loadMore')}
            </button>
          ) : null}
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-10 items-center rounded-full border border-ide-border/70 bg-ide-bg px-4 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-panel"
          >
            {t('common.close')}
          </button>
        </div>
      </ModalFooter>
    </>
  )
}

function SessionBrowseModal(props: SessionBrowseModalProps) {
  return (
    <Modal
      open={props.open}
      onClose={props.onClose}
      size="full"
      mobileLayout="fullscreen"
      className="h-[calc(100vh-2rem)] max-h-[calc(100vh-2rem)] w-[min(1180px,calc(100vw-1.5rem))] max-w-[min(1180px,calc(100vw-1.5rem))]"
      overlayClassName="z-[92]"
    >
      {props.open ? <SessionBrowseModalContent {...props} /> : null}
    </Modal>
  )
}

export default memo(SessionBrowseModal)
