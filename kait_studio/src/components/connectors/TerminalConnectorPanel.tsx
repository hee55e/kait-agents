import { useCallback, useEffect, useMemo, useState, type ChangeEvent, type KeyboardEvent } from 'react'
import {
  AlertCircle,
  Check,
  Clock,
  FolderOpen,
  Loader2,
  Plus,
  Power,
  RefreshCw,
  Save,
  Shield,
  Terminal,
  Trash2,
} from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../locales'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import {
  findConnectorEnvVariable,
  listConnectorEnvVariables,
  upsertConnectorEnvVariables,
} from './shared/userEnvStore'
import { getConnectorApiErrorMessage } from './shared/apiError'
import {
  buildTerminalSettingsConfig,
  parseTerminalSettingsConfig,
  resolveTerminalSettingsSchema,
  serializeTerminalSettingsConfig,
  TERMINAL_SETTINGS_ENV_KEY,
  type TerminalSettingsOption,
} from './shared/terminalSettingsSchema'
import {
  DEFAULT_SHELL_DANGEROUS_ACTIONS,
  DEFAULT_TERMINAL_DANGEROUS_ACTIONS,
  SHELL_DANGEROUS_ACTIONS,
  TERMINAL_DANGEROUS_ACTIONS,
  resolveShellDangerousActions,
  resolveTerminalDangerousActions,
  type ConnectorPolicyValue as PolicyValue,
  type ShellDangerousActionsState,
  type TerminalDangerousActionsState,
} from './shared/terminalDangerousActions'
import {
  parseShellCommandRules,
  serializeShellCommandRules,
  type ShellCommandRule,
} from './shared/shellCommandRules'
import { ShellCommandRulesEditor } from './ShellCommandRulesEditor'

type AnsiModeValue = 'interpreted' | 'plain_text' | 'raw' | 'semantic'
type ShellProfileValue = 'auto' | 'win_utf8' | 'win_cmd' | 'win_powershell' | 'posix'
type ShellSemanticValidationMode = 'enforce' | 'warn' | 'off'

interface PolicyOption {
  value: PolicyValue
  labelKey: TranslationKey
}

