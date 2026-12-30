/**
 * Error ledger read/ack contract.
 *
 * Mirrors `kait_os_main/routers/system/error_ledger.py`. The one thing to keep
 * in mind while reading these types: an ack is not a fix. `status` never leaves
 * the listing, it only moves between `new` -> `acknowledged` -> `recurred_after_ack`,
 * and the last of those is the ledger reporting that the recorded action failed.
 */

export type ErrorLedgerStatus = 'new' | 'acknowledged' | 'recurred_after_ack'
export type ErrorLedgerSeverity = 'blocking' | 'degraded' | 'watch' | 'benign'
export type ErrorLedgerFault = 'ours' | 'provider' | 'user' | 'unknown'
export type ErrorLedgerDetail = 'compact' | 'full'

export interface ErrorLedgerExplanation {
  title: string
  what_happened: string
  why: string
  whose_fault: ErrorLedgerFault | string
  impact: string
  where_to_look: string
  severity: ErrorLedgerSeverity | string
  rule_id: string
  confidence: 'confirmed' | 'heuristic' | string
}

export interface ErrorLedgerAckView {
  fingerprint: string
  acknowledged_at: string
  acknowledged_by: string
  ack_note: string
  ack_action_taken?: string | null
  seen_through_last_seen_at: string
  seen_through_occurrence_count: number
  prior_ack_count: number
}

export interface ErrorLedgerRecurrenceView {
  acknowledged_at: string
  /** The note that has now been disproven, echoed back verbatim. */
  ack_note: string
  occurrences_after_ack: number
  first_recurrence_at: string
  verdict: string
}

export interface ErrorLedgerFixBrief {
  fingerprint: string
  summary: string
  evidence: string[]
  suspect_files: string[]
  /** Previous ack notes: actions already tried and already failed. */
  prior_attempts: string[]
  proposed_checks: string[]
  delegation_prompt: string
}

export interface ErrorLedgerGroup {
  fingerprint: string
  explanation: ErrorLedgerExplanation
  error_category: string
  occurrence_count: number
  incident_count: number
  first_seen: string
  last_seen: string
  affected_sessions: number
  affected_ai_instances: number
  affected_executions: number
  layers_touched: string[]
  providers: string[]
  models: string[]
  status: ErrorLedgerStatus | string
  ack?: ErrorLedgerAckView | null
  recurrence?: ErrorLedgerRecurrenceView | null
  /** Compact rows carry the flags; only an expanded row carries the evidence. */
  has_traceback: boolean
  has_fix_brief: boolean
  representative_traceback?: string | null
  raw_sample: string[]
  fix_brief?: ErrorLedgerFixBrief | null
}

export interface ErrorLedgerSuppressionCount {
  pattern: string
  count: number
}

export type ErrorLedgerSourceIntegrityStatus = 'readable' | 'incomplete' | 'no_data'

export interface ErrorLedgerSourceIntegrity {
  status: ErrorLedgerSourceIntegrityStatus
  files_read: number
  files_unavailable: number
  duplicate_files: number
  bytes_read: number
  lines_read: number
  records_read: number
  blank_lines: number
  malformed_lines: number
  invalid_utf8_lines: number
  non_object_lines: number
  oversized_lines: number
  unterminated_lines: number
  partial_tail_lines: number
  source_changed: number
  capped_markers: number
  writer_loss_markers?: number
}

export interface ErrorLedgerResponse {
  generated_at: string
  trace_files: string[]

  /** Absent when talking to an older backend; absence means unknown, not readable. */
  source_integrity?: ErrorLedgerSourceIntegrity
  since_seconds?: number | null
  include_warning_tier: boolean
  scanned_count: number
  considered_count: number
  suppressed_count: number
  suppression_breakdown: ErrorLedgerSuppressionCount[]
  out_of_scope_count: number
  outside_window_count: number
  incident_count: number
  group_count: number
  truncated: boolean
  groups: ErrorLedgerGroup[]
}

export interface ErrorLedgerQuery {
  sinceSeconds?: number | null
  includeWarningTier?: boolean
  limit?: number
  detail?: ErrorLedgerDetail
}

export interface ErrorLedgerAckRequest {
  fingerprint: string
  /** Required by the backend. What was actually tried, not "it is fixed". */
  ack_note: string
  ack_action_taken?: string | null
}

export interface ErrorLedgerAckResponse {
  fingerprint: string
  status: ErrorLedgerStatus | string
  ack: ErrorLedgerAckView
  recurrence?: ErrorLedgerRecurrenceView | null
}
