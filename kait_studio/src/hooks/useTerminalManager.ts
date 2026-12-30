/**
 * Terminal Manager Hook
 *
 * Tracks active terminals in real-time and provides cleanup utilities.
 * Prevents zombie terminals by monitoring lifecycle.
 */
import { useState, useEffect, useCallback, useRef } from 'react'
import apiClient, {
  type ViewportRuntimeOrphanTerminal,
  type ViewportShellCommandRunner,
  type ViewportTerminalSession,
} from '../api/client'
import { eventBus, SyncTarget } from '../services/eventBus'

// ============================================================
// Types & Interfaces
// ============================================================

/** Terminal info from API (viewport + runtime merged) */
export interface TerminalInfo extends ViewportTerminalSession {
  terminal_id: string
}

/** Orphan runtime terminal info */
export type RuntimeOrphanTerminalInfo = ViewportRuntimeOrphanTerminal

/** Background shell command runner info */
export type ShellCommandRunnerInfo = ViewportShellCommandRunner

/** Terminal count state */
export interface TerminalCount {
  active: number
  total: number
  shellActive: number
  shellTotal: number
}

export interface UseTerminalManagerOptions {
  enabled?: boolean
  expanded?: boolean
}

/** Hook return type */
export interface UseTerminalManagerReturn {
  terminals: TerminalInfo[]
  orphanRuntimeTerminals: RuntimeOrphanTerminalInfo[]
  activeCount: number
  totalCount: number
  runtimeTotal: number
  runtimeAlive: number
  orphanRuntimeCount: number
  shellCommands: ShellCommandRunnerInfo[]
  shellCommandTotal: number
  shellCommandRunning: number
  shellCommandStale: number
  loading: boolean
  error: string | null
  refresh: () => Promise<void>
  closeTerminal: (sessionId: string, force?: boolean) => Promise<boolean>
  closeAllTerminals: (force?: boolean) => Promise<boolean>
  closeRuntimeTerminal: (terminalId: string, force?: boolean) => Promise<boolean>
  closeAllRuntimeOrphans: (force?: boolean) => Promise<boolean>
  closeShellCommand: (commandId: string, force?: boolean) => Promise<boolean>
  closeAllShellCommands: (force?: boolean) => Promise<boolean>
}

// ============================================================
// Constants
// ============================================================

const POLL_INTERVAL_EXPANDED_MS = 3000
const POLL_INTERVAL_ACTIVE_MS = 8000
const POLL_INTERVAL_IDLE_MS = 20000
const POLL_INTERVAL_HIDDEN_MS = 60000

// ============================================================
// Hook Implementation
// ============================================================

/**
 * Hook for managing terminal sessions
 * @returns Terminal manager state and functions
 */
