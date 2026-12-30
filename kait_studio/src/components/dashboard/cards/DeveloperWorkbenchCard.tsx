import { useCallback, useMemo, useState } from 'react'
import { Check, Code2, Copy, Eye, EyeOff, Loader2, RefreshCw } from 'lucide-react'
import { dashboardApi } from '../services/dashboardApi'
import { useDashboardMetrics } from '../context/DashboardMetricsContext'
import { useTranslation } from '../../../locales'
import { buildWorkspaceUrl } from '../../../utils/workspaceMode'
import {
  applyReactScanQueryOverrideToUrl,
  buildReactScanReloadUrl,
  isReactScanDesktopContext,
  isReactScanPublicMobileContext,
  isReactScanTopLevelWindow,
  readReactScanStorageOverride,
  resolveReactScanState,
  writeReactScanStorageOverride,
} from '../../../utils/reactScan'
import { isStartupSafeModeEnabled } from '../../../utils/startupFlags'

function maskToken(value: string): string {
  if (value.length <= 16) return `${value.slice(0, 6)}...${value.slice(-2)}`
  return `${value.slice(0, 10)}...${value.slice(-8)}`
}

function getReactScanStatusToneClass(options: {
  enabled: boolean
  blocked: boolean
}): string {
  if (options.blocked) {
    return 'border-status-warning/30 bg-status-warning/10 text-status-warning'
  }

  if (options.enabled) {
    return 'border-status-success/30 bg-status-success/10 text-status-success'
  }

  return 'border-ide-border/80 bg-ide-bg-secondary/50 text-ide-muted'
}

