export type ConnectorProfileTrackingMode = 'follow_latest' | 'pin_revision'
export type ConnectorProfileScopeType = 'processor' | 'node'

export type ConnectorProfileSparseConfig = Record<string, unknown>

export interface ConnectorProfileEntry {
  configs: Record<string, ConnectorProfileSparseConfig>
}

export type ConnectorProfileEntries = Record<string, ConnectorProfileEntry>

export interface ConnectorProfileCreateRequest {
  name: string
  description?: string | null
  entries: ConnectorProfileEntries
}

export interface ConnectorProfileMetadataUpdateRequest {
  name?: string
  description?: string | null
}

export interface ConnectorProfileRevisionCreateRequest {
  entries: ConnectorProfileEntries
}

export interface ConnectorProfileRevision {
  revision_id: string
  profile_id: string
  revision_number: number
  schema_version: number
  entries: ConnectorProfileEntries
  content_hash: string
  created_at: string
}

export interface ConnectorProfileSummary {
  profile_id: string
  name: string
  description?: string | null
  created_at: string
  updated_at: string
  latest_revision_id?: string | null
  latest_revision_number?: number | null
  latest_content_hash?: string | null
}

export interface ConnectorProfileDetail extends ConnectorProfileSummary {
  revisions: ConnectorProfileRevision[]
}

export interface ConnectorProfileListResponse {
  profiles: ConnectorProfileSummary[]
}

export interface ConnectorProfileCreateResponse {
  profile: ConnectorProfileSummary
  revision: ConnectorProfileRevision
}

export interface ConnectorProfileAssignmentRequest {
  profile_id: string
  tracking_mode: ConnectorProfileTrackingMode
  pinned_revision_id?: string | null
}

export interface ConnectorProfileAssignment {
  assignment_id: string
  user_id: string
  ai_instance_id: string
  profile_id: string
  tracking_mode: ConnectorProfileTrackingMode
  pinned_revision_id?: string | null
  resolved_revision_id?: string | null
  resolved_revision_number?: number | null
  created_at: string
  updated_at: string
}

export interface ConnectorConnectionBindingRequest {
  connector_instance_id: string
}

export interface ConnectorConnectionBinding {
  binding_id: string
  user_id: string
  ai_instance_id: string
  connector_id: string
  connector_instance_id: string
  created_at: string
  updated_at: string
}

export interface ConnectorConnectionBindingListResponse {
  bindings: ConnectorConnectionBinding[]
}

export interface ConnectorUseSiteOverrideUpsertRequest {
  processor_id: string
  scope_type: ConnectorProfileScopeType
  scope_key: string
  connector_id: string
  configs: Record<string, ConnectorProfileSparseConfig>
}

export interface ConnectorUseSiteOverride {
  override_id: string
  user_id: string
  ai_instance_id: string
  processor_id: string
  scope_type: ConnectorProfileScopeType
  scope_key: string
  connector_id: string
  configs: Record<string, ConnectorProfileSparseConfig>
  content_hash: string
  created_at: string
  updated_at: string
}

export interface ConnectorUseSiteOverrideListResponse {
  overrides: ConnectorUseSiteOverride[]
}

export interface ConnectorProfilePortablePayload {
  schema_version: 1
  profile: {
    name: string
    description?: string | null
  }
  entries: ConnectorProfileEntries
}

export interface ConnectorProfileEffectivePreviewRequest {
  ai_instance_id: string
  processor_id?: string | null
  node_id?: string | null
  request_entries?: ConnectorProfileEntries | null
  connector_ids?: string[] | null
}

export interface ConnectorProfileRestrictionReceipt {
  attempted_source: string
  restrictive_source: string
  attempted_value: unknown
  effective_value: unknown
  strategy: string
}

export interface ConnectorProfileEffectiveDomainView {
  config: Record<string, unknown>
  provenance: Record<string, string>
  restrictions: Record<string, ConnectorProfileRestrictionReceipt>
  default_source: string
  layers: string[]
}

export interface ConnectorProfileEffectiveProfileProjection {
  profile_id: string
  name: string
  assignment_id: string
  tracking_mode: ConnectorProfileTrackingMode
  revision_id: string
  revision_number: number
  content_hash: string
}

export interface ConnectorProfileEffectiveConnectionBinding {
  connector_id: string
  connector_instance_id: string
  status: string
  available: boolean
  expires_at?: string | null
}

export interface ConnectorProfileEffectivePreview {
  schema_version: 2
  resolver: string
  content_hash: string
  ai_instance_id: string
  processor_id?: string | null
  node_id?: string | null
  profile?: ConnectorProfileEffectiveProfileProjection | null
  configs: Record<string, Record<string, ConnectorProfileEffectiveDomainView>>
  connection_bindings: ConnectorProfileEffectiveConnectionBinding[]
}
