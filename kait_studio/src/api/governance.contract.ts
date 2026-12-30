export interface GovernanceAssignmentRecord {
  assignment_id: string
  user_id: string
  scope_type: string
  scope_id: string
  mode_id: string
  enabled: boolean
  target_config: Record<string, unknown>
  actor_config: Record<string, unknown>
  context_config: Record<string, unknown>
  decision_config: Record<string, unknown>
  guard_config: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface GovernanceDecisionRecord {
  decision_id: string
  assignment_id: string
  user_id: string
  session_id: string
  mode_id: string
  target_ai_instance_id: string
  mode_ai_instance_id: string
  trigger_type: string
  trigger_ref: Record<string, unknown>
  action: 'noop' | 'inject'
  confidence?: number | null
  reason?: string | null
  message_payload?: unknown
  cycle_index: number
  status: 'decided' | 'applied' | 'skipped' | 'failed'
  raw_output?: unknown
  error_info?: Record<string, unknown> | null
  created_at: string
}

export interface GovernanceSessionRuntimeStatus {
  governance_bundle_enabled: boolean
  evaluator_enabled: boolean
  audit_enabled: boolean
  synthetic_turn_enabled: boolean
}

export interface GovernanceSessionAssignmentResponse {
  session_id: string
  target_ai_instance_id: string
  assignment: GovernanceAssignmentRecord | null
  recent_decisions: GovernanceDecisionRecord[]
  runtime_status: GovernanceSessionRuntimeStatus
}

export interface GovernanceSessionAssignmentUpsertRequest {
  enabled?: boolean
  supervisor_ai_instance_id?: string | null
  context_config?: Record<string, unknown> | null
  decision_config?: Record<string, unknown> | null
  guard_config?: Record<string, unknown> | null
}