export default function DeveloperWorkbenchCard() {
  const { t } = useTranslation()
  const [showToken, setShowToken] = useState(false)
  const [copied, setCopied] = useState(false)
  const { metrics, loading: metricsLoading, refresh: refreshMetrics } = useDashboardMetrics()

  const token = dashboardApi.getToken() || ''
  const apiBase = dashboardApi.getApiBase()

  const displayedToken = useMemo(() => {
    if (!token) return t('dashboard.developerWorkbench.noActiveToken')
    return showToken ? token : maskToken(token)
  }, [showToken, t, token])

  const daysTogether = metrics?.journey.days_since_signup ?? 0
  const generatedAt = useMemo(() => {
    if (!metrics?.generated_at) return '-'
    const parsed = new Date(metrics.generated_at)
    if (Number.isNaN(parsed.getTime())) return '-'
    return parsed.toLocaleString()
  }, [metrics?.generated_at])

  const reactScanState = useMemo(() => {
    if (typeof window === 'undefined') {
      return resolveReactScanState({
        search: null,
        safeModeEnabled: false,
        publicMobileContext: false,
        desktopContext: false,
        topLevelWindow: false,
        storageOverride: null,
        envOverride: import.meta.env.VITE_REACT_SCAN ?? null,
        dev: import.meta.env.DEV,
        prod: import.meta.env.PROD,
      })
    }

    return resolveReactScanState({
      search: window.location.search,
      safeModeEnabled: isStartupSafeModeEnabled(),
      publicMobileContext: isReactScanPublicMobileContext({
        search: window.location.search,
        hostname: window.location.hostname,
      }),
      desktopContext: isReactScanDesktopContext({
        search: window.location.search,
        isElectronBridge: window.kaitDesktop?.isElectron === true,
      }),
      topLevelWindow: isReactScanTopLevelWindow(window),
      storageOverride: readReactScanStorageOverride(window.localStorage),
      envOverride: import.meta.env.VITE_REACT_SCAN ?? null,
      dev: import.meta.env.DEV,
      prod: import.meta.env.PROD,
    })
  }, [])

  const reactScanStatusLabel = useMemo(() => {
    if (reactScanState.blockedReason !== null) {
      return t('dashboard.developerWorkbench.reactScan.status.blocked')
    }

    if (reactScanState.enabled) {
      return t('dashboard.developerWorkbench.reactScan.status.enabled')
    }

    return t('dashboard.developerWorkbench.reactScan.status.disabled')
  }, [reactScanState.blockedReason, reactScanState.enabled, t])

  const reactScanBlockedReasonLabel = useMemo(() => {
    if (reactScanState.blockedReason === 'safe_mode') {
      return t('dashboard.developerWorkbench.reactScan.blockedReasons.safeMode')
    }

    if (reactScanState.blockedReason === 'public_mobile') {
      return t('dashboard.developerWorkbench.reactScan.blockedReasons.publicMobile')
    }

    if (reactScanState.blockedReason === 'iframe') {
      return t('dashboard.developerWorkbench.reactScan.blockedReasons.iframe')
    }

    return null
  }, [reactScanState.blockedReason, t])

  const reactScanSourceLabel = useMemo(() => {
    return t(`dashboard.developerWorkbench.reactScan.source.${reactScanState.source}` as const)
  }, [reactScanState.source, t])

  const reactScanStoredPreferenceLabel = useMemo(() => {
    if (reactScanState.storageOverride === true) {
      return t('dashboard.developerWorkbench.reactScan.storage.enabled')
    }

    if (reactScanState.storageOverride === false) {
      return t('dashboard.developerWorkbench.reactScan.storage.disabled')
    }

    return t('dashboard.developerWorkbench.reactScan.storage.auto')
  }, [reactScanState.storageOverride, t])

  const copyToken = async () => {
    if (!token) return
    try {
      await navigator.clipboard.writeText(token)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      setCopied(false)
    }
  }

  const applyReactScanOverride = useCallback((value: boolean | null, nextWorkspace?: 'studio') => {
    if (typeof window === 'undefined') return

    writeReactScanStorageOverride(value, window.localStorage)

    if (nextWorkspace === 'studio') {
      const workspaceUrl = buildWorkspaceUrl('studio', {
        pathname: window.location.pathname,
        search: window.location.search,
      })
      const absoluteUrl = new URL(workspaceUrl, window.location.href).toString()
      window.location.assign(applyReactScanQueryOverrideToUrl(absoluteUrl, value))
      return
    }

    window.location.assign(buildReactScanReloadUrl(window.location.href))
  }, [])

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Code2 size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.developerWorkbench.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.developerWorkbench.refreshMetrics')}
          onClick={refreshMetrics}
          disabled={metricsLoading}
        >
          {metricsLoading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        </button>
      </header>

      <div className="grid gap-3 xl:grid-cols-[minmax(0,1.15fr)_minmax(18rem,0.85fr)]">
        <article className="overflow-hidden rounded-xl bg-ide-bg-secondary/40 px-3">
          <dl className="divide-y divide-ide-border/70">
            <div className="grid gap-1 py-3 sm:grid-cols-[9rem_minmax(0,1fr)] sm:items-center">
              <dt className="dashboard-eyebrow">{t('dashboard.developerWorkbench.apiBase')}</dt>
              <dd className="break-all font-mono text-xs font-medium text-ide-text">{apiBase}</dd>
            </div>
            <div className="grid gap-1 py-3 sm:grid-cols-[9rem_minmax(0,1fr)] sm:items-center">
              <dt className="dashboard-eyebrow">{t('dashboard.developerWorkbench.sessionScope')}</dt>
              <dd>
                <p className="text-xs font-medium text-ide-text">
                  {t('dashboard.developerWorkbench.joinedDaysAgo', { days: daysTogether })}
                </p>
                <p className="mt-0.5 text-[11px] text-ide-muted">
                  {t('dashboard.developerWorkbench.metricsRefreshed', { time: generatedAt })}
                </p>
              </dd>
            </div>
          </dl>
        </article>

        <article className="dashboard-list-panel flex min-w-0 flex-col justify-between gap-3">
          <div>
            <p className="dashboard-eyebrow">{t('dashboard.developerWorkbench.sessionToken')}</p>
            <p className="mt-1 break-all font-mono text-xs font-medium text-ide-text">{displayedToken}</p>
          </div>
          <div className="flex items-center gap-1">
            <button
              type="button"
              className="btn-icon"
              title={t('dashboard.developerWorkbench.toggleTokenVisibility')}
              aria-label={t('dashboard.developerWorkbench.toggleTokenVisibility')}
              onClick={() => setShowToken((prev) => !prev)}
            >
              {showToken ? <EyeOff size={14} /> : <Eye size={14} />}
            </button>
            <button
              type="button"
              className="btn-icon"
              title={t('dashboard.developerWorkbench.copyToken')}
              aria-label={t('dashboard.developerWorkbench.copyToken')}
              onClick={copyToken}
              disabled={!token}
            >
              {copied ? <Check size={14} /> : <Copy size={14} />}
            </button>
          </div>
        </article>
      </div>

      <article className="mt-3 rounded-xl border border-ide-border/70 px-4 py-3">
        <div className="flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
          <div className="min-w-0 max-w-3xl">
            <p className="dashboard-eyebrow">{t('dashboard.developerWorkbench.reactScan.eyebrow')}</p>
            <div className="mt-1.5 flex flex-wrap items-center gap-2">
              <span
                className={[
                  'inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em]',
                  getReactScanStatusToneClass({
                    enabled: reactScanState.enabled,
                    blocked: reactScanState.blockedReason !== null,
                  }),
                ].join(' ')}
              >
                {reactScanStatusLabel}
              </span>
              <span className="text-[11px] font-medium text-ide-muted">{reactScanSourceLabel}</span>
            </div>
            <p className="mt-2 text-xs leading-5 text-ide-muted">
              {t('dashboard.developerWorkbench.reactScan.caption')}
            </p>
          </div>

          <div className="flex shrink-0 flex-wrap gap-2">
            <button
              type="button"
              className="btn-primary"
              onClick={() => applyReactScanOverride(!reactScanState.enabled)}
            >
              {reactScanState.enabled
                ? t('dashboard.developerWorkbench.reactScan.actions.disableAndReload')
                : t('dashboard.developerWorkbench.reactScan.actions.enableAndReload')}
            </button>
            {!reactScanState.enabled && (
              <button
                type="button"
                className="btn-secondary"
                onClick={() => applyReactScanOverride(true, 'studio')}
              >
                {t('dashboard.developerWorkbench.reactScan.actions.enableAndOpenStudio')}
              </button>
            )}
            <button
              type="button"
              className="btn-secondary"
              onClick={() => applyReactScanOverride(null)}
              disabled={reactScanState.storageOverride === null}
            >
              {t('dashboard.developerWorkbench.reactScan.actions.resetOverride')}
            </button>
          </div>
        </div>

        <dl className="mt-4 grid gap-3 border-t border-ide-border/70 pt-3 sm:grid-cols-3">
          <div>
            <dt className="dashboard-eyebrow">{t('dashboard.developerWorkbench.reactScan.currentState')}</dt>
            <dd className="mt-1 text-xs font-medium text-ide-text">{reactScanStatusLabel}</dd>
          </div>
          <div>
            <dt className="dashboard-eyebrow">{t('dashboard.developerWorkbench.reactScan.currentOverride')}</dt>
            <dd className="mt-1 text-xs font-medium text-ide-text">{reactScanStoredPreferenceLabel}</dd>
          </div>
          <div>
            <dt className="dashboard-eyebrow">{t('dashboard.developerWorkbench.reactScan.blockedReasonLabel')}</dt>
            <dd className="mt-1 text-xs font-medium text-ide-text">
              {reactScanBlockedReasonLabel || t('dashboard.developerWorkbench.reactScan.notBlocked')}
            </dd>
          </div>
        </dl>

        <p className="mt-3 text-[11px] leading-5 text-ide-muted">
          {t('dashboard.developerWorkbench.reactScan.liveOverlayNote')}
        </p>
      </article>

      <details className="mt-3 rounded-xl bg-ide-bg-secondary/35 px-3 py-2.5">
        <summary className="cursor-pointer select-none text-xs font-medium text-ide-text">
          {t('dashboard.developerWorkbench.referenceEndpoints')}
          <span className="ml-2 text-[11px] font-normal text-ide-muted">
            {t('dashboard.developerWorkbench.referenceEndpointsSummary')}
          </span>
        </summary>
        <div className="mt-3 grid gap-1 border-t border-ide-border/70 pt-3 font-mono text-[11px] text-ide-muted sm:grid-cols-2">
          <p>GET /api/v1/auth/me</p>
          <p>GET /api/v1/dashboard/metrics</p>
          <p>GET /api/v1/ai-instances/</p>
          <p>GET /api/v1/users/me/api-keys</p>
          <p>GET /api/v1/users/me/env</p>
          <p>GET /api/v1/system/runtime-flags</p>
          <p>GET /api/v1/system/logs/entries</p>
          <p>GET /api/v1/system/logs/stream</p>
        </div>
      </details>
    </section>
  )
}
