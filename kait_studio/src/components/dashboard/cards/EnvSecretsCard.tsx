import { useCallback, useEffect, useMemo, useState } from 'react'
import { Loader2, Plus, RotateCw, Search, ShieldEllipsis, Trash2 } from 'lucide-react'
import { shallow } from 'zustand/shallow'

import { DEFAULT_USER_ENV_CATEGORY, USER_ENV_BASE_CATEGORY_ORDER, USER_ENV_CATEGORY, normalizeUserEnvCategory } from '../../../api/userEnv.contract'
import { inferConnectorFamilyFromEnvKey, isConnectorUserEnvVariable } from '../../../api/userEnv.helpers'
import { useTranslation, type TranslationKey } from '../../../locales'
import useEnvStore from '../../../stores/envStore'

type EnvSourceFilter = 'all' | 'connector' | 'manual'

const SOURCE_FILTERS: EnvSourceFilter[] = ['all', 'connector', 'manual']
const DASHBOARD_CATEGORY_PRIMARY_SET = new Set<string>([
  USER_ENV_CATEGORY.LLM_PROVIDERS,
  USER_ENV_CATEGORY.TOOLS,
  USER_ENV_CATEGORY.CONNECTORS,
])

const DASHBOARD_CATEGORY_PRIORITY: ReadonlyArray<string> = [
  USER_ENV_CATEGORY.LLM_PROVIDERS,
  USER_ENV_CATEGORY.TOOLS,
  USER_ENV_CATEGORY.CONNECTORS,
  'runtime',
  ...USER_ENV_BASE_CATEGORY_ORDER.filter((category) => !DASHBOARD_CATEGORY_PRIMARY_SET.has(category)),
]

const CATEGORY_LABEL_KEYS: Record<string, TranslationKey> = {
  [USER_ENV_CATEGORY.LLM_PROVIDERS]: 'dashboard.envSecrets.categories.llmProviders',
  [USER_ENV_CATEGORY.TOOLS]: 'dashboard.envSecrets.categories.tools',
  [USER_ENV_CATEGORY.CONNECTORS]: 'dashboard.envSecrets.categories.connectors',
  runtime: 'dashboard.envSecrets.categories.runtime',
  [USER_ENV_CATEGORY.CUSTOM]: 'dashboard.envSecrets.categories.custom',
  [USER_ENV_CATEGORY.UNCATEGORIZED]: 'dashboard.envSecrets.categories.uncategorized',
}

const SOURCE_LABEL_KEYS: Record<EnvSourceFilter, TranslationKey> = {
  all: 'dashboard.envSecrets.filters.allSources',
  connector: 'dashboard.envSecrets.filters.connector',
  manual: 'dashboard.envSecrets.filters.manual',
}

function getCategoryLabel(category: string, t: (key: TranslationKey) => string): string {
  const key = CATEGORY_LABEL_KEYS[category]
  return key ? t(key) : category
}

function normalizeUiError(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}

