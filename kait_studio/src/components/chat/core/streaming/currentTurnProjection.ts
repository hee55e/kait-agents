import { isBackgroundCommandStillRunning } from '../helpers/toolCallMatching'
import { extractWorkerFactStudioBlocks } from './workerFactSegments'
import {
  resolveDurableTransitionWatermark,
  validateDurableTransitionEvidence,
} from '../../../../services/durableTransitionEvidence'
import { preserveOfficialLoginCards } from '../../contracts/browserAuth'
import type { ChatBlock } from '../../utils/messageHelpers'

export const CURRENT_TURN_PROJECTION_OWNER = 'frontend_live_turn_projection' as const
export const CURRENT_TURN_PROJECTION_MATRIX_VERSION = '2026-07-13.current-turn-reducer-matrix.v8' as const

export type CurrentTurnProjectionState =
  | 'streaming'
  | 'steering_applied'
  | 'finalizing'
  | 'committed'
  | 'recovering'
  | 'hitl'
  | 'interrupted'
  | 'failed'

export type CurrentTurnProjectionLane =
  | 'assistant_answer'
  | 'tool_lane'
  | 'worker_lane'
  | 'parallel_lane'
  | 'steering_lane'
  | 'projection_snapshot'
  | 'terminal_state'
  | 'history_rebuild'
  | 'usage_metadata'
  | 'voice_lane'
  | 'visual_lane'
  | 'transport_lane'
  | 'session_lane'
  | 'execution_progress'
  | 'unknown'

export type CurrentTurnProjectionAction =
  | 'appendAssistantDelta'
  | 'patchToolLane'
  | 'patchWorkerLane'
  | 'patchParallelLane'
  | 'openSteeringBoundary'
  | 'sealTerminal'
  | 'commitFromHistory'
  | 'patchUsageMetadata'
  | 'bindLiveResponseIdentity'
  | 'patchVoiceLane'
  | 'hydrateSnapshot'
  | 'applyJournalDelta'
  | 'reset'

export interface CurrentTurnProjectionMatrixEntry {
  eventTypes: string[]
  lane: CurrentTurnProjectionLane
  state: CurrentTurnProjectionState
  durableAuthority: 'canonical_turn_transcript' | 'execution_journal' | 'none'
  reducerRole: 'patch' | 'boundary' | 'seal' | 'commit' | 'ignore'
  note: string
}

export interface CurrentTurnProjectionReducerDiagnostic {
  matrixVersion: typeof CURRENT_TURN_PROJECTION_MATRIX_VERSION
  eventType: string
  lane: CurrentTurnProjectionLane
  state: CurrentTurnProjectionState
  reducerRole: CurrentTurnProjectionMatrixEntry['reducerRole']
  durableAuthority: CurrentTurnProjectionMatrixEntry['durableAuthority']
  known: boolean
  note: string
}

export interface CurrentTurnProjectionActorBoundary {
  kind: 'worker_fact'
  id: string
}


export type CurrentTurnDurableSteeringSource = 'snapshot' | 'journal_delta'

export interface CurrentTurnSteeringBoundaryDescriptor {
  identity: string
  execution_id: string | null
  journal_seq: number | null
  user_message: unknown
  text: string
  attachments: unknown[]
  metadata: Record<string, unknown>
  message_id?: string | null
  actor_boundary: CurrentTurnProjectionActorBoundary | null
}

export interface CurrentTurnProjectionMetadata {
  owner: typeof CURRENT_TURN_PROJECTION_OWNER
  state: CurrentTurnProjectionState
  lane: CurrentTurnProjectionLane
  source_event: string
  action: CurrentTurnProjectionAction | 'event_patch'
  reducer_role: CurrentTurnProjectionMatrixEntry['reducerRole']
  durable_authority: CurrentTurnProjectionMatrixEntry['durableAuthority']
  source: string
  committed: boolean
  updated_at: string
  execution_id?: string | null
  journal_watermark?: number
  journal_gap?: { expected_seq: number; received_seq: number } | null
  snapshot_completeness?: string | null
  actor_boundary?: CurrentTurnProjectionActorBoundary | null

  steering_boundary_identity?: string | null
  steering_boundary_journal_seq?: number | null
}

export interface CurrentTurnProjectionPatchOptions {
  state?: CurrentTurnProjectionState
  lane?: CurrentTurnProjectionLane
  source?: string
  updatedAt?: string
  annotateUnknown?: boolean
  action?: CurrentTurnProjectionAction
}

type MessageLike = {
  metadata?: unknown
  isStreaming?: unknown
  [key: string]: unknown
}

export type CurrentTurnProjectionMessageUpdater = (
  action: CurrentTurnProjectionAction,
  updater: unknown,
  sessionKey?: string | null,
  options?: CurrentTurnProjectionPatchOptions & { eventType?: string | null }
) => void

const UNKNOWN_MATRIX_ENTRY: CurrentTurnProjectionMatrixEntry = {
  eventTypes: ['unknown'],
  lane: 'unknown',
  state: 'streaming',
  durableAuthority: 'none',
  reducerRole: 'patch',
  note: 'Unknown live events may patch presentation only after a caller opts in.',
}

