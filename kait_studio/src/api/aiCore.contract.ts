export type { AiVisualIdentity, AiVisualIdentityArchetype, AiVisualIdentityAura, AiVisualIdentityClickRippleStyle, AiVisualIdentityCursor, AiVisualIdentityElement, AiVisualIdentityFingerprint, AiVisualIdentityLabelMode, AiVisualIdentityPalette, AiVisualIdentityRarity, AiVisualIdentitySource, AiVisualIdentityTrailStyle, AiVisualIdentityTraits, AiVisualIdentityVersion } from './aiVisualIdentity.contract'
export type { AiMotionAvatar } from './aiMotionAvatar.contract'
import type { AiVisualIdentity } from './aiVisualIdentity.contract'
import type { AiMotionAvatar } from './aiMotionAvatar.contract'
// ==================== AI Instance Types ====================
export interface AIInstance {
  id?: string
  ai_instance_id?: string
  name: string
  description?: string
  purpose?: string | null
  is_active?: boolean
  profile_image_url?: string | null
  profile_image_urls?: string[] | null
  motion_avatar?: AiMotionAvatar | null
  user_id?: string
  category?: string
  is_favorite?: boolean
  tags?: string[]
  cognitive_pipeline?: Record<string, unknown>
  created_at?: string
  updated_at?: string
  triggers?: unknown[]
  connectors?: unknown[]
  visual_identity?: AiVisualIdentity | null
  [key: string]: unknown
}

export interface PipelineGraph {
  nodes: Record<string, GraphNode>
  edges: GraphEdge[]
  entry_node_id: string
}

export interface GraphNode {
  id: string
  type: string
  label?: string
  position?: { x: number; y: number }
  data?: Record<string, unknown>
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  type?: string
  data?: Record<string, unknown>
}

export interface CreateAIInstanceData {
  name: string
  description?: string
  purpose?: string | null
  category?: string
  cognitive_pipeline?: PipelineGraph

  profile_image_url?: string | null
  profile_image_urls?: string[] | null
  motion_avatar?: AiMotionAvatar | null
  is_active?: boolean
}

export interface UpdateAIInstanceData {
  name?: string
  description?: string
  purpose?: string | null
  category?: string
  motion_avatar?: AiMotionAvatar | null

  profile_image_url?: string | null
  profile_image_urls?: string[] | null
  is_active?: boolean
}

// ==================== AI Export/Import Types ====================
export interface ExportedProcessorUnit {
  original_id?: string
  name: string
  description?: string
  processor_type: string
  config: Record<string, unknown>
  perception_config?: Record<string, unknown>
  perception_pipeline: string[]
  allowed_tools: string[]
  exclude_from_final_context: boolean
  category: string
}

export interface ExportedContextFilter {
  original_id?: string
  name: string
  description?: string
  filter_type: string
  config: Record<string, unknown>
}

export interface ExportedTool {
  tool_name: string
  is_user_tool: boolean
  manual?: Record<string, unknown>
}

export interface ExportedCorpusImprint {
  original_id?: string | null
  original_processor_id: string
  imprint_type: string
  name: string
  content?: string | null
  imprint_metadata: Record<string, unknown>
  is_on: boolean
  node_type?: string | null
  visual_x?: number | null
  visual_y?: number | null
  embed_enabled: boolean
  embed_inherited: boolean
}

export interface ExportedCorpusEdge {
  original_id?: string | null
  original_processor_id: string
  source_original_id: string
  target_original_id: string
  relation_type: string
  provenance: 'manual' | 'wikilink' | 'hierarchy' | 'mined'
  weight: number
  is_directed: boolean
}

export interface ExportedAIInstance {
  original_id?: string
  name: string
  description?: string
  purpose?: string | null
  profile_image_url?: string | null
  profile_image_urls?: string[] | null
  motion_avatar?: AiMotionAvatar | null
  tags: string[]
  category: string
  cognitive_pipeline?: Record<string, unknown>
}

export interface ConnectorProfilePortabilityMarker {
  state: 'excluded_separate_asset'
  portable_via: 'connector_profile_export_import'
  includes_profile_entries: false
  includes_local_profile_or_revision_identity: false
  includes_ai_assignment: false
  includes_connection_bindings: false
  includes_use_site_overrides: false
}

