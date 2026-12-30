import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { shallow } from 'zustand/shallow'
import {
  Activity,
  Bell,
  BellOff,
  Bot,
  ChevronRight,
  CircleAlert,
  Clock3,
  Languages,
  LogOut,
  MessageCircle,
  Moon,
  Radio,
  RefreshCw,
  Search,
  Sun,
  UserRound,
  UsersRound,
  Workflow,
} from 'lucide-react'

import apiClient from '../api/client'
import type { AIInstance } from '../api/aiCore.contract'
import type { User } from '../api/client.meta.contract'
import type {
  Session,
  SessionCollaborationResponse,
} from '../api/conversationCorpus.contract'
import StudioDesktopWindowFrame from '../components/common/StudioDesktopWindowFrame'
import { AIIdentityAvatar } from '../components/ui/AIIdentityAvatar'
import { useOpenChatSessionViewport } from '../components/chat/sessionActivity'
import {
  resolveSessionSubscription,
  useSessionSubscriptionIndex,
} from '../components/chat/utils/sessionSubscriptions'
import {
  canWorkHubStopSessionObservation,
  createWorkHubSessionGroup,
  isWorkHubSessionActive,
  type WorkHubActivityItem,
  type WorkHubWorkerIdentity,
} from '../features/workhub/workHubModel'
import useTranslation, { type Locale, type TranslationKey } from '../locales'
import { resolveStartupAuthState } from '../services/startupAuth'
import { clearStoredActiveAuthSelection } from '../stores/authAccountsStorage'
import useStore from '../stores/useStore'
import { toRenderableProfileImageUrl } from '../utils/profileImageGuard'
import { openWorkspaceInNewTab } from '../utils/workspaceMode'
import './workhub/workHubWorkspace.css'

const LoginPage = lazy(() => import('../components/auth/LoginPage'))

type LoadState = 'idle' | 'loading' | 'ready' | 'error'
type SessionExecutionStatus = NonNullable<Session['execution_status']>

const SESSION_STATUS_KEYS: Record<SessionExecutionStatus, TranslationKey> = {
  queued: 'workHub.status.queued',
  streaming: 'workHub.status.streaming',
  hitl: 'workHub.status.hitl',
  completed: 'workHub.status.completed',
  error: 'workHub.status.error',
  failed: 'workHub.status.failed',
  interrupted: 'workHub.status.interrupted',
  timeout: 'workHub.status.timeout',
}

const WORKER_STATUS_KEYS: Record<WorkHubWorkerIdentity['status'], TranslationKey> = {
  running: 'aiSessions.collaboration.workerStatus.running',
  completed: 'aiSessions.collaboration.workerStatus.completed',
  failed: 'aiSessions.collaboration.workerStatus.failed',
  blocked: 'aiSessions.collaboration.workerStatus.blocked',
  cancelled: 'aiSessions.collaboration.workerStatus.cancelled',
  terminal_unread: 'aiSessions.collaboration.workerStatus.terminalUnread',
  delivered: 'aiSessions.collaboration.workerStatus.delivered',
  seen: 'aiSessions.collaboration.workerStatus.seen',
}

const ACTOR_LABEL_KEYS: Record<WorkHubActivityItem['actorKind'], TranslationKey> = {
  owner_user: 'workHub.activity.actors.owner',
  resident_ai: 'workHub.activity.actors.ai',
  external_user: 'workHub.activity.actors.person',
  worker_fact: 'workHub.activity.actors.worker',
  tool_result: 'workHub.activity.actors.tool',
}

function getAIId(ai: AIInstance): string {
  return String(ai.ai_instance_id || ai.id || '').trim()
}

function getSessionTimestamp(session: Session): number {
  const raw = session.last_message_time || session.updated_at || session.created_at
  const timestamp = raw ? Date.parse(raw) : Number.NaN
  return Number.isFinite(timestamp) ? timestamp : 0
}

function sortSessionsByActivity(sessions: Session[]): Session[] {
  return [...sessions].sort((left, right) => getSessionTimestamp(right) - getSessionTimestamp(left))
}

