import { memo, useMemo, useState, type ReactNode } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Info,
  Link,
  PauseCircle,
} from 'lucide-react'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { requestChatInputFocus } from '../../utils/chatInputFocus'
import { copyTextToClipboard } from '../../../../utils/clipboard'

import { useTranslation } from '../../../../locales'
import { isRequestByteBudgetReason, resolveInterruptedReasonUx } from '../../core/helpers/interruptedReasonUx'

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  return trimmed.length > 0 ? trimmed : null
}

function firstText(...values: unknown[]): string | null {
  for (const value of values) {
    const text = toText(value)
    if (text) return text
  }
  return null
}

function firstNumber(...values: unknown[]): number | null {
  for (const value of values) {
    if (typeof value === 'number' && Number.isFinite(value)) return value
    if (typeof value === 'string' && value.trim() && Number.isFinite(Number(value))) return Number(value)
  }
  return null
}

function toPrettyJson(value: unknown): string | null {
  if (value === undefined || value === null) return null
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null
    try {
      return JSON.stringify(JSON.parse(trimmed) as unknown, null, 2)
    } catch {
      return trimmed
    }
  }
  if (!isRecord(value) && !Array.isArray(value)) return null
  return JSON.stringify(value, null, 2)
}

function resolveSeverityIcon(severity: string): ReactNode {
  if (severity === 'error') return <AlertTriangle size={13} className="text-red-300" />
  if (severity === 'warning') return <PauseCircle size={13} className="text-amber-300" />
  if (severity === 'success') return <CheckCircle2 size={13} className="text-emerald-300" />
  return <Info size={13} className="text-sky-300" />
}

function formatRetryStage(value: unknown): string | null {
  const text = toText(value)
  if (!text) return null
  return text.replace(/_/g, ' ')
}

function normalizeMethod(value: unknown): string | null {
  const text = toText(value)
  if (!text) return null
  return text.toUpperCase()
}

function resolvePayload(block: Record<string, unknown>): unknown {
  return block.result ?? block.response ?? block.data ?? block.content ?? null
}

function getPayloadRecord(payload: unknown): Record<string, unknown> {
  if (isRecord(payload)) return payload
  if (typeof payload === 'string') {
    try {
      const parsed = JSON.parse(payload) as unknown
      if (isRecord(parsed)) return parsed
    } catch {
      return {}
    }
  }
  return {}
}

function resolveGenericSummary(block: Record<string, unknown>, payload: unknown) {
  const payloadRecord = getPayloadRecord(payload)
  const statusCode = firstNumber(
    block.status_code,
    block.statusCode,
    block.code,
    payloadRecord.status_code,
    payloadRecord.statusCode,
    payloadRecord.code
  )
  const statusText = firstText(block.status, block.response_status, payloadRecord.status, payloadRecord.response_status)
  const method = normalizeMethod(block.method ?? payloadRecord.method)
  const url = firstText(block.url, block.endpoint, payloadRecord.url, payloadRecord.endpoint)
  const message = firstText(block.message, payloadRecord.message, payloadRecord.error, payloadRecord.detail)
  const severity = statusCode !== null
    ? (statusCode >= 400 ? 'error' : 'success')
    : (statusText && /error|fail|timeout|cancel/i.test(statusText) ? 'error' : 'info')
  const headline = [method, url].filter(Boolean).join(' ') || statusText || (statusCode ? `HTTP ${statusCode}` : 'API response')
  return { statusCode, statusText, method, url, message, severity, headline }
}