interface AnsiMode {
  value: AnsiModeValue
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

interface ShellProfileOption {
  value: ShellProfileValue
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

interface EncodingOption {
  value: string
  labelKey: TranslationKey
}

interface TtlOption {
  value: number
  labelKey: TranslationKey
}

interface ConnectorLike {
  id?: string
  metadata?: Record<string, unknown> | null
}

interface TerminalConnectorPanelProps {
  embedded?: boolean
  connector?: ConnectorLike | null
}

const SHELL_ENV_KEY = 'SHELL_CONFIG'
const VALID_ANSI_MODES = new Set<AnsiModeValue>(['interpreted', 'plain_text', 'raw', 'semantic'])
const VALID_SHELL_PROFILES = new Set<ShellProfileValue>(['auto', 'win_utf8', 'win_cmd', 'win_powershell', 'posix'])
const VALID_SHELL_SEMANTIC_VALIDATION_MODES = new Set<ShellSemanticValidationMode>(['enforce', 'warn', 'off'])

const POLICY_OPTIONS: PolicyOption[] = [
  { value: 'allow', labelKey: 'terminalConnector.policy.allow' },
  { value: 'ask', labelKey: 'terminalConnector.policy.ask' },
  { value: 'deny', labelKey: 'terminalConnector.policy.deny' },
]

const SHELL_SEMANTIC_VALIDATION_MODES: Array<{ value: ShellSemanticValidationMode; labelKey: TranslationKey; descriptionKey: TranslationKey }> = [
  {
    value: 'enforce',
    labelKey: 'terminalConnector.semanticValidationModes.enforce.label',
    descriptionKey: 'terminalConnector.semanticValidationModes.enforce.description',
  },
  {
    value: 'warn',
    labelKey: 'terminalConnector.semanticValidationModes.warn.label',
    descriptionKey: 'terminalConnector.semanticValidationModes.warn.description',
  },
  {
    value: 'off',
    labelKey: 'terminalConnector.semanticValidationModes.off.label',
    descriptionKey: 'terminalConnector.semanticValidationModes.off.description',
  },
]

const ANSI_MODES: AnsiMode[] = [

  {
    value: 'interpreted',
    labelKey: 'terminalConnector.ansiModes.interpreted.label',
    descriptionKey: 'terminalConnector.ansiModes.interpreted.description',
  },
  {
    value: 'plain_text',
    labelKey: 'terminalConnector.ansiModes.plain_text.label',
    descriptionKey: 'terminalConnector.ansiModes.plain_text.description',
  },
  {
    value: 'raw',
    labelKey: 'terminalConnector.ansiModes.raw.label',
    descriptionKey: 'terminalConnector.ansiModes.raw.description',
  },
  {
    value: 'semantic',
    labelKey: 'terminalConnector.ansiModes.semantic.label',
    descriptionKey: 'terminalConnector.ansiModes.semantic.description',
  },
]

const SHELL_PROFILES: ShellProfileOption[] = [
  {
    value: 'auto',
    labelKey: 'terminalConnector.shellProfiles.auto.label',
    descriptionKey: 'terminalConnector.shellProfiles.auto.description',
  },
  {
    value: 'win_utf8',
    labelKey: 'terminalConnector.shellProfiles.win_utf8.label',
    descriptionKey: 'terminalConnector.shellProfiles.win_utf8.description',
  },
  {
    value: 'win_cmd',
    labelKey: 'terminalConnector.shellProfiles.win_cmd.label',
    descriptionKey: 'terminalConnector.shellProfiles.win_cmd.description',
  },
  {
    value: 'win_powershell',
    labelKey: 'terminalConnector.shellProfiles.win_powershell.label',
    descriptionKey: 'terminalConnector.shellProfiles.win_powershell.description',
  },
  {
    value: 'posix',
    labelKey: 'terminalConnector.shellProfiles.posix.label',
    descriptionKey: 'terminalConnector.shellProfiles.posix.description',
  },
]

const SHELL_ENCODINGS: EncodingOption[] = [
  { value: 'auto', labelKey: 'terminalConnector.encodings.auto' },
  { value: 'utf-8', labelKey: 'terminalConnector.encodings.utf-8' },
  { value: 'cp949', labelKey: 'terminalConnector.encodings.cp949' },
]

const TTL_OPTIONS: TtlOption[] = [
  { value: 300, labelKey: 'terminalConnector.ttlOptions.300' },
  { value: 900, labelKey: 'terminalConnector.ttlOptions.900' },
  { value: 1800, labelKey: 'terminalConnector.ttlOptions.1800' },
  { value: 3600, labelKey: 'terminalConnector.ttlOptions.3600' },
  { value: 7200, labelKey: 'terminalConnector.ttlOptions.7200' },
  { value: 14400, labelKey: 'terminalConnector.ttlOptions.14400' },
]

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function parseJsonRecord(value: unknown): Record<string, unknown> {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed) return {}
    try {
      const parsed = JSON.parse(trimmed)
      return isRecord(parsed) ? { ...parsed } : {}
    } catch {
      return {}
    }
  }
  return isRecord(value) ? { ...value } : {}
}

function normalizeStringArray(value: unknown): string[] {
  const rawItems = Array.isArray(value) ? value : typeof value === 'string' ? [value] : []
  const seen = new Set<string>()
  const result: string[] = []

  for (const item of rawItems) {
    if (typeof item !== 'string') continue
    const trimmed = item.trim()
    if (!trimmed) continue
    const lowered = trimmed.toLowerCase()
    if (seen.has(lowered)) continue
    seen.add(lowered)
    result.push(trimmed)
  }

  return result
}

function normalizeInteger(value: unknown, fallback: number, minimum: number, maximum: number): number {
  const parsed = typeof value === 'number' ? value : Number.parseInt(String(value ?? ''), 10)
  if (!Number.isFinite(parsed)) return fallback
  return Math.max(minimum, Math.min(maximum, parsed))
}

function normalizeAnsiMode(value: unknown): AnsiModeValue {
  const normalized = typeof value === 'string' ? value.trim() : ''
  if (VALID_ANSI_MODES.has(normalized as AnsiModeValue)) {
    return normalized as AnsiModeValue
  }
  return 'interpreted'
}

function normalizeShellProfile(value: unknown): ShellProfileValue {
  const normalized = typeof value === 'string' ? value.trim() : ''
  if (VALID_SHELL_PROFILES.has(normalized as ShellProfileValue)) {
    return normalized as ShellProfileValue
  }
  return 'auto'
}

