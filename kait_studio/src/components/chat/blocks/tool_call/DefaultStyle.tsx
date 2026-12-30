import { memo, useCallback, useDeferredValue, useEffect, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { Wrench } from 'lucide-react'
import clsx from 'clsx'
import MediaPreviewSkeleton from '../MediaPreviewSkeleton'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { getThemedToolIconStyle, isThemedToolIconUrl, ThemedToolIcon } from '../../../common/ThemedToolIcon'
import useStore from '../../../../stores/useStore'
import {
  buildToolResultJsonDisplay,
  buildToolResultMarkdown,
  extractAllToolResultMediaPreviews,
  isMetadataOnlyVideoWindowRecord,
  summarizeGenericToolResultPayload,
  type ToolResultMediaPreview,
} from './resultRender'
import { resolveToolSkeletonState, type ToolVisualStatus } from './skeletonState'
import { isToolResultInterruptedPayload } from '../../utils/toolResultFailure'
import {
  buildToolCallErrorRowClassName,
  useToolCallSegmentChrome,
} from './segmentChrome'
import {
  ToolCallFamilySignals,
  buildToolCallFamilyRootClassName,
} from './toolCallVisualGrammar'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { ToolResultMediaCarousel } from './ToolResultMediaCarousel'
import { VideoMetadataSummary } from './VideoWindowReceipt'
import { DisclosureMotion } from '../../../ui/DisclosureMotion'

export interface ToolCallBlock {
  toolName?: string
  iconUrl?: string
  icon_url?: string
  completed?: boolean
  status?: 'running' | 'completed' | 'error' | string
  outputType?: 'image' | 'video' | 'audio' | string
  renderSlot?: 'tool_call' | 'skeleton' | 'tool_output' | string
  preview?: string
  progress?: number
  statusMessage?: string
  estimatedTime?: number
  startTime?: number
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  result?: unknown
  resultProjection?: Record<string, unknown>
  [key: string]: unknown
}

export interface DefaultStyleProps {
  block: ToolCallBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface ResolvedToolDefinition {
  display_name?: string
  displayName?: string
  icon_url?: string
  metadata?: {
    icon_url?: string
    [key: string]: unknown
  }
  [key: string]: unknown
}

interface ToolResultRenderProfile {
  mediaEmbedCount: number
  externalLinkCount: number
  isHeavyRichResult: boolean
}

const HEAVY_TOOL_RESULT_MEDIA_THRESHOLD = 24
const HEAVY_TOOL_RESULT_LINK_THRESHOLD = 40
const HEAVY_TOOL_RESULT_MARKDOWN_LENGTH_THRESHOLD = 12000
const REQUEST_PREVIEW_MAX_DEPTH = 5
const REQUEST_SIGNAL_VALUE_MAX_LENGTH = 72
const SENSITIVE_REQUEST_KEY_PATTERN = /(api[_-]?key|access[_-]?token|refresh[_-]?token|auth(?:orization)?|bearer|cookie|credential|secret|password|private[_-]?key)/i
const REQUEST_SIGNAL_KEYS = [
  'action',
  'operation',
  'path',
  'source',
  'destination',
  'url',
  'query',
  'q',
  'content_pattern',
  'name',
  'command',
] as const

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

function truncateSignalValue(value: string, maxLength = REQUEST_SIGNAL_VALUE_MAX_LENGTH): string {
  const singleLine = value.replace(/\s+/g, ' ').trim()
  if (singleLine.length <= maxLength) return singleLine
  return `${singleLine.slice(0, Math.max(0, maxLength - 1))}…`
}

function resolveRequestPayload(block: ToolCallBlock): Record<string, unknown> | null {
  if (isRecord(block.arguments)) return block.arguments
  if (isRecord(block.toolArgs)) return block.toolArgs
  return null
}

function sanitizeRequestValue(
  value: unknown,
  keyHint: string,
  depth: number,
  seen: WeakSet<object>
): unknown {
  if (SENSITIVE_REQUEST_KEY_PATTERN.test(keyHint)) return '[redacted]'
  if (depth > REQUEST_PREVIEW_MAX_DEPTH) return '[depth limited]'
  if (value === null || value === undefined) return value
  if (typeof value !== 'object') return value
  if (seen.has(value)) return '[circular]'
  seen.add(value)

  if (Array.isArray(value)) {
    return value.map((entry) => sanitizeRequestValue(entry, keyHint, depth + 1, seen))
  }

  const output: Record<string, unknown> = {}
  Object.entries(value as Record<string, unknown>).forEach(([key, entry]) => {
    output[key] = sanitizeRequestValue(entry, key, depth + 1, seen)
  })
  return output
}

function toToolRequestJsonPreview(payload: Record<string, unknown> | null): string | null {
  if (!payload || Object.keys(payload).length === 0) return null
  const sanitized = sanitizeRequestValue(payload, 'request', 0, new WeakSet())
  const serialized = JSON.stringify(sanitized, null, 2)
  return serialized && serialized !== '{}' ? serialized : null
}

function collectRequestSignalLines(payload: Record<string, unknown> | null): Array<{ key: string; value: string }> {
  if (!payload) return []
  const lines: Array<{ key: string; value: string }> = []

  for (const key of REQUEST_SIGNAL_KEYS) {
    if (!(key in payload)) continue
    if (SENSITIVE_REQUEST_KEY_PATTERN.test(key)) continue
    const text = toText(payload[key])
    if (!text) continue
    lines.push({ key, value: truncateSignalValue(text) })
    if (lines.length >= 3) break
  }

  return lines
}

function isIconUrl(value: string): boolean {
  return value.startsWith('http://') || value.startsWith('https://') || value.startsWith('/') || value.startsWith('data:image/')
}

function isEmojiIcon(value: string): boolean {
  return Boolean(value && /\p{Extended_Pictographic}|\p{Emoji}/u.test(value) && value.length <= 4)
}

function titleCaseToolName(toolName?: string): string {
  if (!toolName) return 'tool'
  return toolName
    .replace(/[_-]+/g, ' ')
    .trim()
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

function normalizeLabelIdentity(value?: string | null): string {
  return String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[_-]+/g, ' ')
    .replace(/\s+/g, ' ')
}

function extractEnvelopeError(source: Record<string, unknown>): string | null {
  // A call cut off before a durable result: the synthetic closure carries an
  // error object, but "started, outcome unknown" is not a confirmed failure.
  if (isToolResultInterruptedPayload(source)) return null
  const direct = toText(source.error_message) || toText(source.error)
  if (direct) return direct
  if (isRecord(source.error)) {
    return toText(source.error.message) || toText(source.error.code)
  }
  return null
}

interface BrowserAuthorityIssue {
  title: string
  summary: string
  mismatchFields: string[]
  requested: Record<string, unknown> | null
  actual: Record<string, unknown> | null
}

function extractMismatchFields(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.map((entry) => toText(entry)).filter((entry): entry is string => Boolean(entry))
}

function formatMismatchSummary(fields: string[]): string {
  if (!fields.length) return 'Scope mismatch detected'
  return `Scope mismatch · ${fields.join(', ')}`
}

function extractBrowserAuthorityIssue(source: Record<string, unknown>): BrowserAuthorityIssue | null {
  const scopeConflict = isRecord(source.scope_conflict) ? source.scope_conflict : null
  if (scopeConflict) {
    const mismatchFields = extractMismatchFields(scopeConflict.mismatch_fields)
    return {
      title: 'Browser authority conflict',
      summary: toText(source.possible_root_cause) || toText(scopeConflict.summary) || formatMismatchSummary(mismatchFields),
      mismatchFields,
      requested: isRecord(scopeConflict.requested) ? scopeConflict.requested : null,
      actual: isRecord(scopeConflict.actual) ? scopeConflict.actual : null,
    }
  }

  const scopeMismatch = isRecord(source.scope_mismatch) ? source.scope_mismatch : null
  if (!scopeMismatch) return null
  const mismatchFields = extractMismatchFields(scopeMismatch.mismatch_fields)
  return {
    title: 'Browser scope mismatch',
    summary: formatMismatchSummary(mismatchFields),
    mismatchFields,
    requested: isRecord(scopeMismatch.requested) ? scopeMismatch.requested : null,
    actual: isRecord(scopeMismatch.actual) ? scopeMismatch.actual : null,
  }
}

function extractEnvelopeMeta(source: Record<string, unknown>): Record<string, unknown> {
  const next: Record<string, unknown> = {}
  for (const key of ['error', 'error_message', 'error_code', 'scope_conflict', 'scope_mismatch', 'possible_root_cause']) {
    if (key in source) next[key] = source[key]
  }
  return next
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

function parsePayload(result: unknown): { payload: Record<string, unknown>; rawText: string | null; errorText: string | null } {
  if (typeof result === 'string') {
    const parsed = parseJsonSafely(result)
    if (Array.isArray(parsed)) {
      return { payload: { result: parsed }, rawText: null, errorText: null }
    }
    if (isRecord(parsed)) {
      const envelopeError = extractEnvelopeError(parsed)
      const envelopeMeta = extractEnvelopeMeta(parsed)
      if (isRecord(parsed.data)) {
        return { payload: { ...parsed.data, ...envelopeMeta }, rawText: null, errorText: envelopeError }
      }
      if (Array.isArray(parsed.data)) {
        const meta = isRecord(parsed.meta) ? parsed.meta : undefined
        return {
          payload: { results: parsed.data, ...(meta ? { meta } : {}), ...envelopeMeta },
          rawText: null,
          errorText: envelopeError,
        }
      }
      return { payload: parsed, rawText: null, errorText: envelopeError }
    }
    return { payload: {}, rawText: toText(parsed), errorText: null }
  }

  if (Array.isArray(result)) {
    return { payload: { result }, rawText: null, errorText: null }
  }

  if (isRecord(result)) {
    const envelopeError = extractEnvelopeError(result)
    const envelopeMeta = extractEnvelopeMeta(result)
    if (isRecord(result.data)) {
      return { payload: { ...result.data, ...envelopeMeta }, rawText: null, errorText: envelopeError }
    }
    if (Array.isArray(result.data)) {
      const meta = isRecord(result.meta) ? result.meta : undefined
      return {
        payload: { results: result.data, ...(meta ? { meta } : {}), ...envelopeMeta },
        rawText: null,
        errorText: envelopeError,
      }
    }
    return { payload: result, rawText: null, errorText: envelopeError }
  }

  if (typeof result === 'number' || typeof result === 'boolean') {
    return { payload: { result }, rawText: null, errorText: null }
  }

  return { payload: {}, rawText: null, errorText: null }
}

function resolveResultValue(payload: Record<string, unknown>, rawText: string | null): unknown {
  if (payload.result !== undefined) return payload.result
  if (payload.output !== undefined) return payload.output
  if (payload.text !== undefined) return payload.text
  if (payload.content !== undefined) return payload.content
  if (payload.markdown !== undefined) return payload.markdown
  if (Object.keys(payload).length > 0) return payload
  return rawText
}

function collectDetailLines(payload: Record<string, unknown>): Array<{ key: string; value: string }> {
  const detailKeys = [
    ['status', payload.status],
    ['code', payload.code],
    ['id', payload.id],
    ['path', payload.path],
    ['url', payload.url],
    ['provider', payload.provider],
  ] as const

  const lines: Array<{ key: string; value: string }> = []
  detailKeys.forEach(([key, value]) => {
    const text = toText(value)
    if (!text) return
    lines.push({ key, value: text })
  })
  return lines
}

function hasSummarySource(payload: Record<string, unknown>, rawText: string | null): boolean {
  return rawText !== null || Object.keys(payload).length > 0
}

function resolveLifecycleSummary(block: ToolCallBlock, status: ToolVisualStatus): string | null {
  const statusMessage = toText(block.statusMessage)
  if (statusMessage) return statusMessage
  if (status === 'running' && typeof block.progress === 'number' && Number.isFinite(block.progress)) {
    return `Progress ${Math.round(block.progress)}%`
  }
  return null
}

function resolveToolIcon(block: ToolCallBlock, toolDefinition: ResolvedToolDefinition | null): string | null {
  const candidates = [
    typeof block.iconUrl === 'string' ? block.iconUrl.trim() : '',
    typeof block.icon_url === 'string' ? block.icon_url.trim() : '',
    typeof toolDefinition?.icon_url === 'string' ? toolDefinition.icon_url.trim() : '',
    typeof toolDefinition?.metadata?.icon_url === 'string' ? toolDefinition.metadata.icon_url.trim() : '',
  ]

  for (const candidate of candidates) {
    if (!candidate) continue
    return candidate
  }
  return null
}

function profileToolResultMarkdown(markdown: string | null): ToolResultRenderProfile {
  if (!markdown) {
    return {
      mediaEmbedCount: 0,
      externalLinkCount: 0,
      isHeavyRichResult: false,
    }
  }

  const imageCount = markdown.match(/!\[[^\]]*]\([^)]+\)/g)?.length ?? 0
  const mediaLinkCount = markdown.match(/\[(?:Video Source|Audio Source)[^\]]*]\([^)]+\)/g)?.length ?? 0
  const externalLinkCount = markdown.match(/\[[^\]]+\]\((https?:\/\/[^)]+)\)/g)?.length ?? 0
  const mediaEmbedCount = imageCount + mediaLinkCount
  const isHeavyRichResult = (
    mediaEmbedCount >= HEAVY_TOOL_RESULT_MEDIA_THRESHOLD
    || externalLinkCount >= HEAVY_TOOL_RESULT_LINK_THRESHOLD
    || (
      markdown.length >= HEAVY_TOOL_RESULT_MARKDOWN_LENGTH_THRESHOLD
      && mediaEmbedCount + externalLinkCount >= 16
    )
  )

  return {
    mediaEmbedCount,
    externalLinkCount,
    isHeavyRichResult,
  }
}

