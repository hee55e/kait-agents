type FilesystemPresentationToolName =
  | 'filesystem'
  | 'list_directory'
  | 'directory_tree'
  | 'glob'
  | 'grep'
  | 'search_files'
  | 'read_file'
  | 'write_file'
  | 'edit_file'
  | 'batch_edit'
  | 'move_file'
  | 'copy_file'
  | 'delete_file'
  | 'create_directory'
  | 'get_file_info'

type FileOpsAction =
  | 'read'
  | 'write'
  | 'edit'
  | 'batch_edit'
  | 'move'
  | 'rename'
  | 'copy'
  | 'delete'
  | 'mkdir'
  | 'stat'
  | 'info'

type DiscoveryAction =
  | 'list'
  | 'names'
  | 'content'
  | 'hybrid'
  | 'tree'

export interface FilesystemPresentationInput {
  toolName?: unknown
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  result?: unknown
  partialArguments?: unknown
}

export interface FilesystemPresentationMeta {
  rawToolName: string
  effectiveToolName: string
  isFileOps: boolean
  isDiscovery: boolean
  requestedAction: string | null
  normalizedAction: string | null
  badgeLabel: string | null
}

const FILE_OPS_ACTION_ALIASES: Record<string, string> = {
  rename: 'move',
  info: 'stat',
}

const FILE_OPS_TOOL_BY_ACTION: Record<string, FilesystemPresentationToolName> = {
  read: 'read_file',
  stat: 'get_file_info',
  write: 'write_file',
  edit: 'edit_file',
  batch_edit: 'batch_edit',
  move: 'move_file',
  copy: 'copy_file',
  delete: 'delete_file',
  mkdir: 'create_directory',
}

const DISCOVERY_TOOL_BY_ACTION: Record<string, FilesystemPresentationToolName> = {
  list: 'list_directory',
  names: 'glob',
  content: 'grep',
  hybrid: 'search_files',
  tree: 'directory_tree',
}


function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function hasOwn(payload: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(payload, key)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function normalizeToolName(value: unknown): string {
  return toText(value)?.toLowerCase() || ''
}

function parseJsonSafely(raw: string): unknown {
  const trimmed = raw.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) {
    const firstLine = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n').trim().split('\n', 1)[0] || raw
    return { message: firstLine }
  }
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    try {
      const fixed = trimmed.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
      return JSON.parse(fixed) as unknown
    } catch {
      return { message: raw }
    }
  }
}

function extractPartialArgumentsPayload(value: unknown): Record<string, unknown> {
  if (isRecord(value)) return value
  if (typeof value !== 'string' || !value.trim().startsWith('{')) return {}

  try {
    const parsed = JSON.parse(value) as unknown
    return isRecord(parsed) ? parsed : {}
  } catch {
    const action = value.match(/"action"\s*:\s*"([^"]+)/)?.[1]
    const payload: Record<string, unknown> = {}
    if (action) payload.action = action
    if (/"content"\s*:/.test(value) || /"file_content"\s*:/.test(value) || /"written_content"\s*:/.test(value)) {
      payload.content = ''
    }
    if (/"edits"\s*:/.test(value) || /"files"\s*:/.test(value)) {
      payload.edits = []
    }
    return payload
  }
}

function extractPayload(result: unknown): Record<string, unknown> {
  let parsed = result
  if (typeof result === 'string') {
    parsed = parseJsonSafely(result)
  }

  if (!isRecord(parsed)) return {}
  if (isRecord(parsed.data)) {
    const payload: Record<string, unknown> = { ...parsed.data }
    for (const key of ['action', 'requested_action', 'operation', 'op', 'strategy', 'executed_tools']) {
      if (hasOwn(parsed, key)) {
        payload[key] = parsed[key]
      }
    }
    return payload
  }
  return parsed
}

export function normalizeFileOpsAction(rawAction: unknown): {
  requestedAction: string | null
  normalizedAction: string | null
} {
  const requestedAction = toText(rawAction)?.toLowerCase() || null
  if (!requestedAction) {
    return {
      requestedAction: null,
      normalizedAction: null,
    }
  }

  return {
    requestedAction,
    normalizedAction: FILE_OPS_ACTION_ALIASES[requestedAction] || requestedAction,
  }
}

export function normalizeDiscoveryAction(rawAction: unknown): {
  requestedAction: string | null
  normalizedAction: string | null
} {
  const requestedAction = toText(rawAction)?.toLowerCase() || null
  if (!requestedAction) {
    return {
      requestedAction: null,
      normalizedAction: null,
    }
  }

  return {
    requestedAction,
    normalizedAction: requestedAction,
  }
}

function nestedRequestAction(source: Record<string, unknown> | undefined): unknown {
  const request = source?.request
  return isRecord(request) ? request.action : undefined
}

function resolveFileOpsAction(
  input: FilesystemPresentationInput,
  payload: Record<string, unknown>
): { requestedAction: string | null; normalizedAction: string | null } {
  const candidates = [
    input.arguments?.action,
    nestedRequestAction(input.arguments),
    input.toolArgs?.action,
    nestedRequestAction(input.toolArgs),
    payload.action,
    payload.requested_action,
    payload.operation,
    payload.op,
  ]

  for (const candidate of candidates) {
    const normalized = normalizeFileOpsAction(candidate)
    if (normalized.requestedAction) return normalized
  }

  return {
    requestedAction: null,
    normalizedAction: null,
  }
}

