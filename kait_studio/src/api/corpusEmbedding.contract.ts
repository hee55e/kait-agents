export interface CorpusEmbeddingModelInfo {
  id: string
  dimensions?: number | null
  max_input_tokens?: number | null
  supports: string[]
}

export interface CorpusEmbeddingProviderInfo {
  id: string
  display_name: string
  description?: string | null
  operational_status: string
  ready: boolean
  readiness_reason?: string | null
  models: CorpusEmbeddingModelInfo[]
}

export interface CorpusEmbeddingRuntimeResponse {
  scope: 'process'
  read_only: true
  settings_source: 'process_config'
  effective_source: 'process_config' | 'initialized_vector_service'
  provider: string
  model: string
  dimensions?: number | null
  batch_size: number
  memory_enabled: boolean
  ready: boolean
  readiness_reason?: string | null
  providers: CorpusEmbeddingProviderInfo[]
  applies_to_new_embeddings: boolean
  automatic_reindex: boolean
  existing_vectors_migrated: boolean
}

export interface RagScopeRuntime {
  scope: 'corpus' | 'session' | 'repo'
  axis: 'process' | 'ai' | 'user'
  label: string
  collection: string
  write_enabled: boolean
  search_enabled: boolean
  vector_count: number
  ready: boolean
  readiness_reason?: string | null
  unit: string
  source_count?: number | null
  source_detail?: string | null
  /** The identity this scope actually resolves to, not the process default. */
  effective_provider?: string | null
  effective_model?: string | null
  effective_dimensions?: number | null
  /** True when this row's identity comes from a stored override. */
  identity_overridden?: boolean
  /**
   * Whether this row can be written from the processor being viewed. The session
   * scope is partitioned per AI instance, so a processor that belongs to no graph
   * shows the global row read-only rather than offering a switch that would fail.
   */
  editable?: boolean
  edit_blocked_reason?: string | null
}

export interface RagScopesRuntimeResponse {
  read_only: true
  provider: string
  model: string
  dimensions?: number | null
  ready: boolean
  readiness_reason?: string | null
  scopes: RagScopeRuntime[]
}

/**
 * A partial update to one RAG scope's settings.
 *
 * Omitted fields are left alone. `clear_*` flags are how an override is removed
 * and inheritance restored, because `undefined` cannot express "delete this" —
 * the same distinction the store keeps between NULL (inherit) and false (off).
 */
export interface RagScopeSettingUpdate {
  write_enabled?: boolean
  search_enabled?: boolean
  embedding_provider?: string
  embedding_model?: string
  embedding_dimension?: number
  settings?: Record<string, unknown>
  clear_write_enabled?: boolean
  clear_search_enabled?: boolean
  clear_identity?: boolean
  clear_settings?: boolean
}

export interface CorpusAutoIndexResponse {
  enabled: boolean
  source: 'processor_config' | 'default'
  default_enabled: boolean
}
