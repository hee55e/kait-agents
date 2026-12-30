/**
 * EventBus contracts and realtime routing map.
 * Backend event schema (snake_case) is the source of truth.
 */

// ============================================================================
// Sync Target & Action Enums
// ============================================================================

export const SyncTarget = {
  GRAPH: 'graph',
  GALLERY: 'gallery',
  FILE_TREE: 'file_tree',
  TOOLS: 'tools',
  PROCESSORS: 'processors',
  AI_INSTANCES: 'ai_instances',
  SESSIONS: 'sessions',
  HITL: 'hitl',
  CORPUS: 'corpus',
  CONNECTORS: 'connectors',
  VIEWPORT: 'viewport',
  TERMINAL: 'terminal',

  BOARD: 'board',
} as const

export type SyncTargetType = (typeof SyncTarget)[keyof typeof SyncTarget]

export const SyncAction = {
  CREATED: 'created',
  UPDATED: 'updated',
  DELETED: 'deleted',
  REFRESH: 'refresh',
  INVALIDATE: 'invalidate',
  MERGE: 'merge',
  REORDER: 'reorder',
} as const

export type SyncActionType = (typeof SyncAction)[keyof typeof SyncAction]
export type RealtimeTransport = 'sse' | 'websocket' | 'webhook'

// ============================================================================
// Event Routing
// ============================================================================

export const EVENT_TO_TARGET_MAP: Record<string, SyncTargetType> = {
  // Graph events
  graph_node_added: SyncTarget.GRAPH,
  graph_node_updated: SyncTarget.GRAPH,
  graph_node_removed: SyncTarget.GRAPH,
  graph_edge_added: SyncTarget.GRAPH,
  graph_edge_removed: SyncTarget.GRAPH,
  graph_updated: SyncTarget.GRAPH,
  graph_node_update: SyncTarget.GRAPH,
  graph_edge_traversal: SyncTarget.GRAPH,
  // File events
  file_created: SyncTarget.FILE_TREE,
  file_updated: SyncTarget.FILE_TREE,
  file_deleted: SyncTarget.FILE_TREE,
  file_changed: SyncTarget.FILE_TREE,
  directory_created: SyncTarget.FILE_TREE,
  directory_deleted: SyncTarget.FILE_TREE,
  // Gallery events
  asset_created: SyncTarget.GALLERY,
  asset_updated: SyncTarget.GALLERY,
  asset_deleted: SyncTarget.GALLERY,
  image_saved: SyncTarget.GALLERY,
  video_saved: SyncTarget.GALLERY,
  media_generated: SyncTarget.GALLERY,
  image_generation: SyncTarget.GALLERY,
  video_generation: SyncTarget.GALLERY,
  // Tool events
  tool_created: SyncTarget.TOOLS,
  tool_updated: SyncTarget.TOOLS,
  tool_deleted: SyncTarget.TOOLS,
  user_tool_created: SyncTarget.TOOLS,
  user_tool_deleted: SyncTarget.TOOLS,
  tool_template_created: SyncTarget.TOOLS,
  tool_template_updated: SyncTarget.TOOLS,
  tool_template_deleted: SyncTarget.TOOLS,
  // Processor events
  processor_created: SyncTarget.PROCESSORS,
  processor_updated: SyncTarget.PROCESSORS,
  processor_deleted: SyncTarget.PROCESSORS,
  // AI Instance events
  ai_instance_created: SyncTarget.AI_INSTANCES,
  ai_instance_updated: SyncTarget.AI_INSTANCES,
  ai_instance_deleted: SyncTarget.AI_INSTANCES,
  // Session events
  session_created: SyncTarget.SESSIONS,
  session_updated: SyncTarget.SESSIONS,
  session_deleted: SyncTarget.SESSIONS,
  session_initialized: SyncTarget.SESSIONS,
  // HITL events
  awaiting_input: SyncTarget.HITL,
  hitl_required: SyncTarget.HITL,
  interrupt_requested: SyncTarget.HITL,
  execution_rejected: SyncTarget.HITL,
  execution_resumed: SyncTarget.HITL,
  // Corpus events
  corpus_node_created: SyncTarget.CORPUS,
  corpus_node_updated: SyncTarget.CORPUS,
  corpus_node_deleted: SyncTarget.CORPUS,
  corpus_edge_created: SyncTarget.CORPUS,
  corpus_edge_deleted: SyncTarget.CORPUS,
  neural_imprint_created: SyncTarget.CORPUS,
  neural_imprint_updated: SyncTarget.CORPUS,
  neural_imprint_deleted: SyncTarget.CORPUS,
  // Connector events
  connector_connected: SyncTarget.CONNECTORS,
  connector_disconnected: SyncTarget.CONNECTORS,
  connector_updated: SyncTarget.CONNECTORS,
  // Viewport events
  viewport_session_created: SyncTarget.VIEWPORT,
  viewport_session_closed: SyncTarget.VIEWPORT,
  viewport_state_update: SyncTarget.VIEWPORT,
  viewport_action_result: SyncTarget.VIEWPORT,
  // The owner's Chrome pairing, published while the session is still starting.
  browser_user_chrome_pairing: SyncTarget.VIEWPORT,

  // Native Board events are invalidation hints. Consumers must refetch canonical Board state.
  'board.created': SyncTarget.BOARD,
  'board.updated': SyncTarget.BOARD,
  'board.checkpointed': SyncTarget.BOARD,
  'board.snapshot_linked': SyncTarget.BOARD,
  'board.archived': SyncTarget.BOARD,
  // Terminal events
  terminal_output: SyncTarget.TERMINAL,
  terminal_error: SyncTarget.TERMINAL,
  terminal_exit: SyncTarget.TERMINAL,
}

