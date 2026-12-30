import { useState, useEffect, useCallback, useMemo, type ChangeEvent, type ReactNode } from 'react'
import {
  AlertTriangle,
  Archive,
  BrainCircuit,
  Clock,
  GitBranch,
  Loader2,
  Network,
  Paperclip,
  RefreshCw,
  RotateCcw,
  Save,
  Search,
  Shield,
  Timer,
  Users,
} from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../locales'
import { ConfirmModal, useConfirm } from '../ui'
import CommittedIntegerInput from '../ui/CommittedIntegerInput'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import { getConnectorApiErrorMessage } from './shared/apiError'
import {
  AINetworkConfigUnreadableError,
  loadAINetworkConfigSnapshot,
  resetAINetworkConfigToDefaults,
  saveAINetworkConfigChanges,
} from './shared/aiNetworkConfigStore'
import {
  AI_NETWORK_ACTION_KEYS,
  AI_NETWORK_ATTACHMENT_MODES,
  AI_NETWORK_CONFIG_ENV_KEY,
  AI_NETWORK_EXECUTION_MODES,
  AI_NETWORK_FIELDS,
  AI_NETWORK_POLICY_VALUES,
  AI_NETWORK_SCAN_MODES,
  getAINetworkFieldSpec,
  normalizeAINetworkConfig,
  parsePrefixList,
  storedDeprecatedAINetworkFields,
  stringifyPrefixList,
  toggleAINetworkListValue,
  type AINetworkActionKey,
  type AINetworkAttachmentMode,
  type AINetworkConfigContract,
  type AINetworkConfigSnapshot,
  type AINetworkDelegationConfigContract,
  type AINetworkExecutionMode,
  type AINetworkField,
  type AINetworkFieldSpec,
  type AINetworkFetchConfigContract,
  type AINetworkPolicyValue,
  type AINetworkScanMode,
  type OptionalBool,
} from './shared/aiNetworkConfigContract'

const ACTION_LABEL_KEYS: Record<AINetworkActionKey, string> = {
  scan_intelligence_network: 'aiNetworkConnector.actions.scan.label',
  delegate_task: 'aiNetworkConnector.actions.delegate.label',
  fetch_delegation_result: 'aiNetworkConnector.actions.fetch.label',
}

const ACTION_DESCRIPTION_KEYS: Record<AINetworkActionKey, string> = {
  scan_intelligence_network: 'aiNetworkConnector.actions.scan.description',
  delegate_task: 'aiNetworkConnector.actions.delegate.description',
  fetch_delegation_result: 'aiNetworkConnector.actions.fetch.description',
}

const MIB = 1024 * 1024

type DelegationIntField =
  | 'max_delegation_depth'
  | 'max_concurrent_delegations'
  | 'max_attachment_count'
  | 'max_attachment_bytes_per_file'
  | 'max_total_attachment_bytes'
  | 'max_inline_attachment_bytes'
  | 'max_parsed_attachment_chars'
  | 'active_tool_sync_wait_cap_seconds'
  | 'default_sync_timeout_seconds'

function optionalBoolToSelectValue(value: OptionalBool): 'inherit' | 'true' | 'false' {
  if (value === true) return 'true'
  if (value === false) return 'false'
  return 'inherit'
}

function selectValueToOptionalBool(value: string): OptionalBool {
  if (value === 'true') return true
  if (value === 'false') return false
  return null
}

/** Range text for the invalid-draft message; byte caps are shown in MB. */
function formatBound(value: number, bytes: boolean): string {
  if (!bytes) return value.toLocaleString('en-US')
  const mb = value / MIB
  return Number.isInteger(mb) ? String(mb) : mb.toFixed(3).replace(/0+$/, '').replace(/\.$/, '')
}

function specBounds(spec: AINetworkFieldSpec, config: AINetworkConfigContract): { min: number; max: number } {
  const dynamicMax = spec.maxFromField
    ? Number(config.delegation[spec.maxFromField.split('.')[1] as keyof AINetworkDelegationConfigContract])
    : spec.max
  return { min: spec.min ?? 0, max: dynamicMax ?? spec.max ?? Number.MAX_SAFE_INTEGER }
}

function displayStoredValue(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value)
}

