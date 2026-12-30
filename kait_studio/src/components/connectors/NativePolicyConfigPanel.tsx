import { useCallback, useEffect, useMemo, useState, type ChangeEvent } from 'react'
import { Globe2, Loader2, RefreshCw, Save, Shield, SlidersHorizontal } from 'lucide-react'
import clsx from 'clsx'

import { useTranslation, type TranslationKey } from '../../locales'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import {
  NATIVE_POLICY_VALUES,
  humanizeNativePolicyToken,
  localizeNativePolicyConfigSpec,
  parseNativePolicyListText,
  serializeNativePolicyConfig,
  stringifyNativePolicyList,
  translateNativePolicyActionLabel,
  type NativePolicyConfigContract,
  type NativePolicyConfigSpec,
  type NativePolicyFieldSpec,
  type NativePolicyValue,
} from './shared/nativePolicyConfigContract'
import { loadNativePolicyConfigFromConnectorEnv } from './shared/nativePolicyConfigStore'
import {
  deleteConnectorEnvVariable,
  findConnectorEnvVariable,
  listConnectorEnvVariables,
  upsertConnectorEnvVariables,
  type ConnectorEnvUpsertEntry,
} from './shared/userEnvStore'

interface NativePolicyConfigPanelProps {
  spec: NativePolicyConfigSpec
  embedded?: boolean
  connector?: {
    id?: string
    metadata?: Record<string, unknown> | null
  } | null
  /**
   * Fields a dedicated panel on the same surface owns (e.g. the browser panel's runtime rows own
   * allowed_runtimes). They are not drawn here, and a save writes their latest stored value
   * instead of the value loaded with this panel, so neither editor overwrites the other.
   */
  delegatedFieldKeys?: readonly string[]
}

function toIntegerInputValue(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : ''
}

const nativePolicyKey = (suffix: string): TranslationKey => `connectorDetails.nativePolicyConfig.${suffix}` as TranslationKey
const ASSETS_EXTERNAL_URL_ENV_KEY = 'ASSETS_EXTERNAL_URL'
const LEGACY_EXTERNAL_URL_ENV_KEY = 'EXTERNAL_URL'


function policyValueKey(policy: NativePolicyValue): TranslationKey {
  return nativePolicyKey(`policyValues.${policy}`)
}

/**
 * The enum's options, plus the stored value when it is not one of them (only
 * possible for a field without a usable fallback), so the select never shows a
 * different option than the one that will be saved.
 */
function enumOptionValues(field: NativePolicyFieldSpec, current: unknown): readonly string[] {
  const options = field.allowedValues || []
  return typeof current === 'string' && current && !options.includes(current) ? [...options, current] : options
}

/** The value the enum select shows (and saves) for the stored `current`. */
function enumDisplayValue(field: NativePolicyFieldSpec, current: unknown): string {
  return typeof current === 'string' ? current : String(field.defaultValue)
}

const NO_DELEGATED_FIELDS: readonly string[] = []
const NO_ACTIONS: readonly string[] = []

