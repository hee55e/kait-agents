export const MAX_TOOL_RECURSION_ITERATIONS = 10_000

export function resolveEffectiveToolIterationLimit(value: number | null | undefined): number {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return MAX_TOOL_RECURSION_ITERATIONS
  }
  const parsed = Math.trunc(value)
  if (parsed <= 0) return MAX_TOOL_RECURSION_ITERATIONS
  return Math.min(parsed, MAX_TOOL_RECURSION_ITERATIONS)
}

// ==================== Executor Config Types ====================
export interface ExecutorConfig {
  config_id: string
  user_id: string
  max_iterations?: number
  max_recursive_iterations?: number
  max_self_invokes?: number
  max_message_preview_length?: number
  max_log_summary_length?: number
  max_tool_result_length?: number
  tool_execution_timeout?: number
  llm_request_timeout?: number
  streaming_chunk_size?: number
  streaming_enabled?: boolean
  debug_messages?: boolean
  debug_tool_calls?: boolean
  debug_execution_logs?: boolean
  persist_attachments?: boolean
  save_parsed_to_history?: boolean
  custom_settings?: Record<string, unknown>
  created_at: string
  updated_at?: string
}

export interface CanvasWorkspaceStateResponse {
  state: Record<string, unknown> | null
  updated_at?: string | null
  ignored_stale?: boolean
}

export interface AttachmentParsingConfig {
  enabled: boolean
  max_file_size?: number
  allowed_types?: string[]
}

export interface ExecutorCustomSettingField<TDefault> {
  type: string
  default: TDefault
  description?: string
  path?: string
  unit?: string
  editable?: boolean
  read_only?: boolean
  min?: number
  max?: number
}

export interface LongInputExternalizationSchema {
  enabled: ExecutorCustomSettingField<boolean>
  threshold_bytes: ExecutorCustomSettingField<number>
  hard_cap_bytes: ExecutorCustomSettingField<number>
  projection_head_chars: ExecutorCustomSettingField<number>
  projection_tail_chars: ExecutorCustomSettingField<number>
}

export interface ExecutorCustomSettingsSchema {
  hitl?: {
    timeout_seconds?: ExecutorCustomSettingField<number | null>
  }
  long_input_externalization?: LongInputExternalizationSchema
  [key: string]: unknown
}

export interface ExecutorDefaults {
  max_iterations: number
  max_recursive_iterations: number
  max_self_invokes: number
  max_message_preview_length: number
  max_log_summary_length: number
  max_tool_result_length: number
  tool_execution_timeout: number
  llm_request_timeout: number
  streaming_chunk_size: number
  streaming_enabled: boolean
  debug_messages: boolean
  debug_tool_calls: boolean
  debug_execution_logs: boolean
  limits: Record<string, { min: number; max: number | null; unlimited_value?: number; effective_cap?: number; zero_behavior?: string }>
  custom_settings_schema?: ExecutorCustomSettingsSchema
}


export type ToolAuthorizationEffect = 'allow' | 'ask' | 'deny'

export interface ToolAuthorizationRule {
  connector_instance_id?: string
  tool_name?: string
  action?: string
  effect: ToolAuthorizationEffect
}

export interface ToolAuthorizationDocument {
  schema: 'kait.tool-authorization.v1'
  schema_version: 1
  revision: number
  baseline: ToolAuthorizationEffect
  rules: ToolAuthorizationRule[]
  digest: string
  updated_at: string | null
  updated_by_user_id: string | null
}

export interface ToolAuthorizationDocumentResponse {
  document: ToolAuthorizationDocument
}

export interface ToolAuthorizationUpdateRequest {
  expected_revision: number
  baseline: ToolAuthorizationEffect
  rules: ToolAuthorizationRule[]
}

export interface ToolAuthorizationEffectiveRequest {
  connector_instance_id?: string
  tool_name: string
  action?: string
}

/** Another name of the same capability (backend tools/tool_aliases.py pairs). */
export interface ToolAuthorizationEquivalentTarget {
  tool_name: string
  action: string | null
}

/** An ask/deny rule found on an equivalent name. It can only tighten, never grant. */
export interface ToolAuthorizationEquivalentRestriction {
  equivalent_target: ToolAuthorizationEquivalentTarget
  effect: ToolAuthorizationEffect
  matched_scope: string
  rule: ToolAuthorizationRule | null
  policy_source: 'user_policy' | 'session_override'
  policy_revision: number
  policy_digest: string
}

export interface ToolAuthorizationEffectiveResponse {
  effect: ToolAuthorizationEffect
  matched_scope: string
  policy_revision: number
  policy_digest: string
  rule: ToolAuthorizationRule | null
  /** Set when a rule on an equivalent name tightened the decision (matched_scope/rule describe that rule). */
  equivalent_target?: ToolAuthorizationEquivalentTarget | null
  equivalent_restrictions?: ToolAuthorizationEquivalentRestriction[]
}

export interface AttachmentTextLimitSchema {
  min: number
  unlimited_value: null
  default: null
  path: string
  description?: string
}

export interface AttachmentSchema {
  version: number
  group: string
  text_limit?: AttachmentTextLimitSchema
  fields: Array<{
    key: string
    type: string
    default: boolean
    label: string
    description: string
    path: string
    field_group?: 'file_attachment' | 'link_input' | string
  }>
}

// ==================== Segment Style Types ====================
export interface StyleVariable {
  name: string
  label: string
  label_en?: string
  type: 'color' | 'slider' | 'select'
  default: string
  fallback?: string
  min?: number
  max?: number
  step?: number
  unit?: string
  options?: Array<{ value: string; label: string }>
}

export interface VariableGroup {
  id: string
  label: string
  label_en?: string
  variables: StyleVariable[]
}

export interface BuiltinPreset {
  id: string
  name: string
  name_en?: string
  description?: string
  variables: Record<string, string>
}

export interface StyleSchema {
  type: string
  variable_groups: VariableGroup[]
  presets: BuiltinPreset[]
  css_template: string
}

export interface SegmentStyle {
  variables: Record<string, string>
  customCss: string
}

export interface UserPreset {
  id: string
  name: string
  segmentType: string
  variables: Record<string, string>
  customCss: string
}

export interface StyleSchemaResponse {
  version: number
  group: string
  types: Record<string, StyleSchema>
}

export interface CurrentStylesResponse {
  segment_styles: Record<string, SegmentStyle>
}

export interface PresetsResponse {
  builtin: Record<string, BuiltinPreset[]>
  user: UserPreset[]
}

export interface CreateStylePresetResponse {
  preset: UserPreset
  presets: UserPreset[]
}

export interface DeleteStylePresetResponse {
  presets: UserPreset[]
}

// ==================== Segment Template Types ====================
export interface SegmentPreferences {
  [typeName: string]: string
}

export interface TemplateOption {
  name: string
  display_name?: string
  description?: string
}

export interface SegmentTypeDefinition {
  name: string
  display_name?: string
  description?: string
  templates: TemplateOption[]
  default_template: string
}

export interface SegmentTemplateSchema {
  types: {
    [typeName: string]: SegmentTypeDefinition
  }
}

export interface CurrentPreferencesResponse {
  segment_templates: SegmentPreferences
}

export interface UpdateResponse {
  segment_templates: SegmentPreferences
}
