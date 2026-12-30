export interface VisualBlockData {
  component?: string
  type?: string
  data?: unknown
  title?: string
  viewport_id?: string
}

export interface ArtifactData {
  title?: string
  viewport_id?: string
  [key: string]: unknown
}

export interface TokenUsageTotals {
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  cached_tokens?: number
  cache_creation_tokens?: number
  reasoning_tokens?: number
  cache_read_tokens?: number
  cache_write_tokens?: number
  [key: string]: unknown
}

export interface TokenBillingComponent {
  key: string
  tokens?: number
  rate_per_million?: number
  cost_usd?: number
  [key: string]: unknown
}

export interface TokenBillingPayload {
  version?: string
  scope?: string
  status?: string
  currency?: string
  model?: string | null
  provider?: string | null
  model_key?: string | null
  cost_usd?: number | null
  display_cost_usd?: string | null
  rate_card_source?: string
  rate_card_version?: string
  usage?: TokenUsageTotals
  rate_card?: Record<string, unknown>
  components?: TokenBillingComponent[]
  note?: string
  priced_entries?: number
  final_entries?: number
  estimated_entries?: number
  unpriced_entries?: number
  total_entries?: number
  coverage_percent?: number
  [key: string]: unknown
}

export interface TokenGridStats {
  used_tokens?: number | null
  capacity_tokens?: number | null
  remaining_tokens?: number | null
  usage_percent?: number | null
}

export interface TokenGridSegment {
  key: string
  tokens: number
}

export interface ContextTokenTracePart {
  order?: number | null
  type?: string | null
  source?: string | null
  estimated_tokens?: number | null
  [key: string]: unknown
}

export interface ContextTokenTracePayload {
  version?: string
  owner?: string
  basis?: string
  scope?: string
  billing_equivalent?: boolean
  counting?: Record<string, unknown>
  totals?: {
    estimated_tokens?: number | null
    part_count?: number | null
    [key: string]: unknown
  }
  by_source?: Record<string, unknown>
  by_type?: Record<string, unknown>
  parts?: ContextTokenTracePart[]
  assembly?: Record<string, unknown>
  [key: string]: unknown
}

export interface ToolContextTraceTool {
  name?: string
  kind?: string | null
  json_path?: string | null
  tokens?: number | null
  bytes?: number | null
  chars?: number | null
  lines?: number | null
  sha256_12?: string | null
  container_index?: number | null
  [key: string]: unknown
}

export interface ToolContextTraceTotals {
  payload_tokens?: number | null
  payload_bytes?: number | null
  payload_chars?: number | null
  payload_lines?: number | null
  logical_tool_count?: number | null
  per_tool_token_sum?: number | null
  container_and_separator_delta_tokens?: number | null
  [key: string]: unknown
}

export interface ToolContextTracePayload {
  version?: string
  basis?: string
  scope?: string
  applied?: boolean
  provider?: string | null
  provider_variant?: string | null
  model?: string | null
  request_field?: string | null
  request_payload_path?: string | null
  conversion_path?: string | null
  counting?: Record<string, unknown>
  estimated_tokens?: number | null
  applied_payload_tokens?: number | null
  payload_bytes?: number | null
  payload_chars?: number | null
  payload_lines?: number | null
  payload_sha256_12?: string | null
  bound_tool_count?: number | null
  bound_tool_names?: string[]
  totals?: ToolContextTraceTotals
  tools?: ToolContextTraceTool[]
  billing_equivalent?: boolean
  omitted_reason?: string | null
  [key: string]: unknown
}

export interface PromptAccountingPayload {
  status?: string | null
  count_policy?: string | null
  tokenizer?: string | null
  provider_measured?: boolean | null
  tools_projection_known?: boolean | null
  estimated_visible_tokens?: number | null
  opaque_replay_items?: number | null
  opaque_replay_tokens?: number | null
  opaque_replay_estimated_tokens?: number | null
  opaque_estimator?: string | null
  opaque_estimator_revision?: string | null
  estimate_is_upper_bound?: boolean | null
  message_tokens?: number | null
  tool_definition_tokens?: number | null
  [key: string]: unknown
}

export interface PromptSnapshotPayload {
  total_tokens?: number | null
  message_tokens?: number | null
  tool_definition_tokens?: number | null
  accounting?: PromptAccountingPayload | null
  limits?: Record<string, unknown>
  [key: string]: unknown
}

export interface TokenUsagePayload {
  version?: string
  iteration?: number
  overflow_recovery_mode?: string
  usage?: TokenUsageTotals
  totals?: TokenUsageTotals
  prompt?: PromptSnapshotPayload | Record<string, unknown>
  context?: ContextTokenTracePayload | Record<string, unknown>
  tools?: Record<string, unknown>
  tool_context?: ToolContextTracePayload | Record<string, unknown>
  iterations?: Array<Record<string, unknown>>
  [key: string]: unknown
}

export interface TokenGridPayload {
  version?: string
  scope?: string
  overflow_recovery_mode?: string
  grid?: TokenGridStats