function NativePolicyConfigPanel({ spec, embedded = false, connector, delegatedFieldKeys = NO_DELEGATED_FIELDS }: NativePolicyConfigPanelProps) {
  const { t, locale } = useTranslation()
  const localizedSpec = useMemo(() => localizeNativePolicyConfigSpec(spec, locale), [locale, spec])
  const delegatedFieldKeySet = useMemo(() => new Set(delegatedFieldKeys), [delegatedFieldKeys])
  const ownFields = useMemo(
    () => localizedSpec.fields.filter((field) => !delegatedFieldKeySet.has(field.key)),
    [delegatedFieldKeySet, localizedSpec],
  )
  const stopActionKeys = localizedSpec.stopActionKeys || NO_ACTIONS
  const runtimeActionKeys = useMemo(() => {
    const stops = new Set(localizedSpec.stopActionKeys || NO_ACTIONS)
    return (localizedSpec.nonConfigurableActionKeys || NO_ACTIONS).filter((action) => !stops.has(action))
  }, [localizedSpec])
  const isAssetsConnector = localizedSpec.connectorId === 'native-assets'
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [config, setConfig] = useState<NativePolicyConfigContract | null>(null)
  const [listTexts, setListTexts] = useState<Record<string, string>>({})
  const [integerTexts, setIntegerTexts] = useState<Record<string, string>>({})
  const [assetExternalUrlText, setAssetExternalUrlText] = useState('')
  const [assetExternalUrlExists, setAssetExternalUrlExists] = useState(false)

  const connectorPolicySurfaces = useMemo(() => {
    const metadata = connector?.metadata || {}
    const capabilitySurface = metadata.capability_surface
    if (!capabilitySurface || typeof capabilitySurface !== 'object' || Array.isArray(capabilitySurface)) return []
    const rawPolicySurfaces = (capabilitySurface as Record<string, unknown>).policy_surfaces
    if (!Array.isArray(rawPolicySurfaces)) return []
    return rawPolicySurfaces.flatMap((surface) => (typeof surface === 'string' && surface.trim() ? [surface.trim()] : []))
  }, [connector])

  const syncDerivedInputState = useCallback((nextConfig: NativePolicyConfigContract) => {
    const nextListTexts: Record<string, string> = {}
    const nextIntegerTexts: Record<string, string> = {}

    for (const field of localizedSpec.fields) {
      if (field.kind === 'stringList') {
        nextListTexts[field.key] = stringifyNativePolicyList(nextConfig[field.key])
      }
      if (field.kind === 'integer') {
        nextIntegerTexts[field.key] = toIntegerInputValue(nextConfig[field.key])
      }
    }

    setListTexts(nextListTexts)
    setIntegerTexts(nextIntegerTexts)
  }, [localizedSpec])

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      clearError()
      const nextConfig = await loadNativePolicyConfigFromConnectorEnv(localizedSpec)
      setConfig(nextConfig)
      syncDerivedInputState(nextConfig)
      if (isAssetsConnector) {
        const variables = await listConnectorEnvVariables()
        const dedicatedExternalUrlVar = findConnectorEnvVariable(variables, ASSETS_EXTERNAL_URL_ENV_KEY)
        const legacyExternalUrlVar = findConnectorEnvVariable(variables, LEGACY_EXTERNAL_URL_ENV_KEY)
        const displayedExternalUrlVar = dedicatedExternalUrlVar || legacyExternalUrlVar
        const externalUrlValue = displayedExternalUrlVar?.value || displayedExternalUrlVar?.value_masked || ''
        setAssetExternalUrlText(externalUrlValue)
        setAssetExternalUrlExists(Boolean(dedicatedExternalUrlVar))
      } else {
        setAssetExternalUrlText('')
        setAssetExternalUrlExists(false)
      }
    } catch (err) {
      console.error(`Failed to load ${localizedSpec.envKey}:`, err)
      showError(t(nativePolicyKey('feedback.loadFailed'), { envKey: localizedSpec.envKey }))
    } finally {
      setLoading(false)
    }
  }, [clearError, isAssetsConnector, localizedSpec, showError, syncDerivedInputState, t])

  useEffect(() => {
    void loadConfig()
  }, [loadConfig])

  const updateConfig = (updater: (current: NativePolicyConfigContract) => NativePolicyConfigContract) => {
    setConfig((current) => (current ? updater(current) : current))
  }

  const updateActionPolicy = (action: string, value: NativePolicyValue) => {
    updateConfig((current) => ({
      ...current,
      dangerous_actions: {
        ...current.dangerous_actions,
        [action]: value,
      },
    }))
  }

  const updateBooleanField = (field: NativePolicyFieldSpec, checked: boolean) => {
    updateConfig((current) => ({ ...current, [field.key]: checked }))
  }

  const updateEnumField = (field: NativePolicyFieldSpec, value: string) => {
    updateConfig((current) => ({ ...current, [field.key]: value }))
  }

  const updateListText = (field: NativePolicyFieldSpec, value: string) => {
    setListTexts((current) => ({ ...current, [field.key]: value }))
    updateConfig((current) => ({
      ...current,
      [field.key]: parseNativePolicyListText(field, value),
    }))
  }

  const updateIntegerText = (field: NativePolicyFieldSpec, value: string) => {
    setIntegerTexts((current) => ({ ...current, [field.key]: value }))
    updateConfig((current) => ({
      ...current,
      [field.key]: value.trim() ? Number(value) : field.defaultValue,
    }))
  }

  const handleSave = async () => {
    if (!config) return

    try {
      setSaving(true)
      clearAll()
      const payload: NativePolicyConfigContract = { ...config }

      for (const field of localizedSpec.fields) {
        if (field.kind === 'stringList') {
          payload[field.key] = parseNativePolicyListText(field, listTexts[field.key] || '')
        }
        if (field.kind === 'integer') {
          const value = integerTexts[field.key]
          payload[field.key] = value && value.trim() ? Number(value) : field.defaultValue
        }
      }

      if (delegatedFieldKeySet.size > 0) {
        // The owning panel may have saved these since this panel loaded: keep what is stored.
        const stored = await loadNativePolicyConfigFromConnectorEnv(localizedSpec)
        for (const key of delegatedFieldKeySet) {
          payload[key] = stored[key]
        }
      }

      const serialized = serializeNativePolicyConfig(payload, localizedSpec)
      const normalizedAssetExternalUrl = assetExternalUrlText.trim()
      const envEntries: ConnectorEnvUpsertEntry[] = [{ key: localizedSpec.envKey, value: serialized }]
      if (isAssetsConnector && normalizedAssetExternalUrl) {
        envEntries.push({ key: ASSETS_EXTERNAL_URL_ENV_KEY, value: normalizedAssetExternalUrl, isSecret: false })
      }
      await upsertConnectorEnvVariables(envEntries)
      if (isAssetsConnector && !normalizedAssetExternalUrl && assetExternalUrlExists) {
        await deleteConnectorEnvVariable(ASSETS_EXTERNAL_URL_ENV_KEY)
      }
      const normalized = JSON.parse(serialized) as NativePolicyConfigContract
      setConfig(normalized)
      syncDerivedInputState(normalized)
      if (isAssetsConnector) {
        setAssetExternalUrlText(normalizedAssetExternalUrl)
        setAssetExternalUrlExists(Boolean(normalizedAssetExternalUrl))
      }
      showSuccess(
        t(nativePolicyKey('feedback.saveSuccess'), {
          envKey: isAssetsConnector ? `${localizedSpec.envKey} / ${ASSETS_EXTERNAL_URL_ENV_KEY}` : localizedSpec.envKey,
        }),
        3000,
      )
    } catch (err) {
      console.error(`Failed to save ${localizedSpec.envKey}:`, err)
      showError(getConnectorApiErrorMessage(err, t(nativePolicyKey('feedback.saveFailed'), { envKey: localizedSpec.envKey })))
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
            <Shield size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{localizedSpec.title}</div>
            <div className="settings-section-subtitle">{localizedSpec.description}</div>
          </div>
          <button onClick={() => void loadConfig()} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle"><Shield size={16} /></div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t(nativePolicyKey('runtimeSsot.title'))}</div>
            <div className="settings-row-subtitle">
              {t(nativePolicyKey('runtimeSsot.subtitle'), { envKey: localizedSpec.envKey })}
            </div>
          </div>
          <span className="rounded-full border border-ide-border px-2 py-1 text-[11px] font-mono">{localizedSpec.envKey}</span>
        </div>
        <div className="settings-row">
          <div className="settings-row-content">
            <div className="settings-row-title">{t(nativePolicyKey('enabled.title'))}</div>
            <div className="settings-row-subtitle">{t(nativePolicyKey('enabled.subtitle'))}</div>
          </div>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={Boolean(config.enabled)}

              aria-label={t(nativePolicyKey('enabled.title'))}
              onChange={(event: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, enabled: event.target.checked }))}
            />
            <span className="settings-toggle-knob" />
          </label>
        </div>
      </div>

      {connectorPolicySurfaces.length > 0 && (
        <div className="settings-group mb-4">
          <div className="settings-group-label"><SlidersHorizontal size={12} className="inline mr-1.5" />{t(nativePolicyKey('manifestDisclosure.title'))}</div>
          <div className="flex flex-wrap gap-2 p-3">
            {connectorPolicySurfaces.map((surface) => (
              <span key={surface} className="rounded-full border border-ide-border px-2 py-1 text-xs">{surface}</span>
            ))}
          </div>
          <p className="px-3 pb-3 text-xs text-ide-muted">
            {t(nativePolicyKey('manifestDisclosure.subtitle'), { envKey: localizedSpec.envKey })}
          </p>
        </div>
      )}

      {isAssetsConnector && (
        <div className="settings-group mb-4" data-testid="assets-external-url-settings">
          <div className="settings-group-label"><Globe2 size={12} className="inline mr-1.5" />{t(nativePolicyKey('externalUrl.title'))}</div>
          <div className="settings-row settings-row--stacked">
            <div className="settings-row-content">
              <div className="settings-row-title">{t(nativePolicyKey('externalUrl.label'))}</div>
              <div className="settings-row-subtitle">{t(nativePolicyKey('externalUrl.description'))}</div>
              <div className="mt-1 font-mono text-[11px] text-ide-muted">{ASSETS_EXTERNAL_URL_ENV_KEY}</div>
            </div>
            <input
              type="url"
              value={assetExternalUrlText}
              onChange={(event: ChangeEvent<HTMLInputElement>) => setAssetExternalUrlText(event.target.value)}
              placeholder={t(nativePolicyKey('externalUrl.placeholder'))}
              className="settings-input mt-2 w-full font-mono text-xs"
              spellCheck={false}
            />
            <p className="mt-1 text-[11px] text-ide-muted">
              {t(nativePolicyKey('externalUrl.hint'))}
            </p>
          </div>
        </div>
      )}

      <div className="settings-group mb-4">
        <div className="settings-group-label"><Shield size={12} className="inline mr-1.5" />{t(nativePolicyKey('actionPolicy.title'))}</div>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {localizedSpec.actionKeys.map((action) => (
            <div key={action} className="settings-row">
              <div className="settings-row-content">
                <div className="settings-row-title">{translateNativePolicyActionLabel(action, locale)}</div>
                <div className="settings-row-subtitle font-mono">dangerous_actions.{action}</div>
              </div>
              <select
                value={config.dangerous_actions[action] || 'allow'}

                aria-label={translateNativePolicyActionLabel(action, locale)}
                onChange={(event: ChangeEvent<HTMLSelectElement>) => updateActionPolicy(action, event.target.value as NativePolicyValue)}
                className="settings-select"
              >
                {NATIVE_POLICY_VALUES.map((policy) => <option key={policy} value={policy}>{t(policyValueKey(policy))}</option>)}
              </select>
            </div>
          ))}
        </div>
        {stopActionKeys.length > 0 && (
          <p className="px-3 pt-2 text-xs text-ide-muted" data-testid="native-policy-stop-actions">
            {t(nativePolicyKey('actionPolicy.stopActions'), { actions: stopActionKeys.map((action) => translateNativePolicyActionLabel(action, locale)).join(', ') })}
          </p>
        )}
        {runtimeActionKeys.length > 0 && (
          <p className="px-3 pt-1 text-xs text-ide-muted" data-testid="native-policy-runtime-actions">
            {t(nativePolicyKey('actionPolicy.runtimeActions'), { actions: runtimeActionKeys.map((action) => translateNativePolicyActionLabel(action, locale)).join(', ') })}
          </p>
        )}
      </div>

      {ownFields.length > 0 && (
        <div className="settings-group mb-4">
          <div className="settings-group-label"><SlidersHorizontal size={12} className="inline mr-1.5" />{t(nativePolicyKey('featureFields.title'))}</div>
          {ownFields.map((field) => (
            <div key={field.key} className={clsx('settings-row', field.kind === 'stringList' && 'settings-row--stacked')}>
              <div className="settings-row-content">
                <div className="settings-row-title">{field.label}</div>
                <div className="settings-row-subtitle">{field.description}</div>
                <div className="mt-1 font-mono text-[11px] text-ide-muted">{field.key}</div>
                {field.kind === 'enum' && field.valueWarning && field.valueWarningWhen?.includes(enumDisplayValue(field, config[field.key])) && (
                  <div role="alert" className="mt-1 text-[11px] text-ide-warning" data-testid={`native-policy-value-warning-${field.key}`}>
                    {field.valueWarning}
                  </div>
                )}
              </div>
              {field.kind === 'boolean' && (
                <label className="settings-toggle">
                  <input
                    type="checkbox"
                    checked={Boolean(config[field.key])}

                    aria-label={field.label}
                    onChange={(event: ChangeEvent<HTMLInputElement>) => updateBooleanField(field, event.target.checked)}
                  />
                  <span className="settings-toggle-knob" />
                </label>
              )}
              {field.kind === 'integer' && (
                <input
                  type="number"
                  min={field.min}
                  max={field.max}
                  value={integerTexts[field.key] || ''}

                  aria-label={field.label}
                  onChange={(event: ChangeEvent<HTMLInputElement>) => updateIntegerText(field, event.target.value)}
                  className="settings-input max-w-[180px] font-mono"
                />
              )}
              {field.kind === 'enum' && (
                <select
                  value={enumDisplayValue(field, config[field.key])}
                  aria-label={field.label}
                  onChange={(event: ChangeEvent<HTMLSelectElement>) => updateEnumField(field, event.target.value)}
                  className="settings-select"
                >
                  {enumOptionValues(field, config[field.key]).map((value) => (
                    <option key={value} value={value}>{field.optionLabels?.[value] || humanizeNativePolicyToken(value)}</option>
                  ))}
                </select>
              )}
              {field.kind === 'stringList' && (
                <div className="mt-2 w-full">
                  <textarea
                    value={listTexts[field.key] || ''}

                    aria-label={field.label}
                    onChange={(event: ChangeEvent<HTMLTextAreaElement>) => updateListText(field, event.target.value)}
                    className="settings-input min-h-[76px] w-full font-mono text-xs"
                    spellCheck={false}
                  />
                  {field.allowedValues && (
                    <div className="mt-1 text-[11px] text-ide-muted">
                      {t(nativePolicyKey('allowedValues'), { values: field.allowedValues.join(', ') })}
                    </div>
                  )}
                  {field.emptyListMeansNone && field.emptyListWarning && !(listTexts[field.key] || '').trim() && (
                    <div role="note" className="mt-1 text-[11px] text-ide-warning">
                      {field.emptyListWarning}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t(nativePolicyKey('save.hint'))}</span>
        <button onClick={() => void handleSave()} disabled={saving} className="settings-save-btn">
          {saving ? (
            <><Loader2 size={14} className="animate-spin" />{t(nativePolicyKey('save.saving'))}</>
          ) : (
            <><Save size={14} />{t(nativePolicyKey('save.button'), { envKey: localizedSpec.envKey })}</>
          )}
        </button>
      </div>
    </div>
  )
}

export default NativePolicyConfigPanel
