import { useEffect, useMemo, useRef, useState } from 'react'
import apiClient from '../../../../api/client'
import type { ShellDiffEvidence } from '../../../../utils/diff'
import {
  resolveShellImageOutput,
  type ShellImageOutput,
} from '../../../common/terminal/shellImageOutput'
import { isCommandRunnerToolName } from '../../utils/commandRunnerTools'

const MAX_CLIENT_LOG_ENTRIES = 2000
const MAX_POLL_FAILURES = 4

const DEFAULT_BACKGROUND_LOG_WAIT_MS = 10_000
const DEFAULT_BACKGROUND_MIN_CYCLE_MS = 2_500
export type CommandRunnerStatus = 'running' | 'done' | 'error' | 'not_found' | null

export interface CommandRunnerLogEntry {
  seq: number
  stream: 'stdout' | 'stderr'
  chunk: string
  ts: number
}

export interface CommandRunnerLogsMeta {
  mode: string | null
  availableCount: number | null
  returnedCount: number | null
  droppedHeadCount: number
  droppedTailCount: number
}


export interface PythonDependencyRecovery {
  kind: 'python_missing_module'
  import_name: string
  approval_required: boolean
  automatic_install: boolean
  recommended_action: 'inspect_project_environment' | 'request_install_approval' | 'rerun_with_available_interpreter' | 'install_in_current_interpreter'
  environment_mismatch: boolean
  package_name_status: 'resolved' | 'unresolved'
  package_name?: string
  environment: {
    cwd?: string
    python_executable?: string
    interpreter_reference?: string
  }
  available_interpreters?: Array<{
    python_executable: string
    module_state?: string
  }>
}

export interface CommandRunnerPollingState {
  isCommandRunner: boolean
  commandId: string | null
  status: CommandRunnerStatus
  isRunning: boolean
  exitCode: number | null
  error: string | null
  logs: CommandRunnerLogEntry[]
  logsMeta: CommandRunnerLogsMeta | null
  cursorNext: number
  truncated: boolean
  shell_ui?: {
    diff_evidence?: ShellDiffEvidence
  }
  shellImageOutput: ShellImageOutput | null
  dependencyRecovery: PythonDependencyRecovery | null
  interpreterExecutable: string | null
  stdout: string
  stderr: string
  polling: boolean
}

