import { useState, useEffect, useCallback, type ChangeEvent } from 'react'
import { Loader2, RefreshCw, Save, Shield, SlidersHorizontal, Wrench } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { upsertConnectorEnvVariables } from './shared/userEnvStore'
import { loadToolManagerConfigFromConnectorEnv } from './shared/toolManagerConfigStore'
import {
  TOOL_MANAGER_ACTION_KEYS,
  TOOL_MANAGER_CONFIG_ENV_KEY,
  TOOL_MANAGER_POLICY_VALUES,
  TOOL_MANAGER_READINESS_FILTER_MODES,
  parseConfigList,
  serializeToolManagerConfig,
  stringifyConfigList,
  type ToolManagerActionKey,
  type ToolManagerConfigContract,
  type ToolManagerPolicyValue,
  type ToolManagerReadinessFilterMode,
} from './shared/toolManagerConfigContract'

function clampIntInput(value: string, fallback: number, min: number, max: number): number {
  const parsed = Number.parseInt(value, 10)
  if (!Number.isFinite(parsed)) return fallback
  return Math.max(min, Math.min(parsed, max))
}

function ToolManagerConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [config, setConfig] = useState<ToolManagerConfigContract | null>(null)
  const [discoveryPrefixText, setDiscoveryPrefixText] = useState('')
  const [bindingPrefixText, setBindingPrefixText] = useState('')
  const [processorScopeText, setProcessorScopeText] = useState('')
  const [envCategoryText, setEnvCategoryText] = useState('')

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      clearError()
      const nextConfig = await loadToolManagerConfigFromConnectorEnv()
      setConfig(nextConfig)
      setDiscoveryPrefixText(stringifyConfigList(nextConfig.discovery.allowed_category_prefixes))
      setBindingPrefixText(stringifyConfigList(nextConfig.binding.allowed_tool_category_prefixes))
      setProcessorScopeText(stringifyConfigList(nextConfig.binding.allowed_processor_ids))
      setEnvCategoryText(stringifyConfigList(nextConfig.env.allowed_env_categories))
    } catch (err) {
      console.error('Failed to load tool manager config:', err)
      showError(t('toolManagerConnector.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [clearError, showError, t])

  useEffect(() => {
    loadConfig()
  }, [loadConfig])

  const updateConfig = (updater: (current: ToolManagerConfigContract) => ToolManagerConfigContract) => {
    setConfig((current) => (current ? updater(current) : current))
  }

  const updateActionPolicy = (action: ToolManagerActionKey, value: ToolManagerPolicyValue) => {
    updateConfig((current) => ({
      ...current,
      dangerous_actions: { ...current.dangerous_actions, [action]: value },
    }))
  }

  const handleSave = async () => {
    if (!config) return
    try {
      setSaving(true)
      clearAll()
      const payload: ToolManagerConfigContract = {
        ...config,
        discovery: {
          ...config.discovery,
          allowed_category_prefixes: parseConfigList(discoveryPrefixText),
        },
        binding: {
          ...config.binding,
          allowed_tool_category_prefixes: parseConfigList(bindingPrefixText),
          allowed_processor_ids: parseConfigList(processorScopeText),
        },
        env: {
          ...config.env,
          allowed_env_categories: parseConfigList(envCategoryText),
        },
      }
      const configJson = serializeToolManagerConfig(payload)
      await upsertConnectorEnvVariables([{ key: TOOL_MANAGER_CONFIG_ENV_KEY, value: configJson }])
      setConfig(JSON.parse(configJson) as ToolManagerConfigContract)
      setDiscoveryPrefixText(stringifyConfigList(payload.discovery.allowed_category_prefixes))
      setBindingPrefixText(stringifyConfigList(payload.binding.allowed_tool_category_prefixes))
      setProcessorScopeText(stringifyConfigList(payload.binding.allowed_processor_ids))
      setEnvCategoryText(stringifyConfigList(payload.env.allowed_env_categories))
      showSuccess(t('toolManagerConnector.messages.saved'), 3000)
    } catch (err) {
      console.error('Failed to save tool manager config:', err)
      showError(getConnectorApiErrorMessage(err, t('toolManagerConnector.messages.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  if (loading || !config) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')}>
      {!embedded && (
        <div className="settings-section-header">
          <div className="settings-section-icon settings-section-icon--blue">
            <Wrench size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('toolManagerConnector.title')}</div>
            <div className="settings-section-subtitle">{t('toolManagerConnector.subtitle')}</div>
          </div>
          <button onClick={loadConfig} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Shield size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('toolManagerConnector.sections.master.title')}</div>
            <div className="settings-row-subtitle">{t('toolManagerConnector.sections.master.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input type="checkbox" checked={config.enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, enabled: e.target.checked }))} />
            <span className="settings-toggle-knob" />
          </label>
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Shield size={12} className="inline mr-1.5" />{t('toolManagerConnector.sections.actionPolicy')}</div>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {TOOL_MANAGER_ACTION_KEYS.map((action) => (
            <div key={action} className="settings-row">
              <div className="settings-row-content">
                <div className="settings-row-title">{action}</div>
                <div className="settings-row-subtitle">{t(`toolManagerConnector.actionDescriptions.${action}` as any)}</div>
              </div>
              <select value={config.dangerous_actions[action] || 'allow'} onChange={(e: ChangeEvent<HTMLSelectElement>) => updateActionPolicy(action, e.target.value as ToolManagerPolicyValue)} className="settings-select">
                {TOOL_MANAGER_POLICY_VALUES.map((policy) => <option key={policy} value={policy}>{t(`toolManagerConnector.policy.${policy}` as any)}</option>)}
              </select>
            </div>
          ))}
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><SlidersHorizontal size={12} className="inline mr-1.5" />{t('toolManagerConnector.sections.discovery')}</div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.discoveryAccess.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.discoveryAccess.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.discovery.enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, discovery: { ...current.discovery, enabled: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.maxListLimit.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.maxListLimit.subtitle')}</div></div>
          <input type="number" min={1} max={200} value={config.discovery.max_list_limit} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, discovery: { ...current.discovery, max_list_limit: clampIntInput(e.target.value, current.discovery.max_list_limit, 1, 200) } }))} className="settings-input w-24" />
        </div>
        <div className="settings-row settings-row--stacked">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.discoveryScope.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.discoveryScope.subtitle')}</div></div>
          <textarea value={discoveryPrefixText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setDiscoveryPrefixText(e.target.value)} placeholder="ai_os_runtime/toolsmith" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" />
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Wrench size={12} className="inline mr-1.5" />{t('toolManagerConnector.sections.binding')}</div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.bindAccess.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.bindAccess.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.binding.allow_bind} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, binding: { ...current.binding, allow_bind: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.unbindAccess.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.unbindAccess.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.binding.allow_unbind} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, binding: { ...current.binding, allow_unbind: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.maxBatch.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.maxBatch.subtitle')}</div></div>
          <input type="number" min={1} max={50} value={config.binding.max_batch_targets} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, binding: { ...current.binding, max_batch_targets: clampIntInput(e.target.value, current.binding.max_batch_targets, 1, 50) } }))} className="settings-input w-24" />
        </div>
        <div className="settings-row settings-row--stacked">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.bindingScope.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.bindingScope.subtitle')}</div></div>
          <textarea value={bindingPrefixText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setBindingPrefixText(e.target.value)} placeholder="ai_os_runtime/toolsmith" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" />
        </div>
        <div className="settings-row settings-row--stacked">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.processorScope.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.processorScope.subtitle')}</div></div>
          <textarea value={processorScopeText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setProcessorScopeText(e.target.value)} placeholder="processor UUID per line" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" />
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Shield size={12} className="inline mr-1.5" />{t('toolManagerConnector.sections.env')}</div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.revealEnv.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.revealEnv.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.env.reveal_env_key_names} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, env: { ...current.env, reveal_env_key_names: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.readinessFilter.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.readinessFilter.subtitle')}</div></div>
          <select value={config.env.readiness_filter} onChange={(e: ChangeEvent<HTMLSelectElement>) => updateConfig((current) => ({ ...current, env: { ...current.env, readiness_filter: e.target.value as ToolManagerReadinessFilterMode } }))} className="settings-select">
            {TOOL_MANAGER_READINESS_FILTER_MODES.map((mode) => <option key={mode} value={mode}>{t(`toolManagerConnector.readiness.${mode}` as any)}</option>)}
          </select>
        </div>
        <div className="settings-row settings-row--stacked">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.envCategories.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.envCategories.subtitle')}</div></div>
          <textarea value={envCategoryText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setEnvCategoryText(e.target.value)} placeholder="tools" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" />
        </div>
      </div>

      <div className="settings-group">
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('toolManagerConnector.sections.deleteAccess.title')}</div><div className="settings-row-subtitle">{t('toolManagerConnector.sections.deleteAccess.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.delete.allow_delete} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, delete: { ...current.delete, allow_delete: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
      </div>

      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t('toolManagerConnector.saveBar.hint')}</span>
        <button onClick={handleSave} disabled={saving} className="settings-save-btn">
          {saving ? <><Loader2 size={14} className="animate-spin" />{t('toolManagerConnector.saveBar.saving')}</> : <><Save size={14} />{t('toolManagerConnector.saveBar.save')}</>}
        </button>
      </div>
    </div>
  )
}

export default ToolManagerConnectorPanel
