export const FILESYSTEM_CONFIG_ENV_KEY = 'FILESYSTEM_CONFIG'
export const FILESYSTEM_ALLOWED_DIRECTORIES_ENV_KEY = 'FILESYSTEM_ALLOWED_DIRECTORIES'
export const FILESYSTEM_DEFAULT_MAX_OUTPUT_CHARS = 200_000
export const FILESYSTEM_MIN_MAX_OUTPUT_CHARS = 1_024
export const FILESYSTEM_MAX_MAX_OUTPUT_CHARS = 2_000_000

const VALID_POLICY_VALUES = ['allow', 'ask', 'deny'] as const

export type FilesystemPolicyValue = (typeof VALID_POLICY_VALUES)[number]

export interface FilesystemConfigContract {
  allowed_paths: string[]
  read_only: boolean
  unrestricted: boolean
  dangerous_actions: Record<string, FilesystemPolicyValue>
  /** Optional FILESYSTEM_CONFIG override. Omitted means preserve backend/env default. */
  max_output_chars?: number
}

export interface FilesystemDangerousActionsState {
  delete: FilesystemPolicyValue
  rmtree: FilesystemPolicyValue
  overwrite: FilesystemPolicyValue
}

export interface FilesystemEditorState {
  allowedPaths: string[]
  readOnly: boolean
  unrestricted: boolean
  dangerousActions: FilesystemDangerousActionsState
  /** Empty string means do not persist max_output_chars, preserving runtime defaults. */
  maxOutputChars: string
}

const POLICY_SET = new Set<FilesystemPolicyValue>(VALID_POLICY_VALUES)

export const DEFAULT_FILESYSTEM_CONFIG: FilesystemConfigContract = {
  allowed_paths: [],
  read_only: false,
  unrestricted: false,
  dangerous_actions: {},
}

export const DEFAULT_FILESYSTEM_DANGEROUS_ACTIONS: FilesystemDangerousActionsState = {
  delete: 'ask',
  rmtree: 'ask',
  overwrite: 'allow',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function coerceBool(value: unknown, defaultValue = false): boolean {
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (normalized === '1' || normalized === 'true' || normalized === 'yes' || normalized === 'on') return true
    if (normalized === '0' || normalized === 'false' || normalized === 'no' || normalized === 'off') return false
  }
  return defaultValue
}

function normalizePaths(value: unknown): string[] {
  const raw = typeof value === 'string' ? [value] : Array.isArray(value) ? value : []
  const normalized: string[] = []
  const seen = new Set<string>()

  for (const entry of raw) {
    if (typeof entry !== 'string') continue
    const trimmed = entry.trim()
    if (!trimmed || seen.has(trimmed)) continue
    seen.add(trimmed)
    normalized.push(trimmed)
  }

  return normalized
}

function toPolicyValue(value: unknown): FilesystemPolicyValue {
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : String(value || '').trim().toLowerCase()
  if (POLICY_SET.has(normalized as FilesystemPolicyValue)) {
    return normalized as FilesystemPolicyValue
  }
  return 'ask'
}

function normalizeDangerousActions(value: unknown): Record<string, FilesystemPolicyValue> {
  if (!isRecord(value)) return {}

  const normalized: Record<string, FilesystemPolicyValue> = {}
  for (const [rawKey, rawPolicy] of Object.entries(value)) {
    const key = String(rawKey || '').trim()
    if (!key) continue
    normalized[key] = toPolicyValue(rawPolicy)
  }
  return normalized
}

function normalizeMaxOutputChars(value: unknown): number | undefined {
  if (value === null || value === undefined || typeof value === 'boolean') return undefined

  let numeric: number
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return undefined
    numeric = Math.trunc(value)
  } else if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed || !/^[+-]?\d+$/.test(trimmed)) return undefined
    numeric = Number.parseInt(trimmed, 10)
  } else {
    return undefined
  }

  if (!Number.isFinite(numeric)) return undefined
  return Math.max(
    FILESYSTEM_MIN_MAX_OUTPUT_CHARS,
    Math.min(FILESYSTEM_MAX_MAX_OUTPUT_CHARS, numeric),
  )
}

function parseJsonObject(value: string): Record<string, unknown> | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  try {
    const parsed = JSON.parse(trimmed) as unknown
    return isRecord(parsed) ? parsed : null
  } catch {
    return null
  }
}

