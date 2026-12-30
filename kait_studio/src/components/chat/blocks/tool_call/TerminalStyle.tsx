/**
 * ToolCall TerminalStyle - {t(terminalKey('titles.interactiveTerminal'))} with xterm.js
 *
 * Features:
 * - Full xterm.js terminal emulator
 * - Real-time SSE streaming output
 * - Keyboard input support
 * - Terminal close/management
 * - Auto-resize with FitAddon
 *
 * Pattern: Body-level rendering for terminal tools (outputType: "terminal")
 */
import { memo, useState, useEffect, useRef, useCallback, useMemo, type Dispatch, type SetStateAction, type ReactNode } from 'react'
import {
  Check,
  ChevronRight,
  Loader2,
  Terminal,
  XCircle,
  AlertCircle,
  X,
} from 'lucide-react'
import clsx from 'clsx'

// xterm.js imports
import { Terminal as XTerm } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import { WebLinksAddon } from '@xterm/addon-web-links'
import '@xterm/xterm/css/xterm.css'
import {
  useCommandRunnerPolling,
  type CommandRunnerLogEntry,
  type PythonDependencyRecovery,
} from './useCommandRunnerPolling'
import { ShellImageOutputPreview } from '../../../common/terminal/ShellImageOutputPreview'
import { resolveShellImageOutput } from '../../../common/terminal/shellImageOutput'
import { isCommandRunnerToolName } from '../../utils/commandRunnerTools'
import { useTranslation, type TranslationKey } from '../../../../locales'
import { closeTerminal, sendTerminalInput } from './services/terminalApi'
import { resolveResultEnvelopeState, resolveResultFallbackText } from './resultEnvelope'
import {
  shellDiffEvidenceStats,
  type UnifiedDiffStats,
  type ShellDiffEvidence,
} from '../../../../utils/diff'
import {
  ToolCallFamilyCanvas,
  ToolCallFamilySignals,
  buildToolCallFamilyRootClassName,
} from './toolCallVisualGrammar'
import {
  buildToolCallErrorRowClassName,
  useToolCallSegmentChrome,
} from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'
import { areChatBlocksRenderEquivalent } from '../../../../utils/chatBlockIdentity'

const getAuthToken = (): string | null => localStorage.getItem('kait_token')
const COMMAND_RUNNER_RENDER_LOG_ENTRY_LIMIT = 240

type TerminalTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const terminalKey = (suffix: string): TranslationKey => `toolSegments.terminal.${suffix}` as TranslationKey

function enqueueUiUpdate(callback: () => void): void {
  if (typeof queueMicrotask === 'function') {
    queueMicrotask(callback)
    return
  }
  setTimeout(callback, 0)
}

/** Terminal container ref with cleanup */
interface TerminalContainerRef extends HTMLDivElement {
  _cleanup?: () => void
}

interface TerminalViewportSize {
  width: number
  height: number
}

/** Interactive terminal props */
interface InteractiveTerminalProps {
  terminalId?: string
  streamUrl?: string
  isAlive: boolean
  initialOutput?: string
  onClose?: () => Promise<void>
  onSendInput?: (data: string, addNewline: boolean) => Promise<void>
  connected: boolean
  setConnected: Dispatch<SetStateAction<boolean>>
  terminalNotFound: boolean
  setTerminalNotFound: Dispatch<SetStateAction<boolean>>
}

/**
 * Interactive terminal component using xterm.js
 */
