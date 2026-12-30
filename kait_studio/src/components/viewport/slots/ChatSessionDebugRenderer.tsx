import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import { AlertTriangle, Bug, Copy, Loader2, RefreshCw, ShieldAlert } from 'lucide-react'

import apiClient from '../../../api/client'
import useStore from '../../../stores/useStore'
import type { ViewportInstance } from '../../../stores/viewportStore'
import { getSessionRuntimeStatus } from '../../chat/utils/streaming/persistence'

interface ChatSessionDebugRendererProps {
  instance: ViewportInstance
}

interface ChatSessionDebugState {
  debug_target_chat_session_id?: unknown
  debug_target_chat_session_key?: unknown
  debug_target_viewport_id?: unknown
  debug_target_title?: unknown
  relation_kind?: unknown
  parent_chat_session_id?: unknown
  source_opened_from?: unknown
  source_execution_id?: unknown
  source_ticket_id?: unknown
  [key: string]: unknown
}

interface DebugPayload {
  identity: Record<string, unknown>
  viewport: Record<string, unknown>
  frontend: Record<string, unknown>
  runtime: unknown
  workers: unknown
  history: unknown
  tokenLedger: unknown
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function normalizeImplicitSessionKey(value: unknown): string {
  const key = normalizeText(value)
  if (!key || key === 'default' || key.startsWith('draft-')) return ''
  return key
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null
}

function toJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch (error) {
    return JSON.stringify({ error: error instanceof Error ? error.message : 'Unable to serialize debug payload' }, null, 2)
  }
}

function RawSection({ title, value }: { title: string; value: unknown }) {
  const [open, setOpen] = useState(true)
  const json = useMemo(() => toJson(value), [value])
  const handleCopy = useCallback(() => {
    if (typeof navigator === 'undefined' || !navigator.clipboard) return
    void navigator.clipboard.writeText(json)
  }, [json])

  return (
    <section className="border-t border-ide-border/60">
      <div className="flex items-center justify-between gap-2 px-4 py-2">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          className="font-mono text-[11px] font-semibold uppercase tracking-[0.12em] text-ide-muted hover:text-ide-text"
        >
          {open ? '▾' : '▸'} {title}
        </button>
        <button
          type="button"
          onClick={handleCopy}
          className="btn-icon-sm"
          aria-label={`Copy ${title} JSON`}
          title={`Copy ${title} JSON`}
        >
          <Copy size={13} />
        </button>
      </div>
      {open ? (
        <pre className="max-h-[360px] overflow-auto border-t border-ide-border/40 px-4 py-3 font-mono text-[11px] leading-relaxed">
          {json}
        </pre>
      ) : null}
    </section>
  )
}

