export const TERMINAL_SETTINGS_ENV_KEY = 'TERMINAL_CONFIG'

export type TerminalSettingsFieldKey = 'default_shell_mode' | 'allowed_shell_modes' | 'sandbox_root'

export interface TerminalSettingsOption {
  value: string
  label?: string
  labelKey?: string
  description?: string
  descriptionKey?: string
}

export interface TerminalSettingsField {
  key: TerminalSettingsFieldKey
  type: 'select' | 'multiselect' | 'directory'
  label?: string
  labelKey?: string
  description?: string
  descriptionKey?: string
  placeholder?: string
  placeholderKey?: string
  defaultValue?: string | string[]
  options: TerminalSettingsOption[]
}

export interface TerminalSettingsSchema {
  envKey: string
  fields: TerminalSettingsField[]
}

export interface TerminalSettingsEditorState {
  defaultShellMode: string
  allowedShellModes: string[]
  sandboxRoot: string
}

interface RawTerminalSettingsSchema {
  env_key?: unknown
  option_sets?: unknown
  fields?: unknown
}

interface RawTerminalSettingsField {
  key?: unknown
  type?: unknown
  label?: unknown
  label_key?: unknown
  description?: unknown
  description_key?: unknown
  placeholder?: unknown
  placeholder_key?: unknown
  default?: unknown
  options?: unknown
  options_ref?: unknown
}

const TERMINAL_FIELD_KEYS: TerminalSettingsFieldKey[] = [
  'default_shell_mode',
  'allowed_shell_modes',
  'sandbox_root',
]

const DEFAULT_SHELL_MODE_OPTIONS: TerminalSettingsOption[] = [
  {
    value: 'auto',
    labelKey: 'terminalConnector.schema.shellModes.auto.label',
    descriptionKey: 'terminalConnector.schema.shellModes.auto.description',
  },
  {
    value: 'powershell',
    labelKey: 'terminalConnector.schema.shellModes.powershell.label',
    descriptionKey: 'terminalConnector.schema.shellModes.powershell.description',
  },
  {
    value: 'command_prompt',
    labelKey: 'terminalConnector.schema.shellModes.command_prompt.label',
    descriptionKey: 'terminalConnector.schema.shellModes.command_prompt.description',
  },
  {
    value: 'git_bash',
    labelKey: 'terminalConnector.schema.shellModes.git_bash.label',
    descriptionKey: 'terminalConnector.schema.shellModes.git_bash.description',
  },
  {
    value: 'wsl',
    labelKey: 'terminalConnector.schema.shellModes.wsl.label',
    descriptionKey: 'terminalConnector.schema.shellModes.wsl.description',
  },
  {
    value: 'posix',
    labelKey: 'terminalConnector.schema.shellModes.posix.label',
    descriptionKey: 'terminalConnector.schema.shellModes.posix.description',
  },
]

const DEFAULT_OPTION_SETS: Record<string, TerminalSettingsOption[]> = {
  standard_shell_modes: DEFAULT_SHELL_MODE_OPTIONS,
}

const DEFAULT_FIELD_TEMPLATES: Record<
  TerminalSettingsFieldKey,
  Omit<TerminalSettingsField, 'options'> & { optionSetName?: string }
> = {
  default_shell_mode: {
    key: 'default_shell_mode',
    type: 'select',
    labelKey: 'terminalConnector.schema.defaultShellMode.label',
    descriptionKey: 'terminalConnector.schema.defaultShellMode.description',
    defaultValue: 'auto',
    optionSetName: 'standard_shell_modes',
  },
  allowed_shell_modes: {
    key: 'allowed_shell_modes',
    type: 'multiselect',
    labelKey: 'terminalConnector.schema.allowedShellModes.label',
    descriptionKey: 'terminalConnector.schema.allowedShellModes.description',
    defaultValue: [],
    optionSetName: 'standard_shell_modes',
  },
  sandbox_root: {
    key: 'sandbox_root',
    type: 'directory',
    labelKey: 'terminalConnector.schema.sandboxRoot.label',
    descriptionKey: 'terminalConnector.schema.sandboxRoot.description',
    placeholderKey: 'terminalConnector.schema.sandboxRoot.placeholder',
    defaultValue: '',
  },
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const normalized = value.trim()
  return normalized || undefined
}

