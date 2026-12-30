import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, ExternalLink, Loader2, RefreshCw, ShieldCheck, Terminal, Trash2, Wrench, X } from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../../stores/useStore'
import { useTerminalManager, type RuntimeOrphanTerminalInfo, type TerminalInfo } from '../../../hooks/useTerminalManager'
import { openOrFocusRuntimeTerminalViewport, openOrFocusTerminalViewport } from '../../common/terminal/viewportBridge'
import { applyPreferredViewportTerminalDefaults } from '../../common/terminal/viewportDefaults'
import type { ViewportInstance } from '../../../types/viewport'
import { useTranslation } from '../../../locales'

interface TerminalManagerRendererProps {
  instance?: ViewportInstance
  isActive?: boolean
}

function formatLastActivity(value?: number | null): string {
  if (!value) return '-'
  const millis = value > 1_000_000_000_000 ? value : value * 1000
  const date = new Date(millis)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString()
}

function TerminalManagerRenderer(_props: TerminalManagerRendererProps) {
  const { t } = useTranslation()
  const [pendingKey, setPendingKey] = useState<string | null>(null)

  const {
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
    closeTerminal,
    closeAllTerminals,
    closeRuntimeTerminal,
    closeAllRuntimeOrphans,
    closeShellCommand,
    closeAllShellCommands,
    refresh,
  } = useTerminalManager({ expanded: true })

  const {
    viewportPanelOpen,
    toggleViewportPanel,
    viewportInstances,
    createViewportInstance,
    updateViewportSession,
    updateViewportState,
    activateViewport,
  } = useStore((state) => ({
    viewportPanelOpen: state.viewportPanelOpen,
    toggleViewportPanel: state.toggleViewportPanel,
    viewportInstances: state.viewportInstances,
    createViewportInstance: state.createViewportInstance,
    updateViewportSession: state.updateViewportSession,
    updateViewportState: state.updateViewportState,
    activateViewport: state.activateViewport,
  }), shallow)

  const terminalActiveCount = runtimeTotal > 0 ? runtimeAlive : activeCount
  const terminalTotalCount = runtimeTotal > 0 ? runtimeTotal : totalCount
  const managerActiveCount = terminalActiveCount + shellCommandRunning
  const managerTotalCount = terminalTotalCount + shellCommandTotal

  useEffect(() => {
    const instanceId = _props.instance?.id
    if (!instanceId) return

    const baseTitle = t('terminalManager.title')
    const nextTitle = managerTotalCount > 0
      ? `${baseTitle} · ${managerActiveCount}/${managerTotalCount}`
      : baseTitle
    const currentTitle = typeof _props.instance?.state?.title === 'string'
      ? _props.instance.state.title
      : null

    if (currentTitle === nextTitle) return
    updateViewportState(instanceId, { title: nextTitle })
  }, [
    _props.instance?.id,
    _props.instance?.state?.title,
    managerActiveCount,
    managerTotalCount,
    t,
    updateViewportState,
  ])

  const ensureViewportPanelOpen = useCallback(() => {
    if (!viewportPanelOpen) {
      toggleViewportPanel()
    }
  }, [toggleViewportPanel, viewportPanelOpen])

  const runPending = useCallback(async (key: string, task: () => Promise<unknown>): Promise<void> => {
    setPendingKey(key)
    try {
      await task()
    } finally {
      setPendingKey(null)
    }
  }, [])

  const openViewportTerminal = useCallback((terminal: TerminalInfo) => {
    openOrFocusTerminalViewport(terminal, {
      viewportInstances,
      createViewportInstance,
      updateViewportSession,
      updateViewportState,
      activateViewport,
      ensureViewportPanelOpen,
    })
  }, [
    activateViewport,
    createViewportInstance,
    ensureViewportPanelOpen,
    updateViewportSession,
    updateViewportState,
    viewportInstances,
  ])

  const openRuntimeTerminal = useCallback((terminal: RuntimeOrphanTerminalInfo) => {
    openOrFocusRuntimeTerminalViewport(terminal, {
      viewportInstances,
      createViewportInstance,
      updateViewportSession,
      updateViewportState,
      activateViewport,
      ensureViewportPanelOpen,
    })
  }, [
    activateViewport,
    createViewportInstance,
    ensureViewportPanelOpen,
    updateViewportSession,
    updateViewportState,
    viewportInstances,
  ])

  const createNewTerminal = useCallback(() => {
    const newInstanceId = createViewportInstance(
      'terminal',
      applyPreferredViewportTerminalDefaults({ ansi_mode: 'raw' }),
      null
    )
    if (!newInstanceId) return
    activateViewport(newInstanceId)
    ensureViewportPanelOpen()
  }, [activateViewport, createViewportInstance, ensureViewportPanelOpen])

  const runtimeOrphans = useMemo(
    () => orphanRuntimeTerminals.filter((item) => Boolean(item.terminal_id)),
    [orphanRuntimeTerminals]
  )
  const activeShellCommands = useMemo(
    () => shellCommands.filter((item) => !item.lease_stale),
    [shellCommands]
  )

  return (
    <div className="h-full w-full overflow-auto bg-ide-bg p-4">
      <div className="mx-auto flex max-w-7xl flex-col gap-4">
        <div className="rounded-lg border border-ide-border bg-ide-panel p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="flex items-center gap-2 text-base font-semibold text-ide-text">
                <Terminal size={16} />
                {t('terminalManager.title')}
              </h2>
              <p className="mt-1 text-xs text-ide-muted">
                {t('terminalManager.description')}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={createNewTerminal}
                className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-3 py-1.5 text-xs text-ide-text hover:bg-ide-active"
              >
                <Terminal size={12} />
                {t('terminalManager.actions.newTerminal')}
              </button>
              <button
                type="button"
                onClick={() => void runPending('refresh', () => refresh())}
                disabled={loading || pendingKey === 'refresh'}
                className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-3 py-1.5 text-xs text-ide-text hover:bg-ide-active disabled:cursor-not-allowed disabled:opacity-50"
              >
                {loading || pendingKey === 'refresh' ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                {t('terminalManager.actions.refresh')}
              </button>
            </div>
          </div>
          {error && (
            <div className="mt-3 rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-3 py-2 text-xs text-[color:var(--status-danger-text)]">
              {error}
            </div>
          )}
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3 xl:grid-cols-5">
          <div className="rounded-lg border border-ide-border bg-ide-panel p-3">
            <div className="text-[11px] text-ide-muted">{t('terminalManager.metrics.viewportSessions')}</div>
            <div className="mt-1 font-mono text-lg text-ide-text">{activeCount}/{totalCount}</div>
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-panel p-3">
            <div className="text-[11px] text-ide-muted">{t('terminalManager.metrics.runtimePool')}</div>
            <div className="mt-1 font-mono text-lg text-ide-text">{runtimeAlive}/{runtimeTotal}</div>
          </div>
          <div className="rounded-lg border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] p-3">
            <div className="text-[11px] text-[color:var(--status-warning-text-muted)]">{t('terminalManager.metrics.detachedRuntime')}</div>
            <div className="mt-1 font-mono text-lg text-[color:var(--status-warning-text)]">{orphanRuntimeCount}</div>
          </div>
          <div className={clsx(
            'rounded-lg border p-3',
            shellCommandStale > 0
              ? 'border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)]'
              : 'border-ide-border bg-ide-panel'
          )}>
            <div className={clsx('text-[11px]', shellCommandStale > 0 ? 'text-[color:var(--status-warning-text-muted)]' : 'text-ide-muted')}>
              {t('terminalManager.metrics.shellRunners')}
            </div>
            <div className={clsx('mt-1 font-mono text-lg', shellCommandStale > 0 ? 'text-[color:var(--status-warning-text)]' : 'text-ide-text')}>
              {shellCommandRunning}/{shellCommandTotal}
            </div>
            {shellCommandStale > 0 ? (
              <div className="mt-0.5 text-[10px] text-[color:var(--status-warning-text-muted)]">
                {t('terminalManager.shellCommands.staleCount', { count: shellCommandStale })}
              </div>
            ) : null}
          </div>
          <div className="rounded-lg border border-ide-border bg-ide-panel p-3">
            <div className="text-[11px] text-ide-muted">{t('terminalManager.metrics.polling')}</div>
            <div className="mt-1 font-mono text-sm text-ide-text">{t('terminalManager.metrics.pollingValue')}</div>
          </div>
        </div>

        <div className="rounded-lg border border-ide-border bg-ide-panel">
          <div className="flex items-center justify-between border-b border-ide-border px-3 py-2">
            <div className="text-sm text-ide-text">{t('terminalManager.viewportLinked.title')}</div>
            <button
              type="button"
              onClick={() => void runPending('close-all-viewport', () => closeAllTerminals(true))}
              disabled={terminals.length === 0 || pendingKey === 'close-all-viewport'}
              className="inline-flex items-center gap-1 rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-xs text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {pendingKey === 'close-all-viewport' ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
              {t('terminalManager.viewportLinked.closeAll')}
            </button>
          </div>
          <div className="max-h-80 overflow-auto">
            {terminals.length === 0 ? (
              <div className="px-3 py-8 text-center text-xs text-ide-muted">
                {t('terminalManager.viewportLinked.empty')}
              </div>
            ) : (
              terminals.map((terminal) => {
                const rowKey = terminal.session_id
                const terminalRuntimeId = terminal.terminal_id || null
                const runtimeKillKey = terminalRuntimeId ? `kill-${terminalRuntimeId}` : null
                const running = Boolean(terminal.is_alive || terminal.viewport_status === 'running')
                return (
                  <div key={rowKey} className="flex items-center justify-between border-b border-ide-border/50 px-3 py-2 last:border-b-0">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-xs">
                        <span className={clsx('h-2 w-2 rounded-full', running ? 'bg-green-400' : 'bg-ide-muted')} />
                        <span className="font-mono text-ide-text">{terminal.session_id.slice(0, 8)}</span>
                        <span className="text-ide-muted">{terminal.shell || 'shell'}</span>
                      </div>
                      <div className="mt-0.5 text-[11px] text-ide-muted">
                        {terminal.runtime_status || terminal.viewport_status}
                        <span className="mx-1">•</span>
                        {terminal.cwd || '~'}
                        <span className="mx-1">•</span>
                        {t('terminalManager.lastActivity', { time: formatLastActivity(terminal.last_activity) })}
                      </div>
                    </div>
                    <div className="ml-3 flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => openViewportTerminal(terminal)}
                        className="inline-flex items-center gap-1 rounded border border-ide-border bg-ide-hover px-2 py-1 text-[11px] text-ide-text hover:bg-ide-active"
                      >
                        <ExternalLink size={11} />
                        {t('terminalManager.actions.open')}
                      </button>
                      {terminalRuntimeId && runtimeKillKey ? (
                        <button
                          type="button"
                          onClick={() => void runPending(runtimeKillKey, () => closeRuntimeTerminal(terminalRuntimeId, true))}
                          disabled={pendingKey === runtimeKillKey}
                          className="inline-flex items-center gap-1 rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-[11px] text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
                        >
                          {pendingKey === runtimeKillKey
                            ? <Loader2 size={11} className="animate-spin" />
                            : t('terminalManager.actions.kill')}
                        </button>
                      ) : null}
                      <button
                        type="button"
                        onClick={() => void runPending(`close-${rowKey}`, () => closeTerminal(rowKey, true))}
                        disabled={pendingKey === `close-${rowKey}`}
                        title={t('terminalManager.actions.close')}
                        aria-label={t('terminalManager.actions.close')}
                        className="rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-[11px] text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {pendingKey === `close-${rowKey}` ? <Loader2 size={11} className="animate-spin" /> : <X size={11} />}
                      </button>
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>

        <div className="rounded-lg border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)]">
          <div className="flex items-center justify-between border-b border-[color:var(--status-warning-border)] px-3 py-2">
            <div className="flex items-center gap-2 text-sm text-[color:var(--status-warning-text)]">
              <AlertTriangle size={14} />
              {t('terminalManager.detachedRuntime.title')}
            </div>
            <button
              type="button"
              onClick={() => void runPending('close-all-orphan', () => closeAllRuntimeOrphans(true))}
              disabled={runtimeOrphans.length === 0 || pendingKey === 'close-all-orphan'}
              className="inline-flex items-center gap-1 rounded border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-2 py-1 text-xs text-[color:var(--status-warning-text)] hover:bg-[color:var(--status-warning-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {pendingKey === 'close-all-orphan' ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
              {t('terminalManager.detachedRuntime.cleanupAll')}
            </button>
          </div>
          <div className="max-h-72 overflow-auto">
            {runtimeOrphans.length === 0 ? (
              <div className="px-3 py-8 text-center text-xs text-[color:var(--status-warning-text-muted)]">
                {t('terminalManager.detachedRuntime.empty')}
              </div>
            ) : (
              runtimeOrphans.map((terminal) => {
                const rowKey = `orphan-${terminal.terminal_id}`
                return (
                  <div key={rowKey} className="flex items-center justify-between border-b border-[color:var(--status-warning-border)] px-3 py-2 last:border-b-0">
                    <div className="min-w-0">
                      <div className="text-xs font-mono text-[color:var(--status-warning-text)]">{terminal.terminal_id.slice(0, 8)}</div>
                      <div className="mt-0.5 text-[11px] text-[color:var(--status-warning-text-muted)]">
                        {terminal.runtime_status || 'unknown'}
                        <span className="mx-1">•</span>
                        {terminal.shell || 'shell'}
                        <span className="mx-1">•</span>
                        {t('terminalManager.lastActivity', { time: formatLastActivity(terminal.last_activity) })}
                      </div>
                    </div>
                    <div className="ml-3 flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => openRuntimeTerminal(terminal)}
                        className="inline-flex items-center gap-1 rounded border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-2 py-1 text-[11px] text-[color:var(--status-warning-text)] hover:bg-[color:var(--status-warning-surface-hover)]"
                      >
                        <ExternalLink size={11} />
                        {t('terminalManager.actions.open')}
                      </button>
                      <button
                        type="button"
                        onClick={() => void runPending(rowKey, () => closeRuntimeTerminal(terminal.terminal_id, true))}
                        disabled={pendingKey === rowKey}
                        className="rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-[11px] text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {pendingKey === rowKey
                          ? <Loader2 size={11} className="animate-spin" />
                          : t('terminalManager.actions.kill')}
                      </button>
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>

        <div className="rounded-lg border border-ide-border bg-ide-panel">
          <div className="flex items-center justify-between border-b border-ide-border px-3 py-2">
            <div className="text-sm text-ide-text">{t('terminalManager.shellCommands.title')}</div>
            <button
              type="button"
              onClick={() => void runPending('close-all-shell', () => closeAllShellCommands(true))}
              disabled={activeShellCommands.length === 0 || pendingKey === 'close-all-shell'}
              className="inline-flex items-center gap-1 rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-xs text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {pendingKey === 'close-all-shell' ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
              {t('terminalManager.shellCommands.closeAll')}
            </button>
          </div>
          <div className="max-h-72 overflow-auto">
            {shellCommands.length === 0 ? (
              <div className="px-3 py-8 text-center text-xs text-ide-muted">
                {t('terminalManager.shellCommands.empty')}
              </div>
            ) : (
              shellCommands.map((command) => {
                const rowKey = `shell-${command.command_id}`
                const pending = pendingKey === rowKey
                const commandText = (command.command_text || '').split(/\r?\n/).find(Boolean)?.trim() || t('terminalManager.shellCommands.commandFallback')
                const stale = Boolean(command.lease_stale)
                return (
                  <div key={rowKey} className="flex items-center justify-between border-b border-ide-border/50 px-3 py-2 last:border-b-0">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 text-xs">
                        <span className={clsx('h-2 w-2 rounded-full', stale ? 'bg-amber-400' : 'bg-green-400')} />
                        <span className="font-mono text-ide-text">{command.command_id.slice(0, 8)}</span>
                        <span className={stale ? 'text-amber-300' : 'text-emerald-300'}>
                          {command.effective_status}
                        </span>
                      </div>
                      <div className="mt-0.5 truncate text-[11px] text-ide-text" title={commandText}>
                        {commandText}
                      </div>
                      <div className="mt-0.5 text-[11px] text-ide-muted">
                        {command.cwd || '~'}
                        <span className="mx-1">•</span>
                        {t('terminalManager.lastActivity', { time: formatLastActivity(command.last_activity) })}
                        {stale ? (
                          <>
                            <span className="mx-1">•</span>
                            <span className="text-amber-300">{t('terminalManager.shellCommands.staleLease')}</span>
                          </>
                        ) : null}
                      </div>
                    </div>
                    <div className="ml-3 flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => void runPending(rowKey, () => closeShellCommand(command.command_id, true))}
                        disabled={pending || stale}
                        className="inline-flex items-center gap-1 rounded border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-2 py-1 text-[11px] text-[color:var(--status-danger-text)] hover:bg-[color:var(--status-danger-surface-hover)] disabled:cursor-not-allowed disabled:opacity-60"
                      >
                        {pending
                          ? <Loader2 size={11} className="animate-spin" />
                          : t('terminalManager.actions.kill')}
                      </button>
                    </div>
                  </div>
                )
              })
            )}
          </div>
        </div>

        <div className="rounded-lg border border-[color:var(--status-info-border)] bg-[color:var(--status-info-surface)] p-3">
          <div className="mb-2 flex items-center gap-2 text-sm text-[color:var(--status-info-text)]">
            <ShieldCheck size={14} />
            {t('terminalManager.externalBridge.title')}
          </div>
          <div className="space-y-1 text-xs text-[color:var(--status-info-text-muted)]">
            <div className="flex items-center gap-2">
              <Wrench size={12} />
              {t('terminalManager.externalBridge.line1')}
            </div>
            <div className="flex items-center gap-2">
              <Wrench size={12} />
              {t('terminalManager.externalBridge.line2')}
            </div>
            <div className="flex items-center gap-2">
              <Wrench size={12} />
              {t('terminalManager.externalBridge.docLabel')} <code>docs/terminal_external_console_bridge.md</code>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

export default memo(TerminalManagerRenderer)