interface UseCommandRunnerPollingParams {
  toolName?: string
  result: unknown
  enabled?: boolean
  minCycleMs?: number
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function normalizeStatus(value: unknown): CommandRunnerStatus {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (!normalized) return null
  if (normalized === 'running') return 'running'
  if (normalized === 'done' || normalized === 'completed') return 'done'
  if (normalized === 'error' || normalized === 'failed') return 'error'
  if (normalized === 'not_found' || normalized === 'not-found') return 'not_found'
  return null
}

function toStringValue(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function toNumberValue(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim().length > 0) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function resolveStreamValue(
  payload: Record<string, unknown>,
  primaryKey: 'stdout' | 'stderr',
  tailKey: 'stdout_tail' | 'stderr_tail',
  truncatedKey: 'stdout_truncated' | 'stderr_truncated'
): string {
  const primary = toStringValue(payload[primaryKey])
  const tail = toStringValue(payload[tailKey])
  if (tail && payload[truncatedKey] === true) {
    return tail
  }
  return primary || tail
}

function resolveStdoutValue(payload: Record<string, unknown>): string {
  return resolveStreamValue(payload, 'stdout', 'stdout_tail', 'stdout_truncated')
}

function resolveStderrValue(payload: Record<string, unknown>): string {
  return resolveStreamValue(payload, 'stderr', 'stderr_tail', 'stderr_truncated')
}

function parseJsonString(raw: string): unknown {
  const trimmed = raw.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return raw
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return raw
  }
}

function extractPayload(raw: unknown): Record<string, unknown> {
  if (isRecord(raw)) {
    if ('output' in raw) {
      const nested = extractPayload(raw.output)
      const success = raw.success
      const error = raw.error
      if (success !== undefined && nested.success === undefined) nested.success = success
      if (error !== undefined && nested.error === undefined) nested.error = error
      return nested
    }
    return raw
  }
  if (typeof raw === 'string') {
    const parsed = parseJsonString(raw)
    if (isRecord(parsed)) return parsed
    return { stdout: raw }
  }
  return {}
}

function normalizeLogEntry(raw: unknown, fallbackSeq: number): CommandRunnerLogEntry | null {
  if (!isRecord(raw)) return null
  const streamRaw = toStringValue(raw.stream).toLowerCase()
  const stream: 'stdout' | 'stderr' = streamRaw === 'stderr' ? 'stderr' : 'stdout'
  const chunk = toStringValue(raw.chunk)
  if (!chunk) return null
  const seq = toNumberValue(raw.seq) ?? fallbackSeq
  const ts = toNumberValue(raw.ts) ?? Date.now() / 1000
  return { seq, stream, chunk, ts }
}

function normalizeShellUi(raw: unknown): CommandRunnerPollingState['shell_ui'] | undefined {
  if (!isRecord(raw)) return undefined
  return {
    diff_evidence: isRecord(raw.diff_evidence) ? (raw.diff_evidence as ShellDiffEvidence) : undefined,
  }
}


function normalizeDependencyRecovery(raw: unknown): PythonDependencyRecovery | null {
  if (!isRecord(raw)) return null
  if (raw.kind !== 'python_missing_module') return null
  const importName = toStringValue(raw.import_name).trim()
  const recommendedAction = toStringValue(raw.recommended_action).trim()
  if (!importName) return null
  if (
    recommendedAction !== 'inspect_project_environment' &&
    recommendedAction !== 'request_install_approval' &&
    recommendedAction !== 'rerun_with_available_interpreter'
  ) {
    return null
  }

  const environmentRaw = isRecord(raw.environment) ? raw.environment : {}
  const environment = {
    cwd: toStringValue(environmentRaw.cwd).trim() || undefined,
    python_executable: toStringValue(environmentRaw.python_executable).trim() || undefined,
    interpreter_reference: toStringValue(environmentRaw.interpreter_reference).trim() || undefined,
  }
  const availableInterpreters = Array.isArray(raw.available_interpreters)
    ? raw.available_interpreters.flatMap((candidate) => {
        if (!isRecord(candidate)) return []
        const pythonExecutable = toStringValue(candidate.python_executable).trim()
        if (!pythonExecutable) return []
        const moduleState = toStringValue(candidate.module_state).trim()
        return [{
          python_executable: pythonExecutable,
          module_state: moduleState || undefined,
        }]
      })
    : []

  return {
    kind: 'python_missing_module',
    import_name: importName,
    approval_required: raw.approval_required === true,
    automatic_install: raw.automatic_install === true,
    recommended_action: recommendedAction,
    environment_mismatch: raw.environment_mismatch === true,
    package_name_status: 'unresolved',
    environment,
    available_interpreters: availableInterpreters.length > 0 ? availableInterpreters : undefined,
  }
}

function normalizeLogs(raw: unknown): CommandRunnerLogEntry[] {
  if (!Array.isArray(raw)) return []
  const normalized: CommandRunnerLogEntry[] = []
  raw.forEach((entry, index) => {
    const next = normalizeLogEntry(entry, index)
    if (next) normalized.push(next)
  })
  return normalized
}

function normalizeLogsMeta(raw: unknown): CommandRunnerLogsMeta | null {
  if (!isRecord(raw)) return null
  const droppedHeadCount = toNumberValue(raw.dropped_head_count) ?? 0
  const droppedTailCount = toNumberValue(raw.dropped_tail_count) ?? 0
  const availableCount = toNumberValue(raw.available_count)
  const returnedCount = toNumberValue(raw.returned_count)
  const mode = toStringValue(raw.mode).trim() || null
  if (
    mode === null &&
    availableCount === null &&
    returnedCount === null &&
    droppedHeadCount === 0 &&
    droppedTailCount === 0
  ) {
    return null
  }
  return {
    mode,
    availableCount,
    returnedCount,
    droppedHeadCount: Math.max(0, droppedHeadCount),
    droppedTailCount: Math.max(0, droppedTailCount),
  }
}

function computeShellImageSignature(payload: Record<string, unknown>): string {
  const image = resolveShellImageOutput(payload)
  if (!image) return ''
  return [
    image.imageUrl,
    image.mediaType ?? '',
    image.source ?? '',
    image.protocols.join(','),
    image.intrinsicWidthPx ?? '',
    image.intrinsicHeightPx ?? '',
  ].join(':')
}

function computeLogsMetaSignature(payload: Record<string, unknown>): string {
  const logsMeta = normalizeLogsMeta(payload.logs_meta)
  if (!logsMeta) return ''
  return [
    logsMeta.mode ?? '',
    logsMeta.availableCount ?? '',
    logsMeta.returnedCount ?? '',
    logsMeta.droppedHeadCount,
    logsMeta.droppedTailCount,
  ].join(':')
}


function computeDependencyRecoverySignature(payload: Record<string, unknown>): string {
  const recovery = normalizeDependencyRecovery(payload.dependency_recovery)
  return recovery ? JSON.stringify(recovery) : ''
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function executeShellAction(inputs: Record<string, unknown>): Promise<Record<string, unknown>> {
  const response = await apiClient.executeUtcpTool('shell', inputs)
  return extractPayload(response)
}

function mergeLogEntries(
  previous: CommandRunnerLogEntry[],
  incoming: CommandRunnerLogEntry[]
): CommandRunnerLogEntry[] {
  if (incoming.length === 0) return previous
  const existingSeq = new Set(previous.map((entry) => entry.seq))
  const merged = [...previous]
  let didAppend = false
  incoming.forEach((entry) => {
    if (existingSeq.has(entry.seq)) return
    existingSeq.add(entry.seq)
    merged.push(entry)
    didAppend = true
  })
  if (!didAppend) return previous
  merged.sort((a, b) => a.seq - b.seq)
  if (merged.length > MAX_CLIENT_LOG_ENTRIES) {
    return merged.slice(merged.length - MAX_CLIENT_LOG_ENTRIES)
  }
  return merged
}

function computeSignature(payload: Record<string, unknown>): string {
  return [
    toStringValue(payload.command_id),
    toStringValue(payload.status),
    toStringValue(payload.exit_code),
    toStringValue(payload.error),
    toStringValue(payload.cursor_next),
    computeLogsMetaSignature(payload),
    computeShellImageSignature(payload),
    computeDependencyRecoverySignature(payload),
    toStringValue(payload.interpreter_executable),
    resolveStdoutValue(payload).length,
    resolveStderrValue(payload).length,
  ].join('|')
}

export function useCommandRunnerPolling({
  toolName,
  result,
  enabled = true,
  minCycleMs = DEFAULT_BACKGROUND_MIN_CYCLE_MS,
}: UseCommandRunnerPollingParams): CommandRunnerPollingState {
  const isCommandRunner = enabled && isCommandRunnerToolName(toolName)
  const safeMinCycleMs = Math.max(0, Math.floor(minCycleMs))

  const initialPayload = useMemo(() => extractPayload(result), [result])
  const initialSignature = useMemo(() => computeSignature(initialPayload), [initialPayload])
  const seedSignatureRef = useRef<string>('')

  const [commandId, setCommandId] = useState<string | null>(
    toStringValue(initialPayload.command_id).trim() || null
  )
  const [status, setStatus] = useState<CommandRunnerStatus>(normalizeStatus(initialPayload.status))
  const [exitCode, setExitCode] = useState<number | null>(toNumberValue(initialPayload.exit_code))
  const [error, setError] = useState<string | null>(toStringValue(initialPayload.error) || null)
  const [logs, setLogs] = useState<CommandRunnerLogEntry[]>(normalizeLogs(initialPayload.logs))
  const [logsMeta, setLogsMeta] = useState<CommandRunnerLogsMeta | null>(normalizeLogsMeta(initialPayload.logs_meta))
  const [cursorNext, setCursorNext] = useState<number>(toNumberValue(initialPayload.cursor_next) ?? 0)
  const [truncated, setTruncated] = useState<boolean>(Boolean(initialPayload.truncated))
  const [shellUi, setShellUi] = useState<CommandRunnerPollingState['shell_ui']>(() => normalizeShellUi(initialPayload.shell_ui))
  const [shellImageOutput, setShellImageOutput] = useState<ShellImageOutput | null>(() => resolveShellImageOutput(initialPayload))
  const [dependencyRecovery, setDependencyRecovery] = useState<PythonDependencyRecovery | null>(
    () => normalizeDependencyRecovery(initialPayload.dependency_recovery)
  )
  const [interpreterExecutable, setInterpreterExecutable] = useState<string | null>(
    () => toStringValue(initialPayload.interpreter_executable).trim() || null
  )
  const [stdout, setStdout] = useState<string>(resolveStdoutValue(initialPayload))
  const [stderr, setStderr] = useState<string>(resolveStderrValue(initialPayload))
  const [polling, setPolling] = useState<boolean>(false)

  const runtimeRef = useRef({
    commandId,
    status,
    cursorNext,
  })

  useEffect(() => {
    runtimeRef.current = {
      commandId,
      status,
      cursorNext,
    }
  }, [commandId, status, cursorNext])

  useEffect(() => {
    if (!isCommandRunner) return
    if (seedSignatureRef.current === initialSignature) return
    seedSignatureRef.current = initialSignature

    const nextCommandId = toStringValue(initialPayload.command_id).trim() || null
    const nextStatus = normalizeStatus(initialPayload.status)
    const nextExitCode = toNumberValue(initialPayload.exit_code)
    const nextError = toStringValue(initialPayload.error) || null
    const nextCursor = toNumberValue(initialPayload.cursor_next) ?? 0
    const nextLogs = normalizeLogs(initialPayload.logs)
    const nextLogsMeta = normalizeLogsMeta(initialPayload.logs_meta)
    const nextShellUi = normalizeShellUi(initialPayload.shell_ui)
    const nextShellImageOutput = resolveShellImageOutput(initialPayload)
    const nextDependencyRecovery = normalizeDependencyRecovery(initialPayload.dependency_recovery)
    const nextInterpreterExecutable = toStringValue(initialPayload.interpreter_executable).trim() || null
    const nextStdout = resolveStdoutValue(initialPayload)
    const nextStderr = resolveStderrValue(initialPayload)
    const previousCommandId = runtimeRef.current.commandId
    const commandChanged = previousCommandId !== nextCommandId

    setCommandId(nextCommandId)

    if (commandChanged) {
      setLogs(nextLogs)
      setLogsMeta(nextLogsMeta)
      setCursorNext(nextCursor)
      setTruncated(Boolean(initialPayload.truncated))
      setShellUi(nextShellUi)
      setShellImageOutput(nextShellImageOutput)
      setDependencyRecovery(nextDependencyRecovery)
      setInterpreterExecutable(nextInterpreterExecutable)
      setStdout(nextStdout)
      setStderr(nextStderr)
      setExitCode(nextExitCode)
      setError(nextError)
      setStatus(nextStatus)
      return
    }

    if (nextLogs.length > 0) {
      setLogs((current) => mergeLogEntries(current, nextLogs))
      setCursorNext(nextCursor)
    }
    if (nextLogsMeta) setLogsMeta(nextLogsMeta)
    if (nextStatus) setStatus(nextStatus)
    if (nextExitCode !== null) setExitCode(nextExitCode)
    if (nextError) setError(nextError)
    if (nextStdout) setStdout(nextStdout)
    if (nextStderr) setStderr(nextStderr)
    if (initialPayload.truncated !== undefined) setTruncated(Boolean(initialPayload.truncated))
    if (nextShellUi) setShellUi(nextShellUi)
    if (nextShellImageOutput) setShellImageOutput(nextShellImageOutput)
    if (nextDependencyRecovery) setDependencyRecovery(nextDependencyRecovery)
    if (nextInterpreterExecutable) setInterpreterExecutable(nextInterpreterExecutable)
  }, [initialPayload, initialSignature, isCommandRunner])

  useEffect(() => {
    if (!isCommandRunner) return
    if (!commandId) return
    if (status && status !== 'running') return

    let cancelled = false
    let consecutiveFailures = 0
    setPolling(true)

    const run = async (): Promise<void> => {
      while (!cancelled) {
        const cycleStartedAt = Date.now()
        const current = runtimeRef.current
        if (!current.commandId) break
        if (current.status && current.status !== 'running') break

        try {
          const logsPayload = await executeShellAction({
            action: 'logs',
            command_id: current.commandId,
            cursor: current.cursorNext,
            limit: 200,
            wait_ms: DEFAULT_BACKGROUND_LOG_WAIT_MS,
          })
          if (cancelled) return
          consecutiveFailures = 0

          const payloadLogs = normalizeLogs(logsPayload.logs)
          if (payloadLogs.length > 0) {
            setLogs((prev) => mergeLogEntries(prev, payloadLogs))
          }
          const payloadLogsMeta = normalizeLogsMeta(logsPayload.logs_meta)
          if (payloadLogsMeta) setLogsMeta(payloadLogsMeta)

          const nextCursor = toNumberValue(logsPayload.cursor_next)
          if (nextCursor !== null) setCursorNext(nextCursor)
          if (logsPayload.truncated !== undefined) setTruncated(Boolean(logsPayload.truncated))
          const logsShellUi = normalizeShellUi(logsPayload.shell_ui)
          if (logsShellUi) setShellUi(logsShellUi)
          const logsShellImageOutput = resolveShellImageOutput(logsPayload)
          if (logsShellImageOutput) setShellImageOutput(logsShellImageOutput)

          const logsDependencyRecovery = normalizeDependencyRecovery(logsPayload.dependency_recovery)
          if (logsDependencyRecovery) setDependencyRecovery(logsDependencyRecovery)
          const logsInterpreterExecutable = toStringValue(logsPayload.interpreter_executable).trim()
          if (logsInterpreterExecutable) setInterpreterExecutable(logsInterpreterExecutable)

          const nextStatus = normalizeStatus(logsPayload.status)
          if (nextStatus) setStatus(nextStatus)

          const nextExitCode = toNumberValue(logsPayload.exit_code)
          if (nextExitCode !== null) setExitCode(nextExitCode)

          const logsError = toStringValue(logsPayload.error)
          if (logsError) setError(logsError)

          if (logsPayload.success === false && !nextStatus) {
            consecutiveFailures += 1
          }

          if (nextStatus && nextStatus !== 'running') {
            const statusPayload = await executeShellAction({
              action: 'status',
              command_id: current.commandId,
              wait: true,
              wait_ms: 2000,
            })
            if (cancelled) return

            const finalStatus = normalizeStatus(statusPayload.status)
            if (finalStatus) setStatus(finalStatus)
            const finalExitCode = toNumberValue(statusPayload.exit_code)
            if (finalExitCode !== null) setExitCode(finalExitCode)

            const finalStdout = resolveStdoutValue(statusPayload)
            const finalStderr = resolveStderrValue(statusPayload)
            const finalShellUi = normalizeShellUi(statusPayload.shell_ui)
            if (finalShellUi) setShellUi(finalShellUi)
            const finalShellImageOutput = resolveShellImageOutput(statusPayload)
            if (finalShellImageOutput) setShellImageOutput(finalShellImageOutput)

            const finalDependencyRecovery = normalizeDependencyRecovery(statusPayload.dependency_recovery)
            if (finalDependencyRecovery) setDependencyRecovery(finalDependencyRecovery)
            const finalInterpreterExecutable = toStringValue(statusPayload.interpreter_executable).trim()
            if (finalInterpreterExecutable) setInterpreterExecutable(finalInterpreterExecutable)
            if (finalStdout) setStdout(finalStdout)
            if (finalStderr) setStderr(finalStderr)
            const finalError = toStringValue(statusPayload.error)
            if (finalError) setError(finalError)
            break
          }

          if (consecutiveFailures >= MAX_POLL_FAILURES) {
            setStatus('error')
            if (!logsError) {
              setError('Command polling failed repeatedly')
            }
            break
          }

          const elapsed = Date.now() - cycleStartedAt
          if (safeMinCycleMs > elapsed) {
            await sleep(safeMinCycleMs - elapsed)
          }
        } catch (pollError) {
          if (cancelled) return
          const message = (pollError as Error).message || 'Polling failed'
          setError(message)
          consecutiveFailures += 1

          try {
            const fallbackStatusPayload = await executeShellAction({
              action: 'status',
              command_id: current.commandId,
              wait: false,
              wait_ms: 0,
            })
            if (cancelled) return

            const fallbackStatus = normalizeStatus(fallbackStatusPayload.status)
            if (fallbackStatus) setStatus(fallbackStatus)

            const fallbackExitCode = toNumberValue(fallbackStatusPayload.exit_code)
            if (fallbackExitCode !== null) setExitCode(fallbackExitCode)

            const fallbackStdout = resolveStdoutValue(fallbackStatusPayload)
            const fallbackStderr = resolveStderrValue(fallbackStatusPayload)
            const fallbackShellUi = normalizeShellUi(fallbackStatusPayload.shell_ui)
            if (fallbackShellUi) setShellUi(fallbackShellUi)
            const fallbackShellImageOutput = resolveShellImageOutput(fallbackStatusPayload)
            if (fallbackShellImageOutput) setShellImageOutput(fallbackShellImageOutput)

            const fallbackDependencyRecovery = normalizeDependencyRecovery(fallbackStatusPayload.dependency_recovery)
            if (fallbackDependencyRecovery) setDependencyRecovery(fallbackDependencyRecovery)
            const fallbackInterpreterExecutable = toStringValue(fallbackStatusPayload.interpreter_executable).trim()
            if (fallbackInterpreterExecutable) setInterpreterExecutable(fallbackInterpreterExecutable)
            if (fallbackStdout) setStdout(fallbackStdout)
            if (fallbackStderr) setStderr(fallbackStderr)

            const fallbackError = toStringValue(fallbackStatusPayload.error)
            if (fallbackError) setError(fallbackError)

            if (fallbackStatus && fallbackStatus !== 'running') {
              break
            }

            if (fallbackStatusPayload.success === true) {
              consecutiveFailures = 0
            }
          } catch {
            // Ignore fallback probe errors and apply fail-fast below.
          }

          if (consecutiveFailures >= MAX_POLL_FAILURES) {
            setStatus('error')
            setError((prev) => prev || 'Command polling failed repeatedly')
            break
          }

          await sleep(1200)
        }
      }
    }

    run()
      .catch((err) => {
        if (cancelled) return
        setError((err as Error).message || 'Polling failed')
      })
      .finally(() => {
        if (!cancelled) setPolling(false)
      })

    return () => {
      cancelled = true
      setPolling(false)
    }
  }, [commandId, isCommandRunner, safeMinCycleMs, status])

  return {
    isCommandRunner,
    commandId,
    status,
    isRunning: status === 'running' || (!status && !!commandId),
    exitCode,
    error,
    logs,
    logsMeta,
    cursorNext,
    truncated,
    shell_ui: shellUi,
    shellImageOutput,
    dependencyRecovery,
    interpreterExecutable,
    stdout,
    stderr,
    polling,
  }
}
