import type { AIInstance, PipelineGraph } from './aiCore.contract'
import type { DelegatedWorkerActivityItem } from './delegatedWorkerActivity.contract'

// ==================== Conversation Types ====================
export interface Session {
  session_id: string  // Primary key from backend
  id?: string  // Alias for session_id
  ai_instance_id?: string
  owner_id?: string
  name?: string | null
  created_at?: string
  updated_at?: string
  message_count?: number
  display_message_count?: number
  last_message_time?: string | null
  duration_minutes?: number
  preview?: string | null
  execution_status?: 'queued' | 'streaming' | 'hitl' | 'completed' | 'error' | 'failed' | 'interrupted' | 'timeout' | null
  delivery_status?: 'pending' | 'persisted' | 'failed' | null
  runtime_execution_source?: 'chat' | 'trigger' | 'delegation' | null
  runtime_active_count?: number
  runtime_active_execution_ids?: string[]
  runtime_active_execution_sources?: Record<string, string>
  runtime_pending_input_count?: number
  runtime_pending_input_revision?: number
  runtime_pending_hitl_request?: Record<string, unknown> | null
  [key: string]: unknown
}


export interface SessionListResponse {
  ai_instance_id: string
  sessions: Session[]
  total_count?: number
  filters_applied?: Record<string, number | null | undefined>
  message?: string
}

export interface ConversationResultDescriptor {
  id: string
  filename: string
  media_type: string
  byte_count: number
}

export interface Message {
  result?: ConversationResultDescriptor | null
  results?: ConversationResultDescriptor[]
  message_id?: string  // Primary key from backend
  id?: string  // Alias
  session_id?: string
  sender_type?: 'user' | 'assistant' | 'system'
  role?: 'user' | 'assistant' | 'system'  // Alias for sender_type
  content: string | unknown  // Can be UCF (array) or string
  message_metadata?: Record<string, unknown>
  metadata?: Record<string, unknown>  // Alias
  message_order?: number | null
  timestamp?: string
  created_at?: string
  [key: string]: unknown
}

export const DEFAULT_SESSION_HISTORY_OPEN_LIMIT = 64
export const DEFAULT_SESSION_HISTORY_PAGE_LIMIT = 200
export const MAX_SESSION_HISTORY_OPEN_LIMIT = 1000

export interface SessionHistoryOptions {
  limit?: number
  signal?: AbortSignal
}


export interface SessionHistoryPageBeforeOptions extends SessionHistoryOptions {
  beforeMessageOrder: number
}

export interface SessionHistoryPageResponse {
  session_id: string
  items: Message[]
  limit: number
  before_message_order: number
  oldest_message_order?: number | null
  newest_message_order?: number | null
  next_before_message_order?: number | null
  has_more: boolean
}


export interface SessionCollaborationParticipant {
  key: string
  kind: 'owner_user' | 'external_user'
  id?: string | null
  name?: string | null
}

export interface SessionCollaborationActivityItem {
  key: string
  actor_kind: 'owner_user' | 'external_user' | 'resident_ai' | 'worker_fact' | 'tool_result'
  actor_id?: string | null
  actor_name?: string | null
  content: string
  timestamp?: string | null
  message_order?: number | null
}

export type SessionCollaborationUnavailableSource = 'history' | 'workers'

export interface SessionCollaborationResponse {
  schema: 'kait.session_collaboration_projection.v1'
  session_id: string
  lead_ai_instance_id?: string | null
  participants: SessionCollaborationParticipant[]
  activity: SessionCollaborationActivityItem[]
  workers: DelegatedWorkerActivityItem[]
  history_limit: number
  activity_limit: number
  worker_limit: number
  unavailable_sources: SessionCollaborationUnavailableSource[]
}

export interface SessionCollaborationOptions {
  historyLimit?: number
  activityLimit?: number
  workerLimit?: number
  workerScanLimit?: number
  signal?: AbortSignal
}