function renderToolResultMediaPreviews(previews: ToolResultMediaPreview[]) {
  return (
    <ToolResultMediaCarousel
      previews={previews}
      className="mt-1.5"
      ariaLabel="Tool result media previews"
    />
  )
}

function isGeneratedMediaToolCall(
  block: ToolCallBlock,
  preview: ToolResultMediaPreview | null
): boolean {
  if (!preview || preview.kind !== 'image') return false
  const toolName = String(block.toolName || '').trim().toLowerCase()
  const outputType = String(block.outputType || '').trim().toLowerCase()
  const renderSlot = String(block.renderSlot || '').trim().toLowerCase()
  const templateOverride = String(block.templateOverride || '').trim().toLowerCase()
  const identity = [toolName, outputType, renderSlot, templateOverride].filter(Boolean).join(' ')

  if (!identity) return false
  if (/\bimage[_ -]?generation\b/.test(identity)) return true
  if (/\bgenerate[_ -]?image\b/.test(identity)) return true
  if (/\btext[_ -]?to[_ -]?image\b/.test(identity)) return true
  if (/\bimage[_ -]?gen\b/.test(identity)) return true
  return outputType === 'image' && /generate|generation/.test(toolName)
}

function pluralizeMediaKind(kind: ToolResultMediaPreview['kind'], count: number): string {
  if (kind === 'audio') return count === 1 ? 'audio file' : 'audio files'
  if (kind === 'document') return count === 1 ? 'file' : 'files'
  return count === 1 ? kind : `${kind}s`
}