function InteractiveTerminal({
  terminalId,
  streamUrl,
  isAlive,
  initialOutput,
  onClose,
  onSendInput,
  connected,
  setConnected,
  terminalNotFound,
  setTerminalNotFound,
}: InteractiveTerminalProps) {
  const terminalRef = useRef<TerminalContainerRef | null>(null)
  const xtermRef = useRef<XTerm | null>(null)
  const fitAddonRef = useRef<FitAddon | null>(null)
  const eventSourceRef = useRef<EventSource | null>(null)

  const parseSseChunk = useCallback((rawPayload: string): string => {
    if (!rawPayload) return ''
    try {
      const payload = JSON.parse(rawPayload) as { output?: unknown; data?: unknown }
      if (typeof payload.output === 'string') return payload.output
      if (typeof payload.data === 'string') return payload.data
      return ''
    } catch {
      return rawPayload
    }
  }, [])

  const writeChunk = useCallback((chunk: string) => {
    if (!chunk || !xtermRef.current) return
    xtermRef.current.write(chunk)
  }, [])

  // Initialize xterm
  useEffect(() => {
    if (!terminalRef.current || xtermRef.current) return

    // Wait for container to have dimensions (timing fix for xterm)
    const container = terminalRef.current
    if (!container.clientWidth || !container.clientHeight) {
      // Container not ready, retry on next frame
      const rafId = requestAnimationFrame(() => {
        if (terminalRef.current && !xtermRef.current) {
          initTerminal()
        }
      })
      return () => cancelAnimationFrame(rafId)
    }

    initTerminal()

    function initTerminal() {
      if (!terminalRef.current || xtermRef.current) return

      const term = new XTerm({
        cursorBlink: true,
        cursorStyle: 'bar',
        fontSize: 13,
        fontFamily: '"JetBrains Mono", "Fira Code", "Consolas", monospace',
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
        scrollback: 5000,
        allowProposedApi: true,
      })

      const fitAddon = new FitAddon()
      const webLinksAddon = new WebLinksAddon()

      term.loadAddon(fitAddon)
      term.loadAddon(webLinksAddon)

      const resolveTerminalSize = (entry?: ResizeObserverEntry): TerminalViewportSize | null => {
        const observedBox = Array.isArray(entry?.borderBoxSize)
          ? entry.borderBoxSize[0]
          : entry?.borderBoxSize
        const width = Math.round(
          (typeof observedBox?.inlineSize === 'number'
            ? observedBox.inlineSize
            : entry?.contentRect?.width)
            ?? terminalRef.current?.clientWidth
            ?? 0
        )
        const height = Math.round(
          (typeof observedBox?.blockSize === 'number'
            ? observedBox.blockSize
            : entry?.contentRect?.height)
            ?? terminalRef.current?.clientHeight
            ?? 0
        )
        if (width <= 0 || height <= 0) return null
        return { width, height }
      }

      const hasActiveResizeSession = (): boolean => {
        const el = terminalRef.current
        if (!el) return false
        return Boolean(el.closest('[data-resizing="true"], [data-layout-resizing="true"]'))
      }

      let fitRafId: number | null = null
      let deferredFitRafId: number | null = null
      let pendingFitAfterResize = false
      let pendingFitSize: TerminalViewportSize | null = null
      let lastFittedSize: TerminalViewportSize | null = null

      const safeFit = (
        nextSize: TerminalViewportSize | null = pendingFitSize ?? resolveTerminalSize(),
      ) => {
        if (!nextSize) return
        if (
          lastFittedSize &&
          lastFittedSize.width === nextSize.width &&
          lastFittedSize.height === nextSize.height
        ) {
          return
        }
        try {
          if (fitAddonRef.current) {
            fitAddonRef.current.fit()
            lastFittedSize = nextSize
          }
        } catch {
          // Ignore resize errors during teardown
        }
      }

      const scheduleDeferredFit = () => {
        if (deferredFitRafId !== null) return
        const tick = () => {
          deferredFitRafId = null
          if (!pendingFitAfterResize) return
          if (hasActiveResizeSession()) {
            deferredFitRafId = requestAnimationFrame(tick)
            return
          }
          pendingFitAfterResize = false
          const nextSize = pendingFitSize ?? resolveTerminalSize()
          pendingFitSize = null
          safeFit(nextSize)
        }
        deferredFitRafId = requestAnimationFrame(tick)
      }

      const requestFit = (nextSize: TerminalViewportSize | null = null) => {
        if (nextSize) {
          pendingFitSize = nextSize
        }
        if (fitRafId !== null) return
        fitRafId = requestAnimationFrame(() => {
          fitRafId = null
          if (hasActiveResizeSession()) {
            pendingFitAfterResize = true
            scheduleDeferredFit()
            return
          }
          const resolvedSize = pendingFitSize ?? resolveTerminalSize()
          pendingFitSize = null
          safeFit(resolvedSize)
        })
      }

      try {
        term.open(terminalRef.current!)
      } catch (err) {
        console.warn('xterm open error:', err)
        return
      }

      xtermRef.current = term
      fitAddonRef.current = fitAddon
      requestFit(resolveTerminalSize())

      // Write initial output if any
      if (initialOutput) {
        writeChunk(initialOutput)
      }

      // Handle keyboard input
      term.onData((data) => {
        // Send to backend
        if (onSendInput && isAlive) {
          onSendInput(data, false) // Don't add newline, xterm handles it
        }
      })

      const terminalElement = terminalRef.current!

      // Resize observer
      const resizeObserver = new ResizeObserver((entries) => {
        const nextSize = resolveTerminalSize(entries[0])
        if (!nextSize) return
        if (
          fitRafId === null &&
          !pendingFitAfterResize &&
          lastFittedSize &&
          lastFittedSize.width === nextSize.width &&
          lastFittedSize.height === nextSize.height
        ) {
          return
        }
        requestFit(nextSize)
      })
      resizeObserver.observe(terminalElement)

      // Store cleanup reference
      terminalElement._cleanup = () => {
        if (fitRafId !== null) {
          cancelAnimationFrame(fitRafId)
          fitRafId = null
        }
        if (deferredFitRafId !== null) {
          cancelAnimationFrame(deferredFitRafId)
          deferredFitRafId = null
        }
        pendingFitAfterResize = false
        pendingFitSize = null
        lastFittedSize = null
        resizeObserver.disconnect()
        term.dispose()
        xtermRef.current = null
        fitAddonRef.current = null
      }
    }

    return () => {
      const terminalElement = terminalRef.current
      if (terminalElement?._cleanup) {
        terminalElement._cleanup()
      }
    }
  }, [initialOutput, onSendInput, isAlive, writeChunk])

  // SSE streaming connection - only connect if terminal is alive
  useEffect(() => {
    // Don't even attempt connection if terminal is not alive (from history)
    if (!streamUrl || !xtermRef.current || terminalNotFound || !isAlive) return

    // Build full SSE URL
    const baseUrl = window.location.origin
    const fullUrl = new URL(streamUrl, baseUrl)
    const token = getAuthToken()
    if (token) {
      fullUrl.searchParams.set('token', token)
    }

    const eventSource = new EventSource(fullUrl.toString())
    eventSourceRef.current = eventSource

    eventSource.onopen = () => {
      setConnected(true)
    }

    eventSource.onmessage = (event) => {
      const chunk = parseSseChunk(event.data)
      if (chunk) {
        writeChunk(chunk)
      }
    }

    eventSource.addEventListener('terminal_output', (event) => {
      const chunk = parseSseChunk((event as MessageEvent).data)
      if (chunk) {
        writeChunk(chunk)
      }
    })

    eventSource.addEventListener('terminal_reconnect', (event) => {
      const chunk = parseSseChunk((event as MessageEvent).data)
      if (chunk) {
        writeChunk(chunk)
      }
    })

    eventSource.addEventListener('terminal_exit', (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as { exit_code?: number }
        writeChunk(`\r\n\x1b[33m[Process exited with code ${data.exit_code}]\x1b[0m\r\n`)
      } catch {
        // Ignore parse errors
      }
    })

    eventSource.onerror = () => {
      setConnected(false)
      // Close immediately on error
      eventSource.close()
      setTerminalNotFound(true)
    }

    return () => {
      if (eventSourceRef.current) {
        eventSourceRef.current.close()
        eventSourceRef.current = null
      }
    }
  }, [streamUrl, isAlive, terminalNotFound, parseSseChunk, writeChunk, setConnected, setTerminalNotFound])

  const focusTerminal = useCallback(() => {
    if (xtermRef.current) {
      xtermRef.current.focus()
    }
  }, [])

  return (
    <div className="mt-1.5 overflow-hidden">
      {/* Terminal container */}
      {terminalNotFound ? (
        <div className="flex h-32 flex-col items-center justify-center rounded-lg bg-[var(--surface-control-inset)] text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--edge-hairline)]">
          <AlertCircle size={24} className="mb-2 text-[var(--status-danger-text)]/70" />
          <span className="text-xs">Terminal session expired or not found</span>
          <span className="mt-1 text-[10px] text-[var(--on-surface-control-muted)]/72">Start a new terminal to continue</span>
        </div>
      ) : !isAlive ? (
        <div className="rounded-lg bg-[var(--surface-control-inset)] p-3 text-[var(--on-surface-control-muted)] ring-1 ring-inset ring-[var(--edge-hairline)]">
          <div className="mb-2 flex items-center gap-1 text-xs">
            <span className="h-1.5 w-1.5 rounded-full bg-[var(--on-surface-control-muted)]" />
            Session ended
          </div>
          {initialOutput && (
            <pre className="max-h-32 overflow-auto rounded bg-[var(--surface-control)] p-2 font-mono text-xs text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)]">
              {initialOutput}
            </pre>
          )}
        </div>
      ) : (
        <div
          ref={terminalRef}
          className="h-64 cursor-text rounded-lg bg-[var(--surface-control-inset)] p-2 ring-1 ring-inset ring-[var(--edge-hairline)]"
          onClick={focusTerminal}
        />
      )}

      {/* Input hint */}
      {isAlive && !terminalNotFound && (
        <div className="mt-1 text-[10px] px-1">
          Click to focus and type commands
        </div>
      )}
    </div>
  )
}

/** Exit code badge props */
interface ExitCodeBadgeProps {
  exitCode?: number | null
  isRunning: boolean
}

/**
 * Exit code badge component
 */
function ExitCodeBadge({ exitCode, isRunning }: ExitCodeBadgeProps) {
  if (isRunning) {
    return (
      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono bg-yellow-500/10 text-yellow-300 border border-yellow-500/20">
        <Loader2 size={10} className="animate-spin" />
        running
      </span>
    )
  }

  if (exitCode === undefined || exitCode === null) {
    return null
  }

  const isSuccess = exitCode === 0

  return (
    <span
      className={clsx(
        'inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono border',
        isSuccess
          ? 'bg-green-500/10 text-green-300 border-green-500/20'
          : 'bg-red-500/10 text-red-300 border-red-500/20'
      )}
    >
      {isSuccess ? <Check size={10} /> : <XCircle size={10} />}
      exit {exitCode}
    </span>
  )
}

/** Terminal result data */
interface TerminalResult {
  terminal_id?: string
  command_id?: string
  status?: string
  output?: string
  stdout?: string
  stderr?: string
  stdout_tail?: string
  stderr_tail?: string
  stdout_truncated?: boolean
  stderr_truncated?: boolean
  action?: string
  shell_result_kind?: string
  execution_contract?: string

  command_pending?: boolean
  tool_error?: string
  action_success?: boolean
  action_outcome?: {
    action?: string
    success?: boolean
    status?: string
    message?: string
  }
  process_outcome?: {
    status?: string
    exit_code?: number
    exit_reason?: string
    terminated?: boolean
  }
  command_success?: boolean
  duration_ms?: number | string
  persisted_output_path?: string
  raw_output_available?: boolean
  exit_code?: number
  exitCode?: number
  is_alive?: boolean
  stream_url?: string
  logs?: Array<{
    seq?: number
    stream?: string
    chunk?: string
    ts?: number
  }>
  cursor_next?: number
  truncated?: boolean
  shell_ui?: {
    diff_evidence?: ShellDiffEvidence
  }

  dependency_recovery?: PythonDependencyRecovery
  interpreter_executable?: string
  final_output?: unknown
  terminal_image?: unknown
  image_media_type?: string
  image_source?: string
  image_width_px?: number | string
  image_height_px?: number | string
  error?: string
  message?: string
  terminals?: Array<{
    terminal_id?: string
    is_alive?: boolean
    status?: string
  }>
}

