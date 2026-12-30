import { memo, useCallback, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import {
  AlertCircle,
  ArrowUpRight,
  BookOpen,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Edit3,
  FolderTree,
  Loader2,
  Trash2,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import UnifiedDiffTable from '../../../common/UnifiedDiffTable'
import useStore from '../../../../stores/useStore'
import { useChatViewportScope, useResolveChatViewportScopeForOpen } from '../../ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../../core/viewportScope'
import {
  type CorpusAction,
  isCorpusStateAction,
  resolveCorpusAction,
} from '../../../../utils/corpusTool'
import { buildUnifiedDiffRows, normalizeDiffBlock, summarizeUnifiedDiff } from '../../../../utils/diff'
import { summarizeToolResultMessageText } from './resultRender'
import {
  ToolCallFamilyCanvas,
  ToolCallFamilySignals,
  buildToolCallFamilyRootClassName,
  buildToolCallFamilyPanelClassName,
  buildToolCallFamilySubtlePanelClassName,
} from './toolCallVisualGrammar'
import { useToolCallSegmentChrome } from './segmentChrome'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { LiveDraftStrip } from './LiveDraftStrip'
import {
  formatDraftMeter,
  projectLiveArguments,
  type LiveArgumentSpec,
} from '../../utils/liveToolArguments'

/**
 * What a corpus mutation's streaming arguments mean: the VFS path is identity,
 * the entry body is `content`.
 */
const CORPUS_LIVE_ARGUMENT_SPEC: LiveArgumentSpec = {
  headerKeys: ['action', 'path'],
  bodyKeys: ['content'],
}
import { DisclosureMotion } from '../../../ui/DisclosureMotion'

interface CorpusImprint {
  processor_id?: string
  name?: string
  path?: string
  kind?: string
  is_dir?: boolean
  is_on?: boolean
  context_projection?: 'content' | 'index' | 'none'
  status?: string
  content?: string
  content_preview?: string
  [key: string]: unknown
}

interface CorpusToolResult {
  success?: boolean
  operation?: string
  error?: unknown
  error_code?: unknown
  message?: unknown
  data?: Record<string, unknown>
  meta?: Record<string, unknown>
  processor_id?: string
  kind_filter?: string
  is_on_filter?: boolean
  count?: number
  total_filtered?: number
  on_count?: number
  off_count?: number
  items?: CorpusImprint[]
  imprint?: CorpusImprint
  deleted_path?: string
  deleted_name?: string
  recursive?: boolean
  changed?: boolean
  is_on?: boolean
  context_projection?: 'content' | 'index' | 'none'
  projection_summary?: Record<string, unknown>
  path_prefix?: string
  changed_count?: number
  unchanged_count?: number
  failed_count?: number
  dry_run?: boolean
  receipt?: Record<string, unknown>
  open?: Record<string, unknown>
  viewport?: Record<string, unknown>
  [key: string]: unknown
}

interface CorpusToolBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  hideToolCall?: boolean
  completed?: boolean
  result?: unknown
  arguments?: Record<string, unknown>
  nodeId?: string
  processorName?: string
  processorId?: string
  [key: string]: unknown
}

interface CorpusStyleProps {
  block: CorpusToolBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

const CORPUS_INLINE_DIFF_VIRTUALIZE_THRESHOLD = 120

const CORPUS_DETAIL_MARKDOWN_CLASS = clsx(
  'corpus-detail-markdown max-h-[min(60vh,640px)] overflow-auto overscroll-contain pr-1 text-[11px] leading-relaxed',
  '[&_.markdown-content]:text-[11px]',
  '[&_.markdown-h1]:my-1 [&_.markdown-h1]:border-b-0 [&_.markdown-h1]:pb-0 [&_.markdown-h1]:text-[14px] [&_.markdown-h1]:leading-snug [&_.markdown-h1]:tracking-[-0.01em]',
  '[&_.markdown-h2]:my-1 [&_.markdown-h2]:border-b-0 [&_.markdown-h2]:pb-0 [&_.markdown-h2]:text-[13px] [&_.markdown-h2]:leading-snug',
  '[&_.markdown-h3]:my-1 [&_.markdown-h3]:text-[12px] [&_.markdown-h3]:leading-snug',
  '[&_.markdown-p]:my-1 [&_.markdown-p]:text-[11px] [&_.markdown-p]:leading-relaxed',
  '[&_.markdown-ul]:my-1 [&_.markdown-ol]:my-1',
  '[&_.markdown-code-block-container]:my-1.5'
)

interface ToolCallStoreSnapshot {
  createViewportInstance?: (slotType: string, state?: Record<string, unknown>, title?: string) => unknown
  nodes?: unknown
  currentAI?: unknown
  processors?: unknown
}

function readToolCallStoreSnapshot(): ToolCallStoreSnapshot {
  const getState = (useStore as unknown as { getState?: () => unknown }).getState
  if (typeof getState !== 'function') return {}
  const state = getState()
  return isRecord(state) ? (state as ToolCallStoreSnapshot) : {}
}

interface ToolMeta {
  label: string
  icon: LucideIcon
}

type CorpusProjection = 'content' | 'index' | 'none'
type CorpusVisualTone = 'neutral' | CorpusProjection | 'mixed'

interface CorpusVisualState {
  tone: CorpusVisualTone
  label: 'CONTENT' | 'INDEX' | 'NONE' | 'MIXED' | null
  contentCount: number
  indexCount: number
  noneCount: number
}

interface CorpusOpenConfig {
  title: string
  state: {
    view_mode: 'graph' | 'list' | 'document' | 'dashboard'
    processor_id?: string
    focus_path?: string
  }
}

interface CorpusErrorView {
  code?: string
  message: string
  hint?: string
  details?: unknown
}

const ACTION_META: Partial<Record<CorpusAction, ToolMeta>> = {
  list: { label: 'Corpus List', icon: FolderTree },
  search: { label: 'Corpus Search', icon: FolderTree },
  read: { label: 'Corpus Read', icon: BookOpen },
  write: { label: 'Corpus Write', icon: Edit3 },
  patch: { label: 'Corpus Patch', icon: Edit3 },
  delete: { label: 'Corpus Delete', icon: Trash2 },
  context_projection: { label: 'Corpus Context Projection', icon: Brain },
}

const DEFAULT_TOOL_META: ToolMeta = { label: 'Corpus Tool', icon: Brain }

const CORPUS_VISUAL_CLASSES: Record<
  CorpusVisualTone,
  {
    operationBadge: string
    stateBadge: string
  }
> = {
  neutral: {
    operationBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
    stateBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
  },
  content: {
    operationBadge: 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]',
    stateBadge: 'border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)]',
  },
  index: {
    operationBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
    stateBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
  },
  none: {
    operationBadge: 'border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] text-[var(--status-danger-text)]',
    stateBadge: 'border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] text-[var(--status-danger-text)]',
  },
  mixed: {
    operationBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
    stateBadge: 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]',
  },
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const CORPUS_RUNTIME_ENVELOPE_RE = /^ERR\s+corpus(?:\.\w+)?\s*[—–-]\s*([\s\S]*)$/i

/**
 * The runtime stores a tool result as text parts:
 *   [{type:'text', text:'ERR corpus.search — {json}\nstatus: error'}]
 * Reading that array as corpus items invents one bogus row and drops the error.
 */
function readCorpusTextPartsEnvelope(raw: unknown[]): string | null {
  if (raw.length === 0) return null
  const texts: string[] = []
  for (const part of raw) {
    if (!isRecord(part) || part.type !== 'text' || typeof part.text !== 'string') return null
    texts.push(part.text)
  }
  const joined = texts.join('\n').trim()
  return joined || null
}

function parseCorpusRuntimeEnvelopeText(text: string): CorpusToolResult | null {
  const match = CORPUS_RUNTIME_ENVELOPE_RE.exec(text.trim())
  if (!match) return null

  // Only the failure envelope is rewritten here. Successful envelopes keep their
  // existing human-readable rendering (prefix and trailing refs lines intact).
  const body = match[1].replace(/\n\s*status:\s*error\s*$/i, '').trim()
  if (!body) return { success: false, message: 'Corpus operation failed' }

  try {
    const parsed = JSON.parse(body) as unknown
    if (isRecord(parsed)) {
      return { ...normalizeCorpusResult(parsed as CorpusToolResult), success: false }
    }
    if (Array.isArray(parsed)) {
      return { items: parsed as CorpusImprint[], success: false }
    }
  } catch {
    // The envelope body is human-readable text, not JSON.
  }

  return { success: false, message: body }
}

function parseResult(raw: unknown): CorpusToolResult {
  if (!raw) return {}
  if (typeof raw === 'object') {
    if (Array.isArray(raw)) {
      const envelopeText = readCorpusTextPartsEnvelope(raw)
      if (envelopeText !== null) {
        const envelopeResult = parseCorpusRuntimeEnvelopeText(envelopeText)
        if (envelopeResult) return envelopeResult
      }
      return { items: raw as CorpusImprint[] }
    }
    return normalizeCorpusResult(raw as CorpusToolResult)
  }

  if (typeof raw === 'string') {
    const text = raw.trim()
    if (!text) return {}

    const envelopeResult = parseCorpusRuntimeEnvelopeText(text)
    if (envelopeResult) return envelopeResult

    try {
      const parsed = JSON.parse(text) as unknown
      if (Array.isArray(parsed)) return { items: parsed as CorpusImprint[] }
      if (isRecord(parsed)) {
        return normalizeCorpusResult(parsed as CorpusToolResult)
      }
      return { message: text }
    } catch {
      try {
        // Defensive parse for occasional unescaped slashes in string payloads.
        const fixed = text.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
        const parsed = JSON.parse(fixed) as unknown
        if (Array.isArray(parsed)) return { items: parsed as CorpusImprint[] }
        if (isRecord(parsed)) {
          return normalizeCorpusResult(parsed as CorpusToolResult)
        }
        return { message: text }
      } catch {
        return { message: text }
      }
    }
  }

  return { message: String(raw) }
}

function extractCorpusPayload(candidate: unknown): Partial<CorpusToolResult> | null {
  if (Array.isArray(candidate)) {
    return { items: candidate as CorpusImprint[] }
  }
  if (!isRecord(candidate)) return null

  let normalized: Partial<CorpusToolResult> = { ...(candidate as CorpusToolResult) }
  const nestedKeys: Array<'data' | 'result' | 'payload'> = ['data', 'result', 'payload']

  for (const key of nestedKeys) {
    const nested: unknown = candidate[key]
    if (nested === candidate) continue
    const extracted = extractCorpusPayload(nested)
    if (extracted) {
      normalized = {
        ...normalized,
        ...extracted,
      }
    }
  }

  return normalized
}

function normalizeCorpusResult(parsed: CorpusToolResult): CorpusToolResult {
  const extracted = extractCorpusPayload(parsed)
  const normalized: CorpusToolResult = {
    ...parsed,
    ...(extracted || {}),
  }

  if (isRecord(normalized.receipt)) {
    const receipt = normalized.receipt
    const receiptStatusRaw = receipt.status
    const receiptStatus = asNonEmptyString(receiptStatusRaw)
    const inferredIsOn = toOnOffBoolean(receiptStatusRaw)
    const receiptImprint: CorpusImprint = {
      path: asPath(receipt.path) || undefined,
      kind: asNonEmptyString(receipt.kind) || undefined,
      is_dir: typeof receipt.is_dir === 'boolean' ? receipt.is_dir : undefined,
      status: receiptStatus || undefined,
      context_projection: toCorpusProjection(receipt.context_projection),
      is_on: inferredIsOn,
    }

    const hasReceiptImprintData = Object.values(receiptImprint).some((value) => value !== undefined)
    if (!normalized.imprint && hasReceiptImprintData) {
      normalized.imprint = receiptImprint
    }
    if (!normalized.operation) {
      normalized.operation = asNonEmptyString(receipt.operation) || undefined
    }
  }

  return normalized
}

function asPath(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim().replace(/\\/g, '/')
  if (!trimmed) return null
  const withSlash = trimmed.startsWith('/') ? trimmed : `/${trimmed}`
  return withSlash.replace(/\/+/g, '/')
}

function asNonEmptyString(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  return trimmed ? trimmed : null
}

function asScalarText(raw: unknown): string | null {
  if (typeof raw === 'string') return asNonEmptyString(raw)
  if (typeof raw === 'number' || typeof raw === 'boolean') return String(raw)
  return null
}

function pickScalarText(record: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const text = asScalarText(record[key])
    if (text) return text
  }
  return null
}

