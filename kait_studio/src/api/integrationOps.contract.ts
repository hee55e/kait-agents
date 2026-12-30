import type { UTCPTool } from './aiCore.contract'

// ==================== Provider Types ====================
export interface ProviderInfo {
  name: string
  models?: string[]
  supported_models?: string[]
  [key: string]: unknown
}

export interface ProviderSchema {
  provider: string
  display_name?: string
  description?: string
  supported_models?: unknown[]
  config_options?: unknown[]
  native_tools?: unknown[]
  tool_categories?: Record<string, unknown>
  presets?: unknown[]
  voices?: Record<string, unknown>
  icon?: string
  color?: string
  models?: string[] // Legacy
  default_model?: string
  [key: string]: unknown
}

// ==================== Node Schema Types ====================
export interface NodeSchemaInfo {
  node_type: string
  display_name: string
  type?: string // Legacy alias
  label?: string // Legacy alias
  description?: string
  icon?: string
  color?: string
  category?: string
}

export interface NodeSchema {
  node_type: string
  display_name: string
  type?: string // Legacy alias
  label?: string // Legacy alias
  description?: string
  config_options?: unknown[]
  input_schema?: Record<string, unknown>
  output_schema?: Record<string, unknown>
  config_schema?: Record<string, unknown> // Legacy
}

// ==================== Trigger Types ====================
export type TriggerType = 'api' | 'schedule' | 'event_bus' | 'webhook' | (string & {})

export interface TriggerConfig {
  start_node_id?: string
  config_preset_id?: string
  input_payload?: Record<string, unknown>
  session_id?: string
  world_session_id?: string
  session_binding?: {
    mode?: 'new' | 'explicit' | 'named' | (string & {})
    session_id?: string
    name?: string
    display_name?: string
    create_if_missing?: boolean
    reuse_policy?: 'skip_if_active' | 'allow_parallel' | (string & {})
    [key: string]: unknown
  }
  schedule_kind?: 'cron' | 'interval' | (string & {})
  cron?: string
  interval_seconds?: number
  timezone?: string
  topic?: string
  secret?: string
  signature_header?: string
  signature_algorithm?: string
  [key: string]: unknown
}

export interface Trigger {
  trigger_id: string
  type: TriggerType
  config: TriggerConfig
  enabled?: boolean
  max_invocations?: number | null
  remaining_invocations?: number | null
  is_exhausted?: boolean
  role?: string
  is_registered?: boolean
  registration?: Record<string, unknown> | null
  [key: string]: unknown
}

export interface TriggerListResponse {
  ai_instance_id: string
  triggers_enabled: boolean
  triggers: Trigger[]
  count: number
}

export interface TriggerGateResponse {
  ai_instance_id: string
  triggers_enabled: boolean
  runtime_synced: boolean
}

export interface TriggerStatus {
  trigger_id: string
  type: TriggerType
  config: TriggerConfig
  role: string
  enabled: boolean
  max_invocations?: number | null
  remaining_invocations?: number | null
  is_exhausted?: boolean
  is_registered: boolean
  registration?: Record<string, unknown> | null
}

export interface FireTriggerResult {
  status: string
  reason?: string | null
  trigger_id: string
  ai_instance_id: string
  session_id: string
  session_name?: string | null
  name?: string | null
  execution_id?: string | null
  events_url?: string | null
  status_url?: string | null
  execution_status: 'queued' | 'streaming' | 'hitl' | 'completed' | 'error' | 'skipped'
  delivery_status: 'pending' | 'persisted' | 'failed' | 'not_dispatched'
  message: string
}

export interface ReloadTriggersResult {
  status: string
  ai_instance_id: string
  runtime_synced: boolean
  count: number
  triggers: Trigger[]
}

export interface EmitEventResult {
  status: string
  topic: string
  subscribers_notified: number
}

export interface SchedulerStatus {
  scheduler_available: boolean
  job_count: number
  registered_jobs: Record<string, Record<string, unknown>>
}

export interface EventBusSubscriptions {
  topics: string[]
  subscriptions: Record<string, number>
  total_subscriptions: number
}

