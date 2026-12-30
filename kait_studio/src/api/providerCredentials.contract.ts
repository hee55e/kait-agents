export type ProviderCredentialStatus = 'connected' | 'partially_connected' | 'missing' | 'expired' | (string & {})

export interface ProviderCredentialAuthMethod {
  id: string
  kind: 'oauth' | 'device_code' | 'api_key' | (string & {})
  label: string
  env_key?: string
}

export interface ProviderCredentialEnvRef {
  key: string
  present: boolean
  value_masked?: string | null
  category?: string | null
  label?: string | null
  is_secret?: boolean
  base_url?: string | null
  updated_at?: string | null
}

export interface ProviderCredentialApiKey {
  id: string
  label: string
  kind: 'api_key' | (string & {})
  env_key: string
  present: boolean
  env?: ProviderCredentialEnvRef | null
  actions?: string[]
}

export interface ProviderOAuthRuntimeState {
  status: 'healthy' | 'expiring' | 'cooldown' | 'reauth_required' | 'disabled' | 'unknown' | (string & {})
  unavailable: boolean
  cooldown_until?: string | null
  last_error_code?: string | null
  last_error_message?: string | null
  last_used_at?: string | null
  last_success_at?: string | null
  last_failure_at?: string | null
  success_count: number
  failure_count: number
  backoff_level: number
  recent_requests: Record<string, { total: number; success: number; failure: number }>
  model_states: Record<string, Record<string, unknown>>
}

export interface ProviderOAuthBindingProcessor {
  processor_id: string
  name?: string | null
  strategy: string
}

export interface ProviderOAuthAccountInsights {
  binding_count: number
  fixed_binding_count: number
  automatic_binding_count: number
  binding_processors: ProviderOAuthBindingProcessor[]
  active_affinity_count: number
  affinity_scope_counts: Record<string, number>
  failover_count: number
  last_selected_at?: string | null
  last_failover_at?: string | null
  last_failover_from_profile_id?: string | null
}

export interface ProviderCredentialOAuthProfile {
  oauth_profile_id?: string | null
  display_name?: string | null
  id: string
  label: string
  account_id?: string | null
  project_id?: string | null
  expires_at?: number | null
  enabled?: boolean
  priority?: number
  note?: string | null
  provider_email?: string | null
  status?: string
  reauth_required?: boolean
  error_code?: string | null
  last_connected_at?: string | null
  actions?: string[]
  expired?: boolean

  runtime?: ProviderOAuthRuntimeState

  insights?: ProviderOAuthAccountInsights
}

export interface ProviderOAuthProfileUpdate {
  display_name?: string
  enabled?: boolean
  priority?: number
  note?: string | null
}

export interface ProviderCredentialOAuthAccount {
  profile_count?: number
  available_profile_count?: number
  id: string
  label: string
  kind: 'oauth' | 'device_code' | (string & {})
  flow?: string | null
  connected: boolean
  profiles: ProviderCredentialOAuthProfile[]
  actions?: string[]
}

export interface ProviderAccountInsightsLink {
  id: string
  label: string
  url: string
}

export interface ProviderAccountInsightsCapability {
  account_info: boolean
  usage_summary: boolean
  quota_status: boolean
  subscription_info: boolean
  external_dashboard: boolean
  external_links: ProviderAccountInsightsLink[]
}

export interface OAuthMultiAccountRolloutState {
  automatic_selection_enabled: boolean
  safe_failover_enabled: boolean
  operational_insights_enabled: boolean
}

export interface ProviderCredentialProjection {
  provider: string
  display_name: string
  description?: string
  icon?: string
  color?: string
  family: string
  base_provider?: string | null
  default_base_url?: string | null
  auth_default?: string | null
  auth_methods: ProviderCredentialAuthMethod[]

  account_insights?: ProviderAccountInsightsCapability
  oauth_multi_account_rollout?: OAuthMultiAccountRolloutState
  api_keys: ProviderCredentialApiKey[]
  oauth_accounts: ProviderCredentialOAuthAccount[]
  groups: string[]
  status: ProviderCredentialStatus
  connected: boolean
}

export interface ProviderCredentialsResponse {
  providers: ProviderCredentialProjection[]
  groups: Record<string, number>
  advanced_env_count: number
}
