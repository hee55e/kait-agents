/**
 * TerminalRenderer - Terminal viewport slot renderer
 *
 * Backend owns the PTY lifecycle. Renderer is responsible for:
 * - Viewport session bootstrap/restore
 * - SSE stream subscription
 * - User input (write/signal/resize)
 */
import {
  useEffect,
  useRef,
  useCallback,
  useState,
  useMemo,
  memo,
} from 'react'
import { AlertTriangle, Loader2, RotateCcw, Slash, Terminal as TerminalIcon, XCircle } from 'lucide-react'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import { Terminal as XTerm } from '@xterm/xterm'
import '@xterm/xterm/css/xterm.css'
import apiClient, { type SSEEvent } from '../../../api/client'
import useStore from '../../../stores/useStore'
import type { ViewportInstance } from '../../../types/viewport'
import { buildRuntimeWebSocketUrl } from '../../../utils/runtimeOrigin'
import {
  buildCanvasBindingSignature,
  resolveAuthUserProfileId,
  resolveCanvasOwnerProfileId,
  withCanvasViewportBindingConfig,
} from '../canvasBinding'
import { useViewportLocalBinding } from '../ViewportLocalProvider'
import {
  useCommandRunnerPolling,
  type CommandRunnerLogEntry,
} from '../../chat/blocks/tool_call/useCommandRunnerPolling'
import { applyPreferredViewportTerminalDefaults } from '../../common/terminal/viewportDefaults'
import {
  createStartupGeneratedInputGuardState,
  createStartupNoiseOutputGuardState,
  filterStartupGeneratedInput,
  normalizeInitialTerminalOutput,
  sanitizeStartupTerminalOutputChunk,
} from '../../common/terminal/startupNoise'
import { TerminalBindingBar } from './TerminalBindingBar'
import { buildTerminalAttachmentRows, buildTerminalViewportContextEnvelope } from './terminalContextAuthoring'

import {
  createViewportSessionAuthoritySnapshot,
  resolveViewportSessionAuthoritySnapshot,
  type ViewportSessionAuthoritySnapshot,
} from '../viewportSessionAuthority'

// =============================================================================
// Types
// =============================================================================

type TerminalStatus = 'pending' | 'running' | 'stopped' | 'error'

/** Terminal state from backend/state snapshot */
export interface TerminalState {
  output?: string
  cwd?: string
  shell?: string
  cols?: number
  rows?: number
  status?: string
  exit_code?: number | null
  lastEvent?: {
    event?: string
    type?: string
    data?: {
      output?: string
      text?: string
      data?: string
      [key: string]: unknown
    }
  }
  [key: string]: unknown
}

/** Action response normalization */
interface NormalizedActionResult {
  success: boolean
  error?: string
  result?: Record<string, unknown>
}

/** TerminalRenderer props */
export interface TerminalRendererProps {
  /** Keep-Alive viewport instance (UniversalViewport path) */
  instance?: ViewportInstance
  /** Active viewport tab 여부 */
  isActive?: boolean
  /** Legacy ViewportPanel props compatibility */
  sessionId?: string | null
  state?: TerminalState
  status?: string
  executeAction?: (action: string, params?: Record<string, unknown>) => Promise<unknown>
  canvasNodeId?: string
  canvasBindMode?: 'global' | 'pinned'
  canvasTargetAiId?: string
  canvasTargetAiName?: string
}

// =============================================================================
// Constants
// =============================================================================

const MAX_OUTPUT_CHARS = 200_000
const RESIZE_DEBOUNCE_MS = 120
const INPUT_FLUSH_MS = 24
const WS_ACTION_TIMEOUT_MS = 12_000
const STARTUP_NOISE_GUARD_MAX_CHARS = 8192
const MIN_COLS = 40
const MIN_ROWS = 8
const CELL_WIDTH_PX = 8
const CELL_HEIGHT_PX = 18
const INFO_BAR_HEIGHT_PX = 36

// =============================================================================
// Helpers
// =============================================================================

function asString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

function normalizeStatus(raw: string | null | undefined): TerminalStatus {
  switch ((raw || '').toLowerCase()) {
    case 'running':
    case 'active':
      return 'running'
    case 'stopped':
    case 'closed':
    case 'terminated':
    case 'exited':
      return 'stopped'
    case 'error':
      return 'error'
    default:
      return 'pending'
  }
}

function appendOutput(previous: string, chunk: string): string {
  if (!chunk) return previous
  const merged = previous ? `${previous}${chunk}` : chunk
  if (merged.length <= MAX_OUTPUT_CHARS) return merged
  return merged.slice(merged.length - MAX_OUTPUT_CHARS)
}

function extractStreamChunk(value: unknown): string {
  if (typeof value === 'string') return value

  if (Array.isArray(value)) {
    return value
      .map((item) => {
        if (typeof item === 'string') return item
        if (!item || typeof item !== 'object') return ''
        const token = item as Record<string, unknown>
        const tokenType = asString(token.type)
        if (tokenType && tokenType !== 'text') return ''
        return asString(token.text) || asString(token.data) || asString(token.content) || ''
      })
      .join('')
  }

  if (value && typeof value === 'object') {
    const token = value as Record<string, unknown>
    const tokenType = asString(token.type)
    if (tokenType && tokenType !== 'text') return ''
    return asString(token.text) || asString(token.data) || asString(token.content) || asString(token.output) || ''
  }

  return ''
}

function normalizeActionResult(raw: unknown): NormalizedActionResult {
  if (!raw || typeof raw !== 'object') {
    return { success: false, error: 'Invalid action response' }
  }

  const payload = raw as {
    success?: unknown
    error?: unknown
    result?: unknown
    data?: unknown
  }

  const nestedResult = payload.result && typeof payload.result === 'object'
    ? payload.result as Record<string, unknown>
    : undefined

  const nestedData = payload.data && typeof payload.data === 'object'
    ? payload.data as Record<string, unknown>
    : undefined

  if (typeof payload.success === 'boolean') {
    return {
      success: payload.success,
      error: typeof payload.error === 'string' ? payload.error : undefined,
      result: nestedResult || nestedData,
    }
  }

  if (nestedResult && typeof nestedResult.success === 'boolean') {
    return {
      success: Boolean(nestedResult.success),
      error: typeof nestedResult.error === 'string' ? nestedResult.error : undefined,
      result: nestedResult,
    }
  }

  return {
    success: false,
    error: typeof payload.error === 'string' ? payload.error : 'Action failed',
    result: nestedResult || nestedData,
  }
}