function toJsonDisplay(raw: unknown): string | null {
  try {
    const serialized = JSON.stringify(raw, null, 2)
    return serialized && serialized !== 'undefined' ? serialized : null
  } catch {
    return null
  }
}

function appendMarkdownField(lines: string[], label: string, raw: unknown): void {
  const scalar = asScalarText(raw)
  if (scalar) {
    lines.push(`- ${label}: ${scalar}`)
    return
  }

  const json = toJsonDisplay(raw)
  if (!json) return
  lines.push(`- ${label}:`, '', '```json', json, '```')
}

function readMutationDiffRecord(raw: unknown): Record<string, unknown> | null {
  if (!isRecord(raw)) return null
  const schema = asNonEmptyString(raw.schema)
  if (
    schema === 'kait.corpus.mutation_diff.v1'
    || isRecord(raw.content)
    || isRecord(raw.fields)
    || typeof raw.patch === 'string'
    || typeof raw.diff === 'string'
    || typeof raw.unified_diff === 'string'
  ) return raw
  return null
}

function collectMutationDiffRecords(raw: unknown): Record<string, unknown>[] {
  const result = parseResult(raw)
  const records: Record<string, unknown>[] = []
  const seen = new Set<Record<string, unknown>>()
  const push = (candidate: unknown) => {
    const record = readMutationDiffRecord(candidate)
    if (!record || seen.has(record)) return
    seen.add(record)
    records.push(record)
  }

  push((result as Record<string, unknown>).mutation_diff)
  if (isRecord(result.receipt)) {
    push(result.receipt.mutation_diff)
    push(result.receipt.content_diff)
  }
  if (Array.isArray(result.items)) {
    result.items.forEach((item) => {
      if (!isRecord(item)) return
      push(item.mutation_diff)
      if (isRecord(item.result)) push(item.result.mutation_diff)
      if (Array.isArray(item.mutation_diff_items)) item.mutation_diff_items.forEach(push)
    })
  }
  return records
}

