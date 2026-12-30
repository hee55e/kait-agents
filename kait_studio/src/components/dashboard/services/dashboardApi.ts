import { reconcileAIProfileImageResponse, sanitizeProfileImageField } from '../../../utils/profileImageGuard'
import { removeStoredAuthAccount, readStoredActiveAuthAccountId, syncLegacyActiveTokenFromRegistry } from '../../../stores/authAccountsStorage'

function trimTrailingSlash(value: string): string {
  return value.replace(/\/+$/, '')
}

function resolveApiBase(): string {
  const configuredApiUrl = String(import.meta.env.VITE_API_URL || '').trim()
  const isDev = Boolean(import.meta.env.DEV)

  // Dashboard는 Electron/Production에서 백엔드와 same-origin으로 동작한다.
  // stale VITE_API_URL(예: 127.0.0.1:3001)로 인한 연결 실패를 피하기 위해
  // 명시 URL은 개발 모드에서만 사용한다.
  if (isDev && configuredApiUrl) {
    return `${trimTrailingSlash(configuredApiUrl)}/api/v1`
  }
  return '/api/v1'
}

const API_BASE = resolveApiBase()
const DEFAULT_MAX_RESPONSE_BYTES = 5 * 1024 * 1024

export type CacheFocus = 'all' | 'first' | 'recursive' | 'after_tool' | 'binding' | 'drop' | 'unknown'
export interface CacheGroup {
  unpaired_input: number
  calls: number
  measured: number
  known_input: number
  input: number
  cached: number
  fresh: number
  share: number | null
  drops: number
  comparable: number
  retained: number | null
  before_read: number
  preserved_read: number
}
export interface CacheCall {
  execution_id: string
  iteration?: number
  attempt?: number
  transport_attempt?: number
  start_ms: number
  duration_ms?: number
  idle_ms?: number
  provider: string
  model: string
  reported_input?: number
  reported_output?: number
  reported_read?: number
  reported_write?: number
  previous_reported_read?: number
  previous_reported_input?: number
  equal_input_items?: number
  previous_input_items?: number
  input_items?: number
  tool_count?: number
  before_count?: number
  activated?: number
  tool_delta?: string
  tool_added?: number
  tool_removed?: number
  new_tool_results?: number
  changes: Record<string, number>
  reason: string
  transition?: string
  terminal?: string
  rebind?: string
  input_change?: string
  wire_change?: string
  instructions_changed?: boolean
  controls_changed?: boolean
  large_read_drop?: boolean
  legacy?: boolean
}
export interface CacheMonitorReport {
  focused: CacheGroup
  observed: { wire: number; handler: number; baseline: number; new_user: number }
  window_count: number
  parallel_limited: boolean
  as_of: number
  coverage: { source: string; partial: boolean; from_ms: number | null }
  ledger: {
    entries: number; input: number; cached: number; share: number | null; unresolved: number
    model_count: number
    models: Array<{ model: string; entries: number; input: number | null; cached: number; share: number | null }>
  }
  groups: Record<CacheFocus, CacheGroup>
  reasons: Record<string, number>
  binding: {
    committed: number; other: number; unlinked: number; followed: number; wire_changed: number; wire_same: number
    by_action: Record<'bind' | 'unbind' | 'fold', CacheGroup>
  }
  jobs: Array<CacheGroup & { saved_messages: number; files: number; id: string; session: string; status: string; started: number; finished: number | null; model: string }>
  outcomes: Record<string, number>
  parallel_count: number
  parallel: Array<{
    left_branch: number; right_branch: number; kind: string; at: number; left: string; right: string; shared_items: number | null
    left_read: number | null; right_read: number | null; same_request_key: boolean | null
  }>
  ages: CacheGroup[]
  windows: Array<{
    minutes: number; slot: string; reset: number | null; start: number; end: number; points: number
    corrected: boolean; conflict: boolean; saved_runs: number | null; files: number | null; saved_per_point: number | null
    first: number; last: number; delta: number | null; completed: number | null; executions: number; completed_per_point: number | null
  }>
  matched: number
  page_size: number
  timeline: CacheCall[]
}

export interface DashboardUser {
  user_id?: string
  id?: string
  email: string
  username?: string
  full_name?: string | null
  description?: string | null
  profile_image_url?: string | null
  profile_image_urls?: string[]
  is_admin?: boolean
  [key: string]: unknown
}

export interface DashboardUserUpdate {
  full_name?: string
  username?: string
  description?: string
  profile_image_url?: string | null
  profile_image_urls?: string[]
}

export interface DashboardSocialAuthAccount {
  provider: string
  display_name: string
  linked: boolean
  email?: string | null
  email_verified: boolean
  linked_at?: number | null
}

export interface DashboardSocialAuthAccountsResponse {
  accounts: DashboardSocialAuthAccount[]
}

export interface DashboardSocialAuthStartResponse {
  provider: string
  authorization_url: string
  state: string
  expires_at: number
}

export interface DashboardSocialAuthUnlinkResponse {
  provider: string
  unlinked: boolean
  message: string
}

export interface DashboardSocialAuthCallbackMessage {
  type: string
  provider: string
  status: string
  message: string
  linked?: boolean
  email?: string | null
}

export type DashboardSocialAuthAuditAction = 'link' | 'unlink'
export type DashboardSocialAuthAuditStatus = 'success' | 'error'

export interface DashboardSocialAuthAuditEvent {
  event_id: string
  provider: string
  action: DashboardSocialAuthAuditAction
  status: DashboardSocialAuthAuditStatus
  email?: string | null
  reason?: string | null
  created_at: number
}

export interface DashboardSocialAuthAuditResponse {
  events: DashboardSocialAuthAuditEvent[]
}

export interface DashboardApiKey {
  key_id: string
  key_prefix: string
  name: string
  description?: string | null
  scopes?: string[] | null
  created_at: string
  last_used_at?: string | null
  usage_count: number
  is_active: boolean
}

export interface DashboardCreateApiKey {
  name: string
  description?: string
  scopes?: string[]
}

export interface DashboardCreateApiKeyResponse extends DashboardApiKey {
  key: string
}