function normalizeShellSemanticValidationMode(value: unknown): ShellSemanticValidationMode {
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : ''
  if (VALID_SHELL_SEMANTIC_VALIDATION_MODES.has(normalized as ShellSemanticValidationMode)) {
    return normalized as ShellSemanticValidationMode
  }
  return 'enforce'
}

function coerceBoolean(value: unknown, fallback: boolean): boolean {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (normalized === 'true' || normalized === '1' || normalized === 'yes' || normalized === 'on') return true
    if (normalized === 'false' || normalized === '0' || normalized === 'no' || normalized === 'off') return false
  }
  return fallback
}

function mergeOptionsWithCurrentValues(options: TerminalSettingsOption[], values: string[]): TerminalSettingsOption[] {
  const merged: TerminalSettingsOption[] = []
  const seen = new Set<string>()

  for (const option of options) {
    if (seen.has(option.value)) continue
    seen.add(option.value)
    merged.push(option)
  }

  for (const value of values) {
    const normalized = value.trim()
    if (!normalized || seen.has(normalized)) continue
    seen.add(normalized)
    merged.push({ value: normalized, label: normalized })
  }

  return merged
}

function TerminalConnectorPanel({ embedded = false, connector = null }: TerminalConnectorPanelProps) {
  const { t } = useTranslation()
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const { error, success, clearError, clearAll, showError, showSuccess } = useConnectorFeedback()

  const [baseTerminalConfig, setBaseTerminalConfig] = useState<Record<string, unknown>>({})
  const [baseShellConfig, setBaseShellConfig] = useState<Record<string, unknown>>({})

  const [terminalEnabled, setTerminalEnabled] = useState(true)
  const [maxTerminals, setMaxTerminals] = useState(5)
  const [allowedShells, setAllowedShells] = useState<string[]>([])
  const [allowedDirs, setAllowedDirs] = useState<string[]>([])
  const [terminalTtl, setTerminalTtl] = useState(3600)
  const [ansiMode, setAnsiMode] = useState<AnsiModeValue>('interpreted')
  const [terminalDangerousActions, setTerminalDangerousActions] = useState<TerminalDangerousActionsState>(
    DEFAULT_TERMINAL_DANGEROUS_ACTIONS
  )
  const [defaultShellMode, setDefaultShellMode] = useState('auto')
  const [defaultShell, setDefaultShell] = useState('')
  const [allowedShellModes, setAllowedShellModes] = useState<string[]>([])
  const [sandboxRoot, setSandboxRoot] = useState('')

  const [shellEnabled, setShellEnabled] = useState(true)
  const [shellAllowedDirs, setShellAllowedDirs] = useState<string[]>([])
  const [shellProfile, setShellProfile] = useState<ShellProfileValue>('auto')
  const [shellEncoding, setShellEncoding] = useState('auto')
  const [shellSemanticValidationMode, setShellSemanticValidationMode] = useState<ShellSemanticValidationMode>('enforce')
  const [shellDangerousActions, setShellDangerousActions] = useState<ShellDangerousActionsState>(
    DEFAULT_SHELL_DANGEROUS_ACTIONS
  )
  const [shellCommandRules, setShellCommandRules] = useState<ShellCommandRule[]>([])

  const [newShell, setNewShell] = useState('')
  const [newDir, setNewDir] = useState('')
  const [newShellDir, setNewShellDir] = useState('')

  const schema = useMemo(() => resolveTerminalSettingsSchema(connector?.metadata), [connector?.metadata])
  const defaultShellField = schema.fields.find((field) => field.key === 'default_shell_mode')
  const allowedShellModesField = schema.fields.find((field) => field.key === 'allowed_shell_modes')
  const sandboxRootField = schema.fields.find((field) => field.key === 'sandbox_root')

  const resolveSchemaText = useCallback(
    (labelKey?: string, fallback?: string) => (labelKey ? t(labelKey as Parameters<typeof t>[0]) : fallback || ''),
    [t]
  )

  const defaultShellOptions = useMemo(
    () => mergeOptionsWithCurrentValues(defaultShellField?.options || [], [defaultShellMode]),
    [defaultShellField?.options, defaultShellMode]
  )
  const allowedShellModeOptions = useMemo(
    () => mergeOptionsWithCurrentValues(allowedShellModesField?.options || [], [defaultShellMode, ...allowedShellModes]),
    [allowedShellModesField?.options, allowedShellModes, defaultShellMode]
  )

  const loadConfig = useCallback(async () => {
    try {
      setLoading(true)
      clearError()

      const variables = await listConnectorEnvVariables()

      const terminalVar = findConnectorEnvVariable(variables, schema.envKey || TERMINAL_SETTINGS_ENV_KEY)
      const terminalValue = terminalVar?.value || terminalVar?.value_masked || ''
      const parsedTerminal = parseTerminalSettingsConfig(terminalValue, schema)
      const terminalRaw = parsedTerminal.rawConfig

      setBaseTerminalConfig(terminalRaw)
      setDefaultShellMode(parsedTerminal.editorState.defaultShellMode)
      setDefaultShell(typeof terminalRaw.default_shell === 'string' ? terminalRaw.default_shell.trim() : '')
      setAllowedShellModes(parsedTerminal.editorState.allowedShellModes)
      setSandboxRoot(parsedTerminal.editorState.sandboxRoot)
      setTerminalEnabled(coerceBoolean(terminalRaw.enabled, true))
      setMaxTerminals(normalizeInteger(terminalRaw.max_terminals, 5, 1, 10))
      setAllowedShells(normalizeStringArray(terminalRaw.allowed_shells))
      setAllowedDirs(
        normalizeStringArray(terminalRaw.allowed_working_directories).filter(
          (entry) => entry.toLowerCase() !== parsedTerminal.editorState.sandboxRoot.trim().toLowerCase()
        )
      )
      setTerminalTtl(normalizeInteger(terminalRaw.terminal_ttl_seconds, 3600, 60, 86400))
      setAnsiMode(normalizeAnsiMode(terminalRaw.ansi_mode))
      setTerminalDangerousActions(resolveTerminalDangerousActions(terminalRaw.dangerous_actions))

      const shellVar = findConnectorEnvVariable(variables, SHELL_ENV_KEY)
      const shellValue = shellVar?.value || shellVar?.value_masked || ''
      const shellRaw = parseJsonRecord(shellValue)

      setBaseShellConfig(shellRaw)
      setShellEnabled(coerceBoolean(shellRaw.enabled, true))
      setShellAllowedDirs(normalizeStringArray(shellRaw.allowed_working_directories))
      setShellProfile(normalizeShellProfile(shellRaw.default_profile))
      setShellEncoding(typeof shellRaw.default_encoding === 'string' && shellRaw.default_encoding.trim()
        ? shellRaw.default_encoding.trim()
        : 'auto')
      const shellSemanticValidation = isRecord(shellRaw.semantic_validation) ? shellRaw.semantic_validation : {}
      setShellSemanticValidationMode(
        normalizeShellSemanticValidationMode(shellRaw.semantic_validation_mode ?? shellSemanticValidation.mode)
      )
      setShellDangerousActions(resolveShellDangerousActions(shellRaw.dangerous_actions))
      setShellCommandRules(parseShellCommandRules(shellRaw.command_rules))
    } catch (err) {
      console.error('Failed to load terminal config:', err)
      showError(t('terminalConnector.messages.loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [clearError, schema, showError, t])

  useEffect(() => {
    void loadConfig()
  }, [loadConfig])

  const handleSave = async () => {
    if (allowedShellModes.length > 0 && !allowedShellModes.includes(defaultShellMode)) {
      showError(t('terminalConnector.messages.defaultModeNotAllowed'))
      return
    }

    try {
      setSaving(true)
      clearAll()

      const terminalConfig = buildTerminalSettingsConfig(baseTerminalConfig, {
        defaultShellMode,
        allowedShellModes,
        sandboxRoot,
      })
      terminalConfig.enabled = terminalEnabled
      terminalConfig.max_terminals = maxTerminals
      terminalConfig.default_shell = defaultShell.trim()
      terminalConfig.allowed_shells = normalizeStringArray(allowedShells)
      terminalConfig.allowed_working_directories = normalizeStringArray(allowedDirs).filter(
        (entry) => entry.toLowerCase() !== sandboxRoot.trim().toLowerCase()
      )
      terminalConfig.terminal_ttl_seconds = terminalTtl
      terminalConfig.ansi_mode = ansiMode
      terminalConfig.dangerous_actions = { ...terminalDangerousActions }

      const shellConfig = {
        ...baseShellConfig,
        enabled: shellEnabled,
        allowed_working_directories: normalizeStringArray(shellAllowedDirs),
        dangerous_actions: { ...shellDangerousActions },
        default_profile: shellProfile,
        default_encoding: shellEncoding.trim() || 'auto',
        semantic_validation_mode: shellSemanticValidationMode,
        command_rules: serializeShellCommandRules(shellCommandRules),
      }

      await upsertConnectorEnvVariables([
        {
          key: schema.envKey || TERMINAL_SETTINGS_ENV_KEY,
          value: serializeTerminalSettingsConfig(terminalConfig),
        },
        {
          key: SHELL_ENV_KEY,
          value: JSON.stringify(shellConfig),
        },
      ])

      setBaseTerminalConfig(terminalConfig)
      setBaseShellConfig(shellConfig)
      showSuccess(t('terminalConnector.messages.saved'), 3000)
    } catch (err) {
      console.error('Failed to save terminal config:', err)
      showError(getConnectorApiErrorMessage(err, t('terminalConnector.messages.saveFailed')))
    } finally {
      setSaving(false)
    }
  }

  const handleAddTerminalShell = () => {
    const trimmed = newShell.trim()
    if (!trimmed) return
    if (allowedShells.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
      showError(t('terminalConnector.messages.shellExists'), 2000)
      return
    }
    setAllowedShells((previous) => [...previous, trimmed])
    setNewShell('')
  }

  const handleAddTerminalDir = () => {
    const trimmed = newDir.trim()
    if (!trimmed) return
    if (allowedDirs.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
      showError(t('terminalConnector.messages.dirExists'), 2000)
      return
    }
    setAllowedDirs((previous) => [...previous, trimmed])
    setNewDir('')
  }

  const handleAddShellDir = () => {
    const trimmed = newShellDir.trim()
    if (!trimmed) return
    if (shellAllowedDirs.some((item) => item.toLowerCase() === trimmed.toLowerCase())) {
      showError(t('terminalConnector.messages.dirExists'), 2000)
      return
    }
    setShellAllowedDirs((previous) => [...previous, trimmed])
    setNewShellDir('')
  }

  const handleRemoveTerminalShell = (index: number) => {
    setAllowedShells((previous) => previous.filter((_, currentIndex) => currentIndex !== index))
  }

  const handleRemoveTerminalDir = (index: number) => {
    setAllowedDirs((previous) => previous.filter((_, currentIndex) => currentIndex !== index))
  }

  const handleRemoveShellDir = (index: number) => {
    setShellAllowedDirs((previous) => previous.filter((_, currentIndex) => currentIndex !== index))
  }

  const handleTerminalActionPolicyChange = (action: keyof TerminalDangerousActionsState, value: PolicyValue) => {
    setTerminalDangerousActions((previous) => ({ ...previous, [action]: value }))
  }

  const handleShellActionPolicyChange = (action: keyof ShellDangerousActionsState, value: PolicyValue) => {
    setShellDangerousActions((previous) => ({ ...previous, [action]: value }))
  }

  const toggleAllowedShellMode = (value: string) => {
    setAllowedShellModes((previous) =>
      previous.includes(value)
        ? previous.filter((item) => item !== value)
        : [...previous, value]
    )
  }

  if (loading) {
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
          <div className="settings-section-icon settings-section-icon--green">
            <Terminal size={18} />
          </div>
          <div className="flex-1">
            <div className="settings-section-title">{t('terminalConnector.title')}</div>
            <div className="settings-section-subtitle">{t('terminalConnector.subtitle')}</div>
          </div>
          <button onClick={loadConfig} className="btn-icon" title={t('common.refresh')}>
            <RefreshCw size={14} />
          </button>
        </div>
      )}

      <ConnectorStatusToast error={error} success={success} />

      <div className="settings-group-label">{t('terminalConnector.sections.terminal')}</div>

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Power size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.terminalAccess.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.terminalAccess.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={terminalEnabled}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setTerminalEnabled(e.target.checked)}
            />
            <span className="settings-toggle-knob" />
          </label>
        </div>

        <div className={clsx('settings-row', !terminalEnabled && 'settings-row--disabled')}>
          <div className="settings-row-icon settings-row-icon--subtle">
            <Terminal size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.maxTerminals.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.maxTerminals.subtitle')}</div>
          </div>
          <select
            value={maxTerminals}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setMaxTerminals(Number.parseInt(e.target.value, 10))}
            disabled={!terminalEnabled}
            className="settings-select"
          >
            {[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map((count) => (
              <option key={count} value={count}>
                {count}
              </option>
            ))}
          </select>
        </div>

        <div className={clsx('settings-row', !terminalEnabled && 'settings-row--disabled')}>
          <div className="settings-row-icon settings-row-icon--subtle">
            <Clock size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.ttl.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.ttl.subtitle')}</div>
          </div>
          <select
            value={terminalTtl}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setTerminalTtl(Number.parseInt(e.target.value, 10))}
            disabled={!terminalEnabled}
            className="settings-select"
          >
            {TTL_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {t(option.labelKey)}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Terminal size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">
              {resolveSchemaText(defaultShellField?.labelKey, defaultShellField?.label)}
            </div>
            <div className="settings-row-subtitle">
              {resolveSchemaText(defaultShellField?.descriptionKey, defaultShellField?.description)}
            </div>
          </div>
          <select
            value={defaultShellMode}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setDefaultShellMode(e.target.value)}
            disabled={!terminalEnabled}
            className="settings-select"
          >
            {defaultShellOptions.map((option) => (
              <option key={option.value} value={option.value}>
                {resolveSchemaText(option.labelKey, option.label || option.value)}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Terminal size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.defaultShell.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.defaultShell.subtitle')}</div>
          </div>
        </div>
        <div className="px-4 pb-4">
          <input
            type="text"
            value={defaultShell}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setDefaultShell(e.target.value)}
            placeholder={t('terminalConnector.placeholders.shell')}
            disabled={!terminalEnabled}
            className="settings-input w-full font-mono"
          />
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          {resolveSchemaText(allowedShellModesField?.labelKey, allowedShellModesField?.label)}
        </div>
        <p className="px-4 pb-1 text-xs text-ide-muted">
          {resolveSchemaText(allowedShellModesField?.descriptionKey, allowedShellModesField?.description)}
        </p>
        <div className="settings-mode-grid">
          {allowedShellModeOptions.map((option) => {
            const selected = allowedShellModes.includes(option.value)
            return (
              <button
                key={option.value}
                onClick={() => toggleAllowedShellMode(option.value)}
                disabled={!terminalEnabled}
                className={clsx('settings-mode-btn', selected && 'settings-mode-btn--active')}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="settings-mode-title">
                    {resolveSchemaText(option.labelKey, option.label || option.value)}
                  </div>
                  {selected ? <Check size={12} /> : null}
                </div>
                <div className="settings-mode-desc">
                  {resolveSchemaText(option.descriptionKey, option.description)}
                </div>
              </button>
            )
          })}
        </div>
        {allowedShellModes.length === 0 ? (
          <div className="settings-empty settings-empty--muted">
            <div className="settings-empty-text">{t('terminalConnector.schema.allowedShellModes.empty')}</div>
          </div>
        ) : null}
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <FolderOpen size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">
              {resolveSchemaText(sandboxRootField?.labelKey, sandboxRootField?.label)}
            </div>
            <div className="settings-row-subtitle">
              {resolveSchemaText(sandboxRootField?.descriptionKey, sandboxRootField?.description)}
            </div>
          </div>
        </div>
        <div className="px-4 pb-4">
          <input
            type="text"
            value={sandboxRoot}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setSandboxRoot(e.target.value)}
            placeholder={resolveSchemaText(sandboxRootField?.placeholderKey, sandboxRootField?.placeholder)}
            disabled={!terminalEnabled}
            className="settings-input w-full font-mono"
          />
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">{t('terminalConnector.sections.ansiMode')}</div>
        <div className="settings-mode-grid">
          {ANSI_MODES.map((mode) => (
            <button
              key={mode.value}
              onClick={() => setAnsiMode(mode.value)}
              disabled={!terminalEnabled}
              className={clsx('settings-mode-btn', ansiMode === mode.value && 'settings-mode-btn--active')}
            >
              <div className="settings-mode-title">{t(mode.labelKey)}</div>
              <div className="settings-mode-desc">{t(mode.descriptionKey)}</div>
            </button>
          ))}
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          <FolderOpen size={12} className="inline mr-1.5" />
          {t('terminalConnector.sections.allowedDirs')}
        </div>

        {allowedDirs.length === 0 ? (
          <div className="settings-empty">{t('terminalConnector.empty.noRestriction')}</div>
        ) : (
          allowedDirs.map((dir, index) => (
            <div key={`${dir}-${index}`} className="settings-path-item">
              <FolderOpen size={14} className="settings-path-icon" />
              <span className="settings-path-text">{dir}</span>
              <button onClick={() => handleRemoveTerminalDir(index)} className="settings-path-remove">
                <Trash2 size={14} />
              </button>
            </div>
          ))
        )}

        <div className="settings-add-row">
          <input
            type="text"
            value={newDir}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setNewDir(e.target.value)}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => e.key === 'Enter' && handleAddTerminalDir()}
            placeholder={t('terminalConnector.placeholders.path')}
            disabled={!terminalEnabled}
            className="settings-input flex-1 font-mono"
          />
          <button
            onClick={handleAddTerminalDir}
            disabled={!terminalEnabled || !newDir.trim()}
            className="settings-add-btn"
          >
            <Plus size={16} />
          </button>
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          <Terminal size={12} className="inline mr-1.5" />
          {t('terminalConnector.sections.allowedShells')}
        </div>

        {allowedShells.length === 0 ? (
          <div className="settings-chips">
            <span className="text-xs text-ide-muted">{t('terminalConnector.empty.noShellRestriction')}</span>
          </div>
        ) : (
          <div className="settings-chips">
            {allowedShells.map((shell, index) => (
              <span key={`${shell}-${index}`} className="settings-chip">
                {shell}
                <button onClick={() => handleRemoveTerminalShell(index)} className="settings-chip-remove">
                  <Trash2 size={10} />
                </button>
              </span>
            ))}
          </div>
        )}

        <div className="settings-add-row">
          <input
            type="text"
            value={newShell}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setNewShell(e.target.value)}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => e.key === 'Enter' && handleAddTerminalShell()}
            placeholder={t('terminalConnector.placeholders.shell')}
            disabled={!terminalEnabled}
            className="settings-input flex-1 font-mono"
          />
          <button
            onClick={handleAddTerminalShell}
            disabled={!terminalEnabled || !newShell.trim()}
            className="settings-add-btn"
          >
            <Plus size={16} />
          </button>
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !terminalEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          <Shield size={12} className="inline mr-1.5" />
          {t('terminalConnector.sections.dangerousPolicy')}
        </div>

        {TERMINAL_DANGEROUS_ACTIONS.map((action) => (
          <div key={action.key} className="settings-row">
            <div className="settings-row-content">
              <div className="settings-row-title">{t(action.labelKey)}</div>
              <div className="settings-row-subtitle">{t(action.descriptionKey)}</div>
            </div>
            <select
              value={terminalDangerousActions[action.key as keyof TerminalDangerousActionsState]}
              onChange={(e: ChangeEvent<HTMLSelectElement>) =>
                handleTerminalActionPolicyChange(
                  action.key as keyof TerminalDangerousActionsState,
                  e.target.value as PolicyValue
                )
              }
              disabled={!terminalEnabled}
              className="settings-select"
            >
              {POLICY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {t(option.labelKey)}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>

      <div className="settings-group-label mt-4">{t('terminalConnector.sections.shell')}</div>

      <div className="settings-group mb-4">
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Power size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.shellAccess.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.shellAccess.subtitle')}</div>
          </div>
          <label className="settings-toggle">
            <input
              type="checkbox"
              checked={shellEnabled}
              onChange={(e: ChangeEvent<HTMLInputElement>) => setShellEnabled(e.target.checked)}
            />
            <span className="settings-toggle-knob" />
          </label>
        </div>

        <div className={clsx('settings-row', !shellEnabled && 'settings-row--disabled')}>
          <div className="settings-row-icon settings-row-icon--subtle">
            <Terminal size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.defaultProfile.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.defaultProfile.subtitle')}</div>
          </div>
          <select
            value={shellProfile}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setShellProfile(e.target.value as ShellProfileValue)}
            disabled={!shellEnabled}
            className="settings-select"
          >
            {SHELL_PROFILES.map((option) => (
              <option key={option.value} value={option.value}>
                {t(option.labelKey)}
              </option>
            ))}
          </select>
        </div>

        <div className={clsx('settings-row', !shellEnabled && 'settings-row--disabled')}>
          <div className="settings-row-icon settings-row-icon--subtle">
            <AlertCircle size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.defaultEncoding.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.defaultEncoding.subtitle')}</div>
          </div>
          <select
            value={shellEncoding}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setShellEncoding(e.target.value)}
            disabled={!shellEnabled}
            className="settings-select"
          >
            {SHELL_ENCODINGS.map((option) => (
              <option key={option.value} value={option.value}>
                {t(option.labelKey)}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !shellEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-row">
          <div className="settings-row-icon settings-row-icon--subtle">
            <Shield size={16} />
          </div>
          <div className="settings-row-content">
            <div className="settings-row-title">{t('terminalConnector.sections.semanticValidation.title')}</div>
            <div className="settings-row-subtitle">{t('terminalConnector.sections.semanticValidation.subtitle')}</div>
          </div>
        </div>
        <div className="settings-mode-grid">
          {SHELL_SEMANTIC_VALIDATION_MODES.map((mode) => (
            <button
              key={mode.value}
              onClick={() => setShellSemanticValidationMode(mode.value)}
              disabled={!shellEnabled}
              className={clsx('settings-mode-btn', shellSemanticValidationMode === mode.value && 'settings-mode-btn--active')}
            >
              <div className="settings-mode-title">{t(mode.labelKey)}</div>
              <div className="settings-mode-desc">{t(mode.descriptionKey)}</div>
            </button>
          ))}
        </div>
      </div>

      <div className={clsx('settings-group mb-4', !shellEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          <FolderOpen size={12} className="inline mr-1.5" />
          {t('terminalConnector.sections.allowedShellDirs')}
        </div>

        {shellAllowedDirs.length === 0 ? (
          <div className="settings-empty">{t('terminalConnector.empty.noRestriction')}</div>
        ) : (
          shellAllowedDirs.map((dir, index) => (
            <div key={`${dir}-${index}`} className="settings-path-item">
              <FolderOpen size={14} className="settings-path-icon" />
              <span className="settings-path-text">{dir}</span>
              <button onClick={() => handleRemoveShellDir(index)} className="settings-path-remove">
                <Trash2 size={14} />
              </button>
            </div>
          ))
        )}

        <div className="settings-add-row">
          <input
            type="text"
            value={newShellDir}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setNewShellDir(e.target.value)}
            onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => e.key === 'Enter' && handleAddShellDir()}
            placeholder={t('terminalConnector.placeholders.path')}
            disabled={!shellEnabled}
            className="settings-input flex-1 font-mono"
          />
          <button
            onClick={handleAddShellDir}
            disabled={!shellEnabled || !newShellDir.trim()}
            className="settings-add-btn"
          >
            <Plus size={16} />
          </button>
        </div>
      </div>

      <ShellCommandRulesEditor rules={shellCommandRules} onChange={setShellCommandRules} disabled={!shellEnabled} />

      <div className={clsx('settings-group', !shellEnabled && 'opacity-50 pointer-events-none')}>
        <div className="settings-group-label">
          <Shield size={12} className="inline mr-1.5" />
          {t('terminalConnector.sections.dangerousPolicy')}
        </div>

        {SHELL_DANGEROUS_ACTIONS.map((action) => (
          <div key={action.key} className="settings-row">
            <div className="settings-row-content">
              <div className="settings-row-title">{t(action.labelKey)}</div>
              <div className="settings-row-subtitle">{t(action.descriptionKey)}</div>
            </div>
            <select
              value={shellDangerousActions[action.key as keyof ShellDangerousActionsState]}
              onChange={(e: ChangeEvent<HTMLSelectElement>) =>
                handleShellActionPolicyChange(action.key as keyof ShellDangerousActionsState, e.target.value as PolicyValue)
              }
              disabled={!shellEnabled}
              className="settings-select"
            >
              {POLICY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {t(option.labelKey)}
                </option>
              ))}
            </select>
          </div>
        ))}
      </div>

      <div className="settings-save-bar settings-save-bar--embedded">
        <span className="settings-save-hint">{t('terminalConnector.saveBar.hint')}</span>
        <button onClick={handleSave} disabled={saving} className="settings-save-btn">
          {saving ? (
            <>
              <Loader2 size={14} className="animate-spin" />
              {t('terminalConnector.saveBar.saving')}
            </>
          ) : (
            <>
              <Save size={14} />
              {t('terminalConnector.saveBar.save')}
            </>
          )}
        </button>
      </div>
    </div>
  )
}

export default TerminalConnectorPanel