interface MutationFieldRow {
  label: string
  before: unknown
  after: unknown
}

function collectMutationFieldRows(raw: unknown): MutationFieldRow[] {
  const rows: MutationFieldRow[] = []
  collectMutationDiffRecords(raw).forEach((record) => {
    const fields = isRecord(record.fields) ? record.fields : null
    if (!fields) return
    Object.entries(fields).forEach(([label, value]) => {
      if (!isRecord(value)) return
      rows.push({ label, before: value.before, after: value.after })
    })
  })
  return rows
}

interface CorpusMutationDiffFile {
  id: string
  path: string | null
  diff: string
  stats: ReturnType<typeof summarizeUnifiedDiff>
}

function collectCorpusMutationDiffFiles(raw: unknown): CorpusMutationDiffFile[] {
  return collectMutationDiffRecords(raw).flatMap((record, index) => {
    const content = isRecord(record.content) ? record.content : null
    const diff = asNonEmptyString(content?.patch)
      || asNonEmptyString(record.patch)
      || asNonEmptyString(record.diff)
      || asNonEmptyString(record.unified_diff)
    if (!diff) return []

    return [{
      id: `corpus-mutation-${index}`,
      path: asPath(record.path),
      diff,
      stats: summarizeUnifiedDiff(diff),
    }]
  })
}

function formatMutationValue(value: unknown): string {
  const scalar = asScalarText(value)
  if (scalar !== null) return scalar
  if (value === null || value === undefined) return '-'
  return toJsonDisplay(value) || String(value)
}

function resolveCorpusErrorView(result: CorpusToolResult): CorpusErrorView | null {
  const errorRecord = isRecord(result.error) ? result.error : null
  const directError = asScalarText(result.error)
  // The runtime also reports failures as a flat envelope
  // ({code, message, hint, details, success:false}) with no nested error object.
  const flatCode = asScalarText(result.code)
  const flatMessage = asScalarText(result.message)
  const flatError = result.success === false || Boolean(flatCode && flatMessage)
  const code =
    asScalarText(result.error_code) ||
    (errorRecord ? asScalarText(errorRecord.code) : null) ||
    (flatError ? flatCode : null)
  const message =
    directError ||
    (errorRecord ? pickScalarText(errorRecord, ['message', 'detail', 'reason', 'error']) : null) ||
    (flatError ? flatMessage : null) ||
    null

  if (!message && !code && !errorRecord) return null

  const hint =
    (errorRecord ? pickScalarText(errorRecord, ['hint']) : null) ||
    (flatError ? pickScalarText(result, ['hint']) : null)
  const details = errorRecord && Object.prototype.hasOwnProperty.call(errorRecord, 'details')
    ? errorRecord.details
    : (flatError && Object.prototype.hasOwnProperty.call(result, 'details') ? result.details : undefined)

  return {
    code: code || undefined,
    message: message || code || 'Corpus operation failed',
    hint: hint || undefined,
    details,
  }
}

function buildCorpusErrorSummary(error: CorpusErrorView): string {
  if (error.code && error.message !== error.code) {
    return `${error.code}: ${error.message}`
  }
  return error.message
}

function buildCorpusErrorDetailMarkdown(error: CorpusErrorView): string {
  const lines = ['### Corpus Error']
  if (error.code) lines.push(`- Code: \`${error.code}\``)
  lines.push(`- Message: ${error.message}`)
  if (error.hint) lines.push(`- Hint: ${error.hint}`)
  if (error.details !== undefined) {
    appendMarkdownField(lines, 'Details', error.details)
  }
  return lines.join('\n')
}

function toOnOffBoolean(raw: unknown): boolean | undefined {
  if (typeof raw === 'boolean') return raw
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw !== 0 : undefined
  if (typeof raw !== 'string') return undefined
  const normalized = raw.trim().toLowerCase()
  if (['true', '1', 'yes', 'y', 'on', 'enabled', 'active', 'updated', 'applied'].includes(normalized)) return true
  if (['false', '0', 'no', 'n', 'off', 'disabled', 'inactive'].includes(normalized)) return false
  return undefined
}

function toCorpusProjection(raw: unknown): CorpusProjection | undefined {
  if (typeof raw !== 'string') return undefined
  const normalized = raw.trim().toLowerCase()
  if (normalized === 'content' || normalized === 'index' || normalized === 'none') return normalized
  return undefined
}

function legacyStateToProjection(raw: unknown): CorpusProjection | undefined {
  const state = toOnOffBoolean(raw)
  if (state === true) return 'content'
  if (state === false) return 'index'
  return undefined
}

function resolveItemProjection(value: unknown): CorpusProjection | undefined {
  if (!isRecord(value)) return undefined

  const explicit = toCorpusProjection(value.context_projection ?? value.after_context_projection)
  if (explicit) return explicit

  if (isRecord(value.imprint)) {
    const nested = resolveItemProjection(value.imprint)
    if (nested) return nested
  }

  // Historical receipts used booleans. False can only be recovered as index;
  // it must never be upgraded to the hidden none projection.
  return (
    legacyStateToProjection(value.after_is_on) ||
    legacyStateToProjection(value.is_on) ||
    legacyStateToProjection(value.status)
  )
}

function projectionCountsFromRows(rows: CorpusImprint[]): Pick<CorpusVisualState, 'contentCount' | 'indexCount' | 'noneCount'> {
  return {
    contentCount: rows.filter((row) => resolveItemProjection(row) === 'content').length,
    indexCount: rows.filter((row) => resolveItemProjection(row) === 'index').length,
    noneCount: rows.filter((row) => resolveItemProjection(row) === 'none').length,
  }
}

function projectionCountsFromSummary(result: CorpusToolResult): Pick<CorpusVisualState, 'contentCount' | 'indexCount' | 'noneCount'> | null {
  const summary = isRecord(result.projection_summary) ? result.projection_summary : null
  const after = summary && isRecord(summary.after) ? summary.after : null
  if (!after) return null
  return {
    contentCount: typeof after.content === 'number' ? after.content : 0,
    indexCount: typeof after.index === 'number' ? after.index : 0,
    noneCount: typeof after.none === 'number' ? after.none : 0,
  }
}

function resolveTargetProjection(result: CorpusToolResult, args: Record<string, unknown>): CorpusProjection | undefined {
  return (
    toCorpusProjection(args.context_projection) ||
    toCorpusProjection(result.context_projection) ||
    legacyStateToProjection(args.is_on ?? result.is_on)
  )
}

function resolveItemPath(value: unknown): string | null {
  if (!isRecord(value)) return null
  return asPath(value.path) || (isRecord(value.imprint) ? asPath(value.imprint.path) : null)
}

function isStateOperation(action: CorpusAction | null | undefined): boolean {
  return isCorpusStateAction(action)
}

