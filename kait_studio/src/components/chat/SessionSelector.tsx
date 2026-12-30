import { memo, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type UIEvent } from 'react'
import { ChevronDown, History, Loader2, Maximize2, MoreHorizontal, Pencil, Pin, PinOff, Plus, RefreshCw, Trash2 } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation, type TranslationKey } from '../../locales'
import SessionNameEditor from './SessionNameEditor'
import SessionGroupHeader from './SessionGroupHeader'
import { useSessionGroupCollapse } from './core/session/sessionGroupCollapse'
import {
  buildSessionGroups,
  formatAbsoluteSessionTime,
  formatRelativeSessionTime,
  resolveSessionDate,
  SESSION_GROUP_LABEL_KEYS,
  type SessionGroupId,
} from './core/session/sessionGroups'
import SessionSubscriptionIndicators from './SessionSubscriptionIndicators'
import { resolveSessionDisplayMessageCount } from './utils/sessionMessageCount'
import {
  resolveSessionAttentionSubscription,
  useSessionSubscriptionIndex,
  type SessionSubscriptionSummary,
} from './utils/sessionSubscriptions'

/** Session data from API */
export interface Session {
  session_id: string
  ai_instance_id?: string
  name?: string
  message_count?: number
  display_message_count?: number
  execution_status?: string | null
  delivery_status?: string | null
  runtime_execution_source?: string | null
  [key: string]: unknown
}

/** Component props */
export interface SessionSelectorProps {
  sessions: Session[]
  sessionId?: string
  currentSession?: Session | null
  currentAiInstanceId?: string | null
  loadingSessions?: boolean
  loadingMoreSessions?: boolean
  refreshingSessions?: boolean
  hasMoreSessions?: boolean
  onLoadMoreSessions?: () => void | Promise<void>
  onRefreshSessions?: () => void | Promise<void>
  onOpenBrowse?: () => void
  onSelectSession: (session: Session) => void
  onNewSession: () => void
  onDeleteSession?: (sessionId: string) => void
  onRenameSession?: (sessionId: string, name: string) => Promise<Session | null>
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void | Promise<unknown>
}

const SESSION_ROW_HEIGHT = 40
const SESSION_GROUP_HEADER_HEIGHT = 26
const SESSION_LIST_MAX_HEIGHT = 240
const SESSION_LIST_OVERSCAN = 4
const SESSION_SELECTOR_OPENING_ATTR = 'data-session-selector-opening'

const SESSION_SELECTOR_STATUS_LABEL_KEYS: Partial<Record<SessionSubscriptionSummary['status'], TranslationKey>> = {
  streaming: 'chat.sessionSelector.status.streaming',
  hitl: 'chat.sessionSelector.status.hitl',
  pending: 'chat.sessionSelector.status.pending',
  error: 'chat.sessionSelector.status.error',
}

function getSessionStatusTextClass(status?: SessionSubscriptionSummary['status'] | null): string {
  switch (status) {
    case 'streaming':
      return 'text-ide-accent'
    case 'hitl':
    case 'pending':
      return 'text-status-warning'
    case 'error':
      return 'text-status-error'
    default:
      return 'text-ide-muted'
  }
}

type SessionListItem =
  | { kind: 'header'; groupId: SessionGroupId; count: number; expanded: boolean }
  | { kind: 'row'; session: Session; groupId: SessionGroupId }

function getSessionListItemHeight(item: SessionListItem): number {
  return item.kind === 'header' ? SESSION_GROUP_HEADER_HEIGHT : SESSION_ROW_HEIGHT
}

interface SessionRowProps {
  session: Session
  active: boolean
  subscription: SessionSubscriptionSummary | null
  editing: boolean
  renaming: boolean
  nowTimestamp: number
  canRename: boolean
  canDelete: boolean
  onSelectSession: (session: Session) => void
  onStartRename: (session: Session) => void
  onSubmitRename: (sessionId: string, name: string) => void
  onCancelRename: () => void
  onDeleteSession?: (sessionId: string) => void
  onTogglePinSession?: (sessionId: string, pinned: boolean) => void | Promise<unknown>
}