const DefaultStyle = ({ block }: { block: any }) => {
  const { t } = useTranslation()
  const isInterrupted = block?.variant === 'pipeline_interrupted'
  const [expanded, setExpanded] = useState(false)
  const [copied, setCopied] = useState(false)
  const reasonPolicy = useMemo(
    () => (isRecord(block?.reason_policy) ? block.reason_policy : {}),
    [block?.reason_policy]
  )
  const payload = useMemo(() => resolvePayload(block || {}), [block])
  const payloadJson = useMemo(() => toPrettyJson(isInterrupted ? (block?.result || reasonPolicy) : payload), [block?.result, isInterrupted, payload, reasonPolicy])

  const interruptedContext = useMemo(
    () => (isInterrupted ? resolveInterruptedReasonUx(block) : null),
    [block, isInterrupted]
  )

  if (!isInterrupted) {
    const summary = resolveGenericSummary(block || {}, payload)
    const hasPayloadDetails = Boolean(payloadJson)
    return (
      <section className="my-1 rounded-lg border border-sky-500/20 bg-sky-500/[0.06] px-3 py-2">
        <div className="flex items-center gap-2">
          <span className="flex h-5 w-5 items-center justify-center rounded bg-sky-500/10 text-sky-300">
            <Link size={13} />
          </span>
          <span className="text-xs font-semibold text-ide-text">API Response</span>
          {summary.statusCode !== null ? (
            <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${summary.statusCode >= 400 ? 'bg-red-500/15 text-red-300' : 'bg-emerald-500/15 text-emerald-300'}`}>
              {summary.statusCode}
            </span>
          ) : summary.statusText ? (
            <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-medium text-sky-300">
              {summary.statusText}
            </span>
          ) : null}
        </div>

        <div className="mt-1 text-[11px] text-ide-muted break-words">
          {summary.headline}
        </div>

        {summary.message ? (
          <div className="mt-1 text-[11px] break-words">
            {summary.message}
          </div>
        ) : null}

        {hasPayloadDetails ? (
          <>
            <button
              onClick={() => setExpanded((prev) => !prev)}
              className="mt-2 inline-flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text"
            >
              {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              {expanded ? 'Hide response payload' : 'Inspect response payload'}
            </button>
            {expanded && (
              <pre className="mt-2 max-h-56 overflow-auto rounded border border-ide-border/60 p-2 text-[11px] font-mono text-ide-muted whitespace-pre-wrap break-words">
                {payloadJson}
              </pre>
            )}
          </>
        ) : null}
      </section>
    )
  }

  const severity = String(interruptedContext?.severity || block?.interrupted_severity || 'warning').toLowerCase()
  const localizedByteBudget = interruptedContext?.category === 'error'
    && isRequestByteBudgetReason(interruptedContext.reason)
  const title = localizedByteBudget ? t('chat.message.requestByteBudgetTitle')
    : interruptedContext?.title || toText(block?.title) || 'Pipeline interrupted'
  const message = localizedByteBudget ? t('chat.message.requestByteBudgetMessage') :
    interruptedContext?.message ||
    toText(block?.interrupted_message) ||
    toText(block?.message) ||
    'Execution interrupted.'
  const badge = localizedByteBudget ? t('chat.message.requestByteBudgetBadge')
    : interruptedContext?.badge || toText(block?.interrupted_badge) || 'INTERRUPTED'
  const reason = interruptedContext?.reason || toText(block?.reason)
  const userAction =
    interruptedContext?.userAction ||
    toText(block?.interrupted_user_action) ||
    toText(reasonPolicy.user_action) ||
    'review'
  const openaiResponseId = toText(block?.openai_response_id) || toText(block?.result?.openai_response_id)
  const requestId = toText(block?.request_id) || toText(block?.result?.request_id)
  const responseStatus = toText(block?.response_status) || toText(block?.result?.response_status)

  const responseLifecycleTerminalEventObserved =
    typeof block?.response_lifecycle_terminal_event_observed === 'boolean'
      ? block.response_lifecycle_terminal_event_observed
      : typeof block?.result?.response_lifecycle_terminal_event_observed === 'boolean'
        ? block.result.response_lifecycle_terminal_event_observed
        : typeof block?.terminal_event_observed === 'boolean'
          ? block.terminal_event_observed
          : typeof block?.result?.terminal_event_observed === 'boolean'
            ? block.result.terminal_event_observed
            : null
  const providerErrorEventObserved =
    typeof block?.provider_error_event_observed === 'boolean'
      ? block.provider_error_event_observed
      : typeof block?.result?.provider_error_event_observed === 'boolean'
        ? block.result.provider_error_event_observed
        : null
  const streamEndCause = toText(block?.stream_end_cause) || toText(block?.result?.stream_end_cause)
  const responseStatusLabel =
    providerErrorEventObserved === true || streamEndCause === 'provider_error_event'
      ? 'last response snapshot'
      : 'response_status'
  const retryProvenance = Array.isArray(block?.retry_provenance)
    ? block.retry_provenance
    : Array.isArray(block?.result?.retry_provenance)
      ? block.result.retry_provenance
      : []
  const latestRetry = retryProvenance.length > 0 ? retryProvenance[retryProvenance.length - 1] : null
  const latestRetryStage = formatRetryStage(isRecord(latestRetry) ? latestRetry.stage : null)
  const latestRetryWillRetry = isRecord(latestRetry) ? latestRetry.will_retry : null

  const badgeClass =
    severity === 'error'
      ? 'bg-red-500/15 text-red-300'
      : severity === 'warning'
        ? 'bg-amber-500/15 text-amber-300'
        : 'bg-sky-500/15 text-sky-300'

  const surfaceClass =
    severity === 'error'
      ? 'border-red-500/25 bg-red-500/[0.06]'
      : severity === 'warning'
        ? 'border-amber-500/25 bg-amber-500/[0.06]'
        : 'border-sky-500/25 bg-sky-500/[0.06]'

  const canFocusInput = userAction !== 'none'
  const canCopyReason = Boolean(reason)

  const handleCopyReason = async () => {
    if (!reason) return
    try {
      await copyTextToClipboard(reason)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      setCopied(false)
    }
  }

  return (
    <section className={`my-1 rounded-lg border px-3 py-2 ${surfaceClass}`}>
      <div className="flex items-center gap-2">
        {resolveSeverityIcon(severity)}
        <span className="text-xs font-semibold text-ide-text">{title}</span>
        <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${badgeClass}`}>
          {badge}
        </span>
      </div>

      <div className="mt-1 text-[11px] text-ide-muted">
        {message}
      </div>

      {reason && (
        <div className="mt-1 text-[11px] text-ide-muted">
          reason: <span className="text-ide-text">{reason}</span>
        </div>
      )}

      {(openaiResponseId || requestId || responseStatus || streamEndCause || responseLifecycleTerminalEventObserved !== null || latestRetryStage) && (
        <div className="mt-1 space-y-1 text-[11px] text-ide-muted">
          {openaiResponseId && (
            <div>
              response_id: <span className="text-ide-text">{openaiResponseId}</span>
            </div>
          )}
          {requestId && (
            <div>
              request_id: <span className="text-ide-text">{requestId}</span>
            </div>
          )}
          {responseStatus && (
            <div>
              {responseStatusLabel}: <span className="text-ide-text">{responseStatus}</span>
            </div>
          )}
          {streamEndCause && (
            <div>
              stream end cause: <span className="text-ide-text">{streamEndCause}</span>
            </div>
          )}
          {responseLifecycleTerminalEventObserved !== null && (
            <div>
              response lifecycle terminal event:{' '}
              <span className="text-ide-text">
                {responseLifecycleTerminalEventObserved ? 'observed' : 'not observed'}
              </span>
            </div>
          )}
          {latestRetryStage && (
            <div>
              retry provenance:{' '}
              <span className="text-ide-text">
                {latestRetryStage}
                {latestRetryWillRetry === true ? ' (retry scheduled)' : latestRetryWillRetry === false ? ' (no more retry)' : ''}
              </span>
            </div>
          )}
        </div>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        {canFocusInput && (
          <button
            onClick={() => requestChatInputFocus({ source: 'pipeline_interrupted' })}
            className="rounded border border-ide-border/70 px-2 py-1 text-[11px] text-ide-muted hover:text-ide-text"
          >
            Focus input
          </button>
        )}
        {canCopyReason && (
          <button
            onClick={() => void handleCopyReason()}
            className="inline-flex items-center gap-1 rounded border border-ide-border/70 px-2 py-1 text-[11px] text-ide-muted hover:text-ide-text"
          >
            <Copy size={11} />
            {copied ? 'Copied' : 'Copy reason'}
          </button>
        )}
      </div>

      {(payloadJson || message) && (
        <>
          <button
            onClick={() => setExpanded((prev) => !prev)}
            className="mt-2 inline-flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text"
          >
            {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {expanded ? 'Hide details' : 'Show details'}
          </button>

          {expanded && (
            <div className="mt-2 space-y-2">
              <div className="rounded border border-ide-border/70 px-2 py-1.5">
                <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">Message</div>
                <MarkdownRenderer content={message} className="text-[11px]" />
              </div>
              {payloadJson && (
                <details className="rounded border border-ide-border/70 p-2" open>
                  <summary className="cursor-pointer text-[11px] text-ide-muted">Structured payload</summary>
                  <pre className="mt-1 max-h-56 overflow-auto text-[11px] font-mono text-ide-text whitespace-pre-wrap break-words">
                    {payloadJson}
                  </pre>
                </details>
              )}
            </div>
          )}
        </>
      )}
    </section>
  )
}

export default memo(DefaultStyle)
