export type BoardProjection = 'overview' | 'storyboard' | 'flow' | 'execution'
export type BoardSurfaceMode = 'board' | 'outline'
export type BoardMutationOutcome = 'saved' | 'conflict' | 'error'

export const BOARD_FRAME_TYPES = [
  'context',
  'rule',
  'source',
  'character',
  'scene',
  'decision',
  'task',
  'execution',
  'expected_result',
  'observed_result',
  'question',
  'note',
  'group',
  'custom',
] as const

export const BOARD_RELATION_TYPES = [
  'supports',
  'informs',
  'constrains',
  'depends_on',
  'precedes',
  'references',
  'contradicts',
  'produces',
  'verifies',
  'contains',
  'variant_of',
  'custom',
] as const

export const BOARD_ATTACHMENT_KINDS = [
  'asset',
  'generate_task',
  'execution',
  'plan',
  'session_message',
  'url',
  'file',
  'artifact',
] as const

export const BOARD_ATTACHMENT_ROLES = [
  'reference',
  'input',
  'output',
  'expected',
  'observed',
  'evidence',
  'snapshot',
  'export',
  'thumbnail',
] as const

export interface BoardFrameInput {
  frame_id?: string
  parent_frame_id?: string | null
  frame_type?: string
  custom_type?: string | null
  title: string
  summary?: string | null
  content?: Record<string, unknown>
  layout?: Record<string, unknown>
  order_key?: string | null
  status?: string
}

export interface BoardCreateInput {
  title: string
  description?: string | null
  profile?: string
  scope: 'session' | 'ai' | 'user'
  sessionId?: string | null
  aiInstanceId?: string | null
  initialFrames?: BoardFrameInput[]
  settings?: Record<string, unknown>
  idempotencyKey?: string
}

export interface BoardFrame {
  frame_id: string
  board_id: string
  parent_frame_id: string | null
  frame_type: string
  custom_type: string | null
  title: string
  summary: string | null
  content: Record<string, unknown>
  layout: Record<string, unknown>
  order_key: string | null
  status: string
  entity_revision: number
  created_at: string
  updated_at: string
}

export interface BoardRelation {
  relation_id: string
  board_id: string
  source_frame_id: string
  target_frame_id: string
  relation_type: string
  custom_type: string | null
  label: string | null
  metadata: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface BoardAttachment {
  attachment_id: string
  board_id: string
  frame_id: string | null
  attachment_kind: string
  role: string
  ref_id: string
  ref_version: string | null
  media_type: string | null
  label: string | null
  caption: string | null
  metadata: Record<string, unknown>
  created_at: string
}

export interface BoardAggregate {
  board_id: string
  user_id: string
  ai_instance_id: string | null
  session_id: string | null
  project_id: string | null
  scope: string
  scope_key: string
  title: string
  description: string | null
  profile: string
  status: string
  active_view: string
  active_frame_id: string | null
  brief: string | null
  settings: Record<string, unknown>
  current_revision: number
  frame_count: number
  relation_count: number
  attachment_count: number
  created_at: string
  updated_at: string
  archived_at: string | null
  projection: 'summary' | 'active' | 'full'
  frames: BoardFrame[]
  relations: BoardRelation[]
  attachments: BoardAttachment[]
  truncated: boolean
}

export type BoardSummary = Omit<BoardAggregate, 'projection' | 'frames' | 'relations' | 'attachments' | 'truncated'>

export interface BoardProjectionDescriptor {
  descriptor_version: 'board_projection_descriptor.v1'
  board_id: string
  basis_revision: number
  detail: 'brief' | 'active' | 'selected'
  selected_frame_ids: string[]
  selection_digest: string
  projection_digest: string
  descriptor_digest: string
}

export interface BoardContextResponse {
  board_id: string
  revision: number
  detail: 'brief' | 'active' | 'selected'
  brief: string
  frames: Array<Record<string, unknown>>
  relations: Array<Record<string, unknown>>
  attachments: Array<Record<string, unknown>>
  selected_frame_ids: string[]
  truncated: boolean
  omitted: Record<string, number>
  budget: Record<string, unknown>
  trust: 'untrusted_user_selected_data'
  projection_descriptor: BoardProjectionDescriptor
}

export interface BoardListResponse {
  boards: BoardSummary[]
  count: number
  next_cursor: string | null
}

export interface BoardPatchOperation {
  op: 'add' | 'update' | 'remove' | 'set_cursor' | 'link' | 'unlink'
  entity: 'board' | 'frame' | 'relation' | 'attachment'
  id?: string | null
  value?: Record<string, unknown>
  patch?: Record<string, unknown>
  if_entity_revision?: number
}

export interface BoardMutationReceipt {
  idempotency_replayed: boolean
  ok: boolean
  action: string
  board_id: string
  previous_revision: number | null
  revision: number
  changed: Record<string, unknown>
  event: string | null
  revision_id: string | null
  snapshot_asset_ref: string | null
}

export interface BoardSnapshotMaterialization {
  assetRef: string
  assetId: string
  mediaType: 'image/png'
  width: number
  height: number
  byteSize: number
  title: string
}

export interface BoardRevision {
  revision_id: string
  board_id: string
  revision_number: number
  parent_revision: number | null
  revision_kind: string
  actor_type: string
  actor_id: string | null
  action: string
  change_summary: Record<string, unknown>
  snapshot_asset_ref: string | null
  message: string | null
  created_at: string
}

export interface BoardConflictDetail {
  expected_base_revision?: number
  current_revision?: number
  changed_entities?: string[]
  next_action?: string
}