export interface WebhookInfo {
  webhook_id: string
  ai_instance_id: string
  trigger_id: string
  endpoint_url: string
  has_secret: boolean
  signature_header: string
}

export interface WebhookTestResult {
  status: string
  webhook_id: string
  message: string
}

// ==================== Connector Types ====================
export type ConnectorApplicationOwnership =
  | 'kait_managed'
  | 'deployment_managed'
  | 'user_byo'
  | 'dynamic_registration'
  | 'client_metadata_document'
  | 'provider_cli'
  | 'workload_identity'

export interface ConnectorAuthMode {
  id: string
  legacy_alias: string
  protocol: string
  flow: string
  provisioning: string
  credential_kind: string
  runtime_scheme: string
  refresh_policy: string
  implementation_status: string
  application_ownership: ConnectorApplicationOwnership
  credential_owner?: string | null
  surface_owner?: string | null
  client_type?: string | null
  pkce?: string | null
  selectable: boolean
}

export interface ConnectorAuthCapability {
  primary_mode: string
  supported_modes: ConnectorAuthMode[]
}

export interface ConnectorAvailability {
  status: string
  selectable: boolean
  reason?: string | null
}

export interface ConnectorReadiness {
  ready: boolean
  stage: string
  checks: Record<string, string>
  next_actions: string[]
  warnings: string[]
}

export interface ConnectorProviderHealth {
  status: string
  checked_at?: string | null
  latency_ms?: number | null
  provider_status_code?: number | null
  error_category?: string | null
  message?: string | null
}

export interface Connector {
  id: string
  definition_id?: string
  connector_instance_id?: string
  schema_version?: number
  display_name: string
  description?: string
  connector_type?: string
  auth_type?: string
  auth_mode?: string
  selected_auth_mode?: string
  auth_capability?: ConnectorAuthCapability
  availability?: ConnectorAvailability
  available_auth_modes?: string[]
  token_env?: string
  scopes?: string[]

  dynamic_client_registration?: Record<string, unknown>
  is_ready: boolean
  is_connected: boolean
  is_custom?: boolean
  status?: 'connected' | 'disconnected' | 'pending' | 'expired' | 'reauth_required' | 'invalid_config' | 'error' | string
  status_message?: string
  expires_at?: string
  icon_url?: string
  metadata?: Record<string, unknown>
  readiness?: ConnectorReadiness
  provider_health?: ConnectorProviderHealth
}

export interface ConnectorDetail extends Connector {
  metadata: Record<string, unknown>
}

export interface ConnectorListResponse {
  connectors: Connector[]
}

export interface ConnectorTool {
  name: string
  description?: string
  registered: boolean
  is_registered?: boolean
  input_schema?: Record<string, unknown>
  connector_id?: string
  connector_type?: string
  definition_id?: string
  connector_instance_id?: string
  definition_hash?: string
  sync_status?: string
  connector_display_name?: string
  raw?: Record<string, unknown>
}

export interface ConnectorToolsResponse {
  connector_id: string
  tools: ConnectorTool[]
}

export interface OAuthStartResponse {
  authorization_url: string
  state: string
  oauth_attempt_id: string
}

export interface OAuthAttemptCancelResponse {
  connector_id: string
  oauth_attempt_id: string
  cancelled: boolean
  terminal_status?: string | null
}

export interface CredentialsStatus {
  connector_id?: string
  has_server_credentials?: boolean
  has_user_credentials?: boolean
  client_id_env?: string
  client_secret_env?: string
  auth_type?: string
  token_env?: string
  has_server_token?: boolean
  has_user_token?: boolean
  is_ready?: boolean
  has_credentials?: boolean
  is_valid?: boolean
  expires_at?: string
}

export interface ConnectorToolRegistrationReceipt {
  attempted?: boolean
  status?: string
  reason?: string | null
  discovered_count?: number
  pending_count?: number
  registered_count?: number
  tool_names?: string[]
  error?: string | null
}

export interface ConnectorTokenResponse {
  connector_id: string
  status: string
  is_connected: boolean
  tool_registration?: ConnectorToolRegistrationReceipt
}

