import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { AlertCircle, Check, ChevronDown, Send, Sparkles, Square } from 'lucide-react'

import { AttachmentRowChips } from '../../common/binding/AttachmentRowChips'
import { useBinding } from '../../../hooks/useBinding'
import {
  buildTerminalAttachmentRows,
  buildTerminalViewportContextEnvelope,
  prepareGeneratedTerminalInput,
  type TerminalRuntimeSnapshot,
} from './terminalContextAuthoring'

interface TerminalBindingBarProps {
  instanceId?: string | null
  snapshot: TerminalRuntimeSnapshot
  onSendGeneratedInput: (input: string) => void
}

type TerminalBindingMode = 'ask' | 'send'

export function TerminalBindingBar({ instanceId, snapshot, onSendGeneratedInput }: TerminalBindingBarProps) {
  const [intent, setIntent] = useState('')
  const [mode, setMode] = useState<TerminalBindingMode>('ask')
  const [disabledAttachmentIds, setDisabledAttachmentIds] = useState<string[]>([])
  const [collapsed, setCollapsed] = useState(true)
  const [detailsCollapsed, setDetailsCollapsed] = useState(true)
  const sessionKeyRef = useRef(`${instanceId || 'terminal'}:${snapshot.sessionId || 'terminal'}`)

  const { fill, stop, reset, isLoading, bindingState } = useBinding()

  useEffect(() => {
    const nextKey = `${instanceId || 'terminal'}:${snapshot.sessionId || 'terminal'}`
    if (sessionKeyRef.current === nextKey) return
    sessionKeyRef.current = nextKey
    setIntent('')
    setMode('ask')
    setDisabledAttachmentIds([])
    setCollapsed(true)
    setDetailsCollapsed(true)
    reset()
  }, [instanceId, reset, snapshot.sessionId])

  const attachmentRows = useMemo(() => buildTerminalAttachmentRows({
    snapshot,
    disabledAttachmentIds,
  }), [snapshot, disabledAttachmentIds])

  const enabledAttachmentCount = useMemo(
    () => attachmentRows.filter((row) => row.enabled).length,
    [attachmentRows]
  )

  const enabledAttachmentSummary = useMemo(() => {
    const enabledRows = attachmentRows.filter((row) => row.enabled)
    if (enabledRows.length === 0) return 'live sources off'

    const labels: string[] = []
    if (enabledRows.some((row) => row.source_kind === 'terminal_snapshot')) {
      labels.push('snapshot')
    }
    if (enabledRows.some((row) => row.source_kind === 'terminal_recent_output')) {
      labels.push('recent output')
    }

    return labels.join(' + ')
  }, [attachmentRows])

  const canSubmit = ((!intent.trim() && enabledAttachmentCount === 0) || isLoading) === false
  const resultPayload = bindingState.result?.payload || ''
  const hasResultPayload = resultPayload.trim().length > 0
  const showDetails = (isLoading || Boolean(bindingState.error) || hasResultPayload) && !detailsCollapsed

  const collapsedSummary = useMemo(() => {
    const parts = [enabledAttachmentSummary]
    if (mode !== 'ask') parts.push(mode)
    if (snapshot.status) parts.push(snapshot.status)
    return parts.join(' · ')
  }, [enabledAttachmentSummary, mode, snapshot.status])

  const statusLabel = useMemo(() => {
    if (isLoading) return 'Generating…'
    if (bindingState.error) return 'Error'
    if (hasResultPayload) return mode === 'ask' ? 'Response ready' : 'Input ready'
    return null
  }, [bindingState.error, hasResultPayload, isLoading, mode])

  const statusClassName = useMemo(() => {
    if (isLoading) {
      return 'border-amber-500/20 bg-amber-500/10 text-amber-200'
    }
    if (bindingState.error) {
      return 'border-red-500/20 bg-red-500/10 text-red-200'
    }
    if (hasResultPayload) {
      return 'border-emerald-500/20 bg-emerald-500/10 text-emerald-200'
    }
    return ''
  }, [bindingState.error, hasResultPayload, isLoading])

  const handleToggleAttachmentRow = useCallback((attachmentId: string) => {
    setDisabledAttachmentIds((prev) => prev.includes(attachmentId)
      ? prev.filter((id) => id !== attachmentId)
      : [...prev, attachmentId])
  }, [])

  const handleSubmit = useCallback(async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (!canSubmit) return

    const draftRows = buildTerminalAttachmentRows({
      snapshot,
      disabledAttachmentIds,
    })
    const { viewportContext, enabledAttachments } = buildTerminalViewportContextEnvelope({
      instanceId,
      snapshot,
      mode,
      attachmentRows: draftRows,
    })

    const draftIntent = intent
    setIntent('')
    setDetailsCollapsed(true)

    const response = await fill(
      draftIntent,
      viewportContext.viewport.viewport_id || viewportContext.viewport.session_id,
      'terminal',
      undefined,
      undefined,
      {},
      enabledAttachments as any,
      viewportContext,
    )

    if (!response) {
      setIntent(draftIntent)
    }
  }, [canSubmit, disabledAttachmentIds, fill, instanceId, intent, mode, snapshot])

  const handleApply = useCallback(() => {
    const payload = bindingState.result?.payload
    if (!payload || mode !== 'send') return
    onSendGeneratedInput(prepareGeneratedTerminalInput(payload))
  }, [bindingState.result?.payload, mode, onSendGeneratedInput])

  return (
    <div className="border-b border-ide-border">
      <button
        type="button"
        onClick={() => setCollapsed((prev) => !prev)}
        aria-expanded={!collapsed}
        aria-controls={`terminal-binding-panel-${instanceId || 'terminal'}`}
        aria-label="Toggle Terminal AI panel"
        className="flex w-full items-center gap-3 px-3 py-2 text-left transition-colors"
        title={snapshot.cwd || '~'}
      >
        <Sparkles size={14} className="flex-shrink-0 text-ide-accent" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold text-ide-text">Terminal AI</span>
            {statusLabel ? (
              <span className={clsx('inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-medium', statusClassName)}>
                {statusLabel}
              </span>
            ) : null}
          </div>
          <div className="mt-0.5 truncate text-[11px] text-ide-muted">
            {collapsedSummary}
          </div>
        </div>
        <ChevronDown size={14} className={clsx('flex-shrink-0 text-ide-muted transition-transform', !collapsed && 'rotate-180')} />
      </button>

      {!collapsed && (
        <div id={`terminal-binding-panel-${instanceId || 'terminal'}`} className="border-t border-ide-border/70 px-3 pb-3">
          <div className="pt-2">
            <div className="truncate text-[11px] text-ide-muted" title={snapshot.cwd || '~'}>
              {snapshot.cwd || '~'}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ide-muted">
              <span>{snapshot.shell || 'shell'}</span>
              <span>{snapshot.cols}x{snapshot.rows}</span>
              <span>{snapshot.status}</span>
              {snapshot.exitCode !== null ? <span>exit {snapshot.exitCode}</span> : null}
            </div>
          </div>

          <AttachmentRowChips
            rows={attachmentRows}
            onToggle={handleToggleAttachmentRow}
          />

          <div className="mt-2 flex items-center gap-1">
            <button type="button" onClick={() => setMode('ask')} className={clsx('viewport-binding-chip', mode === 'ask' && 'active')}>
              Ask
            </button>
            <button type="button" onClick={() => setMode('send')} className={clsx('viewport-binding-chip', mode === 'send' && 'active')}>
              Send
            </button>
          </div>

          <form onSubmit={handleSubmit} className="mt-2 flex items-end gap-2">
            <textarea
              value={intent}
              onChange={(e) => setIntent(e.target.value)}
              rows={1}
              placeholder={mode === 'ask' ? 'Ask about the current terminal...' : 'Generate terminal input...'}
              className="viewport-binding-input flex-1"
              disabled={isLoading}
            />
            <button
              type={isLoading ? 'button' : 'submit'}
              onClick={isLoading ? stop : undefined}
              disabled={!canSubmit && !isLoading}
              className={clsx('viewport-binding-send', (!canSubmit && !isLoading) && 'opacity-40 cursor-not-allowed')}
              title={isLoading ? 'Stop' : 'Run'}
            >
              {isLoading ? <Square size={12} fill="currentColor" /> : <Send size={13} />}
            </button>
          </form>

          {(isLoading || bindingState.error || hasResultPayload) && (
            <div className="viewport-binding-response mt-2">
              <button
                type="button"
                onClick={() => setDetailsCollapsed((prev) => !prev)}
                aria-expanded={showDetails}
                aria-label="Toggle Terminal AI result details"
                className="viewport-binding-notification w-full"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    {isLoading ? (
                      <Sparkles size={13} className="text-amber-300 animate-pulse flex-shrink-0" />
                    ) : bindingState.error ? (
                      <AlertCircle size={13} className="text-red-300 flex-shrink-0" />
                    ) : (
                      <Check size={13} className="text-emerald-300 flex-shrink-0" />
                    )}
                    <span className="truncate text-xs text-ide-text">
                      {isLoading ? 'Terminal AI generating...' : bindingState.error || (hasResultPayload ? resultPayload.slice(0, 80) : 'Done')}
                    </span>
                  </div>
                  <ChevronDown size={13} className={clsx('text-ide-muted transition-transform', showDetails && 'rotate-180')} />
                </div>
              </button>

              {showDetails && (
                <div className="mt-2 space-y-2 text-xs text-ide-text">
                  {bindingState.error ? (
                    <div className="flex items-center gap-2 text-red-300">
                      <AlertCircle size={14} />
                      <span>{bindingState.error}</span>
                    </div>
                  ) : hasResultPayload ? (
                    <>
                      <pre className="max-h-[220px] overflow-auto whitespace-pre-wrap rounded-md border border-ide-border p-2">{resultPayload}</pre>
                      {mode === 'send' && (
                        <div className="flex justify-end gap-2">
                          <button type="button" onClick={handleApply} className="viewport-binding-action primary">
                            Send to terminal
                          </button>
                          <button type="button" onClick={() => reset()} className="viewport-binding-action">
                            Clear
                          </button>
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="flex items-center gap-2 text-xs text-ide-muted">
                      <Sparkles size={12} className="animate-pulse" />
                      <span>Thinking...</span>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