function resolveDiscoveryAction(
  input: FilesystemPresentationInput,
  payload: Record<string, unknown>
): { requestedAction: string | null; normalizedAction: string | null } {
  const candidates = [
    input.arguments?.action,
    input.toolArgs?.action,
    payload.action,
    payload.requested_action,
    payload.operation,
    payload.op,
  ]

  for (const candidate of candidates) {
    const normalized = normalizeDiscoveryAction(candidate)
    if (normalized.requestedAction) return normalized
  }

  return {
    requestedAction: null,
    normalizedAction: null,
  }
}

function looksLikeBatchEditPayload(payload: Record<string, unknown>): boolean {
  return (
    Array.isArray(payload.files)
    && hasOwn(payload, 'files_requested')
    && hasOwn(payload, 'total_edits')
    && hasOwn(payload, 'total_replacements')
  )
}

function resolveFileOpsFallbackTool(payload: Record<string, unknown>): FilesystemPresentationToolName {
  if (looksLikeBatchEditPayload(payload)) {
    return 'batch_edit'
  }

  if (
    toText(payload.destination) ||
    toText(payload.destination_path)
  ) {
    if (typeof payload.files_copied === 'number' || /copied/i.test(toText(payload.message) || '')) {
      return 'copy_file'
    }
    return 'move_file'
  }

  if (typeof payload.deleted === 'boolean') {
    return 'delete_file'
  }

  if (typeof payload.created === 'boolean') {
    const payloadType = normalizeToolName(payload.type)
    if (payloadType === 'directory' || toText(payload.path)) {
      return 'create_directory'
    }
  }

  if (
    typeof payload.total_lines === 'number' ||
    typeof payload.content === 'string' ||
    payload.truncated === true
  ) {
    return 'read_file'
  }

  if (
    typeof payload.size === 'number' ||
    typeof payload.size_bytes === 'number' ||
    Boolean(toText(payload.type)) ||
    typeof payload.exists === 'boolean'
  ) {
    return 'get_file_info'
  }

  return 'filesystem'
}

function resolveDiscoveryFallbackTool(payload: Record<string, unknown>): FilesystemPresentationToolName {
  const executedTools = Array.isArray(payload.executed_tools)
    ? payload.executed_tools.map((item) => normalizeToolName(item)).filter(Boolean)
    : []
  const strategy = normalizeToolName(payload.strategy)

  if (executedTools.includes('directory_tree') || isRecord(payload.tree)) {
    return 'directory_tree'
  }

  if (executedTools.includes('search_files') || strategy === 'search_files') {
    return 'search_files'
  }

  if (executedTools.includes('grep') || Array.isArray(payload.matches)) {
    return 'grep'
  }

  if (executedTools.includes('glob') || Array.isArray(payload.results) || Array.isArray(payload.files)) {
    return 'glob'
  }

  if (executedTools.includes('list_directory') || Array.isArray(payload.items)) {
    return 'list_directory'
  }

  return 'filesystem'
}

export function resolveFilesystemPresentationMeta(
  input: FilesystemPresentationInput
): FilesystemPresentationMeta {
  const rawToolName = normalizeToolName(input.toolName)
  if (rawToolName !== 'file_ops' && rawToolName !== 'discovery') {
    return {
      rawToolName,
      effectiveToolName: rawToolName,
      isFileOps: false,
      isDiscovery: false,
      requestedAction: null,
      normalizedAction: null,
      badgeLabel: null,
    }
  }

  const payload = {
    ...extractPartialArgumentsPayload(input.partialArguments),
    ...extractPayload(input.result),
  }
  if (rawToolName === 'file_ops') {
    const { requestedAction, normalizedAction } = resolveFileOpsAction(input, payload)
    const effectiveToolName = normalizedAction
      ? FILE_OPS_TOOL_BY_ACTION[normalizedAction] || 'filesystem'
      : resolveFileOpsFallbackTool(payload)

    return {
      rawToolName,
      effectiveToolName,
      isFileOps: true,
      isDiscovery: false,
      requestedAction,
      normalizedAction,
      badgeLabel: requestedAction ? `file_ops:${requestedAction}` : 'file_ops',
    }
  }

  const { requestedAction, normalizedAction } = resolveDiscoveryAction(input, payload)
  const effectiveToolName = normalizedAction
    ? DISCOVERY_TOOL_BY_ACTION[normalizedAction] || 'filesystem'
    : resolveDiscoveryFallbackTool(payload)

  return {
    rawToolName,
    effectiveToolName,
    isFileOps: false,
    isDiscovery: true,
    requestedAction,
    normalizedAction,
    badgeLabel: requestedAction ? `discovery:${requestedAction}` : 'discovery',
  }
}

export function resolveFilesystemPresentationToolName(
  input: FilesystemPresentationInput
): string {
  return resolveFilesystemPresentationMeta(input).effectiveToolName
}