function resolveVisualState(
  action: CorpusAction | null | undefined,
  result: CorpusToolResult,
  args: Record<string, unknown>,
  imprintProjection: CorpusProjection | undefined,
): CorpusVisualState {
  if (isStateOperation(action)) {
    const rows = Array.isArray(result.items) ? result.items : []
    const counts = rows.length > 0
      ? projectionCountsFromRows(rows)
      : (projectionCountsFromSummary(result) || { contentCount: 0, indexCount: 0, noneCount: 0 })
    const nonZero = (['content', 'index', 'none'] as CorpusProjection[]).filter((projection) => (
      projection === 'content' ? counts.contentCount : projection === 'index' ? counts.indexCount : counts.noneCount
    ) > 0)

    if (nonZero.length === 1) {
      const projection = nonZero[0]
      return { tone: projection, label: projection.toUpperCase() as CorpusVisualState['label'], ...counts }
    }
    if (nonZero.length > 1) {
      return { tone: 'mixed', label: 'MIXED', ...counts }
    }

    const target = resolveTargetProjection(result, args)
    if (target) {
      return { tone: target, label: target.toUpperCase() as CorpusVisualState['label'], ...counts }
    }
    return { tone: 'neutral', label: null, ...counts }
  }

  if (imprintProjection) {
    return {
      tone: imprintProjection,
      label: imprintProjection.toUpperCase() as CorpusVisualState['label'],
      contentCount: 0,
      indexCount: 0,
      noneCount: 0,
    }
  }

  return { tone: 'neutral', label: null, contentCount: 0, indexCount: 0, noneCount: 0 }
}

