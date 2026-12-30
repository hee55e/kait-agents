export const CORPUS_CANONICAL_TOOL_NAME = 'corpus'

const CORPUS_ACTION_BY_LEGACY_TOOL_NAME = {
  corpus_list: 'list',
  corpus_read: 'read',
  corpus_write: 'write',
  corpus_edit: 'patch',
  corpus_delete: 'delete',
  corpus_on_off: 'context_projection',
  corpus_set_active: 'context_projection',
} as const

const CORPUS_TOOL_NAME_ALIASES = new Set<string>([
  CORPUS_CANONICAL_TOOL_NAME,
  'corpus_bulk',
  ...Object.keys(CORPUS_ACTION_BY_LEGACY_TOOL_NAME),
])

const CORPUS_ACTION_ALIAS_MAP = {
  list: 'list',
  ls: 'list',
  read: 'read',
  get: 'read',
  search: 'search',
  hybrid: 'search',
  query: 'search',
  write: 'write',
  create: 'write',
  patch: 'patch',
  edit: 'patch',
  update: 'patch',
  delete: 'delete',
  del: 'delete',
  remove: 'delete',
  rm: 'delete',
  context_projection: 'context_projection',
  'context-projection': 'context_projection',
  projection: 'context_projection',
  set_active: 'context_projection',
  'set-active': 'context_projection',
  on_off: 'context_projection',
  'on-off': 'context_projection',
  onoff: 'context_projection',
  toggle: 'context_projection',
  activate: 'context_projection',
  deactivate: 'context_projection',
  state: 'context_projection',
} as const

type CorpusLegacyToolName = keyof typeof CORPUS_ACTION_BY_LEGACY_TOOL_NAME
type CorpusActionAlias = keyof typeof CORPUS_ACTION_ALIAS_MAP
export type CorpusAction = (typeof CORPUS_ACTION_ALIAS_MAP)[CorpusActionAlias]

function asNonEmptyString(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function parseRecord(value: unknown): Record<string, unknown> | null {
  const asObject = asRecord(value)
  if (asObject) return asObject
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || (!text.startsWith('{') && !text.startsWith('['))) return null
  try {
    const parsed = JSON.parse(text) as unknown
    return asRecord(parsed)
  } catch {
    return null
  }
}

export function normalizeCorpusToolName(value: unknown): string {
  const normalized = asNonEmptyString(value)?.toLowerCase() || ''
  if (!normalized) return ''
  if (CORPUS_TOOL_NAME_ALIASES.has(normalized)) return CORPUS_CANONICAL_TOOL_NAME
  return normalized
}

export function isCorpusToolName(value: unknown): boolean {
  return normalizeCorpusToolName(value) === CORPUS_CANONICAL_TOOL_NAME
}

function normalizeCorpusAction(value: unknown): CorpusAction | null {
  const normalized = asNonEmptyString(value)?.toLowerCase() || ''
  if (!normalized) return null
  return (CORPUS_ACTION_ALIAS_MAP as Record<string, CorpusAction>)[normalized] || null
}

function resolveActionFromLegacyToolName(value: unknown): CorpusAction | null {
  const normalized = asNonEmptyString(value)?.toLowerCase() || ''
  if (!normalized) return null
  return (CORPUS_ACTION_BY_LEGACY_TOOL_NAME as Record<CorpusLegacyToolName, CorpusAction>)[
    normalized as CorpusLegacyToolName
  ] || null
}

function resolveActionFromArgs(args: unknown): CorpusAction | null {
  const payload = parseRecord(args)
  if (!payload) return null
  return normalizeCorpusAction(payload.action)
}

function resolveOperationField(record: Record<string, unknown> | null): CorpusAction | null {
  if (!record) return null
  const fromOperation = normalizeCorpusAction(record.operation)
  if (fromOperation) return fromOperation
  const fromAction = normalizeCorpusAction(record.action)
  if (fromAction) return fromAction
  return null
}

function resolveActionFromResult(result: unknown): CorpusAction | null {
  const payload = parseRecord(result)
  if (!payload) return null

  const direct = resolveOperationField(payload)
  if (direct) return direct

  const data = resolveOperationField(asRecord(payload.data))
  if (data) return data

  return resolveOperationField(asRecord(payload.result))
}

export function resolveCorpusAction(options: {
  toolName?: unknown
  argumentsValue?: unknown
  resultValue?: unknown
}): CorpusAction | null {
  const { toolName, argumentsValue, resultValue } = options
  const legacyAction = resolveActionFromLegacyToolName(toolName)
  if (legacyAction) return legacyAction
  if (!isCorpusToolName(toolName)) return null

  return (
    resolveActionFromArgs(argumentsValue) ||
    resolveActionFromResult(resultValue) ||
    null
  )
}

export function isCorpusStateAction(action: CorpusAction | null | undefined): boolean {
  return action === 'context_projection'
}