export const CURRENT_TURN_EVENT_REDUCER_MATRIX: CurrentTurnProjectionMatrixEntry[] = [
  {
    eventTypes: ['llm_token', 'intermediate_token', 'content_chunk', 'final_chunk', 'thinking'],
    lane: 'assistant_answer',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Token and visible thinking events patch the live assistant answer lane only.',
  },
  {
    eventTypes: ['reasoning_start', 'reasoning_end'],
    lane: 'assistant_answer',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'ignore',
    note: 'Reasoning lifecycle boundaries are status metadata; thinking/content events own visible live answer patches.',
  },
  {
    eventTypes: ['new_paragraph'],
    lane: 'assistant_answer',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Stream paragraph boundary markers close backend text snapshots at assistant text piece boundaries; the live token lane consumes them by inserting a paragraph break before the next streamed piece so live markdown matches the durable projection.',
  },
  {
    eventTypes: ['tool_call_start', 'tool_call_partial', 'tool_call', 'tool_result', 'tool_error', 'native_tool_call', 'native_tool_result', 'hitl_required', 'hitl_approved', 'hitl_rejected', 'hitl_timeout'],
    lane: 'tool_lane',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'patch',
    note: 'Tool and HITL events patch the live tool lane; durable tool order is transcript/journal owned.',
  },
  {
    eventTypes: ['response_login_offer_ready', 'token_usage'],

    lane: 'usage_metadata',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Usage metadata annotates the active live turn without owning visible content.',
  },
  {
    eventTypes: ['live_turn_identity_bound'],
    lane: 'execution_progress',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Binding the live execution identity is a stream-lifecycle step, not a surface event: any surface that needs the live turn identity reads the same binding.',
  },
  {
    eventTypes: ['voice_transcript', 'voice_error', 'voice_turn_completed', 'voice_turn_cancelled', 'voice_turn_interrupted'],
    lane: 'voice_lane',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Voice events patch the voice/live assistant lane or seal it through terminal handling.',
  },
  {
    eventTypes: ['worker_fact'],
    lane: 'worker_lane',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'patch',
    note: 'Worker facts patch delegation tool rows or worker studio segments without owning the main answer lane.',
  },
  {
    eventTypes: ['parallel_group_start', 'parallel_execution_complete', 'processor_complete', 'node_complete'],
    lane: 'parallel_lane',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'patch',
    note: 'Parallel branch events patch branch-local slots; completed transcript remains turn-global.',
  },
  {
    eventTypes: ['processor_end'],
    lane: 'execution_progress',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'ignore',
    note: 'processor_end is legacy processor lifecycle metadata; processor_complete owns visible processor block completion and transcript finality remains pipeline/canonical transcript owned.',
  },
  {
    eventTypes: ['visual_block', 'visual_artifact', 'artifact_delta', 'app', 'image_generation', 'video_generation', 'audio_generation'],
    lane: 'visual_lane',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Visual/artifact live events patch the current assistant visual lane; durable artifact ownership remains transcript/artifact storage after terminalization.',
  },
  {
    eventTypes: ['execution_reentry_snapshot'],
    lane: 'projection_snapshot',
    state: 'recovering',
    durableAuthority: 'execution_journal',
    reducerRole: 'patch',
    note: 'Backend-owned re-entry snapshot seeds an empty owner and establishes the journal cursor; it never replaces the blocks of a populated live turn.',
  },
  {
    eventTypes: ['execution_reentry_journal_delta'],
    lane: 'projection_snapshot',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'patch',
    note: 'Ordered durable journal delta advances the current projection cursor or marks a recoverable gap that seq-range catch-up closes; it never rewrites live blocks.',
  },
  {
    eventTypes: ['execution_reentry_reset_required'],
    lane: 'projection_snapshot',
    state: 'recovering',
    durableAuthority: 'execution_journal',
    reducerRole: 'boundary',
    note: 'Backend cursor reset request keeps the current visible truth, records the gap, and triggers seq-range catch-up; it grants no block-replacement authority.',
  },
  {
    eventTypes: ['transport_reconnecting'],
    lane: 'transport_lane',
    state: 'recovering',
    durableAuthority: 'none',
    reducerRole: 'boundary',
    note: 'Transport reconnect events update live delivery state only and must not create or rewrite assistant transcript content.',
  },
  {
    eventTypes: ['provider_retry'],
    lane: 'transport_lane',
    state: 'recovering',
    durableAuthority: 'none',
    reducerRole: 'boundary',
    note: 'Provider retry is a pre-payload re-issue of the same turn. It updates the runtime indicator only and must not create transcript content, finalize the turn, or mark the turn failed.',
  },
  {
    eventTypes: ['session_compaction_status'],
    lane: 'execution_progress',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'patch',
    note: 'Compaction status events update the existing lifecycle block and runtime indicator without owning assistant content or pipeline finality.',
  },
  {
    eventTypes: ['compaction_boundary_restart'],
    lane: 'transport_lane',
    state: 'recovering',
    durableAuthority: 'none',
    reducerRole: 'boundary',
    note: 'Compaction restart is a provider-projection continuation boundary. It waits for the next provider cycle without creating transcript content or another synthetic user boundary.',
  },
  {
    eventTypes: ['session_initialized', 'session_migrated', 'session_reconciled'],
    lane: 'session_lane',
    state: 'streaming',
    durableAuthority: 'none',
    reducerRole: 'boundary',
    note: 'Session identity events reconcile draft/session keys without becoming assistant content owners.',
  },
  {
    eventTypes: [
      'execution_start',
      'execution_journal_append',
      'execution_complete',
      'execution_error',
      'execution_timeout',
      'execution_interrupted',
      'execution_paused',
    ],
    lane: 'execution_progress',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'ignore',
    note: 'Async execution progress events close execution progress only; chat assistant terminal ownership stays with pipeline/canonical transcript events.',
  },
  {
    eventTypes: ['input_injection_turn_start'],
    lane: 'steering_lane',
    state: 'steering_applied',
    durableAuthority: 'execution_journal',
    reducerRole: 'boundary',
    note: 'Explicit steering/input-injection turn-start opens the post-steering live assistant boundary.',
  },
  {
    eventTypes: ['recursion_step_update'],
    lane: 'steering_lane',
    state: 'steering_applied',
    durableAuthority: 'execution_journal',
    reducerRole: 'ignore',
    note: 'Recursion step updates acknowledge the post-steering execution boundary; useChatCore steering guards own the actual live-turn transition.',
  },
  {
    eventTypes: ['recursion_started', 'recursion_finished'],
    lane: 'execution_progress',
    state: 'streaming',
    durableAuthority: 'execution_journal',
    reducerRole: 'ignore',
    note: 'Recursion lifecycle events are execution progress metadata; recursion_step_update and input-injection turn-start own steering boundaries, while pipeline/canonical transcript events own finality.',
  },
  {
    eventTypes: ['pipeline_end', 'pipeline_complete', 'pipeline_status_update'],
    lane: 'terminal_state',
    state: 'finalizing',
    durableAuthority: 'canonical_turn_transcript',
    reducerRole: 'seal',
    note: 'Clean conversation terminal events seal the live projection and start durable reconciliation; async execution_complete is progress-only for chat transcript ownership.',
  },
  {
    eventTypes: ['pipeline_interrupted'],
    lane: 'terminal_state',
    state: 'interrupted',
    durableAuthority: 'canonical_turn_transcript',
    reducerRole: 'seal',
    note: 'Interrupted conversation terminal events seal the live projection without diluting the interruption into a generic finalizing state; canonical history may still commit transcript content later.',
  },
  {
    eventTypes: ['history_rebuild', 'canonical_turn_transcript_rebuild'],
    lane: 'history_rebuild',
    state: 'committed',
    durableAuthority: 'canonical_turn_transcript',
    reducerRole: 'commit',
    note: 'History rebuild marks completed UI as transcript/persisted-row committed.',
  },
]

export const CURRENT_TURN_REQUIRED_REDUCER_EVENTS = [
  'llm_token',
  'content_chunk',
  'reasoning_start',
  'reasoning_end',
  'new_paragraph',
  'tool_call_start',
  'tool_result',
  'native_tool_call',
  'hitl_required',
  'worker_fact',
  'parallel_group_start',
  'processor_complete',
  'processor_end',
  'input_injection_turn_start',
  'recursion_step_update',
  'recursion_started',
  'recursion_finished',
  'transport_reconnecting',
  'provider_retry',
  'session_compaction_status',
  'compaction_boundary_restart',
  'execution_reentry_snapshot',
  'execution_reentry_journal_delta',
  'execution_reentry_reset_required',
  'session_initialized',
  'execution_complete',
  'execution_error',
  'token_usage',
  'visual_block',
  'pipeline_status_update',
  'pipeline_complete',
  'pipeline_interrupted',
  'history_rebuild',
] as const