export interface SessionObservedExternalActor {
  id: string
  name?: string | null
  last_seen_at?: string | null
  last_message_order: number
}

export interface SessionObservedActorScope {
  kind: 'recent_durable_rows'
  scan_limit: number
  scanned_rows: number
  truncated: boolean
}

export interface SessionObservedActorResponse {
  schema: 'kait.session_observed_actors.v1'
  session_id: string
  observed_external_actors: SessionObservedExternalActor[]
  observation_scope: SessionObservedActorScope
}

export interface SSEEvent {
  event: string
  data: unknown
}

export interface HitlResolveResponse {
  status: string
  delivery?: 'live_waiter' | 'linked_successor'
  resume_token: string
  approved: boolean
  tool_name?: string | null
  message?: string
  continuation_execution_id?: string | null
  session_admission_state?: string | null
  enqueued?: boolean
}

export interface HitlResolveBinding {
  session_id?: string
  execution_id?: string
}

export interface ResumeFromCheckpointRequest {
  checkpoint_id: string
  execution_id?: string
  user_response?: Record<string, unknown>
  approved?: boolean
}

export interface UpdateSessionData {
  name?: string
  summary?: string
  is_pinned?: boolean
}

export interface SaveInterruptedMessageRequest {
  session_id: string
  user_message?: string | unknown
  content: string | unknown
  ai_instance_id?: string
  processor_pipeline?: Record<string, unknown>[]
  cognitive_segments?: Record<string, unknown>[]
  user_metadata?: Record<string, unknown>
  processing_time_ms?: number
}

export interface ConversationTokenPreviewRequest {
  ai_instance_id: string
  user_message: string | Array<Record<string, unknown>>
  attachments?: Array<Record<string, unknown>>
  viewport_summary?: string | null
}

export interface ConversationTokenPreviewResponse {
  draft_tokens: number
  model?: string | null
  tokenizer: string
  exactness: 'tokenizer' | 'heuristic'
}

export interface TokenLedgerEntry {
  ledger_id?: string | null
  session_id?: string | null
  user_id?: string | null
  ai_instance_id?: string | null
  message_id?: string | null
  sender_type?: string
  message_order?: number | null
  turn_index?: number | null
  iteration?: number | null
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  cached_tokens?: number
  reasoning_tokens?: number
  cumulative_input_tokens?: number
  cumulative_output_tokens?: number
  cumulative_total_tokens?: number
  token_usage?: Record<string, unknown> | null
  token_grid?: Record<string, unknown> | null
  billing?: Record<string, unknown> | null
  created_at?: string | null
  source?: string | null
  [key: string]: unknown
}

export interface TokenLedgerHistoryResponse {
  session_id: string
  summary: Record<string, unknown>
  entries: TokenLedgerEntry[]
}


export type SessionGoalLifecycleAction = 'pause' | 'resume' | 'clear'

export interface SessionGoalLifecycleRequest {
  action: SessionGoalLifecycleAction
  goal_id?: string
  notes?: string
}

export interface PlanStatusProjection {
  schema?: 'kait.plan_status_projection.v1' | string
  scope?: string
  scope_key?: string
  status?: string
  title?: string
  summary?: string
  version?: number
  plan_id?: string
  current_step_index?: number
  display_outline?: Record<string, unknown>
  progress?: Record<string, unknown>
  pulse?: Record<string, unknown>
  updated_at?: string
  [key: string]: unknown
}

export interface SessionPlanningProjection {
  schema?: 'kait.session_planning_projection.v1' | string
  session_id: string
  scope?: 'session' | string
  scope_key?: string
  status?: 'active' | 'empty' | string
  plan_found?: boolean
  goal_found?: boolean
  plan_status_projection?: PlanStatusProjection
  goal?: Record<string, unknown> | null
  goal_action?: string
  goal_status?: string
  goal_id?: string
  objective?: string
  goal_version?: number
  updated_at?: string
  source?: string