function normalizeStringArray(value: unknown): string[] {
  const items = Array.isArray(value)
    ? value
    : typeof value === 'string'
      ? [value]
      : []
  const result: string[] = []
  const seen = new Set<string>()

  for (const item of items) {
    const normalized = normalizeText(item)
    if (!normalized || seen.has(normalized)) continue
    seen.add(normalized)
    result.push(normalized)
  }

  return result
}

function normalizeSettingsOption(value: unknown): TerminalSettingsOption | null {
  if (!isRecord(value)) return null
  const optionValue = normalizeText(value.value)
  if (!optionValue) return null

  return {
    value: optionValue,
    label: normalizeText(value.label),
    labelKey: normalizeText(value.label_key),
    description: normalizeText(value.description),
    descriptionKey: normalizeText(value.description_key),
  }
}

function normalizeSettingsOptions(value: unknown): TerminalSettingsOption[] {
  if (!Array.isArray(value)) return []
  const result: TerminalSettingsOption[] = []
  const seen = new Set<string>()

  for (const item of value) {
    const option = normalizeSettingsOption(item)
    if (!option || seen.has(option.value)) continue
    seen.add(option.value)
    result.push(option)
  }

  return result
}

function normalizeOptionSets(value: unknown): Record<string, TerminalSettingsOption[]> {
  if (!isRecord(value)) return {}
  const optionSets: Record<string, TerminalSettingsOption[]> = {}

  for (const [key, rawOptions] of Object.entries(value)) {
    const normalizedKey = normalizeText(key)
    if (!normalizedKey) continue
    const options = normalizeSettingsOptions(rawOptions)
    if (options.length === 0) continue
    optionSets[normalizedKey] = options
  }

  return optionSets
}

function normalizeFieldType(value: unknown): TerminalSettingsField['type'] | undefined {
  const normalized = normalizeText(value)
  if (normalized === 'select' || normalized === 'multiselect' || normalized === 'directory') {
    return normalized
  }
  return undefined
}

function normalizeFieldDefault(
  key: TerminalSettingsFieldKey,
  value: unknown,
  fallback: string | string[] | undefined
): string | string[] | undefined {
  if (key === 'allowed_shell_modes') {
    const normalized = normalizeStringArray(value)
    return normalized.length > 0 ? normalized : Array.isArray(fallback) ? [...fallback] : []
  }

  const normalized = normalizeText(value)
  if (normalized !== undefined) return normalized
  if (Array.isArray(fallback)) return [...fallback]
  return fallback
}

function resolveFieldOptions(
  key: TerminalSettingsFieldKey,
  rawField: RawTerminalSettingsField | null,
  optionSets: Record<string, TerminalSettingsOption[]>
): TerminalSettingsOption[] {
  const template = DEFAULT_FIELD_TEMPLATES[key]
  const inlineOptions = normalizeSettingsOptions(rawField?.options)
  if (inlineOptions.length > 0) return inlineOptions

  const optionSetName = normalizeText(rawField?.options_ref) || template.optionSetName
  if (optionSetName && optionSets[optionSetName]?.length) {
    return optionSets[optionSetName].map((option) => ({ ...option }))
  }

  return []
}

function resolveField(
  key: TerminalSettingsFieldKey,
  rawField: RawTerminalSettingsField | null,
  optionSets: Record<string, TerminalSettingsOption[]>
): TerminalSettingsField {
  const template = DEFAULT_FIELD_TEMPLATES[key]

  return {
    key,
    type: normalizeFieldType(rawField?.type) || template.type,
    label: normalizeText(rawField?.label) || template.label,
    labelKey: normalizeText(rawField?.label_key) || template.labelKey,
    description: normalizeText(rawField?.description) || template.description,
    descriptionKey: normalizeText(rawField?.description_key) || template.descriptionKey,
    placeholder: normalizeText(rawField?.placeholder) || template.placeholder,
    placeholderKey: normalizeText(rawField?.placeholder_key) || template.placeholderKey,
    defaultValue: normalizeFieldDefault(key, rawField?.default, template.defaultValue),
    options: resolveFieldOptions(key, rawField, optionSets),
  }
}

