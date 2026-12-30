import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link2, Loader2, RefreshCw, ShieldCheck, Unlink2 } from 'lucide-react'
import {
  dashboardApi,
  type DashboardSocialAuthAccount,
  type DashboardSocialAuthAuditEvent,
  type DashboardSocialAuthCallbackMessage,
} from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

const CALLBACK_EVENT_TYPE = 'kait_social_auth_callback'
const POPUP_NAME_PREFIX = 'kait-social-auth'

function formatLinkedAt(value?: number | null): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function formatAuditAt(value: number): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function buildPopupFeatures(width = 520, height = 700): string {
  const left = Math.max(0, Math.floor((window.screen.width - width) / 2))
  const top = Math.max(0, Math.floor((window.screen.height - height) / 2))
  return `popup=yes,width=${width},height=${height},left=${left},top=${top},resizable=yes,scrollbars=yes`
}

export default function SocialAuthCard() {
  const { t } = useTranslation()
  const [accounts, setAccounts] = useState<DashboardSocialAuthAccount[]>([])
  const [auditEvents, setAuditEvents] = useState<DashboardSocialAuthAuditEvent[]>([])
  const [loading, setLoading] = useState(false)
  const [pendingProvider, setPendingProvider] = useState<string | null>(null)
  const [pendingAction, setPendingAction] = useState<'link' | 'unlink' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const popupRef = useRef<Window | null>(null)
  const popupWatcherRef = useRef<number | null>(null)
  const pendingProviderRef = useRef<string | null>(null)
  const allowedCallbackOriginsRef = useRef<Set<string>>(new Set([window.location.origin]))

  const clearPopupWatcher = useCallback(() => {
    if (popupWatcherRef.current !== null) {
      window.clearInterval(popupWatcherRef.current)
      popupWatcherRef.current = null
    }
  }, [])

  const closePopup = useCallback(() => {
    clearPopupWatcher()
    const popup = popupRef.current
    popupRef.current = null
    if (popup && !popup.closed) {
      popup.close()
    }
  }, [clearPopupWatcher])

  const loadSocialState = useCallback(async () => {
    try {
      setLoading(true)
      const [nextAccounts, nextAudit] = await Promise.all([
        dashboardApi.listSocialAuthAccounts(),
        dashboardApi.listSocialAuthAudit(20),
      ])
      setAccounts(nextAccounts)
      setAuditEvents(nextAudit)
    } catch (err: any) {
      setError(err?.message || t('dashboard.socialAuth.errors.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    void loadSocialState()
  }, [loadSocialState])

  useEffect(() => {
    allowedCallbackOriginsRef.current = new Set([window.location.origin])

    const resolveAllowedOrigins = async () => {
      if (window.kaitDesktop?.isElectron !== true) return
      try {
        const appInfo = await window.kaitDesktop.getAppInfo()
        const engineUrl = String(appInfo?.engineUrl || '').trim()
        if (!engineUrl) return
        const engineOrigin = new URL(engineUrl).origin
        allowedCallbackOriginsRef.current.add(engineOrigin)
      } catch {
        // Keep current origin only when engine origin is unavailable.
      }
    }

    void resolveAllowedOrigins()
  }, [])

  useEffect(() => {
    const handleMessage = (event: MessageEvent<DashboardSocialAuthCallbackMessage>) => {
      if (!allowedCallbackOriginsRef.current.has(event.origin)) return
      const payload = event.data
      if (!payload || typeof payload !== 'object') return
      if (payload.type !== CALLBACK_EVENT_TYPE) return
      if (pendingProviderRef.current && payload.provider !== pendingProviderRef.current) return

      closePopup()
      pendingProviderRef.current = null
      setPendingProvider(null)
      setPendingAction(null)

      if (payload.status === 'success') {
        setError(null)
        setMessage(payload.message || t('dashboard.socialAuth.messages.linked'))
      } else {
        setMessage(null)
        setError(payload.message || t('dashboard.socialAuth.errors.linkFailed'))
      }

      void loadSocialState()
    }

    window.addEventListener('message', handleMessage)
    return () => {
      window.removeEventListener('message', handleMessage)
      closePopup()
    }
  }, [closePopup, loadSocialState, t])

  const handleStartLink = useCallback(
    async (provider: string) => {
      setError(null)
      setMessage(null)

      try {
        const start = await dashboardApi.startSocialAuthLink(provider, {
          source: 'dashboard_account',
        })
        const popup = window.open(
          start.authorization_url,
          `${POPUP_NAME_PREFIX}-${provider}`,
          buildPopupFeatures()
        )
        if (!popup) {
          throw new Error(t('dashboard.socialAuth.errors.popupBlocked'))
        }

        popupRef.current = popup
        pendingProviderRef.current = provider
        setPendingProvider(provider)
        setPendingAction('link')
        popup.focus()

        clearPopupWatcher()
        popupWatcherRef.current = window.setInterval(() => {
          const activePopup = popupRef.current
          if (!activePopup || activePopup.closed) {
            clearPopupWatcher()
            popupRef.current = null
            if (pendingProviderRef.current) {
              pendingProviderRef.current = null
              setPendingProvider(null)
              setPendingAction(null)
              setError(t('dashboard.socialAuth.errors.popupClosed'))
            }
          }
        }, 500)
      } catch (err: any) {
        pendingProviderRef.current = null
        setPendingProvider(null)
        setPendingAction(null)
        setError(err?.message || t('dashboard.socialAuth.errors.startLinkFailed', { provider }))
      }
    },
    [clearPopupWatcher, t]
  )

  const handleUnlink = useCallback(
    async (provider: string) => {
      const ok = window.confirm(t('dashboard.socialAuth.confirmUnlink', { provider }))
      if (!ok) return

      setError(null)
      setMessage(null)
      setPendingProvider(provider)
      setPendingAction('unlink')

      try {
        const response = await dashboardApi.unlinkSocialAuth(provider)
        setMessage(response.message || t('dashboard.socialAuth.messages.unlinked'))
        await loadSocialState()
      } catch (err: any) {
        setError(err?.message || t('dashboard.socialAuth.errors.unlinkFailed', { provider }))
      } finally {
        setPendingProvider(null)
        setPendingAction(null)
      }
    },
    [loadSocialState, t]
  )

  const sortedAccounts = useMemo(
    () => [...accounts].sort((a, b) => a.display_name.localeCompare(b.display_name)),
    [accounts]
  )
  const sortedAuditEvents = useMemo(
    () => [...auditEvents].sort((a, b) => b.created_at - a.created_at),
    [auditEvents]
  )

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Link2 size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.socialAuth.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.socialAuth.refreshTitle')}
          onClick={loadSocialState}
          disabled={loading}
        >
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
        </button>
      </header>

      <div className="dashboard-list-panel mb-3">
        <p className="dashboard-support-copy">{t('dashboard.socialAuth.description')}</p>
      </div>

      <div className="space-y-1.5">
        {sortedAccounts.map((account) => {
          const isPending = pendingProvider === account.provider
          const linking = isPending && pendingAction === 'link'
          const unlinking = isPending && pendingAction === 'unlink'
          return (
            <article key={account.provider} className="dashboard-list-panel">
              <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <p className="text-sm font-medium text-ide-text">{account.display_name}</p>
                    {!account.linked && (
                      <span className="chip text-[10px] opacity-70">{t('dashboard.socialAuth.notLinked')}</span>
                    )}
                    {account.email_verified && (
                      <span className="chip text-[10px]">{t('dashboard.socialAuth.verified')}</span>
                    )}
                  </div>
                  <p className="mt-1 text-xs text-ide-muted">
                    {account.linked
                      ? t('dashboard.socialAuth.linkedAt', { time: formatLinkedAt(account.linked_at) })
                      : t('dashboard.socialAuth.notLinked')}
                  </p>
                  {account.email && (
                    <p className="mt-1 text-xs text-ide-muted break-all">{account.email}</p>
                  )}
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    className={account.linked ? 'btn-secondary' : 'btn-primary'}
                    onClick={() => handleStartLink(account.provider)}
                    disabled={Boolean(pendingProvider)}
                  >
                    {linking ? <Loader2 size={14} className="animate-spin" /> : <ShieldCheck size={14} />}
                    <span>
                      {linking
                        ? t('dashboard.socialAuth.actions.linking')
                        : account.linked
                          ? t('dashboard.socialAuth.actions.reconnect')
                          : t('dashboard.socialAuth.actions.connect')}
                    </span>
                  </button>
                  {account.linked && (
                    <button
                      type="button"
                      className="btn-danger"
                      onClick={() => handleUnlink(account.provider)}
                      disabled={Boolean(pendingProvider)}
                    >
                      {unlinking ? <Loader2 size={14} className="animate-spin" /> : <Unlink2 size={14} />}
                      <span>{unlinking ? t('dashboard.socialAuth.actions.unlinking') : t('dashboard.socialAuth.actions.unlink')}</span>
                    </button>
                  )}
                </div>
              </div>
            </article>
          )
        })}
        {!loading && sortedAccounts.length === 0 && (
          <p className="text-xs text-ide-muted">{t('dashboard.socialAuth.emptyProviders')}</p>
        )}
      </div>

      <div className="dashboard-list-panel mt-3">
        <p className="dashboard-eyebrow mb-2">{t('dashboard.socialAuth.auditTitle')}</p>
        <div className="space-y-1.5">
          {sortedAuditEvents.slice(0, 8).map((event) => (
            <div key={event.event_id} className="rounded-md border border-ide-border/60 px-2.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5 text-ide-text">
                <span>{event.provider}</span>
                <span className="text-ide-muted">·</span>
                <span>{event.action}</span>
                <span className="text-ide-muted">·</span>
                <span>{event.status}</span>
              </div>
              <p className="mt-1 text-[11px] text-ide-muted">{formatAuditAt(event.created_at)}</p>
              {event.reason && <p className="mt-1 text-[11px] text-ide-muted">{event.reason}</p>}
            </div>
          ))}
          {!loading && sortedAuditEvents.length === 0 && (
            <p className="text-xs text-ide-muted">{t('dashboard.socialAuth.emptyAudit')}</p>
          )}
        </div>
      </div>

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}
      {message && <p className="mt-3 text-xs text-status-success">{message}</p>}
    </section>
  )
}
