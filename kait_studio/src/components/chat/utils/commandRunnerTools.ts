const COMMAND_RUNNER_CANONICAL_TOOL_NAME = 'shell'

const COMMAND_RUNNER_TOOL_ALIAS_MAP: Record<string, string> = {
  shell: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  run: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  run_and_wait: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  run_command: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  command_status: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  send_command_input: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
  read_terminal: COMMAND_RUNNER_CANONICAL_TOOL_NAME,
}

export function normalizeCommandRunnerToolName(value: unknown): string {
  if (typeof value !== 'string') return ''
  const normalized = value.trim().toLowerCase()
  if (!normalized) return ''
  return COMMAND_RUNNER_TOOL_ALIAS_MAP[normalized] || normalized
}

export function isCommandRunnerToolName(value: unknown): boolean {
  return normalizeCommandRunnerToolName(value) === COMMAND_RUNNER_CANONICAL_TOOL_NAME
}