function getFieldMap(value: unknown): Map<TerminalSettingsFieldKey, RawTerminalSettingsField> {
  const fieldMap = new Map<TerminalSettingsFieldKey, RawTerminalSettingsField>()
  if (!Array.isArray(value)) return fieldMap

  for (const item of value) {
    if (!isRecord(item)) continue
    const key = normalizeText(item.key)
    if (!key || !TERMINAL_FIELD_KEYS.includes(key as TerminalSettingsFieldKey)) continue
    fieldMap.set(key as TerminalSettingsFieldKey, item as RawTerminalSettingsField)
  }

  return fieldMap
}

function getField(schema: TerminalSettingsSchema, key: TerminalSettingsFieldKey): TerminalSettingsField {
  return schema.fields.find((field) => field.key === key) || resolveField(key, null, DEFAULT_OPTION_SETS)
}

function parseConfigObject(value: unknown): Record<string, unknown> {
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

function resolveStringValue(value: unknown, fallback: string | string[] | undefined): string {
  const normalized = normalizeText(value)
  if (normalized !== undefined) return normalized
  return typeof fallback === 'string' ? fallback : ''
}

export const DEFAULT_TERMINAL_SETTINGS_SCHEMA: TerminalSettingsSchema = {
  envKey: TERMINAL_SETTINGS_ENV_KEY,
  fields: TERMINAL_FIELD_KEYS.map((key) => resolveField(key, null, DEFAULT_OPTION_SETS)),
}

export function resolveTerminalSettingsSchema(
  metadata?: Record<string, unknown> | null
): TerminalSettingsSchema {
  const rawSchema = isRecord(metadata?.settings_schema)
    ? (metadata?.settings_schema as RawTerminalSettingsSchema)
    : {}
  const optionSets = {
    ...DEFAULT_OPTION_SETS,
    ...normalizeOptionSets(rawSchema.option_sets),
  }
  const fieldMap = getFieldMap(rawSchema.fields)

  return {
    envKey: normalizeText(rawSchema.env_key) || TERMINAL_SETTINGS_ENV_KEY,
    fields: TERMINAL_FIELD_KEYS.map((key) => resolveField(key, fieldMap.get(key) || null, optionSets)),
  }
}

export function parseTerminalSettingsConfig(
  value: unknown,
  schema: TerminalSettingsSchema = DEFAULT_TERMINAL_SETTINGS_SCHEMA
): { rawConfig: Record<string, unknown>; editorState: TerminalSettingsEditorState } {
  const rawConfig = parseConfigObject(value)
  const defaultShellField = getField(schema, 'default_shell_mode')
  const allowedShellModesField = getField(schema, 'allowed_shell_modes')
  const sandboxRootField = getField(schema, 'sandbox_root')

  return {
    rawConfig,
    editorState: {
      defaultShellMode: resolveStringValue(rawConfig.default_shell_mode, defaultShellField.defaultValue || 'auto'),
      allowedShellModes: normalizeStringArray(
        rawConfig.allowed_shell_modes ?? allowedShellModesField.defaultValue
      ),
      sandboxRoot: resolveStringValue(rawConfig.sandbox_root, sandboxRootField.defaultValue || ''),
    },
  }
}

export function buildTerminalSettingsConfig(
  baseConfig: Record<string, unknown>,
  editorState: TerminalSettingsEditorState
): Record<string, unknown> {
  const nextConfig = isRecord(baseConfig) ? { ...baseConfig } : {}
  const defaultShellMode = editorState.defaultShellMode.trim() || 'auto'
  const allowedShellModes = normalizeStringArray(editorState.allowedShellModes)
  const sandboxRoot = editorState.sandboxRoot.trim()

  nextConfig.default_shell_mode = defaultShellMode

  if (allowedShellModes.length > 0) {
    nextConfig.allowed_shell_modes = allowedShellModes
  } else {
    delete nextConfig.allowed_shell_modes
  }

  if (sandboxRoot) {
    nextConfig.sandbox_root = sandboxRoot
  } else {
    delete nextConfig.sandbox_root
  }

  return nextConfig
}

export function serializeTerminalSettingsConfig(config: Record<string, unknown>): string {
  return JSON.stringify(config)
}
