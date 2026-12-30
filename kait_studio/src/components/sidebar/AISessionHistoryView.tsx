import {
  AlertCircle,
  Bot,
  History,
  Loader2,
  MoreHorizontal,
  Plus,
  RefreshCw,
  Search,
} from 'lucide-react'
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type HTMLAttributes,
  type SetStateAction,
} from 'react'
import { shallow } from 'zustand/shallow'

import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import { eventBus, SyncAction, SyncTarget } from '../../services/eventBus'
import useStore from '../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import type { Session } from '../chat/core/types'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import {
  extractSessions,
  filterSessionsForAI,
  mergeSessionPages,
  sortSessionsPinnedFirst,
  trimFetchedSessionsPage,
} from '../chat/core/session/sessionList'
import AISessionHistoryRow from './aiSessions/AISessionHistoryRow'
import SessionGroupHeader from '../chat/SessionGroupHeader'
import { useSessionGroupCollapse } from '../chat/core/session/sessionGroupCollapse'

import SessionCollaborationPanel from './aiSessions/SessionCollaborationPanel'
import {
  notifySessionMutation,
  patchSessionNameById,
  patchSessionPinById,
  removeSessionById,
  upsertSessionById,
} from './aiSessions/sessionHistoryActions'
import {
  buildSessionGroups,
  compareSessionRenderItems,
  GROUP_LABEL_KEYS,
  normalizeText,
  reconcileSessionRenderItems,
  sessionRenderItemMatchesQuery,
  SESSION_LIST_PAGE_SIZE,
  SESSION_LIST_REQUEST_LIMIT,
  type CurrentAIContext,
  type SessionRenderItemCache,
} from './aiSessions/sessionHistoryModel'

export interface AISessionHistoryViewProps extends HTMLAttributes<HTMLDivElement> {
  isActive?: boolean
  forceVisible?: boolean
}

