import type { TranslationKey } from '../../../locales'

export type ConnectorPolicyValue = 'allow' | 'ask' | 'deny'

export interface DangerousActionDefinition<T extends string> {
  key: T
  labelKey: TranslationKey
  descriptionKey: TranslationKey
}

export interface TerminalDangerousActionsState {
  spawn: ConnectorPolicyValue
  send_command: ConnectorPolicyValue
  export_buffer: ConnectorPolicyValue
  close: ConnectorPolicyValue
}

export interface ShellDangerousActionsState {
  run: ConnectorPolicyValue
  run_and_wait: ConnectorPolicyValue
  status: ConnectorPolicyValue
  logs: ConnectorPolicyValue
  input: ConnectorPolicyValue
  kill: ConnectorPolicyValue
}

export const DEFAULT_TERMINAL_DANGEROUS_ACTIONS: TerminalDangerousActionsState = {
  spawn: 'allow',
  send_command: 'allow',
  export_buffer: 'ask',
  close: 'allow',
}

export const DEFAULT_SHELL_DANGEROUS_ACTIONS: ShellDangerousActionsState = {
  run: 'allow',
  run_and_wait: 'allow',
  status: 'allow',
  logs: 'allow',
  input: 'allow',
  kill: 'allow',
}

export const TERMINAL_DANGEROUS_ACTIONS: DangerousActionDefinition<keyof TerminalDangerousActionsState>[] = [
  {
    key: 'spawn',
    labelKey: 'terminalConnector.terminalDangerousActions.spawn.label',
    descriptionKey: 'terminalConnector.terminalDangerousActions.spawn.description',
  },
  {
    key: 'send_command',
    labelKey: 'terminalConnector.terminalDangerousActions.send_command.label',
    descriptionKey: 'terminalConnector.terminalDangerousActions.send_command.description',
  },
  {
    key: 'export_buffer',
    labelKey: 'terminalConnector.terminalDangerousActions.export_buffer.label',
    descriptionKey: 'terminalConnector.terminalDangerousActions.export_buffer.description',
  },
  {
    key: 'close',
    labelKey: 'terminalConnector.terminalDangerousActions.close.label',
    descriptionKey: 'terminalConnector.terminalDangerousActions.close.description',
  },
]

export const SHELL_DANGEROUS_ACTIONS: DangerousActionDefinition<keyof ShellDangerousActionsState>[] = [
  {
    key: 'run',
    labelKey: 'terminalConnector.shellDangerousActions.run.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.run.description',
  },
  {
    key: 'run_and_wait',
    labelKey: 'terminalConnector.shellDangerousActions.run_and_wait.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.run_and_wait.description',
  },
  {
    key: 'status',
    labelKey: 'terminalConnector.shellDangerousActions.status.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.status.description',
  },
  {
    key: 'logs',
    labelKey: 'terminalConnector.shellDangerousActions.logs.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.logs.description',
  },
  {
    key: 'input',
    labelKey: 'terminalConnector.shellDangerousActions.input.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.input.description',
  },
  {
    key: 'kill',
    labelKey: 'terminalConnector.shellDangerousActions.kill.label',
    descriptionKey: 'terminalConnector.shellDangerousActions.kill.description',
  },
]

const VALID_POLICY_VALUES = new Set<ConnectorPolicyValue>(['allow', 'ask', 'deny'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizePolicyRecord(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) return {}

  const normalized: Record<string, unknown> = {}
  for (const [rawKey, rawValue] of Object.entries(value)) {
    const key = rawKey.trim().toLowerCase()
    if (!key) continue
    normalized[key] = rawValue
  }
  return normalized
}

function normalizePolicyValue(value: unknown, fallback: ConnectorPolicyValue): ConnectorPolicyValue {
  const normalized = typeof value === 'string' ? value.trim().toLowerCase() : ''
  if (VALID_POLICY_VALUES.has(normalized as ConnectorPolicyValue)) {
    return normalized as ConnectorPolicyValue
  }
  return fallback
}

function inferLegacyTerminalExportBufferPolicy(
  normalizedSource: Record<string, unknown>
): ConnectorPolicyValue | undefined {
  if ('export_buffer' in normalizedSource) return undefined
  if (!('spawn' in normalizedSource && 'send_command' in normalizedSource && 'close' in normalizedSource)) {
    return undefined
  }
  return normalizePolicyValue(
    normalizedSource.send_command,
    DEFAULT_TERMINAL_DANGEROUS_ACTIONS.export_buffer
  )
}

export function resolveTerminalDangerousActions(value: unknown): TerminalDangerousActionsState {
  const source = normalizePolicyRecord(value)
  const inferredExportBuffer = inferLegacyTerminalExportBufferPolicy(source)

  return {
    spawn: normalizePolicyValue(source.spawn, DEFAULT_TERMINAL_DANGEROUS_ACTIONS.spawn),
    send_command: normalizePolicyValue(
      source.send_command,
      DEFAULT_TERMINAL_DANGEROUS_ACTIONS.send_command
    ),
    export_buffer: normalizePolicyValue(
      source.export_buffer,
      inferredExportBuffer ?? DEFAULT_TERMINAL_DANGEROUS_ACTIONS.export_buffer
    ),
    close: normalizePolicyValue(source.close, DEFAULT_TERMINAL_DANGEROUS_ACTIONS.close),
  }
}

export function resolveShellDangerousActions(value: unknown): ShellDangerousActionsState {
  const source = normalizePolicyRecord(value)
  return {
    run: normalizePolicyValue(source.run, DEFAULT_SHELL_DANGEROUS_ACTIONS.run),
    run_and_wait: normalizePolicyValue(
      source.run_and_wait,
      DEFAULT_SHELL_DANGEROUS_ACTIONS.run_and_wait
    ),
    status: normalizePolicyValue(source.status, DEFAULT_SHELL_DANGEROUS_ACTIONS.status),
    logs: normalizePolicyValue(source.logs, DEFAULT_SHELL_DANGEROUS_ACTIONS.logs),
    input: normalizePolicyValue(source.input, DEFAULT_SHELL_DANGEROUS_ACTIONS.input),
    kill: normalizePolicyValue(source.kill, DEFAULT_SHELL_DANGEROUS_ACTIONS.kill),
  }
}
