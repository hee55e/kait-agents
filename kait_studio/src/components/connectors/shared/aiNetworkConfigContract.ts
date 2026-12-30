/**
 * AI_NETWORK_CONFIG contract for Studio.
 *
 * Owner of the runtime meaning: kait_os_main/services/system/config_provider
 * (contracts/models.py dataclasses + runtime/ai_network.py parser). This file
 * mirrors that parser exactly (same coercions, clamps, fallbacks) so a panel
 * shows what the runtime will enforce. Parity is pinned by one shared vector
 * file, kait_os_main/tests/fixtures/ai_network_config_parity_vectors.json,
 * read by both pytest and aiNetworkConfigParity.contract.test.ts.
 *
 * AI_NETWORK_CONFIG_FIELDS is the single Studio field registry: the global
 * panel, the Connector Profile editor, the partial-save diff and the
 * deprecated-value rows all read it. `consultedBy` says which ai_network routes
 * read each field (pinned to the code by
 * kait_os_main/tests/test_ai_network_config_field_scope_contract.py through
 * kait_os_main/tests/fixtures/ai_network_config_field_scope.json).
 */
import {
  isConfigRecord,
  readConfigEnvText,
  readConfigSection,
  sameConfigLeafValue,
  type ConfigEnvSnapshot,
  type ConfigEnvSnapshotOptions,
  type ConfigEnvSnapshotStatus,
  type ConfigLeafPath,
  type ConfigRecord,
} from './connectorConfigEnvPatch'

export const AI_NETWORK_CONFIG_ENV_KEY = 'AI_NETWORK_CONFIG'

const VALID_POLICY_VALUES = ['allow', 'ask', 'deny'] as const
const VALID_SCAN_MODES = ['discover', 'search', 'target'] as const
const VALID_AI_FIELDS = ['ai_instance_id', 'name', 'description', 'purpose', 'category', 'tags'] as const
const VALID_EXECUTION_MODES = ['async', 'sync'] as const
const VALID_ATTACHMENT_MODES = ['reference_first', 'inline'] as const

export type AINetworkPolicyValue = (typeof VALID_POLICY_VALUES)[number]
export type AINetworkScanMode = (typeof VALID_SCAN_MODES)[number]
export type AINetworkField = (typeof VALID_AI_FIELDS)[number]
export type AINetworkExecutionMode = (typeof VALID_EXECUTION_MODES)[number]
export type AINetworkAttachmentMode = (typeof VALID_ATTACHMENT_MODES)[number]
export type OptionalBool = boolean | null

export interface AINetworkScanConfigContract {
  enabled: boolean
  allowed_modes: AINetworkScanMode[]
  max_results_limit: number
  description_max_chars_limit: number
  allowed_fields: AINetworkField[]
  allowed_match_fields: AINetworkField[]
  include_capability_details: boolean
  allowed_category_prefixes: string[]
}

export interface AINetworkDelegationConfigContract {
  enabled: boolean
  allowed_execution_modes: AINetworkExecutionMode[]
  default_execution_mode: AINetworkExecutionMode
  force_execution_mode: AINetworkExecutionMode | null
  default_sync_timeout_seconds: number
  max_sync_timeout_seconds: number
  active_tool_sync_wait_cap_seconds: number
  default_wait_forever: boolean
  force_wait_forever: OptionalBool
  allowed_target_category_prefixes: string[]
  allowed_attachment_modes: AINetworkAttachmentMode[]
  default_attachment_mode: AINetworkAttachmentMode
  force_attachment_mode: AINetworkAttachmentMode | null
  max_attachment_count: number
  max_attachment_bytes_per_file: number
  max_total_attachment_bytes: number
  max_inline_attachment_bytes: number
  max_parsed_attachment_chars: number
  max_delegation_depth: number
  max_concurrent_delegations: number
}

export interface AINetworkFetchConfigContract {
  enabled: boolean
  default_mark_seen: boolean
  force_mark_seen: OptionalBool
  default_wait_if_processing: boolean
  force_wait_if_processing: OptionalBool
  allow_request_cancel_if_processing: boolean
  default_wait_timeout_seconds: number
  max_wait_timeout_seconds: number
  active_tool_fetch_wait_cap_seconds: number
  default_wait_forever: boolean
  force_wait_forever: OptionalBool
}

export interface AINetworkConfigContract {
  enabled: boolean
  dangerous_actions: Record<string, AINetworkPolicyValue>
  scan: AINetworkScanConfigContract
  delegation: AINetworkDelegationConfigContract
  fetch: AINetworkFetchConfigContract
}

export type AINetworkSection = 'scan' | 'delegation' | 'fetch'
export const AI_NETWORK_SECTIONS: readonly AINetworkSection[] = ['scan', 'delegation', 'fetch']