// Keep historical type imports stable; the endpoint owner defines creation DTOs.
export type { ConnectorCreateRequest, ConnectorCreateResponse, CreateCustomConnectorData } from './connectorApi'

// ==================== MCP Types ====================
export interface MCPServerTool {
  id: string
  /** Provider-native/display MCP tool name. */
  name: string
  /** Canonical UTCP/UserTool name to persist in processor/node tool bindings. */
  toolName?: string
  canonicalName?: string
  utcpName?: string
  description?: string
  serverId: string
  parameters?: Record<string, unknown>
  enabled: boolean
  usageCount?: number
}

export interface MCPServer {
  id: string
  name: string
  type: string // backend sends 'type' which is the transport
  config?: Record<string, unknown>
  tools: MCPServerTool[]
  status: string
  lastSync?: string
  icon_url?: string
}

export interface MCPServerConfig {
  name: string
  transport: 'stdio' | 'http' | 'sse'
  command?: string
  args?: string[]
  url?: string
  description?: string
  env?: Record<string, string>
  auth_type?: 'none' | 'bearer'
  auth_token?: string
  icon_url?: string
  headers?: Record<string, string>
  query_params?: Record<string, string>
}

export interface AddMCPServerResponse {
  success: boolean
  serverId: string
  toolCount: number
  message: string
}

export interface MCPTestResult {
  message: string
  server_name: string
  discovered_tools_count: number
  converted_utcp_tools_count: number
  utcp_tools: UTCPTool[]
  raw_response_for_debug?: unknown
  error?: string
}

export interface MCPServersResponse {
  servers: MCPServer[]
}

export type ToolAppBridgeMethod = 'tools/call' | 'resources/read'

export interface ToolAppBridgeRequest {
  tool_name: string
  method: ToolAppBridgeMethod
  params?: Record<string, unknown>
}

export interface ToolAppBridgeResponse {
  result: unknown
}

export interface ToolAppStateRequest {
  tool_name: string
  key: string
  namespace?: string
}

export interface ToolAppStateSetRequest extends ToolAppStateRequest {
  value: unknown
}

export interface ToolAppStateGetResponse {
  found: boolean
  value?: unknown
  updated_at?: string | null
}

export interface ToolAppStateSetResponse {
  saved: boolean
  updated_at: string
}

export interface ToolAppStateDeleteResponse {
  deleted: boolean
}

// Backward compatibility aliases
export type MCPAppBridgeMethod = ToolAppBridgeMethod
export type MCPAppBridgeRequest = ToolAppBridgeRequest
export type MCPAppBridgeResponse = ToolAppBridgeResponse
export type MCPAppStateRequest = ToolAppStateRequest
export type MCPAppStateSetRequest = ToolAppStateSetRequest
export type MCPAppStateGetResponse = ToolAppStateGetResponse
export type MCPAppStateSetResponse = ToolAppStateSetResponse
export type MCPAppStateDeleteResponse = ToolAppStateDeleteResponse

// ==================== Edge Type Types ====================
export interface EdgeFieldSchema {
  name: string
  type: string
  description?: string
  required?: boolean
  default?: unknown
  enum?: string[]
}

export interface EdgeTypeInfo {
  type_name: string
  display_name: string
  description: string
  icon?: string
  color?: string
  category: string  // 'general' | 'control_flow' | 'data_flow' | 'error_handling'
  target_mode: string  // 'single' | 'multiple' | 'conditional' | 'multiple_inbound'
  direction?: 'outbound' | 'inbound'  // inbound: selected nodes → source (for await)
  max_targets?: number
  config_fields: EdgeFieldSchema[]
  manifest_path?: string
}

export interface EdgeTypesResponse {
  edge_types: EdgeTypeInfo[]
  count: number
}

// ==================== Edge Compatibility Types ====================
export interface EdgeCompatibilityResult {
  is_compatible: boolean
  warnings: string[]
  errors: string[]
  suggestions: string[]
}

export interface NodeSchemaResult {
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown>
}

export interface ValidateAllEdgesResult {
  is_valid: boolean
  edge_results: Array<{
    edge_id: string
    is_compatible: boolean
    warnings: string[]
    errors: string[]
  }>
  total_warnings: number
  total_errors: number
}
