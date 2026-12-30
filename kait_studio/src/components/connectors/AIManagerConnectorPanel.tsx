import { useState, useEffect, useCallback, type ChangeEvent } from 'react'
import { Bot, Loader2, RefreshCw, Save, Shield, Sparkles } from 'lucide-react'
import clsx from 'clsx'
import { useTranslation } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { upsertConnectorEnvVariables } from './shared/userEnvStore'
import { loadAIManagerConfigFromConnectorEnv } from './shared/aiManagerConfigStore'
import {
  AI_MANAGER_ACTION_KEYS,
  AI_MANAGER_CONFIG_ENV_KEY,
  AI_MANAGER_POLICY_VALUES,
  AI_MANAGER_PROFILE_FIELDS,
  AI_MANAGER_TARGET_SCOPES,
  parseConfigList,
  serializeAIManagerConfig,
  stringifyConfigList,
  type AIManagerActionKey,
  type AIManagerConfigContract,
  type AIManagerPolicyValue,
  type AIManagerProfileField,
  type AIManagerTargetScope,
} from './shared/aiManagerConfigContract'

function AIManagerConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [config, setConfig] = useState<AIManagerConfigContract | null>(null)
  const [categoryPrefixText, setCategoryPrefixText] = useState('')
  const [presetText, setPresetText] = useState('')

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      clearError()
      const nextConfig = await loadAIManagerConfigFromConnectorEnv()
      setConfig(nextConfig)
      setCategoryPrefixText(stringifyConfigList(nextConfig.creation.allowed_category_prefixes))
      setPresetText(stringifyConfigList(nextConfig.creation.allowed_presets))
    } catch (err) {
      console.error('Failed to load AI manager config:', err)
      showError(t('aiManagerConnector.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [clearError, showError, t])

  useEffect(() => {
    loadConfig()
  }, [loadConfig])

  const updateConfig = (updater: (current: AIManagerConfigContract) => AIManagerConfigContract) => {
    setConfig((current) => (current ? updater(current) : current))
  }

  const updateActionPolicy = (action: AIManagerActionKey, value: AIManagerPolicyValue) => {
    updateConfig((current) => ({
      ...current,
      dangerous_actions: { ...current.dangerous_actions, [action]: value },
    }))
  }

  const updateFieldPolicy = (field: AIManagerProfileField, value: AIManagerPolicyValue) => {
    updateConfig((current) => ({
      ...current,
      profile: {
        ...current.profile,
        field_policies: { ...current.profile.field_policies, [field]: value },
      },
    }))
  }

  const toggleAllowedField = (field: AIManagerProfileField, checked: boolean) => {
    updateConfig((current) => ({
      ...current,
      profile: {
        ...current.profile,
        allowed_fields: checked
          ? Array.from(new Set([...current.profile.allowed_fields, field]))
          : current.profile.allowed_fields.filter((value) => value !== field),
      },
    }))
  }

  const handleSave = async () => {
    if (!config) return
    try {
      setSaving(true)
      clearAll()
      const payload: AIManagerConfigContract = {
        ...config,
        creation: {
          ...config.creation,
          allowed_category_prefixes: parseConfigList(categoryPrefixText),
          allowed_presets: parseConfigList(presetText),
        },
      }
      const configJson = serializeAIManagerConfig(payload)
      await upsertConnectorEnvVariables([{ key: AI_MANAGER_CONFIG_ENV_KEY, value: configJson }])
      setConfig(JSON.parse(configJson) as AIManagerConfigContract)
      setCategoryPrefixText(stringifyConfigList(payload.creation.allowed_category_prefixes))
      setPresetText(stringifyConfigList(payload.creation.allowed_presets))
      showSuccess(t('aiManagerConnector.messages.saved'), 3000)
    } catch (err) {
      console.error('Failed to save AI manager config:', err)
      showError(getConnectorApiErrorMessage(err, t('aiManagerConnector.messages.saveFailed')))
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
          <div className="settings-section-icon settings-section-icon--blue"><Bot size={18} /></div>
          <div className="flex-1">
            <div className="settings-section-title">{t('aiManagerConnector.title')}</div>
            <div className="settings-section-subtitle">{t('aiManagerConnector.subtitle')}</div>
          </div>
          <button onClick={loadConfig} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle"><Shield size={16} /></div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('aiManagerConnector.sections.master.title')}</div>
            <div className="settings-row-subtitle">{t('aiManagerConnector.sections.master.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input type="checkbox" checked={config.enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, enabled: e.target.checked }))} />
            <span className="settings-toggle-knob" />
          </label>
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Shield size={12} className="inline mr-1.5" />{t('aiManagerConnector.sections.actionPolicy')}</div>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {AI_MANAGER_ACTION_KEYS.map((action) => (
            <div key={action} className="settings-row">
              <div className="settings-row-content">
                <div className="settings-row-title">{action}</div>
                <div className="settings-row-subtitle">{t(`aiManagerConnector.actionDescriptions.${action}` as any)}</div>
              </div>
              <select value={config.dangerous_actions[action] || 'allow'} onChange={(e: ChangeEvent<HTMLSelectElement>) => updateActionPolicy(action, e.target.value as AIManagerPolicyValue)} className="settings-select">
                {AI_MANAGER_POLICY_VALUES.map((policy) => <option key={policy} value={policy}>{t(`aiManagerConnector.policy.${policy}` as any)}</option>)}
              </select>
            </div>
          ))}
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Bot size={12} className="inline mr-1.5" />{t('aiManagerConnector.sections.profile')}</div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.profileAccess.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.profileAccess.subtitle')}</div></div>
          <label className="settings-toggle"><input type="checkbox" checked={config.profile.enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, profile: { ...current.profile, enabled: e.target.checked } }))} /><span className="settings-toggle-knob" /></label>
        </div>
        <div className="settings-row">
          <div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.profileTarget.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.profileTarget.subtitle')}</div></div>
          <select
            value={config.profile.target_scope}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateConfig((current) => ({
              ...current,
              profile: { ...current.profile, target_scope: e.target.value as AIManagerTargetScope },
            }))}
            className="settings-select"
          >
            {AI_MANAGER_TARGET_SCOPES.map((scope) => (
              <option key={scope} value={scope}>{t(`aiManagerConnector.targetScope.${scope}` as any)}</option>
            ))}
          </select>
        </div>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {AI_MANAGER_PROFILE_FIELDS.map((field) => (
            <div key={field} className="settings-row">
              <div className="settings-row-content">
                <div className="settings-row-title">{field}</div>
                <label className="settings-checkbox-label"><input type="checkbox" checked={config.profile.allowed_fields.includes(field)} onChange={(e: ChangeEvent<HTMLInputElement>) => toggleAllowedField(field, e.target.checked)} />{t('aiManagerConnector.sections.fieldAllowed')}</label>
              </div>
              <select value={config.profile.field_policies[field] || 'allow'} onChange={(e: ChangeEvent<HTMLSelectElement>) => updateFieldPolicy(field, e.target.value as AIManagerPolicyValue)} className="settings-select">
                {AI_MANAGER_POLICY_VALUES.map((policy) => <option key={policy} value={policy}>{t(`aiManagerConnector.policy.${policy}` as any)}</option>)}
              </select>
            </div>
          ))}
        </div>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Sparkles size={12} className="inline mr-1.5" />{t('aiManagerConnector.sections.creation')}</div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.agentCreate.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.agentCreate.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.agent_create_enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, agent_create_enabled: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.aiCreate.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.aiCreate.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.ai_create_enabled} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, ai_create_enabled: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.systemPrompt.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.systemPrompt.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.allow_system_prompt_override} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, allow_system_prompt_override: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.runtimeTools.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.runtimeTools.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.allow_runtime_tools} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, allow_runtime_tools: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.providerModel.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.providerModel.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.allow_provider_model_override} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, allow_provider_model_override: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.reasoning.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.reasoning.subtitle')}</div></div><label className="settings-toggle"><input type="checkbox" checked={config.creation.allow_reasoning_override} onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, creation: { ...current.creation, allow_reasoning_override: e.target.checked } }))} /><span className="settings-toggle-knob" /></label></div>
        <div className="settings-row settings-row--stacked"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.categoryPrefixes.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.categoryPrefixes.subtitle')}</div></div><textarea value={categoryPrefixText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setCategoryPrefixText(e.target.value)} placeholder="ai_os.hq" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" /></div>
        <div className="settings-row settings-row--stacked"><div className="settings-row-content"><div className="settings-row-title">{t('aiManagerConnector.sections.presets.title')}</div><div className="settings-row-subtitle">{t('aiManagerConnector.sections.presets.subtitle')}</div></div><textarea value={presetText} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setPresetText(e.target.value)} placeholder="gpt-4o" className="settings-input mt-2 min-h-[70px] w-full font-mono text-xs" /></div>
      </div>

      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t('aiManagerConnector.saveBar.hint')}</span>
        <button onClick={handleSave} disabled={saving} className="settings-save-btn">
          {saving ? <><Loader2 size={14} className="animate-spin" />{t('aiManagerConnector.saveBar.saving')}</> : <><Save size={14} />{t('aiManagerConnector.saveBar.save')}</>}
        </button>
      </div>
    </div>
  )
}

export default AIManagerConnectorPanel
