export type DelegatedWorkerActivityStatus =
  | 'processing'
  | 'processing_stale'
  | 'completed_unread'
  | 'completed_delivered'
  | 'completed_seen'
  | 'failed_unread'
  | 'failed_delivered'
  | 'failed_seen'
  | 'cancelled_unread'
  | 'cancelled_delivered'
  | 'cancelled_seen'
  | 'terminal_unread'
  | 'terminal_delivered'
  | 'terminal_seen'

export type DelegatedWorkerCoordinationKind =
  | 'independent'
  | 'single_worker_yield'
  | 'evidence_cohort'

export type DelegatedWorkerCoordinationStatus =
  | 'waiting_on_worker'
  | 'worker_result_available'
  | 'continuation_deferred'
  | 'continuation_queued'
  | 'continuation_running'
  | 'continuation_retrying'
  | 'result_applied'
  | 'closed'

export interface DelegatedWorkerResultNotification {
  semantics?: string
  result_text?: string
  result_summary?: string
  truncated?: boolean
  [key: string]: unknown
}


export interface DelegatedWorkerProgress {
  current_step?: number
  total_steps?: number
  current_node_id?: string | null
  summary?: string | null
  elapsed_seconds?: number
  last_update_age_seconds?: number
  [key: string]: unknown
}

export interface DelegatedWorkerActivityItem {
  ticket_id: string
  worker_ai_id?: string | null
  worker_name?: string | null
  worker_session_id?: string | null
  worker_session_name?: string | null
  parent_session_id?: string | null
  parent_execution_id?: string | null
  status: DelegatedWorkerActivityStatus
  execution_status?: string | null
  unread?: boolean
  terminal?: boolean
  created_at?: string | null
  updated_at?: string | null
  last_checked_at?: string | null
  result_seen_at?: string | null
  parent_completion_report_published_at?: string | null
  parent_completion_report_applied_at?: string | null
  parent_disposition?: 'continue_independent' | 'yield_until_result' | null
  evidence_cohort?: Record<string, unknown> | null
  coordination_kind?: DelegatedWorkerCoordinationKind
  coordination_status?: DelegatedWorkerCoordinationStatus | null
  coordination_active?: boolean
  continuation_execution_id?: string | null
  continuation_enqueued_at?: string | null
  continuation_execution_status?: string | null
  continuation_admission_state?: string | null
  continuation_queue_state?: string | null
  continuation_error_code?: string | null
  continuation_recoverable?: boolean
  continuation_updated_at?: string | null
  continuation_linkage?: Record<string, unknown> | null
  delivered_via_worker_fact?: boolean
  fetch_required?: boolean
  auto_wake_expected?: boolean
  wait_strategy?: string | null
  task_summary?: string | null

  progress?: DelegatedWorkerProgress | null
  result_notification?: DelegatedWorkerResultNotification | null
  [key: string]: unknown
}

export interface DelegatedWorkerActivityResponse {
  session_id: string
  workers: DelegatedWorkerActivityItem[]
}
