export const GRAPH_EDITOR_TOOLS = [
  'add_node',
  'update_node',
  'remove_node',
  'add_edge',
  'remove_edge',
  'set_entry_node',
  'get_graph',
] as const

export const TOOL_MANAGEMENT_TOOLS = [
  'create_user_tool',
  'delete_user_tool',
  'update_user_tool',
  'list_user_tools',
  'bind_tool_to_processor',
] as const

export const PROCESSOR_MANAGEMENT_TOOLS = [
  'create_processor',
  'delete_processor',
  'update_processor',
] as const

export const AI_MANAGEMENT_TOOLS = [
  'create_ai_instance',
  'delete_ai_instance',
  'update_ai_instance',
] as const

export const MAIN_STREAM_CHANNEL_KEY = '__main__'

export const SESSION_HISTORY_CACHE_TTL_MS = 12_000
export const SESSION_HISTORY_CACHE_MAX_ENTRIES = 40

export function isCancelledRequestError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  const typed = error as { name?: string; code?: string; message?: string }
  if (typed.name === 'AbortError' || typed.name === 'CanceledError') return true
  if (typed.code === 'ERR_CANCELED') return true
  const message = String(typed.message || '').toLowerCase()
  return message.includes('aborted') || message.includes('canceled') || message.includes('cancelled')
}
