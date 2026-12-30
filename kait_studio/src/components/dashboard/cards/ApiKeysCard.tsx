import { useCallback, useEffect, useMemo, useState } from 'react'
import { Check, Copy, KeySquare, Loader2, Plus, RotateCw, Trash2 } from 'lucide-react'
import { dashboardApi, type DashboardApiKey } from '../services/dashboardApi'
import { useTranslation } from '../../../locales'

function formatDate(value?: string | null): string {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function parseScopes(input: string): string[] | undefined {
  const tokens = input
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
  return tokens.length > 0 ? tokens : undefined
}

export default function ApiKeysCard() {
  const { t } = useTranslation()
  const [keys, setKeys] = useState<DashboardApiKey[]>([])
  const [loading, setLoading] = useState(false)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [freshKey, setFreshKey] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [form, setForm] = useState({
    name: '',
    description: '',
    scopes: '',
  })

  const loadKeys = useCallback(async () => {
    try {
      setLoading(true)
      setError(null)
      const result = await dashboardApi.listApiKeys()
      setKeys(result || [])
    } catch (err: any) {
      setError(err?.message || t('dashboard.apiKeys.errors.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    loadKeys()
  }, [loadKeys])

  const handleCreate = async () => {
    if (!form.name.trim()) return
    try {
      setCreating(true)
      setError(null)
      const created = await dashboardApi.createApiKey({
        name: form.name.trim(),
        description: form.description.trim() || undefined,
        scopes: parseScopes(form.scopes),
      })
      setFreshKey(created.key)
      setForm({ name: '', description: '', scopes: '' })
      await loadKeys()
    } catch (err: any) {
      setError(err?.message || t('dashboard.apiKeys.errors.createFailed'))
    } finally {
      setCreating(false)
    }
  }

  const handleToggleActive = async (item: DashboardApiKey) => {
    try {
      await dashboardApi.updateApiKey(item.key_id, { is_active: !item.is_active })
      await loadKeys()
    } catch (err: any) {
      setError(err?.message || t('dashboard.apiKeys.errors.updateFailed'))
    }
  }

  const handleDelete = async (keyId: string) => {
    if (!window.confirm(t('dashboard.apiKeys.confirmRevoke'))) return
    try {
      await dashboardApi.deleteApiKey(keyId)
      await loadKeys()
    } catch (err: any) {
      setError(err?.message || t('dashboard.apiKeys.errors.revokeFailed'))
    }
  }

  const sortedKeys = useMemo(() => {
    return [...keys].sort((a, b) => Number(b.is_active) - Number(a.is_active))
  }, [keys])

  const copyFreshKey = async () => {
    if (!freshKey) return
    try {
      await navigator.clipboard.writeText(freshKey)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      setCopied(false)
    }
  }

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense">
      <header className="mb-3 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <KeySquare size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.apiKeys.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.apiKeys.refreshTitle')}
          onClick={loadKeys}
          disabled={loading}
        >
          <RotateCw size={14} className={loading ? 'animate-spin' : ''} />
        </button>
      </header>

      <div className="dashboard-list-panel mb-3">
        <p className="dashboard-support-copy">{t('dashboard.apiKeys.description')}</p>
      </div>

      <div className="grid gap-2 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <label className="block">
          <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.apiKeys.form.keyNameLabel')}</span>
          <input
            type="text"
            value={form.name}
            onChange={(event) => setForm((prev) => ({ ...prev, name: event.target.value }))}
            placeholder={t('dashboard.apiKeys.form.keyNamePlaceholder')}
            className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
          />
        </label>
        <div className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_auto] xl:grid-cols-1">
          <label className="block">
            <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.apiKeys.form.descriptionLabel')}</span>
            <input
              type="text"
              value={form.description}
              onChange={(event) => setForm((prev) => ({ ...prev, description: event.target.value }))}
              placeholder={t('dashboard.apiKeys.form.descriptionPlaceholder')}
              className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
            />
          </label>
          <div className="flex gap-2 xl:justify-between">
            <label className="block flex-1">
              <span className="mb-1 block text-xs text-ide-muted">{t('dashboard.apiKeys.form.scopesLabel')}</span>
              <input
                type="text"
                value={form.scopes}
                onChange={(event) => setForm((prev) => ({ ...prev, scopes: event.target.value }))}
                placeholder={t('dashboard.apiKeys.form.scopesPlaceholder')}
                className="w-full rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
              />
            </label>
            <button type="button" className="btn-primary whitespace-nowrap self-end" onClick={handleCreate} disabled={creating}>
              {creating ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
              <span>{t('dashboard.apiKeys.form.createButton')}</span>
            </button>
          </div>
        </div>
      </div>

      {freshKey && (
        <div className="mt-4 rounded-lg border border-ide-border p-3">
          <p className="mb-1 text-xs font-medium text-ide-text">{t('dashboard.apiKeys.createdHelp')}</p>
          <p className="break-all font-mono text-xs text-ide-accent">{freshKey}</p>
          <div className="mt-2">
            <button type="button" className="btn-icon" onClick={copyFreshKey} title={t('dashboard.apiKeys.copyCreatedKey')}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
            </button>
          </div>
        </div>
      )}

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}

      <div className="mt-4 space-y-2">
        {sortedKeys.map((item) => (
          <article
            key={item.key_id}
            className="rounded-lg border border-ide-border px-3 py-2"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <p className="text-sm font-medium text-ide-text">{item.name}</p>
                <p className="text-xs text-ide-muted">
                  {t('dashboard.apiKeys.keyMeta', {
                    prefix: item.key_prefix,
                    usageCount: item.usage_count,
                    lastUsedAt: formatDate(item.last_used_at),
                  })}
                </p>
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  className="btn-icon"
                  onClick={() => handleToggleActive(item)}
                  title={t('dashboard.apiKeys.toggleActiveTitle')}
                >
                  <span className="text-xs text-ide-text">
                    {item.is_active ? t('dashboard.apiKeys.disable') : t('dashboard.apiKeys.enable')}
                  </span>
                </button>
                <button
                  type="button"
                  className="btn-icon btn-icon-danger"
                  onClick={() => handleDelete(item.key_id)}
                  title={t('dashboard.apiKeys.revokeButtonTitle')}
                >
                  <Trash2 size={14} />
                </button>
              </div>
            </div>
            {item.scopes && item.scopes.length > 0 && (
              <p className="mt-1 text-xs text-ide-muted">
                {t('dashboard.apiKeys.scopes', { scopes: item.scopes.join(', ') })}
              </p>
            )}
            <p className="mt-1 text-[11px] text-ide-muted">
              {t('dashboard.apiKeys.createdAt', { createdAt: formatDate(item.created_at) })}
            </p>
          </article>
        ))}
        {!loading && sortedKeys.length === 0 && (
          <div className="rounded-xl border border-dashed border-ide-border px-4 py-6 text-center">
            <p className="text-sm font-medium text-ide-text">{t('dashboard.apiKeys.empty')}</p>
            <p className="mt-1 text-xs text-ide-muted">{t('dashboard.apiKeys.description')}</p>
          </div>
        )}
      </div>
    </section>
  )
}