function SettingsRow({
  title,
  subtitle,
  children,
  stacked = false,
  icon,
}: {
  title: string
  subtitle?: ReactNode
  children?: ReactNode
  stacked?: boolean
  icon?: ReactNode
}) {
  return (
    <div className={clsx('settings-row', stacked && 'settings-row--stacked')}>
      {icon ? <div className="settings-row-icon settings-row-icon--subtle">{icon}</div> : null}
      <div className="settings-row-content">
        <div className="settings-row-title">{title}</div>
        {subtitle ? <div className="settings-row-subtitle">{subtitle}</div> : null}
      </div>
      {children}
    </div>
  )
}

function AINetworkConnectorPanel({ embedded = false }: { embedded?: boolean }) {
  const { t } = useTranslation()
  const tk = useCallback((key: string, params?: Record<string, string | number>) => t(key as TranslationKey, params), [t])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()
  const [confirm, confirmModalProps] = useConfirm()
  const [snapshot, setSnapshot] = useState<AINetworkConfigSnapshot | null>(null)
  const [baseline, setBaseline] = useState<AINetworkConfigContract | null>(null)
  // The person's edits on top of the loaded value, never re-normalized. The
  // panel shows `config` = normalize(intent), the value the runtime would
  // enforce (a force mode outside the allowed list shows as "no force", the
  // inline cap never shows above the total cap). Save diffs `intent` against
  // `baseline`, so a field that only moved because normalization derived it
  // from another field is not written (buildAINetworkConfigPatches).
  const [intent, setIntent] = useState<AINetworkConfigContract | null>(null)
  const config = useMemo(() => (intent ? normalizeAINetworkConfig(intent) : null), [intent])
  const [scanPrefixText, setScanPrefixText] = useState('')
  const [delegationPrefixText, setDelegationPrefixText] = useState('')
  const [clearDeprecatedIds, setClearDeprecatedIds] = useState<string[]>([])
  // Number fields keep the typed text as a local draft and only commit (range
  // check + runtime normalization) on blur, Enter, or the click that moves focus
  // to Save. A draft that fails the range check stays visible and blocks Save,
  // so a rejected entry is never dropped silently.
  const [invalidNumberFields, setInvalidNumberFields] = useState<string[]>([])

  const setNumberFieldInvalid = useCallback((id: string, invalid: boolean) => {
    setInvalidNumberFields((current) => {
      const has = current.includes(id)
      if (invalid === has) return current
      return invalid ? [...current, id] : current.filter((item) => item !== id)
    })
  }, [])

  const applySnapshot = useCallback((next: AINetworkConfigSnapshot) => {
    setSnapshot(next)
    setBaseline(next.config)
    setIntent(next.config)
    setClearDeprecatedIds([])
    setScanPrefixText(next.config ? stringifyPrefixList(next.config.scan.allowed_category_prefixes) : '')
    setDelegationPrefixText(next.config ? stringifyPrefixList(next.config.delegation.allowed_target_category_prefixes) : '')
  }, [])

  /** Returns false when the reload itself failed (its own error is then shown). */
  const loadConfig = useCallback(async (): Promise<boolean> => {
    try {
      setLoading(true)
      clearError()
      applySnapshot(await loadAINetworkConfigSnapshot())
      return true
    } catch (err) {
      console.error('Failed to load AI network config:', err)
      showError(t('aiNetworkConnector.messages.loadFailed'))
      return false
    } finally {
      setLoading(false)
    }
  }, [applySnapshot, clearError, showError, t])

  useEffect(() => {
    loadConfig()
  }, [loadConfig])

  const deprecatedStored = useMemo(() => storedDeprecatedAINetworkFields(snapshot?.raw ?? null), [snapshot])

  // Edits change only the leaf the person touched; `config` re-derives the rest.
  const updateConfig = (updater: (current: AINetworkConfigContract) => AINetworkConfigContract) => {
    setIntent((current) => (current ? updater(current) : current))
  }

  const updateDelegation = (patch: Partial<AINetworkDelegationConfigContract>) => {
    updateConfig((current) => ({ ...current, delegation: { ...current.delegation, ...patch } }))
  }

  const setDelegationInt = (key: DelegationIntField, value: number) => {
    updateDelegation({ [key]: value } as Partial<AINetworkDelegationConfigContract>)
  }

  const updateFetch = (patch: Partial<AINetworkFetchConfigContract>) => {
    updateConfig((current) => ({ ...current, fetch: { ...current.fetch, ...patch } }))
  }

  const updateActionPolicy = (action: AINetworkActionKey, value: AINetworkPolicyValue) => {
    updateConfig((current) => ({
      ...current,
      dangerous_actions: {
        ...current.dangerous_actions,
        [action]: value,
      },
    }))
  }

  /** The person's edits (not re-normalized; see `intent`). */
  const buildEdited = (): AINetworkConfigContract | null => {
    if (!intent || !baseline) return null
    // A prefix box the person did not touch keeps the stored list as-is (the
    // box joins with newlines but also splits on commas).
    const scanPrefixes = scanPrefixText === stringifyPrefixList(baseline.scan.allowed_category_prefixes)
      ? intent.scan.allowed_category_prefixes
      : parsePrefixList(scanPrefixText)
    const targetPrefixes = delegationPrefixText === stringifyPrefixList(baseline.delegation.allowed_target_category_prefixes)
      ? intent.delegation.allowed_target_category_prefixes
      : parsePrefixList(delegationPrefixText)
    return {
      ...intent,
      scan: { ...intent.scan, allowed_category_prefixes: scanPrefixes },
      delegation: { ...intent.delegation, allowed_target_category_prefixes: targetPrefixes },
    }
  }

  const handleSave = async () => {
    const edited = buildEdited()
    if (!edited || !baseline || invalidNumberFields.length > 0) return
    try {
      setSaving(true)
      clearAll()
      const result = await saveAINetworkConfigChanges({
        baseline,
        edited,
        clearDeprecated: deprecatedStored
          .filter(({ spec }) => clearDeprecatedIds.includes(spec.id))
          .map(({ spec }) => spec),
      })
      applySnapshot(result.snapshot)
      showSuccess(
        result.changedLeafCount > 0
          ? t('aiNetworkConnector.messages.saved')
          : t('aiNetworkConnector.messages.noChanges'),
        3000,
      )
    } catch (err) {
      console.error('Failed to save AI network config:', err)
      if (err instanceof AINetworkConfigUnreadableError) {
        // Reload first: loadConfig clears the error banner, so the "save was
        // refused" message is shown only after it (otherwise React batches the
        // two updates and the message never appears).
        if (await loadConfig()) {
          showError(t('aiNetworkConnector.messages.storedChangedUnreadable'))
        }
        return
      }
      showError(getConnectorApiErrorMessage(err, t('aiNetworkConnector.messages.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  const handleResetToDefaults = async () => {
    const confirmed = await confirm({
      title: t('aiNetworkConnector.messages.resetConfirmTitle'),
      message: t('aiNetworkConnector.messages.resetConfirmMessage'),
      confirmText: t('aiNetworkConnector.messages.resetToDefaults'),
      cancelText: t('common.cancel'),
      variant: 'danger',
    })
    if (!confirmed) return
    try {
      setSaving(true)
      clearAll()
      applySnapshot(await resetAINetworkConfigToDefaults())
      showSuccess(t('aiNetworkConnector.messages.resetDone'), 3000)
    } catch (err) {
      console.error('Failed to reset AI network config:', err)
      showError(getConnectorApiErrorMessage(err, t('aiNetworkConnector.messages.resetFailed')))
    } finally {
      setSaving(false)
    }
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8">
        <Loader2 size={24} className="animate-spin text-ide-accent" />
      </div>
    )
  }

  const header = !embedded ? (
    <div className="settings-section-header">
      <div className="settings-section-icon settings-section-icon--blue">
        <Network size={18} />
      </div>
      <div className="flex-1">
        <div className="settings-section-title">{t('aiNetworkConnector.title')}</div>
        <div className="settings-section-subtitle">{t('aiNetworkConnector.subtitle')}</div>
      </div>
      <button onClick={loadConfig} className="btn-icon" title={t('common.refresh')}>
        <RefreshCw size={14} />
      </button>
    </div>
  ) : null

  if (!config || !snapshot || (snapshot.status !== 'ok' && snapshot.status !== 'absent')) {
    const unreadable = snapshot?.status === 'unreadable'
    return (
      <div className={clsx('settings-section', embedded && 'pt-0')}>
        {header}
        <ConnectorStatusToast error={error} success={success} />
        {snapshot ? (
          <div
            className="mb-4 flex items-start gap-2 rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] px-3 py-2 text-xs text-[var(--status-danger-text)]"
            role="alert"
            data-testid="ai-network-config-unreadable"
          >
            <AlertTriangle size={13} className="mt-0.5 shrink-0" />
            <div className="min-w-0 flex-1">
              <div>{unreadable ? t('aiNetworkConnector.messages.unreadableStored') : t('aiNetworkConnector.messages.invalidStored')}</div>
              <div className="mt-1 font-mono text-[10px] opacity-80">{AI_NETWORK_CONFIG_ENV_KEY}</div>
              <button
                type="button"
                className="mt-2 inline-flex items-center gap-1 rounded-lg border border-current/40 px-2 py-1 text-[11px]"
                disabled={saving}
                onClick={() => void handleResetToDefaults()}
              >
                <RotateCcw size={11} /> {t('aiNetworkConnector.messages.resetToDefaults')}
              </button>
            </div>
          </div>
        ) : null}
        <div className="settings-save-bar settings-save-bar--embedded">
          <span className="settings-save-hint">{t('aiNetworkConnector.saveBar.hint')}</span>
          <button disabled className="settings-save-btn" data-testid="ai-network-save">
            <Save size={14} />
            {t('aiNetworkConnector.saveBar.save')}
          </button>
        </div>
        <ConfirmModal {...confirmModalProps} />
      </div>
    )
  }

  const schemaLabel = (id: string) => {
    const spec = getAINetworkFieldSpec(id)
    return tk(`aiNetworkConnector.schema.${spec.i18nBase}.label`)
  }
  const schemaDescription = (id: string) => {
    const spec = getAINetworkFieldSpec(id)
    return tk(`aiNetworkConnector.schema.${spec.i18nBase}.description`)
  }

  /**
   * One integer field from the registry. The typed text stays a local draft
   * (CommittedIntegerInput) so intermediate text such as "5" on the way to
   * "5000", "" or "0." is never clamped; the value is range-checked and
   * normalized once on commit. Byte caps are edited in MB and stored in bytes.
   */
  const renderIntField = (specId: string, value: number, commit: (next: number) => void) => {
    const spec = getAINetworkFieldSpec(specId)
    const { min, max } = specBounds(spec, config)
    const bytes = spec.unit === 'bytes'
    const invalid = invalidNumberFields.includes(spec.id)
    const input = (
      <CommittedIntegerInput
        value={value}
        min={min}
        max={max}
        displayScale={bytes ? MIB : 1}
        // Clearing a field is not a value; an empty draft restores the current one.
        emptyCommitValue={value}
        onCommit={(next) => {
          if (next !== null) commit(next)
        }}
        onInvalidChange={(next) => setNumberFieldInvalid(spec.id, next)}
        className={clsx(
          'settings-input w-24',
          invalid && 'border-[var(--status-danger-border)] text-[var(--status-danger-text)]',
        )}
        aria-label={spec.i18nBase ? schemaLabel(spec.id) : spec.id}
        data-testid={`ai-network-field-${spec.id}`}
      />
    )
    return (
      <div className="flex shrink-0 flex-col items-end gap-1">
        {bytes ? (
          <div className="flex items-center gap-1.5">
            {input}
            <span className="text-xs text-ide-muted">{t('aiNetworkConnector.units.mb')}</span>
          </div>
        ) : input}
        {invalid ? (
          <span className="text-[11px] text-[var(--status-danger-text)]" role="alert">
            {bytes
              ? t('aiNetworkConnector.messages.invalidSize', { min: formatBound(min, true), max: formatBound(max, true) })
              : t('aiNetworkConnector.messages.invalidNumber', { min: formatBound(min, false), max: formatBound(max, false) })}
          </span>
        ) : null}
      </div>
    )
  }

  const renderDelegationInt = (key: DelegationIntField) => renderIntField(
    `delegation.${key}`,
    config.delegation[key],
    (next) => setDelegationInt(key, next),
  )

  const allowedExecutionModes = config.delegation.allowed_execution_modes
  const allowedAttachmentModes = config.delegation.allowed_attachment_modes
  const executionModeChoices = allowedExecutionModes.length > 0 ? allowedExecutionModes : AI_NETWORK_EXECUTION_MODES
  const attachmentModeChoices = allowedAttachmentModes.length > 0 ? allowedAttachmentModes : AI_NETWORK_ATTACHMENT_MODES

  return (
    <div className={clsx('settings-section', embedded && 'pt-0')}>
      {header}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group mb-4">
        <SettingsRow
          icon={<Shield size={16} />}
          title={t('aiNetworkConnector.sections.master.title')}
          subtitle={t('aiNetworkConnector.sections.master.subtitle')}
        >
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={config.enabled}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({ ...current, enabled: e.target.checked }))}
            />
            <span className="settings-toggle-knob" />
          </label>
        </SettingsRow>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">
          <Shield size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.actionPolicy')}
        </div>
        {AI_NETWORK_ACTION_KEYS.map((action) => (
          <SettingsRow key={action} title={tk(ACTION_LABEL_KEYS[action])} subtitle={tk(ACTION_DESCRIPTION_KEYS[action])}>
            <select
              value={config.dangerous_actions[action] || 'allow'}
              onChange={(e: ChangeEvent<HTMLSelectElement>) => updateActionPolicy(action, e.target.value as AINetworkPolicyValue)}
              className="settings-select"
            >
              {AI_NETWORK_POLICY_VALUES.map((policy) => (
                <option key={policy} value={policy}>
                  {tk(`aiNetworkConnector.policy.${policy}`)}
                </option>
              ))}
            </select>
          </SettingsRow>
        ))}
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">
          <Search size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.scan')}
        </div>
        <SettingsRow title={t('aiNetworkConnector.sections.scanAccess.title')} subtitle={t('aiNetworkConnector.sections.scanAccess.subtitle')}>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={config.scan.enabled}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateConfig((current) => ({
                ...current,
                scan: { ...current.scan, enabled: e.target.checked },
              }))}
            />
            <span className="settings-toggle-knob" />
          </label>
        </SettingsRow>

        <SettingsRow stacked title={t('aiNetworkConnector.sections.scanModes')} subtitle={t('aiNetworkConnector.sections.scanModesDescription')}>
          <div className="flex flex-wrap gap-2 pt-2">
            {AI_NETWORK_SCAN_MODES.map((mode) => (
              <label key={mode} className="inline-flex items-center gap-2 rounded-lg border border-ide-border bg-ide-bg px-2.5 py-1.5 text-xs text-ide-text">
                <input
                  type="checkbox"
                  checked={config.scan.allowed_modes.includes(mode)}
                  onChange={() => updateConfig((current) => ({
                    ...current,
                    scan: { ...current.scan, allowed_modes: toggleAINetworkListValue<AINetworkScanMode>(current.scan.allowed_modes, mode, AI_NETWORK_SCAN_MODES) },
                  }))}
                />
                {tk(`aiNetworkConnector.scanModes.${mode}`)}
              </label>
            ))}
          </div>
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.maxResults.title')} subtitle={t('aiNetworkConnector.sections.maxResults.subtitle')}>
          {renderIntField('scan.max_results_limit', config.scan.max_results_limit, (next) => updateConfig((current) => ({
            ...current,
            scan: { ...current.scan, max_results_limit: next },
          })))}
        </SettingsRow>

        <SettingsRow stacked title={t('aiNetworkConnector.sections.allowedFields')} subtitle={t('aiNetworkConnector.sections.allowedFieldsDescription')}>
          <div className="grid grid-cols-2 gap-2 pt-2 md:grid-cols-3">
            {AI_NETWORK_FIELDS.map((field) => (
              <label key={field} className="inline-flex items-center gap-2 rounded-lg border border-ide-border bg-ide-bg px-2.5 py-1.5 text-xs text-ide-text">
                <input
                  type="checkbox"
                  checked={config.scan.allowed_fields.includes(field)}
                  onChange={() => updateConfig((current) => ({
                    ...current,
                    scan: { ...current.scan, allowed_fields: toggleAINetworkListValue<AINetworkField>(current.scan.allowed_fields, field, AI_NETWORK_FIELDS) },
                  }))}
                />
                {field}
              </label>
            ))}
          </div>
        </SettingsRow>

        <SettingsRow stacked title={t('aiNetworkConnector.sections.categoryScope.title')} subtitle={t('aiNetworkConnector.sections.categoryScope.subtitle')}>
          <textarea
            value={scanPrefixText}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setScanPrefixText(e.target.value)}
            placeholder={t('aiNetworkConnector.sections.categoryScope.placeholder')}
            className="settings-input mt-2 min-h-[74px] w-full font-mono text-xs"
          />
        </SettingsRow>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">
          <Users size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.delegation')}
        </div>
        <SettingsRow title={t('aiNetworkConnector.sections.delegationAccess.title')} subtitle={t('aiNetworkConnector.sections.delegationAccess.subtitle')}>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={config.delegation.enabled}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateDelegation({ enabled: e.target.checked })}
            />
            <span className="settings-toggle-knob" />
          </label>
        </SettingsRow>

        <SettingsRow
          stacked
          title={schemaLabel('delegation.allowed_execution_modes')}
          subtitle={
            <>
              {schemaDescription('delegation.allowed_execution_modes')}
              {allowedExecutionModes.length === 0 ? (
                <span className="mt-1 block text-[var(--status-warning-text)]">{t('aiNetworkConnector.sections.emptyListDeniesAll')}</span>
              ) : null}
            </>
          }
        >
          <div className="flex flex-wrap gap-2 pt-2">
            {AI_NETWORK_EXECUTION_MODES.map((mode) => (
              <label key={mode} className="inline-flex items-center gap-2 rounded-lg border border-ide-border bg-ide-bg px-2.5 py-1.5 text-xs text-ide-text">
                <input
                  type="checkbox"
                  checked={allowedExecutionModes.includes(mode)}
                  onChange={() => updateConfig((current) => ({
                    ...current,
                    delegation: {
                      ...current.delegation,
                      allowed_execution_modes: toggleAINetworkListValue<AINetworkExecutionMode>(
                        current.delegation.allowed_execution_modes,
                        mode,
                        AI_NETWORK_EXECUTION_MODES,
                      ),
                    },
                  }))}
                />
                {mode}
              </label>
            ))}
          </div>
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.forceExecutionMode.title')} subtitle={t('aiNetworkConnector.sections.forceExecutionMode.subtitle')}>
          <select
            value={config.delegation.force_execution_mode || 'inherit'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateDelegation({
              force_execution_mode: e.target.value === 'inherit' ? null : e.target.value as AINetworkExecutionMode,
            })}
            className="settings-select"
            aria-label={t('aiNetworkConnector.sections.forceExecutionMode.title')}
          >
            <option value="inherit">{t('aiNetworkConnector.values.inherit')}</option>
            {executionModeChoices.map((mode) => <option key={mode} value={mode}>{mode}</option>)}
          </select>
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.syncTimeout.title')} subtitle={t('aiNetworkConnector.sections.syncTimeout.subtitle')}>
          {renderDelegationInt('default_sync_timeout_seconds')}
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.forceWaitForever.title')} subtitle={t('aiNetworkConnector.sections.forceWaitForever.subtitle')}>
          <select
            value={optionalBoolToSelectValue(config.delegation.force_wait_forever)}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateDelegation({ force_wait_forever: selectValueToOptionalBool(e.target.value) })}
            className="settings-select"
          >
            <option value="inherit">{t('aiNetworkConnector.values.inherit')}</option>
            <option value="true">{t('aiNetworkConnector.values.forceTrue')}</option>
            <option value="false">{t('aiNetworkConnector.values.forceFalse')}</option>
          </select>
        </SettingsRow>

        <SettingsRow stacked title={t('aiNetworkConnector.sections.targetScope.title')} subtitle={t('aiNetworkConnector.sections.targetScope.subtitle')}>
          <textarea
            value={delegationPrefixText}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setDelegationPrefixText(e.target.value)}
            placeholder={t('aiNetworkConnector.sections.targetScope.placeholder')}
            className="settings-input mt-2 min-h-[74px] w-full font-mono text-xs"
          />
        </SettingsRow>
      </div>

      <div className="settings-group mb-4" data-testid="ai-network-limits">
        <div className="settings-group-label">
          <GitBranch size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.limits.title')}
        </div>
        <p className="px-4 pb-2 text-xs text-ide-muted">{t('aiNetworkConnector.sections.limits.subtitle')}</p>
        <SettingsRow title={schemaLabel('delegation.max_delegation_depth')} subtitle={schemaDescription('delegation.max_delegation_depth')}>
          {renderDelegationInt('max_delegation_depth')}
        </SettingsRow>
        <SettingsRow title={schemaLabel('delegation.max_concurrent_delegations')} subtitle={schemaDescription('delegation.max_concurrent_delegations')}>
          {renderDelegationInt('max_concurrent_delegations')}
        </SettingsRow>
      </div>

      <div className="settings-group mb-4" data-testid="ai-network-attachments">
        <div className="settings-group-label">
          <Paperclip size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.attachments.title')}
        </div>
        <p className="px-4 pb-2 text-xs text-ide-muted">{t('aiNetworkConnector.sections.attachments.subtitle')}</p>

        <SettingsRow
          stacked
          title={schemaLabel('delegation.allowed_attachment_modes')}
          subtitle={
            <>
              {schemaDescription('delegation.allowed_attachment_modes')}
              {allowedAttachmentModes.length === 0 ? (
                <span className="mt-1 block text-[var(--status-warning-text)]">{t('aiNetworkConnector.sections.emptyListDeniesAll')}</span>
              ) : null}
            </>
          }
        >
          <div className="flex flex-wrap gap-2 pt-2">
            {AI_NETWORK_ATTACHMENT_MODES.map((mode) => (
              <label key={mode} className="inline-flex items-center gap-2 rounded-lg border border-ide-border bg-ide-bg px-2.5 py-1.5 text-xs text-ide-text">
                <input
                  type="checkbox"
                  checked={allowedAttachmentModes.includes(mode)}
                  onChange={() => updateConfig((current) => ({
                    ...current,
                    delegation: {
                      ...current.delegation,
                      allowed_attachment_modes: toggleAINetworkListValue<AINetworkAttachmentMode>(
                        current.delegation.allowed_attachment_modes,
                        mode,
                        AI_NETWORK_ATTACHMENT_MODES,
                      ),
                    },
                  }))}
                />
                {tk(`aiNetworkConnector.attachmentModes.${mode}`)}
              </label>
            ))}
          </div>
        </SettingsRow>

        <SettingsRow title={schemaLabel('delegation.default_attachment_mode')} subtitle={schemaDescription('delegation.default_attachment_mode')}>
          <select
            value={config.delegation.default_attachment_mode}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateDelegation({ default_attachment_mode: e.target.value as AINetworkAttachmentMode })}
            className="settings-select"
            aria-label={schemaLabel('delegation.default_attachment_mode')}
          >
            {attachmentModeChoices.map((mode) => (
              <option key={mode} value={mode}>{tk(`aiNetworkConnector.attachmentModes.${mode}`)}</option>
            ))}
          </select>
        </SettingsRow>

        <SettingsRow title={schemaLabel('delegation.force_attachment_mode')} subtitle={schemaDescription('delegation.force_attachment_mode')}>
          <select
            value={config.delegation.force_attachment_mode || 'inherit'}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateDelegation({
              force_attachment_mode: e.target.value === 'inherit' ? null : e.target.value as AINetworkAttachmentMode,
            })}
            className="settings-select"
            aria-label={schemaLabel('delegation.force_attachment_mode')}
          >
            <option value="inherit">{t('aiNetworkConnector.values.inherit')}</option>
            {attachmentModeChoices.map((mode) => (
              <option key={mode} value={mode}>{tk(`aiNetworkConnector.attachmentModes.${mode}`)}</option>
            ))}
          </select>
        </SettingsRow>

        {([
          'max_attachment_count',
          'max_attachment_bytes_per_file',
          'max_total_attachment_bytes',
          'max_inline_attachment_bytes',
          'max_parsed_attachment_chars',
        ] as const).map((key) => (
          <SettingsRow key={key} title={schemaLabel(`delegation.${key}`)} subtitle={schemaDescription(`delegation.${key}`)}>
            {renderDelegationInt(key)}
          </SettingsRow>
        ))}
      </div>

      <div className="settings-group mb-4" data-testid="ai-network-wait-caps">
        <div className="settings-group-label">
          <Timer size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.activeWaitCap.title')}
        </div>
        <p className="px-4 pb-2 text-xs text-ide-muted">{t('aiNetworkConnector.sections.activeWaitCap.subtitle')}</p>
        <SettingsRow title={schemaLabel('delegation.active_tool_sync_wait_cap_seconds')} subtitle={schemaDescription('delegation.active_tool_sync_wait_cap_seconds')}>
          {renderDelegationInt('active_tool_sync_wait_cap_seconds')}
        </SettingsRow>
        <SettingsRow title={schemaLabel('fetch.active_tool_fetch_wait_cap_seconds')} subtitle={schemaDescription('fetch.active_tool_fetch_wait_cap_seconds')}>
          {renderIntField(
            'fetch.active_tool_fetch_wait_cap_seconds',
            config.fetch.active_tool_fetch_wait_cap_seconds,
            (next) => updateFetch({ active_tool_fetch_wait_cap_seconds: next }),
          )}
        </SettingsRow>
      </div>

      <div className="settings-group mb-4">
        <div className="settings-group-label">
          <Clock size={12} className="inline mr-1.5" />
          {t('aiNetworkConnector.sections.fetch')}
        </div>
        <SettingsRow
          icon={<BrainCircuit size={16} />}
          title={t('aiNetworkConnector.sections.waitIfProcessing.title')}
          subtitle={t('aiNetworkConnector.sections.waitIfProcessing.subtitle')}
        >
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={config.fetch.default_wait_if_processing}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateFetch({ default_wait_if_processing: e.target.checked })}
            />
            <span className="settings-toggle-knob" />
          </label>
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.forceMarkSeen.title')} subtitle={t('aiNetworkConnector.sections.forceMarkSeen.subtitle')}>
          <select
            value={optionalBoolToSelectValue(config.fetch.force_mark_seen)}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => updateFetch({ force_mark_seen: selectValueToOptionalBool(e.target.value) })}
            className="settings-select"
          >
            <option value="inherit">{t('aiNetworkConnector.values.inherit')}</option>
            <option value="true">{t('aiNetworkConnector.values.forceTrue')}</option>
            <option value="false">{t('aiNetworkConnector.values.forceFalse')}</option>
          </select>
        </SettingsRow>

        <SettingsRow title={t('aiNetworkConnector.sections.cancelPolicy.title')} subtitle={t('aiNetworkConnector.sections.cancelPolicy.subtitle')}>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={config.fetch.allow_request_cancel_if_processing}
              onChange={(e: ChangeEvent<HTMLInputElement>) => updateFetch({ allow_request_cancel_if_processing: e.target.checked })}
            />
            <span className="settings-toggle-knob" />
          </label>
        </SettingsRow>
      </div>

      {deprecatedStored.length > 0 ? (
        <div className="settings-group mb-4" data-testid="ai-network-deprecated">
          <div className="settings-group-label">
            <Archive size={12} className="inline mr-1.5" />
            {t('aiNetworkConnector.sections.deprecated.title')}
          </div>
          <p className="px-4 pb-2 text-xs text-ide-muted">{t('aiNetworkConnector.sections.deprecated.subtitle')}</p>
          {deprecatedStored.map(({ spec, value }) => {
            const marked = clearDeprecatedIds.includes(spec.id)
            return (
              <SettingsRow
                key={spec.id}
                title={spec.id}
                subtitle={
                  <span className={clsx(marked && 'line-through')}>
                    {t('aiNetworkConnector.sections.deprecated.storedValue', { value: displayStoredValue(value) })}
                  </span>
                }
              >
                <button
                  type="button"
                  className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-ide-border/60 px-2 py-1 text-[11px] text-ide-muted hover:text-ide-text"
                  onClick={() => setClearDeprecatedIds((current) => (
                    marked ? current.filter((id) => id !== spec.id) : [...current, spec.id]
                  ))}
                >
                  {marked ? t('aiNetworkConnector.sections.deprecated.keep') : t('aiNetworkConnector.sections.deprecated.clear')}
                </button>
              </SettingsRow>
            )
          })}
        </div>
      ) : null}

      <div className="settings-save-bar settings-save-bar--embedded">
        {invalidNumberFields.length > 0 ? (
          <span className="settings-save-hint text-[var(--status-danger-text)]" data-testid="ai-network-invalid-fields">
            {t('aiNetworkConnector.messages.fixInvalidFields')}
          </span>
        ) : (
          <span className="settings-save-hint">{t('aiNetworkConnector.saveBar.hint')}</span>
        )}
        <button
          onClick={handleSave}
          disabled={saving || invalidNumberFields.length > 0}
          className="settings-save-btn"
          data-testid="ai-network-save"
        >
          {saving ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              {t('aiNetworkConnector.saveBar.saving')}
            </>
          ) : (
            <>
              <Save size={14} />
              {t('aiNetworkConnector.saveBar.save')}
            </>
          )}
        </button>
      </div>
      <ConfirmModal {...confirmModalProps} />
    </div>
  )
}

export default AINetworkConnectorPanel