function pickTerminalConfig(state: TerminalState): Record<string, unknown> {
  const config = applyPreferredViewportTerminalDefaults({
    // xterm 기반 렌더러는 raw ANSI 스트림을 가장 잘 처리합니다.
    ansi_mode: typeof state.ansi_mode === 'string' ? state.ansi_mode : 'raw',
  })

  if (typeof state.cwd === 'string' && state.cwd.trim()) {
    config.cwd = state.cwd
  }
  if (typeof state.shell === 'string' && state.shell.trim()) {
    config.shell = state.shell
  }
  const shellMode = typeof state.shell_mode === 'string'
    ? state.shell_mode
    : typeof state.shellMode === 'string'
      ? state.shellMode
      : ''
  if (shellMode.trim()) {
    config.shell_mode = shellMode
  }
  if (typeof state.cols === 'number') {
    config.cols = state.cols
  }
  if (typeof state.rows === 'number') {
    config.rows = state.rows
  }
  if (typeof state.terminal_id === 'string' && state.terminal_id.trim()) {
    config.terminal_id = state.terminal_id.trim()
    config.attach_existing_terminal = state.attach_existing_terminal !== false
    config.close_runtime_on_stop = state.close_runtime_on_stop === true
  }
  if (state.env && typeof state.env === 'object') {
    config.env = state.env
  }
  if (state.env_vars && typeof state.env_vars === 'object') {
    config.env_vars = state.env_vars
  }

  return config
}

function buildViewportTerminalWebSocketUrl(sessionId: string, ownerProfileId?: string | null): string {
  const owner = typeof ownerProfileId === 'string' ? ownerProfileId.trim() : ''
  const query = owner ? `?owner_id=${encodeURIComponent(owner)}` : ''
  return buildRuntimeWebSocketUrl(`/api/v1/viewport/sessions/${encodeURIComponent(sessionId)}/ws${query}`)
}

interface CoalescedCommandLogEntry {
  key: string
  stream: 'stdout' | 'stderr'
  chunk: string
}

function coalesceCommandLogs(entries: CommandRunnerLogEntry[]): CoalescedCommandLogEntry[] {
  if (entries.length === 0) return []
  const merged: Array<CoalescedCommandLogEntry & { lastSeq: number }> = []

  for (const entry of entries) {
    const stream: 'stdout' | 'stderr' = entry.stream === 'stderr' ? 'stderr' : 'stdout'
    const previous = merged[merged.length - 1]
    if (previous && previous.stream === stream && entry.seq === previous.lastSeq + 1) {
      previous.chunk += entry.chunk
      previous.lastSeq = entry.seq
      continue
    }

    merged.push({
      key: `${entry.seq}-${stream}`,
      stream,
      chunk: entry.chunk,
      lastSeq: entry.seq,
    })
  }

  return merged.map(({ key, stream, chunk }) => ({ key, stream, chunk }))
}

// =============================================================================
// TerminalRenderer Component
// =============================================================================