export interface ExportMetadata {
  source_system: string
  source_version?: string
  checksum?: string
  required_processor_types: string[]
  required_filter_types: string[]
  required_tools: string[]
  corpus_imprint_count?: number
  corpus_edge_count?: number
  connector_profile_portability: ConnectorProfilePortabilityMarker
}

export interface AIExportData {
  export_version: string
  exported_at: string
  ai_instance: ExportedAIInstance
  processors: ExportedProcessorUnit[]
  filters: ExportedContextFilter[]
  tools: ExportedTool[]
  corpus_imprints?: ExportedCorpusImprint[]
  corpus_edges?: ExportedCorpusEdge[]
  metadata: ExportMetadata
}

export interface AIImportRequest {
  export_data: AIExportData
  new_name?: string
  import_processors?: boolean
  import_filters?: boolean
  import_user_tools?: boolean
  skip_existing?: boolean
}

export interface AIImportResult {
  success: boolean
  ai_instance_id?: string
  processors_created: number
  processors_skipped: number
  filters_created: number
  filters_skipped: number
  tools_created: number
  tools_skipped: number
  corpus_imprints_created?: number
  corpus_edges_created?: number

  connector_profile_portability: ConnectorProfilePortabilityMarker
  id_mapping: Record<string, string>
  warnings: string[]
  errors: string[]
}

export interface AIExportValidationResult {
  is_valid: boolean
  version_compatible: boolean
  missing_processor_types: string[]
  missing_filter_types: string[]
  missing_tools: string[]
  warnings: string[]
}