const SessionRow = memo(function SessionRow({
  session,
  active,
  subscription,
  editing,
  renaming,
  nowTimestamp,
  canRename,
  canDelete,
  onSelectSession,
  onStartRename,
  onSubmitRename,
  onCancelRename,
  onDeleteSession,
  onTogglePinSession,
}: SessionRowProps) {
  const { t, locale } = useTranslation()
  const isPinned = Boolean(session.is_pinned)
  const sessionTitle = session.name || `Session${session.session_id.slice(0, 8)}...`

  const handleSelect = useCallback(() => {
    if (editing) return
    onSelectSession(session)
  }, [editing, onSelectSession, session])

  const handleDelete = useCallback((event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation()
    onDeleteSession?.(session.session_id)
  }, [onDeleteSession, session.session_id])

  const displayMessageCount = resolveSessionDisplayMessageCount(session)
  const sessionDetailLabel = displayMessageCount === null
    ? t(active ? 'chat.sessionSelector.currentSession' : 'chat.sessionSelector.savedConversation')
    : t('chat.sessionSelector.messageCount', { count: displayMessageCount })
  const sessionStatusLabelKey = subscription
    ? SESSION_SELECTOR_STATUS_LABEL_KEYS[subscription.status]
    : null
  const sessionStatusLabel = sessionStatusLabelKey ? t(sessionStatusLabelKey) : null
  const sessionDate = resolveSessionDate(session)
  const relativeTime = formatRelativeSessionTime(
    locale,
    sessionDate,
    nowTimestamp,
    t('chatMini.conversationHub.time.now')
  )
  const absoluteTime = formatAbsoluteSessionTime(locale, sessionDate)

  const actionButtonClass = 'inline-flex h-6 w-6 items-center justify-center rounded-md transition-colors'

  return (
    <div
      className={clsx(
        'group relative flex items-center rounded-lg transition-colors',
        editing ? 'px-1.5 py-1.5' : null,
        !editing && (active ? 'bg-[var(--accent-palette-surface-soft)]' : 'hover:bg-[var(--bg-hover)]'),
      )}
      style={{ minHeight: `${SESSION_ROW_HEIGHT}px` }}
    >
      {editing ? (
        <div className="min-w-0 flex-1">
          <SessionNameEditor
            initialValue={(session.name || 'New Chat').trim()}
            saving={renaming}
            autoFocus={false}
            onSubmit={(nextName) => onSubmitRename(session.session_id, nextName)}
            onCancel={onCancelRename}
          />
        </div>
      ) : (
        <>
          <button
            type="button"
            onClick={handleSelect}
            className="flex min-w-0 flex-1 flex-col justify-center px-2.5 py-1 text-left font-[inherit]"
          >
            <span className="truncate text-[12px] font-medium leading-[18px] text-ide-text">
              {sessionTitle}
            </span>
            <span className="flex min-w-0 items-center gap-1 text-[10px] leading-[14px] text-ide-muted">
              <span className="truncate">{sessionDetailLabel}</span>
              {sessionStatusLabel ? (
                <>
                  <span aria-hidden="true">·</span>
                  <span
                    className={clsx('shrink-0 font-medium', getSessionStatusTextClass(subscription?.status))}
                    data-testid={`session-selector-status-${session.session_id}`}
                  >
                    {sessionStatusLabel}
                  </span>
                </>
              ) : null}
            </span>
          </button>
          <SessionSubscriptionIndicators subscription={subscription} showStatusLabel={false} className="pr-1" />
          {relativeTime ? (
            <span
              className="shrink-0 pl-1 pr-2.5 text-[10px] leading-none text-ide-muted transition-opacity group-hover:opacity-0 group-focus-within:opacity-0"
              title={absoluteTime || undefined}
            >
              {relativeTime}
            </span>
          ) : null}
          <div
            className={clsx(
              'pointer-events-none absolute right-1 top-1/2 flex -translate-y-1/2 items-center gap-0.5 rounded-md pl-1 opacity-0 transition-opacity group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100',
              active ? 'bg-[var(--accent-palette-surface-soft)]' : 'bg-[var(--bg-hover)]',
            )}
          >
            {onTogglePinSession ? (
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  void onTogglePinSession(session.session_id, !isPinned)
                }}
                className={clsx(
                  actionButtonClass,
                  isPinned
                    ? 'text-[var(--accent-palette-tag-fg)] hover:bg-[var(--accent-palette-surface-soft)]'
                    : 'text-ide-muted hover:bg-[var(--accent-palette-surface-soft)] hover:text-ide-accent',
                )}
                title={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                aria-label={isPinned ? t('chat.unpinSession') : t('chat.pinSession')}
                aria-pressed={isPinned}
              >
                {isPinned ? <PinOff size={11} /> : <Pin size={11} />}
              </button>
            ) : null}
            {canRename ? (
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation()
                  onStartRename(session)
                }}
                className={clsx(actionButtonClass, 'text-ide-muted hover:bg-[var(--accent-palette-surface-soft)] hover:text-ide-accent')}
                title={t('chat.sessionSelector.renameAction')}
                aria-label={t('chat.sessionSelector.renameAction')}
              >
                <Pencil size={11} />
              </button>
            ) : null}
            {canDelete ? (
              <button
                type="button"
                onClick={handleDelete}
                className={clsx(actionButtonClass, 'text-ide-muted hover:bg-status-error/10 hover:text-status-error')}
                title={t('chat.sessionSelector.deleteAction')}
                aria-label={t('chat.sessionSelector.deleteAction')}
              >
                <Trash2 size={11} />
              </button>
            ) : null}
          </div>
        </>
      )}
    </div>
  )
})