  grid_metric?: 'turn_provider_usage' | 'prompt_occupancy'
  prompt_snapshot?: PromptSnapshotPayload | Record<string, unknown>
  segments?: TokenGridSegment[]
  totals?: TokenUsageTotals | null
  step?: number
  processor_name?: string | null
  iteration?: number
  context_token_trace?: ContextTokenTracePayload | Record<string, unknown>
  tool_context_trace?: ToolContextTracePayload | Record<string, unknown>
  [key: string]: unknown
}

/** One option offered by an ASK question. */
export interface AskQuestionOption {
  label: string
  description: string
}

/**
 * One ASK question. `header` is at most 12 characters, is unique within the
 * call, and is the key the answer must be submitted under.
 */
export interface AskQuestion {
  question: string
  header: string
  multi_select?: boolean
  options: AskQuestionOption[]
}

/** One answer submitted back through POST /conversation/hitl/resolve. */
export interface AskAnswer {
  header: string
  selected?: string[]
  /** Free text when the owner picked none of the offered options. */
  other?: string | null
  notes?: string | null
}

export interface SSEEventData {
  event?: string
  type?: string
  event_id?: string
  id?: string
  data?: Record<string, unknown>
  // Session fields
  session_id?: string
  name?: string
  message_count?: number
  // Execution response fields
  execution_id?: string
  turn_id?: string
  events_url?: string
  // Processor fields
  is_terminal?: boolean
  is_graph_terminal?: boolean
  group_id?: string
  node_id?: string
  node_name?: string
  processor_name?: string
  processor_id?: string
  processor_type?: string
  step?: number
  expected_nodes?: string[]
  sequence?: number
  status?: string
  // Tool fields
  tool_name?: string
  tool_call_id?: string
  call_id?: string
  tool_args?: Record<string, unknown>
  arguments?: Record<string, unknown>
  partial_arguments?: string
  /** Characters added since the previous tool_call_partial for this call. */
  partial_arguments_delta?: string
  partial_arguments_length?: number
  result?: unknown
  output?: unknown
  output_type?: string
  preview?: unknown
  estimated_time_seconds?: number
  progress_trackable?: boolean
  hide_tool_call?: boolean
  saved_images?: Array<Record<string, unknown> | string>
  saved_videos?: Array<Record<string, unknown> | string>
  saved_audios?: Array<Record<string, unknown> | string>
  artifact_data?: Record<string, unknown>
  provider?: string
  native_tool_provider?: string
  provider_native_tool_name?: string
  attribution_provider?: string
  usage_observability?: string
  // Content fields
  content?: string
  token?: string
  cognitive_state?: string
  /** True when `content` is a provider-owned append-only thinking delta. */
  thinking_delta?: boolean
  /** True when `content` is one complete reasoning block (non-streaming round). */
  thinking_snapshot?: boolean
  /** True when `content` starts a distinct provider-authored reasoning item. */
  new_thinking_item?: boolean
  delta?: {
    text?: string
    type?: string
    image_url?: { url?: string }
    image?: { url?: string }
  }
  // Visual block fields
  visual_block?: VisualBlockData | Record<string, unknown>
  component?: string
  title?: string
  viewport_id?: string
  artifact?: ArtifactData | Record<string, unknown>
  // HITL fields
  checkpoint_id?: string
  // 'approval' (tool gate) | 'question' (ASK) | 'input_required' | 'review'.
  interrupt_type?: string
  input_type?: string
  // Flat approval choices, e.g. ['approve', 'reject']. For interrupt_type
  // 'question' this is a degraded projection of the first question's labels —
  // read `questions` instead, never this.
  choices?: string[]
  // ASK question set. Present only when interrupt_type === 'question'.
  questions?: AskQuestion[]
  pending_output?: unknown
  skeleton_args?: Record<string, unknown>
  risk_level?: string
  resume_token?: string
  source_node_id?: string
  continue_node_id?: string
  reject_node_id?: string
  timeout_seconds?: number
  prompt?: string
  // Error fields
  detail?: string
  error?: { message?: string; [key: string]: unknown } | string
  error_type?: string
  traceback?: string
  message?: string
  // Interrupted terminal fields
  persistable_processors?: Array<Record<string, unknown>>
  terminal_processors?: Array<Record<string, unknown>>
  reason?: string
  reason_category?: string
  reason_policy?: Record<string, unknown>
  openai_response_id?: string
  response_status?: string
  request_id?: string
  // Pre-payload provider retry fields (provider_retry / transport_reconnecting)
  attempt?: number
  limit?: number
  max_attempts?: number
  delay_seconds?: number
  provider_error_code?: string
  retry_provenance?: Array<Record<string, unknown>>
  should_persist_interrupted?: boolean
  // Execution time tracking
  execution_time_ms?: number
  total_tokens?: number
  usage?: TokenUsageTotals
  token_usage?: TokenUsagePayload
  token_grid?: TokenGridPayload
  context_token_trace?: ContextTokenTracePayload
  tool_context_trace?: ToolContextTracePayload
  billing?: TokenBillingPayload
  version?: string
  scope?: string
  grid?: TokenGridStats
  segments?: TokenGridSegment[]
  totals?: TokenUsageTotals
  [key: string]: unknown
}

export interface SSEEvent {
  event?: string
  type?: string
  id?: string
  event_id?: string
  data?: SSEEventData
}
