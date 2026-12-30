/**
 * Auxiliary intelligence contract — user-global routing for small text tasks.
 *
 * Mirrors the auxiliary block of `kait_os_main/schemas/user_executor_config.py` and the
 * dedicated `GET/PUT /users/me/executor-config/auxiliary-intelligence` endpoint.
 *
 * The generic executor PUT cannot change this block. The list is a projection of saved
 * connections, not a provider catalog or a guarantee that every credential is healthy.
 */

export const AUXILIARY_INTELLIGENCE_ENDPOINT = '/users/me/executor-config/auxiliary-intelligence'

/** Canonical model id: 64 lowercase hex characters, opaque to the client. */
export const AUXILIARY_MODEL_ID_PATTERN = /^[a-f0-9]{64}$/

/**
 * How much of a new personal conversation's first message text reaches the auxiliary model.
 * The backend task spec caps the excerpt at the same number, so this is the delivered
 * scope, not a truncation the UI performs.
 */
export const AUXILIARY_TASK_INPUT_MAX_CHARS = 1200

/** The one auxiliary task id that exists today. */
export const AUXILIARY_SESSION_TITLE_TASK_ID = 'session_title'

export type AuxiliaryTaskId = typeof AUXILIARY_SESSION_TITLE_TASK_ID

/** One selectable model, projected from an existing LLM processor connection. */
export interface AuxiliaryModelOption {
  /** 64-char lowercase sha256 over owner + provider + model + endpoint + auth selector. */
  id: string
  provider: string
  model: string
  /** Human label; carries a short id suffix when provider+model are ambiguous. */
  label: string
}

/** One task routing entry. `model: null` means "fall back to `default_model`". */
export interface AuxiliaryTaskSetting {
  enabled: boolean
  model: string | null
}

/** The settings object itself — this is the PUT body, not a wrapper. */
export interface AuxiliaryIntelligenceSettings {
  default_model: string | null
  tasks: Record<string, AuxiliaryTaskSetting>
}

/** One supported auxiliary task id, as declared by the backend. */
export interface AuxiliaryTaskDescriptor {
  id: string
}

/** Exact GET/PUT response: settings + model enumeration + supported task ids. */
export interface AuxiliaryIntelligenceSettingsResponse {
  settings: AuxiliaryIntelligenceSettings
  models: AuxiliaryModelOption[]
  tasks: AuxiliaryTaskDescriptor[]
}

export function isAuxiliaryModelId(value: unknown): value is string {
  return typeof value === 'string' && AUXILIARY_MODEL_ID_PATTERN.test(value)
}

export function cloneAuxiliarySettings(
  settings: AuxiliaryIntelligenceSettings | null | undefined,
): AuxiliaryIntelligenceSettings {
  const tasks: Record<string, AuxiliaryTaskSetting> = {}
  const source = settings?.tasks && typeof settings.tasks === 'object' ? settings.tasks : {}
  for (const [taskId, entry] of Object.entries(source)) {
    tasks[taskId] = {
      enabled: entry?.enabled === true && (entry.model == null || isAuxiliaryModelId(entry.model)),
      model: isAuxiliaryModelId(entry?.model) ? entry.model : null,
    }
  }
  return {
    default_model: isAuxiliaryModelId(settings?.default_model) ? settings.default_model : null,
    tasks,
  }
}

export function readAuxiliaryTaskSetting(
  settings: AuxiliaryIntelligenceSettings | null | undefined,
  taskId: string,
): AuxiliaryTaskSetting {
  const entry = settings?.tasks?.[taskId]
  return {
    enabled: entry?.enabled === true && (entry.model == null || isAuxiliaryModelId(entry.model)),
    model: isAuxiliaryModelId(entry?.model) ? entry.model : null,
  }
}

/**
 * The model one task would actually use, or null when it is off.
 *
 * Mirrors `resolve_auxiliary_model_id`: null means "run without an auxiliary model", never
 * "pick any model". A disabled task resolves to null even when it pins a model.
 */
export function resolveAuxiliaryTaskModel(
  settings: AuxiliaryIntelligenceSettings | null | undefined,
  taskId: string,
): string | null {
  const task = readAuxiliaryTaskSetting(settings, taskId)
  if (!task.enabled) return null
  const resolved = task.model ?? settings?.default_model ?? null
  return isAuxiliaryModelId(resolved) ? resolved : null
}

