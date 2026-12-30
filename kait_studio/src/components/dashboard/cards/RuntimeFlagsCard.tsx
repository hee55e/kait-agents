import { useCallback, useEffect, useState } from 'react'
import { Loader2, RefreshCw, ShieldAlert } from 'lucide-react'
import { dashboardApi, type DashboardRuntimeFlags } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

function persistedLabel(
  value: boolean | null | undefined,
  t: (key: any, params?: Record<string, string | number>) => string
): string {
  if (value === true) return t('dashboard.runtimeFlags.persisted.env')
  if (value === false) return t('dashboard.runtimeFlags.persisted.memory')
  return t('dashboard.runtimeFlags.persisted.unknown')
}

export default function RuntimeFlagsCard() {
  const { t } = useTranslation()
  const [flags, setFlags] = useState<DashboardRuntimeFlags | null>(null)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)

  const loadFlags = useCallback(async () => {
    try {
      setLoading(true)
      setError(null)
      const result = await dashboardApi.getRuntimeFlags()
      setFlags(result)
    } catch (err: unknown) {
      if (err instanceof Error && err.message) {
        setError(err.message)
      } else {
        setError(t('dashboard.runtimeFlags.errors.loadFailed'))
      }
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    loadFlags()
  }, [loadFlags])

  const handleToggleUnrestricted = useCallback(async () => {
    if (!flags) return
    try {
      setSaving(true)
      setError(null)
      setSuccess(null)
      const updated = await dashboardApi.updateRuntimeFlags({
        local_unrestricted_sandbox: !flags.local_unrestricted_sandbox,
      })
      setFlags(updated)
      setSuccess(t('dashboard.runtimeFlags.success.updated'))
    } catch (err: unknown) {
      if (err instanceof Error && err.message) {
        setError(err.message)
      } else {
        setError(t('dashboard.runtimeFlags.errors.updateFailed'))
      }
    } finally {
      setSaving(false)
    }
  }, [flags, t])

  const canUpdate = flags?.profile === 'client_local'

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <ShieldAlert size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.runtimeFlags.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.runtimeFlags.refreshTitle')}
          onClick={loadFlags}
          disabled={loading}
        >
          {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
        </button>
      </header>

      {!flags && loading && <p className="text-xs text-ide-muted">{t('dashboard.runtimeFlags.loading')}</p>}

      {flags && (
        <div className="grid gap-3 lg:grid-cols-[minmax(11rem,0.55fr)_minmax(0,1.45fr)] lg:items-center">
          <div className="min-w-0 px-1">
            <p className="dashboard-eyebrow">{t('dashboard.runtimeFlags.capabilityProfile')}</p>
            <p className="mt-1 font-mono text-sm font-semibold text-ide-text">{flags.profile}</p>
          </div>

          <div className="dashboard-list-panel flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <p className="dashboard-eyebrow">{t('dashboard.runtimeFlags.localUnrestrictedSandbox')}</p>
                <span
                  className={[
                    'rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em]',
                    flags.local_unrestricted_sandbox
                      ? 'border-status-success/30 bg-status-success/10 text-status-success'
                      : 'border-ide-border/80 text-ide-muted',
                  ].join(' ')}
                >
                  {flags.local_unrestricted_sandbox
                    ? t('dashboard.runtimeFlags.enabled')
                    : t('dashboard.runtimeFlags.disabled')}
                </span>
                <span className="text-[11px] text-ide-muted">{persistedLabel(flags.persisted, t)}</span>
              </div>
              {!canUpdate && (
                <p className="mt-1.5 text-xs text-status-warning">
                  {t('dashboard.runtimeFlags.clientLocalOnlyWarning')}
                </p>
              )}
            </div>
            <button
              type="button"
              onClick={handleToggleUnrestricted}
              className="btn-secondary shrink-0 self-start sm:self-auto"
              disabled={!canUpdate || saving}
              title={canUpdate
                ? t('dashboard.runtimeFlags.toggleTitle')
                : t('dashboard.runtimeFlags.clientLocalOnlyTitle')}
            >
              {saving ? <Loader2 size={14} className="animate-spin" /> : <ShieldAlert size={14} />}
              <span>{t('dashboard.runtimeFlags.toggle')}</span>
            </button>
          </div>
        </div>
      )}

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}
      {success && <p className="mt-3 text-xs text-status-success">{success}</p>}
    </section>
  )
}
