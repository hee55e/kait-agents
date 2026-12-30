/**
 * KAIT Studio SSE Event Catalog
 *
 * 백엔드 SSEEventType Enum과 100% 동기화
 * ⚠️ Source: kait_os_main/core/common/enums_parts/contracts/streaming.py::SSEEventType
 *
 * @module types/events/catalog
 */

// ============================================================================
// Content Streaming Events
// ============================================================================

/**
 * LLM 응답 콘텐츠 스트리밍 이벤트
 */
export const ContentEvents = {
  CONTENT: 'content',
  CONTENT_BLOCK_DELTA: 'content_block_delta',
  THINKING: 'thinking',
  REASONING_START: 'reasoning_start',
  REASONING_END: 'reasoning_end',
  LLM_TOKEN: 'llm_token',
  INTERMEDIATE_TOKEN: 'intermediate_token',
  CONTENT_CHUNK: 'content_chunk',
  FINAL_CHUNK: 'final_chunk',
} as const

// ============================================================================
// Tool Events
// ============================================================================

/**
 * 도구 호출 및 결과 이벤트
 */
export const ToolEvents = {
  TOOL_CALL_START: 'tool_call_start',
  TOOL_CALL_PARTIAL: 'tool_call_partial',
  TOOL_CALL: 'tool_call',
  TOOL_RESULT: 'tool_result',
  TOOL_END: 'tool_end',
  NATIVE_TOOL_CALL: 'native_tool_call',
  NATIVE_TOOL_RESULT: 'native_tool_result',
  NATIVE_TOOL_UPDATE: 'native_tool_update',
  INPUT_INJECTION: 'input_injection',
  INPUT_CONSUMED: 'input_consumed',
  INPUT_INJECTION_TURN_START: 'input_injection_turn_start',
} as const

// ============================================================================
// Processor Lifecycle Events
// ============================================================================

/**
 * 프로세서 실행 라이프사이클 이벤트
 */
export const ProcessorEvents = {
  PROCESSOR_START: 'processor_start',
  PROCESSOR_END: 'processor_end',
  PROCESSOR_COMPLETE: 'processor_complete',
  PROCESSOR_OUTPUT: 'processor_output',
  PROCESSOR_ERROR: 'processor_error',
  NODE_START: 'node_start',
  NODE_COMPLETE: 'node_complete',
  NODE_ERROR: 'node_error',
  SUBGRAPH_ERROR: 'subgraph_error',
  SCRIPT_SYNTAX_ERROR: 'script_syntax_error',
  SCRIPT_EXECUTION_ERROR: 'script_execution_error',
} as const

// ============================================================================
// Graph Execution Events
// ============================================================================

/**
 * 그래프 실행 라이프사이클 이벤트
 */
export const GraphEvents = {
  EXECUTION_START: 'execution_start',
  EXECUTION_COMPLETE: 'execution_complete',
  EXECUTION_ERROR: 'execution_error',
  PIPELINE_START: 'pipeline_start',
  PIPELINE_END: 'pipeline_end',
  PIPELINE_COMPLETE: 'pipeline_complete',
  PIPELINE_INTERRUPTED: 'pipeline_interrupted',
  PIPELINE_ERROR: 'pipeline_error',
  PARALLEL_GROUP_START: 'parallel_group_start',
  LOOP_ITERATION: 'loop_iteration',
  CONDITIONAL_BRANCH: 'conditional_branch',
  SELECTIVE_ROUTE_CHOSEN: 'selective_route_chosen',
  GRAPH_NODE_ADDED: 'graph_node_added',
  GRAPH_NODE_UPDATED: 'graph_node_updated',
  GRAPH_NODE_REMOVED: 'graph_node_removed',
  GRAPH_EDGE_ADDED: 'graph_edge_added',
  GRAPH_EDGE_REMOVED: 'graph_edge_removed',
  GRAPH_UPDATED: 'graph_updated',
  GRAPH_NODE_UPDATE: 'graph_node_update',
  GRAPH_EDGE_TRAVERSAL: 'graph_edge_traversal',
} as const

// ============================================================================
// Session Events
// ============================================================================

/**
 * 세션 동기화 이벤트
 */
export const SessionEvents = {
  SESSION_INITIALIZED: 'session_initialized',
  SESSION_UPDATED: 'session_updated',
} as const

// ============================================================================
// HITL (Human-in-the-Loop) Events
// ============================================================================

/**
 * 사용자 개입 요청/응답 이벤트
 */