export function sameAuxiliarySettings(
  left: AuxiliaryIntelligenceSettings,
  right: AuxiliaryIntelligenceSettings,
): boolean {
  if ((left.default_model ?? null) !== (right.default_model ?? null)) return false
  const leftIds = Object.keys(left.tasks ?? {}).sort()
  const rightIds = Object.keys(right.tasks ?? {}).sort()
  if (leftIds.length !== rightIds.length) return false
  for (let index = 0; index < leftIds.length; index += 1) {
    if (leftIds[index] !== rightIds[index]) return false
    const leftEntry = left.tasks?.[leftIds[index]]
    const rightEntry = right.tasks?.[rightIds[index]]
    if ((leftEntry?.enabled === true) !== (rightEntry?.enabled === true)) return false
    if ((leftEntry?.model ?? null) !== (rightEntry?.model ?? null)) return false
  }
  return true
}

/**
 * One rendered row of the model picker.
 *
 * The backend label already reads like `Anchor ⚓ · Custom · 60e6ad`: processor name,
 * provider display, and — only when several connections share one provider+model pair — a
 * short id. So the row splits the two facts instead of restating them:
 *
 * - `primary` is the model name, which is what a person is actually choosing.
 * - `secondary` is that label, with the raw provider appended only when the label does not
 *   already name it. Printing `provider · model` here as well duplicated both fields and
 *   made three same-provider connections read identically.
 */
export interface AuxiliaryModelRow {
  option: AuxiliaryModelOption
  primary: string
  secondary: string
  /** True when another row in the same list shares this provider+model pair. */
  ambiguousPair: boolean
}

function auxiliaryPairKey(option: AuxiliaryModelOption): string {
  return `${option.provider}\u0000${option.model}`
}

function composeAuxiliaryRowSecondary(option: AuxiliaryModelOption): string {
  const label = option.label?.trim() ?? ''
  const provider = option.provider?.trim() ?? ''
  if (label.length === 0) return provider
  if (provider.length === 0) return label
  // The label usually carries the provider display already (`… · Custom · …`).
  if (label.toLowerCase().includes(provider.toLowerCase())) return label
  return `${label} · ${provider}`
}

export function buildAuxiliaryModelRows(models: AuxiliaryModelOption[]): AuxiliaryModelRow[] {
  const pairCounts = new Map<string, number>()
  for (const option of models) {
    const key = auxiliaryPairKey(option)
    pairCounts.set(key, (pairCounts.get(key) ?? 0) + 1)
  }

  return models.map((option) => ({
    option,
    primary: option.model?.trim() || option.label?.trim() || option.id.slice(0, 6),
    secondary: composeAuxiliaryRowSecondary(option),
    ambiguousPair: (pairCounts.get(auxiliaryPairKey(option)) ?? 0) > 1,
  }))
}

/**
 * Token search over label, provider, model and id. Every whitespace-separated token must
 * match, so "deepseek custom" narrows to the custom DeepSeek connections.
 */
export function filterAuxiliaryModelRows(
  rows: AuxiliaryModelRow[],
  query: string,
): AuxiliaryModelRow[] {
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (tokens.length === 0) return rows
  return rows.filter((row) => {
    const haystack = `${row.option.label} ${row.option.provider} ${row.option.model} ${row.option.id}`.toLowerCase()
    return tokens.every((token) => haystack.includes(token))
  })
}

/** The row for a stored model id, or null when the connection is no longer enumerated. */
export function findAuxiliaryModelRow(
  rows: AuxiliaryModelRow[],
  modelId: string | null,
): AuxiliaryModelRow | null {
  if (!modelId) return null
  return rows.find((row) => row.option.id === modelId) ?? null
}

/**
 * The semantic error code of a rejected auxiliary write, or null.
 *
 * The dedicated endpoint answers 422 with `detail: {code, message}`; `code` is
 * `auxiliary_model_unknown` or `auxiliary_model_required`.
 */
export function readAuxiliaryErrorCode(error: unknown): string | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  if (!detail || typeof detail !== 'object') return null
  const code = (detail as { code?: unknown }).code
  return typeof code === 'string' ? code : null
}