export const ROUTED_SSE_EVENT_TYPES: readonly string[] = Object.freeze(
  Object.keys(EVENT_TO_TARGET_MAP)
)

// ============================================================================
// Event Payload Types
// ============================================================================

export interface SSEEventPayload {
  event?: string
  type?: string
  timestamp?: string
  data?: SSEEventData
  [key: string]: unknown
}

export interface SSEEventData {
  resource_id?: string
  session_id?: string
  connector_id?: string
  channel_id?: string
  node_id?: string
  edge_id?: string
  id?: string
  target?: SyncTargetType
  action?: SyncActionType | string
  timestamp?: string
  [key: string]: unknown
}

export interface SyncEvent {
  action: SyncActionType
  resource_id?: string
  resource_ids?: string[]
  data?: SSEEventData
  eventType: string
  timestamp: string
  transport?: RealtimeTransport
  force?: boolean
  batchSize?: number
}

export interface GlobalSyncEvent extends SyncEvent {
  target: SyncTargetType
}

export type EventSubscriber = (event: SyncEvent) => void
export type GlobalEventSubscriber = (event: GlobalSyncEvent) => void
export type RollbackFunction = () => void

export interface EventBusStats {
  subscriberCount: number
  globalSubscriberCount: number
  focusedTargets: SyncTargetType[]
  pendingEvents: Array<{ target: SyncTargetType; count: number }>
  rollbackStackSize: number
  unreadAlerts: Array<{ target: SyncTargetType; count: number }>
}

export interface RealtimeAlert {
  id: string
  target: SyncTargetType
  eventType: string
  action: SyncActionType
  resourceId?: string
  data?: SSEEventData
  timestamp: string
  reason: 'unfocused_target' | 'inactive_resource'
  transport: RealtimeTransport
}

export type RealtimeAlertSubscriber = (alert: RealtimeAlert) => void

/**
 * Public event-bus contract surface.
 * Runtime implementation owner: `eventBus.runtime.ts`.
 */
export interface EventBusRealtimeAlertContract {
  subscribeAlerts(callback: RealtimeAlertSubscriber): () => void
  setActiveResource(target: SyncTargetType, resourceId: string | null | undefined): void
  clearActiveResource(target: SyncTargetType): void
  emitRealtimeAlertIfNeeded(target: SyncTargetType, event: SyncEvent): void
}