export const HITLEvents = {
  HITL_REQUEST: 'hitl_request',
  HITL_RESPONSE: 'hitl_response',
  HITL_REQUIRED: 'hitl_required',
  HITL_APPROVED: 'hitl_approved',
  HITL_REJECTED: 'hitl_rejected',
  HITL_TIMEOUT: 'hitl_timeout',
  HITL_RESUMED: 'hitl_resumed',
  AWAITING_INPUT: 'awaiting_input',
  INTERRUPT_REQUESTED: 'interrupt_requested',
  EXECUTION_PAUSED: 'execution_paused',
  EXECUTION_RESUMED: 'execution_resumed',
  EXECUTION_REJECTED: 'execution_rejected',
} as const

// ============================================================================
// Visual & Media Events
// ============================================================================

/**
 * 시각적 블록 및 미디어 Create 이벤트
 */
export const VisualEvents = {
  VISUAL_BLOCK: 'visual_block',
  IMAGE_GENERATION: 'image_generation',
  AUDIO_GENERATION: 'audio_generation',
  VIDEO_GENERATION: 'video_generation',
  AI_ATTACHMENT: 'ai_attachment',
  VIEWPORT_ARTIFACT: 'viewport_artifact',
  VIEWPORT_ARTIFACT_UPDATE: 'viewport_artifact_update',
} as const

// ============================================================================
// Metadata Events
// ============================================================================

/**
 * 메타데이터 및 디버그 Info 이벤트
 */
export const MetadataEvents = {
  PERCEPTION_LOG: 'perception_log',
  GROUNDING_METADATA: 'grounding_metadata',
  TOKEN_USAGE: 'token_usage',
  TOKEN_GRID_UPDATE: 'token_grid_update',
  RESPONSE_METADATA: 'response_metadata',
  COGNITIVE_SEGMENTS_UPDATE: 'cognitive_segments_update',
  HEARTBEAT: 'heartbeat',
} as const

// ============================================================================
// Control Events
// ============================================================================

/**
 * 에러 및 제어 이벤트
 */
export const ControlEvents = {
  ERROR: 'error',
  DONE: 'done',
  WARNING: 'warning',
  INFO: 'info',
  DEBUG: 'debug',
} as const

// ============================================================================
// Aggregated Constants
// ============================================================================

/**
 * 전체 SSE 이벤트 상수
 */
export const SSEEvents = {
  ...ContentEvents,
  ...ToolEvents,
  ...ProcessorEvents,
  ...GraphEvents,
  ...SessionEvents,
  ...HITLEvents,
  ...VisualEvents,
  ...MetadataEvents,
  ...ControlEvents,
} as const

// ============================================================================
// Type Definitions
// ============================================================================

/**
 * SSE 이벤트 타입 (전체 유니온)
 */
export type SSEEventType =
  | (typeof ContentEvents)[keyof typeof ContentEvents]
  | (typeof ToolEvents)[keyof typeof ToolEvents]
  | (typeof ProcessorEvents)[keyof typeof ProcessorEvents]
  | (typeof GraphEvents)[keyof typeof GraphEvents]
  | (typeof SessionEvents)[keyof typeof SessionEvents]
  | (typeof HITLEvents)[keyof typeof HITLEvents]
  | (typeof VisualEvents)[keyof typeof VisualEvents]
  | (typeof MetadataEvents)[keyof typeof MetadataEvents]
  | (typeof ControlEvents)[keyof typeof ControlEvents]

/**
 * 이벤트 카테고리
 */
export type EventCategory =
  | 'content'
  | 'tool'
  | 'processor'
  | 'graph'
  | 'session'
  | 'hitl'
  | 'visual'
  | 'metadata'
  | 'control'

/**
 * 이벤트 타입으로부터 카테고리 추출
 */
export function getEventCategory(eventType: SSEEventType): EventCategory {
  if (Object.values(ContentEvents).includes(eventType as never)) return 'content'
  if (Object.values(ToolEvents).includes(eventType as never)) return 'tool'
  if (Object.values(ProcessorEvents).includes(eventType as never)) return 'processor'
  if (Object.values(GraphEvents).includes(eventType as never)) return 'graph'
  if (Object.values(SessionEvents).includes(eventType as never)) return 'session'
  if (Object.values(HITLEvents).includes(eventType as never)) return 'hitl'
  if (Object.values(VisualEvents).includes(eventType as never)) return 'visual'
  if (Object.values(MetadataEvents).includes(eventType as never)) return 'metadata'
  return 'control'
}