function formatDateTime(locale: Locale, value: string | null | undefined): string | null {
  if (!value) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  return new Intl.DateTimeFormat(locale === 'ko' ? 'ko-KR' : 'en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

function getErrorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function Avatar({
  imageUrl,
  name,
  kind,
  aiInstanceId,
  size = 'medium',
}: {
  imageUrl?: string | null
  name: string
  kind: 'ai' | 'person'
  aiInstanceId?: string | null
  size?: 'small' | 'medium' | 'large'
}) {
  const renderable = toRenderableProfileImageUrl(imageUrl)
  const initial = name.trim().charAt(0).toUpperCase() || 'U'
  const sizePx = size === 'small' ? 30 : size === 'large' ? 52 : 38
  return (
    <span className={`workhub-avatar workhub-avatar--${kind} workhub-avatar--${size}`} aria-hidden="true">
      {kind === 'ai' ? (
        <AIIdentityAvatar
          aiInstanceId={aiInstanceId}
          profileImageUrl={renderable}
          alt={name}
          decorative
          size={sizePx}
          imageShape="rounded"
        />
      ) : renderable ? <img src={renderable} alt="" /> : <span>{initial}</span>}
    </span>
  )
}

function WorkHubWorkspace() {
  const { t, locale, setLocale } = useTranslation()
  const {
    theme,
    setTheme,
    subscribeChatSession,
    unsubscribeChatSession,
  } = useStore((state) => ({
    theme: state.theme,
    setTheme: state.setTheme,
    subscribeChatSession: state.subscribeChatSession,
    unsubscribeChatSession: state.unsubscribeChatSession,
  }), shallow)
  const subscriptionIndex = useSessionSubscriptionIndex()
  const openChatSessionViewport = useOpenChatSessionViewport()
  const [authState, setAuthState] = useState<'loading' | 'authenticated' | 'unauthenticated'>('loading')
  const [user, setUser] = useState<User | null>(null)
  const [aiInstances, setAIInstances] = useState<AIInstance[]>([])
  const [sessions, setSessions] = useState<Session[]>([])
  const [selectedAIId, setSelectedAIId] = useState<string | null>(null)
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null)
  const [collaboration, setCollaboration] = useState<SessionCollaborationResponse | null>(null)
  const [directoryState, setDirectoryState] = useState<LoadState>('idle')
  const [sessionState, setSessionState] = useState<LoadState>('idle')
  const [detailState, setDetailState] = useState<LoadState>('idle')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [detailNotice, setDetailNotice] = useState<string | null>(null)
  const [aiQuery, setAIQuery] = useState('')
  const [sessionQuery, setSessionQuery] = useState('')
  const requestRevisionRef = useRef(0)

  const loadSessionSnapshot = useCallback(async (
    session: Session,
    revision: number,
  ) => {
    setDetailState('loading')
    setDetailNotice(null)
    setCollaboration(null)

    try {
      const nextCollaboration = await apiClient.getSessionCollaboration(session.session_id)
      if (revision !== requestRevisionRef.current) return

      setCollaboration(nextCollaboration)
      setDetailState('ready')
    } catch (error) {
      if (revision !== requestRevisionRef.current) return
      setCollaboration(null)
      setDetailNotice(`${t('workHub.errors.collaborationUnavailable')} ${getErrorMessage(error)}`)
      setDetailState('error')
    }
  }, [t])

  const loadAIContext = useCallback(async (
    ai: AIInstance,
    preferredSessionId?: string | null,
  ) => {
    const aiId = getAIId(ai)
    if (!aiId) return
    const revision = ++requestRevisionRef.current

    setSelectedAIId(aiId)
    setSelectedSessionId(null)
    setSessions([])
    setCollaboration(null)
    setSessionState('loading')
    setDetailState('idle')
    setErrorMessage(null)
    setDetailNotice(null)

    try {
      const nextSessions = sortSessionsByActivity(await apiClient.listSessions(aiId, {
        limit: 60,
        includeDisplayMessageCounts: true,
        includeRuntimeSummary: true,
      }))
      if (revision !== requestRevisionRef.current) return

      setSessions(nextSessions)
      setSessionState('ready')
      const selected = nextSessions.find((session) => session.session_id === preferredSessionId) ?? nextSessions[0] ?? null
      setSelectedSessionId(selected?.session_id ?? null)
      if (selected) {
        await loadSessionSnapshot(selected, revision)
      } else {
        setDetailState('ready')
      }
    } catch (error) {
      if (revision !== requestRevisionRef.current) return
      setSessionState('error')
      setDetailState('error')
      setErrorMessage(`${t('workHub.errors.sessionsLoadFailed')} ${getErrorMessage(error)}`)
    }
  }, [loadSessionSnapshot, t])

  const loadDirectory = useCallback(async (preferences?: {
    aiInstanceId?: string | null
    sessionId?: string | null
  }) => {
    const revision = ++requestRevisionRef.current
    setDirectoryState('loading')
    setErrorMessage(null)

    try {
      const nextAIs = await apiClient.listAIInstances(0, 100)
      if (revision !== requestRevisionRef.current) return

      setAIInstances(nextAIs)
      setDirectoryState('ready')
      const selected = nextAIs.find((ai) => getAIId(ai) === preferences?.aiInstanceId)
        ?? nextAIs.find((ai) => ai.is_favorite)
        ?? nextAIs[0]
        ?? null

      if (!selected) {
        setSelectedAIId(null)
        setSelectedSessionId(null)
        setSessions([])
        setCollaboration(null)
        setSessionState('ready')
        setDetailState('ready')
        return
      }

      await loadAIContext(selected, preferences?.sessionId)
    } catch (error) {
      if (revision !== requestRevisionRef.current) return
      setDirectoryState('error')
      setSessionState('error')
      setDetailState('error')
      setErrorMessage(`${t('workHub.errors.directoryLoadFailed')} ${getErrorMessage(error)}`)
    }
  }, [loadAIContext, t])

  const bootstrap = useCallback(async () => {
    setAuthState('loading')
    const resolved = await resolveStartupAuthState<User>({
      readCurrentUser: () => apiClient.getCurrentUser(),
    })

    if (!resolved.isAuthenticated) {
      setUser(null)
      setAuthState('unauthenticated')
      return
    }

    setUser(resolved.user)
    setAuthState('authenticated')
    await loadDirectory()
  }, [loadDirectory])

  useEffect(() => {
    let cancelled = false
    const timer = window.setTimeout(() => {
      if (!cancelled) void bootstrap()
    }, 0)

    return () => {
      cancelled = true
      window.clearTimeout(timer)
      requestRevisionRef.current += 1
    }
  }, [bootstrap])

  useEffect(() => {
    const root = document.documentElement
    const previousWorkspace = root.getAttribute('data-workspace')
    root.setAttribute('data-workspace', 'workhub')
    return () => {
      if (previousWorkspace) root.setAttribute('data-workspace', previousWorkspace)
      else root.removeAttribute('data-workspace')
    }
  }, [])

  useEffect(() => {
    const handleInvalidAuth = () => {
      requestRevisionRef.current += 1
      clearStoredActiveAuthSelection()
      setUser(null)
      setAuthState('unauthenticated')
    }
    window.addEventListener('kait:auth-invalid', handleInvalidAuth)
    return () => window.removeEventListener('kait:auth-invalid', handleInvalidAuth)
  }, [])

  const selectedAI = useMemo(
    () => aiInstances.find((ai) => getAIId(ai) === selectedAIId) ?? null,
    [aiInstances, selectedAIId],
  )
  const selectedSession = useMemo(
    () => sessions.find((session) => session.session_id === selectedSessionId) ?? null,
    [selectedSessionId, sessions],
  )
  const selectedAIInstanceId = selectedAI ? getAIId(selectedAI) : null
  const group = useMemo(() => (
    selectedAI && selectedSession && collaboration
      ? createWorkHubSessionGroup({
        ai: selectedAI,
        aiInstances,
        session: selectedSession,
        collaboration,
      })
      : null
  ), [aiInstances, collaboration, selectedAI, selectedSession])
  const detailNoticeMessage = useMemo(() => {
    const unavailableSources = group?.unavailableSources ?? []
    const notices = [
      detailNotice,
      unavailableSources.includes('history') ? t('workHub.errors.historyUnavailable') : null,
      unavailableSources.includes('workers') ? t('workHub.errors.workersUnavailable') : null,
    ].filter((notice): notice is string => Boolean(notice))
    return [...new Set(notices)].join(' ') || null
  }, [detailNotice, group?.unavailableSources, t])

  const filteredAIs = useMemo(() => {
    const query = aiQuery.trim().toLocaleLowerCase()
    if (!query) return aiInstances
    return aiInstances.filter((ai) => `${ai.name} ${ai.description ?? ''} ${ai.category ?? ''}`.toLocaleLowerCase().includes(query))
  }, [aiInstances, aiQuery])

  const filteredSessions = useMemo(() => {
    const query = sessionQuery.trim().toLocaleLowerCase()
    if (!query) return sessions
    return sessions.filter((session) => `${session.name ?? ''} ${session.preview ?? ''}`.toLocaleLowerCase().includes(query))
  }, [sessionQuery, sessions])

  const handleSelectAI = useCallback((ai: AIInstance) => {
    if (getAIId(ai) === selectedAIId) return
    void loadAIContext(ai)
  }, [loadAIContext, selectedAIId])

  const handleSelectSession = useCallback((session: Session) => {
    if (!selectedAI || session.session_id === selectedSessionId) return
    const revision = ++requestRevisionRef.current
    setSelectedSessionId(session.session_id)
    setErrorMessage(null)
    void loadSessionSnapshot(session, revision)
  }, [loadSessionSnapshot, selectedAI, selectedSessionId])

  const handleRefresh = useCallback(() => {
    void loadDirectory({ aiInstanceId: selectedAIId, sessionId: selectedSessionId })
  }, [loadDirectory, selectedAIId, selectedSessionId])

  const selectedSubscription = useMemo(() => resolveSessionSubscription(
    subscriptionIndex,
    selectedSessionId,
    selectedSessionId,
    selectedAIId,
  ), [selectedAIId, selectedSessionId, subscriptionIndex])
  const canStopManualObservation = canWorkHubStopSessionObservation(selectedSubscription)

  const handleToggleSubscription = useCallback(() => {
    if (!selectedSessionId || !selectedAI) return
    if (canStopManualObservation) {
      unsubscribeChatSession(selectedSubscription?.sessionKey || selectedSessionId)
      return
    }
    if (selectedSubscription) return
    subscribeChatSession({
      sessionKey: selectedSessionId,
      sessionId: selectedSessionId,
      sessionName: selectedSession?.name?.trim() || null,
      aiInstanceId: selectedAIId || getAIId(selectedAI),
      aiName: selectedAI.name,
      profileImageUrl: selectedAI.profile_image_url || null,
      source: 'activity',
      transcriptOwner: 'activity',
      status: 'idle',
      notify: false,
    })
  }, [
    canStopManualObservation,
    selectedAI,
    selectedAIId,
    selectedSession,
    selectedSessionId,
    selectedSubscription,
    subscribeChatSession,
    unsubscribeChatSession,
  ])

  const handleOpenChat = useCallback(() => {
    if (!selectedAI || !selectedSession || !selectedAIInstanceId) return
    openChatSessionViewport({
      chatSessionId: selectedSession.session_id,
      chatSessionKey: selectedSession.session_id,
      relationKind: 'related',
      sourceOpenedFrom: 'workhub',
      aiInstanceId: selectedAIInstanceId,
      aiName: selectedAI.name,
      profileImageUrl: selectedAI.profile_image_url || null,
      sessionName: selectedSession.name || null,
      messageCount: selectedSession.display_message_count ?? selectedSession.message_count ?? null,
      status: selectedSession.execution_status || null,
    })
  }, [openChatSessionViewport, selectedAI, selectedAIInstanceId, selectedSession])

  const handleOpenWorker = useCallback((worker: WorkHubWorkerIdentity) => {
    if (!selectedSessionId || !worker.childSessionId) return
    openChatSessionViewport({
      chatSessionId: worker.childSessionId,
      chatSessionKey: worker.childSessionKey,
      parentChatSessionId: selectedSessionId,
      relationKind: 'worker',
      sourceExecutionId: worker.executionId,
      sourceTicketId: worker.ticketId,
      sourceOpenedFrom: 'workhub',
      aiInstanceId: worker.aiInstanceId,
      aiName: worker.name || null,
      profileImageUrl: worker.profileImageUrl,
      sessionName: worker.taskSummary,
      status: worker.status,
    })
  }, [openChatSessionViewport, selectedSessionId])

  const handleLogout = useCallback(() => {
    requestRevisionRef.current += 1
    clearStoredActiveAuthSelection()
    setUser(null)
    setAuthState('unauthenticated')
  }, [])

  if (authState === 'loading') {
    return (
      <StudioDesktopWindowFrame>
        <div className="workhub-route-state" role="status">
          <RefreshCw className="workhub-spin" size={20} aria-hidden="true" />
          <span>{t('workHub.loading')}</span>
        </div>
      </StudioDesktopWindowFrame>
    )
  }

  if (authState === 'unauthenticated') {
    return (
      <StudioDesktopWindowFrame>
        <Suspense fallback={<div className="workhub-route-state">{t('workHub.loadingLogin')}</div>}>
          <LoginPage onLoginSuccess={() => window.location.reload()} fillParent />
        </Suspense>
      </StudioDesktopWindowFrame>
    )
  }

  const accountName = user?.full_name?.trim() || user?.username?.trim() || user?.email || t('workHub.account.fallbackName')
  const accountImage = toRenderableProfileImageUrl(user?.profile_image_url)
  const subscribed = Boolean(selectedSubscription)
  const subscriptionActionDisabled = subscribed && !canStopManualObservation
  const active = group ? isWorkHubSessionActive(group) : false
  const nextTheme = theme === 'dark' ? 'light' : 'dark'
  const nextLocale: Locale = locale === 'ko' ? 'en' : 'ko'

  return (
    <StudioDesktopWindowFrame>
      <main className="workhub-shell" aria-label={t('workHub.pageAria')}>
        <aside className="workhub-account-rail" aria-label={t('workHub.account.aria')}>
          <header className="workhub-brand">
            <span className="workhub-brand__mark" aria-hidden="true"><Radio size={17} /></span>
            <span>
              <strong>{t('workHub.title')}</strong>
              <small>{t('workHub.brandEyebrow')}</small>
            </span>
          </header>

          <section className="workhub-account-card">
            <Avatar imageUrl={accountImage} name={accountName} kind="person" size="large" />
            <div className="workhub-account-card__copy">
              <span>{t('workHub.account.current')}</span>
              <strong>{accountName}</strong>
              <small>{user?.email ?? t('workHub.account.cached')}</small>
            </div>
            <span className="workhub-account-scope">{t('workHub.account.currentDevice')}</span>
          </section>

          <div className="workhub-rail-heading">
            <div>
              <span>{t('workHub.ai.eyebrow')}</span>
              <h2>{t('workHub.ai.title')}</h2>
            </div>
            <span className="workhub-count-badge">{aiInstances.length}</span>
          </div>

          <label className="workhub-search">
            <Search size={15} aria-hidden="true" />
            <span className="sr-only">{t('workHub.ai.searchLabel')}</span>
            <input value={aiQuery} onChange={(event) => setAIQuery(event.target.value)} placeholder={t('workHub.ai.searchPlaceholder')} />
          </label>

          <div className="workhub-ai-list" aria-busy={directoryState === 'loading'}>
            {filteredAIs.map((ai) => {
              const aiId = getAIId(ai)
              const isSelected = aiId === selectedAIId
              return (
                <button
                  key={aiId}
                  type="button"
                  className={isSelected ? 'workhub-ai-row is-selected' : 'workhub-ai-row'}
                  onClick={() => handleSelectAI(ai)}
                  aria-pressed={isSelected}
                >
                  <Avatar imageUrl={ai.profile_image_url} name={ai.name} kind="ai" aiInstanceId={aiId} />
                  <span className="workhub-ai-row__copy">
                    <strong>{ai.name}</strong>
                    <small>{ai.category || t('workHub.ai.uncategorized')}</small>
                  </span>
                  <ChevronRight size={15} aria-hidden="true" />
                </button>
              )
            })}
            {directoryState === 'ready' && filteredAIs.length === 0 ? (
              <div className="workhub-empty-compact"><Bot size={18} /><span>{t('workHub.ai.empty')}</span></div>
            ) : null}
          </div>

          <footer className="workhub-rail-footer">
            <button
              type="button"
              className="workhub-footer-action workhub-studio-link"
              onClick={() => openWorkspaceInNewTab('studio')}
              title={t('dashboard.header.openStudioInNewTab')}
            >
              <Workflow size={15} />
              <span>{t('dashboard.header.openStudio')}</span>
            </button>
            <div className="workhub-utility-row" role="group" aria-label={t('workHub.controls.aria')}>
              <button type="button" onClick={() => setTheme(nextTheme)} title={t('workHub.controls.theme')}>
                {theme === 'dark' ? <Sun size={15} /> : <Moon size={15} />}
                <span>{nextTheme === 'dark' ? t('theme.dark') : t('theme.light')}</span>
              </button>
              <button type="button" onClick={() => setLocale(nextLocale)} title={t('workHub.controls.language')}>
                <Languages size={15} />
                <span>{nextLocale.toUpperCase()}</span>
              </button>
            </div>
            <button type="button" className="workhub-footer-action workhub-logout" onClick={handleLogout}>
              <LogOut size={15} />
              <span>{t('workHub.account.logout')}</span>
            </button>
          </footer>
        </aside>

        <aside className="workhub-session-rail" aria-label={t('workHub.sessions.aria')}>
          <header className="workhub-session-header">
            <div>
              <span>{selectedAI?.name ?? t('workHub.sessions.noAI')}</span>
              <h2>{t('workHub.sessions.title')}</h2>
            </div>
            <button type="button" className="workhub-icon-button" onClick={handleRefresh} disabled={directoryState === 'loading' || sessionState === 'loading'} aria-label={t('workHub.sessions.refresh')}>
              <RefreshCw className={directoryState === 'loading' || sessionState === 'loading' ? 'workhub-spin' : ''} size={16} />
            </button>
          </header>

          <label className="workhub-search workhub-search--sessions">
            <Search size={15} aria-hidden="true" />
            <span className="sr-only">{t('workHub.sessions.searchLabel')}</span>
            <input value={sessionQuery} onChange={(event) => setSessionQuery(event.target.value)} placeholder={t('workHub.sessions.searchPlaceholder')} />
          </label>

          <div className="workhub-session-meta">
            <span>{t('workHub.sessions.count', { count: sessions.length })}</span>
            <span><Clock3 size={13} />{t('workHub.truth.snapshot')}</span>
          </div>

          <div className="workhub-session-list" aria-busy={sessionState === 'loading'}>
            {sessionState === 'loading' ? (
              <div className="workhub-empty-compact"><RefreshCw className="workhub-spin" size={18} /><span>{t('workHub.sessions.loading')}</span></div>
            ) : null}
            {sessionState !== 'loading' && filteredSessions.map((session) => {
              const isSelected = session.session_id === selectedSessionId
              const status = session.execution_status
              const isRuntimeActive = status === 'queued' || status === 'streaming' || status === 'hitl' || (session.runtime_active_count ?? 0) > 0
              const timestamp = formatDateTime(locale, session.last_message_time || session.updated_at || session.created_at)
              return (
                <button
                  key={session.session_id}
                  type="button"
                  className={isSelected ? 'workhub-session-row is-selected' : 'workhub-session-row'}
                  onClick={() => handleSelectSession(session)}
                  aria-pressed={isSelected}
                >
                  <span className={isRuntimeActive ? 'workhub-session-pulse is-active' : 'workhub-session-pulse'} aria-hidden="true" />
                  <span className="workhub-session-row__copy">
                    <span className="workhub-session-row__topline">
                      <strong>{session.name?.trim() || t('workHub.sessions.untitled')}</strong>
                      {timestamp ? <time>{timestamp}</time> : null}
                    </span>
                    <small>{session.preview?.trim() || t('workHub.sessions.noPreview')}</small>
                    <span className="workhub-session-row__facts">
                      <span>{t('workHub.sessions.messages', { count: session.display_message_count ?? session.message_count ?? 0 })}</span>
                      {status ? <span>{t(SESSION_STATUS_KEYS[status])}</span> : null}
                    </span>
                  </span>
                </button>
              )
            })}
            {sessionState === 'ready' && filteredSessions.length === 0 ? (
              <div className="workhub-empty-compact"><MessageCircle size={18} /><span>{t('workHub.sessions.empty')}</span></div>
            ) : null}
          </div>
        </aside>

        <section className="workhub-stage" aria-live="polite">
          {errorMessage ? (
            <div className="workhub-error-banner" role="alert">
              <CircleAlert size={17} />
              <span>{errorMessage}</span>
              <button type="button" onClick={handleRefresh}>{t('workHub.retry')}</button>
            </div>
          ) : null}

          {!selectedAI || !selectedSession ? (
            <div className="workhub-stage-empty">
              <span className="workhub-stage-empty__icon"><UsersRound size={28} /></span>
              <span>{t('workHub.empty.eyebrow')}</span>
              <h1>{aiInstances.length === 0 ? t('workHub.empty.noAI') : t('workHub.empty.selectSession')}</h1>
              <p>{t('workHub.empty.description')}</p>
            </div>
          ) : (
            <>
              <header className="workhub-group-header">
                <div className="workhub-group-identity">
                  <Avatar imageUrl={selectedAI.profile_image_url} name={selectedAI.name} kind="ai" aiInstanceId={getAIId(selectedAI)} size="large" />
                  <div>
                    <span className="workhub-eyebrow">
                      <i className={active ? 'is-active' : ''} />
                      {t('workHub.detail.eyebrow')}
                    </span>
                    <h1>{selectedSession.name?.trim() || t('workHub.sessions.untitled')}</h1>
                    <p>{selectedAI.name} · {t('workHub.detail.sessionAI')}</p>
                  </div>
                </div>
                <div className="workhub-group-actions">
                  <button
                    type="button"
                    className={subscribed ? 'workhub-subscribe is-active' : 'workhub-subscribe'}
                    onClick={handleToggleSubscription}
                    aria-pressed={subscribed}
                    disabled={subscriptionActionDisabled}
                    title={subscriptionActionDisabled ? t('workHub.detail.runtimeTrackingTitle') : undefined}
                  >
                    {subscribed ? <BellOff size={16} /> : <Bell size={16} />}
                    <span>{subscriptionActionDisabled
                      ? t('workHub.detail.runtimeTracking')
                      : subscribed
                        ? t('workHub.detail.unsubscribe')
                        : t('workHub.detail.subscribe')}</span>
                  </button>
                  <button type="button" className="workhub-primary-action" onClick={handleOpenChat}>
                    <MessageCircle size={16} />
                    <span>{t('workHub.detail.openChat')}</span>
                  </button>
                </div>
              </header>

              <div className="workhub-truth-strip">
                <span><Clock3 size={14} />{t('workHub.truth.manualRefresh')}</span>
                <span><Bell size={14} />{t('workHub.truth.canonicalObservation')}</span>
                <span><Activity size={14} />{active ? t('workHub.truth.active') : t('workHub.truth.resting')}</span>
              </div>

              {detailNoticeMessage ? <div className="workhub-detail-notice"><CircleAlert size={15} />{detailNoticeMessage}</div> : null}

              <div className="workhub-stage-grid">
                <div className="workhub-main-column">
                  <section className="workhub-panel workhub-team-panel">
                    <div className="workhub-panel-heading">
                      <div><span>{t('workHub.team.eyebrow')}</span><h2>{t('workHub.team.title')}</h2></div>
                      <span>{t('workHub.team.count', { count: 1 + (group?.workers.length ?? 0) + (group?.participants.length ?? 0) })}</span>
                    </div>
                    {detailState === 'loading' ? (
                      <div className="workhub-panel-loading"><RefreshCw className="workhub-spin" size={18} />{t('workHub.detail.loading')}</div>
                    ) : (
                      <div className="workhub-team-grid">
                        <article className="workhub-member-card workhub-member-card--session-ai">
                          <Avatar imageUrl={group?.sessionAI.profileImageUrl || selectedAI.profile_image_url} name={selectedAI.name} kind="ai" aiInstanceId={group?.sessionAI.aiInstanceId || getAIId(selectedAI)} />
                          <div><span>{t('workHub.team.sessionAI')}</span><strong>{selectedAI.name}</strong><small>{t('workHub.team.residentAI')}</small></div>
                          <Bot size={16} aria-hidden="true" />
                        </article>
                        {(group?.workers ?? []).map((worker) => {
                          const workerName = worker.name || t('workHub.team.workerFallback')
                          const content = (
                            <>
                              <Avatar imageUrl={worker.profileImageUrl} name={workerName} kind="ai" aiInstanceId={worker.aiInstanceId} />
                              <div><span>{t('workHub.team.calledWorker')}</span><strong>{workerName}</strong><small>{worker.taskSummary || worker.childSessionName || t('workHub.team.workerTaskFallback')}</small></div>
                              <span className={`workhub-worker-state workhub-worker-state--${worker.status}`}>{t(WORKER_STATUS_KEYS[worker.status])}</span>
                            </>
                          )
                          return worker.childSessionId ? (
                            <button
                              key={worker.id}
                              type="button"
                              className="workhub-member-card workhub-member-card--openable"
                              onClick={() => handleOpenWorker(worker)}
                              aria-label={t('workHub.team.openWorkerAria', { name: workerName })}
                            >
                              {content}
                            </button>
                          ) : (
                            <article key={worker.id} className="workhub-member-card">
                              {content}
                            </article>
                          )
                        })}
                        {(group?.participants ?? []).map((participant) => {
                          const participantName = participant.name || t('workHub.team.personFallback')
                          const isOwner = participant.kind === 'owner_user'
                          return (
                            <article key={participant.key} className="workhub-member-card workhub-member-card--person">
                              <Avatar imageUrl={isOwner ? accountImage : null} name={participantName} kind="person" />
                              <div><span>{isOwner ? t('workHub.activity.actors.owner') : t('workHub.team.observedSender')}</span><strong>{participantName}</strong><small>{t('workHub.team.historyProjection')}</small></div>
                              <UserRound size={16} aria-hidden="true" />
                            </article>
                          )
                        })}
                        {(group?.workers.length ?? 0) === 0 && (group?.participants.length ?? 0) === 0 ? (
                          <div className="workhub-team-empty">{t('workHub.team.noAdditionalActors')}</div>
                        ) : null}
                      </div>
                    )}
                  </section>

                  <section className="workhub-panel workhub-activity-panel">
                    <div className="workhub-panel-heading">
                      <div><span>{t('workHub.activity.eyebrow')}</span><h2>{t('workHub.activity.title')}</h2></div>
                      <span>{t('workHub.activity.count', { count: group?.activity.length ?? 0 })}</span>
                    </div>
                    <div className="workhub-activity-feed">
                      {detailState === 'loading' ? (
                        <div className="workhub-panel-loading"><RefreshCw className="workhub-spin" size={18} />{t('workHub.activity.loading')}</div>
                      ) : null}
                      {detailState !== 'loading' && (group?.activity ?? []).map((item) => (
                        <article key={item.key} className={`workhub-activity-item workhub-activity-item--${item.actorKind}`}>
                          <span className="workhub-activity-item__avatar">
                            {item.actorKind === 'owner_user' || item.actorKind === 'external_user' ? <UserRound size={16} /> : <Bot size={16} />}
                          </span>
                          <div>
                            <header>
                              <strong>{item.actorName || t(ACTOR_LABEL_KEYS[item.actorKind])}</strong>
                              <span>{t(ACTOR_LABEL_KEYS[item.actorKind])}</span>
                              {formatDateTime(locale, item.timestamp) ? <time>{formatDateTime(locale, item.timestamp)}</time> : null}
                            </header>
                            <p>{item.content}</p>
                          </div>
                        </article>
                      ))}
                      {detailState !== 'loading' && (group?.activity.length ?? 0) === 0 ? (
                        <div className="workhub-feed-empty"><Activity size={20} /><span>{t('workHub.activity.empty')}</span></div>
                      ) : null}
                    </div>
                  </section>
                </div>

                <aside className="workhub-context-column">
                  <section className="workhub-panel workhub-context-card">
                    <span className="workhub-context-card__icon"><UsersRound size={18} /></span>
                    <span>{t('workHub.people.eyebrow')}</span>
                    <h2>{t('workHub.people.title')}</h2>
                    <p>{t('workHub.people.description')}</p>
                    <button type="button" disabled title={t('workHub.people.unavailableTitle')}>
                      <MessageCircle size={15} />
                      {t('workHub.people.directMessage')}
                    </button>
                    <small>{t('workHub.people.unavailable')}</small>
                  </section>

                  <section className="workhub-panel workhub-context-card">
                    <span className="workhub-context-card__icon"><Bell size={18} /></span>
                    <span>{t('workHub.subscription.eyebrow')}</span>
                    <h2>{subscribed ? t('workHub.subscription.tracking') : t('workHub.subscription.notTracking')}</h2>
                    <p>{subscriptionActionDisabled
                      ? t('workHub.subscription.runtimeDescription')
                      : t('workHub.subscription.description')}</p>
                    <div className="workhub-subscription-state">
                      <i className={subscribed ? 'is-active' : ''} />
                      {subscribed ? t('workHub.subscription.localActive') : t('workHub.subscription.localInactive')}
                    </div>
                  </section>
                </aside>
              </div>
            </>
          )}
        </section>
      </main>
    </StudioDesktopWindowFrame>
  )
}

export default WorkHubWorkspace
