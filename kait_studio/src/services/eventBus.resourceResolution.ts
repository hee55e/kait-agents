import {
  SyncAction,
  SyncTarget,
  type SSEEventData,
  type SyncActionType,
  type SyncTargetType,
} from './eventBus.contracts'

const TARGET_RESOURCE_KEYS: Record<SyncTargetType, readonly string[]> = {
  [SyncTarget.GRAPH]: ['resource_id', 'node_id', 'edge_id', 'id'],
  [SyncTarget.GALLERY]: [
    'resource_id',
    'asset_id',
    'image_id',
    'video_id',
    'id',
    'url',
    'thumbnail_url',
  ],
  [SyncTarget.FILE_TREE]: ['resource_id', 'path', 'file_path', 'id'],
  [SyncTarget.TOOLS]: ['resource_id', 'tool_id', 'tool_name', 'template_id', 'template_name', 'id'],
  [SyncTarget.PROCESSORS]: ['resource_id', 'processor_id', 'id'],
  [SyncTarget.AI_INSTANCES]: ['resource_id', 'ai_instance_id', 'id'],
  [SyncTarget.SESSIONS]: ['resource_id', 'session_id', 'id'],
  [SyncTarget.HITL]: ['resource_id', 'checkpoint_id', 'id'],
  [SyncTarget.CORPUS]: ['resource_id', 'node_id', 'edge_id', 'id'],
  [SyncTarget.CONNECTORS]: ['resource_id', 'connector_id', 'id'],
  [SyncTarget.VIEWPORT]: ['resource_id', 'session_id', 'viewport_id', 'id'],
  [SyncTarget.TERMINAL]: ['resource_id', 'session_id', 'terminal_id', 'id'],

  [SyncTarget.BOARD]: ['resource_id', 'board_id', 'id'],
}

const GLOBAL_RESOURCE_KEYS: readonly string[] = [
  'resource_id',
  'path',
  'file_path',
  'asset_id',
  'image_id',
  'video_id',
  'tool_id',
  'tool_name',
  'template_id',
  'template_name',
  'processor_id',
  'ai_instance_id',
  'session_id',
  'connector_id',
  'channel_id',
  'node_id',
  'edge_id',
  'checkpoint_id',

  'board_id',
  'id',
]

function toResourceId(value: unknown): string | undefined {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : undefined
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value)
  }
  return undefined
}

function getNestedResourceId(data?: SSEEventData): string | undefined {
  if (!data || typeof data !== 'object') return undefined

  const asset = (typeof data.asset === 'object' && data.asset
    ? (data.asset as Record<string, unknown>)
    : undefined)
  const image = (typeof data.image === 'object' && data.image
    ? (data.image as Record<string, unknown>)
    : undefined)

  return (
    toResourceId(image?.image_id) ||
    toResourceId(image?.id) ||
    toResourceId(image?.asset_id) ||
    toResourceId(asset?.asset_id) ||
    toResourceId(asset?.id) ||
    toResourceId(data.asset_url) ||
    undefined
  )
}

export function resolveResourceIdForTarget(
  eventType: string,
  data: SSEEventData | undefined,
  target?: SyncTargetType
): string | undefined {
  if (!data) return undefined

  const targetKeys = target ? TARGET_RESOURCE_KEYS[target] || [] : []
  const keys = [...targetKeys, ...GLOBAL_RESOURCE_KEYS]

  for (const key of keys) {
    const candidate = toResourceId(data[key])
    if (candidate) return candidate
  }

  const nested = getNestedResourceId(data)
  if (nested) return nested

  void eventType
  return undefined
}

export function normalizeAction(action: unknown): SyncActionType | null {
  if (typeof action !== 'string') return null
  const normalized = action.toLowerCase().trim()

  if (['created', 'create', 'added', 'add'].includes(normalized)) {
    return SyncAction.CREATED
  }
  if (['updated', 'update', 'changed', 'change', 'connected', 'disconnected'].includes(normalized)) {
    return SyncAction.UPDATED
  }
  if (['deleted', 'delete', 'removed', 'remove'].includes(normalized)) {
    return SyncAction.DELETED
  }
  if (['refresh', 'refetch', 'reload'].includes(normalized)) {
    return SyncAction.REFRESH
  }
  if (['invalidate', 'invalidated'].includes(normalized)) {
    return SyncAction.INVALIDATE
  }
  if (['merge', 'merged'].includes(normalized)) {
    return SyncAction.MERGE
  }
  if (['reorder', 'reordered'].includes(normalized)) {
    return SyncAction.REORDER
  }

  return null
}