/** Terminal block data */
export interface TerminalBlock {
  toolName?: string
  status?: 'running' | 'completed' | string
  completed?: boolean
  result?: string | TerminalResult
  arguments?: {
    action?: string
    input?: string
    [key: string]: unknown
  }
  toolArgs?: {
    action?: string
    input?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}

/** Component props */
export interface TerminalStyleProps {
  block: TerminalBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function normalizeRunStatus(value: unknown): 'running' | 'done' | 'error' | 'interrupted' | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (!normalized) return null
  if (normalized === 'running') return 'running'
  if (normalized === 'interrupted' || normalized === 'outcome_unknown' || normalized === 'outcome-unknown') return 'interrupted'
  if (normalized === 'done' || normalized === 'completed' || normalized === 'success') return 'done'
  if (normalized === 'error' || normalized === 'failed' || normalized === 'not_found' || normalized === 'not-found') return 'error'
  return null
}

function toTerminalString(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toTerminalText(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function toTerminalNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function compactTerminalInlineValue(value: string, maxLength = 64): string {
  const compact = value.replace(/\s+/g, ' ').trim()
  if (compact.length <= maxLength) return compact
  if (maxLength <= 1) return compact.slice(0, maxLength)
  return `${compact.slice(0, maxLength - 1).trimEnd()}…`
}

function resolveCommandIdentity(block: TerminalBlock, result: TerminalResult): {
  commandId: string | null
  commandLabel: string | null
} {
  const candidates = [
    block.arguments?.command_id,
    block.arguments?.commandId,
    block.toolArgs?.command_id,
    block.toolArgs?.commandId,
    result.command_id,
  ]
  const commandId = candidates.map(toTerminalString).find((value): value is string => Boolean(value)) || null
  if (!commandId) return { commandId: null, commandLabel: null }
  return {
    commandId,
    commandLabel: `cmd ${compactTerminalInlineValue(commandId, 12)}`,
  }
}

function resolveTerminalStreamText(
  primary: unknown,
  tail: unknown,
  explicitTruncated?: boolean
): string {
  const primaryText = toTerminalText(primary)
  const tailText = toTerminalText(tail)
  if (tailText && explicitTruncated) {
    return tailText
  }
  return primaryText || tailText
}

function resolveTerminalOutput(result: TerminalResult): string {
  return toTerminalText(result.output) || toTerminalText(result.stdout) || toTerminalText(result.stdout_tail)
}

function resolveTerminalStdout(result: TerminalResult): string {
  const stdoutText = resolveTerminalStreamText(result.stdout, result.stdout_tail, result.stdout_truncated)
  return stdoutText || (!result.stderr && !result.stderr_tail ? toTerminalText(result.output) : '')
}

function resolveTerminalStderr(result: TerminalResult): string {
  return resolveTerminalStreamText(result.stderr, result.stderr_tail, result.stderr_truncated)
}

function resolveCommandSuccess(result: TerminalResult): boolean | null {
  return typeof result.command_success === 'boolean' ? result.command_success : null
}

function isTextTruncated(text: string, explicit?: boolean): boolean {
  return Boolean(explicit)
}

function formatDurationMs(value: unknown): string | null {
  const durationMs = toTerminalNumber(value)
  if (durationMs === null || durationMs < 0) return null
  if (durationMs < 1000) return `${Math.round(durationMs)}ms`
  return `${(durationMs / 1000).toFixed(durationMs < 10000 ? 1 : 0)}s`
}

interface CoalescedLogEntry {
  key: string
  stream: 'stdout' | 'stderr'
  chunk: string
}

function coalesceCommandRunnerLogs(entries: CommandRunnerLogEntry[]): CoalescedLogEntry[] {
  if (entries.length === 0) return []
  const merged: Array<CoalescedLogEntry & { lastSeq: number }> = []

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

interface AnsiRenderState {
  fgClass: string | null
  bgClass: string | null
  bold: boolean
  dim: boolean
  italic: boolean
  underline: boolean
  strike: boolean
  reverse: boolean
}

const ANSI_ESCAPE_SEQUENCE = '\u001B\\['
const ANSI_SGR_REGEX = new RegExp(`${ANSI_ESCAPE_SEQUENCE}([0-9;]*)m`, 'g')
const ANSI_CONTROL_REGEX = new RegExp(`${ANSI_ESCAPE_SEQUENCE}[0-9;?]*[A-Za-z]`, 'g')

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function resolveAnsiForegroundClass(code: number): string | null {
  const map: Record<number, string> = {
    30: 'ansi-black',
    31: 'ansi-red',
    32: 'ansi-green',
    33: 'ansi-yellow',
    34: 'ansi-blue',
    35: 'ansi-magenta',
    36: 'ansi-cyan',
    37: 'ansi-white',
    90: 'ansi-bright-black',
    91: 'ansi-bright-red',
    92: 'ansi-bright-green',
    93: 'ansi-bright-yellow',
    94: 'ansi-bright-blue',
    95: 'ansi-bright-magenta',
    96: 'ansi-bright-cyan',
    97: 'ansi-bright-white',
  }
  return map[code] ?? null
}

function resolveAnsiBackgroundClass(code: number): string | null {
  const normalized = code >= 100 && code <= 107 ? code - 60 : code
  const map: Record<number, string> = {
    40: 'ansi-bg-black',
    41: 'ansi-bg-red',
    42: 'ansi-bg-green',
    43: 'ansi-bg-yellow',
    44: 'ansi-bg-blue',
    45: 'ansi-bg-magenta',
    46: 'ansi-bg-cyan',
    47: 'ansi-bg-white',
  }
  return map[normalized] ?? null
}

function stateToAnsiClassList(state: AnsiRenderState): string {
  const classes: string[] = []
  if (state.fgClass) classes.push(state.fgClass)
  if (state.bgClass) classes.push(state.bgClass)
  if (state.bold) classes.push('ansi-bold')
  if (state.dim) classes.push('ansi-dim')
  if (state.italic) classes.push('ansi-italic')
  if (state.underline) classes.push('ansi-underline')
  if (state.strike) classes.push('ansi-strikethrough')
  if (state.reverse) classes.push('ansi-reverse')
  return classes.join(' ')
}

function applyAnsiCode(state: AnsiRenderState, code: number): void {
  if (!Number.isFinite(code)) return
  if (code === 0) {
    state.fgClass = null
    state.bgClass = null
    state.bold = false
    state.dim = false
    state.italic = false
    state.underline = false
    state.strike = false
    state.reverse = false
    return
  }
  if (code === 1) {
    state.bold = true
    return
  }
  if (code === 2) {
    state.dim = true
    return
  }
  if (code === 3) {
    state.italic = true
    return
  }
  if (code === 4) {
    state.underline = true
    return
  }
  if (code === 7) {
    state.reverse = true
    return
  }
  if (code === 9) {
    state.strike = true
    return
  }
  if (code === 22) {
    state.bold = false
    state.dim = false
    return
  }
  if (code === 23) {
    state.italic = false
    return
  }
  if (code === 24) {
    state.underline = false
    return
  }
  if (code === 27) {
    state.reverse = false
    return
  }
  if (code === 29) {
    state.strike = false
    return
  }
  if (code === 39) {
    state.fgClass = null
    return
  }
  if (code === 49) {
    state.bgClass = null
    return
  }

  const fgClass = resolveAnsiForegroundClass(code)
  if (fgClass) {
    state.fgClass = fgClass
    return
  }
  const bgClass = resolveAnsiBackgroundClass(code)
  if (bgClass) {
    state.bgClass = bgClass
  }
}

function renderAnsiToHtml(text: string): string {
  if (!text) return ''

  const normalized = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const state: AnsiRenderState = {
    fgClass: null,
    bgClass: null,
    bold: false,
    dim: false,
    italic: false,
    underline: false,
    strike: false,
    reverse: false,
  }

  let html = ''
  let lastIndex = 0
  let hasOpenSpan = false

  const reopenSpan = () => {
    if (hasOpenSpan) {
      html += '</span>'
      hasOpenSpan = false
    }
    const classList = stateToAnsiClassList(state)
    if (classList) {
      html += `<span class="${classList}">`
      hasOpenSpan = true
    }
  }

  ANSI_SGR_REGEX.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = ANSI_SGR_REGEX.exec(normalized)) !== null) {
    if (match.index > lastIndex) {
      html += escapeHtml(normalized.slice(lastIndex, match.index))
    }
    const rawCodes = match[1] || '0'
    const parsedCodes = rawCodes
      .split(';')
      .map((item) => Number.parseInt(item, 10))
      .filter((item) => Number.isFinite(item))
    const codes = parsedCodes.length > 0 ? parsedCodes : [0]
    for (const code of codes) {
      applyAnsiCode(state, code)
    }
    reopenSpan()
    lastIndex = ANSI_SGR_REGEX.lastIndex
  }

  if (lastIndex < normalized.length) {
    html += escapeHtml(normalized.slice(lastIndex))
  }
  if (hasOpenSpan) {
    html += '</span>'
  }

  // Remove unsupported ANSI controls while keeping already-rendered SGR styles.
  return html.replace(ANSI_CONTROL_REGEX, '')
}

interface AnsiTextBlockProps {
  text: string
  stream?: 'stdout' | 'stderr'
  className?: string
}

function AnsiTextBlock({ text, stream = 'stdout', className }: AnsiTextBlockProps) {
  const html = useMemo(() => renderAnsiToHtml(text), [text])
  return (
    <div
      className={clsx(
        'terminal-output whitespace-pre-wrap break-words leading-5',
        stream === 'stderr' && 'text-[var(--status-danger-text)]',
        className
      )}
      dangerouslySetInnerHTML={{ __html: html }}
    />
  )
}

function TerminalRunningCursor({ command, t }: { command?: string; t: TerminalTranslator }) {
  const promptCommand = (command || '').trim()
  return (
    <div className="mt-2 flex items-center gap-2 terminal-output text-[11px]">
      <span className="semantic-prompt">$</span>
      {promptCommand ? (
        <span className="max-w-[70%] truncate text-[var(--terminal-output-fg)]">{promptCommand}</span>
      ) : (
        <span className="text-[var(--terminal-output-muted)]">{t(terminalKey('states.running'))}</span>
      )}
      <span
        className="inline-block h-4 w-2 rounded-[2px] bg-emerald-300/90 animate-pulse"
        aria-hidden
      />
    </div>
  )
}

function resolveResultAction(block: TerminalBlock, result: TerminalResult, fallback: string): string {
  return (
    toTerminalString(result.action) ||
    toTerminalString(block.arguments?.action) ||
    toTerminalString(block.toolArgs?.action) ||
    fallback
  )
}

function resolveShellResultKind(action: string, result: TerminalResult, options?: { hasCommandId?: boolean; blockIsPending?: boolean }): string {
  const explicit = toTerminalString(result.shell_result_kind)
  if (explicit) return explicit
  const normalizedAction = String(action || '').trim().toLowerCase()
  const status = String(result.status || '').trim().toLowerCase()
  const hasCommandId = Boolean(options?.hasCommandId || result.command_id)
  if ((normalizedAction === 'run' || normalizedAction === 'run_and_wait') && hasCommandId && (status === 'running' || status === 'pending' || result.command_pending === true || options?.blockIsPending)) {
    return 'background_start'
  }
  if (normalizedAction === 'status' || normalizedAction === 'command_status') return 'background_status'
  if (normalizedAction === 'logs' || normalizedAction === 'read') return 'background_logs'
  if (normalizedAction === 'input' || normalizedAction === 'send' || normalizedAction === 'send_command_input') return 'background_input'
  if (normalizedAction === 'kill' || normalizedAction === 'close') return 'background_control'
  if (result.tool_error || (status === 'error' && !result.exit_code && !result.stdout && !result.stderr)) return 'tool_error'
  if (normalizedAction === 'run' || normalizedAction === 'run_and_wait') return 'foreground_result'
  return 'action_result'
}

function resolveTerminalActionTitle(
  action: string,
  t: TerminalTranslator,
  options?: { interactive?: boolean; sessionList?: boolean }
): string {
  const normalized = String(action || '').trim().toLowerCase()
  if (options?.interactive) return t(terminalKey('titles.interactiveTerminal'))
  if (options?.sessionList || normalized === 'list') return t(terminalKey('titles.terminalSessions'))
  if (normalized === 'run' || normalized === 'run_and_wait') return t(terminalKey('titles.shellCommand'))
  if (normalized === 'status' || normalized === 'command_status') return t(terminalKey('titles.commandStatus'))
  if (normalized === 'read' || normalized === 'logs' || normalized === 'read_terminal') return t(terminalKey('titles.terminalOutput'))
  if (normalized === 'input' || normalized === 'send' || normalized === 'send_command_input') return t(terminalKey('titles.terminalInput'))
  if (normalized === 'kill' || normalized === 'close') return t(terminalKey('titles.terminalControl'))
  return t(terminalKey('titles.terminalAction'))
}

function resolveTerminalSummary(
  args: {
    action: string
    isRunning: boolean
    hasError: boolean
    exitCode?: number | null
    commandCount?: number
    isInteractive?: boolean
    hasOutput?: boolean
    terminalCount?: number
    command?: string
    commandLabel?: string | null
  },
  t: TerminalTranslator
): string {
  const normalizedAction = String(args.action || '').trim().toLowerCase()

  if (args.isInteractive) {
    return args.isRunning
      ? t(terminalKey('summaries.interactiveLive'))
      : t(terminalKey('summaries.interactiveAvailable'))
  }

  if (normalizedAction === 'list' && typeof args.terminalCount === 'number') {
    return args.terminalCount > 0
      ? t(terminalKey('summaries.terminalSessionsListed'), { count: args.terminalCount })
      : t(terminalKey('summaries.noTerminalSessions'))
  }

  if (args.isRunning) {
    if (normalizedAction === 'run_and_wait') {
      return args.command
        ? t(terminalKey('summaries.foregroundStillRunningWithCommand'), { command: args.command })
        : t(terminalKey('summaries.foregroundStillRunning'))
    }
    return args.command
      ? t(terminalKey('summaries.commandRunningWithCommand'), { command: args.command })
      : t(terminalKey('summaries.commandRunning'))
  }

  const isKillOrClose = normalizedAction === 'kill' || normalizedAction === 'close'
  if (args.hasError || (!isKillOrClose && typeof args.exitCode === 'number' && args.exitCode !== 0)) {
    if (normalizedAction === 'status') return t(terminalKey('summaries.statusFailure'))
    if (normalizedAction === 'read' || normalizedAction === 'logs') return t(terminalKey('summaries.outputIncludedError'))
    return args.command
      ? t(terminalKey('summaries.commandFailedWithCommand'), { command: args.command })
      : t(terminalKey('summaries.commandFailed'))
  }

  if (normalizedAction === 'run_and_wait') {
    if (args.hasOutput) {
      return args.command
        ? t(terminalKey('summaries.foregroundCompletedWithCommand'), { command: args.command })
        : t(terminalKey('summaries.foregroundCompleted'))
    }
    return args.command
      ? t(terminalKey('summaries.shellNoOutputWithCommand'), { command: args.command })
      : t(terminalKey('summaries.shellNoOutput'))
  }
  if (normalizedAction === 'run') {
    if (args.hasOutput) {
      return args.command
        ? t(terminalKey('summaries.shellCompletedWithCommand'), { command: args.command })
        : t(terminalKey('summaries.shellCompleted'))
    }
    return args.command
      ? t(terminalKey('summaries.shellNoOutputWithCommand'), { command: args.command })
      : t(terminalKey('summaries.shellNoOutput'))
  }
  if (normalizedAction === 'status' || normalizedAction === 'command_status') {
    return args.commandLabel
      ? t(terminalKey('summaries.latestStatusFetchedForCommand'), { command: args.commandLabel })
      : t(terminalKey('summaries.latestStatusFetched'))
  }
  if (normalizedAction === 'read' || normalizedAction === 'logs') {
    return args.hasOutput ? t(terminalKey('summaries.terminalOutputFetched')) : t(terminalKey('summaries.terminalOutputChecked'))
  }
  if (normalizedAction === 'input' || normalizedAction === 'send' || normalizedAction === 'send_command_input') {
    return t(terminalKey('summaries.inputSent'))
  }
  if (normalizedAction === 'kill' || normalizedAction === 'close') {
    return t(terminalKey('summaries.terminalClosed'))
  }
  return t(terminalKey('summaries.actionCompleted'))
}

function buildTerminalSignalItems(items: Array<string | null | undefined>): string[] {
  const deduped = new Set<string>()
  items.forEach((item) => {
    const text = typeof item === 'string' ? item.trim() : ''
    if (!text) return
    deduped.add(text)
  })
  return [...deduped]
}

function TerminalCommandPreview({ command, label, className }: { command?: string; label: string; className?: string }) {
  const commandText = String(command || '').trim()

  if (!commandText) return null

  return (
    <div className={clsx('mt-1 rounded-md bg-[var(--surface-control-inset)] px-2 py-1.5 text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)]', className)}>
      <div className="mb-0.5 text-[9.5px] font-normal uppercase tracking-wide text-[var(--on-surface-control-muted)]">{label}</div>
      <div className="flex max-h-32 items-start gap-1.5 overflow-auto font-mono text-[10.5px] leading-5 text-[var(--on-surface-control)]">
        <span className="semantic-prompt mt-[1px] shrink-0 text-[var(--status-success-text)]">$</span>
        <pre className="min-w-0 flex-1 whitespace-pre-wrap break-words">{commandText}</pre>
      </div>
    </div>
  )
}

function TerminalOutputPanel({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div
      className={clsx(
        'terminal-output-surface mt-1 rounded-md px-2 py-1.5 text-[10.5px] ring-1 ring-inset ring-[var(--terminal-output-edge)] shadow-none',
        className
      )}
    >
      {children}
    </div>
  )
}

function TerminalStreamSection({
  label,
  text,
  stream = 'stdout',
  className,
}: {
  label: string
  text: string
  stream?: 'stdout' | 'stderr'
  className?: string
}) {
  if (!text) return null
  return (
    <div className={className}>
      <div
        className={clsx(
          'mb-1 text-[10px] font-medium uppercase tracking-wide',
          stream === 'stderr' ? 'ansi-red' : 'text-[var(--terminal-output-muted)]'
        )}
      >
        {label}
      </div>
      <AnsiTextBlock text={text} stream={stream} />
    </div>
  )
}

function resolveShellDiffStatsFromEvidence(evidence: unknown): UnifiedDiffStats | null {
  return shellDiffEvidenceStats(evidence)
}

function TerminalDiffStatsInline({ stats }: { stats: UnifiedDiffStats }) {
  return (
    <div
      className="mt-1 inline-flex w-fit items-center gap-1 rounded-md bg-[var(--surface-control-inset)] px-2 py-1 text-[10px] font-medium text-[var(--on-surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)]"
      aria-label={`diff stats plus ${stats.added} minus ${stats.removed}`}
    >
      <span className="text-[var(--on-surface-control-muted)]">diff</span>
      <span className="tabular-nums text-emerald-300" aria-label={`diff added ${stats.added}`}>+{stats.added}</span>
      <span className="tabular-nums text-red-300" aria-label={`diff removed ${stats.removed}`}>-{stats.removed}</span>
    </div>
  )
}


function DependencyRecoveryCard({
  recovery,
  interpreterExecutable,
  t,
}: {
  recovery: PythonDependencyRecovery
  interpreterExecutable?: string | null
  t: TerminalTranslator
}) {
  const currentPython = recovery.environment.python_executable || interpreterExecutable || null
  const availablePython = recovery.available_interpreters?.[0]?.python_executable || null
  const shouldInstall = recovery.recommended_action === 'install_in_current_interpreter'
  const shouldRerun = recovery.recommended_action === 'rerun_with_available_interpreter'
  const guidance = shouldInstall
    ? t(terminalKey('recovery.installInCurrentInterpreter'), {
        packageName: recovery.package_name || recovery.import_name,
        python: currentPython || '',
      })
    : shouldRerun
      ? availablePython
        ? t(terminalKey('recovery.rerunWithInterpreter'), { python: availablePython })
        : t(terminalKey('recovery.rerunWithProjectPython'))
      : t(terminalKey('recovery.askInstallApproval'))
  const installationNote = recovery.automatic_install
    ? t(terminalKey('recovery.automaticInstallAndRetry'), {
        packageName: recovery.package_name || recovery.import_name,
      })
    : t(terminalKey('recovery.noAutomaticInstall'))

  return (
    <div
      className="rounded-md bg-[var(--status-warning-surface)] px-2.5 py-2 text-[10.5px] text-[var(--status-warning-text)] ring-1 ring-inset ring-[var(--status-warning-border)]"
      role="note"
      aria-label={t(terminalKey('recovery.title'))}
    >
      <div className="flex items-start gap-2">
        <AlertCircle size={13} className="mt-0.5 shrink-0 text-[var(--status-warning-text)]" />
        <div className="min-w-0 space-y-1">
          <div className="font-medium">{t(terminalKey('recovery.missingImport'), { importName: recovery.import_name })}</div>
          {currentPython ? (
            <div className="break-all font-mono text-[10px] text-[var(--status-warning-text-muted)]">
              {t(terminalKey('recovery.currentPython'), { python: currentPython })}
            </div>
          ) : null}
          <div className="text-[var(--status-warning-text)]">{guidance}</div>
          <div className="text-[10px] text-[var(--status-warning-text-muted)]">{installationNote}</div>
        </div>
      </div>
    </div>
  )
}

/**
 * Main TerminalStyle component
 */
function TerminalStyle({ block, expanded, setExpanded }: TerminalStyleProps) {
  const { t } = useTranslation()
  const [terminalClosed, setTerminalClosed] = useState(false)
  const [connected, setConnected] = useState(false)
  const [terminalNotFound, setTerminalNotFound] = useState(false)
  const commandLogRef = useRef<HTMLDivElement | null>(null)
  const previousCommandLogCountRef = useRef(0)
  const commandLogScrollRafRef = useRef<number | null>(null)
  const [followCommandLogTail, setFollowCommandLogTail] = useState(true)
  const [pendingCommandLogCount, setPendingCommandLogCount] = useState(0)

  // Parse result
  const result: TerminalResult = useMemo(() => {
    if (!block.result) return {}
    const normalizedResult = block.result
    if (typeof normalizedResult === 'string') {
      try {
        return JSON.parse(normalizedResult) as TerminalResult
      } catch {
        return { output: normalizedResult }
      }
    }
    return normalizedResult as TerminalResult
  }, [block.result])

  // Extract fields
  const terminalId = result.terminal_id
  const output = resolveTerminalOutput(result)
  const stdoutText = resolveTerminalStdout(result)
  const stderrText = resolveTerminalStderr(result)
  const exitCode = toTerminalNumber(result.exit_code) ?? toTerminalNumber(result.exitCode)
  const commandSuccess = resolveCommandSuccess(result)
  const durationLabel = formatDurationMs(result.duration_ms)
  const isAlive = result.is_alive ?? !block.completed
  const streamUrl = result.stream_url
  const normalizedToolName = String(block.toolName || '').trim().toLowerCase()
  const actionFromToolName = isCommandRunnerToolName(normalizedToolName) ? 'run' : null
  const action = resolveResultAction(block, result, actionFromToolName || 'spawn')
  const normalizedAction = String(action || '').trim().toLowerCase()
  const command =
    (block.arguments?.command as string | undefined) ||
    (block.toolArgs?.command as string | undefined) ||
    (block.arguments?.input as string | undefined) ||
    (block.toolArgs?.input as string | undefined) ||
    ''

  const commandIdentity = useMemo(() => resolveCommandIdentity(block, result), [block, result])

  const truncatedCommand = useMemo(() => {
    const cmdText = String(command || '').trim()
    if (!cmdText) return ''
    if (cmdText.length <= 40) return cmdText
    return `${cmdText.slice(0, 37)}...`
  }, [command])

  const commandRunner = useCommandRunnerPolling({
    toolName: block.toolName,
    result: block.result,
    enabled: true,
  })
  const runShellImageOutput = useMemo(() => resolveShellImageOutput(result), [result])
  const commandRunnerLogSummary = useMemo(() => {
    const hiddenLogEntryCount = Math.max(0, commandRunner.logs.length - COMMAND_RUNNER_RENDER_LOG_ENTRY_LIMIT)
    const visibleLogEntries = hiddenLogEntryCount > 0
      ? commandRunner.logs.slice(-COMMAND_RUNNER_RENDER_LOG_ENTRY_LIMIT)
      : commandRunner.logs
    const coalescedLogs = coalesceCommandRunnerLogs(visibleLogEntries)
    const logsMetaOmittedCount =
      (commandRunner.logsMeta?.droppedHeadCount ?? 0)
      + (commandRunner.logsMeta?.droppedTailCount ?? 0)
    const totalLogEntryCount = Math.max(
      commandRunner.logs.length,
      commandRunner.logsMeta?.availableCount ?? 0
    )
    const visibleLogEntryCount = visibleLogEntries.length
    const omittedLogEntryCount = Math.max(
      hiddenLogEntryCount,
      logsMetaOmittedCount,
      Math.max(0, totalLogEntryCount - visibleLogEntryCount)
    )
    const stderrCount = commandRunner.logs.reduce(
      (count, entry) => (entry.stream === 'stderr' ? count + 1 : count),
      0
    )

    return {
      coalescedLogs,
      hasLogEntries: coalescedLogs.length > 0,
      omittedLogEntryCount,
      stderrCount,
      stdoutCount: commandRunner.logs.length - stderrCount,
      totalLogEntryCount,
      visibleLogEntryCount,
    }
  }, [commandRunner.logs, commandRunner.logsMeta])

  const scrollCommandLogToBottom = useCallback((behavior: ScrollBehavior = 'auto') => {
    const container = commandLogRef.current
    if (!container) return
    const targetTop = container.scrollHeight
    const distanceFromBottom = targetTop - container.scrollTop - container.clientHeight
    if (behavior === 'auto' && distanceFromBottom <= 1) return
    container.scrollTo({ top: targetTop, behavior })
  }, [])

  const scheduleCommandLogScrollToBottom = useCallback((behavior: ScrollBehavior = 'auto') => {
    if (behavior !== 'auto') {
      if (commandLogScrollRafRef.current !== null) {
        cancelAnimationFrame(commandLogScrollRafRef.current)
        commandLogScrollRafRef.current = null
      }
      scrollCommandLogToBottom(behavior)
      return
    }
    if (commandLogScrollRafRef.current !== null) return
    commandLogScrollRafRef.current = requestAnimationFrame(() => {
      commandLogScrollRafRef.current = null
      scrollCommandLogToBottom()
    })
  }, [scrollCommandLogToBottom])

  useEffect(() => {
    return () => {
      if (commandLogScrollRafRef.current !== null) {
        cancelAnimationFrame(commandLogScrollRafRef.current)
        commandLogScrollRafRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    if (!commandRunner.isCommandRunner) return
    previousCommandLogCountRef.current = commandRunner.logs.length
    enqueueUiUpdate(() => {
      setPendingCommandLogCount(0)
      setFollowCommandLogTail(true)
    })
  }, [commandRunner.commandId, commandRunner.isCommandRunner, commandRunner.logs.length])

  useEffect(() => {
    if (!commandRunner.isCommandRunner) return
    if (!followCommandLogTail) return
    scheduleCommandLogScrollToBottom()
  }, [
    commandRunner.isCommandRunner,
    commandRunner.commandId,
    followCommandLogTail,
    scheduleCommandLogScrollToBottom,
  ])

  useEffect(() => {
    if (!commandRunner.isCommandRunner) return
    const nextCount = commandRunner.logs.length
    const prevCount = previousCommandLogCountRef.current

    if (nextCount < prevCount) {
      previousCommandLogCountRef.current = nextCount
      enqueueUiUpdate(() => {
        setPendingCommandLogCount(0)
      })
      return
    }

    const incomingCount = nextCount - prevCount
    previousCommandLogCountRef.current = nextCount
    if (incomingCount <= 0) return

    if (followCommandLogTail) {
      scheduleCommandLogScrollToBottom()
      enqueueUiUpdate(() => {
        setPendingCommandLogCount(0)
      })
      return
    }

    enqueueUiUpdate(() => {
      setPendingCommandLogCount((prev) => prev + incomingCount)
    })
  }, [
    commandRunner.logs.length,
    commandRunner.isCommandRunner,
    followCommandLogTail,
    scheduleCommandLogScrollToBottom,
  ])

  const resultStatus = normalizeRunStatus(result.status)
  const normalizedBlockStatus = String(block.status || '').trim().toLowerCase()
  const blockDeclaresPending =
    block.completed === false ||
    normalizedBlockStatus === 'running' ||
    normalizedBlockStatus === 'generating'
  const resultIsRunning = resultStatus === 'running'
  const resultIsTerminal =
    resultStatus === 'done' || resultStatus === 'error' || resultStatus === 'interrupted' || exitCode !== null || commandSuccess !== null
  const blockIsPending = blockDeclaresPending && !resultIsTerminal

  const shellResultKind = resolveShellResultKind(action, result, {
    hasCommandId: Boolean(commandIdentity.commandId || result.command_id),
    blockIsPending,
  })
  const isKillOrClose = normalizedAction === 'kill' || normalizedAction === 'close'
  const isControlReceipt = shellResultKind === 'background_control'
  const isExitFailure = !isKillOrClose && !isControlReceipt && commandSuccess === null && exitCode !== null && exitCode !== 0
  const isSemanticFailure = !isControlReceipt && commandSuccess === false
  const envelope = resolveResultEnvelopeState(result)
  const fallbackText = resolveResultFallbackText(result)
  const hasExplicitError =
    Boolean(envelope.errorText || result.error) || normalizedBlockStatus === 'error' || resultStatus === 'error'

  const commandRunnerPendingBeforeRuntime = commandRunner.isCommandRunner && !commandRunner.commandId && blockIsPending
  const isRunning = commandRunner.isCommandRunner
    ? commandRunner.isRunning || commandRunnerPendingBeforeRuntime || resultIsRunning
    : resultIsRunning || blockIsPending
  // A call cut off before a durable result: the synthetic closure still carries
  // success:false and an error object, but "started, outcome unknown" is not a
  // confirmed failure and must not render as one.
  const isInterrupted = !isRunning && (
    envelope.interrupted === true ||
    resultStatus === 'interrupted' ||
    normalizedBlockStatus === 'interrupted'
  )
  const hasError = !isRunning && !isInterrupted && (hasExplicitError || isExitFailure || isSemanticFailure)
  const family = 'execution' as const

  const [localExpanded, setLocalExpanded] = useState(false)
  const isExpanded = expanded ?? localExpanded
  const handleToggleExpanded = useCallback(() => {
    if (setExpanded) {
      setExpanded(!isExpanded)
    } else {
      setLocalExpanded(!isExpanded)
    }
  }, [expanded, isExpanded, setExpanded])

  const { mode, chrome } = useToolCallSegmentChrome(family)

  // Send input to terminal
  const handleSendInput = useCallback(async (inputData: string, addNewline: boolean = false) => {
    if (!terminalId) return

    try {
      await sendTerminalInput(terminalId, inputData, addNewline)
    } catch (error) {
      console.error('Terminal send error:', error)
    }
  }, [terminalId])

  // Close terminal
  const handleClose = useCallback(async () => {
    if (!terminalId) return

    try {
      await closeTerminal(terminalId)
      setTerminalClosed(true)
    } catch (error) {
      console.error('Terminal close error:', error)
    }
  }, [terminalId])

  // Layout 1: Command runner
  if (commandRunner.isCommandRunner && commandRunner.commandId) {
    const {
      coalescedLogs,
      hasLogEntries,
      omittedLogEntryCount,
      stderrCount,
      stdoutCount,
      totalLogEntryCount,
      visibleLogEntryCount,
    } = commandRunnerLogSummary
    const fallbackOutput = [commandRunner.stdout, commandRunner.stderr].filter(Boolean).join('\n')
    const commandRunnerShellImageOutput = commandRunner.isRunning ? null : commandRunner.shellImageOutput
    const hasCommandRunnerImageOutput = Boolean(commandRunnerShellImageOutput)
    const hasCommandRunnerOutput = hasLogEntries || Boolean(fallbackOutput) || hasCommandRunnerImageOutput
    const commandRunnerOutputSettling = commandRunner.polling && !hasCommandRunnerOutput && !commandRunner.dependencyRecovery && !commandRunner.error
    const commandRunnerDisplayRunning = commandRunner.isRunning || commandRunnerOutputSettling
    const visualStatus = commandRunnerDisplayRunning
      ? 'running'
      : isInterrupted
        ? 'interrupted'
        : commandRunner.status === 'done'
          ? 'done'
          : 'error'
    const shortCommandId = commandRunner.commandId.slice(0, 10)
    const signalItems = buildTerminalSignalItems([
      action || null,
      commandIdentity.commandLabel,
      commandRunner.commandId ? t(terminalKey('signals.commandId'), { id: shortCommandId }) : null,
      !commandRunnerDisplayRunning && commandRunner.exitCode !== null ? `exit ${commandRunner.exitCode}` : null,
      commandRunnerDisplayRunning ? t(terminalKey('signals.live')) : null,
      commandRunner.truncated ? t(terminalKey('signals.truncated')) : null,
      omittedLogEntryCount > 0 ? t(terminalKey('signals.tailView')) : null,
      !followCommandLogTail ? t(terminalKey('signals.tailPaused')) : null,
    ])
    const commandRunnerDiffStats = resolveShellDiffStatsFromEvidence(commandRunner.shell_ui?.diff_evidence)
    const summary = commandRunner.error && !commandRunnerDisplayRunning
      ? commandRunner.error
      : resolveTerminalSummary({
          action,
          isRunning: commandRunnerDisplayRunning,
          hasError: visualStatus === 'error',
          exitCode: commandRunner.exitCode,
          hasOutput: hasCommandRunnerOutput,
          command: truncatedCommand,
        }, t)
    const shouldRenderOutputPanel =
      hasCommandRunnerOutput ||
      commandRunnerDisplayRunning

    const rootClassName = buildToolCallFamilyRootClassName(chrome, family, visualStatus)

    return (
      <div className={rootClassName}>
        <ToolCallSegmentHeader
          chrome={chrome}
          status={visualStatus}
          icon={Terminal}
          label={resolveTerminalActionTitle(action, t)}
          after={
            <div className="flex items-center gap-1.5">
              {commandRunnerDiffStats ? <TerminalDiffStatsInline stats={commandRunnerDiffStats} /> : null}
              <span
                className="inline-flex shrink-0 items-center gap-1 rounded bg-ide-hover/[0.08] px-1.5 py-0.5 text-[10px] text-ide-muted"
                title="Terminal viewport tabs are quarantined; command output stays inline."
              >
                inline
              </span>
            </div>
          }
          canExpand={shouldRenderOutputPanel || Boolean(command) || hasCommandRunnerImageOutput}
          expanded={isExpanded}
          onToggleExpanded={handleToggleExpanded}
        />

        <ToolCallFamilySignals family={family} items={signalItems} />
        <div className={clsx('mt-1 text-[11px] break-words', visualStatus === 'error' ? 'text-red-300' : 'text-ide-text')}>
          {summary}
        </div>


        {commandRunner.dependencyRecovery && !commandRunnerDisplayRunning ? (
          <div className="mt-1">
            <DependencyRecoveryCard
              recovery={commandRunner.dependencyRecovery}
              interpreterExecutable={commandRunner.interpreterExecutable}
              t={t}
            />
          </div>
        ) : null}

        <DisclosureMotion open={isExpanded} className="mt-1" bodyClassName="space-y-1">
          <TerminalCommandPreview command={command} label={t(terminalKey('sections.command'))} />


          {shouldRenderOutputPanel ? (
            <TerminalOutputPanel className="relative max-h-64 overflow-auto">
              {!commandRunner.isRunning && hasLogEntries ? (
                <div className="mb-1 text-[10px] text-[var(--terminal-output-muted)]">
                  {t(terminalKey('summaries.streamCounts'), { stdout: stdoutCount, stderr: stderrCount })}
                </div>
              ) : null}
              {omittedLogEntryCount > 0 ? (
                <div className="mb-1 rounded bg-[var(--terminal-output-bg-subtle)] px-2 py-1 text-[10px] text-[var(--terminal-output-muted)] ring-1 ring-inset ring-[var(--terminal-output-edge)]">
                  {t(terminalKey('summaries.showingLogWindow'), {
                    visible: visibleLogEntryCount,
                    total: totalLogEntryCount,
                    omitted: omittedLogEntryCount,
                  })}
                </div>
              ) : null}
              {commandRunnerShellImageOutput ? (
                <ShellImageOutputPreview image={commandRunnerShellImageOutput} className="mb-2" />
              ) : null}
              {hasLogEntries ? (
                coalescedLogs.map((entry) => (
                  <AnsiTextBlock
                    key={entry.key}
                    text={entry.chunk}
                    stream={entry.stream}
                  />
                ))
              ) : fallbackOutput ? (
                <AnsiTextBlock text={fallbackOutput} />
              ) : !commandRunnerShellImageOutput ? (
                <div className="min-h-10 rounded-md bg-[var(--terminal-output-bg-subtle)] px-2 py-1.5 text-[10.5px] text-[var(--terminal-output-fg)] ring-1 ring-inset ring-[var(--terminal-output-edge)]">
                  <div className="mb-1 text-[var(--terminal-output-muted)]">{t(terminalKey('states.streamingOutput'))}</div>
                  {command ? <AnsiTextBlock text={`$ ${command}`} className="text-[var(--terminal-output-fg)]" /> : null}
                </div>
              ) : null}
              {commandRunnerDisplayRunning ? <TerminalRunningCursor command={command} t={t} /> : null}
              {!followCommandLogTail && pendingCommandLogCount > 0 ? (
                <button
                  type="button"
                  onClick={() => {
                    setFollowCommandLogTail(true)
                    setPendingCommandLogCount(0)
                    scheduleCommandLogScrollToBottom('smooth')
                  }}
                  className="absolute bottom-2 right-2 inline-flex items-center gap-1 rounded-md bg-[var(--terminal-output-bg-subtle)] px-2 py-1 text-[10px] text-[var(--terminal-output-fg)] ring-1 ring-inset ring-[var(--terminal-output-edge)] transition-colors hover:brightness-110 shadow-none"
                >
                  +{pendingCommandLogCount} {t(terminalKey('states.newLogs'))}
                  <ChevronRight size={10} className="rotate-90" />
                </button>
              ) : null}
            </TerminalOutputPanel>
          ) : null}
        </DisclosureMotion>
      </div>
    )
  }

  // Layout 2: Run / Run and Wait
  if (normalizedAction === 'run' || normalizedAction === 'run_and_wait') {
    const visualStatus = isRunning ? 'running' : isInterrupted ? 'interrupted' : hasError ? 'error' : 'done'
    const stdoutWasTruncated = isTextTruncated(stdoutText, result.stdout_truncated)
    const stderrWasTruncated = isTextTruncated(stderrText, result.stderr_truncated)
    const hasShellImageOutput = Boolean(runShellImageOutput) && !isRunning
    const dependencyRecovery = result.dependency_recovery
    const hasAnyOutput = Boolean(
      (stdoutText && String(stdoutText).trim()) ||
      (stderrText && String(stderrText).trim()) ||
      hasShellImageOutput
    )
    const summary = hasError
      ? envelope.errorText || result.error || resolveTerminalSummary({ action, isRunning, hasError, exitCode, hasOutput: hasAnyOutput, command: truncatedCommand }, t)
      : envelope.messageText || resolveTerminalSummary({ action, isRunning, hasError, exitCode, hasOutput: hasAnyOutput, command: truncatedCommand }, t)
    const fallbackPanelText = fallbackText && fallbackText !== summary ? fallbackText : ''
    const shouldRenderOutputPanel = hasAnyOutput || isRunning || Boolean(fallbackPanelText)
    const signalItems = buildTerminalSignalItems([
      action || null,
      commandIdentity.commandLabel,
      typeof exitCode === 'number' && !isRunning ? `exit ${exitCode}` : null,
      durationLabel,
      stdoutWasTruncated ? t(terminalKey('signals.stdoutTruncated')) : null,
      stderrWasTruncated ? t(terminalKey('signals.stderrTruncated')) : null,
      stderrText ? t(terminalKey('streams.stderr')) : null,
      result.raw_output_available || result.persisted_output_path ? t(terminalKey('signals.rawSaved')) : null,
      isRunning ? t(terminalKey('signals.live')) : null,
    ])
    const shellDiffStats = resolveShellDiffStatsFromEvidence(result.shell_ui?.diff_evidence)

    const rootClassName = buildToolCallFamilyRootClassName(chrome, family, visualStatus)

    return (
      <div className={rootClassName}>
        <ToolCallSegmentHeader
          chrome={chrome}
          status={visualStatus}
          icon={Terminal}
          label={resolveTerminalActionTitle(action, t)}
          after={
            <div className="flex items-center gap-1.5">
              {shellDiffStats ? <TerminalDiffStatsInline stats={shellDiffStats} /> : null}
              {terminalId && (
                <span
                  className="inline-flex shrink-0 items-center gap-1 rounded bg-ide-hover/[0.08] px-1.5 py-0.5 text-[10px] text-ide-muted"
                  title="Terminal viewport tabs are quarantined; runtime output stays inline."
                >
                  inline
                </span>
              )}
            </div>
          }
          canExpand={shouldRenderOutputPanel || Boolean(command) || hasShellImageOutput}
          expanded={isExpanded}
          onToggleExpanded={handleToggleExpanded}
        />

        <ToolCallFamilySignals family={family} items={signalItems} />
        <div className={clsx('mt-1 text-[11px] break-words', visualStatus === 'error' ? 'text-red-300' : 'text-ide-text')}>
          {summary}
        </div>


        {dependencyRecovery && !isRunning ? (
          <div className="mt-1">
            <DependencyRecoveryCard
              recovery={dependencyRecovery}
              interpreterExecutable={result.interpreter_executable}
              t={t}
            />
          </div>
        ) : null}

        <DisclosureMotion open={isExpanded} className="mt-1" bodyClassName="space-y-1">
          <TerminalCommandPreview command={command} label={t(terminalKey('sections.command'))} />


          {shouldRenderOutputPanel ? (
            <TerminalOutputPanel className="max-h-64 overflow-auto">
              {hasAnyOutput ? (
                <>
                  {runShellImageOutput ? <ShellImageOutputPreview image={runShellImageOutput} className="mb-2" /> : null}
                  <TerminalStreamSection label={stdoutWasTruncated ? t(terminalKey('streams.stdoutTail')) : t(terminalKey('streams.stdout'))} text={stdoutText} stream="stdout" />
                  <TerminalStreamSection label={stderrWasTruncated ? t(terminalKey('streams.stderrTail')) : t(terminalKey('streams.stderr'))} text={stderrText} stream="stderr" className="mt-3" />
                  {isRunning ? <TerminalRunningCursor command={command} t={t} /> : null}
                </>
              ) : isRunning ? (
                <div className="min-h-10 rounded-md bg-[var(--terminal-output-bg-subtle)] px-2 py-1.5 text-[10.5px] text-[var(--terminal-output-fg)] ring-1 ring-inset ring-[var(--terminal-output-edge)]">
                  <div className="mb-1 text-[var(--terminal-output-muted)]">{t(terminalKey('states.streamingOutput'))}</div>
                  {command ? <AnsiTextBlock text={`$ ${command}`} className="text-[var(--terminal-output-fg)]" /> : null}
                  <TerminalRunningCursor command={command} t={t} />
                </div>
              ) : (
                <AnsiTextBlock
                  text={fallbackPanelText}
                  stream={hasError ? 'stderr' : 'stdout'}
                  className={hasError ? 'text-[var(--status-danger-text)]' : undefined}
                />
              )}
            </TerminalOutputPanel>
          ) : null}
        </DisclosureMotion>
      </div>
    )
  }

  // Layout 3: Non-spawn other actions (send, read, list)
  if (normalizedAction !== 'spawn' || !terminalId) {
    const visualStatus = isRunning ? 'running' : isInterrupted ? 'interrupted' : hasError ? 'error' : 'done'
    const outputText = output || stderrText || (hasError ? envelope.errorText : undefined) || ''
    const terminalCount = Array.isArray(result.terminals) ? result.terminals.length : undefined
    const summary = envelope.messageText || resolveTerminalSummary({
      action,
      isRunning,
      hasError,
      exitCode,
      hasOutput: Boolean(outputText),
      terminalCount,
      command: truncatedCommand,
      commandLabel: commandIdentity.commandLabel,
    }, t)
    const signalItems = buildTerminalSignalItems([
      action || null,
      commandIdentity.commandLabel,
      typeof exitCode === 'number' && !isRunning ? `exit ${exitCode}` : null,
      typeof terminalCount === 'number' ? t(terminalKey('signals.sessions'), { count: terminalCount }) : null,
    ])

    const rootClassName = buildToolCallFamilyRootClassName(chrome, family, visualStatus)

    return (
      <div className={rootClassName}>
        <ToolCallSegmentHeader
          chrome={chrome}
          status={visualStatus}
          icon={Terminal}
          label={resolveTerminalActionTitle(action, t, { sessionList: typeof terminalCount === 'number' })}
          canExpand={Boolean(outputText) || Boolean(result.terminals) || Boolean(command)}
          expanded={isExpanded}
          onToggleExpanded={handleToggleExpanded}
        />

        <ToolCallFamilySignals family={family} items={signalItems} />
        <div className={clsx('mt-1 text-[11px] break-words', visualStatus === 'error' ? 'text-red-300' : 'text-ide-text')}>
          {summary}
        </div>

        <DisclosureMotion open={isExpanded} className="mt-1" bodyClassName="space-y-1">
          <TerminalCommandPreview command={command} label={t(terminalKey('sections.command'))} />

          {outputText ? (
            <TerminalOutputPanel className="max-h-48 overflow-auto">
              <AnsiTextBlock text={outputText} stream={hasError ? 'stderr' : 'stdout'} className={hasError ? 'text-[var(--status-danger-text)]' : undefined} />
            </TerminalOutputPanel>
          ) : null}

          {result.terminals ? (
            <div className="mt-2 space-y-2">
              {result.terminals.map((t, i) => (
                <div key={i} className="rounded-md border border-ide-border/40 bg-transparent px-2 py-1.5 text-[10.5px] text-ide-text">
                  <div className="flex items-center gap-2">
                    <Terminal size={12} className="text-ide-muted" />
                    <span className="font-mono text-ide-muted">{t.terminal_id?.slice(0, 8)}</span>
                    <span className={t.is_alive ? 'text-emerald-300' : 'text-ide-muted'}>{t.status}</span>
                  </div>
                </div>
              ))}
            </div>
          ) : null}
        </DisclosureMotion>
      </div>
    )
  }

  // Layout 4: Spawn action (Interactive terminal)
  const visualStatus = isRunning
    ? 'running'
    : isInterrupted
      ? 'interrupted'
      : terminalClosed || terminalNotFound || hasError
        ? 'error'
        : 'done'

  const label = terminalClosed
    ? t(terminalKey('states.terminalClosed'))
    : t(terminalKey('titles.interactiveTerminal'))

  const signalItems = buildTerminalSignalItems([
    terminalId ? terminalId.slice(0, 8) : null,
    isAlive && !terminalClosed ? 'live' : 'ended',
  ])

  const rootClassName = buildToolCallFamilyRootClassName(chrome, family, visualStatus)

  return (
    <div className={rootClassName}>
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        icon={Terminal}
        label={label}
        after={
          <div className="flex items-center gap-1.5">
            {terminalId && (
              <span
                className="inline-flex shrink-0 items-center gap-1 rounded bg-ide-hover/[0.08] px-1.5 py-0.5 text-[10px] text-ide-muted"
                title="Terminal viewport tabs are quarantined; runtime output stays inline."
              >
                inline
              </span>
            )}
            {isAlive && !terminalClosed && (
              <button
                type="button"
                onClick={handleClose}
                className="p-1 rounded hover:bg-red-500/20 text-ide-muted hover:text-red-400"
                title="Close terminal"
              >
                <X size={12} />
              </button>
            )}
            <ExitCodeBadge exitCode={exitCode} isRunning={isRunning && !terminalClosed} />
          </div>
        }
        canExpand={!terminalClosed && Boolean(terminalId)}
        expanded={isExpanded}
        onToggleExpanded={handleToggleExpanded}
      />

      <ToolCallFamilySignals family={family} items={signalItems} />

      <DisclosureMotion open={isExpanded} className="mt-1" bodyClassName="space-y-1">
        {!terminalClosed && terminalId && (
          <InteractiveTerminal
            terminalId={terminalId}
            streamUrl={streamUrl}
            isAlive={isAlive && !terminalClosed}
            initialOutput={output}
            onClose={handleClose}
            onSendInput={handleSendInput}
            connected={connected}
            setConnected={setConnected}
            terminalNotFound={terminalNotFound}
            setTerminalNotFound={setTerminalNotFound}
          />
        )}

        {terminalClosed && (
          <div className="mt-2 text-xs text-ide-muted">
            {t(terminalKey('summaries.terminalSessionEnded'))}
          </div>
        )}
      </DisclosureMotion>
    </div>
  )
}

function areTerminalStylePropsEqual(prevProps: TerminalStyleProps, nextProps: TerminalStyleProps): boolean {
  if (prevProps.expanded !== nextProps.expanded) return false
  if (Boolean(prevProps.setExpanded) !== Boolean(nextProps.setExpanded)) return false
  if (prevProps.block === nextProps.block) return true
  return areChatBlocksRenderEquivalent(prevProps.block, nextProps.block)
}

export default memo(TerminalStyle, areTerminalStylePropsEqual)