export const AI_NETWORK_ACTION_KEYS = [
  'scan_intelligence_network',
  'delegate_task',
  'fetch_delegation_result',
] as const

export type AINetworkActionKey = (typeof AI_NETWORK_ACTION_KEYS)[number]

export const DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS: Record<AINetworkActionKey, AINetworkPolicyValue> = {
  scan_intelligence_network: 'allow',
  delegate_task: 'allow',
  fetch_delegation_result: 'allow',
}

/** ai_network routes, as named in kait_os_main/tests/fixtures/ai_network_config_field_scope.json. */
export const AI_NETWORK_SURFACES = [
  'lookup',
  'delegate',
  'delegate_batch',
  'continue_queue',
  'continue_steer',
  'raw_delegate_task',
  'fetch_result',
  'raw_fetch',
  'collect_batch',
  'ticket_reads',
  'cancel',
] as const

export type AINetworkSurface = (typeof AI_NETWORK_SURFACES)[number]

export const AI_NETWORK_SURFACE_LABELS: Record<AINetworkSurface, string> = {
  lookup: 'ai_network lookup (= scan_intelligence_network)',
  delegate: 'ai_network delegate and continue_ticket (immediate)',
  delegate_batch: 'ai_network delegate_batch',
  continue_queue: 'ai_network continue_ticket route=queue',
  continue_steer: 'ai_network continue_ticket route=steer',
  raw_delegate_task: 'compat delegate_task',
  fetch_result: 'ai_network fetch_result',
  raw_fetch: 'compat fetch_delegation_result',
  collect_batch: 'ai_network collect_batch',
  ticket_reads: 'ai_network open_tickets / list_tickets / list_queue',
  cancel: 'ai_network cancel',
}

/** dangerous_actions key -> the ai_network actions it decides (tools/tool_aliases.py). */
export const AI_NETWORK_POLICY_KEY_ACTIONS: Record<AINetworkActionKey, readonly string[]> = {
  scan_intelligence_network: ['lookup'],
  delegate_task: ['delegate', 'delegate_batch', 'continue_ticket'],
  fetch_delegation_result: ['fetch_result', 'collect_batch', 'open_tickets', 'list_tickets', 'list_queue', 'cancel'],
}

export type AINetworkFieldKind = 'bool' | 'optionalBool' | 'int' | 'enum' | 'optionalEnum' | 'enumList' | 'stringList'
export type AINetworkFieldUnit = 'seconds' | 'bytes' | 'characters' | 'count' | 'levels'

export interface AINetworkFieldSpec {
  /** Dotted id, e.g. `delegation.max_attachment_count`. */
  id: string
  path: readonly [AINetworkSection, string]
  kind: AINetworkFieldKind
  defaultValue: unknown
  min?: number
  max?: number
  /** The clamp maximum is this already-normalized field (max_inline <= max_total). */
  maxFromField?: string
  options?: readonly string[]
  /** The value must be inside this list field when the list is non-empty. */
  allowedListField?: string
  /** Legacy keys read only when the key itself is absent. */
  aliases?: readonly string[]
  unit?: AINetworkFieldUnit
  /** English label/description for the Connector Profile editor (English-only surface). */
  label: string
  description: string
  /** Base of `aiNetworkConnector.schema.<base>.{label,description}` for the global panel. */
  i18nBase?: string
  /** Connector Profiles may author it (force_* are runtime-managed elsewhere). */
  profileAuthorable: boolean
  /** Parsed for compatibility only; no runtime effect. Hidden unless a value is stored. */
  deprecated: boolean
  consultedBy: readonly AINetworkSurface[]
}

const LAUNCH_ROUTES: readonly AINetworkSurface[] = ['delegate', 'delegate_batch', 'continue_queue', 'raw_delegate_task']
const WRITE_ROUTES: readonly AINetworkSurface[] = ['delegate', 'delegate_batch', 'continue_queue', 'continue_steer', 'raw_delegate_task']
const FETCH_ROUTES: readonly AINetworkSurface[] = ['fetch_result', 'raw_fetch']
const MIB = 1024 * 1024

type FieldInit = Omit<AINetworkFieldSpec, 'id' | 'path' | 'profileAuthorable' | 'deprecated'> & {
  profileAuthorable?: boolean
  deprecated?: boolean
}

const fieldSpec = (section: AINetworkSection, key: string, init: FieldInit): AINetworkFieldSpec => ({
  id: `${section}.${key}`,
  path: [section, key],
  profileAuthorable: init.profileAuthorable ?? true,
  deprecated: init.deprecated ?? false,
  ...init,
})

const DEPRECATED_AUTO_CONTINUE_NOTE = 'Deprecated, no effect: delegated workers are never auto-continued; the value is kept only so stored settings stay valid.'