export function useTerminalManager(options: UseTerminalManagerOptions = {}): UseTerminalManagerReturn {
  const { enabled = true, expanded = false } = options
  const [terminals, setTerminals] = useState<TerminalInfo[]>([])
  const [orphanRuntimeTerminals, setOrphanRuntimeTerminals] = useState<RuntimeOrphanTerminalInfo[]>([])
  const [runtimeTotal, setRuntimeTotal] = useState(0)
  const [runtimeAlive, setRuntimeAlive] = useState(0)
  const [orphanRuntimeCount, setOrphanRuntimeCount] = useState(0)
  const [shellCommands, setShellCommands] = useState<ShellCommandRunnerInfo[]>([])
  const [shellCommandTotal, setShellCommandTotal] = useState(0)
  const [shellCommandRunning, setShellCommandRunning] = useState(0)
  const [shellCommandStale, setShellCommandStale] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const inFlightRef = useRef<Promise<void> | null>(null)
  const refreshDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [pageVisible, setPageVisible] = useState(() => (
    typeof document === 'undefined' || document.visibilityState !== 'hidden'
  ))

  useEffect(() => {
    if (typeof document === 'undefined') return
    const handleVisibilityChange = (): void => {
      setPageVisible(document.visibilityState !== 'hidden')
    }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [])

  // Fetch terminal list
  const fetchTerminals = useCallback(async (opts: { silent?: boolean } = {}): Promise<void> => {
    if (!enabled) return
    if (inFlightRef.current) {
      await inFlightRef.current
      return
    }

    const run = (async () => {
      const silent = opts.silent === true
      if (!silent) {
        setLoading(true)
      }
      const data = await apiClient.listViewportTerminalSessions(true)
      const normalized: TerminalInfo[] = (data.sessions || []).map((item) => ({
        ...item,
        terminal_id: item.terminal_id || item.session_id,
      }))
      setTerminals(normalized)
      setRuntimeTotal(data.runtime_total || 0)
      setRuntimeAlive(data.runtime_alive || 0)
      setOrphanRuntimeCount(data.orphan_runtime_total || 0)
      setOrphanRuntimeTerminals(data.runtime_orphans || [])
      setShellCommands(data.shell_commands || [])
      setShellCommandTotal(data.shell_command_total || 0)
      setShellCommandRunning(data.shell_command_running || 0)
      setShellCommandStale(data.shell_command_stale || 0)
      setError(null)
      if (!silent) {
        setLoading(false)
      }
    })()
      .catch((err: unknown) => {
        console.error('Terminal fetch error:', err)
        setError((err as Error).message)
      })
      .finally(() => {
        inFlightRef.current = null
        setLoading(false)
      })

    inFlightRef.current = run
    await run
  }, [enabled])

  const getTerminalAuthority = useCallback((sessionId: string): Pick<TerminalInfo, 'owner_profile_id' | 'bound_ai_id'> => {
    const terminal = terminals.find((item) => item.session_id === sessionId)
    return {
      owner_profile_id: terminal?.owner_profile_id ?? null,
      bound_ai_id: terminal?.bound_ai_id ?? null,
    }
  }, [terminals])

  // Close a specific terminal
  const closeTerminalInternal = useCallback(
    async (sessionId: string, refreshAfter: boolean): Promise<boolean> => {
      try {
        const authority = getTerminalAuthority(sessionId)
        await apiClient.closeViewport(sessionId, authority.owner_profile_id, authority.bound_ai_id)
        if (refreshAfter) {
          await fetchTerminals()
        }
        return true
      } catch (err) {
        console.error('Terminal close error:', err)
        setError((err as Error).message)
        return false
      }
    },
    [fetchTerminals, getTerminalAuthority]
  )

  const closeTerminal = useCallback(
    async (sessionId: string, _force: boolean = false): Promise<boolean> => {
      return closeTerminalInternal(sessionId, true)
    },
    [closeTerminalInternal]
  )

  // Close all terminals
  const closeAllTerminals = useCallback(
    async (_force: boolean = false): Promise<boolean> => {
      const results = await Promise.all(
        terminals.map((t) => closeTerminalInternal(t.session_id, false))
      )
      await fetchTerminals({ silent: false })
      return results.every((r) => r)
    },
    [closeTerminalInternal, fetchTerminals, terminals]
  )

  const closeRuntimeTerminal = useCallback(
    async (terminalId: string, force: boolean = true): Promise<boolean> => {
      try {
        await apiClient.closeRuntimeTerminal(terminalId, force)
        const linkedViewportSessions = terminals.filter((item) => item.terminal_id === terminalId)
        const closeResults = await Promise.all(
          linkedViewportSessions.map(async (item) => {
            try {
              await apiClient.closeViewport(item.session_id, item.owner_profile_id, item.bound_ai_id)
              return true
            } catch (err) {
              console.warn('Linked viewport close after runtime kill failed:', item.session_id, err)
              return false
            }
          })
        )
        await fetchTerminals({ silent: false })
        return closeResults.every((result) => result)
      } catch (err) {
        console.error('Runtime terminal close error:', err)
        setError((err as Error).message)
        return false
      }
    },
    [fetchTerminals, terminals]
  )

  const closeAllRuntimeOrphans = useCallback(
    async (force: boolean = true): Promise<boolean> => {
      if (orphanRuntimeTerminals.length === 0) return true
      const results = await Promise.all(
        orphanRuntimeTerminals
          .map((item) => item.terminal_id)
          .filter((id): id is string => Boolean(id))
          .map((terminalId) => closeRuntimeTerminal(terminalId, force))
      )
      await fetchTerminals({ silent: false })
      return results.every((result) => result)
    },
    [closeRuntimeTerminal, fetchTerminals, orphanRuntimeTerminals]
  )

  const closeShellCommand = useCallback(
    async (commandId: string, force: boolean = true): Promise<boolean> => {
      try {
        const response = await apiClient.executeUtcpTool('shell', {
          action: 'kill',
          command_id: commandId,
          force,
          wait_ms: 1000,
        })
        const output = response.output
        const outputSuccess = output && typeof output === 'object' && !Array.isArray(output)
          ? (output as Record<string, unknown>).success !== false
          : true
        const success = response.success !== false && outputSuccess
        if (!success) {
          const outputError = output && typeof output === 'object' && !Array.isArray(output)
            ? (output as Record<string, unknown>).error
            : null
          setError(String(outputError || response.error || 'Failed to terminate shell command'))
        }
        await fetchTerminals({ silent: false })
        return success
      } catch (err) {
        console.error('Shell command close error:', err)
        setError((err as Error).message)
        return false
      }
    },
    [fetchTerminals]
  )

  const closeAllShellCommands = useCallback(
    async (force: boolean = true): Promise<boolean> => {
      const activeCommands = shellCommands.filter((command) => !command.lease_stale)
      if (activeCommands.length === 0) return true
      const results = await Promise.all(
        activeCommands.map((command) => closeShellCommand(command.command_id, force))
      )
      await fetchTerminals({ silent: false })
      return results.every((result) => result)
    },
    [closeShellCommand, fetchTerminals, shellCommands]
  )

  const hasTerminalActivity = terminals.length > 0 || runtimeAlive > 0 || orphanRuntimeCount > 0 || shellCommandRunning > 0 || shellCommandStale > 0
  const pollInterval = !enabled
    ? null
    : !pageVisible
      ? POLL_INTERVAL_HIDDEN_MS
      : expanded
        ? POLL_INTERVAL_EXPANDED_MS
        : hasTerminalActivity
          ? POLL_INTERVAL_ACTIVE_MS
          : POLL_INTERVAL_IDLE_MS

  // Initial fetch / enabled state sync
  useEffect(() => {
    if (!enabled) return
    void fetchTerminals({ silent: false })
  }, [enabled, fetchTerminals])

  // Realtime lifecycle wake-up: event bus is the fast path, polling is only the safety net.
  useEffect(() => {
    if (!enabled) return

    const scheduleRealtimeRefresh = (): void => {
      if (refreshDebounceRef.current) {
        clearTimeout(refreshDebounceRef.current)
      }
      refreshDebounceRef.current = setTimeout(() => {
        refreshDebounceRef.current = null
        void fetchTerminals({ silent: true })
      }, 120)
    }

    const unsubscribeViewport = eventBus.subscribe(SyncTarget.VIEWPORT, (event) => {
      if (
        event.eventType === 'viewport_session_created' ||
        event.eventType === 'viewport_session_closed' ||
        event.eventType === 'viewport_state_update'
      ) {
        scheduleRealtimeRefresh()
      }
    })
    const unsubscribeTerminal = eventBus.subscribe(SyncTarget.TERMINAL, (event) => {
      if (event.eventType !== 'terminal_output') {
        scheduleRealtimeRefresh()
      }
    })

    return () => {
      unsubscribeViewport()
      unsubscribeTerminal()
      if (refreshDebounceRef.current) {
        clearTimeout(refreshDebounceRef.current)
        refreshDebounceRef.current = null
      }
    }
  }, [enabled, fetchTerminals])

  // Adaptive polling
  useEffect(() => {
    if (!enabled || !pollInterval) return

    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const schedule = (): void => {
      if (cancelled) return
      timer = setTimeout(() => {
        void fetchTerminals({ silent: true }).finally(() => {
          schedule()
        })
      }, pollInterval)
    }

    schedule()
    return () => {
      cancelled = true
      if (timer) {
        clearTimeout(timer)
      }
    }
  }, [enabled, fetchTerminals, pollInterval])

  // Derived state
  const activeCount = terminals.filter((t) => t.is_alive || t.viewport_status === 'running').length
  const totalCount = terminals.length

  return {
    terminals,
    orphanRuntimeTerminals,
    activeCount,
    totalCount,
    runtimeTotal,
    runtimeAlive,
    orphanRuntimeCount,
    shellCommands,
    shellCommandTotal,
    shellCommandRunning,
    shellCommandStale,
    loading,
    error,
    refresh: fetchTerminals,
    closeTerminal,
    closeAllTerminals,
    closeRuntimeTerminal,
    closeAllRuntimeOrphans,
    closeShellCommand,
    closeAllShellCommands,
  }
}

/**
 * Lightweight version that only tracks count
 * Uses less resources by not storing full terminal details
 */
export function useTerminalCount(): TerminalCount {
  const [count, setCount] = useState<TerminalCount>({ active: 0, total: 0, shellActive: 0, shellTotal: 0 })
  const inFlightRef = useRef<Promise<void> | null>(null)
  const [pageVisible, setPageVisible] = useState(() => (
    typeof document === 'undefined' || document.visibilityState !== 'hidden'
  ))

  useEffect(() => {
    if (typeof document === 'undefined') return
    const handleVisibilityChange = (): void => {
      setPageVisible(document.visibilityState !== 'hidden')
    }
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [])

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const pollInterval = pageVisible ? POLL_INTERVAL_ACTIVE_MS : POLL_INTERVAL_HIDDEN_MS

    const fetchCount = async (): Promise<void> => {
      if (inFlightRef.current) {
        await inFlightRef.current
        return
      }
      const run = (async () => {
        const data = await apiClient.listViewportTerminalSessions(true)
        const sessions = data.sessions || []
        const runtimeTotal = data.runtime_total || 0
        const shellActive = data.shell_command_running || 0
        const shellTotal = data.shell_command_total || 0
        setCount({
          active: (runtimeTotal > 0
            ? data.runtime_alive || 0
            : sessions.filter((t) => t.is_alive || t.viewport_status === 'running').length) + shellActive,
          total: (runtimeTotal > 0 ? runtimeTotal : sessions.length) + shellTotal,
          shellActive,
          shellTotal,
        })
      })()
        .catch(() => {
          // count hook는 에러를 UI로 노출하지 않음
        })
        .finally(() => {
          inFlightRef.current = null
        })
      inFlightRef.current = run
      await run
    }

    const schedule = (): void => {
      if (cancelled) return
      timer = setTimeout(() => {
        void fetchCount().finally(() => {
          schedule()
        })
      }, pollInterval)
    }

    void fetchCount()
    schedule()

    return () => {
      cancelled = true
      if (timer) {
        clearTimeout(timer)
      }
    }
  }, [pageVisible])

  return count
}

export default useTerminalManager
