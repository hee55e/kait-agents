import { useCallback, useEffect, useMemo, useState, type ChangeEvent } from 'react'
import clsx from 'clsx'
import {
  Plus,
  Trash2,
  Eye,
  EyeOff,
  Loader2,
  RotateCcw,
  PlugZap,
  ChevronDown,
  Pencil,
  Save,
  X,
} from 'lucide-react'
import SettingsSearchField from './shared/SettingsSearchField'
import type { UserEnvVariable } from '../../api/client'
import { DEFAULT_USER_ENV_CATEGORY, USER_ENV_BASE_CATEGORY_ORDER, USER_ENV_CATEGORY, normalizeUserEnvCategory } from '../../api/userEnv.contract'
import { inferConnectorFamilyFromEnvKey, isConnectorUserEnvVariable } from '../../api/userEnv.helpers'

import { isRedactedEnvPlaceholder } from '../connectors/shared/envVariables'
import { shallow } from 'zustand/shallow'
import useEnvStore from '../../stores/envStore'
import { useTranslation, type TranslationKey, type UseTranslationReturn } from '../../locales'

type EnvSourceFilter = 'all' | 'connector' | 'manual'
const ENV_SOURCE_FILTER_ORDER: EnvSourceFilter[] = ['all', 'connector', 'manual']

const ENV_CATEGORY_LABEL_KEY_MAP: Record<string, TranslationKey> = {
  [USER_ENV_CATEGORY.LLM_PROVIDERS]: 'userSettings.env.categoryOptions.llmProviders',
  [USER_ENV_CATEGORY.TOOLS]: 'userSettings.env.categoryOptions.tools',
  [USER_ENV_CATEGORY.CONNECTORS]: 'userSettings.env.categoryOptions.connectors',
  [USER_ENV_CATEGORY.CUSTOM]: 'userSettings.env.categoryOptions.custom',
  [USER_ENV_CATEGORY.UNCATEGORIZED]: 'userSettings.env.categoryOptions.uncategorized',
}

const ENV_SOURCE_LABEL_KEY_MAP: Record<EnvSourceFilter, TranslationKey> = {
  all: 'userSettings.env.sourceOptions.all',
  connector: 'userSettings.env.sourceOptions.connector',
  manual: 'userSettings.env.sourceOptions.manual',
}

function getCategoryLabel(category: string, translate: UseTranslationReturn['t']): string {
  const key = ENV_CATEGORY_LABEL_KEY_MAP[category]
  return key ? translate(key) : category
}