function TerminalRenderer({
  instance,
  isActive = true,
  sessionId: deprecatedSessionId,
  state: deprecatedState,
  status: deprecatedStatus,
  executeAction: deprecatedExecuteAction,
  canvasNodeId,
  canvasBindMode,
  canvasTargetAiId,
}: TerminalRendererProps) {
  const rootRef = useRef<HTMLDivElement>(null)
  const terminalHostRef = useRef<HTMLDivElement>(null)
  const streamAbortRef = useRef<AbortController | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const wsAuthenticatedRef = useRef(false)
  const wsActionSeqRef = useRef(0)
  const wsActionPendingRef = useRef(new Map<string, {
    resolve: (result: NormalizedActionResult) => void
    reject: (error: Error) => void
    timer: ReturnType<typeof setTimeout>
  }>())
  const resizeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const inputFlushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const bootstrappedRef = useRef(false)
  const activeSessionRef = useRef<string | null>(instance?.sessionId || deprecatedSessionId || null)

  const sessionAuthorityByIdRef = useRef<Map<string, ViewportSessionAuthoritySnapshot>>(new Map())
  const lastResizeRef = useRef<{ cols: number; rows: number }>({ cols: 0, rows: 0 })
  const pendingInputRef = useRef('')
  const inputSendInFlightRef = useRef(false)
  const startupNoiseGuardRef = useRef(createStartupNoiseOutputGuardState())
  const startupGeneratedInputGuardRef = useRef(createStartupGeneratedInputGuardState())
  const bindingSignatureRef = useRef<string | null>(null)

  const xtermRef = useRef<XTerm | null>(null)
  const fitAddonRef = useRef<FitAddon | null>(null)
  const terminalStatusRef = useRef<TerminalStatus>('pending')

  const updateViewportSession = useStore((state) => state.updateViewportSession)
  const updateViewportState = useStore((state) => state.updateViewportState)
  const authUser = useStore((state) => (state as any).auth?.user)

  const initialState = ((instance?.state || deprecatedState || {}) as TerminalState)
  const initialOutput = asString(initialState.output) || ''
  const initialOutputNormalization = useMemo(
    () => normalizeInitialTerminalOutput(initialOutput),
    [initialOutput]
  )
  const commandRunnerMode = asString(initialState.mode)?.trim().toLowerCase() === 'command_runner'
  const commandRunnerCommandId = asString(initialState.command_id) || asString(initialState.commandId)
  const isCommandRunnerViewport = Boolean(commandRunnerMode && commandRunnerCommandId)
  const localBinding = useViewportLocalBinding()
  const effectiveCanvasBindMode = canvasBindMode ?? localBinding.bindMode
  const effectiveCanvasTargetAiId = canvasTargetAiId || localBinding.aiId
  const effectiveCanvasNodeId = canvasNodeId || localBinding.canvasNodeId
  const fallbackOwnerProfileId = useMemo(() => resolveAuthUserProfileId(authUser), [authUser])
  const ownerProfileId = useMemo(
    () => resolveCanvasOwnerProfileId({
      canvasNodeId: effectiveCanvasNodeId,
      canvasBindMode: effectiveCanvasBindMode,
      canvasTargetAiId: effectiveCanvasTargetAiId,
      fallbackOwnerProfileId,
    }),
    [effectiveCanvasBindMode, effectiveCanvasNodeId, effectiveCanvasTargetAiId, fallbackOwnerProfileId]
  )
  const bindingSignature = useMemo(
    () => buildCanvasBindingSignature({
      canvasNodeId: effectiveCanvasNodeId,
      canvasBindMode: effectiveCanvasBindMode,
      canvasTargetAiId: effectiveCanvasTargetAiId,
      fallbackOwnerProfileId,
    }),
    [effectiveCanvasBindMode, effectiveCanvasNodeId, effectiveCanvasTargetAiId, fallbackOwnerProfileId]
  )
  const outputBufferRef = useRef<string>(initialOutputNormalization.visible)

  const [sessionId, setSessionId] = useState<string | null>(activeSessionRef.current)
  const [terminalStatus, setTerminalStatus] = useState<TerminalStatus>(
    normalizeStatus(asString(initialState.status) || deprecatedStatus)
  )
  const [cwd, setCwd] = useState(asString(initialState.cwd) || '~')
  const [shell, setShell] = useState(asString(initialState.shell) || 'shell')
  const [cols, setCols] = useState(asNumber(initialState.cols) || 120)
  const [rows, setRows] = useState(asNumber(initialState.rows) || 30)
  const [exitCode, setExitCode] = useState<number | null>(asNumber(initialState.exit_code))
  const [streamConnected, setStreamConnected] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [commandInput, setCommandInput] = useState('')
  const [commandActionPending, setCommandActionPending] = useState(false)
  const [, setOutputRevision] = useState(0)
  const [commandActionError, setCommandActionError] = useState<string | null>(null)
  const commandLogRef = useRef<HTMLDivElement | null>(null)

  const isManagedInstance = Boolean(instance?.id)
  const commandRunner = useCommandRunnerPolling({
    toolName: asString(initialState.tool_name) || 'run_command',
    result: {
      command_id: commandRunnerCommandId || undefined,
      status: asString(initialState.status) || undefined,
      exit_code: asNumber(initialState.exit_code) ?? undefined,
      error: asString(initialState.error) || undefined,
      stdout: asString(initialState.stdout) || '',
      stderr: asString(initialState.stderr) || '',
    },
    enabled: isCommandRunnerViewport && isActive,
    minCycleMs: 250,
  })
  const commandLogs = useMemo(() => coalesceCommandLogs(commandRunner.logs), [commandRunner.logs])

  useEffect(() => {
    activeSessionRef.current = sessionId
  }, [sessionId])

  useEffect(() => {
    outputBufferRef.current = initialOutputNormalization.visible
    startupNoiseGuardRef.current = createStartupNoiseOutputGuardState(initialOutputNormalization.pending)
  }, [initialOutputNormalization])

  useEffect(() => {
    startupNoiseGuardRef.current = createStartupNoiseOutputGuardState()
    startupGeneratedInputGuardRef.current = createStartupGeneratedInputGuardState()
  }, [sessionId, isCommandRunnerViewport])

  useEffect(() => {
    if (inputFlushTimerRef.current) {
      clearTimeout(inputFlushTimerRef.current)
      inputFlushTimerRef.current = null
    }
    pendingInputRef.current = ''
    inputSendInFlightRef.current = false
  }, [isCommandRunnerViewport, sessionId])

  useEffect(() => {
    terminalStatusRef.current = terminalStatus
  }, [terminalStatus])

  useEffect(() => {
    if (!isCommandRunnerViewport) return
    const container = commandLogRef.current
    if (!container) return
    container.scrollTop = container.scrollHeight
  }, [commandLogs.length, commandRunner.isRunning, isCommandRunnerViewport])

  useEffect(() => {
    if (!instance?.id && deprecatedSessionId && deprecatedSessionId !== sessionId) {
      setSessionId(deprecatedSessionId)
    }
  }, [instance?.id, deprecatedSessionId, sessionId])

  const rememberSessionAuthority = useCallback((
    targetSessionId: string | null | undefined,
    snapshot: ViewportSessionAuthoritySnapshot,
  ) => {
    const normalizedSessionId = typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
    if (!normalizedSessionId) return
    sessionAuthorityByIdRef.current.set(normalizedSessionId, snapshot)
  }, [])

  const getSessionAuthority = useCallback((
    targetSessionId: string | null | undefined,
    fallback?: ViewportSessionAuthoritySnapshot,
  ): ViewportSessionAuthoritySnapshot => {
    const normalizedSessionId = typeof targetSessionId === 'string' ? targetSessionId.trim() : ''
    return (normalizedSessionId && sessionAuthorityByIdRef.current.get(normalizedSessionId))
      || fallback
      || createViewportSessionAuthoritySnapshot()
  }, [])

  const syncSessionToStore = useCallback((
    nextSessionId: string | null,
    authoritySnapshot?: ViewportSessionAuthoritySnapshot,
  ) => {
    if (nextSessionId && authoritySnapshot) {
      rememberSessionAuthority(nextSessionId, authoritySnapshot)
    }
    setSessionId(nextSessionId)
    if (instance?.id) {
      updateViewportSession(instance.id, nextSessionId)
    }
  }, [instance?.id, rememberSessionAuthority, updateViewportSession])

  const syncStateToStore = useCallback((patch: Record<string, unknown>) => {
    if (!instance?.id) return
    updateViewportState(instance.id, patch)
  }, [instance?.id, updateViewportState])

  const clearWsPendingActions = useCallback((reason: string) => {
    const pending = wsActionPendingRef.current
    if (pending.size === 0) return
    for (const [key, entry] of pending) {
      clearTimeout(entry.timer)
      entry.reject(new Error(reason))
      pending.delete(key)
    }
  }, [])

  const writeToTerminal = useCallback((chunk: string) => {
    if (!chunk) return

    const nextChunk = sanitizeStartupTerminalOutputChunk(
      chunk,
      startupNoiseGuardRef.current,
      STARTUP_NOISE_GUARD_MAX_CHARS
    )
    if (!nextChunk) return

    outputBufferRef.current = appendOutput(outputBufferRef.current, nextChunk)
    setOutputRevision((prev) => prev + 1)

    const term = xtermRef.current
    if (term) {
      term.write(nextChunk)
    }
  }, [])

  const clearTerminal = useCallback(() => {
    outputBufferRef.current = ''
    setOutputRevision((prev) => prev + 1)
    xtermRef.current?.clear()
  }, [])

  const applyStatePatch = useCallback((patch: Record<string, unknown>) => {
    const nextShell = asString(patch.shell)
    const nextCwd = asString(patch.cwd)
    const nextStatusRaw = asString(patch.status)
    const nextExitCode = asNumber(patch.exit_code)
    const nextCols = asNumber(patch.cols)
    const nextRows = asNumber(patch.rows)

    if (nextShell) setShell(nextShell)
    if (nextCwd) setCwd(nextCwd)
    if (nextCols !== null) setCols(nextCols)
    if (nextRows !== null) setRows(nextRows)
    if (nextStatusRaw) setTerminalStatus(normalizeStatus(nextStatusRaw))
    if (nextExitCode !== null || patch.exit_code === null) setExitCode(nextExitCode)

    const snapshotOutput = extractStreamChunk(patch.output)
    if (snapshotOutput) {
      writeToTerminal(snapshotOutput)
    }

    syncStateToStore({
      ...(nextShell ? { shell: nextShell } : {}),
      ...(nextCwd ? { cwd: nextCwd } : {}),
      ...(nextCols !== null ? { cols: nextCols } : {}),
      ...(nextRows !== null ? { rows: nextRows } : {}),
      ...(nextStatusRaw ? { status: normalizeStatus(nextStatusRaw) } : {}),
      ...(patch.exit_code !== undefined ? { exit_code: nextExitCode } : {}),
    })
  }, [syncStateToStore, writeToTerminal])

  const runAction = useCallback(async (
    action: string,
    params: Record<string, unknown> = {}
  ): Promise<NormalizedActionResult> => {
    try {
      if (!isManagedInstance && deprecatedExecuteAction) {
        const raw = await deprecatedExecuteAction(action, params)
        return normalizeActionResult(raw)
      }

      const ws = wsRef.current
      if (
        !isCommandRunnerViewport &&
        ws &&
        ws.readyState === WebSocket.OPEN &&
        wsAuthenticatedRef.current
      ) {
        const requestId = `term_${Date.now()}_${++wsActionSeqRef.current}`

        return await new Promise<NormalizedActionResult>((resolve) => {
          const timer = setTimeout(() => {
            wsActionPendingRef.current.delete(requestId)
            resolve({ success: false, error: 'Action timed out' })
          }, WS_ACTION_TIMEOUT_MS)

          wsActionPendingRef.current.set(requestId, {
            resolve,
            reject: (_error: Error) => {
              resolve({ success: false, error: 'WebSocket action cancelled' })
            },
            timer,
          })

          try {
            ws.send(JSON.stringify({
              type: 'action',
              request_id: requestId,
              action,
              params,
            }))
          } catch (err) {
            clearTimeout(timer)
            wsActionPendingRef.current.delete(requestId)
            resolve({
              success: false,
              error: (err as Error).message || 'WebSocket action send failed',
            })
          }
        })
      }

      const activeSessionId = activeSessionRef.current
      if (!activeSessionId) {
        return { success: false, error: 'No active terminal session' }
      }

      const raw = await apiClient.viewportAction(activeSessionId, action, params, ownerProfileId)
      return normalizeActionResult(raw)
    } catch (err) {
      return {
        success: false,
        error: (err as Error).message || 'Action failed',
      }
    }
  }, [isCommandRunnerViewport, isManagedInstance, deprecatedExecuteAction, ownerProfileId])

  const flushPendingInput = useCallback(() => {
    if (inputSendInFlightRef.current) return
    const payload = pendingInputRef.current
    if (!payload) return

    pendingInputRef.current = ''
    inputSendInFlightRef.current = true

    void runAction('write', {
      text: payload,
      add_newline: false,
    })
      .then((result) => {
        if (!result.success) {
          setError(result.error || 'Failed to send terminal input')
        }
      })
      .finally(() => {
        inputSendInFlightRef.current = false
        if (pendingInputRef.current) {
          flushPendingInput()
        }
      })
  }, [runAction])

  const enqueueTerminalInput = useCallback((data: string) => {
    if (!data) return

    const filtered = filterStartupGeneratedInput(data, startupGeneratedInputGuardRef.current)
    if (!filtered.forward) return

    pendingInputRef.current += filtered.forward

    const flushImmediately = filtered.forward.includes('\r') || filtered.forward.includes('\n') || filtered.forward.includes('\x03') || filtered.forward.includes('\x04')
    if (flushImmediately) {
      if (inputFlushTimerRef.current) {
        clearTimeout(inputFlushTimerRef.current)
        inputFlushTimerRef.current = null
      }
      flushPendingInput()
      return
    }

    if (inputFlushTimerRef.current) {
      return
    }

    inputFlushTimerRef.current = setTimeout(() => {
      inputFlushTimerRef.current = null
      flushPendingInput()
    }, INPUT_FLUSH_MS)
  }, [flushPendingInput])

  const restoreSession = useCallback(async (targetSessionId: string): Promise<TerminalStatus | null> => {
    const requestedAuthority = createViewportSessionAuthoritySnapshot(
      ownerProfileId,
      effectiveCanvasTargetAiId,
    )
    try {
      const info = await apiClient.getSessionInfo(
        targetSessionId,
        requestedAuthority.ownerProfileId,
        requestedAuthority.boundAiId,
      )
      const resolvedSessionId = info.session_id || targetSessionId
      const restoredStatus = normalizeStatus(info.status)
      syncSessionToStore(
        resolvedSessionId,
        resolveViewportSessionAuthoritySnapshot(info, requestedAuthority),
      )
      setTerminalStatus(restoredStatus)

      const snapshot = (info.state || info.config || {}) as Record<string, unknown>
      applyStatePatch(snapshot)
      setError(null)
      return restoredStatus
    } catch (err) {
      console.warn('[TerminalRenderer] Failed to restore session:', targetSessionId, err)
      return null
    }
  }, [applyStatePatch, effectiveCanvasTargetAiId, ownerProfileId, syncSessionToStore])

  const createSession = useCallback(async (): Promise<boolean> => {
    try {
      setTerminalStatus('pending')
      const sessionState = (instance?.state || deprecatedState || {}) as TerminalState
      const requestedAuthority = createViewportSessionAuthoritySnapshot(
        ownerProfileId,
        effectiveCanvasTargetAiId,
      )
      const created = await apiClient.createViewport(
        'terminal',
        withCanvasViewportBindingConfig(
          pickTerminalConfig(sessionState),
                        {
                            canvasNodeId: effectiveCanvasNodeId,
                            canvasBindMode: effectiveCanvasBindMode,
                            canvasTargetAiId: effectiveCanvasTargetAiId,
                            fallbackOwnerProfileId,
                        }
                    )
      )
      const createdSessionId = created.session_id
      if (!createdSessionId) {
        throw new Error('Missing session_id from createViewport response')
      }

      syncSessionToStore(
        createdSessionId,
        resolveViewportSessionAuthoritySnapshot(created, requestedAuthority),
      )
      setTerminalStatus(normalizeStatus(created.status))
      applyStatePatch((created.config || {}) as Record<string, unknown>)
      setError(null)
      return true
    } catch (err) {
      const errorMessage = (err as Error).message || 'Failed to create terminal session'
      setError(errorMessage)
      setTerminalStatus('error')
      return false
    }
  }, [
    applyStatePatch,
    instance?.state,
    deprecatedState,
    syncSessionToStore,
    canvasNodeId,
    effectiveCanvasBindMode,
    effectiveCanvasNodeId,
    effectiveCanvasTargetAiId,
    fallbackOwnerProfileId,
    ownerProfileId,
  ])

  const bootstrapSession = useCallback(async (): Promise<void> => {
    if (bootstrappedRef.current) return
    bootstrappedRef.current = true

    const preferredSessionId = instance?.sessionId || deprecatedSessionId
    if (preferredSessionId) {
      const restoredStatus = await restoreSession(preferredSessionId)
      if (restoredStatus === 'running' || restoredStatus === 'pending') return
      if (restoredStatus && isManagedInstance) {
        // stale stopped/error session은 새 PTY를 즉시 재생성
        await createSession()
        return
      }
    }

    if (isManagedInstance) {
      await createSession()
    }
  }, [createSession, instance?.sessionId, isManagedInstance, deprecatedSessionId, restoreSession])

  useEffect(() => {
    if (isCommandRunnerViewport) return
    void bootstrapSession()
  }, [bootstrapSession, isCommandRunnerViewport])

  useEffect(() => {
    if (!isManagedInstance || isCommandRunnerViewport) return
    if (bindingSignatureRef.current === null) {
      bindingSignatureRef.current = bindingSignature
      return
    }
    if (bindingSignatureRef.current === bindingSignature) return
    bindingSignatureRef.current = bindingSignature

    const existingSessionId = activeSessionRef.current || instance?.sessionId || null
    const existingAuthority = getSessionAuthority(existingSessionId)
    if (existingSessionId) {
      void apiClient.closeViewport(
        existingSessionId,
        existingAuthority.ownerProfileId,
        existingAuthority.boundAiId,
      ).then(() => {
        sessionAuthorityByIdRef.current.delete(existingSessionId)
      }).catch(() => {
        // ignore close race
      })
    }
    syncSessionToStore(null)
    bootstrappedRef.current = false
    setTerminalStatus('pending')
    void bootstrapSession()
  }, [
    bindingSignature,
    bootstrapSession,
    instance?.sessionId,
    isCommandRunnerViewport,
    isManagedInstance,
    getSessionAuthority,
    syncSessionToStore,
  ])

  const handleStreamEvent = useCallback((event: SSEEvent) => {
    const eventType = event.event
    const eventData = (event.data && typeof event.data === 'object')
      ? event.data as Record<string, unknown>
      : {}

    if (eventType === 'authenticated') {
      wsAuthenticatedRef.current = true
      setStreamConnected(true)
      return
    }

    if (eventType === 'action_result') {
      const requestId = asString(eventData.request_id)
      if (!requestId) return
      const pending = wsActionPendingRef.current.get(requestId)
      if (!pending) return
      clearTimeout(pending.timer)
      wsActionPendingRef.current.delete(requestId)
      pending.resolve(
        normalizeActionResult(eventData.result ?? {
          success: Boolean(eventData.success),
          error: asString(eventData.error) || undefined,
        })
      )
      return
    }

    if (eventType === 'connected' || eventType === 'pong') {
      return
    }

    if (eventType === 'terminal_output' || eventType === 'terminal_reconnect') {
      const chunk = extractStreamChunk(eventData.data) || extractStreamChunk(eventData.output)
      if (chunk) {
        writeToTerminal(chunk)
      }
      if (terminalStatusRef.current !== 'running') {
        setTerminalStatus('running')
        syncStateToStore({ status: 'running' })
      }
      return
    }

    if (eventType === 'terminal_exit') {
      const nextExitCode = asNumber(eventData.exit_code)
      setExitCode(nextExitCode)
      setTerminalStatus('stopped')
      syncStateToStore({
        status: 'stopped',
        exit_code: nextExitCode,
      })
      return
    }

    if (eventType === 'terminal_keepalive') {
      return
    }

    if (eventType === 'viewport_state_update' || eventType === 'state_update') {
      const nestedState = eventType === 'viewport_state_update'
        ? (eventData.state as Record<string, unknown> | undefined)
        : eventData
      if (nestedState && typeof nestedState === 'object') {
        applyStatePatch(nestedState)
      }
      return
    }

    if (eventType === 'status_change') {
      const nextStatus = normalizeStatus(asString(eventData.status))
      setTerminalStatus(nextStatus)
      syncStateToStore({ status: nextStatus })
      return
    }

    if (eventType === 'error' || eventType === 'viewport_error' || eventType === 'terminal_error') {
      const message = asString(eventData.message) || 'Terminal stream error'
      setError(message)
      setTerminalStatus('error')
      syncStateToStore({ status: 'error' })
    }
  }, [applyStatePatch, syncStateToStore, writeToTerminal])

  useEffect(() => {
    if (isCommandRunnerViewport) return
    if (!sessionId) return
    let disposed = false
    let fallbackAborter: AbortController | null = null
    let ws: WebSocket | null = null
    let fallbackStarted = false

    const closeWs = (): void => {
      if (!ws) return
      try {
        ws.close()
      } catch {
        // no-op
      }
      ws = null
    }

    const startSseFallback = (): void => {
      if (disposed || fallbackStarted) return
      fallbackStarted = true

      streamAbortRef.current?.abort()
      const aborter = new AbortController()
      fallbackAborter = aborter
      streamAbortRef.current = aborter
      setStreamConnected(true)

      void apiClient
        .subscribeViewportStream(sessionId, handleStreamEvent, aborter.signal, ownerProfileId)
        .catch((err) => {
          if ((err as Error).name === 'AbortError') return
          console.error('[TerminalRenderer] SSE fallback subscribe failed:', err)
          setError((err as Error).message || 'Terminal stream disconnected')
        })
        .finally(() => {
          if (streamAbortRef.current === aborter) {
            streamAbortRef.current = null
          }
          if (!disposed) {
            setStreamConnected(false)
          }
        })
    }

    const connectWebSocket = (): void => {
      const token = localStorage.getItem('kait_token')
      if (!token) {
        startSseFallback()
        return
      }

      wsAuthenticatedRef.current = false
      const wsUrl = buildViewportTerminalWebSocketUrl(sessionId, ownerProfileId)

      try {
        ws = new WebSocket(wsUrl)
      } catch (err) {
        console.warn('[TerminalRenderer] WS connect failed, fallback to SSE:', err)
        startSseFallback()
        return
      }

      wsRef.current = ws

      ws.onopen = () => {
        if (disposed) return
        setStreamConnected(true)
        try {
          ws?.send(JSON.stringify({ type: 'auth', token }))
        } catch (err) {
          console.warn('[TerminalRenderer] WS auth send failed, fallback to SSE:', err)
          closeWs()
          startSseFallback()
        }
      }

      ws.onmessage = (messageEvent: MessageEvent) => {
        if (disposed) return
        try {
          const raw = typeof messageEvent.data === 'string'
            ? JSON.parse(messageEvent.data) as unknown
            : messageEvent.data as unknown
          if (!raw || typeof raw !== 'object') return
          const payload = raw as Record<string, unknown>
          const eventName = asString(payload.event) || asString(payload.type) || 'message'
          const eventData = payload.data !== undefined ? payload.data : payload
          handleStreamEvent({ event: eventName, data: eventData })
        } catch (err) {
          console.warn('[TerminalRenderer] WS message parse failed:', err)
        }
      }

      ws.onerror = () => {
        if (disposed) return
        if (!wsAuthenticatedRef.current) {
          closeWs()
          startSseFallback()
        }
      }

      ws.onclose = () => {
        if (wsRef.current === ws) {
          wsRef.current = null
        }
        wsAuthenticatedRef.current = false
        clearWsPendingActions('WebSocket disconnected')
        if (disposed) return
        setStreamConnected(false)
        const status = terminalStatusRef.current
        const shouldFallback = status !== 'stopped' && status !== 'error'
        if (!fallbackStarted && shouldFallback) {
          startSseFallback()
        }
      }
    }

    connectWebSocket()

    return () => {
      disposed = true
      wsAuthenticatedRef.current = false
      clearWsPendingActions('WebSocket disconnected')
      closeWs()
      if (wsRef.current === ws) {
        wsRef.current = null
      }
      if (fallbackAborter) {
        fallbackAborter.abort()
      }
      if (streamAbortRef.current === fallbackAborter) {
        streamAbortRef.current = null
      }
    }
  }, [clearWsPendingActions, handleStreamEvent, isCommandRunnerViewport, ownerProfileId, sessionId])

  const queueResize = useCallback((width: number, height: number) => {
    if (!sessionId) return

    let nextCols: number | null = null
    let nextRows: number | null = null

    try {
      if (fitAddonRef.current && xtermRef.current) {
        fitAddonRef.current.fit()
        nextCols = xtermRef.current.cols
        nextRows = xtermRef.current.rows
      }
    } catch {
      nextCols = null
      nextRows = null
    }

    if (!nextCols || !nextRows) {
      const usableHeight = Math.max(height - INFO_BAR_HEIGHT_PX, CELL_HEIGHT_PX * MIN_ROWS)
      nextCols = Math.max(MIN_COLS, Math.floor(width / CELL_WIDTH_PX))
      nextRows = Math.max(MIN_ROWS, Math.floor(usableHeight / CELL_HEIGHT_PX))
    }

    if (nextCols === lastResizeRef.current.cols && nextRows === lastResizeRef.current.rows) {
      return
    }

    lastResizeRef.current = { cols: nextCols, rows: nextRows }
    setCols(nextCols)
    setRows(nextRows)
    syncStateToStore({ cols: nextCols, rows: nextRows })

    if (resizeTimerRef.current) {
      clearTimeout(resizeTimerRef.current)
      resizeTimerRef.current = null
    }

    resizeTimerRef.current = setTimeout(() => {
      void runAction('resize', { cols: nextCols, rows: nextRows })
      resizeTimerRef.current = null
    }, RESIZE_DEBOUNCE_MS)
  }, [runAction, sessionId, syncStateToStore])

  useEffect(() => {
    if (isCommandRunnerViewport) return
    if (!sessionId) return
    const rootNode = rootRef.current
    if (!rootNode || typeof ResizeObserver === 'undefined') return

    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const { width, height } = entry.contentRect
        queueResize(width, height)
      }
    })

    observer.observe(rootNode)
    return () => observer.disconnect()
  }, [isCommandRunnerViewport, queueResize, sessionId])

  useEffect(() => {
    if (isCommandRunnerViewport) return
    const host = terminalHostRef.current
    if (!host || xtermRef.current) return

    const term = new XTerm({
      cursorBlink: true,
      cursorStyle: 'bar',
      fontSize: 13,
      fontFamily: '"JetBrains Mono", "Fira Code", "Consolas", monospace',
      allowTransparency: false,
      theme: {
        background: '#0d1117',
        foreground: '#c9d1d9',
        cursor: '#58a6ff',
        cursorAccent: '#0d1117',
        selectionBackground: '#3392ff44',
        black: '#484f58',
        red: '#ff7b72',
        green: '#3fb950',
        yellow: '#d29922',
        blue: '#58a6ff',
        magenta: '#bc8cff',
        cyan: '#39c5cf',
        white: '#b1bac4',
        brightBlack: '#6e7681',
        brightRed: '#ffa198',
        brightGreen: '#56d364',
        brightYellow: '#e3b341',
        brightBlue: '#79c0ff',
        brightMagenta: '#d2a8ff',
        brightCyan: '#56d4dd',
        brightWhite: '#f0f6fc',
      },
      scrollback: 10000,
      convertEol: false,
    })

    const fitAddon = new FitAddon()
    const linksAddon = new WebLinksAddon()
    term.loadAddon(fitAddon)
    term.loadAddon(linksAddon)

    term.open(host)
    requestAnimationFrame(() => {
      try {
        fitAddon.fit()
      } catch {
        // no-op
      }
    })

    if (outputBufferRef.current) {
      term.write(outputBufferRef.current)
    }

    const disposable = term.onData((data) => {
      const status = terminalStatusRef.current
      if (status === 'stopped' || status === 'error') return
      enqueueTerminalInput(data)
    })

    xtermRef.current = term
    fitAddonRef.current = fitAddon

    return () => {
      disposable.dispose()
      fitAddonRef.current = null
      xtermRef.current?.dispose()
      xtermRef.current = null
    }
  }, [enqueueTerminalInput, isCommandRunnerViewport])

  useEffect(() => {
    if (isCommandRunnerViewport) return
    if (!isActive) return
    const rafId = requestAnimationFrame(() => {
      xtermRef.current?.focus()
    })
    return () => cancelAnimationFrame(rafId)
  }, [isActive, isCommandRunnerViewport, sessionId])

  useEffect(() => {
    return () => {
      if (resizeTimerRef.current) {
        clearTimeout(resizeTimerRef.current)
        resizeTimerRef.current = null
      }
      if (inputFlushTimerRef.current) {
        clearTimeout(inputFlushTimerRef.current)
        inputFlushTimerRef.current = null
      }
      pendingInputRef.current = ''
      inputSendInFlightRef.current = false

      if (streamAbortRef.current) {
        streamAbortRef.current.abort()
        streamAbortRef.current = null
      }
      if (wsRef.current) {
        try {
          wsRef.current.close()
        } catch {
          // no-op
        }
        wsRef.current = null
      }
      wsAuthenticatedRef.current = false
      clearWsPendingActions('Terminal unmounted')

      fitAddonRef.current = null
      xtermRef.current?.dispose()
      xtermRef.current = null

      const sid = activeSessionRef.current
      const instanceId = instance?.id || null
      const stillExists = Boolean(
        instanceId &&
        useStore.getState().viewportInstances.some((viewport) => viewport.id === instanceId)
      )
      if (isManagedInstance && sid && !stillExists) {
        const authoritySnapshot = getSessionAuthority(sid)
        void apiClient.closeViewport(
          sid,
          authoritySnapshot.ownerProfileId,
          authoritySnapshot.boundAiId,
        ).then(() => {
          sessionAuthorityByIdRef.current.delete(sid)
        }).catch((err) => {
          console.warn('[TerminalRenderer] Failed to close viewport session:', err)
        })
      }
    }
  }, [clearWsPendingActions, getSessionAuthority, instance?.id, isManagedInstance])

  const handleReconnect = useCallback(async () => {
    setError(null)

    if (sessionId) {
      const restoredStatus = await restoreSession(sessionId)
      if (restoredStatus === 'running' || restoredStatus === 'pending') return
    }

    if (isManagedInstance) {
      await createSession()
    }
  }, [createSession, isManagedInstance, restoreSession, sessionId])

  const handleInterrupt = useCallback(async () => {
    const result = await runAction('signal', { signal: 'SIGINT' })
    if (!result.success) {
      setError(result.error || 'Failed to send interrupt signal')
    }
  }, [runAction])

  const handleClear = useCallback(() => {
    clearTerminal()
  }, [clearTerminal])

  const handleCommandInputSubmit = useCallback(async () => {
    if (!isCommandRunnerViewport || !commandRunnerCommandId) return
    if (!commandInput.trim() && !commandRunner.isRunning) return

    setCommandActionPending(true)
    setCommandActionError(null)
    try {
      const response = await apiClient.executeUtcpTool('shell', {
        action: 'input',
        command_id: commandRunnerCommandId,
        input: commandInput,
        add_newline: true,
      })
      const payload = asRecord(response.output) || asRecord(response)
      const success = response.success !== false && payload?.success !== false
      if (!success) {
        const message = asString(payload?.error) || response.error || 'Failed to send command input'
        setCommandActionError(message)
        return
      }
      setCommandInput('')
    } catch (err) {
      setCommandActionError((err as Error).message || 'Failed to send command input')
    } finally {
      setCommandActionPending(false)
    }
  }, [commandInput, commandRunner.isRunning, commandRunnerCommandId, isCommandRunnerViewport])

  const handleCommandKill = useCallback(async () => {
    if (!isCommandRunnerViewport || !commandRunnerCommandId) return
    setCommandActionPending(true)
    setCommandActionError(null)
    try {
      const response = await apiClient.executeUtcpTool('shell', {
        action: 'kill',
        command_id: commandRunnerCommandId,
      })
      const payload = asRecord(response.output) || asRecord(response)
      const success = response.success !== false && payload?.success !== false
      if (!success) {
        const message = asString(payload?.error) || response.error || 'Failed to terminate command'
        setCommandActionError(message)
      }
    } catch (err) {
      setCommandActionError((err as Error).message || 'Failed to terminate command')
    } finally {
      setCommandActionPending(false)
    }
  }, [commandRunnerCommandId, isCommandRunnerViewport])

  const statusColorClass = terminalStatus === 'running'
    ? 'text-green-400'
    : terminalStatus === 'pending'
      ? 'text-blue-300'
      : terminalStatus === 'error'
        ? 'text-red-400'
        : 'text-yellow-400'

  const terminalBindingSnapshot = useMemo(() => ({
    sessionId,
    cwd,
    shell,
    cols,
    rows,
    status: terminalStatus,
    exitCode,
    output: outputBufferRef.current,
  }), [sessionId, cwd, shell, cols, rows, terminalStatus, exitCode, outputBufferRef.current])

  const handleSendGeneratedInput = useCallback((input: string) => {
    enqueueTerminalInput(input)
  }, [enqueueTerminalInput])

  useEffect(() => {
    if (isCommandRunnerViewport || !instance?.id) return
    const attachmentRows = buildTerminalAttachmentRows({
      snapshot: terminalBindingSnapshot,
      disabledAttachmentIds: [],
    })
    const { viewportContext } = buildTerminalViewportContextEnvelope({
      instanceId: instance.id,
      snapshot: terminalBindingSnapshot,
      mode: 'ask',
      attachmentRows,
    })
    updateViewportState(instance.id, { chat_context_candidate: viewportContext })
  }, [instance?.id, isCommandRunnerViewport, terminalBindingSnapshot, updateViewportState])

  if (isCommandRunnerViewport && commandRunnerCommandId) {
    const commandText = asString(initialState.command) || ''
    const statusLabel = commandRunner.status || (commandRunner.isRunning ? 'running' : 'pending')
    const fallbackOutput = [commandRunner.stdout, commandRunner.stderr].filter(Boolean).join('\n')

    return (
      <div className="h-full flex flex-col bg-ide-bg">
        <div className="flex items-center justify-between border-b border-ide-border bg-ide-sidebar px-3 py-1 text-xs text-ide-muted min-h-[36px]">
          <div className="flex items-center gap-2 min-w-0">
            <TerminalIcon size={13} className="text-green-400" />
            <span className="text-green-400">command runner</span>
            <span className="text-ide-muted">|</span>
            <span className="font-mono truncate max-w-[320px]" title={commandRunnerCommandId}>
              {commandRunnerCommandId}
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className={commandRunner.isRunning ? 'text-yellow-300' : 'text-ide-muted'}>
              {statusLabel}
            </span>
            <button
              type="button"
              onClick={() => void handleCommandKill()}
              disabled={!commandRunner.isRunning || commandActionPending}
              className="inline-flex items-center gap-1 rounded border border-red-500/30 bg-red-500/10 px-2 py-0.5 text-[11px] text-red-200 hover:bg-red-500/20 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <XCircle size={11} />
              kill
            </button>
          </div>
        </div>

        {commandText && (
          <div className="border-b border-ide-border px-3 py-1 text-xs font-mono text-emerald-300 bg-[#0b1220]">
            $ {commandText}
          </div>
        )}

        <div ref={commandLogRef} className="flex-1 min-h-0 overflow-auto p-2 bg-[#0d1117] terminal-output text-xs">
          {commandLogs.length > 0 ? (
            commandLogs.map((entry) => (
              <div
                key={entry.key}
                className={entry.stream === 'stderr' ? 'text-red-300 whitespace-pre-wrap break-words' : 'text-gray-200 whitespace-pre-wrap break-words'}
              >
                {entry.chunk}
              </div>
            ))
          ) : fallbackOutput ? (
            <pre className="whitespace-pre-wrap break-words text-gray-200">{fallbackOutput}</pre>
          ) : (
            <div className="text-ide-muted">No logs</div>
          )}
        </div>

        <div className="border-t border-ide-border bg-ide-sidebar px-2 py-2">
          <div className="flex items-center gap-2">
            <input
              value={commandInput}
              onChange={(event) => setCommandInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  void handleCommandInputSubmit()
                }
              }}
              placeholder="Send input to command stdin"
              disabled={!commandRunner.isRunning}
              className="flex-1 h-8 rounded border border-ide-border bg-ide-bg px-2 text-xs text-ide-text focus:outline-none focus:border-ide-accent"
            />
            <button
              type="button"
              onClick={() => void handleCommandInputSubmit()}
              disabled={commandActionPending || !commandRunner.isRunning}
              className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-2 py-1 text-[11px] text-ide-text hover:bg-ide-active disabled:cursor-not-allowed disabled:opacity-50"
            >
              {commandActionPending ? <Loader2 size={11} className="animate-spin" /> : null}
              send
            </button>
          </div>
          {(commandActionError || commandRunner.error) && (
            <div className="mt-1 text-[11px] text-red-300">
              {commandActionError || commandRunner.error}
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div ref={rootRef} className="h-full flex flex-col bg-ide-bg relative">
      <div className="flex items-center justify-between border-b border-ide-border bg-ide-sidebar px-3 py-1 text-xs text-ide-muted min-h-[36px]">
        <div className="flex items-center gap-2 min-w-0">
          <TerminalIcon size={13} className="text-green-400" />
          <span className="text-green-400">{shell || 'shell'}</span>
          <span className="text-ide-muted">|</span>
          <span className="truncate max-w-[320px]" title={cwd}>{cwd || '~'}</span>
          <span className="text-ide-muted">|</span>
          <span>{cols}x{rows}</span>
          {exitCode !== null && (
            <>
              <span className="text-ide-muted">|</span>
              <span className={exitCode === 0 ? 'text-green-400' : 'text-red-400'}>
                exit {exitCode}
              </span>
            </>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleClear}
            className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-2 py-0.5 text-[11px] text-ide-text hover:bg-ide-active"
            title="Clear terminal buffer"
          >
            <Slash size={11} />
            clear
          </button>
          <button
            type="button"
            onClick={() => void handleInterrupt()}
            disabled={terminalStatus !== 'running'}
            className="inline-flex items-center gap-1 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200 hover:bg-amber-500/20 disabled:cursor-not-allowed disabled:opacity-50"
            title="Send SIGINT (Ctrl+C)"
          >
            <AlertTriangle size={11} />
            interrupt
          </button>
          <span className={statusColorClass}>
            {terminalStatus === 'pending'
              ? 'connecting...'
              : terminalStatus === 'running' && !streamConnected
                ? 'running (reconnect...)'
                : terminalStatus}
          </span>
        </div>
      </div>

      <TerminalBindingBar
        instanceId={instance?.id || null}
        snapshot={terminalBindingSnapshot}
        onSendGeneratedInput={handleSendGeneratedInput}
      />

      <div className="flex-1 min-h-0 p-2">
        <div
          ref={terminalHostRef}
          className="h-full w-full overflow-hidden rounded border border-ide-border bg-[#0d1117]"
          onMouseDown={() => {
            xtermRef.current?.focus()
          }}
        />
      </div>

      {(error || (terminalStatus !== 'running' && terminalStatus !== 'pending')) && (
        <div className="border-t border-ide-border bg-ide-sidebar px-3 py-1 text-xs flex items-center justify-between gap-2">
          <span className={error ? 'text-red-400' : 'text-ide-muted'}>
            {error || `Terminal ${terminalStatus}`}
          </span>
          <button
            className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-2 py-0.5 text-[11px] text-ide-text hover:bg-ide-active"
            onClick={(e) => {
              e.stopPropagation()
              void handleReconnect()
            }}
            type="button"
          >
            {terminalStatus === 'error' ? <XCircle size={11} /> : <RotateCcw size={11} />}
            reconnect
          </button>
        </div>
      )}

      {!sessionId && (
        <div className="absolute inset-0 z-10 flex items-center justify-center text-sm text-ide-muted">
          <span className="inline-flex items-center gap-2">
            <Loader2 size={16} className="animate-spin" />
            initializing terminal...
          </span>
        </div>
      )}
    </div>
  )
}

export default memo(TerminalRenderer)