  selected_scope_key?: string
  selected_goal_scope_key?: string
  [key: string]: unknown
}

export interface SessionPlanningProjectionResponse {
  session_id: string
  planning_projection: SessionPlanningProjection
}

export interface SessionGoalLifecycleResponse {
  success: boolean
  session_id: string
  scope_key?: string | null
  goal_action: SessionGoalLifecycleAction | string
  goal_status?: string | null
  goal_id?: string | null
  goal?: Record<string, unknown> | null
  removed?: boolean
  noop?: boolean
  changed?: Record<string, unknown> | null
  continuation_scheduled?: boolean
  message?: string | null
  result: Record<string, unknown>
  planning_projection?: SessionPlanningProjection | null
}


// ==================== AI Creator Types ====================
export interface CreateAIFromNLRequest {
  message: string
  options?: {
    preferred_model?: string
    preferred_provider?: string
    max_nodes?: number
    min_quality_threshold?: number
  }
}

export interface CreateAIFromNLResponse {
  success: boolean
  ai_instance?: AIInstance
  graph?: PipelineGraph
  quality_score?: number
  suggestions?: string[]
  errors?: string[]
}

// ==================== Ephemeral Session Types ====================
export interface EphemeralSession {
  session_id: string
  owner_id: string
  created_at: string
  ttl_seconds: number
  message_count: number
}

export interface EphemeralStats {
  total_sessions: number
  total_messages: number
  active_sessions: number
}

export interface GraphTestResult {
  output: unknown
  processing_time_ms: number
  node_outputs: Record<string, unknown>
}

export interface GalleryQueryParams {
  aiInstanceId: string
  sessionId: string
  message: string
  attachments?: unknown[]
  metadata?: Record<string, unknown>
  onEvent: (event: SSEEvent) => void
  signal?: AbortSignal
}

// ==================== Corpus Types ====================
export type CorpusContextProjection = 'content' | 'index' | 'none'
export type CorpusEdgeProvenance = 'manual' | 'wikilink' | 'hierarchy' | 'mined'

export interface NeuralImprint {
  imprint_id?: string  // Backend field name
  id?: string  // Alias
  processor_id?: string
  name: string
  content?: string
  imprint_type: string
  context_projection?: CorpusContextProjection
  node_type?: string
  imprint_metadata?: Record<string, unknown>
  parent_id?: string | null
  embed_enabled?: boolean
  embed_inherited?: boolean
  embed_status?: string
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface CreateNeuralImprintData {
  name: string
  content?: string
  imprint_type: string
  context_projection?: CorpusContextProjection
  node_type?: string
  imprint_metadata?: Record<string, unknown>
  parent_id?: string | null
  [key: string]: unknown
}

export interface CreateNeuralImprintOptions {
  parentId?: string
  autoExtract?: boolean
}

export interface CorpusGraphData {
  nodes?: unknown[]
  edges?: unknown[]
  [key: string]: unknown
}

export interface CorpusEdge {
  edge_id?: string
  id?: string
  source_id?: string
  target_id?: string
  source?: string
  target?: string
  relation_type?: string
  provenance?: CorpusEdgeProvenance
  weight?: number
  directed?: boolean
  [key: string]: unknown
}

export interface CreateCorpusEdgeData {
  source_id: string
  target_id: string
  relation_type: string
  provenance?: CorpusEdgeProvenance
  weight?: number
  directed?: boolean
  [key: string]: unknown
}

export interface EmbedStats {
  total?: number
  enabled?: number
  disabled?: number
  [key: string]: unknown
}

export interface ReindexResult {
  status: string
  queued: number
  processor_id: string
}

export interface BulkMoveImprintItem {
  imprint_id: string
  old_path?: string | null
  new_path?: string | null
  moved_descendants?: number
}

export interface BulkMoveImprintsResult {
  moved: number
  failed: number
  items?: BulkMoveImprintItem[]
}