function GeneratedMediaReceipt({
  preview,
  count,
  onExpand,
}: {
  preview: ToolResultMediaPreview
  count: number
  onExpand: () => void
}) {
  const safeCount = Math.max(1, count)
  const mediaLabel = pluralizeMediaKind(preview.kind, safeCount)
  const readyLabel = safeCount === 1
    ? `${mediaLabel.charAt(0).toUpperCase()}${mediaLabel.slice(1)} ready`
    : `${safeCount} ${mediaLabel} ready`

  return (
    <button
      type="button"
      onClick={onExpand}
      aria-label={`${readyLabel}. Expand for preview and download`}
      title="Expand for preview and download"
      className="mt-1.5 inline-flex max-w-full items-center gap-2 rounded-full bg-[var(--accent-palette-surface-soft)] px-2.5 py-1 text-left text-[11px] transition-colors hover:bg-[var(--accent-palette-tag-bg)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
    >
      <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-success-text)]" />
      <span className="shrink-0 font-medium">{readyLabel}</span>
      <span className="min-w-0 truncate text-ide-muted">Expand for preview and download</span>
    </button>
  )
}

function DefaultStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: DefaultStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const [hasPreparedExpandedContent, setHasPreparedExpandedContent] = useState(false)
  const [renderRichResult, setRenderRichResult] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const deferredExpanded = useDeferredValue(expanded)
  const getToolByName = useStore((state) => (state as any).getToolByName as ((toolName: string) => ResolvedToolDefinition | null) | undefined)
  const family = 'execution' as const
  const { mode, chrome } = useToolCallSegmentChrome(family)

  const { payload, rawText, errorText } = useMemo(() => parsePayload(block.result), [block.result])
  const requestPayload = useMemo(() => resolveRequestPayload(block), [block])
  const requestSignalLines = useMemo(() => collectRequestSignalLines(requestPayload), [requestPayload])
  const requestJson = useMemo(() => toToolRequestJsonPreview(requestPayload), [requestPayload])
  const payloadErrorText = useMemo(() => extractEnvelopeError(payload), [payload])
  const browserAuthorityIssue = useMemo(() => extractBrowserAuthorityIssue(payload), [payload])
  const resultValue = useMemo(() => resolveResultValue(payload, rawText), [payload, rawText])
  const hasError = Boolean(errorText || payloadErrorText || browserAuthorityIssue || block.status === 'error')
  const skeletonState = useMemo(
    () => resolveToolSkeletonState(block, hasError),
    [block, hasError]
  )
  const status = skeletonState.status
  const visibleRequestJson = requestJson
  const detailLines = useMemo(
    () => collectDetailLines(payload),
    [payload]
  )
  const mediaPreviews = useMemo(() => extractAllToolResultMediaPreviews(resultValue), [resultValue])
  const assetResult = !hasError && status === 'done' && block.toolName === 'assets'
  const showsWindow = assetResult && mediaPreviews.length > 0
    && mediaPreviews.every((preview) => preview.kind === 'video' && preview.videoWindow)
  const infoAsset = assetResult && isMetadataOnlyVideoWindowRecord(resultValue) && isRecord(resultValue)
    && Array.isArray(resultValue.assets) ? resultValue.assets[0] : null
  const showsInfo = isRecord(infoAsset) && isRecord(infoAsset.video_metadata)
  const semanticSummary = useMemo(() => {
    if (!hasSummarySource(payload, rawText)) return null
    if ((showsWindow || showsInfo) && !payload.message && !payload.summary) return null
    return summarizeGenericToolResultPayload(payload, rawText)
  }, [payload, rawText, showsWindow, showsInfo])
  const lifecycleSummary = useMemo(
    () => resolveLifecycleSummary(block, status),
    [block, status]
  )
  const summaryText = hasError ? (browserAuthorityIssue?.summary || null) : (semanticSummary || lifecycleSummary)
  const primaryMediaPreview = mediaPreviews[0] || null
  const resultMarkdown = useMemo(() => buildToolResultMarkdown(resultValue), [resultValue])
  const resultRenderProfile = useMemo(() => profileToolResultMarkdown(resultMarkdown), [resultMarkdown])
  const generatedMediaReceipt = isGeneratedMediaToolCall(block, primaryMediaPreview)
  const generatedMediaReceiptCount = primaryMediaPreview
    ? Math.max(1, resultRenderProfile.mediaEmbedCount || 0)
    : 0
  const resultJson = useMemo(() => buildToolResultJsonDisplay(resultValue), [resultValue])
  const payloadJson = useMemo(() => {
    const source = Object.keys(payload).length > 0 ? payload : block.result
    return buildToolResultJsonDisplay(source)
  }, [block.result, payload])
  const showPayloadJson = useMemo(() => {
    if (!payloadJson) return false
    return payloadJson.text !== resultJson?.text
  }, [payloadJson, resultJson])
  const canExpand = Boolean(visibleRequestJson || detailLines.length > 0 || resultMarkdown || resultJson || payloadJson || primaryMediaPreview)
  const resolvedSkeletonOutputType = skeletonState.skeletonKind === 'default' ? undefined : skeletonState.skeletonKind
  const toolDefinition = useMemo(
    () => (block.toolName && typeof getToolByName === 'function' ? getToolByName(block.toolName) : null),
    [block.toolName, getToolByName]
  )
  const toolIcon = useMemo(() => resolveToolIcon(block, toolDefinition), [block, toolDefinition])
  const toolLabel = useMemo(
    () => toolDefinition?.display_name || toolDefinition?.displayName || titleCaseToolName(block.toolName),
    [block.toolName, toolDefinition]
  )
  const secondaryToolName = useMemo(() => {
    if (!block.toolName) return null
    const normalizedDisplay = normalizeLabelIdentity(toolLabel)
    const normalizedToolName = normalizeLabelIdentity(titleCaseToolName(block.toolName))
    if (!normalizedDisplay || normalizedDisplay === normalizedToolName) return null
    return block.toolName
  }, [block.toolName, toolLabel])
  const handleToggleExpanded = useCallback(() => {
    setExpanded((value) => !value)
  }, [setExpanded])
  const handleExpandGeneratedMedia = useCallback(() => {
    setExpanded(true)
  }, [setExpanded])

  useEffect(() => {
    if (deferredExpanded) {
      setHasPreparedExpandedContent(true)
    }
  }, [deferredExpanded])

  useEffect(() => {
    if (!expanded) {
      setHasPreparedExpandedContent(false)
      setRenderRichResult(false)
    }
  }, [expanded])

  useEffect(() => {
    setHasPreparedExpandedContent(false)
    setRenderRichResult(false)
  }, [block.result])

  if (skeletonState.showSkeleton && skeletonState.isMedia) {
    return (
      <div className="py-2">
        <MediaPreviewSkeleton
          outputType={resolvedSkeletonOutputType}
          preview={block.preview}
          progress={block.progress}
          status={block.status}
          statusMessage={block.statusMessage}
          estimatedTime={block.estimatedTime}
          startTime={block.startTime}
        />
      </div>
    )
  }

  // The receipt already identifies the file and selection. Keep the complete
  // request in details instead of repeating an abbreviated path on every row.
  const familySignals = [...requestSignalLines, ...detailLines]
    .filter((line) => !(showsWindow || showsInfo) || (line.key !== 'action' && line.key !== 'source'))
    .slice(0, 3)
    .map((line) => `${line.key} ${line.value}`)

  // Test contract helper: flex w-full max-w-full min-w-0 items-start gap-2
  return (
    <div className={buildToolCallFamilyRootClassName(chrome, family, status)} data-segment-family={family} data-segment-mode={mode}>
      <ToolCallSegmentHeader
        chrome={chrome}
        status={status}
        label={toolLabel}
        title={toolLabel}
        iconAriaLabel={`${toolLabel} icon`}
        renderIcon={({ className, size }) => {
          if (toolIcon && isThemedToolIconUrl(toolIcon)) {
            return (
              <ThemedToolIcon
                iconUrl={toolIcon}
                className={className}
                style={getThemedToolIconStyle(toolIcon)}
              />
            )
          }
          if (toolIcon && isIconUrl(toolIcon)) {
            return <img src={toolIcon} alt={`${toolLabel} icon`} className={clsx(className, 'object-contain')} loading="lazy" decoding="async" />
          }
          if (toolIcon && isEmojiIcon(toolIcon)) {
            return <span className="text-sm leading-none">{toolIcon}</span>
          }
          return <Wrench size={size} className={className} />
        }}
        canExpand={status !== 'running' && canExpand}
        expanded={expanded}
        onToggleExpanded={handleToggleExpanded}
        expandLabel={`View detail for ${toolLabel}`}
        collapseLabel={`Hide detail for ${toolLabel}`}
        expandTitle="View detail"
        collapseTitle="Hide detail"
      >
        {secondaryToolName && (
          <>
            <span className="text-[10px]">·</span>
            <span className={chrome.secondaryLabelClassName}>{secondaryToolName}</span>
          </>
        )}
      </ToolCallSegmentHeader>

      {showsInfo && <VideoMetadataSummary asset={infoAsset} />}
      {summaryText ? (
        <div className={chrome.summaryClassName}>{summaryText}</div>
      ) : null}
      {!summaryText && status === 'error' ? null : <ToolCallFamilySignals family={family} items={familySignals} />}
      {!hasError && status !== 'running' && mediaPreviews.length > 0 && !generatedMediaReceipt ? renderToolResultMediaPreviews(mediaPreviews) : null}
      {!hasError && status !== 'running' && primaryMediaPreview && generatedMediaReceipt && !expanded ? (
        <GeneratedMediaReceipt
          preview={primaryMediaPreview}
          count={generatedMediaReceiptCount}
          onExpand={handleExpandGeneratedMedia}
        />
      ) : null}

      {status === 'error' ? (
        <div className={clsx(buildToolCallErrorRowClassName(chrome), 'mt-1.5 space-y-1')}>
          <div className="text-[11px] font-medium leading-4">{browserAuthorityIssue?.summary || errorText || payloadErrorText || 'unknown error'}</div>
          {browserAuthorityIssue?.mismatchFields.length ? (
            <div className="text-[10.5px] leading-4 text-amber-100/80">
              {browserAuthorityIssue.title} · {browserAuthorityIssue.mismatchFields.join(', ')}
            </div>
          ) : null}
        </div>
      ) : null}

      {status !== 'running' && canExpand && (
        <DisclosureMotion open={expanded} className="mt-1.5" bodyClassName="space-y-1.5">
          {!deferredExpanded && !hasPreparedExpandedContent && (
            <div className={clsx(chrome.panelClassName, 'text-[11px] text-ide-muted')}>
              Preparing result...
            </div>
          )}

          {(deferredExpanded || hasPreparedExpandedContent) && (
            <>

          {visibleRequestJson && (
            <details className={chrome.subtlePanelClassName} open={!resultMarkdown && !resultJson}>
              <summary className="cursor-pointer text-[11px] font-medium text-ide-muted">Request</summary>
              <div className="mt-1 max-h-56 overflow-auto text-[11px] text-ide-text">
                <MarkdownRenderer content={`\`\`\`json\n${visibleRequestJson}\n\`\`\``} className="text-[11px] text-ide-text" />
              </div>
            </details>
          )}

          {detailLines.length > 0 && (
            <div className={clsx(chrome.panelClassName, 'text-[11px]')}>
              {detailLines.map((line) => (
                <div key={line.key} className="flex items-start gap-2">
                  <span className="text-ide-muted w-16 shrink-0">{line.key}</span>
                  <span className="text-ide-text break-all">{line.value}</span>
                </div>
              ))}
            </div>
          )}

          {browserAuthorityIssue && (
            <div className={clsx(chrome.panelClassName, 'text-[11px] border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)]')}>
              <div className="mb-1 font-medium text-[color:var(--status-warning-text)]">{browserAuthorityIssue.title}</div>
              <div className="break-words text-[color:var(--status-warning-text-muted)]">{browserAuthorityIssue.summary}</div>
              {browserAuthorityIssue.requested && (
                <div className="mt-2 text-[color:var(--status-warning-text)]">
                  <span className="text-ide-muted mr-2">requested</span>
                  <span className="break-all">{JSON.stringify(browserAuthorityIssue.requested)}</span>
                </div>
              )}
              {browserAuthorityIssue.actual && (
                <div className="mt-1 text-[color:var(--status-warning-text)]">
                  <span className="text-ide-muted mr-2">actual</span>
                  <span className="break-all">{JSON.stringify(browserAuthorityIssue.actual)}</span>
                </div>
              )}
            </div>
          )}

          {!resultMarkdown && mediaPreviews.length > 0 && (
            <div className={chrome.panelClassName}>
              <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">Result</div>
              {renderToolResultMediaPreviews(mediaPreviews)}
            </div>
          )}

          {resultMarkdown && (
            <div className={chrome.panelClassName}>
              <div className="mb-1 flex items-center justify-between gap-3">
                <div className="text-[10px] uppercase tracking-wide text-ide-muted">
                  Result
                </div>
                {resultRenderProfile.isHeavyRichResult && !renderRichResult && (
                  <button
                    type="button"
                    onClick={() => setRenderRichResult(true)}
                    className="text-[10px] font-medium uppercase tracking-wide text-[var(--accent-palette-tag-fg)] transition-colors hover:text-[var(--accent-primary-hover)]"
                  >
                    Render rich result
                  </button>
                )}
              </div>
              {resultRenderProfile.isHeavyRichResult && !renderRichResult ? (
                <>
                  <div className="mb-2 rounded border border-[var(--accent-palette-tag-border)] bg-[var(--accent-palette-surface-soft)] px-2 py-1.5 text-[11px]">
                    Rich preview is paused for this large result to keep chat expansion responsive.
                  </div>
                  <div className="max-h-64 overflow-auto pr-1">
                    <pre className="whitespace-pre-wrap break-words text-[11px] leading-5 text-ide-text">
                      {resultMarkdown}
                    </pre>
                  </div>
                </>
              ) : (
                <div className="max-h-64 overflow-auto pr-1">
                  <MarkdownRenderer
                    content={resultMarkdown}
                    className="text-[11px] [&_[data-markdown-image-card]]:w-full [&_[data-markdown-image-card]]:max-w-[18rem] [&_[data-markdown-image-card]_img]:max-h-[18rem]"
                    showLinkCards={false}
                    disableCustomProfile
                  />
                </div>
              )}
            </div>
          )}

          {resultJson && (
            <details className={chrome.subtlePanelClassName} open={!primaryMediaPreview}>
              <summary className="cursor-pointer text-[11px] text-ide-muted">{resultJson.label}</summary>
              <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-ide-border/35 bg-ide-bg/[0.18] p-2 font-mono text-[11px] leading-5">
                {resultJson.text}
              </pre>
            </details>
          )}

          {showPayloadJson && payloadJson && (
            <details className={chrome.subtlePanelClassName}>
              <summary className="cursor-pointer text-[11px] text-ide-muted">Structured payload</summary>
              <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-md border border-ide-border/35 bg-ide-bg/[0.18] p-2 font-mono text-[11px] leading-5">
                {payloadJson.text}
              </pre>
            </details>
          )}
            </>
          )}
        </DisclosureMotion>
      )}
    </div>
  )
}

export default memo(DefaultStyle)
