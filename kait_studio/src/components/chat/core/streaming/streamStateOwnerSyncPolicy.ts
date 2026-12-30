const STREAM_STATE_OWNER_SYNC_EXCLUDED_EVENTS = new Set([
  'input_consumed',
  'input_injection',
  'thinking',
  'tool_call_start',
  'tool_call_partial',
  'tool_call',
  'native_tool_call',
  'parallel_group_start',
  'node_start',
  'processor_start',
  'pipeline_start',
  'session_compaction_status',
  'compaction_boundary_restart',
  'provider_retry',
  // Re-entry events patch projection metadata only. Pulling the owner back
  // into the in-memory stream state after them is churn, and it was the path
  // that made a snapshot-shrunk owner the new live authority for the rest of
  // the turn.
  'execution_reentry_snapshot',
  'execution_reentry_journal_delta',
  'execution_reentry_reset_required',
])

export function shouldSyncStreamStateFromOwner(eventType: string | null | undefined): boolean {
  const normalizedEventType = typeof eventType === 'string' ? eventType.trim() : ''
  return !STREAM_STATE_OWNER_SYNC_EXCLUDED_EVENTS.has(normalizedEventType)
}