/**
 * 세션 Select 드롭다운
 */
function SessionSelector({
  sessions,
  sessionId,
  currentSession,
  currentAiInstanceId,
  loadingSessions,
  loadingMoreSessions = false,
  refreshingSessions = false,
  hasMoreSessions = false,
  onLoadMoreSessions,
  onRefreshSessions,
  onOpenBrowse,
  onSelectSession,
  onNewSession,
  onDeleteSession,
  onRenameSession,
  onTogglePinSession,
}: SessionSelectorProps) {
  const { t } = useTranslation()
  const { isGroupCollapsed, toggleGroup } = useSessionGroupCollapse()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const sessionOpenFastPathFrameRef = useRef<number | null>(null)
  const sessionOpenFastPathCleanupFrameRef = useRef<number | null>(null)
  const [sessionsOpen, setSessionsOpen] = useState(false)
  const [scrollTop, setScrollTop] = useState(0)
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null)
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null)

  const clearSessionSelectorOpenFastPath = useCallback(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.removeAttribute(SESSION_SELECTOR_OPENING_ATTR)
    }
    if (typeof window === 'undefined') return
    if (sessionOpenFastPathFrameRef.current !== null) {
      window.cancelAnimationFrame(sessionOpenFastPathFrameRef.current)
      sessionOpenFastPathFrameRef.current = null
    }
    if (sessionOpenFastPathCleanupFrameRef.current !== null) {
      window.cancelAnimationFrame(sessionOpenFastPathCleanupFrameRef.current)
      sessionOpenFastPathCleanupFrameRef.current = null
    }
  }, [])

  const startSessionSelectorOpenFastPath = useCallback(() => {
    clearSessionSelectorOpenFastPath()

    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute(SESSION_SELECTOR_OPENING_ATTR, 'true')
    }

    if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
      clearSessionSelectorOpenFastPath()
      return
    }

    sessionOpenFastPathFrameRef.current = window.requestAnimationFrame(() => {
      sessionOpenFastPathFrameRef.current = null
      sessionOpenFastPathCleanupFrameRef.current = window.requestAnimationFrame(() => {
        sessionOpenFastPathCleanupFrameRef.current = null
        clearSessionSelectorOpenFastPath()
      })
    })
  }, [clearSessionSelectorOpenFastPath])

  const toggleSessionsOpen = useCallback(() => {
    if (sessionsOpen) {
      clearSessionSelectorOpenFastPath()
    } else {
      startSessionSelectorOpenFastPath()
    }
    setSessionsOpen((open) => !open)
  }, [clearSessionSelectorOpenFastPath, sessionsOpen, startSessionSelectorOpenFastPath])
  const handleNewSession = useCallback(() => {
    setSessionsOpen(false)
    onNewSession()
  }, [onNewSession])
  const handleOpenBrowse = useCallback(() => {
    setSessionsOpen(false)
    onOpenBrowse?.()
  }, [onOpenBrowse])
  const handleRefreshSessions = useCallback(() => {
    void onRefreshSessions?.()
  }, [onRefreshSessions])
  const handleSelectSession = useCallback((session: Session) => {
    setSessionsOpen(false)
    if (session.session_id === sessionId) return
    onSelectSession(session)
  }, [onSelectSession, sessionId])
  const handleSessionListScroll = useCallback((event: UIEvent<HTMLDivElement>) => {
    setScrollTop(event.currentTarget.scrollTop)
  }, [])
  const activeSessionForMenu = useMemo<Session | null>(() => {
    const normalizedSessionId = typeof sessionId === 'string' ? sessionId.trim() : ''
    if (!normalizedSessionId) return null

    const listedSession = sessions.find((session) => session.session_id === normalizedSessionId)
    if (listedSession) return listedSession

    if (currentSession?.session_id === normalizedSessionId) return currentSession

    return {
      session_id: normalizedSessionId,
      name: `Session${normalizedSessionId.slice(0, 8)}...`,
    }
  }, [currentSession, sessionId, sessions])
  const menuSessions = useMemo(() => {
    if (!activeSessionForMenu) return sessions
    if (sessions.some((session) => session.session_id === activeSessionForMenu.session_id)) {
      return sessions
    }
    return [activeSessionForMenu, ...sessions]
  }, [activeSessionForMenu, sessions])
  const hasMenuSessions = menuSessions.length > 0
  const showInitialSessionsLoading = Boolean(loadingSessions && !hasMenuSessions)
  const showSessionsSyncingInline = Boolean(loadingSessions && hasMenuSessions)
  const startSessionRename = useCallback((session: Session) => {
    setEditingSessionId(session.session_id)
  }, [])
  const cancelSessionRename = useCallback(() => {
    setEditingSessionId(null)
    setRenamingSessionId(null)
  }, [])
  const submitSessionRename = useCallback(async (sessionIdToRename: string, nextName: string) => {
    const trimmedName = typeof nextName === 'string' ? nextName.trim() : ''
    if (!trimmedName || !onRenameSession || renamingSessionId === sessionIdToRename) return

    setRenamingSessionId(sessionIdToRename)
    try {
      await onRenameSession(sessionIdToRename, trimmedName)
      setEditingSessionId(null)
    } finally {
      setRenamingSessionId(null)
    }
  }, [onRenameSession, renamingSessionId])
  const sessionSubscriptionIndex = useSessionSubscriptionIndex()

  const currentSessionSubscription = resolveSessionAttentionSubscription(
    sessionSubscriptionIndex,
    sessionId,
    sessionId,
    currentAiInstanceId || null
  )
  const currentStatusLabelKey = currentSessionSubscription
    ? SESSION_SELECTOR_STATUS_LABEL_KEYS[currentSessionSubscription.status]
    : null
  const currentStatusLabel = currentStatusLabelKey ? t(currentStatusLabelKey) : null

  const nowTimestamp = useMemo(() => Date.now(), [sessionsOpen, sessions])
  const sessionGroups = useMemo(
    () => buildSessionGroups(menuSessions, new Date(nowTimestamp)),
    [menuSessions, nowTimestamp]
  )
  const listItems = useMemo<SessionListItem[]>(() => {
    const items: SessionListItem[] = []
    sessionGroups.forEach((group) => {
      const expanded = !isGroupCollapsed(group.id)
      items.push({ kind: 'header', groupId: group.id, count: group.sessions.length, expanded })
      if (!expanded) return
      group.sessions.forEach((session) => {
        items.push({ kind: 'row', session, groupId: group.id })
      })
    })
    return items
  }, [isGroupCollapsed, sessionGroups])
  const listLayout = useMemo(() => {
    const offsets: number[] = []
    let totalHeight = 0
    listItems.forEach((item) => {
      offsets.push(totalHeight)
      totalHeight += getSessionListItemHeight(item)
    })
    return { offsets, totalHeight }
  }, [listItems])
  const { startIndex, endIndex } = useMemo(() => {
    const { offsets, totalHeight } = listLayout
    const overscanPx = SESSION_LIST_OVERSCAN * SESSION_ROW_HEIGHT
    const maxScrollTop = Math.max(0, totalHeight - SESSION_LIST_MAX_HEIGHT)
    const effectiveScrollTop = Math.min(scrollTop, maxScrollTop)
    const viewStart = effectiveScrollTop - overscanPx
    const viewEnd = effectiveScrollTop + SESSION_LIST_MAX_HEIGHT + overscanPx

    let start = 0
    while (
      start < listItems.length
      && offsets[start] + getSessionListItemHeight(listItems[start]) <= viewStart
    ) {
      start += 1
    }
    let end = start
    while (end < listItems.length && offsets[end] < viewEnd) {
      end += 1
    }

    return { startIndex: start, endIndex: end }
  }, [listItems, listLayout, scrollTop])
  const visibleItems = useMemo(
    () => listItems.slice(startIndex, endIndex),
    [endIndex, listItems, startIndex]
  )
  const paddingTop = listLayout.offsets[startIndex] ?? 0
  const lastVisibleIndex = endIndex - 1
  const visibleBottom = lastVisibleIndex >= startIndex && lastVisibleIndex < listItems.length
    ? listLayout.offsets[lastVisibleIndex] + getSessionListItemHeight(listItems[lastVisibleIndex])
    : paddingTop
  const paddingBottom = Math.max(0, listLayout.totalHeight - visibleBottom)

  useEffect(() => {
    if (!sessionsOpen) {
      setScrollTop(0)
      clearSessionSelectorOpenFastPath()
    }
  }, [clearSessionSelectorOpenFastPath, sessionsOpen])

  useEffect(() => clearSessionSelectorOpenFastPath, [clearSessionSelectorOpenFastPath])

  useEffect(() => {
    if (!sessionsOpen) return

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target
      if (!(target instanceof Node)) return
      if (rootRef.current?.contains(target)) return
      setSessionsOpen(false)
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setSessionsOpen(false)
      }
    }

    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [sessionsOpen])

  const sessionSelectorShellStyle = sessionsOpen
    ? {
        backgroundColor: 'var(--kait-surface-modal-solid)',
        borderColor: 'color-mix(in oklab, var(--accent-primary) 16%, var(--control-border))',
        boxShadow: '0 0 0 1px color-mix(in oklab, var(--accent-primary) 8%, transparent)',
      }
    : {
        backgroundColor: 'var(--input-bg, var(--bg-tertiary))',
        borderColor: 'var(--control-border)',
      }

  const refreshSessionsLabel = t('chat.sessionSelector.refreshAction')
  const isRefreshDisabled = loadingSessions || refreshingSessions

  return (
    <div ref={rootRef} className="session-selector-root relative font-[inherit]">
      <div className="flex items-stretch gap-1.5">
        <button
          type="button"
          onClick={toggleSessionsOpen}
          aria-expanded={sessionsOpen}
          aria-haspopup="listbox"
          className={clsx(
            'session-selector-trigger flex min-w-0 flex-1 items-center justify-between rounded-xl border px-3 py-2 text-[11.5px] font-[inherit] text-ide-text transition-[background-color,border-color,box-shadow] hover:bg-[var(--bg-hover)]',
            sessionsOpen && 'rounded-b-md border-b-transparent'
          )}
          style={sessionSelectorShellStyle}
        >
          <div className="flex min-w-0 items-center gap-2 truncate">
            <History size={12} className="text-ide-muted flex-shrink-0" />
            <span className="truncate">
              {currentSession?.name || (sessionId ? `Session${sessionId.slice(0, 8)}...` : t('chat.newChat'))}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {currentStatusLabel ? (
              <span
                className={clsx(
                  'max-w-24 truncate text-[10px] font-semibold leading-none',
                  getSessionStatusTextClass(currentSessionSubscription?.status)
                )}
                data-testid="session-selector-current-status"
              >
                {currentStatusLabel}
              </span>
            ) : null}
            <ChevronDown
              size={14}
              className={clsx('text-ide-muted flex-shrink-0 transition-transform duration-150', sessionsOpen && 'rotate-180')}
            />
          </div>
        </button>
        {onRefreshSessions ? (
          <button
            type="button"
            onClick={handleRefreshSessions}
            disabled={isRefreshDisabled}
            aria-label={refreshSessionsLabel}
            title={refreshSessionsLabel}
            className={clsx(
              'inline-flex w-9 flex-shrink-0 items-center justify-center rounded-xl border text-ide-muted transition-[background-color,border-color,color,box-shadow] hover:bg-[var(--bg-hover)] hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent disabled:cursor-wait disabled:opacity-60',
              sessionsOpen && 'rounded-b-md border-b-transparent'
            )}
            style={sessionSelectorShellStyle}
          >
            {isRefreshDisabled ? (
              <Loader2 size={13} className="animate-spin" aria-hidden="true" />
            ) : (
              <RefreshCw size={13} aria-hidden="true" />
            )}
          </button>
        ) : null}
      </div>

      {sessionsOpen && (
        <div
          data-testid="session-selector-menu"
          className="session-selector-menu absolute left-0 right-0 top-[calc(100%-1px)] overflow-hidden rounded-b-xl rounded-t-lg border p-1.5 pt-1"
          style={{
            zIndex: 'var(--z-popover)',
            backgroundColor: 'var(--kait-surface-modal-solid)',
            borderColor: 'color-mix(in oklab, var(--accent-primary) 16%, var(--control-border))',
            borderTopColor: 'transparent',
            boxShadow: '0 10px 24px color-mix(in oklab, var(--bg-primary) 84%, transparent)',
          }}
        >
          <div className="grid gap-0.5 pb-1">
            <button
              type="button"
              onClick={handleNewSession}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--bg-hover)]"
            >
              <Plus size={13} aria-hidden="true" />
              {t('chat.sessionSelector.startNewChat')}
            </button>
            {onOpenBrowse ? (
              <button
                type="button"
                onClick={handleOpenBrowse}
                className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-[12px] font-medium text-ide-muted transition-colors hover:bg-[var(--bg-hover)] hover:text-ide-text"
              >
                <Maximize2 size={12} aria-hidden="true" />
                {t('chat.sessionBrowse.expandAction')}
              </button>
            ) : null}
          </div>

          {showInitialSessionsLoading ? (
            <div
              className="flex items-center gap-2 px-2.5 py-2 text-[11.5px] text-ide-muted"
              role="status"
              aria-label={t('chat.sessionSelector.loadingSessions')}
              aria-live="polite"
            >
              <Loader2 size={13} className="animate-spin" />
              {t('chat.sessionSelector.loadingSessions')}
            </div>
          ) : menuSessions.length === 0 ? (
            <div className="px-2.5 py-2.5 text-[11.5px] text-ide-muted">
              {t('chat.sessionSelector.emptySessions')}
            </div>
          ) : (
            <>
              <div className="mx-0.5 border-t border-ide-border/50" />
              {showSessionsSyncingInline ? (
                <div
                  className="mt-1 flex items-center gap-2 rounded-lg px-2 py-1 text-[10.5px] font-medium text-ide-muted"
                  role="status"
                  aria-label={t('chat.sessionSelector.syncingSessions')}
                  aria-live="polite"
                >
                  <Loader2 size={11} className="animate-spin text-[var(--accent-palette-tag-fg)]" aria-hidden="true" />
                  <span>{t('chat.sessionSelector.syncingSessions')}</span>
                </div>
              ) : null}
              <div
                data-testid="session-selector-list"
                className="session-selector-list overflow-y-auto scrollbar-thin px-0.5 pb-0.5 pt-1"
                style={{ maxHeight: `${SESSION_LIST_MAX_HEIGHT}px` }}
                onScroll={handleSessionListScroll}
              >
                <div style={{ paddingTop, paddingBottom }}>
                  {visibleItems.map((item) => item.kind === 'header' ? (
                    <div
                      key={`session-group-${item.groupId}`}
                      className="flex items-center"
                      style={{ height: `${SESSION_GROUP_HEADER_HEIGHT}px` }}
                    >
                      <SessionGroupHeader
                        label={t(SESSION_GROUP_LABEL_KEYS[item.groupId])}
                        count={item.count}
                        expanded={item.expanded}
                        onToggle={() => toggleGroup(item.groupId)}
                        className="h-full px-1.5"
                        labelClassName="text-[10px] font-medium tracking-[0.06em] text-ide-muted"
                        countClassName="text-[10px] text-ide-muted"
                      />
                    </div>
                  ) : (
                    <SessionRow
                      key={item.session.session_id}
                      session={item.session}
                      active={item.session.session_id === sessionId}
                      subscription={resolveSessionAttentionSubscription(
                        sessionSubscriptionIndex,
                        item.session.session_id,
                        item.session.session_id,
                        currentAiInstanceId || null
                      )}
                      editing={editingSessionId === item.session.session_id}
                      renaming={renamingSessionId === item.session.session_id}
                      nowTimestamp={nowTimestamp}
                      canRename={Boolean(onRenameSession)}
                      canDelete={Boolean(onDeleteSession)}
                      onSelectSession={handleSelectSession}
                      onStartRename={startSessionRename}
                      onSubmitRename={submitSessionRename}
                      onCancelRename={cancelSessionRename}
                      onDeleteSession={onDeleteSession}
                      onTogglePinSession={onTogglePinSession}
                    />
                  ))}
                </div>
              </div>
              {hasMoreSessions && onLoadMoreSessions ? (
                <div className="px-0.5 pt-1">
                  <button
                    type="button"
                    onClick={() => { void onLoadMoreSessions() }}
                    disabled={loadingMoreSessions}
                    className="flex w-full items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-[11px] font-medium text-ide-muted transition-colors hover:bg-[var(--bg-hover)] hover:text-ide-text disabled:cursor-wait disabled:opacity-60"
                  >
                    {loadingMoreSessions ? (
                      <Loader2 size={12} className="animate-spin" />
                    ) : (
                      <MoreHorizontal size={12} />
                    )}
                    {t('chat.sessionSelector.loadMore')}
                  </button>
                </div>
              ) : null}
            </>
          )}
        </div>
      )}
    </div>
  )
}

// memo로 감싸서 불필요한 리렌더링 방지
export default memo(SessionSelector)