function formatUpdated(value?: string | null): string {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value.slice(0, 10)
  const year = parsed.getFullYear()
  const month = String(parsed.getMonth() + 1).padStart(2, '0')
  const day = String(parsed.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

/** Same field, but the detail view can afford the time of day. The raw ISO string carried
 *  microseconds and a +00:00 suffix, which read as noise next to the date-only row above. */
function formatUpdatedDetail(value?: string | null): string {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  const hours = String(parsed.getHours()).padStart(2, '0')
  const minutes = String(parsed.getMinutes()).padStart(2, '0')
  return `${formatUpdated(value)} ${hours}:${minutes}`
}

export interface EnvSettingsSectionProps {
  setError: (message: string | null) => void
  setSuccess: (message: string | null) => void
  normalizeApiErrorMessage: (err: unknown, fallback: string) => string
}

/**
 * EnvSettingsSection
 * 사용자 Settings 모달의 환경변수 탭
 *
 * Shape: one flat list, the way the Owner's reference settings pages read. The page used
 * to be a three-column master-detail (categories 208px / list / details 320px) wrapped in
 * `settings-surface` cards, and that layout is what forced the settings modal to grow to
 * 1344px for this tab alone while every other tab stayed at 1180px. The columns are gone:
 * filters are a plain text strip, the add form collapses into one row, and a row expands
 * in place to show its details. No boxes — only hairlines between rows.
 *
 * Nothing was dropped in the move. Search, category filter, source filter, add, show/hide
 * value, edit value, delete, reference/category/source/base-url/updated details and the
 * connector vault all still exist; they are just no longer spread across three panes.
 */
export function EnvSettingsSection({ setError, setSuccess, normalizeApiErrorMessage }: EnvSettingsSectionProps) {
  const { t } = useTranslation()

  const {
    envVars,
    isLoading: loadingEnv,
    loadEnvVars: loadEnvVarsFromStore,
    addEnvVar: addEnvVarToStore,
    updateEnvVar: updateEnvVarInStore,
    deleteEnvVar: deleteEnvVarFromStore,
  } = useEnvStore((state) => ({
    envVars: state.envVars,
    isLoading: state.isLoading,
    loadEnvVars: state.loadEnvVars,
    addEnvVar: state.addEnvVar,
    updateEnvVar: state.updateEnvVar,
    deleteEnvVar: state.deleteEnvVar,
  }), shallow)

  const [newEnvKey, setNewEnvKey] = useState('')
  const [newEnvValue, setNewEnvValue] = useState('')
  const [newEnvBaseUrl, setNewEnvBaseUrl] = useState('')
  const [newEnvCategory, setNewEnvCategory] = useState<string>(DEFAULT_USER_ENV_CATEGORY)
  const [showValues, setShowValues] = useState<Record<string, boolean>>({})
  const [savingEnv, setSavingEnv] = useState(false)
  const [envSearch, setEnvSearch] = useState('')
  const [envCategoryFilter, setEnvCategoryFilter] = useState<string>('all')
  const [envSourceFilter, setEnvSourceFilter] = useState<EnvSourceFilter>('all')
  const [expandedEnvKey, setExpandedEnvKey] = useState<string | null>(null)
  const [addExpanded, setAddExpanded] = useState(false)
  const [connectorVaultExpanded, setConnectorVaultExpanded] = useState(false)

  const [editingEnvKey, setEditingEnvKey] = useState<string | null>(null)
  const [editEnvValue, setEditEnvValue] = useState('')
  const [savingEditedEnv, setSavingEditedEnv] = useState(false)

  useEffect(() => {
    void loadEnvVarsFromStore()
  }, [loadEnvVarsFromStore])

  const isConnectorEnvVariable = useCallback((env: UserEnvVariable): boolean => {
    return isConnectorUserEnvVariable(env)
  }, [])

  const envFilterCategories = useMemo(() => {
    const discovered = new Set<string>()
    envVars.forEach((env) => discovered.add(normalizeUserEnvCategory(env.category)))

    const ordered: string[] = ['all', ...USER_ENV_BASE_CATEGORY_ORDER]
    const extras = Array.from(discovered).filter((category) => !USER_ENV_BASE_CATEGORY_ORDER.includes(category as typeof USER_ENV_BASE_CATEGORY_ORDER[number]))
    extras.sort((a, b) => a.localeCompare(b))
    ordered.push(...extras)
    return ordered
  }, [envVars])

  const envCategoryCountMap = useMemo(() => {
    const counts: Record<string, number> = { all: envVars.length }
    envVars.forEach((env) => {
      const normalizedCategory = normalizeUserEnvCategory(env.category)
      counts[normalizedCategory] = (counts[normalizedCategory] || 0) + 1
    })
    return counts
  }, [envVars])

  const filteredEnvVars = useMemo(() => {
    const keyword = envSearch.trim().toLowerCase()
    const hasKeyword = keyword.length > 0

    return envVars
      .filter((env) => {
        const normalizedCategory = normalizeUserEnvCategory(env.category)
        if (envCategoryFilter !== 'all' && normalizedCategory !== envCategoryFilter) return false
        if (envSourceFilter === 'connector' && !isConnectorEnvVariable(env)) return false
        if (envSourceFilter === 'manual' && isConnectorEnvVariable(env)) return false
        if (!hasKeyword) return true

        const label = typeof env.label === 'string' ? env.label.toLowerCase() : ''
        const masked = typeof env.value_masked === 'string' ? env.value_masked.toLowerCase() : ''
        return (
          env.key.toLowerCase().includes(keyword) ||
          normalizedCategory.toLowerCase().includes(keyword) ||
          label.includes(keyword) ||
          masked.includes(keyword)
        )
      })
      .sort((a, b) => a.key.localeCompare(b.key))
  }, [envVars, envSearch, envCategoryFilter, envSourceFilter, isConnectorEnvVariable])

  const connectorVaultGroups = useMemo(() => {
    const groups = new Map<string, UserEnvVariable[]>()
    envVars
      .filter((env) => isConnectorEnvVariable(env))
      .forEach((env) => {
        const family = inferConnectorFamilyFromEnvKey(env.key) || 'Other'
        const existing = groups.get(family) || []
        existing.push(env)
        groups.set(family, existing)
      })

    return Array.from(groups.entries())
      .map(([name, items]) => ({
        name,
        items: items.sort((a, b) => a.key.localeCompare(b.key)),
      }))
      .sort((a, b) => a.name.localeCompare(b.name))
  }, [envVars, isConnectorEnvVariable])

  const connectorVariableCount = useMemo(
    () => connectorVaultGroups.reduce((sum, group) => sum + group.items.length, 0),
    [connectorVaultGroups]
  )

  const handleAddEnv = async () => {
    if (!newEnvKey || !newEnvValue) return

    try {
      setSavingEnv(true)
      setError(null)

      await addEnvVarToStore(
        newEnvKey.trim().toUpperCase(),
        newEnvValue,
        normalizeUserEnvCategory(newEnvCategory),
        undefined,
        true,
        newEnvBaseUrl.trim() || undefined
      )

      setNewEnvKey('')
      setNewEnvValue('')
      setNewEnvBaseUrl('')
      setSuccess(t('userSettings.messages.envAdded'))
    } catch (err) {
      console.error('Failed to add env var:', err)
      setError(normalizeApiErrorMessage(err, t('userSettings.messages.envAddFailed')))
    } finally {
      setSavingEnv(false)
    }
  }

  const cancelEditEnv = useCallback(() => {
    setEditingEnvKey(null)
    setEditEnvValue('')
  }, [])

  const startEditEnv = useCallback((env: UserEnvVariable) => {
    setError(null)
    setEditingEnvKey(env.key)
    setEditEnvValue('')
  }, [setError])

  const handleUpdateEnv = async (env: UserEnvVariable) => {
    if (!editEnvValue.trim() || isRedactedEnvPlaceholder(editEnvValue)) return

    try {
      setSavingEditedEnv(true)
      setError(null)
      await updateEnvVarInStore(
        env.key,
        editEnvValue,
        env.label ?? undefined,
        env.base_url ?? undefined,
        normalizeUserEnvCategory(env.category),
        env.is_secret,
      )
      cancelEditEnv()
      setSuccess(t('userSettings.messages.envUpdated'))
    } catch (err) {
      console.error('Failed to update env var:', err)
      setError(normalizeApiErrorMessage(err, t('userSettings.messages.envUpdateFailed')))
    } finally {
      setSavingEditedEnv(false)
    }
  }

  const handleDeleteEnv = async (key: string) => {
    if (!confirm(t('userSettings.messages.envDeleteConfirm', { key }))) return

    try {
      setSavingEnv(true)
      await deleteEnvVarFromStore(key)
      setSuccess(t('userSettings.messages.envDeleted'))
    } catch (err) {
      console.error('Failed to delete env var:', err)
      setError(normalizeApiErrorMessage(err, t('userSettings.messages.envDeleteFailed')))
    } finally {
      setSavingEnv(false)
    }
  }

  const toggleShowValue = (key: string) => {
    setShowValues((prev) => ({ ...prev, [key]: !prev[key] }))
  }

  const toggleExpanded = (key: string) => {
    setExpandedEnvKey((prev) => (prev === key ? null : key))
    if (editingEnvKey && editingEnvKey !== key) cancelEditEnv()
  }

  return (
    <div className="min-w-0">
      <h3 className="text-sm font-medium text-ide-text">{t('userSettings.env.heading')}</h3>
      <p className="mt-1 text-xs leading-relaxed text-ide-muted">{t('userSettings.env.lede')}</p>

      <div className="mt-4">
        <SettingsSearchField
          value={envSearch}
          onChange={setEnvSearch}
          placeholder={t('userSettings.env.searchPlaceholder')}
        />
      </div>

      {/* Filters are a plain text strip, not pills or a sidebar column. The category counts
          are the same numbers the old left column rendered; they now sit on one line. */}
      <div className="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-[var(--settings-hairline)] pb-2">
        {envFilterCategories.map((category) => (
          <button
            key={category}
            type="button"
            onClick={() => setEnvCategoryFilter(category)}
            className={clsx(
              'text-xs transition-colors',
              envCategoryFilter === category
                ? 'text-ide-text'
                : 'text-ide-muted hover:text-ide-text'
            )}
          >
            {category === 'all' ? t('userSettings.env.allCategory') : getCategoryLabel(category, t)}
            <span className="ml-1 tabular-nums opacity-55">{envCategoryCountMap[category] || 0}</span>
          </button>
        ))}
      </div>

      <div className="mt-2 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <span className="text-xs text-ide-muted">{t('userSettings.env.sourcesTitle')}</span>
          {ENV_SOURCE_FILTER_ORDER.map((source) => (
            <button
              key={source}
              type="button"
              onClick={() => setEnvSourceFilter(source)}
              className={clsx(
                'text-xs transition-colors',
                envSourceFilter === source
                  ? 'text-ide-text'
                  : 'text-ide-muted hover:text-ide-text'
              )}
            >
              {t(ENV_SOURCE_LABEL_KEY_MAP[source])}
            </button>
          ))}
        </div>
        <span className="text-xs tabular-nums text-ide-muted">
          {loadingEnv
            ? t('common.loading')
            : t('userSettings.env.filteredCount', { filtered: filteredEnvVars.length, total: envVars.length })}
        </span>
      </div>

      {/* The add form used to be a permanent card at the top of the tab, which meant the
          page always opened on a form instead of on the list. It is one row now and only
          draws the fields when opened. */}
      <button
        type="button"
        onClick={() => setAddExpanded((prev) => !prev)}
        aria-expanded={addExpanded}
        className="mt-3 flex w-full items-center gap-2 border-b border-[var(--settings-hairline)] py-3 text-left text-sm text-ide-text transition-colors hover:text-ide-text"
      >
        <Plus size={15} className="shrink-0 text-ide-muted" />
        <span>{t('userSettings.env.addAction')}</span>
        <ChevronDown
          size={14}
          className={clsx('ml-auto shrink-0 text-ide-muted transition-transform', addExpanded && 'rotate-180')}
        />
      </button>

      {addExpanded ? (
        <div className="border-b border-[var(--settings-hairline)] py-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <div className="field">
              <label className="field-label">{t('userSettings.env.keyLabel')}</label>
              <input
                type="text"
                value={newEnvKey}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setNewEnvKey(e.target.value.toUpperCase())}
                placeholder="OPENAI_API_KEY"
                className="input"
              />
            </div>
            <div className="field">
              <label className="field-label">{t('userSettings.env.categoryLabel')}</label>
              <select
                value={newEnvCategory}
                onChange={(e: ChangeEvent<HTMLSelectElement>) => setNewEnvCategory(e.target.value)}
                className="select"
              >
                {envFilterCategories
                  .filter((category) => category !== 'all')
                  .map((category) => (
                    <option key={category} value={category}>
                      {getCategoryLabel(category, t)}
                    </option>
                  ))}
              </select>
            </div>
            <div className="field">
              <label className="field-label">{t('userSettings.env.valueLabel')}</label>
              <input
                type="password"
                value={newEnvValue}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setNewEnvValue(e.target.value)}
                placeholder="sk-..."
                className="input"
              />
            </div>
            <div className="field">
              <label className="field-label">{t('userSettings.env.baseUrlLabel')}</label>
              <input
                type="url"
                value={newEnvBaseUrl}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setNewEnvBaseUrl(e.target.value)}
                placeholder="https://billing-ai.doublezero.kr"
                className="input"
              />
            </div>
          </div>
          <div className="mt-3 flex items-center gap-2">
            <button
              onClick={handleAddEnv}
              disabled={savingEnv || !newEnvKey || !newEnvValue}
              className="btn-primary"
            >
              {savingEnv ? <Loader2 size={16} className="animate-spin" /> : <Plus size={16} />}
              {t('common.add')}
            </button>
            <button
              onClick={() => void loadEnvVarsFromStore(true)}
              className="btn-secondary"
              disabled={loadingEnv}
            >
              <RotateCcw size={16} className={loadingEnv ? 'animate-spin' : ''} />
              {t('common.refresh')}
            </button>
          </div>
        </div>
      ) : null}

      <div className="mt-1">
        {loadingEnv ? (
          <div className="flex items-center justify-center py-10 text-ide-muted">
            <Loader2 size={20} className="mr-2 animate-spin" />
            {t('common.loading')}
          </div>
        ) : filteredEnvVars.length === 0 ? (
          <div className="py-10 text-center text-ide-muted">{t('userSettings.env.empty')}</div>
        ) : (
          <div className="max-h-[min(58vh,600px)] overflow-y-auto">
            {filteredEnvVars.map((env) => {
              const normalizedCategory = normalizeUserEnvCategory(env.category)
              const connectorFamily = inferConnectorFamilyFromEnvKey(env.key)
              const isConnector = isConnectorEnvVariable(env)
              const isExpanded = expandedEnvKey === env.key
              const maskedValue = showValues[env.key] ? (env.value_masked || '••••••••••••') : '••••••••••••'
              const categoryLabel = getCategoryLabel(normalizedCategory, t)
              const sourceLabel = isConnector
                ? `${t('userSettings.env.sourceTags.connector')}${connectorFamily ? `:${connectorFamily}` : ''}`
                : t('userSettings.env.sourceTags.manual')
              // Category and source both read "커넥터" for connector-managed keys, so the row
              // printed the same word twice. Keep the source (it carries the family) and
              // drop the category when they say the same thing.
              const meta = [
                env.label || null,
                categoryLabel === sourceLabel ? null : categoryLabel,
                sourceLabel,
                formatUpdated(env.updated_at) || null,
              ].filter(Boolean) as string[]

              return (
                <div key={env.key} className="border-b border-[var(--settings-hairline)] last:border-b-0">
                  <div
                    role="button"
                    tabIndex={0}
                    aria-expanded={isExpanded}
                    onClick={() => toggleExpanded(env.key)}
                    onKeyDown={(event) => {
                      if (event.key !== 'Enter' && event.key !== ' ') return
                      event.preventDefault()
                      toggleExpanded(env.key)
                    }}
                    className={clsx(
                      'flex cursor-pointer items-center justify-between gap-4 py-3 transition-colors',
                      isExpanded ? 'bg-[var(--surface-selected)]' : 'hover:bg-[var(--surface-quiet-hover)]'
                    )}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="break-all font-mono text-sm leading-5 text-ide-text">{env.key}</div>
                      <div className="mt-0.5 truncate text-xs text-ide-muted">{meta.join(' · ')}</div>
                    </div>
                    <div className="flex shrink-0 items-center gap-3">
                      <span className="font-mono text-xs text-ide-muted">{maskedValue}</span>
                      <span className="rounded-md border border-[var(--settings-hairline)] px-2.5 py-1 text-xs text-ide-text">
                        {t('userSettings.env.manage')}
                      </span>
                    </div>
                  </div>

                  {isExpanded ? (
                    <div className="pb-4">
                      <dl className="m-0">
                        <div className="flex gap-5 border-b border-[var(--settings-hairline)] py-2.5">
                          <dt className="m-0 w-24 shrink-0 text-xs text-ide-muted">{t('userSettings.env.details.reference')}</dt>
                          <dd className="m-0 min-w-0 flex-1 break-all font-mono text-xs text-ide-text">
                            {`\${env.${env.key}}`}
                          </dd>
                        </div>
                        <div className="flex gap-5 border-b border-[var(--settings-hairline)] py-2.5">
                          <dt className="m-0 w-24 shrink-0 text-xs text-ide-muted">{t('userSettings.env.details.category')}</dt>
                          <dd className="m-0 min-w-0 flex-1 text-xs text-ide-text">{getCategoryLabel(normalizedCategory, t)}</dd>
                        </div>
                        <div className="flex gap-5 border-b border-[var(--settings-hairline)] py-2.5">
                          <dt className="m-0 w-24 shrink-0 text-xs text-ide-muted">{t('userSettings.env.details.source')}</dt>
                          <dd className="m-0 min-w-0 flex-1 text-xs text-ide-text">
                            {isConnector
                              ? t('userSettings.env.details.sourceConnector')
                              : t('userSettings.env.details.sourceManual')}
                          </dd>
                        </div>
                        {env.base_url ? (
                          <div className="flex gap-5 border-b border-[var(--settings-hairline)] py-2.5">
                            <dt className="m-0 w-24 shrink-0 text-xs text-ide-muted">{t('userSettings.env.details.baseUrl')}</dt>
                            <dd className="m-0 min-w-0 flex-1 break-all font-mono text-xs text-ide-text">{env.base_url}</dd>
                          </div>
                        ) : null}
                        {env.updated_at ? (
                          <div className="flex gap-5 border-b border-[var(--settings-hairline)] py-2.5">
                            <dt className="m-0 w-24 shrink-0 text-xs text-ide-muted">{t('userSettings.env.details.updated')}</dt>
                            <dd className="m-0 min-w-0 flex-1 text-xs text-ide-text">{formatUpdatedDetail(env.updated_at)}</dd>
                          </div>
                        ) : null}
                      </dl>

                      {editingEnvKey === env.key ? (
                        <div className="mt-3 space-y-2">
                          <label htmlFor={`env-edit-${env.key}`} className="field-label">
                            {t('userSettings.env.edit.newValue')}
                          </label>
                          <input
                            id={`env-edit-${env.key}`}
                            type="password"
                            value={editEnvValue}
                            onChange={(event: ChangeEvent<HTMLInputElement>) => setEditEnvValue(event.target.value)}
                            placeholder={t('userSettings.env.edit.placeholder')}
                            className="input"
                            autoComplete="new-password"
                            autoFocus
                            disabled={savingEditedEnv}
                          />
                          <p className="text-[11px] text-ide-muted">{t('userSettings.env.edit.hint')}</p>
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              onClick={() => void handleUpdateEnv(env)}
                              disabled={savingEditedEnv || !editEnvValue.trim() || isRedactedEnvPlaceholder(editEnvValue)}
                              className="btn-primary"
                            >
                              {savingEditedEnv ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />}
                              {savingEditedEnv ? t('userSettings.env.edit.saving') : t('common.save')}
                            </button>
                            <button
                              type="button"
                              onClick={cancelEditEnv}
                              disabled={savingEditedEnv}
                              className="btn-secondary"
                            >
                              <X size={14} />
                              {t('common.cancel')}
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="mt-3 flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => toggleShowValue(env.key)}
                            className="btn-secondary"
                            title={showValues[env.key] ? t('userSettings.env.hide') : t('userSettings.env.show')}
                          >
                            {showValues[env.key] ? <EyeOff size={14} /> : <Eye size={14} />}
                            {showValues[env.key] ? t('userSettings.env.hide') : t('userSettings.env.show')}
                          </button>
                          <button
                            type="button"
                            onClick={() => startEditEnv(env)}
                            className="btn-secondary"
                          >
                            <Pencil size={14} />
                            {t('userSettings.env.edit.action')}
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleDeleteEnv(env.key)}
                            className="btn-secondary hover:!border-ide-error hover:!text-ide-error"
                          >
                            <Trash2 size={14} />
                            {t('common.delete')}
                          </button>
                        </div>
                      )}
                    </div>
                  ) : null}
                </div>
              )
            })}
          </div>
        )}
      </div>

      {connectorVaultGroups.length > 0 ? (
        <div className="mt-4 border-t border-[var(--settings-hairline)] pt-1">
          <button
            type="button"
            onClick={() => setConnectorVaultExpanded((prev) => !prev)}
            aria-expanded={connectorVaultExpanded}
            className="flex w-full items-center gap-2 py-3 text-left"
          >
            <PlugZap size={15} className="shrink-0 text-ide-muted" />
            <span className="text-sm text-ide-text">{t('userSettings.env.connectorVault.title')}</span>
            <span className="text-xs text-ide-muted">
              {t('userSettings.env.connectorVault.variablesCount', { count: connectorVariableCount })}
            </span>
            <ChevronDown
              size={14}
              className={clsx('ml-auto shrink-0 text-ide-muted transition-transform', connectorVaultExpanded && 'rotate-180')}
            />
          </button>

          {connectorVaultExpanded ? (
            <div className="grid grid-cols-1 gap-x-8 pb-2 md:grid-cols-2">
              {connectorVaultGroups.map((group) => (
                <div key={group.name} className="border-b border-[var(--settings-hairline)] py-2.5 last:border-b-0">
                  <div className="mb-1 flex items-baseline justify-between gap-2">
                    <span className="text-xs text-ide-text">{group.name}</span>
                    <span className="text-xs tabular-nums text-ide-muted">{group.items.length}</span>
                  </div>
                  <div className="space-y-0.5">
                    {group.items.slice(0, 4).map((env) => (
                      <button
                        key={env.key}
                        type="button"
                        onClick={() => {
                          setExpandedEnvKey(env.key)
                          setEnvCategoryFilter(USER_ENV_CATEGORY.CONNECTORS)
                          setEnvSourceFilter('connector')
                        }}
                        className="block w-full truncate text-left font-mono text-xs text-ide-muted transition-colors hover:text-ide-text"
                      >
                        {env.key}
                      </button>
                    ))}
                    {group.items.length > 4 ? (
                      <div className="text-xs text-ide-muted">
                        {t('userSettings.env.connectorVault.moreCount', { count: group.items.length - 4 })}
                      </div>
                    ) : null}
                  </div>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

export default EnvSettingsSection
