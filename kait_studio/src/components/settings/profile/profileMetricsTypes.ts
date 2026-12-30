export interface ProfileMetricDailyPoint {
  date: string
  value: number
}

export interface ProfileTopAIMetric {
  ai_instance_id?: string | null
  name: string
  message_count: number
  session_count: number
  share_ratio: number
}

export interface ProfileActivityMetrics {
  messages_7d: number
  messages_30d: number
  sessions_7d: number
  sessions_30d: number
  active_days_30d: number
  avg_processing_time_ms_30d?: number | null
  processing_time_sample_rows_30d?: number
  daily_messages_14d: ProfileMetricDailyPoint[]
  top_ai?: ProfileTopAIMetric | null
  top_ais?: ProfileTopAIMetric[]
}

export interface ProfileJourneyMetrics {
  created_at?: string | null
  days_since_signup: number
}

export interface ProfileUsageTotals {
  threads_total: number
  turns_total: number
  threads_30d: number
  turns_30d: number
  avg_threads_per_day_30d: number
  avg_turns_per_day_30d: number
}

export interface ProfileUsageTokenPoint {
  bucket_start: string
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

export interface ProfileUsageTokenWindowTotals {
  input_tokens: number
  output_tokens: number
  cached_tokens: number
  reasoning_tokens: number
}

export interface ProfileUsageTokenTypeBreakdown {
  hourly_24h: ProfileUsageTokenPoint[]
  daily_30d: ProfileUsageTokenPoint[]
  totals_30d?: ProfileUsageTokenWindowTotals
}

export interface ProfileUsageDataQuality {
  assistant_rows_30d: number
  ledger_rows_30d: number
  witnessed_usage_rows_30d: number
  witnessed_input_tokens_30d: number
  witnessed_output_tokens_30d: number
  unreconciled_input_tokens_30d: number
  unreconciled_output_tokens_30d: number
  unreconciled_sessions_30d: number
  ledger_reconciliation_ratio_30d: number | null
  runtime_authored_rows_30d: number
  threads_without_turn_30d?: number
  unknown_client_ratio_30d: number
  notes: string[]
}

export interface ProfileUsageClientBucket {
  client: string
  value: number
}

export interface ProfileUsageClientDailyPoint {
  date: string
  buckets: ProfileUsageClientBucket[]
}

/** 30d product activity split by client bucket. */
export interface ProfileUsageActivityByClient30d {
  daily_threads: ProfileUsageClientDailyPoint[]
  daily_turns: ProfileUsageClientDailyPoint[]
}

export interface ProfileUsageMetrics {
  totals: ProfileUsageTotals
  token_type_breakdown: ProfileUsageTokenTypeBreakdown
  /** 30d daily series that is populated even when token details are off. */
  activity_by_client_30d?: ProfileUsageActivityByClient30d
  data_quality: ProfileUsageDataQuality
}

export interface ProfileDashboardMetrics {
  generated_at: string
  journey: ProfileJourneyMetrics
  activity: ProfileActivityMetrics
  usage?: ProfileUsageMetrics
}

export type ProfileMetricsState =
  | { status: 'idle' | 'loading'; data: null; error: null }
  | { status: 'ready'; data: ProfileDashboardMetrics; error: null }
  | { status: 'error'; data: null; error: string }

export interface ProfileSummaryItem {
  key: string
  label: string
  value: string
  sublabel?: string
}

export interface ProfileInsightItem {
  key: string
  label: string
  value: string
  sublabel?: string
}

export interface ProfileActivityDay {
  key: string
  date: string
  label: string
  value: number
  level: 0 | 1 | 2 | 3 | 4
}

export interface ProfileMetricsProjection {
  summaryItems: ProfileSummaryItem[]
  activityDays: ProfileActivityDay[]
  insights: ProfileInsightItem[]
  topAis: ProfileTopAIMetric[]
}
