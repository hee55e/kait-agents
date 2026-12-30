import { memo, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { AlertCircle, ArrowUpRight, Check, ChevronDown, ChevronRight, Globe2, Loader2 } from 'lucide-react'
import clsx from 'clsx'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { ToolCallFamilyCanvas, ToolCallFamilySignals } from './toolCallVisualGrammar'
import { isHeadOnlyTruncatedProjectionText } from './resultRender'

interface FetchToolBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
  result?: unknown
  [key: string]: unknown
}

interface FetchStyleProps {
  block: FetchToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface FetchViewModel {
  title?: string
  url?: string
  finalUrl?: string
  host?: string
  statusCode?: number
  contentType?: string
  bytes?: number
  summary: string
  detailsMarkdown: string | null
  errorText: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function parseJsonSafely(raw: string): unknown {
  const trimmed = raw.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return raw
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    try {
      const fixed = trimmed.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
      return JSON.parse(fixed) as unknown
    } catch {
      return raw
    }
  }
}

function parsePayload(result: unknown): { payload: Record<string, unknown>; rawText: string | null; envelopeError: string | null } {
  if (typeof result === 'string') {
    const parsed = parseJsonSafely(result)
    if (isRecord(parsed)) {
      const envelopeError = toText(parsed.error_message) || toText(parsed.error)
      if (isRecord(parsed.data)) {
        return { payload: parsed.data, rawText: null, envelopeError }
      }
      if (isRecord(parsed.result)) {
        return { payload: parsed.result, rawText: null, envelopeError }
      }
      return { payload: parsed, rawText: null, envelopeError }
    }
    return { payload: {}, rawText: toText(parsed), envelopeError: null }
  }

  if (isRecord(result)) {
    const envelopeError = toText(result.error_message) || toText(result.error)
    if (isRecord(result.data)) {
      return { payload: result.data, rawText: null, envelopeError }
    }
    if (isRecord(result.result)) {
      return { payload: result.result, rawText: null, envelopeError }
    }
    return { payload: result, rawText: null, envelopeError }
  }

  return { payload: {}, rawText: null, envelopeError: null }
}

function titleCaseFromToolName(toolName?: string): string {
  if (!toolName) return 'Fetch'
  return toolName
    .replace(/[_-]+/g, ' ')
    .trim()
    .split(/\s+/)
    .map((token) => token.charAt(0).toUpperCase() + token.slice(1))
    .join(' ')
}

function detectHost(url?: string): string | undefined {
  if (!url) return undefined
  try {
    return new URL(url).hostname || undefined
  } catch {
    return undefined
  }
}

function looksLikeHtml(text: string): boolean {
  return /<\/?[a-z][\s\S]*>/i.test(text)
}

function isStructuredPayloadText(text: string): boolean {
  const parsed = parseJsonSafely(text)
  return Array.isArray(parsed) || isRecord(parsed)
}

function buildViewModel(toolName: string | undefined, result: unknown): FetchViewModel {
  const { payload, rawText, envelopeError } = parsePayload(result)
  const errorText = envelopeError || toText(payload.error) || null

  const title = toText(payload.title) || toText(payload.page_title) || toText(payload.document_title) || undefined
  const url = toText(payload.url) || toText(payload.requested_url) || toText(payload.source_url) || undefined
  const finalUrl = toText(payload.final_url) || toText(payload.resolved_url) || toText(payload.canonical_url) || undefined
  const statusCode =
    toNumber(payload.status_code) ??
    toNumber(payload.status) ??
    toNumber(payload.http_status) ??
    toNumber(payload.code) ??
    undefined
  const contentType = toText(payload.content_type) || toText(payload.mime_type) || undefined
  const bytes = toNumber(payload.bytes) ?? toNumber(payload.content_length) ?? toNumber(payload.size) ?? undefined
  const host = detectHost(finalUrl || url)

  const body =
    toText(payload.markdown) ||
    toText(payload.content_markdown) ||
    toText(payload.summary) ||
    toText(payload.answer) ||
    toText(payload.text) ||
    toText(payload.content) ||
    toText(payload.html) ||
    (rawText && !isStructuredPayloadText(rawText) ? rawText : null)

  const summarySource = title || host || url || (rawText && !isStructuredPayloadText(rawText) ? rawText : null)
  const summary = summarySource || (rawText ? 'Structured fetch response captured.' : 'Fetch completed')

  let detailsMarkdown: string | null = null
  if (body) {
    if (looksLikeHtml(body)) {
      detailsMarkdown = `\`\`\`html\n${body}\n\`\`\``
    } else {
      detailsMarkdown = body
    }
  } else if (Object.keys(payload).length > 0) {
    const lines: string[] = []
    lines.push('Structured fetch response captured.')
    const keys = Object.keys(payload).slice(0, 8)
    if (keys.length > 0) {
      lines.push('', `Fields: ${keys.join(', ')}`)
    }
    detailsMarkdown = lines.join('\n')
  } else if (rawText && isStructuredPayloadText(rawText)) {
    detailsMarkdown = 'Structured fetch response captured.'
  }

  return {
    title,
    url,
    finalUrl,
    host,
    statusCode,
    contentType,
    bytes,
    summary: summary.slice(0, 200),
    detailsMarkdown,
    errorText,
  }
}

function getStatus(block: FetchToolBlock, hasError: boolean): 'running' | 'done' | 'error' {
  if (hasError || block.status === 'error') return 'error'
  if (block.status === 'running' || (!block.completed && block.status !== 'completed')) return 'running'
  return 'done'
}

function FetchStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: FetchStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded

  const view = useMemo(() => buildViewModel(block.toolName, block.result), [block.toolName, block.result])
  const status = getStatus(block, Boolean(view.errorText))
  const detailsArePreview = Boolean(view.detailsMarkdown && isHeadOnlyTruncatedProjectionText(view.detailsMarkdown))
  const primaryUrl = view.finalUrl || view.url
  const label = titleCaseFromToolName(block.toolName || 'fetch')
  const canExpand = status !== 'running' && Boolean(view.detailsMarkdown)
  const family = 'inspector' as const
  const summarySignals = [
    view.host,
    typeof view.statusCode === 'number' ? String(view.statusCode) : null,
    view.contentType,
    typeof view.bytes === 'number' ? `${view.bytes.toLocaleString()}B` : null,
  ]

  return (
    <div
      className={clsx(
        'relative min-w-0 rounded-md pl-3 pr-1.5 py-1 transition-colors hover:bg-ide-hover/[0.06]',
        status === 'error' ? 'bg-[var(--status-danger-surface)]' : status === 'running' ? 'bg-[var(--status-warning-surface)]' : 'bg-transparent'
      )}
    >
      <span className={clsx(
        'absolute left-0 top-1.5 bottom-1.5 w-px rounded-full',
        status === 'error' ? 'bg-[var(--status-danger-border)]' : status === 'running' ? 'bg-[var(--status-warning-border)]' : 'bg-[var(--status-success-border)]'
      )} />
      <span className={clsx(
        'absolute -left-[2px] top-2 h-1.5 w-1.5 rounded-full',
        status === 'error' ? 'bg-[var(--status-danger-text)]' : status === 'running' ? 'bg-[var(--status-warning-text)]' : 'bg-[var(--status-success-text)]'
      )} />
      <div className="flex items-start gap-2 min-w-0">
        <div
          className={clsx(
            'w-5 h-5 rounded flex items-center justify-center',
            status === 'error' ? 'bg-[var(--status-danger-surface)]' : status === 'running' ? 'bg-[var(--status-warning-surface)]' : 'bg-[var(--status-success-surface)]'
          )}
        >
          {status === 'error' ? (
            <AlertCircle size={12} className="text-[var(--status-danger-text)]" />
          ) : status === 'running' ? (
            <Loader2 size={12} className="text-[var(--status-warning-text)] animate-spin" />
          ) : (
            <Check size={12} className="text-[var(--status-success-text)]" />
          )}
        </div>

        <ToolCallFamilyCanvas family={family} status={status} className="mt-0.5" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5 min-w-0 flex-wrap">
            <Globe2 size={12} className="text-[var(--status-info-text)] flex-shrink-0" />
            <span className="text-[11px] font-medium truncate">{label}</span>
          </div>
          {status === 'error' ? (
            <div className="mt-0.5 text-[11px] text-[var(--status-danger-text)] break-words">{view.errorText}</div>
          ) : (
            <div className="mt-0.5 text-[11px] break-words">{view.summary}</div>
          )}
          <ToolCallFamilySignals family={family} items={summarySignals} />
        </div>
      </div>

      {status === 'running' && (
        <div className="mt-1.5 ml-7 space-y-1 animate-pulse">
          <div className="h-2 rounded w-1/2" />
          <div className="h-2 rounded w-2/3" />
        </div>
      )}

      {status !== 'running' && (
        <div className="mt-1.5 ml-7 flex items-center gap-2 flex-wrap">
          {canExpand && (
            <button
              onClick={() => setExpanded(!expanded)}
              className="inline-flex items-center gap-1 text-xs text-ide-muted hover:text-ide-text"
            >
              {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
              {expanded ? 'Hide details' : 'Show details'}
            </button>
          )}

          {primaryUrl && (
            <a
              href={primaryUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-xs text-[var(--status-info-text)] hover:text-ide-accent"
            >
              Open source
              <ArrowUpRight size={11} />
            </a>
          )}
        </div>
      )}

      {expanded && view.detailsMarkdown && (
        <div className="mt-2 ml-7 rounded-md border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-2 py-1.5 max-h-56 overflow-auto">
          {detailsArePreview && (
            <div className="mb-2 rounded border border-[var(--status-warning-border)] bg-[var(--status-warning-surface)] px-2 py-1.5 text-[11px] text-[var(--status-warning-text)]">
              <div className="text-[10px] uppercase tracking-wide text-ide-muted">Result preview</div>
              <div>Shortened preview. This is not the complete tool output.</div>
            </div>
          )}
          <MarkdownRenderer content={view.detailsMarkdown} className="text-[11px]" />
        </div>
      )}
    </div>
  )
}

export default memo(FetchStyle)