function ChatSessionDebugRenderer({ instance }: ChatSessionDebugRendererProps) {
  const state = (instance.state || {}) as ChatSessionDebugState
  const targetSessionId = normalizeText(state.debug_target_chat_session_id)
  const targetViewportId = normalizeText(state.debug_target_viewport_id)
  const targetTitle = normalizeText(state.debug_target_title)
  const auth = useStore((store) => (store as any).auth)
  const chatSubscriptions = useStore((store) => ((store as any).chatSubscriptions || {}) as Record<string, unknown>)
  const chatSubscriptionOrder = useStore((store) => ((store as any).chatSubscriptionOrder || []) as string[])
  const activeSessionKey = useStore((store) => ((store as any).activeSessionKey || '') as string)
  const selectedSessionId = useStore((store) => ((store as any).sessionId || '') as string)
  const updateViewportState = useStore((store) => store.updateViewportState)
  const targetViewport = useStore((store) => store.viewportInstances.find((viewport) => viewport.id === targetViewportId) || null)
  const canDebug = Boolean(auth?.user?.is_admin === true || import.meta.env.DEV)
  const activeSubscription = useMemo(() => {
    const key = normalizeText(activeSessionKey)
    return key ? asRecord(chatSubscriptions[key]) : null
  }, [activeSessionKey, chatSubscriptions])
  const effectiveTargetSessionId = targetSessionId
    || normalizeText(selectedSessionId)
    || normalizeText(activeSubscription?.sessionId)
    || normalizeImplicitSessionKey(activeSessionKey)
  const targetSessionKey = normalizeText(state.debug_target_chat_session_key)
    || normalizeText(activeSubscription?.sessionKey)
    || normalizeImplicitSessionKey(activeSessionKey)
    || effectiveTargetSessionId
  const effectiveTargetTitle = targetTitle
    || normalizeText(activeSubscription?.sessionName)
    || effectiveTargetSessionId
    || 'chat session'

  const [payload, setPayload] = useState<DebugPayload | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [nonce, setNonce] = useState(0)

  const refresh = useCallback(() => setNonce((value) => value + 1), [])

  useEffect(() => {
    if (targetSessionId || !effectiveTargetSessionId) return
    updateViewportState(instance.id, {
      slot_kind: 'chat_session_debug',
      debug_target_chat_session_id: effectiveTargetSessionId,
      debug_target_chat_session_key: targetSessionKey || effectiveTargetSessionId,
      debug_target_title: effectiveTargetTitle,
      relation_kind: normalizeText(state.relation_kind) || 'parent',
      source_opened_from: normalizeText(state.source_opened_from) || 'renderer_fallback',
    })
  }, [
    effectiveTargetSessionId,
    effectiveTargetTitle,
    instance.id,
    state.relation_kind,
    state.source_opened_from,
    targetSessionId,
    targetSessionKey,
    updateViewportState,
  ])

  useEffect(() => {
    if (!effectiveTargetSessionId || !canDebug) {
      setPayload(null)
      return
    }

    const controller = new AbortController()
    setLoading(true)
    setError(null)

    Promise.allSettled([
      getSessionRuntimeStatus(effectiveTargetSessionId),
      apiClient.getSessionWorkerActivity(effectiveTargetSessionId, { limit: 20, signal: controller.signal }),
      apiClient.getSessionHistory(effectiveTargetSessionId, controller.signal),
      apiClient.getSessionTokenLedger(effectiveTargetSessionId, 200, controller.signal),
    ])
      .then(([runtimeResult, workersResult, historyResult, tokenLedgerResult]) => {
        if (controller.signal.aborted) return
        const nextPayload: DebugPayload = {
          identity: {
            debug_target_chat_session_id: effectiveTargetSessionId,
            debug_target_chat_session_key: targetSessionKey,
            debug_target_viewport_id: targetViewportId || null,
            debug_target_title: effectiveTargetTitle,
            relation_kind: normalizeText(state.relation_kind) || null,
            parent_chat_session_id: normalizeText(state.parent_chat_session_id) || null,
            source_opened_from: normalizeText(state.source_opened_from) || null,
            source_execution_id: normalizeText(state.source_execution_id) || null,
            source_ticket_id: normalizeText(state.source_ticket_id) || null,
          },
          viewport: {
            debug_instance: instance,
            target_viewport: targetViewport,
            raw_debug_state: state,
          },
          frontend: {
            activeSessionKey,
            selectedSessionId,
            chatSubscriptions,
            chatSubscriptionOrder,
          },
          runtime: runtimeResult.status === 'fulfilled' ? runtimeResult.value : { error: String(runtimeResult.reason) },
          workers: workersResult.status === 'fulfilled' ? workersResult.value : { error: String(workersResult.reason) },
          history: historyResult.status === 'fulfilled' ? historyResult.value : { error: String(historyResult.reason) },
          tokenLedger: tokenLedgerResult.status === 'fulfilled' ? tokenLedgerResult.value : { error: String(tokenLedgerResult.reason) },
        }
        setPayload(nextPayload)
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : 'Failed to load chat session debug payload')
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })

    return () => controller.abort()
  }, [
    activeSessionKey,
    canDebug,
    chatSubscriptionOrder,
    chatSubscriptions,
    effectiveTargetSessionId,
    effectiveTargetTitle,
    instance,
    nonce,
    selectedSessionId,
    state,
    targetSessionKey,
    targetViewport,
    targetViewportId,
  ])

  if (!canDebug) {
    return (
      <div className="flex h-full items-center justify-center bg-ide-bg p-6 text-ide-muted">
        <div className="max-w-md rounded-2xl border border-status-warning/35 bg-status-warning/10 p-5 text-sm">
          <div className="mb-2 flex items-center gap-2 font-semibold text-status-warning">
            <ShieldAlert size={16} /> Admin debug surface
          </div>
          <p>This hidden viewport slot is available only to admin users or development builds.</p>
        </div>
      </div>
    )
  }

  if (!effectiveTargetSessionId) {
    return (
      <div className="flex h-full items-center justify-center bg-ide-bg p-6 text-ide-muted">
        <div className="max-w-md rounded-2xl border border-status-warning/35 bg-status-warning/10 p-5 text-sm">
          <div className="mb-2 flex items-center gap-2 font-semibold text-status-warning">
            <AlertTriangle size={16} /> No active chat session to debug
          </div>
          <p>Open a chat session first, then create this debug viewport again.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 w-full flex-col bg-ide-bg text-ide-text" data-chat-session-debug-viewport="true">
      <header className="shrink-0 border-b border-ide-border/70 bg-panel-bg/85 px-4 py-3 backdrop-blur-sm">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <Bug size={15} className="text-status-warning" />
              <h2 className="truncate font-mono text-sm font-semibold text-ide-text">Debug · {effectiveTargetTitle}</h2>
              <span className="rounded-full border border-status-warning/35 bg-status-warning/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] text-status-warning">admin</span>
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-ide-muted">
              <span>target {effectiveTargetSessionId.slice(0, 8)}</span>
              {targetViewportId ? <span>viewport {targetViewportId.slice(0, 8)}</span> : null}
              {loading ? <span>loading</span> : null}
            </div>
          </div>
          <button type="button" onClick={refresh} className="btn-icon-sm" aria-label="Refresh debug payload" title="Refresh debug payload">
            {loading ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          </button>
        </div>
      </header>

      {error ? (
        <div className="m-4 rounded-2xl border border-status-error/30 bg-status-error/10 p-4 text-sm text-status-error">
          {error}
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto">
        {payload ? (
          <>
            <RawSection title="identity" value={payload.identity} />
            <RawSection title="viewport" value={payload.viewport} />
            <RawSection title="frontend projection" value={payload.frontend} />
            <RawSection title="backend runtime" value={payload.runtime} />
            <RawSection title="worker activity" value={payload.workers} />
            <RawSection title="history" value={payload.history} />
            <RawSection title="token ledger" value={payload.tokenLedger} />
          </>
        ) : (
          <div className="flex h-full items-center justify-center gap-2 font-mono text-sm text-ide-muted">
            <Loader2 size={16} className="animate-spin" /> Loading debug payload
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(ChatSessionDebugRenderer)