export interface DashboardUpdateApiKey {
  name?: string
  description?: string
  scopes?: string[]
  is_active?: boolean
}

export interface DashboardAIInstance {
  ai_instance_id: string
  name: string
  description?: string | null
  profile_image_url?: string | null
  category?: string
  is_favorite?: boolean
  tags?: string[] | null
  created_at?: string
  updated_at?: string
}

export interface DashboardAIInstanceToken {
  token_id: string
  ai_instance_id: string
  token_prefix: string
  name: string
  description?: string | null
  created_at: string
  last_used_at?: string | null
  usage_count: number
  is_active: boolean
}

export interface DashboardCreateAIInstanceToken {
  name: string
  description?: string
}

export interface DashboardCreateAIInstanceTokenResponse extends DashboardAIInstanceToken {
  token: string
}

export interface DashboardProcessorUnit {
  processor_id: string
  name: string
  description?: string | null
  processor_type: string
  category?: string
  created_at?: string
  updated_at?: string
}

export interface DashboardRuntimeFlags {
  profile: string
  local_unrestricted_sandbox: boolean
  persisted?: boolean | null
}

export interface DashboardUpdateRuntimeFlags {
  local_unrestricted_sandbox: boolean
}

export interface DashboardBackendLogEntry {
  entry_id: number
  /**
   * Store-independent ordering key. `entry_id` is only unique within the store
   * that served the row (per-process counter vs Redis INCR), so keys, dedup, and
   * pagination must use `cursor`. Optional for responses predating the field.
   */
  cursor?: number | null
  /** Backend process that emitted the record; 0/absent when unknown. */
  process_id?: number | null
  created_at: string
  created_at_ms: number
  level: string
  logger: string
  service: string
  message: string
  request_id?: string | null
  response_id?: string | null
  execution_id?: string | null
  openai_response_id?: string | null
  response_status?: string | null
}

/** Which backend processes a log result actually covers. */
export interface DashboardBackendLogCoverage {
  read_path?: string
  storage_kind?: string
  process_scope?: string
  covers_all_processes?: boolean
  current_process_id?: number
  process_ids_in_result?: number[]
  shared_sink_enabled?: boolean
  shared_sink_available?: boolean
  shared_sink_last_error?: string | null
  coverage_notice?: string
}

export interface DashboardBackendLogListResponse {
  entries: DashboardBackendLogEntry[]
  has_more: boolean
  next_before_id?: number | null
  coverage?: DashboardBackendLogCoverage | null
}

export interface DashboardBackendLogQuery {
  level?: string
  service?: string
  since?: string
  until?: string
  execution_id?: string
  openai_response_id?: string
  response_status?: string
  before_id?: number
  limit?: number
}

export interface DashboardBackendLogStreamQuery {
  level?: string
  service?: string
  since?: string
  execution_id?: string
  openai_response_id?: string
  response_status?: string
  after_id?: number
  batch?: number
}

export interface DashboardMetricDistributionItem {
  label: string
  count: number
}

export interface DashboardMetricDailyPoint {
  date: string
  value: number
}

export interface DashboardTopAIMetrics {
  ai_instance_id?: string | null
  name: string
  message_count: number
  session_count: number
  share_ratio: number
}

export interface DashboardJourneyMetrics {
  created_at?: string | null
  days_since_signup: number
}

export interface DashboardActivityMetrics {
  messages_7d: number
  messages_30d: number
  sessions_7d: number
  sessions_30d: number
  active_days_30d: number
  avg_processing_time_ms_30d?: number | null
  /** Rows the average above was computed from — render the mean only with its sample. */
  processing_time_sample_rows_30d?: number
  daily_messages_14d: DashboardMetricDailyPoint[]
  top_ai?: DashboardTopAIMetrics | null
  top_ais?: DashboardTopAIMetrics[]
}

export interface DashboardResourceMetrics {
  ai_instances_total: number
  processors_total: number
  processor_type_distribution: DashboardMetricDistributionItem[]
  api_keys_total: number
  api_keys_active: number
  api_key_total_usage: number
  env_variables_total: number
  env_secrets_total: number
  env_plain_total: number
}

export type DashboardUsageClientBucket = 'desktop' | 'cli' | 'extension' | 'cloud' | 'automation' | 'unknown'
/**
 * `not_evaluated` is not `unknown`: `unknown` means usage was recorded but no provider
 * reported a cache field, while `not_evaluated` means the check did not run (summary
 * mode). Rendering them the same asserts a verdict that was never reached.
 */
export type DashboardCacheHealthStatus =
  | 'healthy'
  | 'low'
  | 'none'
  | 'unknown'
  | 'partial_telemetry'
  | 'missing_telemetry'
  | 'not_evaluated'

export interface DashboardUsageTotals {
  threads_total: number
  turns_total: number
  threads_30d: number
  turns_30d: number
  avg_threads_per_day_30d: number
  avg_turns_per_day_30d: number
}