function AISessionHistoryView({
  isActive = true,
  forceVisible = false,
}: AISessionHistoryViewProps) {
  const { t } = useTranslation()
  const {
    currentAI,
    activeSessionId,
    sidebarOpen,
    sessionSyncVersion,
    lastSessionSyncEventType,
    lastSessionSyncEventData,
    requestChatSessionOpen,
    openChatPanel,
    chatPanelOpen,
    chatFullOpen,
    setActiveSidebarView,
  } = useStore(
    (state) => ({
      currentAI: state.currentAI as CurrentAIContext | null,
      activeSessionId: state.sessionId,
      sidebarOpen: state.sidebarOpen,
      sessionSyncVersion: (state as any).sessionSyncVersion || 0,
      lastSessionSyncEventType: (state as any).lastSessionSyncEventType || null,
      lastSessionSyncEventData: (state as any).lastSessionSyncEventData || null,
      requestChatSessionOpen: state.requestChatSessionOpen,
      openChatPanel: state.openChatPanel,
      chatPanelOpen: state.chatPanelOpen,
      chatFullOpen: state.chatFullOpen,
      setActiveSidebarView: state.setActiveSidebarView,
    }),
    shallow
  )

  const isVisible = forceVisible || sidebarOpen
  const currentAIId = normalizeText(currentAI?.ai_instance_id)
  const currentAIName = normalizeText(currentAI?.name) || t('aiSessions.aiFallback')
  const profileImageUrl = toRenderableProfileImageUrl(normalizeText(currentAI?.profile_image_url))
  const [sessions, setSessionsState] = useState<Session[]>([])
  const sessionsRef = useRef<Session[]>([])
  const setSessions = useCallback((nextSessions: SetStateAction<Session[]>) => {
    setSessionsState((previousSessions) => {
      const resolvedSessions = typeof nextSessions === 'function'
        ? (nextSessions as (previousSessions: Session[]) => Session[])(previousSessions)
        : nextSessions
      sessionsRef.current = resolvedSessions
      return resolvedSessions
    })
  }, [])
  const [query, setQuery] = useState('')
  const { isGroupCollapsed, toggleGroup } = useSessionGroupCollapse()
  const [loading, setLoading] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [hasMore, setHasMore] = useState(false)
  const [error, setError] = useState(false)
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null)
  const [renamingSessionId, setRenamingSessionIdState] = useState<string | null>(null)
  const [deletingSessionId, setDeletingSessionIdState] = useState<string | null>(null)
  const [pinningSessionIds, setPinningSessionIds] = useState<Set<string>>(() => new Set())
  const requestVersionRef = useRef(0)
  const loadedCountRef = useRef(0)
  const renamingSessionIdRef = useRef<string | null>(null)
  const deletingSessionIdRef = useRef<string | null>(null)
  const renderItemCacheRef = useRef<SessionRenderItemCache>(new Map())
  const nowTimestampRef = useRef(Date.now())
  const tRef = useRef(t)

  useEffect(() => {
    tRef.current = t
  }, [t])

  const setRenamingSessionId = useCallback((sessionId: string | null) => {
    renamingSessionIdRef.current = sessionId
    setRenamingSessionIdState(sessionId)
  }, [])

  const setDeletingSessionId = useCallback((sessionId: string | null) => {
    deletingSessionIdRef.current = sessionId
    setDeletingSessionIdState(sessionId)
  }, [])

  const loadSessions = useCallback(async (mode: 'replace' | 'append' = 'replace') => {
    if (!currentAIId) return

    const requestVersion = requestVersionRef.current + 1
    requestVersionRef.current = requestVersion
    const offset = mode === 'append' ? loadedCountRef.current : 0

    if (mode === 'append') {
      setLoadingMore(true)
    } else {
      setLoading(true)
      setError(false)
    }

    try {
      const result = await apiClient.listSessions(currentAIId, {
        limit: SESSION_LIST_REQUEST_LIMIT,
        offset,
        includeDisplayMessageCounts: false,
        includeRuntimeSummary: true,
      })
      if (requestVersionRef.current !== requestVersion) return
      const liveAIId = normalizeText(useStore.getState().currentAI?.ai_instance_id)
      if (liveAIId !== currentAIId) return

      const fetchedResult = filterSessionsForAI(extractSessions(result), currentAIId)
      const { page, hasMore: nextHasMore } = trimFetchedSessionsPage(
        fetchedResult,
        SESSION_LIST_PAGE_SIZE
      )

      nowTimestampRef.current = Date.now()
      setSessions((previous) => {
        const next = mode === 'append'
          ? sortSessionsPinnedFirst(mergeSessionPages(previous, page))
          : sortSessionsPinnedFirst(page)
        loadedCountRef.current = next.length
        return next
      })
      setHasMore(nextHasMore)
      setError(false)
    } catch (loadError) {
      if (requestVersionRef.current !== requestVersion) return
      console.error('Failed to load AI sessions:', loadError)
      if (mode === 'replace') {
        setSessions([])
        loadedCountRef.current = 0
        setHasMore(false)
      }
      setError(true)
    } finally {
      if (requestVersionRef.current === requestVersion) {
        if (mode === 'append') {
          setLoadingMore(false)
        } else {
          setLoading(false)
        }
      }
    }
  }, [currentAIId, setSessions])

  useEffect(() => {
    if (!isVisible || !isActive) return
    if (!currentAIId) {
      requestVersionRef.current += 1
      setSessions((previous) => (previous.length === 0 ? previous : []))
      loadedCountRef.current = 0
      setHasMore((previous) => (previous ? false : previous))
      setError(false)
      setEditingSessionId(null)
      return
    }
    void loadSessions('replace')
  }, [currentAIId, isActive, isVisible, loadSessions, setSessions])

  useEffect(() => {
    if (!isVisible || !isActive || !currentAIId) return
    if (sessionSyncVersion <= 0) return

    const eventType = normalizeText(lastSessionSyncEventType).toLowerCase()
    const data = lastSessionSyncEventData && typeof lastSessionSyncEventData === 'object'
      ? lastSessionSyncEventData as Record<string, unknown>
      : null
    const sessionId = normalizeText(data?.session_id) || normalizeText(data?.resource_id) || normalizeText(data?.id)
    const eventAIId = normalizeText(data?.ai_instance_id) || normalizeText(data?.target_ai_instance_id)
    if (eventAIId && eventAIId !== currentAIId) return

    if (eventType === 'session_deleted' && sessionId) {
      setSessions((previous) => {
        const next = removeSessionById(previous, sessionId)
        loadedCountRef.current = next.length
        return next
      })
      if (editingSessionId === sessionId) setEditingSessionId(null)
      return
    }

    if (eventType === 'session_updated' && sessionId) {
      const nextName = normalizeText(data?.name) || normalizeText(data?.session_name)
      if (nextName) {
        setSessions((previous) => patchSessionNameById(previous, sessionId, nextName))
      }
    }

    void loadSessions('replace')
  }, [
    currentAIId,
    editingSessionId,
    isActive,
    isVisible,
    lastSessionSyncEventData,
    lastSessionSyncEventType,
    loadSessions,
    sessionSyncVersion,
    setSessions,
  ])

  useEffect(() => {
    if (!isVisible || !isActive || !currentAIId) return
    eventBus.setFocus(SyncTarget.SESSIONS)
    return () => {
      eventBus.clearFocus(SyncTarget.SESSIONS)
    }
  }, [currentAIId, isActive, isVisible])

  const errorMessage = error ? t('aiSessions.loadFailed') : null
  const normalizedQuery = query.trim().toLowerCase()
  const untitledSessionLabel = t('aiSessions.untitled')
  const nowTimestamp = nowTimestampRef.current
  const sessionRenderItems = useMemo(() => {
    const reconciled = reconcileSessionRenderItems(
      sessions,
      untitledSessionLabel,
      renderItemCacheRef.current
    )
    renderItemCacheRef.current = reconciled.cache
    return reconciled.items.sort(compareSessionRenderItems)
  }, [sessions, untitledSessionLabel])
  const filteredSessions = useMemo(
    () => normalizedQuery
      ? sessionRenderItems.filter((item) => sessionRenderItemMatchesQuery(item, normalizedQuery))
      : sessionRenderItems,
    [normalizedQuery, sessionRenderItems]
  )
  const groupedSessions = useMemo(
    () => buildSessionGroups(filteredSessions, new Date(nowTimestamp)),
    [filteredSessions, nowTimestamp]
  )

  const activeSessionItem = useMemo(
    () => activeSessionId
      ? sessionRenderItems.find((item) => item.sessionId === activeSessionId) || null
      : null,
    [activeSessionId, sessionRenderItems]
  )

  const handleOpenSession = useCallback((session: Session) => {
    const sessionId = normalizeText(session.session_id)
    if (!sessionId || !currentAIId) return

    requestChatSessionOpen({
      sessionKey: sessionId,
      sessionId,
      aiInstanceId: currentAIId,
      aiName: currentAIName,
      profileImageUrl: profileImageUrl || null,
    })

    if (!chatPanelOpen && !chatFullOpen) {
      openChatPanel()
    }
  }, [
    chatFullOpen,
    chatPanelOpen,
    currentAIId,
    currentAIName,
    openChatPanel,
    profileImageUrl,
    requestChatSessionOpen,
  ])

  const handleSubmitRename = useCallback(async (sessionId: string, nextName: string) => {
    const trimmedName = normalizeText(nextName)
    if (!sessionId || !trimmedName || renamingSessionIdRef.current === sessionId) return

    const previousSessions = sessionsRef.current
    setRenamingSessionId(sessionId)
    setSessions((previous) => patchSessionNameById(previous, sessionId, trimmedName))
    try {
      const updatedSession = await apiClient.updateSession(sessionId, { name: trimmedName })
      const normalizedUpdatedSession = {
        ...updatedSession,
        session_id: normalizeText(updatedSession?.session_id) || sessionId,
        name: normalizeText(updatedSession?.name) || trimmedName,
      } as Session
      setSessions((previous) => upsertSessionById(previous, normalizedUpdatedSession))
      setEditingSessionId(null)
      notifySessionMutation(SyncAction.UPDATED, sessionId, {
        name: normalizedUpdatedSession.name,
        session_name: normalizedUpdatedSession.name,
        ai_instance_id: currentAIId,
      })
    } catch (renameError) {
      console.error('Failed to rename AI session:', renameError)
      setSessions(previousSessions)
      setError(true)
    } finally {
      setRenamingSessionId(null)
    }
  }, [currentAIId, setRenamingSessionId, setSessions])

  const handleTogglePinSession = useCallback(async (sessionId: string, pinned: boolean) => {
    if (!sessionId || !currentAIId || pinningSessionIds.has(sessionId)) return

    const previousSessions = sessionsRef.current
    setPinningSessionIds((previous) => new Set(previous).add(sessionId))
    setSessions((previous) => sortSessionsPinnedFirst(patchSessionPinById(previous, sessionId, pinned)))
    try {
      const updatedSession = await apiClient.updateSession(sessionId, { is_pinned: pinned })
      const normalizedUpdatedSession = {
        ...updatedSession,
        session_id: normalizeText(updatedSession?.session_id) || sessionId,
        is_pinned: typeof updatedSession?.is_pinned === 'boolean' ? updatedSession.is_pinned : pinned,
      } as Session
      setSessions((previous) => sortSessionsPinnedFirst(upsertSessionById(previous, normalizedUpdatedSession)))
      notifySessionMutation(SyncAction.UPDATED, sessionId, {
        is_pinned: normalizedUpdatedSession.is_pinned,
        ai_instance_id: currentAIId,
      })
    } catch (pinError) {
      console.error('Failed to pin AI session:', pinError)
      setSessions(previousSessions)
      setError(true)
    } finally {
      setPinningSessionIds((previous) => {
        const next = new Set(previous)
        next.delete(sessionId)
        return next
      })
    }
  }, [currentAIId, pinningSessionIds, setSessions])

  const handleDeleteSession = useCallback(async (sessionId: string) => {
    if (!sessionId || deletingSessionIdRef.current === sessionId) return
    const shouldDelete = window.confirm(tRef.current('aiSessions.deleteConfirm'))
    if (!shouldDelete) return

    const previousSessions = sessionsRef.current
    setDeletingSessionId(sessionId)
    setEditingSessionId((previous) => (previous === sessionId ? null : previous))
    setSessions((previous) => {
      const next = removeSessionById(previous, sessionId)
      loadedCountRef.current = next.length
      return next
    })
    try {
      await apiClient.deleteSession(sessionId)
      notifySessionMutation(SyncAction.DELETED, sessionId, { ai_instance_id: currentAIId })
    } catch (deleteError) {
      console.error('Failed to delete AI session:', deleteError)
      setSessions(previousSessions)
      loadedCountRef.current = previousSessions.length
      setError(true)
    } finally {
      setDeletingSessionId(null)
    }
  }, [currentAIId, setDeletingSessionId, setSessions])

  const handleStartRename = useCallback((sessionId: string) => {
    setEditingSessionId(sessionId)
  }, [])

  const handleCancelRename = useCallback(() => {
    setEditingSessionId(null)
  }, [])

  const handleOpenNewConversation = useCallback(() => {
    requestChatSessionOpen({
      sessionKey: 'default',
      sessionId: null,
      aiInstanceId: currentAIId || null,
      aiName: currentAIName,
      profileImageUrl: profileImageUrl || null,
    })

    if (!chatPanelOpen && !chatFullOpen) {
      openChatPanel()
    }
  }, [
    chatFullOpen,
    chatPanelOpen,
    currentAIId,
    currentAIName,
    openChatPanel,
    profileImageUrl,
    requestChatSessionOpen,
  ])

  if (!isVisible) return null

  return (
    <div className="panel-surface panel-surface-left flex h-full min-h-0 flex-col overflow-hidden">
      <div className="panel-chrome space-y-2 px-3.5 py-2.5">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <History size={13} className="text-ide-muted" />
              <h2 className="text-[13px] font-semibold leading-5 text-ide-text">{t('aiSessions.title')}</h2>
            </div>
            <p className="mt-0.5 line-clamp-1 text-[10.5px] leading-4 text-ide-muted">
              {currentAIId
                ? t('aiSessions.subtitle', { ai: currentAIName, count: sessions.length })
                : t('aiSessions.noAIHeader')}
            </p>
          </div>

          {currentAIId ? (
            <button
              type="button"
              onClick={() => { void loadSessions('replace') }}
              disabled={loading}
              className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-ide-muted transition-colors hover:bg-ide-hover hover:text-ide-text disabled:cursor-wait disabled:opacity-60"
              title={t('common.refresh')}
              aria-label={t('common.refresh')}
            >
              <RefreshCw size={13} className={loading ? 'animate-spin' : ''} />
            </button>
          ) : null}
        </div>

        {currentAIId ? (
          <>
            <div className="flex items-center gap-2 rounded-xl px-2 py-1.5">
              <AIIdentityAvatar
                aiInstanceId={currentAIId}
                profileImageUrl={profileImageUrl}
                alt={currentAIName}
                size={24}
                imageShape="rounded"
              />
              <div className="min-w-0 flex-1">
                <div className="truncate text-[11.5px] font-semibold leading-4 text-ide-text">{currentAIName}</div>
                <div className="truncate text-[9.5px] leading-3 text-ide-muted">{t('aiSessions.currentAI')}</div>
              </div>
            </div>

            <div className="relative">
              <Search size={13} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-ide-muted" />
              <input
                type="text"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder={t('aiSessions.searchPlaceholder')}
                className="input-sm h-8 rounded-xl border-transparent pl-8 text-[11px] focus:border-[var(--control-border-hover)] focus:bg-ide-bg shadow-none"
              />
            </div>
          </>
        ) : null}
      </div>

      {!currentAIId ? (
        <div className="flex flex-1 flex-col items-center justify-center px-5 text-center text-ide-muted">
          <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-ide-border/70 bg-ide-panel text-ide-muted">
            <Bot size={20} />
          </div>
          <h3 className="text-sm font-semibold text-ide-text">{t('aiSessions.noAITitle')}</h3>
          <p className="mt-2 max-w-[24ch] text-xs leading-5 text-ide-muted">
            {t('aiSessions.noAIDescription')}
          </p>
          <button
            type="button"
            onClick={() => setActiveSidebarView('ai')}
            className="mt-4 inline-flex h-9 items-center rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface)] px-3 text-xs font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)]"
          >
            {t('aiSessions.openAIExplorer')}
          </button>
        </div>
      ) : (
        <>
          {errorMessage && sessions.length > 0 ? (
            <div className="mx-4 mt-3 flex items-start gap-2 rounded-2xl border border-status-error/20 bg-status-error/10 px-3 py-2 text-xs leading-5 text-status-error">
              <AlertCircle size={14} className="mt-0.5 shrink-0" />
              <span>{errorMessage}</span>
            </div>
          ) : null}


          {activeSessionId ? (
            <div className="shrink-0 px-2 pt-2">
              <SessionCollaborationPanel
                key={activeSessionId}
                sessionId={activeSessionId}
                sessionName={activeSessionItem?.title || null}
                currentAIId={currentAIId}
                currentAIName={currentAIName}
                currentAIProfileImageUrl={profileImageUrl}
                enabled={isActive && isVisible}
              />
            </div>
          ) : null}

          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-1 scrollbar-thin">
            {loading && sessions.length === 0 ? (
              <div className="flex h-full min-h-[220px] items-center justify-center gap-2 text-sm text-ide-muted">
                <Loader2 size={17} className="animate-spin" />
                {t('common.loading')}
              </div>
            ) : errorMessage && sessions.length === 0 ? (
              <div className="flex h-full min-h-[220px] flex-col items-center justify-center px-5 text-center text-ide-muted">
                <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-status-error/20 bg-status-error/10 text-status-error">
                  <AlertCircle size={19} />
                </div>
                <h3 className="text-sm font-semibold text-ide-text">{t('aiSessions.errorTitle')}</h3>
                <p className="mt-2 max-w-[25ch] text-xs leading-5 text-ide-muted">{errorMessage}</p>
                <button
                  type="button"
                  onClick={() => { void loadSessions('replace') }}
                  className="mt-4 inline-flex h-9 items-center gap-2 rounded-full border border-ide-border/70 bg-ide-bg px-3 text-xs font-semibold text-ide-text transition-colors hover:bg-ide-panel"
                >
                  <RefreshCw size={13} />
                  {t('common.refresh')}
                </button>
              </div>
            ) : groupedSessions.length > 0 ? (
              <div className="py-1">
                {groupedSessions.map((group) => {
                  const expanded = Boolean(normalizedQuery) || !isGroupCollapsed(group.id)
                  const bodyId = `ai-session-group-${group.id}`
                  return (
                    <section key={group.id} className="py-1">
                      <SessionGroupHeader
                        label={t(GROUP_LABEL_KEYS[group.id])}
                        count={group.sessions.length}
                        expanded={expanded}
                        onToggle={normalizedQuery ? undefined : () => toggleGroup(group.id)}
                        bodyId={bodyId}
                        className="px-1.5 pb-1 pt-1.5"
                        labelClassName="text-[10px] font-medium tracking-[0.01em] text-ide-muted"
                        countClassName="text-[10px] text-ide-muted"
                      />

                      {expanded ? (
                        <div id={bodyId} className="space-y-0.5">
                          {group.sessions.map((sessionItem) => (
                            <AISessionHistoryRow
                              key={sessionItem.sessionId}
                              item={sessionItem}
                              nowTimestamp={nowTimestamp}
                              active={Boolean(activeSessionId && activeSessionId === sessionItem.sessionId)}
                              editing={editingSessionId === sessionItem.sessionId}
                              renaming={renamingSessionId === sessionItem.sessionId}
                              deleting={deletingSessionId === sessionItem.sessionId}
                              canRename={Boolean(sessionItem.sessionId)}
                              canDelete={Boolean(sessionItem.sessionId)}
                              onOpenSession={handleOpenSession}
                              onStartRename={handleStartRename}
                              onCancelRename={handleCancelRename}
                              onSubmitRename={handleSubmitRename}
                              onDeleteSession={handleDeleteSession}
                              onTogglePinSession={handleTogglePinSession}
                            />
                          ))}
                        </div>
                      ) : null}
                    </section>
                  )
                })}
              </div>
            ) : (
              <div className="flex h-full min-h-[240px] flex-col items-center justify-center px-5 text-center text-ide-muted">
                <div className="mb-4 flex h-12 w-12 items-center justify-center rounded-2xl border border-ide-border/70 bg-ide-panel text-ide-muted">
                  <Search size={19} />
                </div>
                <h3 className="text-sm font-semibold text-ide-text">
                  {normalizedQuery ? t('aiSessions.emptySearchTitle') : t('aiSessions.emptyTitle')}
                </h3>
                <p className="mt-2 max-w-[26ch] text-xs leading-5 text-ide-muted">
                  {normalizedQuery
                    ? t('aiSessions.emptySearchDescription')
                    : t('aiSessions.emptyDescription', { ai: currentAIName })}
                </p>
              </div>
            )}
          </div>

          <div className="shrink-0 bg-transparent px-3.5 py-2.5 text-xs text-ide-muted">
            <div className="flex flex-col gap-1.5">
              {hasMore ? (
                <button
                  type="button"
                  onClick={() => { void loadSessions('append') }}
                  disabled={loadingMore}
                  className="inline-flex h-8 items-center justify-center gap-1.5 rounded-full px-3 text-[11px] font-medium text-ide-text transition-colors hover:bg-ide-hover disabled:cursor-wait disabled:opacity-70"
                >
                  {loadingMore ? <Loader2 size={13} className="animate-spin" /> : <MoreHorizontal size={13} />}
                  {t('aiSessions.loadMore')}
                </button>
              ) : null}

              <button
                type="button"
                onClick={handleOpenNewConversation}
                className="inline-flex h-8 items-center justify-center gap-1.5 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface)] px-3 text-[11px] font-semibold text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)]"
              >
                <Plus size={13} />
                {t('aiSessions.openChat')}
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

export default memo(AISessionHistoryView)
