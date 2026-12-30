function asNormalizedToolName(value: unknown): string {
  return typeof value === 'string' ? value.trim().toLowerCase() : ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

const COMMAND_RUNNER_AUX_TOOLS = new Set(['command_status', 'send_command_input', 'read_terminal'])
const COMMAND_RUNNER_AUX_ACTIONS = new Set(['status', 'logs', 'input', 'kill'])

export function resolveCommandRunnerAuxiliaryAction(argumentsValue: unknown): string {
  const args = asRecord(argumentsValue)
  if (!args) return ''
  const action = args.action
  if (typeof action !== 'string') return ''
  return action.trim().toLowerCase()
}

export function isCommandRunnerAuxiliaryEvent(
  toolName: unknown,
  argumentsValue: unknown
): boolean {
  const normalizedToolName = asNormalizedToolName(toolName)
  if (!normalizedToolName) return false
  if (COMMAND_RUNNER_AUX_TOOLS.has(normalizedToolName)) return true
  if (normalizedToolName !== 'shell') return false
  const action = resolveCommandRunnerAuxiliaryAction(argumentsValue)
  if (!action) return false
  return COMMAND_RUNNER_AUX_ACTIONS.has(action)
}