function parseArguments(raw: unknown): Record<string, unknown> {
  if (isRecord(raw)) return raw
  if (typeof raw !== 'string') return {}

  const text = raw.trim()
  if (!text || (!text.startsWith('{') && !text.startsWith('['))) return {}

  try {
    const parsed = JSON.parse(text) as unknown
    return isRecord(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

function resolveLegacyProcessorId(
  result: CorpusToolResult,
  args: Record<string, unknown>,
  fallbackProcessorId?: string | null,
): string | undefined {
  const fromResult = asNonEmptyString(result.processor_id) || asNonEmptyString((result as Record<string, unknown>).processorId)
  if (fromResult) return fromResult

  if (isRecord(result.receipt)) {
    const fromReceipt = asNonEmptyString(result.receipt.processor_id) || asNonEmptyString(result.receipt.processorId)
    if (fromReceipt) return fromReceipt
  }

  if (isRecord(result.imprint)) {
    const fromImprint = asNonEmptyString(result.imprint.processor_id) || asNonEmptyString(result.imprint.processorId)
    if (fromImprint) return fromImprint
  }

  const fromArgs = asNonEmptyString(args.processor_id) || asNonEmptyString(args.processorId)
  return fromArgs || fallbackProcessorId || undefined
}

function resolveLegacyFocusPath(result: CorpusToolResult, args: Record<string, unknown>): string | null {
  if (isRecord(result.receipt)) {
    const fromReceipt = asPath(result.receipt.path)
    if (fromReceipt) return fromReceipt
  }

  if (isRecord(result.imprint)) {
    const fromImprint = asPath(result.imprint.path)
    if (fromImprint) return fromImprint
  }

  const directCandidates = [
    result.deleted_path,
    result.path_prefix,
    (result as Record<string, unknown>).path,
    (result as Record<string, unknown>).focus_path,
  ]
  for (const candidate of directCandidates) {
    const normalized = asPath(candidate)
    if (normalized) return normalized
  }

  if (Array.isArray(result.items)) {
    for (const item of result.items) {
      const itemPath = resolveItemPath(item)
      if (itemPath) return itemPath
    }
  }

  const argCandidates = [
    args.path,
    args.focus_path,
    args.new_path,
    args.target_path,
    args.source_path,
    args.path_prefix,
  ]
  for (const candidate of argCandidates) {
    const normalized = asPath(candidate)
    if (normalized) return normalized
  }

  return null
}

function parseViewMode(raw: unknown): CorpusOpenConfig['state']['view_mode'] | null {
  const token = asNonEmptyString(raw)?.toLowerCase()
  if (token === 'graph' || token === 'list' || token === 'document' || token === 'dashboard') {
    return token
  }
  return null
}

function resolveOpenConfigFromHint(result: CorpusToolResult): CorpusOpenConfig | null {
  const candidate = isRecord(result.open)
    ? result.open
    : (isRecord(result.viewport) ? result.viewport : null)
  if (!candidate) return null

  const slot = asNonEmptyString(candidate.slot)
  if (slot && slot !== 'corpus') return null
  if (!isRecord(candidate.state)) return null

  const stateRaw = candidate.state
  const processorId = asNonEmptyString(stateRaw.processor_id)
  const focusPath = asPath(stateRaw.focus_path)
  const viewMode = parseViewMode(stateRaw.view_mode) || (processorId ? 'graph' : 'dashboard')
  const title = asNonEmptyString(candidate.title) || 'Corpus'

  return {
    title,
    state: {
      view_mode: viewMode,
      ...(processorId ? { processor_id: processorId } : {}),
      ...(focusPath ? { focus_path: focusPath } : {}),
    },
  }
}

function readNodeProcessorId(node: unknown): string | undefined {
  if (!isRecord(node)) return undefined
  const direct = asNonEmptyString(node.processor_id) || asNonEmptyString(node.processorId)
  if (direct) return direct
  if (!isRecord(node.data)) return undefined
  return asNonEmptyString(node.data.processorId) || asNonEmptyString(node.data.processor_id) || undefined
}

function resolveProcessorIdFromGraphNodes(nodeId: string | undefined, graphNodes: unknown): string | undefined {
  if (!nodeId || !Array.isArray(graphNodes)) return undefined
  for (const node of graphNodes) {
    if (!isRecord(node)) continue
    if (asNonEmptyString(node.id) !== nodeId) continue
    return readNodeProcessorId(node)
  }
  return undefined
}

function resolveProcessorIdFromCurrentAI(nodeId: string | undefined, currentAI: unknown): string | undefined {
  if (!nodeId || !isRecord(currentAI)) return undefined
  const pipeline = isRecord(currentAI.cognitive_pipeline)
    ? currentAI.cognitive_pipeline
    : (isRecord(currentAI.cognitivePipeline) ? currentAI.cognitivePipeline : null)
  if (!pipeline || !isRecord(pipeline.nodes)) return undefined
  return readNodeProcessorId(pipeline.nodes[nodeId])
}

function resolveProcessorIdFromProcessorName(processorName: string | undefined, processors: unknown): string | undefined {
  if (!processorName || !Array.isArray(processors)) return undefined
  const normalizedTarget = processorName.trim().toLowerCase()
  if (!normalizedTarget) return undefined
  const matches = processors
    .filter((processor) => isRecord(processor))
    .filter((processor) => asNonEmptyString(processor.name)?.toLowerCase() === normalizedTarget)
  if (matches.length !== 1) return undefined
  return asNonEmptyString(matches[0].processor_id) || asNonEmptyString(matches[0].processorId) || undefined
}

function escapeCell(value: unknown): string {
  if (value === null || value === undefined) return '-'
  return String(value).replace(/\|/g, '\\|')
}

function shortenPath(path: string, maxLength = 92): string {
  if (path.length <= maxLength) return path
  const head = path.slice(0, Math.floor(maxLength * 0.35))
  const tail = path.slice(-Math.floor(maxLength * 0.45))
  return `${head}...${tail}`
}

function basenameFromPath(path: string | null | undefined): string | null {
  const normalized = asPath(path)
  if (!normalized) return null
  const parts = normalized.split('/').filter(Boolean)
  if (parts.length === 0) return null
  return parts[parts.length - 1] || null
}

function resolveTopLevelImprint(result: CorpusToolResult, args: Record<string, unknown>): CorpusImprint | null {
  if (isRecord(result.imprint)) return result.imprint

  const resultRecord = result as Record<string, unknown>
  const path = asPath(resultRecord.path) || asPath(args.path)
  const kind = asNonEmptyString(result.kind_filter) || asNonEmptyString(resultRecord.kind)
  const content = typeof resultRecord.content === 'string'
    ? resultRecord.content
    : undefined
  const contentPreview = typeof resultRecord.content_preview === 'string'
    ? resultRecord.content_preview
    : undefined
  const isDir = typeof resultRecord.is_dir === 'boolean'
    ? resultRecord.is_dir
    : undefined
  const contextProjection = toCorpusProjection(resultRecord.context_projection)
  const isOn = toOnOffBoolean(resultRecord.is_on)
  const status = asNonEmptyString(resultRecord.status)
  const name = asNonEmptyString(resultRecord.name) || basenameFromPath(path)

  const candidate: CorpusImprint = {
    ...(name ? { name } : {}),
    ...(path ? { path } : {}),
    ...(kind ? { kind } : {}),
    ...(typeof isDir === 'boolean' ? { is_dir: isDir } : {}),
    ...(contextProjection ? { context_projection: contextProjection } : {}),
    ...(typeof isOn === 'boolean' ? { is_on: isOn } : {}),
    ...(status ? { status } : {}),
    ...(content ? { content } : {}),
    ...(contentPreview ? { content_preview: contentPreview } : {}),
  }

  return Object.keys(candidate).length > 0 ? candidate : null
}

function buildListMarkdown(result: CorpusToolResult): string {
  const items = Array.isArray(result.items) ? result.items : []
  const message = asScalarText(result.message)
  if (!items.length && message) return message
  const counts = projectionCountsFromRows(items)

  const lines = [
    '### Corpus Index',
    `- Total: \`${result.total_filtered ?? items.length}\``,
    `- Visible: \`${result.count ?? items.length}\``,
    `- Kind Filter: \`${result.kind_filter ?? 'all'}\``,
    `- Projection Content/Index/None: \`${counts.contentCount}\` / \`${counts.indexCount}\` / \`${counts.noneCount}\``,
    '',
    '| Projection | Kind | Path |',
    '| --- | --- | --- |',
  ]

  items.slice(0, 16).forEach((item) => {
    const projection = resolveItemProjection(item)?.toUpperCase() || '-'
    lines.push(`| ${projection} | ${escapeCell(item?.kind || '-')} | \`${escapeCell(item?.path || item?.name || '-')}\` |`)
  })

  if (items.length > 16) {
    lines.push('', `... and \`${items.length - 16}\` more items`)
  }

  if (!items.length) {
    lines.push('| - | - | - |')
  }

  return lines.join('\n')
}

function buildSearchMarkdown(result: CorpusToolResult, args: Record<string, unknown>): string {
  const items = Array.isArray(result.items) ? result.items : []
  const message = asScalarText(result.message)
  const query = asScalarText(result.query) || asScalarText(args.query)
  const strategy = isRecord(result.strategy) ? result.strategy : null
  const lines = [
    '### Corpus Search',
    ...(query ? [`- Query: \`${query}\``] : []),
    ...(message ? [`- Result: ${message}`] : []),
    `- Showing: \`${result.count ?? items.length}\``,
    ...(typeof result.total_matches === 'number' ? [`- Total Matches: \`${result.total_matches}\``] : []),
    ...(typeof result.total_candidates === 'number' ? [`- Candidates: \`${result.total_candidates}\``] : []),
    ...(typeof result.has_more === 'boolean' ? [`- Has More: \`${result.has_more ? 'yes' : 'no'}\``] : []),
    ...(result.next_page_token !== undefined ? [`- Next Page: \`${String(result.next_page_token)}\``] : []),
    ...(strategy ? [`- Strategy: \`${asScalarText(strategy.mode) || 'hybrid'}\``] : []),
    '',
    '| # | Path | Context Projection | Evidence |',
    '| --- | --- | --- | --- |',
  ]

  items.slice(0, 16).forEach((item, index) => {
    const path = escapeCell(item?.path || item?.name || '-')
    const projection = escapeCell((item as Record<string, unknown>)?.context_projection || '-')
    const evidence = escapeCell(shortenPath(
      asScalarText((item as Record<string, unknown>)?.snippet)
        || (Array.isArray((item as Record<string, unknown>)?.reasons)
          ? ((item as Record<string, unknown>).reasons as unknown[]).map(asScalarText).filter(Boolean).join(', ')
          : '')
        || asScalarText(item?.content_preview)
        || 'locator only',
      180,
    ))
    lines.push(`| ${index + 1} | \`${path}\` | ${projection} | ${evidence} |`)
  })

  if (items.length > 16) {
    lines.push('', `... and \`${items.length - 16}\` more matches`)
  }

  const detailText = asScalarText((result as Record<string, unknown>).details_markdown)
  if (detailText) {
    lines.push('', '### Matches', '', detailText)
  }

  if (!items.length && !message && !detailText) {
    lines.push('| - | - | - | - |')
  }

  return lines.join('\n')
}

function buildStateDetailMarkdown(result: CorpusToolResult, args: Record<string, unknown>): string {
  const rows = Array.isArray(result.items) ? result.items : []
  const desired = resolveTargetProjection(result, args)
  const changedCount = typeof result.changed_count === 'number'
    ? result.changed_count
    : rows.filter((row) => toOnOffBoolean((row as Record<string, unknown>).changed) === true).length
  const unchangedCount = typeof result.unchanged_count === 'number'
    ? result.unchanged_count
    : rows.filter((row) => (row as Record<string, unknown>).status === 'unchanged').length
  const failedCount = typeof result.failed_count === 'number'
    ? result.failed_count
    : rows.filter((row) => {
      if (!isRecord(row)) return false
      if (typeof row.ok === 'boolean') return !row.ok
      if (typeof row.success === 'boolean') return !row.success
      return false
    }).length
  const counts = rows.length > 0
    ? projectionCountsFromRows(rows)
    : (projectionCountsFromSummary(result) || { contentCount: 0, indexCount: 0, noneCount: 0 })
  const totalCount = typeof result.count === 'number' ? result.count : rows.length

  const lines = [
    '### Corpus Context Projection Update',
    ...(desired ? [`- Target: \`${desired}\``] : []),
    `- Rows: \`${totalCount}\``,
    `- Changed: \`${changedCount}\``,
    `- Unchanged: \`${unchangedCount}\``,
    `- Failed: \`${failedCount}\``,
    `- Content/Index/None: \`${counts.contentCount}\` / \`${counts.indexCount}\` / \`${counts.noneCount}\``,
  ]

  if (rows.length) {
    lines.push('', '| Result | Path | Before | After | Changed |', '| --- | --- | --- | --- | --- |')
    rows.slice(0, 24).forEach((row) => {
      const rowRecord = isRecord(row) ? row : {}
      const path = resolveItemPath(rowRecord) || '-'
      const before = toCorpusProjection(rowRecord.before_context_projection) || legacyStateToProjection(rowRecord.before_is_on)
      const after = resolveItemProjection(rowRecord)
      const changed = toOnOffBoolean(rowRecord.changed)
      const rowOk = typeof rowRecord.ok === 'boolean'
        ? rowRecord.ok
        : (typeof rowRecord.success === 'boolean' ? rowRecord.success : true)

      const resultToken = rowOk ? (changed ? 'UPDATED' : 'UNCHANGED') : 'FAILED'
      const changedToken = changed === true ? 'yes' : changed === false ? 'no' : '-'

      lines.push(`| ${resultToken} | \`${escapeCell(path)}\` | ${before || '-'} | ${after || '-'} | ${changedToken} |`)
    })
    if (rows.length > 24) {
      lines.push('', `... and \`${rows.length - 24}\` more rows`)
    }
  }

  return lines.join('\n')
}

function buildReceiptDetailMarkdown(result: CorpusToolResult): string {
  const receipt = isRecord(result.receipt) ? result.receipt : {}
  const path = asPath(receipt.path)
  const kind = asNonEmptyString(receipt.kind)
  const projection = toCorpusProjection(receipt.context_projection) || legacyStateToProjection(receipt.status)
  const status = asNonEmptyString(receipt.status)
  const applyStatus = asNonEmptyString(receipt.apply_status)
  const sizeBytes = typeof receipt.size_bytes === 'number' ? receipt.size_bytes : undefined
  const newVersion = asNonEmptyString(receipt.new_version)
  const previousVersion = asNonEmptyString(receipt.previous_version)
  const changedFields = Array.isArray(receipt.changed_fields)
    ? receipt.changed_fields.map((field) => String(field)).filter(Boolean)
    : []
  const contentDiff = isRecord(receipt.content_diff) ? receipt.content_diff : null

  const lines = [
    '### Corpus Receipt',
    ...(result.operation ? [`- Operation: \`${result.operation}\``] : []),
    ...(path ? [`- Path: \`${path}\``] : []),
    ...(kind ? [`- Kind: \`${kind}\``] : []),
    ...(projection ? [`- Context Projection: \`${projection}\``] : (status ? [`- Status: \`${status}\``] : [])),
    ...(applyStatus ? [`- Apply: \`${applyStatus}\``] : []),
    ...(typeof sizeBytes === 'number' ? [`- Size: \`${sizeBytes}\` bytes`] : []),
    ...(newVersion ? [`- New Version: \`${newVersion}\``] : []),
    ...(previousVersion ? [`- Previous Version: \`${previousVersion}\``] : []),
  ]

  if (changedFields.length) {
    lines.push(`- Changed Fields: \`${changedFields.join(', ')}\``)
  }

  if (contentDiff && typeof contentDiff.patch === 'string' && contentDiff.patch.trim()) {
    lines.push('', '### Content Diff', '', '```diff', contentDiff.patch, '```')
  }

  return lines.join('\n')
}

function isPlainCorpusMessageResult(result: CorpusToolResult): boolean {
  const keys = Object.keys(result)
  return keys.length === 1 && keys[0] === 'message' && Boolean(asScalarText(result.message))
}

function buildDetailMarkdown(
  action: CorpusAction | null | undefined,
  result: CorpusToolResult,
  args: Record<string, unknown>
): string {
  const errorView = resolveCorpusErrorView(result)
  if (errorView) return buildCorpusErrorDetailMarkdown(errorView)

  if (isPlainCorpusMessageResult(result)) {
    return asScalarText(result.message) || ''
  }

  if (isStateOperation(action)) {
    return buildStateDetailMarkdown(result, args)
  }

  if (action === 'search') {
    return buildSearchMarkdown(result, args)
  }

  if (action === 'list' || (Array.isArray(result.items) && !isStateOperation(action))) {
    return buildListMarkdown(result)
  }

  if (isRecord(result.receipt)) {
    return buildReceiptDetailMarkdown(result)
  }

  const imprint = resolveTopLevelImprint(result, args)
  if (imprint && typeof imprint === 'object') {
    const path = asPath(imprint.path) || asPath(args.path)
    const projection = resolveItemProjection(imprint)

    const lines = [
      '### Corpus Item',
      `- Name: \`${imprint.name || '(unnamed)'}\``,
      `- Path: \`${path || '-'}\``,
      `- Kind: \`${imprint.kind || '-'}\``,
      `- Type: \`${imprint.is_dir ? 'directory' : 'file'}\``,
    ]

    if (projection) {
      lines.push(`- Context Projection: \`${projection}\``)
    }

    const content = typeof imprint.content === 'string'
      ? imprint.content
      : (typeof imprint.content_preview === 'string' ? imprint.content_preview : '')
    if (content) {
      lines.push('', '### Content', '', content)
    }

    return lines.join('\n')
  }

  if (result.deleted_path || result.deleted_name) {
    return [
      '### Corpus Delete',
      `- Path: \`${result.deleted_path || args.path || '-'}\``,
      `- Name: \`${result.deleted_name || '-'}\``,
      `- Recursive: \`${Boolean(result.recursive)}\``,
    ].join('\n')
  }

  if (result.message !== undefined) {
    const message = asScalarText(result.message)
    if (message) return message

    const json = toJsonDisplay(result.message)
    if (json) return ['### Corpus Message', '', '```json', json, '```'].join('\n')
  }

  return 'No additional corpus details.'
}

function operationToken(action: CorpusAction | null | undefined): string {
  switch (action) {
    case 'list':
      return 'LIST'
    case 'read':
      return 'READ'
    case 'search':
      return 'SEARCH'
    case 'write':
      return 'WRITE'
    case 'patch':
      return 'PATCH'
    case 'delete':
      return 'DELETE'
    case 'context_projection':
      return 'PROJECTION'
    default:
      return 'CORPUS'
  }
}

function buildSummary(
  action: CorpusAction | null | undefined,
  result: CorpusToolResult,
  focusPath: string | null,
  args: Record<string, unknown>
): string {
  const errorView = resolveCorpusErrorView(result)
  if (errorView) return buildCorpusErrorSummary(errorView)

  const messageSummary = action !== 'search'
    ? summarizeToolResultMessageText(result.message)
    : null
  if (messageSummary && !/^corpus(?:\.|\s|$)/i.test(messageSummary)) return messageSummary

  if (isStateOperation(action)) {
    const rows = Array.isArray(result.items) ? result.items : []
    const path = asPath(args.path) || asPath(result.path_prefix)
    const desired = resolveTargetProjection(result, args)
    const total = typeof result.count === 'number' ? result.count : rows.length
    const changed = typeof result.changed_count === 'number'
      ? result.changed_count
      : rows.filter((row) => toOnOffBoolean((row as Record<string, unknown>).changed) === true).length
    const unchanged = typeof result.unchanged_count === 'number'
      ? result.unchanged_count
      : rows.filter((row) => (row as Record<string, unknown>).status === 'unchanged').length
    const failed = typeof result.failed_count === 'number'
      ? result.failed_count
      : rows.filter((row) => {
        if (!isRecord(row)) return false
        if (typeof row.ok === 'boolean') return !row.ok
        if (typeof row.success === 'boolean') return !row.success
        return false
      }).length
    const counts = rows.length > 0
      ? projectionCountsFromRows(rows)
      : (projectionCountsFromSummary(result) || { contentCount: 0, indexCount: 0, noneCount: 0 })

    const parts: string[] = []
    if (path) parts.push(shortenPath(path))
    if (desired) parts.push(`target ${desired}`)
    parts.push(`rows ${total}`)
    parts.push(`content ${counts.contentCount}`)
    parts.push(`index ${counts.indexCount}`)
    parts.push(`none ${counts.noneCount}`)
    parts.push(`changed ${changed}`)
    if (failed > 0) {
      parts.push(`failed ${failed}`)
    } else {
      parts.push(`unchanged ${unchanged}`)
    }
    return parts.join(' · ')
  }

  if (action === 'search') {
    const items = Array.isArray(result.items) ? result.items : []
    const query = asScalarText(result.query) || asScalarText(args.query)
    const visible = typeof result.count === 'number' ? result.count : items.length
    const total = typeof result.total_matches === 'number'
      ? result.total_matches
      : (typeof result.total_filtered === 'number' ? result.total_filtered : visible)
    const parts = [`matches ${visible}/${total}`]
    if (query) parts.push(shortenPath(query, 72))
    if (result.has_more === true) parts.push('more')
    return parts.join(' · ')
  }

  if (action === 'list' || (Array.isArray(result.items) && !isStateOperation(action))) {
    const items = Array.isArray(result.items) ? result.items : []
    const visible = typeof result.count === 'number' ? result.count : items.length
    const total = typeof result.total_filtered === 'number' ? result.total_filtered : visible
    const counts = projectionCountsFromRows(items)
    return `items ${visible}/${total} · content ${counts.contentCount} · index ${counts.indexCount} · none ${counts.noneCount}`
  }

  if (result.deleted_path || result.deleted_name) {
    const target = result.deleted_path || result.deleted_name
    return `deleted ${shortenPath(String(target))}`
  }

  if (isRecord(result.receipt)) {
    const receipt = result.receipt
    const path = asPath(receipt.path)
    const projection = toCorpusProjection(receipt.context_projection) || legacyStateToProjection(receipt.status)
    const applyStatus = asNonEmptyString(receipt.apply_status)
    const operation = asNonEmptyString(result.operation) || asNonEmptyString(receipt.operation)
    const parts: string[] = []
    if (operation) parts.push(operation)
    if (path) parts.push(shortenPath(path))
    else if (focusPath) parts.push(shortenPath(focusPath))
    if (projection) parts.push(projection)
    if (applyStatus) parts.push(applyStatus)
    const changedFields = Array.isArray(receipt.changed_fields)
      ? receipt.changed_fields.map((field) => String(field)).filter(Boolean).length
      : 0
    if (changedFields > 0) parts.push(`fields ${changedFields}`)
    if (parts.length) return parts.join(' · ')
  }

  if (focusPath) return shortenPath(focusPath)
  return 'Corpus operation completed'
}

function CorpusStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: CorpusStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const viewportScope = useChatViewportScope()
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()

  const result = useMemo(() => parseResult(block.result), [block.result])
  const parsedArgs = useMemo(() => parseArguments(block.arguments), [block.arguments])
  const action = useMemo(
    () =>
      resolveCorpusAction({
        toolName: block.toolName,
        argumentsValue: parsedArgs,
        resultValue: result,
      }),
    [block.toolName, parsedArgs, result]
  )
  const meta = (action && ACTION_META[action]) || DEFAULT_TOOL_META
  const ToolIcon = meta.icon

  const isRunning = block.status === 'running' || (!block.completed && block.status !== 'error')
  // Minimal live flavour: show the entry body being written instead of a bare
  // summary line. Argument echo, never a result.
  const liveDraft = useMemo(
    () => (
      isRunning
        ? projectLiveArguments(block.partialArguments, CORPUS_LIVE_ARGUMENT_SPEC, parsedArgs)
        : null
    ),
    [block.partialArguments, isRunning, parsedArgs]
  )
  const isError = block.status === 'error' || result.success === false || Boolean(result.error)
  const hintedOpenConfig = useMemo(() => resolveOpenConfigFromHint(result), [result])
  const legacyFocusPath = useMemo(() => resolveLegacyFocusPath(result, parsedArgs) || undefined, [result, parsedArgs])
  const summaryPath = hintedOpenConfig?.state.focus_path || legacyFocusPath
  const summary = useMemo(
    () => buildSummary(action, result, summaryPath ?? null, parsedArgs),
    [action, result, summaryPath, parsedArgs]
  )
  const detailMarkdown = useMemo(
    () => buildDetailMarkdown(action, result, parsedArgs),
    [action, result, parsedArgs]
  )
  const shouldRenderMutationDiff = action === 'write' || action === 'patch' || action === 'delete' || action === 'context_projection'
  const mutationDiffFiles = useMemo(() => {
    const normalized = normalizeDiffBlock({
      toolName: block.toolName,
      result,
      arguments: parsedArgs,
    })
    return normalized.files.length > 0 ? normalized.files : collectCorpusMutationDiffFiles(result)
  }, [block.toolName, parsedArgs, result])
  const mutationFieldRows = useMemo(
    () => collectMutationFieldRows(result),
    [result]
  )

  const handleOpenCorpus = useCallback(() => {
    const effectiveViewportScope = viewportScope || resolveViewportScopeForOpen()
    const { createViewportInstance, nodes, currentAI, processors } = readToolCallStoreSnapshot()
    if (typeof createViewportInstance !== 'function') return

    const processorIdFromExecutionContext = (() => {
      const fromNode = resolveProcessorIdFromGraphNodes(block.nodeId, nodes)
      if (fromNode) return fromNode
      const fromCurrentAI = resolveProcessorIdFromCurrentAI(block.nodeId, currentAI)
      if (fromCurrentAI) return fromCurrentAI
      return resolveProcessorIdFromProcessorName(block.processorName, processors)
    })()

    const processorId = resolveLegacyProcessorId(
      result,
      parsedArgs,
      asNonEmptyString(block.processorId) || processorIdFromExecutionContext
    )

    const openConfig = hintedOpenConfig ?? {
      title: 'Corpus',
      state: {
        view_mode: processorId ? 'graph' : 'dashboard',
        ...(processorId ? { processor_id: processorId } : {}),
        ...(summaryPath ? { focus_path: summaryPath } : {}),
      },
    }

    createViewportInstance(
      'corpus',
      applyViewportScopeState(openConfig.state, effectiveViewportScope),
      openConfig.title
    )
  }, [block.nodeId, block.processorId, block.processorName, hintedOpenConfig, parsedArgs, resolveViewportScopeForOpen, result, summaryPath, viewportScope])

  const listCount = Array.isArray(result.items) ? result.items.length : undefined
  const imprintKind = result.imprint?.kind
  const imprintProjection = result.imprint ? resolveItemProjection(result.imprint) : undefined
  const canExpand = !isRunning && Boolean(detailMarkdown)
  const operation = operationToken(action)
  const isStateTool = isStateOperation(action)
  const visualState = useMemo(
    () => resolveVisualState(action, result, parsedArgs, imprintProjection),
    [action, result, parsedArgs, imprintProjection]
  )
  const visualClasses = CORPUS_VISUAL_CLASSES[visualState.tone]
  const family = action === 'write' || action === 'patch' || action === 'delete' || action === 'context_projection'
    ? 'mutator' as const
    : 'inspector' as const
  const { mode, chrome } = useToolCallSegmentChrome(family)
  const visualStatus = isError ? 'error' : isRunning ? 'running' : 'done'

  const summarySignals = [
    visualState.label,
    typeof listCount === 'number' ? `${listCount} items` : null,
    imprintKind || null,
  ]

  return (
    <div
      className={buildToolCallFamilyRootClassName(chrome, family, visualStatus)}
      data-segment-family={family}
      data-segment-mode={mode}
      role="region"
      aria-label={`Corpus operation: ${meta.label}`}
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        icon={ToolIcon}
        label="Corpus"
        title="Corpus"
        canExpand={canExpand}
        expanded={expanded}
        onToggleExpanded={() => setExpanded(!expanded)}
        expandLabel="View detail"
        collapseLabel="Hide detail"
        after={
          <button
            onClick={handleOpenCorpus}
            className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-[var(--status-info-text)] transition-colors hover:bg-[var(--status-info-surface-hover)] hover:text-[var(--on-surface-control)]"
            title="Open corpus workspace"
          >
            Open
            <ArrowUpRight size={10} />
          </button>
        }
      >
        <span className={clsx('text-[9px] px-1 py-0.5 rounded border font-mono font-medium', isStateTool ? visualClasses.operationBadge : 'border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)]')}>
          {operation}
        </span>

        {visualState.label && (
          <span
            data-testid="corpus-state-pill"
            className={clsx('text-[9px] px-1 py-0.5 rounded border inline-flex items-center gap-0.5 font-mono font-medium', visualClasses.stateBadge)}
          >
            {visualState.label}
          </span>
        )}

        {isStateTool && (
          <>
            <span
              data-testid="corpus-projection-content-chip"
              className="text-[9px] px-1 py-0.5 rounded border border-[var(--status-success-border)] bg-[var(--status-success-surface)] text-[var(--status-success-text)] font-mono font-medium"
            >
              content {visualState.contentCount}
            </span>
            <span
              data-testid="corpus-projection-index-chip"
              className="text-[9px] px-1 py-0.5 rounded border border-[var(--status-info-border)] bg-[var(--status-info-surface)] text-[var(--status-info-text)] font-mono font-medium"
            >
              index {visualState.indexCount}
            </span>
            <span
              data-testid="corpus-projection-none-chip"
              className="text-[9px] px-1 py-0.5 rounded border border-[var(--status-danger-border)] bg-[var(--status-danger-surface)] text-[var(--status-danger-text)] font-mono font-medium"
            >
              none {visualState.noneCount}
            </span>
          </>
        )}

        {typeof listCount === 'number' && (
          <span className="text-[9px] px-1 py-0.5 rounded border border-ide-border/70 text-ide-muted bg-ide-panel font-mono font-medium">
            {listCount} items
          </span>
        )}

        {imprintKind && (
          <span className="text-[9px] px-1 py-0.5 rounded border border-ide-border/70 text-ide-muted bg-ide-panel font-mono font-medium">
            {imprintKind}
          </span>
        )}
      </ToolCallSegmentHeader>

      <ToolCallFamilySignals family={family} items={summarySignals} />

      <div className={clsx('mt-1 text-[11px] break-words', isError ? 'text-red-300' : 'text-ide-text')}>
        {summary}
      </div>

      {!isRunning && summaryPath && (
        <div className="mt-1 text-[10px] truncate" title={summaryPath}>
          {shortenPath(summaryPath, 96)}
        </div>
      )}

      {isRunning && liveDraft?.body?.text ? (
        <LiveDraftStrip
          text={liveDraft.body.text}
          label={liveDraft.header.path ? shortenPath(liveDraft.header.path, 48) : null}
          labelTitle={liveDraft.header.path}
          meter={formatDraftMeter(liveDraft.body.text)}
          maxHeightClassName="max-h-32"
          testId="corpus-live-draft"
        />
      ) : null}

      <DisclosureMotion open={expanded} className="mt-1.5" bodyClassName="space-y-1.5">
        <div className={buildToolCallFamilySubtlePanelClassName(chrome, family)}>
          <MarkdownRenderer content={detailMarkdown} className={CORPUS_DETAIL_MARKDOWN_CLASS} disableCustomProfile showLinkCards={false} />

          {shouldRenderMutationDiff && mutationDiffFiles.length > 0 && (
            <div className="space-y-2 mt-2" data-testid="corpus-mutation-diff">
              {mutationDiffFiles.map((entry) => (
                <div key={entry.id} className="rounded border border-ide-border/70 overflow-hidden">
                  <div className="px-2 py-1 flex items-center gap-2 text-[11px] min-w-0">
                    <span className="font-medium text-ide-text truncate">{entry.path || 'Corpus mutation'}</span>
                    <span className="ml-auto text-[10px] text-emerald-300">+{entry.stats.added}</span>
                    <span className="text-[10px] text-rose-300">-{entry.stats.removed}</span>
                  </div>
                  <UnifiedDiffTable
                    diff={entry.diff}
                    rows={buildUnifiedDiffRows(entry.diff)}
                    virtualized
                    virtualizeThreshold={CORPUS_INLINE_DIFF_VIRTUALIZE_THRESHOLD}
                    virtualRowHeight={24}
                    virtualOverscan={16}
                    onShowFullDiff={handleOpenCorpus}
                    showFullDiffLabel="Open corpus workspace"
                  />
                </div>
              ))}
            </div>
          )}

          {mutationFieldRows.length > 0 && (
            <div className="rounded border border-ide-border/70 overflow-hidden mt-2" data-testid="corpus-field-diff">
              <div className="px-2 py-1 text-[11px] font-medium text-ide-text">Field diff</div>
              <div className="divide-y divide-ide-border/50">
                {mutationFieldRows.slice(0, 16).map((row, index) => (
                  <div key={`${row.label}-${index}`} className="grid grid-cols-[120px_1fr_1fr] gap-2 px-2 py-1 text-[10px] text-ide-muted">
                    <span className="font-medium text-ide-text truncate">{row.label}</span>
                    <span className="truncate" title={formatMutationValue(row.before)}>{formatMutationValue(row.before)}</span>
                    <span className="truncate" title={formatMutationValue(row.after)}>{formatMutationValue(row.after)}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </DisclosureMotion>
    </div>
  )
}

export default memo(CorpusStyle)