/**
 * Every AI_NETWORK_CONFIG section leaf, in backend dataclass order. Order also
 * matters for normalization: allowed lists and max_total come before the
 * fields that depend on them.
 */
export const AI_NETWORK_CONFIG_FIELDS: readonly AINetworkFieldSpec[] = [
  fieldSpec('scan', 'enabled', { kind: 'bool', defaultValue: true, label: 'Scan enabled', description: 'Enable network discovery and search.', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'allowed_modes', { kind: 'enumList', defaultValue: [...VALID_SCAN_MODES], options: VALID_SCAN_MODES, label: 'Allowed scan modes', description: 'Allowed discovery modes. An empty list denies every scan mode.', i18nBase: 'scanAllowedModes', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'max_results_limit', { kind: 'int', defaultValue: 200, min: 1, max: 200, aliases: ['max_results'], unit: 'count', label: 'Max scan results', description: 'Maximum scan result count.', i18nBase: 'maxResults', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'description_max_chars_limit', { kind: 'int', defaultValue: 2000, min: 1, max: 2000, aliases: ['description_max_chars'], unit: 'characters', label: 'Description character cap', description: 'Maximum description characters returned per result.', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'allowed_fields', { kind: 'enumList', defaultValue: [...VALID_AI_FIELDS], options: VALID_AI_FIELDS, label: 'Allowed result fields', description: 'Fields visible in scan results.', i18nBase: 'allowedFields', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'allowed_match_fields', { kind: 'enumList', defaultValue: ['name', 'description', 'purpose', 'category', 'tags'], options: VALID_AI_FIELDS, label: 'Allowed match fields', description: 'Fields available for search matching.', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'include_capability_details', { kind: 'bool', defaultValue: true, label: 'Include capability details', description: 'Allow capability detail projection.', consultedBy: ['lookup'] }),
  fieldSpec('scan', 'allowed_category_prefixes', { kind: 'stringList', defaultValue: [], label: 'Allowed scan category prefixes', description: 'Optional category prefixes visible to scan. A stored text value counts as one prefix.', consultedBy: ['lookup'] }),

  fieldSpec('delegation', 'enabled', { kind: 'bool', defaultValue: true, label: 'Delegation enabled', description: 'Enable task delegation (new workers, queued follow-ups and steering).', consultedBy: WRITE_ROUTES }),
  fieldSpec('delegation', 'allowed_execution_modes', { kind: 'enumList', defaultValue: [...VALID_EXECUTION_MODES], options: VALID_EXECUTION_MODES, label: 'Allowed execution modes', description: 'Execution modes a launch may use. delegate_batch and queued follow-ups always launch async and are refused when async is not allowed.', i18nBase: 'allowedExecutionModes', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'default_execution_mode', { kind: 'enum', defaultValue: 'sync', options: VALID_EXECUTION_MODES, allowedListField: 'delegation.allowed_execution_modes', label: 'Default execution mode (compat delegate_task only)', description: 'Used only when the compat delegate_task tool is called without execution_mode. ai_network delegate follows result_policy (omitted = notify, async) and never uses this default; delegate_batch and queued follow-ups are always async.', consultedBy: ['raw_delegate_task'] }),
  fieldSpec('delegation', 'force_execution_mode', { kind: 'optionalEnum', defaultValue: null, options: VALID_EXECUTION_MODES, allowedListField: 'delegation.allowed_execution_modes', profileAuthorable: false, label: 'Force execution mode', description: 'Overrides the mode of every launch, including an ai_network result_policy of notify or background. Forcing sync refuses delegate_batch and queued follow-ups.', i18nBase: 'forceExecutionMode', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'default_sync_timeout_seconds', { kind: 'int', defaultValue: 900, min: 1, max: 3600, unit: 'seconds', label: 'Default sync timeout', description: 'Default synchronous wait in seconds; matters only for waiting (sync) launches.', i18nBase: 'syncTimeout', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_sync_timeout_seconds', { kind: 'int', defaultValue: 3600, min: 1, max: 3600, unit: 'seconds', label: 'Max sync timeout', description: 'Maximum synchronous wait in seconds; matters only for waiting (sync) launches.', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'active_tool_sync_wait_cap_seconds', { kind: 'int', defaultValue: 0, min: 0, max: 600, unit: 'seconds', label: 'Active observer wait cap', description: 'Caps how long a synchronous (waiting) delegate call may hold the parent tool call: result_policy=wait, compat delegate_task sync, and notify/background launches made sync by force_execution_mode=sync. 0 disables the cap.', i18nBase: 'activeSyncWaitCap', consultedBy: ['delegate', 'raw_delegate_task'] }),
  fieldSpec('delegation', 'default_wait_forever', { kind: 'bool', defaultValue: false, label: 'Wait forever by default', description: 'Default foreground wait posture when the call does not say.', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'force_wait_forever', { kind: 'optionalBool', defaultValue: null, profileAuthorable: false, label: 'Force wait forever', description: 'Require or forbid unlimited same-call waiting for every launch.', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'default_auto_continue_on_incomplete', { kind: 'bool', defaultValue: false, deprecated: true, label: 'Auto-continue default', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
  fieldSpec('delegation', 'force_auto_continue_on_incomplete', { kind: 'optionalBool', defaultValue: null, deprecated: true, profileAuthorable: false, label: 'Force auto-continue', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
  fieldSpec('delegation', 'max_auto_continue_attempts', { kind: 'int', defaultValue: 10, min: 1, max: 10, deprecated: true, label: 'Max auto-continue attempts', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
  fieldSpec('delegation', 'allowed_target_category_prefixes', { kind: 'stringList', defaultValue: [], label: 'Allowed target category prefixes', description: 'Optional delegation target category prefixes (also checked for steering and queued follow-ups). A stored text value counts as one prefix.', consultedBy: WRITE_ROUTES }),
  fieldSpec('delegation', 'allowed_attachment_modes', { kind: 'enumList', defaultValue: [...VALID_ATTACHMENT_MODES], options: VALID_ATTACHMENT_MODES, label: 'Allowed attachment modes', description: 'Attachment transport modes a launch may use.', i18nBase: 'allowedAttachmentModes', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'default_attachment_mode', { kind: 'enum', defaultValue: 'reference_first', options: VALID_ATTACHMENT_MODES, allowedListField: 'delegation.allowed_attachment_modes', label: 'Default attachment mode', description: 'Transport mode when the call omits one. Falls back to the first allowed mode.', i18nBase: 'defaultAttachmentMode', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'force_attachment_mode', { kind: 'optionalEnum', defaultValue: null, options: VALID_ATTACHMENT_MODES, allowedListField: 'delegation.allowed_attachment_modes', profileAuthorable: false, label: 'Force attachment mode', description: 'Overrides the requested attachment mode. Ignored when it is not an allowed mode.', i18nBase: 'forceAttachmentMode', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_attachment_count', { kind: 'int', defaultValue: 20, min: 1, max: 100, unit: 'count', label: 'Max attachment count', description: 'Maximum attachments per delegation.', i18nBase: 'maxAttachmentCount', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_attachment_bytes_per_file', { kind: 'int', defaultValue: 50 * MIB, min: 1024, max: 50 * MIB, unit: 'bytes', label: 'Max bytes per attachment', description: 'Maximum bytes accepted per attachment.', i18nBase: 'maxAttachmentBytesPerFile', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_total_attachment_bytes', { kind: 'int', defaultValue: 100 * MIB, min: 1024, max: 1024 * MIB, unit: 'bytes', label: 'Max total attachment bytes', description: 'Maximum aggregate attachment bytes per delegation.', i18nBase: 'maxTotalAttachmentBytes', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_inline_attachment_bytes', { kind: 'int', defaultValue: 50 * MIB, min: 1024, max: 1024 * MIB, maxFromField: 'delegation.max_total_attachment_bytes', unit: 'bytes', label: 'Max inline attachment bytes', description: 'Maximum aggregate bytes sent inline; never above the total cap.', i18nBase: 'maxInlineAttachmentBytes', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_parsed_attachment_chars', { kind: 'int', defaultValue: 200_000, min: 1000, max: 2_000_000, unit: 'characters', label: 'Max parsed attachment characters', description: 'Maximum parsed text characters admitted from attachments.', i18nBase: 'maxParsedAttachmentChars', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_delegation_depth', { kind: 'int', defaultValue: 3, min: 1, max: 10, unit: 'levels', label: 'Max delegation depth', description: 'Worker levels allowed below the root conversation. Frozen per delegation tree; a lower scope can only tighten it.', i18nBase: 'maxDelegationDepth', consultedBy: LAUNCH_ROUTES }),
  fieldSpec('delegation', 'max_concurrent_delegations', { kind: 'int', defaultValue: 20, min: 1, max: 100, unit: 'count', label: 'Max concurrent delegations', description: 'New-delegation admission limit per delegation tree, counted in worker lanes including queued follow-ups. A lower scope can only tighten it.', i18nBase: 'maxConcurrentDelegations', consultedBy: LAUNCH_ROUTES }),

  fieldSpec('fetch', 'enabled', { kind: 'bool', defaultValue: true, label: 'Fetch enabled', description: 'Enable reading worker results (fetch_result, collect_batch) and AI-initiated cancel. Ticket and queue listings stay visible. delegate_batch is refused while this is off because its results could not be collected.', consultedBy: ['delegate_batch', 'fetch_result', 'raw_fetch', 'collect_batch', 'cancel'] }),
  fieldSpec('fetch', 'default_mark_seen', { kind: 'bool', defaultValue: true, label: 'Mark seen by default (compat fetch_delegation_result only)', description: 'Used only when the compat fetch_delegation_result tool omits mark_seen. ai_network fetch_result always marks the result as read unless Force mark seen says otherwise.', consultedBy: ['raw_fetch'] }),
  fieldSpec('fetch', 'force_mark_seen', { kind: 'optionalBool', defaultValue: null, profileAuthorable: false, label: 'Force mark seen', description: 'Overrides whether a result read marks the delegation obligation as checked.', i18nBase: 'forceMarkSeen', consultedBy: FETCH_ROUTES }),
  fieldSpec('fetch', 'default_wait_if_processing', { kind: 'bool', defaultValue: false, label: 'Wait while processing by default', description: 'Default for a result read that does not ask to wait.', i18nBase: 'waitIfProcessing', consultedBy: FETCH_ROUTES }),
  fieldSpec('fetch', 'force_wait_if_processing', { kind: 'optionalBool', defaultValue: null, profileAuthorable: false, label: 'Force wait while processing', description: 'Overrides whether a result read waits for a running worker.', consultedBy: FETCH_ROUTES }),
  fieldSpec('fetch', 'allow_request_cancel_if_processing', { kind: 'bool', defaultValue: true, label: 'Allow AI to stop its own delegated work', description: 'Covers ai_network cancel and the compat fetch_delegation_result request_cancel_if_processing. A person can always stop work in Studio.', consultedBy: ['raw_fetch', 'cancel'] }),
  fieldSpec('fetch', 'default_wait_timeout_seconds', { kind: 'int', defaultValue: 900, min: 1, max: 3600, unit: 'seconds', label: 'Default fetch timeout', description: 'Default result wait timeout in seconds (also collect_batch).', consultedBy: ['fetch_result', 'raw_fetch', 'collect_batch'] }),
  fieldSpec('fetch', 'max_wait_timeout_seconds', { kind: 'int', defaultValue: 3600, min: 1, max: 3600, unit: 'seconds', label: 'Max fetch timeout', description: 'Maximum result wait timeout in seconds (also collect_batch).', consultedBy: ['fetch_result', 'raw_fetch', 'collect_batch'] }),
  fieldSpec('fetch', 'active_tool_fetch_wait_cap_seconds', { kind: 'int', defaultValue: 0, min: 0, max: 600, unit: 'seconds', label: 'Active fetch wait cap', description: 'Caps how long a waiting result read may hold the parent tool call. 0 disables the cap.', i18nBase: 'activeFetchWaitCap', consultedBy: FETCH_ROUTES }),
  fieldSpec('fetch', 'default_wait_forever', { kind: 'bool', defaultValue: false, label: 'Fetch wait forever by default', description: 'Default wait posture for a result read that does not say.', consultedBy: FETCH_ROUTES }),
  fieldSpec('fetch', 'force_wait_forever', { kind: 'optionalBool', defaultValue: null, profileAuthorable: false, label: 'Force fetch wait forever', description: 'Require or forbid unlimited waiting for result reads and collect_batch.', consultedBy: ['fetch_result', 'raw_fetch', 'collect_batch'] }),
  fieldSpec('fetch', 'default_auto_continue_on_incomplete', { kind: 'bool', defaultValue: false, deprecated: true, label: 'Fetch auto-continue default', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
  fieldSpec('fetch', 'force_auto_continue_on_incomplete', { kind: 'optionalBool', defaultValue: null, deprecated: true, profileAuthorable: false, label: 'Force fetch auto-continue', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
  fieldSpec('fetch', 'max_auto_continue_attempts', { kind: 'int', defaultValue: 10, min: 1, max: 10, deprecated: true, label: 'Fetch auto-continue attempts', description: DEPRECATED_AUTO_CONTINUE_NOTE, consultedBy: [] }),
]

export const AI_NETWORK_ACTIVE_FIELDS = AI_NETWORK_CONFIG_FIELDS.filter((spec) => !spec.deprecated)
export const AI_NETWORK_DEPRECATED_FIELDS = AI_NETWORK_CONFIG_FIELDS.filter((spec) => spec.deprecated)

const FIELD_BY_ID = new Map(AI_NETWORK_CONFIG_FIELDS.map((spec) => [spec.id, spec]))

export function getAINetworkFieldSpec(id: string): AINetworkFieldSpec {
  const spec = FIELD_BY_ID.get(id)
  if (!spec) throw new Error(`Unknown AI_NETWORK_CONFIG field: ${id}`)
  return spec
}

/** "Consulted by: ..." sentence for an English-only surface. */
export function describeAINetworkFieldScope(spec: AINetworkFieldSpec): string {
  if (spec.deprecated) return 'No route uses it.'
  return `Consulted by: ${spec.consultedBy.map((surface) => AI_NETWORK_SURFACE_LABELS[surface]).join('; ')}.`
}

// --- Backend-parity coercion (runtime/common.py, core/common/env_flags.py) ---

const TRUTHY_BOOL_VALUES = new Set(['1', 'true', 'yes', 'y', 'on', 't', 'enabled'])
const FALSE_BOOL_VALUES = new Set(['0', 'false', 'no', 'n', 'off', 'f', 'disabled', ''])
const PYTHON_INT_TEXT = /^[+-]?\d+(?:_\d+)*$/

function hasOwn(source: ConfigRecord, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(source, key)
}

/** source.get(key, fallback) */
function getOr(source: ConfigRecord, key: string, fallback: unknown): unknown {
  return hasOwn(source, key) ? source[key] : fallback
}

/** env_flags.coerce_bool_value */
function coerceBoolValue(value: unknown, defaultValue: boolean): boolean {
  if (typeof value === 'boolean') return value
  if (value === null || value === undefined) return defaultValue
  if (typeof value === 'number') return value !== 0
  if (typeof value === 'object') return defaultValue // Python str(list/dict) is never a flag word
  const normalized = String(value).trim().toLowerCase()
  if (TRUTHY_BOOL_VALUES.has(normalized)) return true
  if (FALSE_BOOL_VALUES.has(normalized)) return false
  return defaultValue
}

/** runtime/common.coerce_optional_bool */
function coerceOptionalBool(value: unknown): OptionalBool {
  if (value === null || value === undefined || value === '') return null
  return coerceBoolValue(value, false)
}

/** Python int(value) or null when it raises TypeError/ValueError. */
function pythonInt(value: unknown): number | null {
  if (typeof value === 'boolean') return value ? 1 : 0
  if (typeof value === 'number') return Number.isFinite(value) ? Math.trunc(value) : null
  if (typeof value === 'string') {
    const text = value.trim()
    if (!PYTHON_INT_TEXT.test(text)) return null
    return Number.parseInt(text.replace(/_/g, ''), 10)
  }
  return null
}

/** runtime/common.coerce_int */
function coerceInt(value: unknown, defaultValue: number, min: number, max: number): number {
  const parsed = pythonInt(value) ?? defaultValue
  return Math.max(min, Math.min(parsed, max))
}

/** runtime/common.coerce_enum_value */
function coerceEnumValue(value: unknown, allowed: readonly string[], defaultValue: string | null): string | null {
  if (value === null || value === undefined || value === '') return defaultValue
  if (typeof value === 'object') return defaultValue
  const text = String(value).trim().toLowerCase()
  return allowed.includes(text) ? text : defaultValue
}

/** runtime/common.coerce_str_list (split_strings=False: a string is one item) */
function coerceStrList(value: unknown): string[] {
  const rawItems = typeof value === 'string' ? [value] : Array.isArray(value) ? value : []
  const normalized: string[] = []
  for (const item of rawItems) {
    if (typeof item !== 'string') continue
    const text = item.trim()
    if (!text || normalized.includes(text)) continue
    normalized.push(text)
  }
  return normalized
}

/** runtime/common.coerce_enum_list */
function coerceEnumList(value: unknown, allowed: readonly string[], defaultValue: readonly string[]): string[] {
  const rawItems = value === null || value === undefined ? [...defaultValue] : coerceStrList(value)
  const normalized: string[] = []
  for (const item of rawItems) {
    const text = item.trim().toLowerCase()
    if (!allowed.includes(text) || normalized.includes(text)) continue
    normalized.push(text)
  }
  return normalized
}

/** core/common.normalize_action_policies */
function normalizeDangerousActions(value: ConfigRecord): Record<string, AINetworkPolicyValue> {
  const normalized: Record<string, AINetworkPolicyValue> = {}
  for (const [rawKey, rawPolicy] of Object.entries(value)) {
    const action = rawKey.trim()
    if (!action) continue
    const policy = typeof rawPolicy === 'object' && rawPolicy !== null
      ? ''
      : String(rawPolicy).trim().toLowerCase()
    normalized[action] = (VALID_POLICY_VALUES as readonly string[]).includes(policy)
      ? policy as AINetworkPolicyValue
      : 'ask'
  }
  for (const [action, policy] of Object.entries(DEFAULT_AI_NETWORK_DANGEROUS_ACTIONS)) {
    if (!(action in normalized)) normalized[action] = policy
  }
  return normalized
}

export class AINetworkConfigInvalidError extends Error {
  constructor(message = 'AI_NETWORK_CONFIG must be a JSON object whose sections are objects.') {
    super(message)
    this.name = 'AINetworkConfigInvalidError'
  }
}

function requireSection(value: unknown): ConfigRecord {
  const section = readConfigSection(value)
  if (section === null) throw new AINetworkConfigInvalidError()
  return section
}

function normalizeFieldValue(spec: AINetworkFieldSpec, source: ConfigRecord, resolved: Map<string, unknown>): unknown {
  const key = spec.path[1]
  const fallbackKey = spec.aliases?.find((alias) => hasOwn(source, alias))
  const valueOrDefault = getOr(source, key, fallbackKey ? source[fallbackKey] : spec.defaultValue)
  const allowedList = spec.allowedListField ? resolved.get(spec.allowedListField) as string[] : null
  switch (spec.kind) {
    case 'bool':
      return coerceBoolValue(valueOrDefault, spec.defaultValue as boolean)
    case 'optionalBool':
      return coerceOptionalBool(source[key])
    case 'int': {
      const max = spec.maxFromField ? resolved.get(spec.maxFromField) as number : spec.max as number
      return coerceInt(valueOrDefault, spec.defaultValue as number, spec.min as number, max)
    }
    case 'enum': {
      const value = coerceEnumValue(valueOrDefault, spec.options || [], spec.defaultValue as string) || spec.defaultValue as string
      if (allowedList && allowedList.length > 0 && !allowedList.includes(value)) return allowedList[0]
      return value
    }
    case 'optionalEnum': {
      const value = coerceEnumValue(source[key], spec.options || [], null)
      if (value !== null && allowedList && allowedList.length > 0 && !allowedList.includes(value)) return null
      return value
    }
    case 'enumList':
      return coerceEnumList(source[key], spec.options || [], spec.defaultValue as string[])
    case 'stringList':
      return coerceStrList(source[key])
  }
}

function normalizeSection(section: AINetworkSection, value: unknown): Record<string, unknown> {
  const source = requireSection(value)
  const resolved = new Map<string, unknown>()
  const normalized: Record<string, unknown> = {}
  for (const spec of AI_NETWORK_ACTIVE_FIELDS) {
    if (spec.path[0] !== section) continue
    const fieldValue = normalizeFieldValue(spec, source, resolved)
    resolved.set(spec.id, fieldValue)
    normalized[spec.path[1]] = fieldValue
  }
  return normalized
}

/**
 * runtime/ai_network.parse_ai_network_config for an already-parsed stored
 * object (null/absent -> defaults). Throws AINetworkConfigInvalidError where
 * the backend raises RuntimePolicyConfigError.
 */
export function normalizeAINetworkConfig(value: unknown): AINetworkConfigContract {
  const source = value === null || value === undefined ? {} : requireSection(value)
  return {
    enabled: coerceBoolValue(getOr(source, 'enabled', true), true),
    dangerous_actions: normalizeDangerousActions(requireSection(source.dangerous_actions)),
    scan: normalizeSection('scan', source.scan) as unknown as AINetworkScanConfigContract,
    delegation: normalizeSection('delegation', source.delegation) as unknown as AINetworkDelegationConfigContract,
    fetch: normalizeSection('fetch', source.fetch) as unknown as AINetworkFetchConfigContract,
  }
}

export function defaultAINetworkConfig(): AINetworkConfigContract {
  return normalizeAINetworkConfig(null)
}

export const DEFAULT_AI_NETWORK_CONFIG: AINetworkConfigContract = defaultAINetworkConfig()

export const AI_NETWORK_SECTION_KEYS = ['dangerous_actions', ...AI_NETWORK_SECTIONS] as const

/** How AI_NETWORK_CONFIG is read from user env (store) or from text (tests, vectors). */
export const AI_NETWORK_SNAPSHOT_OPTIONS: ConfigEnvSnapshotOptions = { sectionKeys: AI_NETWORK_SECTION_KEYS }

export interface AINetworkConfigSnapshot {
  status: ConfigEnvSnapshotStatus
  raw: ConfigRecord | null
  /** What the runtime enforces; null when the stored value cannot be read. */
  config: AINetworkConfigContract | null
}

/**
 * The one stored-value -> snapshot step, shared by the panel load
 * (aiNetworkConfigStore.loadAINetworkConfigSnapshot) and the parity vectors.
 * Invalid values never become defaults (the backend fails closed).
 */
export function aiNetworkConfigSnapshotFromEnv(snapshot: ConfigEnvSnapshot): AINetworkConfigSnapshot {
  if (snapshot.status !== 'ok' && snapshot.status !== 'absent') return { ...snapshot, config: null }
  try {
    return { ...snapshot, config: normalizeAINetworkConfig(snapshot.raw) }
  } catch (error) {
    if (error instanceof AINetworkConfigInvalidError) return { status: 'invalid', raw: null, config: null }
    throw error
  }
}

/** Stored text -> snapshot. */
export function parseAINetworkConfigSnapshot(text: string | null | undefined): AINetworkConfigSnapshot {
  return aiNetworkConfigSnapshotFromEnv(readConfigEnvText(text, AI_NETWORK_SNAPSHOT_OPTIONS))
}

/** Every editable leaf path of the global panel (dangerous_actions keys + active fields). */
export function aiNetworkEditableLeafPaths(config: AINetworkConfigContract): ConfigLeafPath[] {
  const policyKeys = new Set<string>([...AI_NETWORK_ACTION_KEYS, ...Object.keys(config.dangerous_actions)])
  return [
    ['enabled'],
    ...[...policyKeys].map((action) => ['dangerous_actions', action] as const),
    ...AI_NETWORK_ACTIVE_FIELDS.map((spec) => spec.path),
  ]
}

function enumListSpec(path: ConfigLeafPath): AINetworkFieldSpec | undefined {
  const spec = path.length === 2 ? FIELD_BY_ID.get(`${path[0]}.${path[1]}`) : undefined
  return spec && spec.kind === 'enumList' && spec.options ? spec : undefined
}

/**
 * Leaf equality for the partial-save diff. An allow-list edited through
 * checkboxes is compared as a set: turning a mode off and on again is no
 * change, even though the list order moved.
 */
export function sameAINetworkLeafValue(path: ConfigLeafPath, before: unknown, after: unknown): boolean {
  if (enumListSpec(path) && Array.isArray(before) && Array.isArray(after)) {
    const left = new Set(before.map((item) => JSON.stringify(item)))
    const right = new Set(after.map((item) => JSON.stringify(item)))
    return left.size === right.size && [...left].every((item) => right.has(item))
  }
  return sameConfigLeafValue(before, after)
}

/**
 * Checkbox toggle for an allow-list. Removing keeps the order of the rest;
 * adding puts the value at its registry position among the checked ones, so
 * off-then-on restores the default order (the runtime falls back to the first
 * allowed mode, so order is not cosmetic).
 */
export function toggleAINetworkListValue<T extends string>(values: readonly T[], value: T, options: readonly T[]): T[] {
  if (values.includes(value)) return values.filter((item) => item !== value)
  const rank = options.indexOf(value)
  const insertAt = values.findIndex((item) => {
    const itemRank = options.indexOf(item)
    return itemRank !== -1 && itemRank > rank
  })
  return insertAt === -1 ? [...values, value] : [...values.slice(0, insertAt), value, ...values.slice(insertAt)]
}

/**
 * Keep enum values stored by a newer backend that this Studio does not know
 * when a list is re-written (e.g. a future scan mode survives a toggle).
 */
export function mergeAINetworkEnumList(path: ConfigLeafPath, stored: unknown, next: unknown[]): unknown[] {
  const spec = enumListSpec(path)
  if (!spec) return next
  const storedItems = typeof stored === 'string' ? [stored] : Array.isArray(stored) ? stored : []
  const unknownStored = storedItems.filter(
    (item): item is string => typeof item === 'string'
      && item.trim() !== ''
      && !spec.options?.includes(item.trim().toLowerCase()),
  )
  return [...next, ...unknownStored.filter((item) => !next.includes(item))]
}

/** Deprecated leaves that are present in the stored object (shown read-only with a clear action). */
export function storedDeprecatedAINetworkFields(raw: ConfigRecord | null): Array<{ spec: AINetworkFieldSpec; value: unknown }> {
  if (!raw) return []
  const found: Array<{ spec: AINetworkFieldSpec; value: unknown }> = []
  for (const spec of AI_NETWORK_DEPRECATED_FIELDS) {
    const section = readConfigSection(raw[spec.path[0]])
    if (section && isConfigRecord(section) && hasOwn(section, spec.path[1])) {
      found.push({ spec, value: section[spec.path[1]] })
    }
  }
  return found
}

export function stringifyPrefixList(values: string[]): string {
  return values.join('\n')
}

/** Input-box parser: one prefix per line or comma. Stored text values are never split. */
export function parsePrefixList(value: string): string[] {
  const normalized: string[] = []
  for (const item of value.split(/\r?\n|,/)) {
    const text = item.trim()
    if (!text || normalized.includes(text)) continue
    normalized.push(text)
  }
  return normalized
}

export const AI_NETWORK_SCAN_MODES = [...VALID_SCAN_MODES]
export const AI_NETWORK_FIELDS = [...VALID_AI_FIELDS]
export const AI_NETWORK_EXECUTION_MODES = [...VALID_EXECUTION_MODES]
export const AI_NETWORK_ATTACHMENT_MODES = [...VALID_ATTACHMENT_MODES]
export const AI_NETWORK_POLICY_VALUES = [...VALID_POLICY_VALUES]