// ==================== Processor Types ====================
export interface ProcessorUnit {
  id?: string
  processor_id?: string
  name: string
  processor_type: string
  category?: string
  config?: Record<string, unknown>
  perception_pipeline?: string[]
  perception_config?: Record<string, unknown>
  allowed_tools?: string[]
  exclude_from_final_context?: boolean
  user_id?: string
  description?: string
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface CreateProcessorData {
  name: string
  processor_type: string
  config: Record<string, unknown>
  category?: string
  perception_pipeline?: string[]
  allowed_tools?: string[]
}

export interface UpdateProcessorData {
  name?: string
  description?: string
  category?: string
  config?: Record<string, unknown>
  perception_pipeline?: string[]
  allowed_tools?: string[]
}

/** Overrides for an independent Processor copy; omitted fields keep the source values. */
export interface DuplicateProcessorData {
  name?: string
  description?: string
}

export interface ProcessorTypeInfo {
  type: string       // Studio/runtime canonical processor identity used by editor matching
  type_name: string  // Backend taxonomy / catalog name (may differ from persisted processor_type)
  label: string      // Legacy support (to be removed)
  display_name: string // Backend display label
  description?: string
  category: string
  icon?: string
  color?: string
  [key: string]: unknown
}

export interface ProcessorManifest {
  type: string        // Studio/runtime canonical processor identity
  type_name: string   // Backend taxonomy / manifest key
  label: string       // Legacy
  display_name: string // Backend display label
  description?: string
  category: string
  config_schema?: Record<string, unknown>
  input_schema?: Record<string, unknown>
  output_schema?: Record<string, unknown>
  capabilities?: Record<string, unknown>
  security?: Record<string, unknown>
  [key: string]: unknown
}


export type {
  AvailableSkill,
  AvailableSkillCategoryGroup,
  AvailableSkillListResponse,
  CreateUserSkillData,
  ProcessorSkillBindingResponse,
  ProcessorSkillBulkBindingMode,
  ProcessorSkillBulkBindingResponse,
  ProcessorSkillProfileConfig,
  SkillExecutionMode,
  SkillFrontmatterContract,
  SkillSourceKind,
  UpdateUserSkillData,
  UserSkill,
  UserSkillListResponse,
} from './skills.contract'

// ==================== Tool Types ====================
export interface UTCPTool {
  name: string
  description?: string
  display_name?: string
  tool_provider?: {
    provider_type?: string
    config?: Record<string, unknown>
    [key: string]: unknown
  }
  inputs?: {
    type?: string
    properties?: Record<string, unknown>
    required?: string[]
    [key: string]: unknown
  }
  outputs?: {
    type?: string
    properties?: Record<string, unknown>
    [key: string]: unknown
  }
  category?: string
  subcategory?: string
  category_path?: string
  icon_url?: string
  metadata?: Record<string, unknown>
  tags?: string[]
  [key: string]: unknown
}

export interface UTCPToolCategorySummary {
  id: string
  name: string
  count: number
  icon_url?: string
}

export interface UTCPToolCategoryTreeNode {
  id: string
  name: string
  label: string
  path: string
  depth: number
  parent_path?: string | null
  direct_count: number
  total_count: number
  icon_url?: string
  children: UTCPToolCategoryTreeNode[]
}

export type ToolSlotMode = 'default' | 'template' | 'off'

export interface ToolSlotConfig {
  mode?: ToolSlotMode
  template_id?: string
  style_preset_id?: string
}

export interface ToolSlotConfigMap {
  tool_call?: ToolSlotConfig
  skeleton?: ToolSlotConfig
  tool_output?: ToolSlotConfig
}

export interface UserTool {
  id?: string
  tool_id: string  // Backend ID (UUID)
  name: string
  display_name?: string
  description?: string
  definition?: UTCPTool
  category?: string
  subcategory?: string
  category_path?: string
  is_active?: boolean
  owner_id?: string
  created_at?: string
  updated_at?: string
  tags?: string[]
  slot_config?: ToolSlotConfigMap
  [key: string]: unknown
}

export interface UserToolListResponse {
  tools: UserTool[]
  total: number
}

export interface CreateUserToolData {
  name: string
  definition: UTCPTool
  category?: string
  is_active?: boolean
  slot_config?: ToolSlotConfigMap
}

export interface UpdateUserToolData {
  name?: string
  definition?: UTCPTool
  category?: string
  is_active?: boolean
  slot_config?: ToolSlotConfigMap
}

export interface UserToolTemplate {
  template_id: string
  name: string
  category: string
  description?: string | null
  tool_names: string[]
  is_active?: boolean
  created_at?: string | null
  updated_at?: string | null
  scope?: 'system' | 'custom'
  family?: 'tool_combo'
  status?: 'active' | 'archived' | 'deprecated'
  source_kind?: string
  source_ref?: string
  payload_schema_version?: number
  payload?: Record<string, unknown>
}

export interface UserToolTemplateListResponse {
  templates: UserToolTemplate[]
  total: number
}

export interface CreateUserToolTemplateData {
  name: string
  category?: string
  description?: string
  tool_names: string[]
}

export interface UpdateUserToolTemplateData {
  name?: string
  category?: string
  description?: string
  tool_names?: string[]
  is_active?: boolean
}

export interface UserToolTemplateResolveResult {
  template_id: string
  resolved_tool_names: string[]
  missing_tool_names: string[]
  available_count: number
  missing_count: number
}

export interface ToolValidationResult {
  is_valid: boolean
  errors: string[]
  warnings: string[]
}

export interface ToolTestResult {
  success: boolean
  output?: unknown
  error?: string
  execution_time_ms?: number
}

export interface GenerateToolResponse {
  success: boolean
  source_type: string
  utcp_manual: UTCPTool
  detected_env_keys: string[]
  errors: string[]
  warnings: string[]
}

export interface ToolExecuteResult {
  success: boolean
  output?: unknown
  error?: string
}

// ==================== Filter Types ====================
export interface ContextFilter {
  filter_id: string
  user_id?: string | null
  name: string
  description?: string | null
  filter_type: string
  config: Record<string, unknown>
  // base/custom/sandbox/plugin 구분 (grouped endpoint에서 주로 제공)
  filter_variant?: 'base' | 'custom' | 'sandbox' | 'plugin' | 'unknown' | string
  // system(user_id=null) / user(user-owned)
  filter_scope?: 'system' | 'user' | string
  is_system_filter?: boolean
  is_custom_filter?: boolean
  // Enriched fields from 'grouped' endpoint
  output_type?: string
  entry_point?: string
  class_name?: string
  dependencies?: string[]
  manifest?: Record<string, unknown>
}

export type ContextFilterLaneKey =
  | 'system_prompt_parts'
  | 'history_parts'
  | 'pre_input_context_parts'
  | 'user_prompt_parts'
  | 'late_context_parts'

export type GroupedFilters = Record<ContextFilterLaneKey, ContextFilter[]> &
  Record<string, ContextFilter[]>