export const CURRENT_TURN_ACTION_DEFAULT_EVENT: Record<CurrentTurnProjectionAction, string> = {
  appendAssistantDelta: 'content_chunk',
  patchToolLane: 'tool_result',
  patchWorkerLane: 'worker_fact',
  patchParallelLane: 'processor_complete',
  openSteeringBoundary: 'input_injection_turn_start',
  sealTerminal: 'pipeline_end',
  commitFromHistory: 'history_rebuild',
  patchUsageMetadata: 'token_usage',
  bindLiveResponseIdentity: 'live_turn_identity_bound',
  patchVoiceLane: 'voice_transcript',
  hydrateSnapshot: 'execution_reentry_snapshot',
  applyJournalDelta: 'execution_reentry_journal_delta',
  reset: 'execution_reentry_reset_required',
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeEventType(eventType: string | null | undefined): string {
  return String(eventType || '').trim().toLowerCase()
}

function normalizeProjectionText(value: string | null | undefined): string {
  return typeof value === 'string' ? value : ''
}

export interface CurrentTurnAssistantTextDeltaResolution {
  nextText: string
  renderText: string
  shouldRender: boolean
  duplicateEcho: boolean
}

export function resolveCurrentTurnAssistantTextDelta(
  currentText: string | null | undefined,
  incomingText: string | null | undefined,
  nextText: string | null | undefined
): CurrentTurnAssistantTextDeltaResolution {
  const current = normalizeProjectionText(currentText)
  const incoming = normalizeProjectionText(incomingText)
  const next = normalizeProjectionText(nextText)

  if (!incoming && !next) {
    return { nextText: current, renderText: '', shouldRender: false, duplicateEcho: false }
  }

  if (!current) {
    const renderText = next || incoming
    return {
      nextText: renderText,
      renderText,
      shouldRender: renderText.length > 0,
      duplicateEcho: false,
    }
  }

  if (next === current) {
    return { nextText: current, renderText: '', shouldRender: false, duplicateEcho: true }
  }

  if (next.startsWith(current)) {
    const renderText = next.slice(current.length)
    return {
      nextText: next,
      renderText,
      shouldRender: renderText.length > 0,
      duplicateEcho: renderText.length === 0,
    }
  }

  return {
    nextText: next || current,
    renderText: incoming,
    shouldRender: incoming.length > 0,
    duplicateEcho: false,
  }
}

function normalizeNonNegativeInteger(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  const normalized = Math.trunc(value)
  return normalized >= 0 ? normalized : null
}

function normalizeProjectionState(value: unknown): CurrentTurnProjectionState {
  const state = String(value || '').trim() as CurrentTurnProjectionState
  if (['streaming', 'steering_applied', 'finalizing', 'committed', 'recovering', 'hitl', 'interrupted', 'failed'].includes(state)) {
    return state
  }
  return 'recovering'
}

function extractJournalDeltaData(deltaValue: Record<string, unknown>): Record<string, unknown> {
  const payload = isRecord(deltaValue.payload) ? deltaValue.payload : {}
  return isRecord(payload.data) ? payload.data : {}
}


export function resolveCurrentTurnSteeringBoundaryDescriptor(
  value: unknown,
  options: { executionId?: unknown; journalSeq?: unknown } = {}
): CurrentTurnSteeringBoundaryDescriptor | null {
  if (!isRecord(value)) return null
  const metadata = isRecord(value.metadata) ? value.metadata : {}
  const executionId = String(options.executionId ?? value.execution_id ?? '').trim()
  const journalSeq = normalizeNonNegativeInteger(
    options.journalSeq ?? value.journal_seq ?? value.seq
  )
  const inputInjectionId = String(metadata.input_injection_id || '').trim()
  const identity = inputInjectionId
    ? `input_injection_id:${inputInjectionId}`
    : executionId && journalSeq !== null
      ? `execution_journal:${executionId}:${journalSeq}`
      : ''
  if (!identity) return null

  const actorBoundary = normalizeWorkerFactActorBoundary(metadata.actor)
  const rawText = value.text ?? value.user_message ?? value.content ?? ''
  return {
    identity,
    execution_id: executionId || null,
    journal_seq: journalSeq,
    user_message: value.user_message ?? value.text ?? value.content ?? '',
    text: typeof rawText === 'string' ? rawText : '',
    attachments: Array.isArray(value.attachments) ? value.attachments : [],
    metadata,
    message_id: String(value.message_id || '').trim() || null,
    actor_boundary: actorBoundary,
  }
}

function latestSnapshotSteeringDescriptor(
  snapshot: Record<string, unknown>
): CurrentTurnSteeringBoundaryDescriptor | null {
  const lanes = isRecord(snapshot.lanes) ? snapshot.lanes : {}
  const executionId = snapshot.execution_id
  const steering = Array.isArray(lanes.steering) ? lanes.steering : []
  for (let index = steering.length - 1; index >= 0; index -= 1) {
    const descriptor = resolveCurrentTurnSteeringBoundaryDescriptor(steering[index], {
      executionId,
    })
    if (descriptor) return descriptor
  }

  const ordered = Array.isArray(lanes.ordered) ? lanes.ordered : []
  for (let index = ordered.length - 1; index >= 0; index -= 1) {
    const entry = ordered[index]
    if (!isRecord(entry) || String(entry.kind || '').trim() !== 'steering') continue
    const descriptor = resolveCurrentTurnSteeringBoundaryDescriptor(entry.item, {
      executionId,
      journalSeq: entry.journal_seq,
    })
    if (descriptor) return descriptor
  }
  return null
}

export function reduceCurrentTurnDurableSteeringBoundary(
  previousMessage: MessageLike | null | undefined,
  durableValue: unknown,
  source: CurrentTurnDurableSteeringSource
): CurrentTurnSteeringBoundaryDescriptor | null {
  if (!isRecord(durableValue)) return null
  const previousMetadata = isRecord(previousMessage?.metadata) ? previousMessage.metadata : {}
  const previousProjection = isRecord(previousMetadata.current_turn_projection)
    ? previousMetadata.current_turn_projection
    : {}
  const currentExecutionId = String(
    previousProjection.execution_id || previousMetadata.execution_id || ''
  ).trim()
  const incomingExecutionId = String(durableValue.execution_id || '').trim()
  if (currentExecutionId && incomingExecutionId && currentExecutionId !== incomingExecutionId) {
    return null
  }

  const currentWatermark = normalizeNonNegativeInteger(previousProjection.journal_watermark) ?? 0
  const resetPending = isRecord(previousMetadata.live_turn_reentry_reset_required)
  let descriptor: CurrentTurnSteeringBoundaryDescriptor | null = null
  if (source === 'snapshot') {
    const incomingWatermark = normalizeNonNegativeInteger(durableValue.journal_watermark) ?? 0
    if (incomingWatermark < currentWatermark && !resetPending) return null
    descriptor = latestSnapshotSteeringDescriptor(durableValue)
  } else {
    if (String(durableValue.event_type || '').trim() !== 'input_injection') return null
    const incomingSeq = normalizeNonNegativeInteger(durableValue.seq)
    if (incomingSeq === null || incomingSeq !== currentWatermark + 1) return null
    descriptor = resolveCurrentTurnSteeringBoundaryDescriptor(
      extractJournalDeltaData(durableValue),
      {
        executionId: durableValue.execution_id,
        journalSeq: incomingSeq,
      }
    )
  }
  if (!descriptor) return null

  const previousIdentity = String(previousProjection.steering_boundary_identity || '').trim()
  if (previousIdentity && descriptor.identity === previousIdentity) return null
  const previousBoundarySeq = normalizeNonNegativeInteger(
    previousProjection.steering_boundary_journal_seq
  )
  if (
    previousBoundarySeq !== null &&
    descriptor.journal_seq !== null &&
    descriptor.journal_seq <= previousBoundarySeq
  ) return null

  const previousActorBoundary = normalizeWorkerFactActorBoundary(previousProjection.actor_boundary)
  if (previousActorBoundary && previousBoundarySeq === null && !previousIdentity) {
    if (descriptor.actor_boundary?.id !== previousActorBoundary.id) return null
  }
  return descriptor
}

function toolBlockIdentity(block: Record<string, unknown>): string {
  return String(block.callId || block.tool_call_id || '').trim()
}

function resolveToolProjectionStatus(
  eventType: string,
  data: Record<string, unknown>,
  toolName: unknown,
  result: unknown
): string {
  if (eventType === 'tool_error' || data.is_error) return 'error'
  const explicit = String(data.status || '').trim().toLowerCase()
  if (eventType === 'tool_result') {
    if (explicit === 'error' || explicit === 'failed') return 'error'
    if (explicit === 'interrupted' || explicit === 'cancelled' || explicit === 'canceled') return 'interrupted'
    return isBackgroundCommandStillRunning(toolName, result) ? 'running' : 'completed'
  }
  return explicit || 'running'
}

function extractToolResultProjectionMarkers(data: Record<string, unknown>): Record<string, unknown> {
  const markers: Record<string, unknown> = {}
  for (const key of [
    'stream_payload_sanitized',
    'stream_projection_full_result_ssot',
    'stream_payload_policy',
    'tool_result_budget',
  ]) {
    if (data[key] !== undefined) markers[key] = data[key]
  }
  return markers
}

function normalizeSnapshotAssistantItem(item: Record<string, unknown>): Array<Record<string, unknown>> {
  const blocks: Array<Record<string, unknown>> = []
  const content = item.content
  if (typeof content === 'string' && content) {
    blocks.push({ type: 'content', content })
  } else if (Array.isArray(content)) {
    for (const part of content) {
      if (!isRecord(part)) continue
      const partType = String(part.type || '').trim()
      if (partType === 'text' && typeof part.text === 'string' && part.text) {
        blocks.push({ type: 'content', content: part.text })
      } else if (partType === 'thinking' && typeof part.text === 'string' && part.text) {
        blocks.push({ type: 'thinking', content: part.text })
      }
    }
  }
  return blocks
}

function normalizeSnapshotToolItem(item: Record<string, unknown>): Record<string, unknown> {
  const toolName = item.tool_name
  const result = item.result
  const status = resolveToolProjectionStatus(String(item.source_event || ''), item, toolName, result)
  return {
    type: 'tool_call',
    callId: item.tool_call_id,
    toolName,
    arguments: item.arguments ?? item.tool_args,
    toolArgs: item.tool_args,
    status,
    completed: ['completed', 'error', 'interrupted'].includes(status),
    result,
    error: item.error,
    outputType: item.output_type,
    hideToolCall: item.hide_tool_call,
    savedImages: item.saved_images,
    savedVideos: item.saved_videos,
    savedAudios: item.saved_audios,
    artifactData: item.artifact_data,
    resultProjection: extractToolResultProjectionMarkers(item),
  }
}

function normalizeSnapshotWorkerItem(item: Record<string, unknown>): Array<Record<string, unknown>> {
  if (!Array.isArray(item.studio_segments) || !item.studio_segments.length) return []
  return extractWorkerFactStudioBlocks(item as any) as unknown as Array<Record<string, unknown>>
}

function normalizeOrderedSnapshotBlocks(lanes: Record<string, unknown>): Array<Record<string, unknown>> | null {
  const ordered = Array.isArray(lanes.ordered) ? lanes.ordered : []
  if (!ordered.length) return null
  const blocks: Array<Record<string, unknown>> = []
  for (const entry of ordered) {
    if (!isRecord(entry) || !isRecord(entry.item)) continue
    const kind = String(entry.kind || '').trim()
    if (kind === 'assistant') blocks.push(...normalizeSnapshotAssistantItem(entry.item))
    else if (kind === 'tool') blocks.push(normalizeSnapshotToolItem(entry.item))
    else if (kind === 'worker') blocks.push(...normalizeSnapshotWorkerItem(entry.item))
  }
  return blocks
}

export interface ClosedSteeringTurn {
  boundary: CurrentTurnSteeringBoundaryDescriptor
  messageId?: string
  blocks: ChatBlock[]
}

export function readClosedSteeringTurns(value: unknown): ClosedSteeringTurn[] {
  if (!isRecord(value) || !isRecord(value.lanes) || !Array.isArray(value.lanes.closed_steering_turns)) return []
  const executionId = typeof value.execution_id === 'string' ? value.execution_id.trim() : ''
  const watermark = normalizeNonNegativeInteger(value.journal_watermark)
  if (!executionId || watermark === null || isRecord(value.gap) || isRecord(value.journal_gap)) return []
  const turns: ClosedSteeringTurn[] = []
  const seen = new Set<string>()
  let lastSeq = 0
  for (const turn of value.lanes.closed_steering_turns) {
    if (!isRecord(turn) || !isRecord(turn.boundary) || !Array.isArray(turn.ordered)) return []
    const boundary = resolveCurrentTurnSteeringBoundaryDescriptor(turn.boundary, { executionId })
    if (!boundary || boundary.journal_seq === null || boundary.journal_seq <= lastSeq || boundary.journal_seq > watermark || seen.has(boundary.identity)) return []
    lastSeq = boundary.journal_seq
    seen.add(boundary.identity)
    turns.push({
      boundary,
      messageId: typeof turn.boundary.message_id === 'string' && turn.boundary.message_id.trim() || undefined,
      blocks: (normalizeOrderedSnapshotBlocks({ ordered: turn.ordered }) ?? []) as unknown as ChatBlock[],
    })
  }
  return turns
}
function normalizeSnapshotBlocks(snapshot: Record<string, unknown>): Array<Record<string, unknown>> {
  const lanes = isRecord(snapshot.lanes) ? snapshot.lanes : {}
  const ordered = normalizeOrderedSnapshotBlocks(lanes)
  if (ordered) return ordered

  const assistant = Array.isArray(lanes.assistant) ? lanes.assistant : []
  const tools = Array.isArray(lanes.tools) ? lanes.tools : []
  const workers = Array.isArray(lanes.workers) ? lanes.workers : []
  const blocks: Array<Record<string, unknown>> = []
  for (const item of assistant) {
    if (isRecord(item)) blocks.push(...normalizeSnapshotAssistantItem(item))
  }
  for (const item of tools) {
    if (isRecord(item)) blocks.push(normalizeSnapshotToolItem(item))
  }
  for (const item of workers) {
    if (isRecord(item)) blocks.push(...normalizeSnapshotWorkerItem(item))
  }
  return blocks
}


function normalizeCanonicalTranscriptToolDelta(
  item: Record<string, unknown>,
  eventType: 'tool_call' | 'tool_result'
): Record<string, unknown> {
  const functionValue = isRecord(item.function) ? item.function : {}
  const metadata = isRecord(item.metadata) ? item.metadata : {}
  const result = item.result ?? item.output ?? (eventType === 'tool_result' ? item.content : undefined)
  return {
    tool_call_id: item.tool_call_id ?? item.call_id ?? item.id ?? metadata.tool_call_id,
    tool_use_id: item.tool_use_id,
    id: item.id,
    tool_name: item.tool_name ?? item.name ?? functionValue.name ?? metadata.tool_name,
    name: item.name ?? functionValue.name,
    arguments: item.arguments ?? item.tool_args ?? functionValue.arguments,
    tool_args: item.tool_args ?? item.arguments ?? functionValue.arguments,
    result,
    output: item.output,
    status: item.status ?? (eventType === 'tool_result' ? 'completed' : undefined),
    error: item.error,
    output_type: item.output_type,
    hide_tool_call: item.hide_tool_call,
    saved_images: item.saved_images,
    saved_videos: item.saved_videos,
    saved_audios: item.saved_audios,
    artifact_data: item.artifact_data,
  }
}

function applyCanonicalTranscriptToolDelta(
  blocks: Array<Record<string, unknown>>,
  eventType: 'tool_call' | 'tool_result',
  data: Record<string, unknown>
): Array<Record<string, unknown>> {
  const callId = String(data.tool_call_id || data.tool_use_id || data.id || '').trim()
  if (!callId) return blocks
  const next = [...blocks]
  const index = next.findIndex(
    (block) => block.type === 'tool_call' && toolBlockIdentity(block) === callId
  )
  const previous = index >= 0 ? next[index] : {}
  const toolName = data.tool_name || data.name || previous.toolName
  const result = data.result ?? data.output ?? previous.result
  const status = resolveToolProjectionStatus(eventType, data, toolName, result)
  const block = {
    ...previous,
    type: 'tool_call',
    callId,
    toolName,
    arguments: data.arguments ?? data.tool_args ?? previous.arguments,
    toolArgs: data.tool_args ?? previous.toolArgs,
    status,
    completed: ['completed', 'error', 'interrupted'].includes(status),
    result,
    error: data.error ?? previous.error,
    outputType: data.output_type ?? previous.outputType,
    hideToolCall: data.hide_tool_call ?? previous.hideToolCall,
    savedImages: data.saved_images ?? previous.savedImages,
    savedVideos: data.saved_videos ?? previous.savedVideos,
    savedAudios: data.saved_audios ?? previous.savedAudios,
    artifactData: data.artifact_data ?? previous.artifactData,
  }
  if (index >= 0) next[index] = block
  else next.push(block)
  return next
}

function normalizeCanonicalTurnTranscriptBlocks(
  transcriptValue: unknown
): Array<Record<string, unknown>> | null {
  if (!Array.isArray(transcriptValue)) return null

  let blocks: Array<Record<string, unknown>> = []
  for (const row of transcriptValue) {
    if (!isRecord(row)) continue
    const role = String(row.role || '').trim().toLowerCase()
    if (role === 'assistant') {
      blocks.push(...normalizeSnapshotAssistantItem(row))
      const toolCalls = Array.isArray(row.tool_calls) ? row.tool_calls : []
      for (const toolCall of toolCalls) {
        if (!isRecord(toolCall)) continue
        blocks = applyCanonicalTranscriptToolDelta(
          blocks,
          'tool_call',
          normalizeCanonicalTranscriptToolDelta(toolCall, 'tool_call')
        )
      }
      continue
    }
    if (role === 'tool') {
      blocks = applyCanonicalTranscriptToolDelta(
        blocks,
        'tool_result',
        normalizeCanonicalTranscriptToolDelta(row, 'tool_result')
      )
    }
  }
  return blocks
}


function preserveSnapshotToolArguments(
  snapshotBlocks: Array<Record<string, unknown>>,
  previousBlocks: readonly unknown[]
): Array<Record<string, unknown>> {
  const previousByCallId = new Map<string, Record<string, unknown>>()
  for (const blockValue of previousBlocks) {
    if (!isRecord(blockValue) || blockValue.type !== 'tool_call') continue
    const callId = toolBlockIdentity(blockValue)
    if (callId && !previousByCallId.has(callId)) previousByCallId.set(callId, blockValue)
  }
  if (previousByCallId.size === 0) return snapshotBlocks

  return snapshotBlocks.map((block) => {
    if (block.type !== 'tool_call') return block
    const previous = previousByCallId.get(toolBlockIdentity(block))
    if (!previous) return block
    const argumentsValue = block.arguments ?? block.toolArgs ?? previous.arguments ?? previous.toolArgs
    const toolArgsValue = block.toolArgs ?? block.arguments ?? previous.toolArgs ?? previous.arguments
    if (argumentsValue === block.arguments && toolArgsValue === block.toolArgs) return block
    return {
      ...block,
      arguments: argumentsValue,
      toolArgs: toolArgsValue,
    }
  })
}

function normalizeWorkerFactActorBoundary(value: unknown): CurrentTurnProjectionActorBoundary | null {
  if (!isRecord(value)) return null
  const kind = String(value.kind || value.type || '').trim().toLowerCase()
  const id = String(value.id || value.actor_id || '').trim()
  if (kind !== 'worker_fact' || !id) return null
  return { kind: 'worker_fact', id }
}

function latestSnapshotSteeringEntry(snapshot: Record<string, unknown>): Record<string, unknown> | null {
  const lanes = isRecord(snapshot.lanes) ? snapshot.lanes : {}
  const steering = Array.isArray(lanes.steering) ? lanes.steering : []
  for (let index = steering.length - 1; index >= 0; index -= 1) {
    if (isRecord(steering[index])) return steering[index]
  }

  const ordered = Array.isArray(lanes.ordered) ? lanes.ordered : []
  for (let index = ordered.length - 1; index >= 0; index -= 1) {
    const entry = ordered[index]
    if (!isRecord(entry) || String(entry.kind || '').trim() !== 'steering') continue
    if (isRecord(entry.item)) {
      return {
        ...entry.item,
        journal_seq: entry.item.journal_seq ?? entry.journal_seq,
      }
    }
  }
  return null
}

function snapshotMatchesActorBoundary(
  snapshot: Record<string, unknown>,
  actorBoundary: CurrentTurnProjectionActorBoundary
): boolean {
  const steeringEntry = latestSnapshotSteeringEntry(snapshot)
  const metadata = steeringEntry && isRecord(steeringEntry.metadata)
    ? steeringEntry.metadata
    : null
  const snapshotBoundary = normalizeWorkerFactActorBoundary(metadata?.actor)
  return snapshotBoundary?.id === actorBoundary.id
}

export function hydrateCurrentTurnProjectionSnapshot(
  previousMessage: MessageLike | null | undefined,
  snapshotValue: unknown
): Record<string, unknown> {
  if (!isRecord(snapshotValue)) return null as unknown as Record<string, unknown>
  const previousMetadata = isRecord(previousMessage?.metadata) ? previousMessage.metadata : {}
  const previousProjection = isRecord(previousMetadata.current_turn_projection)
    ? previousMetadata.current_turn_projection
    : {}
  const incomingExecutionId = String(snapshotValue.execution_id || '').trim()
  const currentExecutionId = String(previousProjection.execution_id || previousMetadata.execution_id || '').trim()
  if (incomingExecutionId && currentExecutionId && incomingExecutionId !== currentExecutionId) {
    return null as unknown as Record<string, unknown>
  }

  const actorBoundary = normalizeWorkerFactActorBoundary(previousProjection.actor_boundary)
  if (actorBoundary && !snapshotMatchesActorBoundary(snapshotValue, actorBoundary)) {
    return null as unknown as Record<string, unknown>
  }

  const journalWatermark = normalizeNonNegativeInteger(snapshotValue.journal_watermark) ?? 0
  const currentWatermark = normalizeNonNegativeInteger(previousProjection.journal_watermark) ?? 0
  const resetPending = isRecord(previousMetadata.live_turn_reentry_reset_required)
  if (journalWatermark < currentWatermark && !resetPending) {
    return null as unknown as Record<string, unknown>
  }
  const requestedProjectionState = normalizeProjectionState(snapshotValue.projection_state)
  const terminalized = Boolean(snapshotValue.terminalized)
  const requestedCommitted = Boolean(snapshotValue.committed)
  const terminalEvidence = terminalized || requestedCommitted || requestedProjectionState === 'committed'
    ? validateDurableTransitionEvidence(snapshotValue.finality, {
      purpose: 'terminal',
      executionId: incomingExecutionId || currentExecutionId,
      sessionId: snapshotValue.session_id,
      turnId: snapshotValue.turn_id,
      journalWatermark,
      requireHistoryBinding: requestedCommitted || requestedProjectionState === 'committed',
    })
    : null
  const committed = requestedCommitted && Boolean(terminalEvidence?.accepted)
  const hitlEnvelope = isRecord(snapshotValue.hitl) ? snapshotValue.hitl : {}
  const hitlActionability = isRecord(hitlEnvelope.actionability)
    ? hitlEnvelope.actionability
    : hitlEnvelope
  const hitlRequested = requestedProjectionState === 'hitl' || Object.keys(hitlEnvelope).length > 0
  const hitlEvidence = hitlRequested
    ? validateDurableTransitionEvidence(hitlEnvelope, {
      purpose: 'hitl',
      executionId: incomingExecutionId || currentExecutionId,
      sessionId: snapshotValue.session_id,
      turnId: snapshotValue.turn_id,
      journalWatermark,
    })
    : null
  const admittedHitl = hitlRequested
    ? {
      ...hitlEnvelope,
      actionability: hitlEvidence?.accepted ? hitlActionability : null,
      ...(!hitlEvidence?.accepted
        ? { verification_required: true, verification_reason: hitlEvidence?.reason || 'missing_receipt' }
        : {}),
    }
    : snapshotValue.hitl
  let projectionState = requestedProjectionState
  if ((terminalized || requestedCommitted || requestedProjectionState === 'committed') && !terminalEvidence?.accepted) {
    projectionState = 'finalizing'
  }
  if (requestedProjectionState === 'hitl' && !hitlEvidence?.accepted) projectionState = 'recovering'
  // A re-entry snapshot is a cold-start seed, never a second blocks reducer.
  // Once typed live events own a populated turn, the snapshot may advance
  // metadata (watermark, projection state, finality/hitl envelopes) but must
  // not replace the rendered blocks — not even after a journal gap or a
  // backend `execution_reentry_reset_required`. The durable journal never
  // carries the live token lane, so a rebuilt array can only lose or regroup
  // the intermediate commentary that typed events already rendered (observed
  // as "only tool rows survive" after several recursion steps). Gaps are
  // closed by seq-range catch-up of journal deltas instead.
  const previousBlocks = Array.isArray(previousMessage?.blocks)
    ? (previousMessage?.blocks as unknown[])
    : []
  const shouldReplaceBlocks = previousBlocks.length === 0
  const patch: Record<string, unknown> = {
    ...(shouldReplaceBlocks
      ? {
        blocks: preserveSnapshotToolArguments(
          normalizeSnapshotBlocks(snapshotValue),
          previousBlocks
        ),
      }
      : {}),
    isStreaming: !terminalized && !committed,
    metadata: {
      current_turn_projection: {
        execution_id: incomingExecutionId || currentExecutionId || null,
        journal_watermark: journalWatermark,
        journal_gap: null,
        snapshot_completeness: String(snapshotValue.completeness || '').trim() || null,
        state: projectionState,
        committed,
        ...(actorBoundary ? { actor_boundary: actorBoundary } : {}),
      },
      live_turn_reentry_snapshot: snapshotValue,
      live_turn_reentry_workers: isRecord(snapshotValue.lanes) && Array.isArray(snapshotValue.lanes.workers)
        ? snapshotValue.lanes.workers
        : [],
      live_turn_reentry_parallel: isRecord(snapshotValue.lanes) && Array.isArray(snapshotValue.lanes.parallel)
        ? snapshotValue.lanes.parallel
        : [],
      live_turn_reentry_steering: isRecord(snapshotValue.lanes) && Array.isArray(snapshotValue.lanes.steering)
        ? snapshotValue.lanes.steering
        : [],
      live_turn_reentry_execution_progress: isRecord(snapshotValue.lanes) && Array.isArray(snapshotValue.lanes.execution_progress)
        ? snapshotValue.lanes.execution_progress
        : [],
      live_turn_reentry_pending_input: snapshotValue.pending_input,
      live_turn_reentry_hitl: admittedHitl,
      live_turn_reentry_finality: {
        ...(isRecord(snapshotValue.finality) ? snapshotValue.finality : {}),
        transition_evidence: terminalEvidence,
      },
    },
  }
  return patch
}

export function applyCurrentTurnProjectionJournalDelta(
  previousMessage: MessageLike | null | undefined,
  deltaValue: unknown
): Record<string, unknown> {
  if (!isRecord(deltaValue)) return null as unknown as Record<string, unknown>
  const previousMetadata = isRecord(previousMessage?.metadata) ? previousMessage.metadata : {}
  const previousProjection = isRecord(previousMetadata.current_turn_projection)
    ? previousMetadata.current_turn_projection
    : {}
  const currentWatermark = normalizeNonNegativeInteger(previousProjection.journal_watermark) ?? 0
  const incomingSeq = normalizeNonNegativeInteger(deltaValue.seq)
  if (incomingSeq === null || incomingSeq <= currentWatermark) return null as unknown as Record<string, unknown>

  const currentExecutionId = String(previousProjection.execution_id || previousMetadata.execution_id || '').trim()
  const incomingExecutionId = String(deltaValue.execution_id || '').trim()
  if (currentExecutionId && incomingExecutionId && currentExecutionId !== incomingExecutionId) return null as unknown as Record<string, unknown>

  if (incomingSeq > currentWatermark + 1) {
    return {
      metadata: {
        current_turn_projection: {
          state: 'recovering',
          journal_watermark: currentWatermark,
          journal_gap: {
            expected_seq: currentWatermark + 1,
            received_seq: incomingSeq,
          },
        },
      },
    }
  }

  const eventType = String(deltaValue.event_type || '').trim()
  const data = extractJournalDeltaData(deltaValue)
  const terminalEventTypes = ['execution_completed', 'execution_cancelled', 'execution_timeout', 'execution_failed', 'pipeline_interrupted', 'stream_error_terminalization', 'terminal_projection_committed']
  const terminalDelta = terminalEventTypes.includes(eventType)
  const terminalEvidence = terminalDelta
    ? validateDurableTransitionEvidence(data, {
      purpose: 'terminal',
      executionId: incomingExecutionId || currentExecutionId,
      sessionId: data.session_id,
      turnId: data.turn_id,
      journalWatermark: resolveDurableTransitionWatermark(data),
      requireHistoryBinding: eventType === 'terminal_projection_committed',
    })
    : null
  const actionableHitlEventTypes = ['hitl_required', 'awaiting_input', 'interrupt_requested', 'recursion_hitl_wait_admission']
  const hitlDelta = actionableHitlEventTypes.includes(eventType)
  const hitlEvidence = hitlDelta
    ? validateDurableTransitionEvidence(data, {
      purpose: 'hitl',
      executionId: incomingExecutionId || currentExecutionId,
      sessionId: data.session_id,
      turnId: data.turn_id,
      journalWatermark: resolveDurableTransitionWatermark(data),
    })
    : null
  const terminalTranscriptBlocks = eventType === 'terminal_projection_committed'
    ? normalizeCanonicalTurnTranscriptBlocks(data.canonical_turn_transcript)
    : null
  let nextState = previousProjection.state === 'recovering' ? 'streaming' : previousProjection.state
  if (eventType === 'input_injection') nextState = 'steering_applied'
  if (['pipeline_interrupted', 'stream_error_terminalization'].includes(eventType)) nextState = 'interrupted'
  if (eventType === 'execution_failed') nextState = 'failed'
  if (['execution_completed', 'execution_cancelled', 'execution_timeout'].includes(eventType)) nextState = 'finalizing'
  if (terminalDelta && !terminalEvidence?.accepted) nextState = 'finalizing'
  if (eventType === 'terminal_projection_committed' && terminalEvidence?.accepted) nextState = 'committed'
  if (hitlDelta) nextState = hitlEvidence?.accepted ? 'hitl' : 'recovering'

  const patch: Record<string, unknown> = {
    metadata: {
      current_turn_projection: {
        execution_id: incomingExecutionId || currentExecutionId || null,
        state: normalizeProjectionState(nextState),
        committed: (eventType === 'terminal_projection_committed' && Boolean(terminalEvidence?.accepted)) || Boolean(previousProjection.committed),
        journal_watermark: incomingSeq,
        journal_gap: null,
      },
      live_turn_reentry_last_delta: deltaValue,
      // A contiguous delta proves the durable cursor is repaired; the pending
      // reset request (if any) is settled without any block replacement.
      live_turn_reentry_reset_required: null,
    },
  }
  if (eventType === 'terminal_projection_committed' && terminalEvidence?.accepted) {
    // The backend-validated receipt plus canonical history binding closes the live stream. Its
    // canonical transcript is the terminal authority and replaces stale live
    // prose while preserving assistant/tool/assistant ordering.
    patch.isStreaming = false
    if (terminalTranscriptBlocks !== null) {
      // Keep the official link, not live password/OTP forms, beside the canonical answer.
      patch.blocks = preserveOfficialLoginCards(terminalTranscriptBlocks, previousMessage?.blocks)
    }
  }
  if (eventType === 'worker_fact') {
    patch.metadata = {
      ...(patch.metadata as Record<string, unknown>),
      live_turn_reentry_worker_fact: data,
    }
  }
  if (eventType === 'input_injection') {
    patch.metadata = {
      ...(patch.metadata as Record<string, unknown>),
      live_turn_reentry_steering: data,
    }
  }
  if (['execution_started', 'execution_status_changed', 'runtime_continuity_checkpoint'].includes(eventType)) {
    patch.metadata = {
      ...(patch.metadata as Record<string, unknown>),
      live_turn_reentry_execution_progress: data,
    }
  }
  if ([...actionableHitlEventTypes, 'hitl_approved', 'hitl_rejected', 'hitl_timeout'].includes(eventType)) {
    patch.metadata = {
      ...(patch.metadata as Record<string, unknown>),
      live_turn_reentry_hitl: hitlDelta
        ? (hitlEvidence?.accepted
          ? data
          : {
            residue: data.residue ?? null,
            verification_required: true,
            verification_reason: hitlEvidence?.reason || 'missing_receipt',
          })
        : data,
    }
  }
  if (terminalDelta) {
    patch.metadata = {
      ...(patch.metadata as Record<string, unknown>),
      live_turn_reentry_finality: {
        ...data,
        transition_evidence: terminalEvidence,
      },
    }
  }
  return patch
}

export function markCurrentTurnProjectionResetRequired(
  previousMessage: MessageLike | null | undefined,
  resetValue: unknown
): Record<string, unknown> {
  const previousMetadata = isRecord(previousMessage?.metadata) ? previousMessage.metadata : {}
  const previousProjection = isRecord(previousMetadata.current_turn_projection)
    ? previousMetadata.current_turn_projection
    : {}
  const currentWatermark = normalizeNonNegativeInteger(previousProjection.journal_watermark) ?? 0
  const reset = isRecord(resetValue) ? resetValue : {}
  const currentExecutionId = String(previousProjection.execution_id || previousMetadata.execution_id || '').trim()
  const incomingExecutionId = String(reset.execution_id || '').trim()
  if (currentExecutionId && incomingExecutionId && currentExecutionId !== incomingExecutionId) {
    return null as unknown as Record<string, unknown>
  }
  return {
    metadata: {
      current_turn_projection: {
        state: 'recovering',
        journal_watermark: currentWatermark,
        journal_gap: {
          expected_seq: currentWatermark + 1,
          received_seq: normalizeNonNegativeInteger(reset.observed_seq) ?? currentWatermark + 1,
        },
      },
      live_turn_reentry_reset_required: reset,
    },
  }
}

function resolveActionEventType(
  action: CurrentTurnProjectionAction | undefined,
  eventType: string | null | undefined
): string {
  const explicit = normalizeEventType(eventType)
  if (explicit) return explicit
  return action ? CURRENT_TURN_ACTION_DEFAULT_EVENT[action] : ''
}

export function classifyCurrentTurnProjectionEvent(
  eventType: string | null | undefined
): CurrentTurnProjectionMatrixEntry {
  const normalized = normalizeEventType(eventType)
  if (!normalized) return UNKNOWN_MATRIX_ENTRY
  return CURRENT_TURN_EVENT_REDUCER_MATRIX.find((entry) => entry.eventTypes.includes(normalized)) || UNKNOWN_MATRIX_ENTRY
}

export function classifyCurrentTurnProjectionAction(
  action: CurrentTurnProjectionAction,
  eventType?: string | null
): CurrentTurnProjectionMatrixEntry {
  return classifyCurrentTurnProjectionEvent(resolveActionEventType(action, eventType))
}

export function describeCurrentTurnProjectionReducerEvent(
  eventType: string | null | undefined
): CurrentTurnProjectionReducerDiagnostic {
  const normalized = normalizeEventType(eventType) || 'unknown'
  const entry = classifyCurrentTurnProjectionEvent(normalized)
  return {
    matrixVersion: CURRENT_TURN_PROJECTION_MATRIX_VERSION,
    eventType: normalized,
    lane: entry.lane,
    state: entry.state,
    reducerRole: entry.reducerRole,
    durableAuthority: entry.durableAuthority,
    known: entry !== UNKNOWN_MATRIX_ENTRY,
    note: entry.note,
  }
}

export function buildCurrentTurnProjectionMatrixCoverage(
  eventTypes: readonly (string | null | undefined)[]
): CurrentTurnProjectionReducerDiagnostic[] {
  return eventTypes.map((eventType) => describeCurrentTurnProjectionReducerEvent(eventType))
}

export function listDuplicateCurrentTurnProjectionMatrixEvents(): string[] {
  const seen = new Set<string>()
  const duplicates = new Set<string>()
  for (const entry of CURRENT_TURN_EVENT_REDUCER_MATRIX) {
    for (const eventType of entry.eventTypes) {
      const normalized = normalizeEventType(eventType)
      if (seen.has(normalized)) duplicates.add(normalized)
      seen.add(normalized)
    }
  }
  return [...duplicates].sort()
}

export function listUnknownRequiredCurrentTurnProjectionEvents(): string[] {
  return CURRENT_TURN_REQUIRED_REDUCER_EVENTS.filter(
    (eventType) => describeCurrentTurnProjectionReducerEvent(eventType).known === false
  )
}

export function buildCurrentTurnProjectionMetadata(
  previousMetadata: unknown,
  eventType: string | null | undefined,
  options: CurrentTurnProjectionPatchOptions = {}
): Record<string, unknown> | null {
  const normalizedEventType = resolveActionEventType(options.action, eventType)
  const entry = classifyCurrentTurnProjectionEvent(normalizedEventType)
  if (!normalizedEventType && !options.annotateUnknown) return null
  if (entry === UNKNOWN_MATRIX_ENTRY && !options.annotateUnknown) return null

  const baseMetadata = isRecord(previousMetadata) ? { ...previousMetadata } : {}
  const previousProjection = isRecord(baseMetadata.current_turn_projection)
    ? baseMetadata.current_turn_projection
    : {}
  const state = options.state || entry.state
  const lane = options.lane || entry.lane
  const projection: CurrentTurnProjectionMetadata = {
    ...previousProjection,
    owner: CURRENT_TURN_PROJECTION_OWNER,
    state,
    lane,
    source_event: normalizedEventType || 'unknown',
    action: options.action || 'event_patch',
    reducer_role: entry.reducerRole,
    durable_authority: entry.durableAuthority,
    source: options.source || 'stream_event',
    committed: state === 'committed',
    updated_at: options.updatedAt || new Date().toISOString(),
  }

  return {
    ...baseMetadata,
    current_turn_projection: projection,
  }
}

export function applyCurrentTurnProjectionMessagePatch<T extends Record<string, unknown>>(
  previousMessage: MessageLike | null | undefined,
  patch: T | null | undefined,
  eventType: string | null | undefined,
  options: CurrentTurnProjectionPatchOptions = {}
): T {
  if (patch === null || patch === undefined) return {} as T
  const normalizedPatch = isRecord(patch) ? { ...patch } as T : {} as T
  const patchMetadata = isRecord(normalizedPatch.metadata) ? normalizedPatch.metadata : undefined
  const previousMetadata = isRecord(previousMessage?.metadata) ? previousMessage?.metadata : undefined
  const previousProjection = isRecord(previousMetadata?.current_turn_projection)
    ? previousMetadata.current_turn_projection
    : {}
  const patchProjection = isRecord(patchMetadata?.current_turn_projection)
    ? patchMetadata.current_turn_projection
    : {}
  const mergedMetadata = {
    ...(previousMetadata || {}),
    ...(patchMetadata || {}),
    current_turn_projection: {
      ...previousProjection,
      ...patchProjection,
    },
  }

  const nextMetadata = buildCurrentTurnProjectionMetadata(
    mergedMetadata,
    eventType,
    {
      ...options,
      state: options.state || (
        String(patchProjection.state || '').trim() as CurrentTurnProjectionState
      ) || undefined,
    }
  )
  if (!nextMetadata) return normalizedPatch
  return {
    ...normalizedPatch,
    metadata: nextMetadata,
  }
}

export function createCurrentTurnProjectionMessageUpdater(
  updater: unknown,
  eventType: string | null | undefined,
  options: CurrentTurnProjectionPatchOptions = {}
): (previousMessage: MessageLike) => Record<string, unknown> {
  return (previousMessage: MessageLike): Record<string, unknown> => {
    const rawPatch = typeof updater === 'function'
      ? (updater as (message: MessageLike) => unknown)(previousMessage)
      : updater
    if (rawPatch === null || rawPatch === undefined) return {}
    const patch = isRecord(rawPatch) ? rawPatch : {}
    return applyCurrentTurnProjectionMessagePatch(previousMessage, patch, eventType, options)
  }
}

export function createCurrentTurnProjectionActionUpdater(
  action: CurrentTurnProjectionAction,
  updater: unknown,
  options: CurrentTurnProjectionPatchOptions & { eventType?: string | null } = {}
): (previousMessage: MessageLike) => Record<string, unknown> {
  return createCurrentTurnProjectionMessageUpdater(
    updater,
    resolveActionEventType(action, options.eventType),
    {
      ...options,
      action,
    }
  )
}

export function resolveCurrentTurnProjectionState(value: unknown): CurrentTurnProjectionState | null {
  const metadata = isRecord(value) ? value.metadata : null
  if (!isRecord(metadata)) return null
  const projection = metadata.current_turn_projection
  if (!isRecord(projection)) return null
  const state = String(projection.state || '').trim() as CurrentTurnProjectionState
  return state || null
}

export function resolveCurrentTurnProjectionLabel(value: unknown): string | null {
  const state = resolveCurrentTurnProjectionState(value)
  if (state === 'steering_applied') return 'Steering applied'
  if (state === 'finalizing') return 'Finalizing'
  if (state === 'committed') return 'Committed'
  if (state === 'recovering') return 'Recovering live turn'
  if (state === 'hitl') return 'Approval required'
  if (state === 'interrupted') return 'Interrupted'
  if (state === 'failed') return 'Failed'
  if (state === 'streaming') return 'Live projection'
  return null
}
