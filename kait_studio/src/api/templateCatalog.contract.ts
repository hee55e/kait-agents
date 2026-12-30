// ==================== Template Catalog Types ====================
// Frontend mirror of kait_os_main/schemas/template_catalog.py.
// Template Catalog is a reuse/discovery layer, not a runtime owner.

export type TemplateScope = 'system' | 'custom'
export type TemplateCatalogScopeFilter = TemplateScope | 'all'
export type TemplateStatus = 'active' | 'archived' | 'deprecated'

export type TemplateFamily =
  | 'ai_blueprint'
  | 'ai_profile'
  | 'context_filter_combo'
  | 'tool_combo'
  | 'llm_config'
  | 'corpus_bundle'
  | 'trigger'

export type TemplateMaterializationMode = 'replace' | 'merge' | 'instantiate'

export type TemplateResolveTargetType =
  | 'processor_unit'
  | 'llm_node'
  | 'ai_instance'
  | 'trigger_definition'
  | 'corpus_selection'

export type TemplateMaterializeTargetType = 'processor_unit' | 'ai_instance'

export interface TemplateCatalogSource {
  kind: 'system_manifest' | 'custom_db' | 'legacy_ai_template' | 'legacy_user_tool_template' | (string & {})
  ref: string
}

export interface TemplateCatalogMaterialization {
  applies_to: string[]
  mode: TemplateMaterializationMode
}

export interface TemplateCatalogEntry {
  template_id: string
  scope: TemplateScope
  family: TemplateFamily
  name: string
  slug: string
  description?: string | null
  category: string
  tags: string[]
  status: TemplateStatus
  payload_schema_version: number
  payload: Record<string, unknown>
  source: TemplateCatalogSource
  materialization: TemplateCatalogMaterialization
  created_at?: string | null
  updated_at?: string | null
}

export interface TemplateCatalogListResponse {
  templates: TemplateCatalogEntry[]
  total: number
}

export interface TemplateCatalogListParams {
  scope?: TemplateCatalogScopeFilter
  family?: TemplateFamily | null
  status?: TemplateStatus | 'all' | null
  q?: string | null
}

export interface TemplateResolveRequest {
  template_id: string
  target_type: TemplateResolveTargetType
}

export interface TemplateResolveResponse {
  template_id: string
  family: TemplateFamily
  target_type: TemplateResolveTargetType
  resolved: boolean
  patch_preview: Record<string, unknown>
  warnings: string[]
}

export interface CustomTemplateCreate {
  family: TemplateFamily
  slug: string
  name: string
  description?: string | null
  category?: string
  tags?: string[]
  status?: TemplateStatus
  payload_schema_version?: number
  payload?: Record<string, unknown>
  source_kind?: string | null
  source_ref?: string | null
}

export interface CustomTemplateUpdate {
  slug?: string
  name?: string
  description?: string | null
  category?: string
  tags?: string[]
  status?: TemplateStatus
  payload_schema_version?: number
  payload?: Record<string, unknown>
}

export interface CustomTemplateRecord extends CustomTemplateCreate {
  template_id: string
  user_id: string
  created_at: string
  updated_at: string
  category: string
  tags: string[]
  status: TemplateStatus
  payload_schema_version: number
  payload: Record<string, unknown>
}

export interface TemplateForkRequest {
  slug: string
  name: string
  description?: string | null
  category?: string | null
  tags?: string[] | null
}

export interface TemplateCaptureAIStateRequest {
  slug?: string | null
  name?: string | null
  description?: string | null
  category?: string | null
  tags?: string[] | null
  include_system_tools?: boolean
  include_profile_image?: boolean
}

export interface TemplateMaterializeRequest {
  template_id: string
  target_type: TemplateMaterializeTargetType
  target_id?: string | null
  trigger_id?: string | null
  new_name?: string | null
  skip_existing?: boolean
}

export interface TemplateMaterializeResponse {
  template_id: string
  family: TemplateFamily
  target_type: TemplateMaterializeTargetType
  target_id: string
  applied_fields: string[]
  patch_preview: Record<string, unknown>
  warnings: string[]
  persisted: boolean
}

export interface TemplatePromoteSystemRequest {
  slug?: string | null
  name?: string | null
  description?: string | null
  category?: string | null
  tags?: string[] | null
  overwrite?: boolean
}

export interface TemplatePromoteSystemResponse {
  template_id: string
  family: TemplateFamily
  slug: string
  path: string
  promoted: boolean
  entry: TemplateCatalogEntry
}