export interface DashboardUsageTokenPoint {
  bucket_start: string
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

/**
 * Server-side totals for the same 30d window the daily buckets cover. Read headline
 * token numbers from here — summing `daily_30d` in the client re-derives a total that
 * can silently disagree with any sibling tile fed by a server aggregate. The hourly
 * window has no server total; tiles scoped to it must total the rendered `hourly_24h`
 * series so they can never describe a different window than the chart.
 */
export interface DashboardUsageTokenWindowTotals {
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

export interface DashboardUsageTokenTypeBreakdown {
  hourly_24h: DashboardUsageTokenPoint[]
  daily_30d: DashboardUsageTokenPoint[]
  totals_30d: DashboardUsageTokenWindowTotals
}

export interface DashboardUsageClientBucketValue {
  client: DashboardUsageClientBucket
  value: number
}

export interface DashboardUsageClientDailyPoint {
  date: string
  buckets: DashboardUsageClientBucketValue[]
}

export interface DashboardUsageClientAggregate {
  client: DashboardUsageClientBucket
  threads_total: number
  turns_total: number
}

export interface DashboardUsageActivityByClient30d {
  daily_threads: DashboardUsageClientDailyPoint[]
  daily_turns: DashboardUsageClientDailyPoint[]
  totals: DashboardUsageClientAggregate[]
}

export interface DashboardUsageCacheHealth30d {
  input_tokens: number
  cached_tokens: number
  cached_ratio: number
  cached_turns: number
  cache_observed: boolean
  status: DashboardCacheHealthStatus
  note?: string | null
}

export type DashboardPricingAccuracyStatus =
  | 'exact'
  | 'conditional_estimate'
  | 'unverified_override'
  | 'unpriced'
  | 'partial'
  | 'no_usage'
  | 'missing_usage'

export interface DashboardRateCardProvenance {
  provider: string
  source_name: string
  source_ref: string
  verified_at: string
  snapshot_file: string
  sha256: string
  pricing_conditions: string[]
}

export interface DashboardUsageModelCostItem {
  model: string
  provider?: string | null
  ledger_rows: number
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  cache_creation_tokens: number
  reasoning_tokens: number
  /** Numeric availability and pricing accuracy are independent. */
  accuracy_status: DashboardPricingAccuracyStatus
  accuracy_reasons: string[]
  pricing_conditions: Record<string, unknown>
  rate_card_provenance: DashboardRateCardProvenance | null
  /**
   * `null` means no verified rate exists for this model. Render "—" and NEVER 0:
   * a zero here reads as "this model was free", which is the one thing it is not.
   */
  cost_usd: number | null
  display_cost_usd?: string | null
  /**
   * `final` = exact verified rate with request-level pricing conditions accounted.
   * `estimated_family_rate` = LEGACY enum value covering ANY estimate — a family
   * fallback OR an exact rate whose per-request conditions the aggregate could not
   * fully preserve; read `accuracy_reasons` to tell which. `unpriced_model` = no rate.
   */
  status: 'final' | 'estimated_family_rate' | 'unpriced_model' | 'missing_usage'
  rate_card_source: string
}

/**
 * Per-model cost for the window, computed on the TOKEN LEDGER axis.
 *
 * The ledger is the fuller record: persistence prunes `token_usage` from most
 * assistant rows once the ledger has them, so per-message `billing` metadata
 * witnesses only about half the ledger's tokens. Pricing off the message axis
 * understated a real 30-day window roughly 2x.
 *
 * `total_cost_usd` covers PRICED models only — unpriced ones are reported via
 * `unpriced_models`/`unpriced_tokens` rather than folded in as zero, so a reader
 * can tell "cheap" from "not measured".
 */
export interface DashboardUsageModelCost30d {
  rate_card_version: string
  items: DashboardUsageModelCostItem[]
  total_cost_usd: number
  display_total_cost_usd?: string | null
  priced_models: number
  estimated_models: number
  unpriced_models: number
  unpriced_tokens: number
  notes: string[]
  accuracy_status: DashboardPricingAccuracyStatus
  accuracy_reasons: string[]
}

export interface DashboardUsageDataQuality {
  /** Raw persistence-fragment count (recursion iterations, segments, errors) — never a denominator. */
  assistant_rows_30d: number
  ledger_rows_30d: number
  /**
   * Ledger reconciliation on the TOKEN axis. `witnessed_*` is what assistant
   * metadata can still independently prove was spent — a lower bound, since
   * persistence prunes `token_usage` once recorded. `unreconciled_*` is the
   * per-session shortfall the ledger failed to account for; non-zero is proof
   * of unrecorded usage. Never compare ledger rows to messages by id: a turn's
   * entry is keyed to the anchor row of its transcript block.
   */
  witnessed_usage_rows_30d: number
  witnessed_input_tokens_30d: number
  witnessed_output_tokens_30d: number
  unreconciled_input_tokens_30d: number
  unreconciled_output_tokens_30d: number
  unreconciled_sessions_30d: number
  ledger_reconciliation_ratio_30d: number | null
  /** User-role rows authored by the runtime, excluded from turn counts. */
  runtime_authored_rows_30d: number
  /**
   * Threads created in the window with no countable user turn. They are attributed to
   * the `unknown` client bucket for want of a turn to read — NOT because a client was
   * unreadable, which is why the unknown row can show more threads than turns.
   */
  threads_without_turn_30d: number
  unknown_client_ratio_30d: number
  /**
   * Materialized-projection staleness observed during this load. Non-zero
   * analytics staleness means the affected answers were re-derived from
   * metadata (correct, slower); non-zero pricing staleness means those ledger
   * tokens were priced at the base rate. Both self-heal server-side; details
   * arrive as entries in `notes`.
   */
  analytics_projection_stale_rows: number
  pricing_projection_stale_rows_30d: number
  notes: string[]
}

export interface DashboardUsageMetrics {
  totals: DashboardUsageTotals
  token_type_breakdown: DashboardUsageTokenTypeBreakdown
  activity_by_client_30d: DashboardUsageActivityByClient30d
  cache_health_30d: DashboardUsageCacheHealth30d
  model_cost_30d: DashboardUsageModelCost30d
  data_quality: DashboardUsageDataQuality
}

export interface DashboardMetrics {
  generated_at: string
  journey: DashboardJourneyMetrics
  activity: DashboardActivityMetrics
  resources: DashboardResourceMetrics
  usage: DashboardUsageMetrics
}

export interface DashboardMetricsRequestOptions {
  includeUsage?: boolean
  includeUsageDetails?: boolean
}

export interface DashboardCostPeriod {
  label: string
  timezone: 'UTC' | string
  start_at: string
  end_at: string
  start_date: string
  end_date: string
}

export interface DashboardCostRateCardSource extends DashboardRateCardProvenance {
  models: string[]
}

export interface DashboardCostRateCard {
  version: string
  source: string
  verified_at: string
  provenance_status: 'verified_snapshot' | 'unverified_override'
  sources: DashboardCostRateCardSource[]
}

export interface DashboardCostFxRate {
  status: 'available' | 'missing' | 'stale'
  base_currency: string
  quote_currency: string
  rate: number | null
  effective_date: string | null
  source_name: string | null
  source_ref: string | null
  verification_status: string | null
}

export interface DashboardCostManagedSummary {
  total_krw: number | null
  complete: boolean
  actual_provider_share: number | null
  basis: string
  notes: string[]
  allocation_status: 'complete' | 'partial' | 'unavailable'
  allocation_reasons: string[]
}

export interface DashboardCostBillingStatement {
  statement_id: string
  import_batch_id: string | null
  provider: string
  period_start: string
  period_end: string
  currency: string
  amount: number
  amount_krw: number | null
  coverage_status: string
  source_kind: string
  source_ref: string
  updated_at: string | null
}

export interface DashboardCostActualBilling {
  status: 'not_connected' | 'partial' | 'complete' | 'fx_missing'
  total_krw: number | null
  providers_with_usage: number
  providers_reconciled: number
  statements: DashboardCostBillingStatement[]
}

export interface DashboardCostSubstituteSummary {
  total_usd: number
  total_krw: number | null
  priced_models: number
  estimated_models: number
  unpriced_models: number
  priced_tokens: number
  unpriced_tokens: number
  status: 'measured' | 'partial' | 'unpriced' | 'fx_missing' | 'no_usage'
  pricing_accuracy_status: DashboardPricingAccuracyStatus
  accuracy_reasons: string[]
}

export interface DashboardOperatingCostEntry {
  operating_cost_id: string
  import_batch_id: string | null
  entry_key: string
  category: string
  period_start: string
  period_end: string
  currency: string
  amount: number
  amount_krw: number | null
  source_kind: string
  source_ref: string
  note: string | null
  allocation_scope_type: 'user' | 'institution' | 'course' | 'project' | 'student' | 'task' | 'session' | null
  allocation_scope_key: string | null
  allocation_scope_label: string | null
}

export interface DashboardOperatingCostSummary {
  status: 'not_connected' | 'measured' | 'fx_missing'
  total_krw: number | null
  direct_allocated_krw: number | null
  shared_unallocated_krw: number | null
  entries: DashboardOperatingCostEntry[]
}

export interface DashboardCostBudgetStatus {
  budget_policy_id: string
  scope_type: 'user' | 'institution' | 'course' | 'project' | 'student' | 'task' | 'session'
  scope_key: string
  scope_label: string
  limit_krw: number
  usage_krw: number | null
  usage_ratio: number | null
  status: 'normal' | 'warning' | 'exceeded' | 'unmeasured' | 'disabled'
  enforcement_mode: 'monitor_only'
  runtime_enforced: false
}

export interface DashboardCostAttributionCoverage {
  sessions_with_usage: number
  sessions_with_attribution: number
  project_attributed_sessions: number
  student_attributed_sessions: number
  task_attributed_sessions: number
}

export interface DashboardCostBreakdownItem {
  scope_type: 'user' | 'institution' | 'course' | 'project' | 'student' | 'task' | 'session' | 'ai' | 'provider' | 'model'
  scope_key: string
  scope_label: string
  session_count: number
  substitute_cost_usd: number | null
  substitute_cost_krw: number | null
  priced_tokens: number
  unpriced_tokens: number
  status: 'measured' | 'partial' | 'unpriced' | 'fx_missing'
  pricing_accuracy_status: DashboardPricingAccuracyStatus
  accuracy_reasons: string[]
  provider_cost_krw: number | null
  provider_cost_basis: 'actual_invoice_share' | 'substitute_usage' | 'mixed' | 'none'
  operating_cost_krw: number | null
  managed_cost_krw: number | null
  allocation_status: 'measured' | 'partial' | 'unpriced' | 'fx_missing' | 'unallocated'
  allocation_reasons: string[]
}

export interface DashboardCostEvidenceImport {
  import_batch_id: string
  import_key: string
  import_kind: 'provider_billing' | 'operating_cost'
  period_start: string
  period_end: string
  source_name: string
  source_ref: string
  source_file_name: string | null
  source_sha256: string
  payload_sha256: string
  row_count: number
  created_count: number
  updated_count: number
  reused_count: number
  created_at: string
}

export interface DashboardCostAuditEvent {
  audit_event_id: string
  action: string
  entity_type: string
  entity_id: string
  before_state: Record<string, unknown> | null
  after_state: Record<string, unknown> | null
  reason: string
  created_at: string
}

export interface DashboardCostControlSummary {
  generated_at: string
  period: DashboardCostPeriod
  rate_card: DashboardCostRateCard
  fx: DashboardCostFxRate
  managed_cost: DashboardCostManagedSummary
  actual_billing: DashboardCostActualBilling
  substitute_cost: DashboardCostSubstituteSummary
  operating_costs: DashboardOperatingCostSummary
  evidence_imports: DashboardCostEvidenceImport[]
  budgets: DashboardCostBudgetStatus[]
  attribution: DashboardCostAttributionCoverage
  breakdowns: Record<string, DashboardCostBreakdownItem[]>
  audit_events: DashboardCostAuditEvent[]
  data_status: string[]
}

export interface DashboardCostMutationReceipt {
  entity_type: string
  entity_id: string
  action: string
  updated_at: string | null
}

export interface DashboardCostImportReceipt {
  import_batch_id: string
  import_key: string
  import_kind: 'provider_billing' | 'operating_cost'
  action: 'applied' | 'reused'
  row_count: number
  created_count: number
  updated_count: number
  reused_count: number
  source_sha256: string
  payload_sha256: string
  created_at: string
}

export interface DashboardCostEvidenceImportBase {
  import_key: string
  period_start: string
  period_end: string
  source_name: string
  source_ref: string
  source_file_name?: string | null
  source_sha256: string
  reason: string
}

export interface DashboardProviderBillingImportRow {
  provider: string
  currency: 'USD' | 'KRW'
  amount: number
  coverage_status: 'complete' | 'partial'
  source_kind: 'invoice' | 'billing_export' | 'billing_api' | 'manual'
  source_ref?: string | null
}

export interface DashboardProviderBillingImportRequest extends DashboardCostEvidenceImportBase {
  statements: DashboardProviderBillingImportRow[]
}

export interface DashboardOperatingCostImportRow {
  entry_key: string
  category: 'server' | 'storage' | 'support' | 'software' | 'other'
  currency: 'USD' | 'KRW'
  amount: number
  source_kind: 'invoice' | 'billing_export' | 'timesheet' | 'manual'
  source_ref?: string | null
  note?: string | null
  allocation_scope_type?: 'user' | 'institution' | 'course' | 'project' | 'student' | 'task' | 'session' | null
  allocation_scope_key?: string | null
  allocation_scope_label?: string | null
}

export interface DashboardOperatingCostImportRequest extends DashboardCostEvidenceImportBase {
  entries: DashboardOperatingCostImportRow[]
}

export interface DashboardSessionCostAttributionUpsert {
  institution_key?: string | null
  institution_label?: string | null
  course_key?: string | null
  course_label?: string | null
  project_key?: string | null
  project_label?: string | null
  student_key?: string | null
  student_label?: string | null
  task_key?: string | null
  task_label?: string | null
  metadata?: Record<string, unknown>
  reason: string
}

export interface DashboardFxRateUpsert {
  base_currency?: 'USD' | 'KRW'
  quote_currency?: 'USD' | 'KRW'
  rate: number
  effective_date: string
  source_name: string
  source_ref: string
  verification_status?: 'verified' | 'manual' | 'stale'
  reason: string
}

export interface DashboardProviderBillingStatementUpsert {
  provider: string
  period_start: string
  period_end: string
  currency: 'USD' | 'KRW'
  amount: number
  coverage_status: 'complete' | 'partial'
  source_kind: 'invoice' | 'billing_export' | 'billing_api' | 'manual'
  source_ref: string
  reason: string
}

export interface DashboardOperatingCostCreate {
  entry_key: string
  category: 'server' | 'storage' | 'support' | 'software' | 'other'
  period_start: string
  period_end: string
  currency: 'USD' | 'KRW'
  amount: number
  source_kind: 'invoice' | 'billing_export' | 'timesheet' | 'manual'
  source_ref: string
  note?: string | null
  reason: string
}

export interface DashboardBudgetPolicyUpsert {
  scope_type: 'user' | 'institution' | 'course' | 'project' | 'student' | 'task' | 'session'
  scope_key: string
  scope_label?: string | null
  limit_krw: number
  status?: 'active' | 'disabled'
  reason: string
}

export interface DashboardRuntimeMonitorTokenTotals {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

export interface DashboardRuntimeMonitorBudget {
  prompt_budget?: number | null
  used_tokens?: number | null
  remaining_tokens?: number | null
  usage_percent?: number | null
}

export interface DashboardRuntimeMonitorExecution {
  monitor_key: string
  execution_id: string
  session_id?: string | null
  session_name?: string | null
  user_id?: string | null
  user_label: string
  user_email?: string | null
  ai_instance_id?: string | null
  ai_name: string
  status: string
  current_node_id?: string | null
  current_step?: number | null
  total_steps?: number | null
  created_at?: string | null
  started_at?: string | null
  updated_at?: string | null
  last_event_type?: string | null
  last_event_at?: string | null
  interrupt_mode?: string | null
  request_preview?: string | null
  monitoring_source: string
  latest_iteration?: number | null
  token_totals: DashboardRuntimeMonitorTokenTotals
  budget: DashboardRuntimeMonitorBudget
}

export interface DashboardRuntimeMonitorSession {
  monitor_key: string
  session_id?: string | null
  session_name?: string | null
  user_id?: string | null
  user_label: string
  user_email?: string | null
  ai_instance_id?: string | null
  ai_name: string
  statuses: string[]
  active_execution_count: number
  execution_ids: string[]
  created_at?: string | null
  started_at?: string | null
  updated_at?: string | null
  last_event_type?: string | null
  last_event_at?: string | null
  request_preview?: string | null
  token_totals: DashboardRuntimeMonitorTokenTotals
  budget: DashboardRuntimeMonitorBudget
  can_cancel_session: boolean
  executions: DashboardRuntimeMonitorExecution[]
}

export interface DashboardRuntimeMonitorAIGroup {
  monitor_key: string
  ai_instance_id?: string | null
  ai_name: string
  statuses: string[]
  active_session_count: number
  active_execution_count: number
  session_ids: string[]
  created_at?: string | null
  started_at?: string | null
  updated_at?: string | null
  last_event_type?: string | null
  last_event_at?: string | null
  token_totals: DashboardRuntimeMonitorTokenTotals
  budget: DashboardRuntimeMonitorBudget
  sessions: DashboardRuntimeMonitorSession[]
}

export interface DashboardRuntimeMonitorSummary {
  active_ai_count: number
  active_execution_count: number
  active_session_count: number
  running_count: number
  pending_count: number
  /** Aggregated over the RETURNED detail rows — see `truncated`. */
  token_totals: DashboardRuntimeMonitorTokenTotals
  budget: DashboardRuntimeMonitorBudget
  detail_execution_count?: number
  truncated?: boolean
  /**
   * Executions this API process actually observed. Live token/budget/last-event values
   * can only be non-empty for those; when 0 they are absent, not zero.
   */
  runtime_observed_executions?: number
}

export interface DashboardRuntimeMonitorResponse {
  generated_at: string
  summary: DashboardRuntimeMonitorSummary
  ai_groups: DashboardRuntimeMonitorAIGroup[]
  sessions: DashboardRuntimeMonitorSession[]
}

export interface DashboardRuntimeMonitorControlResponse {
  scope: string
  reason: string
  requested_count: number
  cancelled_count: number
  cancelled_execution_ids: string[]
  cancelled_session_ids: string[]
  generated_at: string
}

interface DashboardUploadImageResponse {
  url: string
  filename: string
}

function getAuthToken(): string | null {
  try {
    return syncLegacyActiveTokenFromRegistry()
  } catch {
    return localStorage.getItem('kait_token')
  }
}

function clearRejectedActiveToken(): void {
  const activeAccountId = readStoredActiveAuthAccountId()
  if (activeAccountId) {
    removeStoredAuthAccount(activeAccountId)
    return
  }
  localStorage.removeItem('kait_token')
}

let authCheckPromise: Promise<'valid' | 'rejected' | 'unknown'> | null = null

function isAuthIdentityPath(path: string): boolean {
  const normalized = path.split('?')[0]?.replace(/\/+$/, '') || path
  return normalized === '/auth/me'
}

async function verifyActiveToken(): Promise<'valid' | 'rejected' | 'unknown'> {
  const token = getAuthToken()
  if (!token) return 'rejected'

  if (!authCheckPromise) {
    authCheckPromise = fetch(`${API_BASE}/auth/me`, {
      method: 'GET',
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((response) => {
        if (response.status === 200) return 'valid' as const
        if (response.status === 401 || response.status === 403) return 'rejected' as const
        return 'unknown' as const
      })
      .catch(() => 'unknown' as const)
      .finally(() => {
        authCheckPromise = null
      })
  }

  return authCheckPromise
}

function dispatchApiUnauthorized(detail: Record<string, unknown>): void {
  window.dispatchEvent(
    new CustomEvent('kait:api-unauthorized', {
      detail,
    })
  )
}

async function handleAuthRejection(params: {
  path: string
  method?: string
  status: number
}): Promise<void> {
  const authStatus = isAuthIdentityPath(params.path)
    ? 'rejected'
    : await verifyActiveToken()

  if (authStatus === 'rejected') {
    clearRejectedActiveToken()
    window.dispatchEvent(new CustomEvent('kait:auth-invalid'))
    return
  }

  dispatchApiUnauthorized({
    url: params.path,
    method: params.method,
    status: params.status,
    authStatus,
  })
}

function normalizeErrorMessage(payload: unknown, fallback: string): string {
  if (!payload || typeof payload !== 'object') return fallback
  const detail = (payload as Record<string, unknown>).detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0]
    if (typeof first === 'string') return first
    if (first && typeof first === 'object') {
      const msg = (first as Record<string, unknown>).msg
      if (typeof msg === 'string') return msg
    }
  }
  return fallback
}

function parseResponsePayload(text: string): unknown {
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  options: { requireAuth?: boolean; fallbackMessage?: string; maxResponseBytes?: number } = {}
): Promise<T> {
  const requireAuth = options.requireAuth ?? true
  const maxResponseBytes = options.maxResponseBytes ?? DEFAULT_MAX_RESPONSE_BYTES
  const token = getAuthToken()

  const headers: HeadersInit = {
    ...(init.headers || {}),
  }

  const isFormDataBody = typeof FormData !== 'undefined' && init.body instanceof FormData
  if (init.body && !isFormDataBody && !(headers as Record<string, string>)['Content-Type']) {
    ;(headers as Record<string, string>)['Content-Type'] = 'application/json'
  }

  if (requireAuth && token) {
    ;(headers as Record<string, string>).Authorization = `Bearer ${token}`
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  })