export function normalizeFilesystemConfig(value: unknown): FilesystemConfigContract {
  const source = typeof value === 'string' ? parseJsonObject(value) : isRecord(value) ? value : null
  if (!source) {
    return {
      ...DEFAULT_FILESYSTEM_CONFIG,
      dangerous_actions: {},
    }
  }

  const rawAllowed =
    source.allowed_paths ?? source.allowed_directories ?? source.allowed_dirs ?? source.allowed ?? []
  let allowedPaths = normalizePaths(rawAllowed)

  const readOnly = coerceBool(source.read_only, false)
  const unrestricted = coerceBool(
    source.unrestricted ?? source.allow_all_paths ?? source.disable_path_restrictions ?? false,
    false,
  )
  if (unrestricted) {
    allowedPaths = []
  }

  const maxOutputChars = normalizeMaxOutputChars(
    source.max_output_chars ?? source.default_max_output_chars,
  )

  return {
    allowed_paths: allowedPaths,
    read_only: readOnly,
    unrestricted,
    dangerous_actions: normalizeDangerousActions(source.dangerous_actions),
    ...(maxOutputChars !== undefined ? { max_output_chars: maxOutputChars } : {}),
  }
}

export function parseFilesystemConfigValue(value: string | null | undefined): FilesystemConfigContract {
  if (typeof value !== 'string' || !value.trim()) {
    return {
      ...DEFAULT_FILESYSTEM_CONFIG,
      dangerous_actions: {},
    }
  }
  return normalizeFilesystemConfig(value)
}

export function parseLegacyAllowedDirectoriesValue(value: string | null | undefined): string[] {
  if (typeof value !== 'string') return []
  const trimmed = value.trim()
  if (!trimmed) return []

  try {
    const parsed = JSON.parse(trimmed) as unknown
    if (Array.isArray(parsed)) return normalizePaths(parsed)
    if (typeof parsed === 'string') {
      return parsed.includes(',') ? normalizePaths(parsed.split(',')) : normalizePaths([parsed])
    }
  } catch {
    // Fallback below
  }

  if (trimmed.includes(',')) {
    return normalizePaths(trimmed.split(','))
  }
  return normalizePaths([trimmed])
}

export function resolveFilesystemConfigFromEnvValues(
  configValue: string | null | undefined,
  legacyAllowedDirectoriesValue: string | null | undefined,
): FilesystemConfigContract {
  const trimmedConfig = typeof configValue === 'string' ? configValue.trim() : ''
  if (trimmedConfig) {
    const parsedConfig = parseJsonObject(trimmedConfig)
    if (parsedConfig) {
      return normalizeFilesystemConfig(parsedConfig)
    }
    const legacyAllowedPaths = parseLegacyAllowedDirectoriesValue(legacyAllowedDirectoriesValue)
    return normalizeFilesystemConfig({ allowed_paths: legacyAllowedPaths })
  }

  const legacyAllowedPaths = parseLegacyAllowedDirectoriesValue(legacyAllowedDirectoriesValue)
  if (legacyAllowedPaths.length > 0) {
    return normalizeFilesystemConfig({ allowed_paths: legacyAllowedPaths })
  }

  return parseFilesystemConfigValue(configValue)
}

export function toFilesystemDangerousActionsState(
  dangerousActions: Record<string, unknown> | undefined,
): FilesystemDangerousActionsState {
  const normalized = normalizeDangerousActions(dangerousActions)
  return {
    delete: normalized.delete ?? DEFAULT_FILESYSTEM_DANGEROUS_ACTIONS.delete,
    rmtree: normalized.rmtree ?? DEFAULT_FILESYSTEM_DANGEROUS_ACTIONS.rmtree,
    overwrite: normalized.overwrite ?? DEFAULT_FILESYSTEM_DANGEROUS_ACTIONS.overwrite,
  }
}

export function buildFilesystemEditorState(config: FilesystemConfigContract): FilesystemEditorState {
  const normalized = normalizeFilesystemConfig(config)
  return {
    allowedPaths: normalized.allowed_paths,
    readOnly: normalized.read_only,
    unrestricted: normalized.unrestricted,
    dangerousActions: toFilesystemDangerousActionsState(normalized.dangerous_actions),
    maxOutputChars: normalized.max_output_chars === undefined ? '' : String(normalized.max_output_chars),
  }
}

export function buildFilesystemConfigPayload(state: FilesystemEditorState): FilesystemConfigContract {
  const rawMaxOutputChars = state.maxOutputChars.trim()
  return normalizeFilesystemConfig({
    allowed_paths: state.allowedPaths,
    read_only: state.readOnly,
    unrestricted: state.unrestricted,
    dangerous_actions: state.dangerousActions,
    ...(rawMaxOutputChars ? { max_output_chars: rawMaxOutputChars } : {}),
  })
}

export function serializeFilesystemConfig(config: FilesystemConfigContract): string {
  return JSON.stringify(normalizeFilesystemConfig(config))
}