export default function EnvSecretsCard() {
  const { t } = useTranslation()
  const {
    envVars,
    isLoading,
    loadEnvVars,
    addEnvVar,
    deleteEnvVar,
  } = useEnvStore(
    (state) => ({
      envVars: state.envVars,
      isLoading: state.isLoading,
      loadEnvVars: state.loadEnvVars,
      addEnvVar: state.addEnvVar,
      deleteEnvVar: state.deleteEnvVar,
    }),
    shallow
  )

  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [categoryFilter, setCategoryFilter] = useState<string>('all')
  const [sourceFilter, setSourceFilter] = useState<EnvSourceFilter>('all')
  const [form, setForm] = useState<{ key: string; value: string; category: string; baseUrl: string }>({
    key: '',
    value: '',
    category: DEFAULT_USER_ENV_CATEGORY,
    baseUrl: '',
  })

  const refreshEnv = useCallback(async (force = false) => {
    await loadEnvVars(force)
  }, [loadEnvVars])

  useEffect(() => {
    void refreshEnv()
  }, [refreshEnv])

  const handleCreate = async () => {
    if (!form.key.trim() || !form.value.trim()) return

    try {
      setSaving(true)
      setError(null)
      await addEnvVar(
        form.key.trim().toUpperCase(),
        form.value,
        normalizeUserEnvCategory(form.category),
        undefined,
        true,
        form.baseUrl.trim() || undefined
      )
      setForm((prev) => ({ ...prev, key: '', value: '', baseUrl: '' }))
    } catch (err) {
      setError(normalizeUiError(err, t('dashboard.envSecrets.errors.addFailed')))
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (key: string) => {
    if (!window.confirm(t('dashboard.envSecrets.confirmDelete', { key }))) return

    try {
      setError(null)
      await deleteEnvVar(key)
    } catch (err) {
      setError(normalizeUiError(err, t('dashboard.envSecrets.errors.deleteFailed')))
    }
  }

  const categoryOptions = useMemo(() => {
    const discovered = new Set<string>()
    envVars.forEach((item) => discovered.add(normalizeUserEnvCategory(item.category)))

    const ordered = [...DASHBOARD_CATEGORY_PRIORITY]
    const extras = Array.from(discovered).filter((category) => !DASHBOARD_CATEGORY_PRIORITY.includes(category))
    extras.sort((a, b) => a.localeCompare(b))
    ordered.push(...extras)
    return ordered
  }, [envVars])

  const connectorCount = useMemo(
    () => envVars.filter((item) => isConnectorUserEnvVariable(item)).length,
    [envVars]
  )

  const filteredItems = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    const hasKeyword = keyword.length > 0

    return envVars
      .filter((item) => {
        const normalizedCategory = normalizeUserEnvCategory(item.category)
        if (categoryFilter !== 'all' && normalizedCategory !== categoryFilter) return false
        if (sourceFilter === 'connector' && !isConnectorUserEnvVariable(item)) return false
        if (sourceFilter === 'manual' && isConnectorUserEnvVariable(item)) return false
        if (!hasKeyword) return true

        const label = typeof item.label === 'string' ? item.label.toLowerCase() : ''
        const masked = typeof item.value_masked === 'string' ? item.value_masked.toLowerCase() : ''
        const baseUrl = typeof item.base_url === 'string' ? item.base_url.toLowerCase() : ''
        return (
          item.key.toLowerCase().includes(keyword) ||
          normalizedCategory.toLowerCase().includes(keyword) ||
          label.includes(keyword) ||
          masked.includes(keyword) ||
          baseUrl.includes(keyword)
        )
      })
      .sort((a, b) => a.key.localeCompare(b.key))
  }, [envVars, search, categoryFilter, sourceFilter])

  return (
    <section className="dashboard-feature-card dashboard-feature-card--dense min-w-0">
      <header className="mb-3 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ShieldEllipsis size={16} className="text-ide-accent" />
          <h2 className="text-sm font-semibold text-ide-text">{t('dashboard.envSecrets.title')}</h2>
        </div>
        <button
          type="button"
          className="btn-icon"
          title={t('dashboard.envSecrets.refreshTitle')}
          onClick={() => void refreshEnv(true)}
          disabled={isLoading}
        >
          <RotateCw size={14} className={isLoading ? 'animate-spin' : ''} />
        </button>
      </header>

      <p className="mb-3 dashboard-support-copy">{t('dashboard.envSecrets.description')}</p>

      <div className="mb-3 flex flex-wrap items-center gap-2">
        {/* Split by is_secret: the card is titled for secrets, and counting all 77
            variables here contradicted the 68 SecurityOverviewCard shows on the same
            screen from resources.env_secrets_total. */}
        <span className="text-[11px] px-2 py-1 rounded-md text-ide-accent border">
          {t('dashboard.envSecrets.stats.secrets', {
            count: envVars.filter((item) => item.is_secret).length,
          })}
        </span>
        <span className="text-[11px] px-2 py-1 rounded-md text-ide-muted border">
          {t('dashboard.envSecrets.stats.plain', {
            count: envVars.filter((item) => !item.is_secret).length,
          })}
        </span>
        <span className="text-[11px] px-2 py-1 rounded-md text-ide-success border">
          {t('dashboard.envSecrets.stats.connectors', { count: connectorCount })}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        <input
          type="text"
          value={form.key}
          onChange={(event) => setForm((prev) => ({ ...prev, key: event.target.value }))}
          placeholder={t('dashboard.envSecrets.form.keyPlaceholder')}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />
        <input
          type="password"
          value={form.value}
          onChange={(event) => setForm((prev) => ({ ...prev, value: event.target.value }))}
          placeholder={t('dashboard.envSecrets.form.valuePlaceholder')}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />
        <input
          type="url"
          value={form.baseUrl}
          onChange={(event) => setForm((prev) => ({ ...prev, baseUrl: event.target.value }))}
          placeholder="Base URL (optional)"
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        />
        <select
          value={form.category}
          onChange={(event) => setForm((prev) => ({ ...prev, category: event.target.value }))}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          {categoryOptions.map((category) => (
            <option key={category} value={category}>
              {getCategoryLabel(category, t)}
            </option>
          ))}
        </select>
        <button type="button" className="btn-primary" onClick={handleCreate} disabled={saving || !form.key.trim() || !form.value.trim()}>
          {saving ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
          <span>{t('common.add')}</span>
        </button>
      </div>

      <div className="mt-3 grid grid-cols-1 gap-2 md:grid-cols-2">
        <label className="relative md:col-span-2">
          <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
          <input
            type="text"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder={t('dashboard.envSecrets.filters.searchPlaceholder')}
            className="w-full rounded-lg border border-ide-border bg-ide-bg pl-9 pr-3 py-2 text-sm text-ide-text"
          />
        </label>
        <select
          value={categoryFilter}
          onChange={(event) => setCategoryFilter(event.target.value)}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          <option value="all">{t('dashboard.envSecrets.filters.allCategories')}</option>
          {categoryOptions.map((category) => (
            <option key={category} value={category}>
              {getCategoryLabel(category, t)}
            </option>
          ))}
        </select>
        <select
          value={sourceFilter}
          onChange={(event) => setSourceFilter(event.target.value as EnvSourceFilter)}
          className="rounded-lg border border-ide-border bg-ide-bg px-3 py-2 text-sm text-ide-text"
        >
          {SOURCE_FILTERS.map((source) => (
            <option key={source} value={source}>
              {t(SOURCE_LABEL_KEYS[source])}
            </option>
          ))}
        </select>
      </div>

      <div className="mt-3 text-xs text-ide-muted">
        {isLoading
          ? t('common.loading')
          : t('dashboard.envSecrets.filters.filteredCount', { filtered: filteredItems.length, total: envVars.length })}
      </div>

      {error && <p className="mt-3 text-xs text-status-error">{error}</p>}

      <div className="mt-3 space-y-2">
        {isLoading ? (
          <div className="flex items-center justify-center py-8 text-ide-muted">
            <Loader2 size={16} className="mr-2 animate-spin" />
            {t('common.loading')}
          </div>
        ) : filteredItems.length === 0 ? (
          <p className="text-xs text-ide-muted">{t('dashboard.envSecrets.empty')}</p>
        ) : (
          filteredItems.map((item) => {
            const normalizedCategory = normalizeUserEnvCategory(item.category)
            const connectorFamily = inferConnectorFamilyFromEnvKey(item.key)
            const connectorManaged = isConnectorUserEnvVariable(item)

            return (
              <article
                key={item.key}
                className="flex min-w-0 items-start justify-between gap-2 rounded-lg border border-ide-border px-3 py-2"
              >
                <div className="min-w-0">
                  <p className="text-sm font-medium text-ide-text break-all">{item.key}</p>
                  <p className="mt-1 text-xs text-ide-muted font-mono">{item.value_masked || '••••••••••••'}</p>
                  {item.base_url ? (
                    <p className="mt-1 text-[11px] text-ide-muted font-mono break-all">Base URL: {item.base_url}</p>
                  ) : null}
                  <div className="mt-1 flex flex-wrap items-center gap-1">
                    <span className="text-[10px] px-1.5 py-0.5 rounded text-ide-accent border">
                      {getCategoryLabel(normalizedCategory, t)}
                    </span>
                    <span className={`text-[10px] px-1.5 py-0.5 rounded border ${
                      connectorManaged
                        ? 'bg-ide-success/10 text-ide-success border-ide-success/20'
                        : 'bg-ide-bg text-ide-muted border-ide-border'
                    }`}>
                      {connectorManaged
                        ? `${t('dashboard.envSecrets.sourceTags.connector')}${connectorFamily ? `:${connectorFamily}` : ''}`
                        : t('dashboard.envSecrets.sourceTags.manual')}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-icon btn-icon-danger"
                  title={t('dashboard.envSecrets.deleteButtonTitle')}
                  onClick={() => void handleDelete(item.key)}
                >
                  <Trash2 size={14} />
                </button>
              </article>
            )
          })
        )}
      </div>
    </section>
  )
}