  if (response.status === 204) {
    return undefined as T
  }

  const text = await readResponseTextWithLimit(response, maxResponseBytes)
  const payload = parseResponsePayload(text)

  if (!response.ok) {
    if (response.status === 401 || response.status === 403) {
      await handleAuthRejection({
        path,
        method: init.method,
        status: response.status,
      })
    }
    const fallback = options.fallbackMessage || `Request failed: ${response.status}`
    throw new Error(normalizeErrorMessage(payload, fallback))
  }

  return payload as T
}

async function readResponseTextWithLimit(response: Response, maxBytes: number): Promise<string> {
  const contentLengthHeader = response.headers.get('content-length')
  const contentLength = contentLengthHeader ? Number.parseInt(contentLengthHeader, 10) : Number.NaN
  if (Number.isFinite(contentLength) && contentLength > maxBytes) {
    try {
      await response.body?.cancel()
    } catch {
      // ignore cancellation errors
    }
    throw new Error(`Response payload too large (${contentLength} bytes).`)
  }

  if (!response.body || typeof response.body.getReader !== 'function') {
    const text = await response.text()
    if (new TextEncoder().encode(text).length > maxBytes) {
      throw new Error('Response payload too large.')
    }
    return text
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let totalBytes = 0
  let output = ''

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    if (!value) continue

    totalBytes += value.byteLength
    if (totalBytes > maxBytes) {
      try {
        await reader.cancel()
      } catch {
        // ignore cancellation errors
      }
      throw new Error('Response payload too large.')
    }

    output += decoder.decode(value, { stream: true })
  }

  output += decoder.decode()
  return output
}

function buildBackendLogStreamUrl(query: URLSearchParams | DashboardBackendLogStreamQuery): string {
  const params = query instanceof URLSearchParams
    ? query
    : (() => {
        const next = new URLSearchParams()
        for (const [key, value] of Object.entries(query)) {
          if (value === undefined || value === null || value === '') continue
          next.set(key, String(value))
        }
        return next
      })()

  const queryString = params.toString()
  return `${API_BASE}/system/logs/stream${queryString ? `?${queryString}` : ''}`
}

export async function openDashboardBackendLogStream(
  query: URLSearchParams | DashboardBackendLogStreamQuery,
  signal?: AbortSignal
): Promise<Response> {
  const token = getAuthToken()
  const headers: HeadersInit = token ? { Authorization: `Bearer ${token}` } : {}
  const response = await fetch(buildBackendLogStreamUrl(query), {
    method: 'GET',
    headers,
    signal,
  })

  if (!response.ok) {
    const text = await readResponseTextWithLimit(response, DEFAULT_MAX_RESPONSE_BYTES).catch(() => '')
    const payload = parseResponsePayload(text)

    if (response.status === 401 || response.status === 403) {
      await handleAuthRejection({
        path: '/system/logs/stream',
        method: 'GET',
        status: response.status,
      })
    }

    throw new Error(
      normalizeErrorMessage(payload, `Failed to stream backend logs (${response.status}).`)
    )
  }

  if (!response.body) {
    throw new Error('Failed to stream backend logs (empty stream body).')
  }

  return response
}

export const dashboardApi = {
  getToken: getAuthToken,
  getApiBase: () => API_BASE,

  async getCurrentUser(): Promise<DashboardUser> {
    const user = await request<DashboardUser>('/auth/me', undefined, { fallbackMessage: 'Failed to load user profile.' })
    return sanitizeProfileImageField(user)
  },

  async updateCurrentUser(data: DashboardUserUpdate): Promise<DashboardUser> {
    const user = await request<DashboardUser>(
      '/auth/me',
      {
        method: 'PUT',
        body: JSON.stringify(data),
      },
      { fallbackMessage: 'Failed to update user profile.' }
    )
    return sanitizeProfileImageField(user)
  },

  async listSocialAuthAccounts(): Promise<DashboardSocialAuthAccount[]> {
    const response = await request<DashboardSocialAuthAccountsResponse>(
      '/auth/social/accounts',
      undefined,
      { fallbackMessage: 'Failed to load social account status.' }
    )
    return response.accounts || []
  },

  async startSocialAuthLink(
    provider: string,
    stateMetadata?: Record<string, string>
  ): Promise<DashboardSocialAuthStartResponse> {
    return request<DashboardSocialAuthStartResponse>(
      `/auth/social/${encodeURIComponent(provider)}/start`,
      {
        method: 'POST',
        body: JSON.stringify({
          intent: 'link',
          state_metadata: stateMetadata || {},
        }),
      },
      { fallbackMessage: `Failed to start ${provider} link flow.` }
    )
  },

  async unlinkSocialAuth(provider: string): Promise<DashboardSocialAuthUnlinkResponse> {
    return request<DashboardSocialAuthUnlinkResponse>(
      `/auth/social/${encodeURIComponent(provider)}`,
      { method: 'DELETE' },
      { fallbackMessage: `Failed to unlink ${provider} social account.` }
    )
  },

  async listSocialAuthAudit(limit = 20): Promise<DashboardSocialAuthAuditEvent[]> {
    const response = await request<DashboardSocialAuthAuditResponse>(
      `/auth/social/audit?limit=${encodeURIComponent(String(limit))}`,
      undefined,
      { fallbackMessage: 'Failed to load social auth audit history.' }
    )
    return response.events || []
  },

  async uploadProfileImage(file: File): Promise<string> {
    const formData = new FormData()
    formData.append('file', file)

    const response = await request<DashboardUploadImageResponse>(
      '/upload/identity-image',
      {
        method: 'POST',
        body: formData,
      },
      { fallbackMessage: 'Failed to upload profile image.', maxResponseBytes: 1024 * 1024 }
    )
    if (!response?.url) {
      throw new Error('Upload response missing image URL.')
    }
    return response.url
  },

  async listApiKeys(): Promise<DashboardApiKey[]> {
    const response = await request<{ keys: DashboardApiKey[] }>(
      '/users/me/api-keys',
      undefined,
      { fallbackMessage: 'Failed to load API keys.' }
    )
    return response.keys || []
  },

  async createApiKey(data: DashboardCreateApiKey): Promise<DashboardCreateApiKeyResponse> {
    return request<DashboardCreateApiKeyResponse>(
      '/users/me/api-keys',
      {
        method: 'POST',
        body: JSON.stringify(data),
      },
      { fallbackMessage: 'Failed to create API key.' }
    )
  },

  async updateApiKey(keyId: string, data: DashboardUpdateApiKey): Promise<DashboardApiKey> {
    return request<DashboardApiKey>(
      `/users/me/api-keys/${keyId}`,
      {
        method: 'PUT',
        body: JSON.stringify(data),
      },
      { fallbackMessage: 'Failed to update API key.' }
    )
  },

  async deleteApiKey(keyId: string): Promise<void> {
    await request<void>(
      `/users/me/api-keys/${keyId}`,
      { method: 'DELETE' },
      { fallbackMessage: 'Failed to revoke API key.' }
    )
  },

  async listAiInstances(skip = 0, limit = 100): Promise<DashboardAIInstance[]> {
    const query = new URLSearchParams({
      skip: String(skip),
      limit: String(limit),
    })
    const response = await request<DashboardAIInstance[]>(
      `/ai-instances/?${query.toString()}`,
      undefined,
      { fallbackMessage: 'Failed to load AI instances.' }
    )
    return Array.isArray(response)
      ? response.map((item) => reconcileAIProfileImageResponse(item))
      : []
  },

  async listAiInstanceTokens(aiInstanceId: string): Promise<DashboardAIInstanceToken[]> {
    const response = await request<{ tokens: DashboardAIInstanceToken[] }>(
      `/ai-instances/${encodeURIComponent(aiInstanceId)}/tokens`,
      undefined,
      { fallbackMessage: 'Failed to load AI tokens.' }
    )
    return response.tokens || []
  },

  async createAiInstanceToken(
    aiInstanceId: string,
    data: DashboardCreateAIInstanceToken
  ): Promise<DashboardCreateAIInstanceTokenResponse> {
    return request<DashboardCreateAIInstanceTokenResponse>(
      `/ai-instances/${encodeURIComponent(aiInstanceId)}/tokens`,
      {
        method: 'POST',
        body: JSON.stringify(data),
      },
      { fallbackMessage: 'Failed to create AI token.' }
    )
  },

  async deleteAiInstanceToken(aiInstanceId: string, tokenId: string): Promise<void> {
    await request<void>(
      `/ai-instances/${encodeURIComponent(aiInstanceId)}/tokens/${encodeURIComponent(tokenId)}`,
      { method: 'DELETE' },
      { fallbackMessage: 'Failed to revoke AI token.' }
    )
  },

  async listProcessors(skip = 0, limit = 100): Promise<DashboardProcessorUnit[]> {
    const query = new URLSearchParams({
      skip: String(skip),
      limit: String(limit),
    })
    const response = await request<DashboardProcessorUnit[]>(
      `/processors/?${query.toString()}`,
      undefined,
      { fallbackMessage: 'Failed to load processors.' }
    )
    return Array.isArray(response) ? response : []
  },

  async getRuntimeFlags(): Promise<DashboardRuntimeFlags> {
    return request<DashboardRuntimeFlags>(
      '/system/runtime-flags',
      undefined,
      { fallbackMessage: 'Failed to load runtime flags.' }
    )
  },

  async updateRuntimeFlags(data: DashboardUpdateRuntimeFlags): Promise<DashboardRuntimeFlags> {
    return request<DashboardRuntimeFlags>(
      '/system/runtime-flags',
      {
        method: 'PUT',
        body: JSON.stringify(data),
      },
      { fallbackMessage: 'Failed to update runtime flags.' }
    )
  },

  async getDashboardMetrics(options: DashboardMetricsRequestOptions = {}): Promise<DashboardMetrics> {
    const params = new URLSearchParams()
    if (options.includeUsage === true) {
      params.set('include_usage', 'true')
    }
    if (options.includeUsageDetails === true) {
      params.set('include_usage_details', 'true')
    }
    const suffix = params.toString()
    return request<DashboardMetrics>(
      `/dashboard/metrics${suffix ? `?${suffix}` : ''}`,
      undefined,
      { fallbackMessage: 'Failed to load dashboard metrics.' }
    )
  },


  async getMonthlyCostControl(month?: string): Promise<DashboardCostControlSummary> {
    const suffix = month ? `?month=${encodeURIComponent(month)}` : ''
    return request<DashboardCostControlSummary>(
      `/dashboard/cost-control/monthly${suffix}`
    )
  },

  async upsertSessionCostAttribution(
    sessionId: string,
    data: DashboardSessionCostAttributionUpsert
  ): Promise<DashboardCostMutationReceipt> {
    return request<DashboardCostMutationReceipt>(
      `/dashboard/cost-control/sessions/${encodeURIComponent(sessionId)}/attribution`,
      { method: 'PUT', body: JSON.stringify(data) }
    )
  },

  async upsertCostFxRate(data: DashboardFxRateUpsert): Promise<DashboardCostMutationReceipt> {
    return request<DashboardCostMutationReceipt>(
      '/dashboard/cost-control/fx-rates',
      { method: 'PUT', body: JSON.stringify(data) }
    )
  },

  async importProviderBilling(
    data: DashboardProviderBillingImportRequest
  ): Promise<DashboardCostImportReceipt> {
    return request<DashboardCostImportReceipt>(
      '/dashboard/cost-control/imports/provider-billing',
      { method: 'POST', body: JSON.stringify(data) }
    )
  },

  async importOperatingCosts(
    data: DashboardOperatingCostImportRequest
  ): Promise<DashboardCostImportReceipt> {
    return request<DashboardCostImportReceipt>(
      '/dashboard/cost-control/imports/operating-costs',
      { method: 'POST', body: JSON.stringify(data) }
    )
  },

  async upsertProviderBillingStatement(
    data: DashboardProviderBillingStatementUpsert
  ): Promise<DashboardCostMutationReceipt> {
    return request<DashboardCostMutationReceipt>(
      '/dashboard/cost-control/provider-statements',
      { method: 'PUT', body: JSON.stringify(data) }
    )
  },

  async createOperatingCost(data: DashboardOperatingCostCreate): Promise<DashboardCostMutationReceipt> {
    return request<DashboardCostMutationReceipt>(
      '/dashboard/cost-control/operating-costs',
      { method: 'POST', body: JSON.stringify(data) }
    )
  },

  async upsertCostBudget(data: DashboardBudgetPolicyUpsert): Promise<DashboardCostMutationReceipt> {
    return request<DashboardCostMutationReceipt>(
      '/dashboard/cost-control/budgets',
      { method: 'PUT', body: JSON.stringify(data) }
    )
  },

  async getCacheMonitor(query: URLSearchParams, signal?: AbortSignal): Promise<CacheMonitorReport> {
    return request<CacheMonitorReport>(`/dashboard/cache-monitor?${query}`, { signal, cache: 'no-store' })
  },

  async getRuntimeMonitor(limit = 100): Promise<DashboardRuntimeMonitorResponse> {
    const safeLimit = Number.isFinite(limit) ? Math.max(1, Math.min(Math.trunc(limit), 500)) : 100
    return request<DashboardRuntimeMonitorResponse>(
      `/dashboard/runtime-monitor?limit=${encodeURIComponent(String(safeLimit))}`,
      undefined,
      { fallbackMessage: 'Failed to load runtime monitor.' }
    )
  },

  async cancelRuntimeMonitorExecution(executionId: string): Promise<DashboardRuntimeMonitorControlResponse> {
    return request<DashboardRuntimeMonitorControlResponse>(
      `/dashboard/runtime-monitor/executions/${encodeURIComponent(executionId)}/cancel`,
      { method: 'POST' },
      { fallbackMessage: 'Failed to cancel runtime execution.' }
    )
  },

  async cancelRuntimeMonitorSession(sessionId: string): Promise<DashboardRuntimeMonitorControlResponse> {
    return request<DashboardRuntimeMonitorControlResponse>(
      `/dashboard/runtime-monitor/sessions/${encodeURIComponent(sessionId)}/cancel`,
      { method: 'POST' },
      { fallbackMessage: 'Failed to cancel runtime session.' }
    )
  },

  async cancelRuntimeMonitorAll(): Promise<DashboardRuntimeMonitorControlResponse> {
    return request<DashboardRuntimeMonitorControlResponse>(
      '/dashboard/runtime-monitor/cancel-all',
      { method: 'POST' },
      { fallbackMessage: 'Failed to cancel active runtime sessions.' }
    )
  },

  async listBackendLogs(query: DashboardBackendLogQuery = {}): Promise<DashboardBackendLogListResponse> {
    const params = new URLSearchParams()
    if (query.level) params.set('level', query.level)
    if (query.service) params.set('service', query.service)
    if (query.since) params.set('since', query.since)
    if (query.until) params.set('until', query.until)
    if (query.execution_id) params.set('execution_id', query.execution_id)
    if (query.openai_response_id) params.set('openai_response_id', query.openai_response_id)
    if (query.response_status) params.set('response_status', query.response_status)
    if (typeof query.before_id === 'number' && Number.isFinite(query.before_id)) {
      params.set('before_id', String(Math.trunc(query.before_id)))
    }
    if (typeof query.limit === 'number' && Number.isFinite(query.limit)) {
      params.set('limit', String(Math.trunc(query.limit)))
    }

    const suffix = params.toString()
    return request<DashboardBackendLogListResponse>(
      `/system/logs/entries${suffix ? `?${suffix}` : ''}`,
      undefined,
      { fallbackMessage: 'Failed to load backend logs.' }
    )
  },
}
