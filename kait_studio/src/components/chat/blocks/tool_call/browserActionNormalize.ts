import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import type {
  BrowserActionKind,
  BrowserActionViewModel,
  BrowserEvidence,
  BrowserInteractionKind,
  BrowserPageState,
  BrowserSegmentStatus,
  BrowserTimelineAction,
  BrowserToolBlock,
} from './browserActionTypes'

const SENSITIVE_KEY_PATTERN = /(authorization|access[_-]?token|api[_-]?key|password|passwd|secret|cookie|session[_-]?token|bearer)/i
const TEXT_LIKE_INPUT_KINDS = new Set(['type', 'fill', 'set', 'upload', 'select_copy_to_asset'])
const DEFAULT_DEBUG_MAX_CHARS = 12000

interface ParsedBrowserPayload {
  payload: Record<string, unknown>
  parts: Array<Record<string, unknown>>
  rawText: string | null
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return isRecord(value) ? value : null
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed ? trimmed : null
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

function toBoolean(value: unknown): boolean | undefined {
  if (typeof value === 'boolean') return value
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase()
    if (normalized === 'true') return true
    if (normalized === 'false') return false
  }
  return undefined
}

function isPendingConnectionPayload(payload: Record<string, unknown>): boolean {
  const normalizedStatus = String(payload.status || '').trim().toLowerCase()
  return normalizedStatus === 'pending_connection' || toBoolean(payload.pending_connection) === true
}

function formatDurationMs(value: unknown): string | null {
  const milliseconds = toNumber(value)
  if (milliseconds === null) return toText(value)
  if (milliseconds >= 1000 && milliseconds % 1000 === 0) return `${milliseconds / 1000}s`
  return `${milliseconds}ms`
}

function resolvePendingMessage(payload: Record<string, unknown>): string | undefined {
  const recovery = asRecord(payload.recovery)
  if (isPendingConnectionPayload(payload)) {
    const message = toText(payload.message) || toText(payload.summary)
    if (message && /bounded|no longer waiting|do not poll|retry once|isolated/i.test(message)) {
      return message
    }
    const fallback = toText(recovery?.fallback_action) || "browser.open(runtime='isolated')"
    const waitBudget = formatDurationMs(recovery?.wait_timeout_ms)
    const budget = waitBudget ? ` after the ${waitBudget} visible-bridge wait` : ''
    return `Visible browser bridge is not attached${budget}; this is a bounded readiness result, not an active wait. Do not poll indefinitely—focus or mount the Studio browser viewport and retry once, or stop/reuse the pending session or use ${fallback}.`
  }
  return toText(payload.message) || toText(payload.summary) || toText(recovery?.next_action) || undefined
}

function parseJsonSafely(raw: string): unknown {
  const trimmed = raw.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return raw
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    return raw
  }
}

function normalizeBrowserAction(value: unknown): BrowserActionKind {
  const normalized = String(value || '').trim().toLowerCase()
  if (!normalized) return 'unknown'
  return normalized as BrowserActionKind
}

function normalizeBrowserKind(value: unknown): BrowserInteractionKind | undefined {
  const normalized = String(value || '').trim()
  return normalized ? normalized : undefined
}

function clipText(value: string, limit: number = 180): string {
  const compact = value.replace(/\s+/g, ' ').trim()
  if (compact.length <= limit) return compact
  return `${compact.slice(0, Math.max(0, limit - 1))}…`
}

function deriveDomain(url: string | null | undefined): string | undefined {
  if (!url) return undefined
  try {
    const parsed = new URL(url)
    return parsed.hostname || undefined
  } catch {
    const withoutProtocol = url.replace(/^[a-z][a-z0-9+.-]*:\/\//i, '')
    const first = withoutProtocol.split(/[/?#]/)[0]
    return first || undefined
  }
}

function parseBrowserPayload(result: unknown): ParsedBrowserPayload {
  const parsed = typeof result === 'string' ? parseJsonSafely(result) : result
  if (Array.isArray(parsed)) {
    const records = parsed.filter(isRecord)
    const textPart = records.find((part) => part.type === 'text' && typeof part.text === 'string')
    const structured = textPart?.text ? parseJsonSafely(String(textPart.text)) : null
    if (isRecord(structured)) {
      return { payload: structured, parts: records.filter((part) => part !== textPart), rawText: null }
    }
    return { payload: { content_parts: records }, parts: records, rawText: null }
  }

  if (isRecord(parsed)) {
    const envelope = parsed
    const data = asRecord(envelope.data)
    if (data) {
      return {
        payload: { ...data, ...envelope, data },
        parts: [],
        rawText: null,
      }
    }
    return { payload: envelope, parts: [], rawText: null }
  }

  if (typeof parsed === 'string') {
    return { payload: {}, parts: [], rawText: toText(parsed) }
  }

  return { payload: {}, parts: [], rawText: null }
}

function normalizeArguments(block: BrowserToolBlock): Record<string, unknown> {
  const direct = asRecord(block.arguments)
  if (direct) return direct
  const toolArgs = asRecord(block.toolArgs)
  if (toolArgs) return toolArgs
  return {}
}

function resolveRequestObject(args: Record<string, unknown>, payload: Record<string, unknown>): Record<string, unknown> {
  const payloadRequest = asRecord(payload.request)
  const argsRequest = asRecord(args.request)
  const params = asRecord(args.params)
  const commandParams = asRecord(args.command_params)
  return {
    ...args,
    ...(params || {}),
    ...(commandParams || {}),
    ...(argsRequest || {}),
    ...(payloadRequest || {}),
  }
}

function findFirstRecord(payload: Record<string, unknown>, paths: string[][]): Record<string, unknown> | null {
  for (const path of paths) {
    let current: unknown = payload
    for (const key of path) {
      if (!isRecord(current)) {
        current = null
        break
      }
      current = current[key]
    }
    if (isRecord(current)) return current
  }
  return null
}

function firstTextFromRecords(records: Array<Record<string, unknown> | null>, keys: string[]): string | null {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const text = toText(record[key])
      if (text) return text
    }
  }
  return null
}

function firstNumberFromRecords(records: Array<Record<string, unknown> | null>, keys: string[]): number | undefined {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const number = toNumber(record[key])
      if (number !== null) return number
    }
  }
  return undefined
}

function firstBooleanFromRecords(records: Array<Record<string, unknown> | null>, keys: string[]): boolean | undefined {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const bool = toBoolean(record[key])
      if (bool !== undefined) return bool
    }
  }
  return undefined
}

function resolvePageState(payload: Record<string, unknown>): BrowserPageState | undefined {
  const pageState = asRecord(payload.page_state)
  const displaySnapshot = asRecord(payload.display_snapshot)
  const resultPayload = findFirstRecord(payload, [['result', 'payload'], ['navigation_result', 'payload'], ['live_state', 'payload']])
  const result = asRecord(payload.result)
  const navigation = asRecord(payload.navigation_result)
  const liveState = asRecord(payload.live_state)
  const browserSession = asRecord(payload.browser_session)
  const snapshot = asRecord(payload.snapshot)
  const source = asRecord(payload.source) || asRecord(payload.provenance)
  const candidates = [pageState, displaySnapshot, resultPayload, result, navigation, liveState, browserSession, snapshot, source, payload]

  const url = firstTextFromRecords(candidates, [
    'url',
    'current_url',
    'post_action_url',
    'opened_url',
    'source_url',
    'href',
  ]) || undefined
  const title = firstTextFromRecords(candidates, ['title', 'current_title', 'post_action_title', 'page_title']) || undefined
  const textExcerpt = firstTextFromRecords(candidates, ['text_excerpt', 'post_action_text_excerpt', 'text_sample', 'excerpt', 'content_text']) || undefined
  const targetId = firstTextFromRecords(candidates, ['target_id', 'current_target_id', 'post_action_target_id']) || undefined
  const textLength = firstNumberFromRecords(candidates, ['text_length', 'post_action_text_length'])
  const ready = firstBooleanFromRecords(candidates, ['ready', 'post_action_ready'])
  const changed = firstBooleanFromRecords(candidates, ['changed', 'post_action_changed'])
  const settled = firstBooleanFromRecords(candidates, ['settled', 'post_action_settled'])
  const isLoading = firstBooleanFromRecords(candidates, ['is_loading', 'loading', 'post_action_loading'])
  const domain = deriveDomain(url)

  if (!url && !title && !textExcerpt && !targetId && ready === undefined && changed === undefined && settled === undefined && isLoading === undefined) {
    return undefined
  }

  return {
    title,
    url,
    domain,
    targetId,
    textExcerpt: textExcerpt ? clipText(textExcerpt, 220) : undefined,
    textLength,
    ready,
    changed,
    settled,
    isLoading,
  }
}

function resolveStatus(block: BrowserToolBlock, payload: Record<string, unknown>): BrowserSegmentStatus {
  const payloadOk = toBoolean(payload.ok ?? payload.success)
  const normalizedPayloadStatus = String(payload.status || '').trim().toLowerCase()
  const normalizedBlockStatus = String(block.status || '').trim().toLowerCase()
  // A call cut off before a durable result: the synthetic closure carries
  // ok:false and an error object, but "started, outcome unknown" is not a
  // confirmed failure.
  if (
    normalizedPayloadStatus === 'interrupted'
    || normalizedPayloadStatus === 'outcome_unknown'
    || normalizedPayloadStatus === 'outcome-unknown'
    || payload.outcome_unknown === true
    || normalizedBlockStatus === 'interrupted'
  ) {
    return 'interrupted'
  }
  const hasError = Boolean(
    toText(payload.error) ||
    toText(payload.error_message) ||
    block.status === 'error' ||
    payloadOk === false ||
    normalizedPayloadStatus === 'error' ||
    normalizedPayloadStatus === 'failed' ||
    normalizedPayloadStatus === 'failure' ||
    normalizedPayloadStatus === 'timeout'
  )
  if (hasError) return 'error'
  if (isPendingConnectionPayload(payload) || toBoolean(payload.ready) === false) return 'warning'
  if (payloadOk === true || normalizedPayloadStatus === 'success' || normalizedPayloadStatus === 'completed' || normalizedPayloadStatus === 'done') return 'done'
  if (block.status === 'running' || block.status === 'generating' || (!block.completed && block.status !== 'completed')) return 'running'
  return 'done'
}

function statusLabel(status: BrowserSegmentStatus, payload?: Record<string, unknown>): string {
  if (status === 'running') return 'Running'
  if (status === 'interrupted') return 'Outcome unknown'
  if (status === 'warning') return payload && isPendingConnectionPayload(payload) ? 'Needs retry' : 'Waiting'
  if (status === 'error') return 'Failed'
  return 'Completed'
}

function targetFromRecord(record: Record<string, unknown>): string | null {
  const directText =
    toText(record.name) ||
    toText(record.label) ||
    toText(record.text) ||
    toText(record.near_text) ||
    toText(record.alt) ||
    toText(record.title)
  const role = toText(record.role)
  if (directText && role) return `${role} "${clipText(directText, 80)}"`
  if (directText) return `"${clipText(directText, 80)}"`
  const selector = toText(record.selector)
  if (selector) return clipText(selector, 90)
  const ref = toText(record.ref)
  if (ref) return ref
  return null
}

function resolveTargetLabel(request: Record<string, unknown>, payload: Record<string, unknown>, page?: BrowserPageState): string | undefined {
  const resolvedTarget = asRecord(payload.result)?.resolved_target as unknown
  const coordinateTarget = asRecord(payload.result)?.coordinate_transform as unknown
  const targetRecords = [
    asRecord(request.target),
    asRecord(request.source),
    asRecord(resolvedTarget),
    asRecord(coordinateTarget),
    asRecord(payload.target),
  ]
  for (const record of targetRecords) {
    if (!record) continue
    const target = targetFromRecord(record)
    if (target) return target
  }

  const ref = toText(request.ref) || toText(payload.ref)
  if (ref) return ref
  const selector = toText(request.selector)
  if (selector) return clipText(selector, 90)
  const url = toText(request.url) || toText(payload.opened_url) || page?.url
  const domain = deriveDomain(url)
  if (domain) return domain
  if (page?.title) return page.title
  return undefined
}

function interactionKindLabel(kind?: BrowserInteractionKind): string {
  if (!kind) return 'browser action'
  const normalized = String(kind).trim()
  if (normalized === 'visible_text') return 'visible text'
  if (normalized === 'text_excerpt') return 'text excerpt'
  if (normalized === 'latest_result') return 'latest result'
  if (normalized === 'latest_text_result') return 'latest text result'
  if (normalized === 'grid_snapshot') return 'grid snapshot'
  return normalized.replace(/_/g, ' ')
}

function resolveVerb(action: BrowserActionKind, kind?: BrowserInteractionKind): string {
  if (action === 'open') return 'Opened'
  if (action === 'start') return 'Started'
  if (action === 'status') return 'Checked'
  if (action === 'tabs') return 'Listed'
  if (action === 'stop') return 'Closed'
  if (action === 'snapshot') return 'Captured'
  if (action === 'extract') return 'Extracted'
  if (action === 'navigate') return 'Navigated'
  if (action === 'get_state') return 'Inspected'
  if (action === 'screenshot') return 'Captured'
  if (action === 'overview') return 'Captured'
  if (action === 'download') return 'Downloaded'
  if (action === 'grid_snapshot') return 'Mapped'
  if (action === 'asset_capture') return 'Captured'
  if (action === 'network') return 'Updated'
  if (action === 'storage') return 'Updated'
  if (action === 'record') return 'Recorded'
  if (action === 'command') return 'Ran'
  if (action === 'discover') return 'Discovered'

  const normalizedKind = String(kind || '').trim().toLowerCase()
  if (normalizedKind === 'click' || normalizedKind === 'double_click') return normalizedKind === 'click' ? 'Clicked' : 'Double clicked'
  if (normalizedKind === 'hover') return 'Hovered'
  if (normalizedKind === 'check') return 'Checked'
  if (normalizedKind === 'uncheck') return 'Unchecked'
  if (normalizedKind === 'type' || normalizedKind === 'fill') return normalizedKind === 'fill' ? 'Filled' : 'Typed'
  if (normalizedKind === 'key' || normalizedKind === 'press' || normalizedKind === 'keydown' || normalizedKind === 'keyup') return 'Pressed'
  if (normalizedKind === 'select') return 'Selected'
  if (normalizedKind === 'wait') return 'Waited'
  if (normalizedKind === 'navigate') return 'Navigated'
  if (normalizedKind === 'screenshot') return 'Captured'
  if (normalizedKind === 'scroll' || normalizedKind === 'scrollintoview' || normalizedKind === 'mousewheel') return 'Scrolled'
  if (normalizedKind.startsWith('tab_')) return 'Changed tab'
  if (normalizedKind.startsWith('dialog_')) return 'Handled dialog'
  if (normalizedKind === 'upload') return 'Uploaded'
  if (normalizedKind === 'resize') return 'Resized'
  if (normalizedKind === 'go_back') return 'Went back'
  if (normalizedKind === 'go_forward') return 'Went forward'
  if (normalizedKind === 'reload') return 'Reloaded'
  if (normalizedKind === 'execute' || normalizedKind === 'evaluate') return 'Ran'
  if (normalizedKind === 'drag_and_drop') return 'Dragged'
  return 'Ran'
}

function buildActionTitle(action: BrowserActionKind, kind: BrowserInteractionKind | undefined, targetLabel: string | undefined, page: BrowserPageState | undefined): string {
  const verb = resolveVerb(action, kind)
  if (action === 'act' && kind) {
    if (TEXT_LIKE_INPUT_KINDS.has(String(kind)) && targetLabel) return `${verb} ${targetLabel}`
    if (targetLabel) return `${verb} ${targetLabel}`
    return `${verb} ${interactionKindLabel(kind)}`
  }
  if (action === 'extract') return `${verb} ${interactionKindLabel(kind)}`
  if (action === 'snapshot') return 'Captured page snapshot'
  if (action === 'screenshot') return 'Captured screenshot'
  if (action === 'overview') return 'Captured page overview'
  if (action === 'download') return 'Downloaded browser file'
  if (action === 'grid_snapshot') return 'Mapped browser sessions'
  if (action === 'asset_capture') return `${verb} browser asset`
  if ((action === 'open' || action === 'navigate') && targetLabel) return `${verb} ${targetLabel}`
  if (action === 'get_state') return 'Inspected browser state'
  if (action === 'tabs') return 'Listed browser tabs'
  if (action === 'start') return 'Started browser session'
  if (action === 'status') return 'Checked browser status'
  if (action === 'stop') return 'Closed browser session'
  if (action === 'network') return `Updated network ${interactionKindLabel(kind)}`
  if (action === 'storage') return `Updated storage ${interactionKindLabel(kind)}`
  if (action === 'record') return `Recorded browser ${interactionKindLabel(kind)}`
  if (action === 'command') return 'Ran browser command'
  if (targetLabel) return `${verb} ${targetLabel}`
  if (page?.domain) return `${verb} ${page.domain}`
  return `${verb} browser`
}

function buildRequestSummary(action: BrowserActionKind, kind: BrowserInteractionKind | undefined, request: Record<string, unknown>): string | undefined {
  if (action === 'extract' && kind) return `Requested ${interactionKindLabel(kind)}`
  if (action === 'network' && kind) return `Network ${interactionKindLabel(kind)}`
  if (action === 'storage' && kind) return `Storage ${interactionKindLabel(kind)}`
  if (action === 'record') return `Recording ${interactionKindLabel(kind || toText(request.operation) || 'trace')}`
  if (action === 'command') {
    const command = toText(request.command)
    return command ? `Command ${command}` : undefined
  }
  if (action === 'asset_capture' && kind) return `Capture ${interactionKindLabel(kind)}`
  if (action !== 'act') return undefined

  if (kind === 'key' || kind === 'press' || kind === 'keydown' || kind === 'keyup') {
    const key = toText(request.key) || toText(request.text)
    return key ? `Key ${key}` : undefined
  }
  if (kind === 'wait') {
    const selector = toText(request.selector)
    const text = toText(request.text)
    const textGone = toText(request.text_gone)
    if (selector) return `Waiting for selector ${clipText(selector, 80)}`
    if (textGone) return `Waiting until "${clipText(textGone, 80)}" disappears`
    if (text) return `Waiting for "${clipText(text, 80)}"`
  }
  if (kind === 'type' || kind === 'fill') return 'Input value hidden'
  if (kind === 'select') return 'Selection value hidden'
  return undefined
}

function extractTextItems(value: unknown, limit: number = 4): string[] {
  if (!value) return []
  if (typeof value === 'string') return [clipText(value, 120)]
  if (Array.isArray(value)) {
    const items: string[] = []
    value.forEach((item) => {
      if (items.length >= limit) return
      if (typeof item === 'string') {
        items.push(clipText(item, 120))
        return
      }
      if (!isRecord(item)) return
      const text = toText(item.text) || toText(item.title) || toText(item.name) || toText(item.label) || toText(item.url)
      if (text) items.push(clipText(text, 120))
    })
    return items
  }
  if (isRecord(value)) {
    const text = toText(value.content) || toText(value.text) || toText(value.summary)
    return text ? [clipText(text, 120)] : []
  }
  return []
}

function evidenceSourceFromPart(part: Record<string, unknown>, page?: BrowserPageState): Pick<BrowserEvidence, 'sourceUrl' | 'sourceTitle'> {
  const sourceUrl =
    toText(part.source_url) ||
    toText(part.page_url) ||
    toText(part.current_url) ||
    page?.url
  const sourceTitle =
    toText(part.source_title) ||
    toText(part.page_title) ||
    toText(part.current_title) ||
    toText(part.title) ||
    page?.title
  return {
    ...(sourceUrl ? { sourceUrl } : {}),
    ...(sourceTitle ? { sourceTitle } : {}),
  }
}

function fileNameFromPathLike(value: string | null | undefined): string | undefined {
  if (!value) return undefined
  const source = value.split('?')[0].split('#')[0]
  const fileName = source.split(/[\\/]/).pop()?.trim()
  return fileName || undefined
}

function isDownloadPayload(payload: Record<string, unknown>, request?: Record<string, unknown>): boolean {
  const action = String(payload.action || request?.action || '').toLowerCase()
  const kind = String(payload.kind || request?.kind || '').toLowerCase()
  const asset = asRecord(payload.asset)
  return action === 'download' || kind === 'click_and_collect_download' || asset?.method === 'browser_download'
}

function evidenceFromOutputSegments(parts: Array<Record<string, unknown>>, source: string = 'output', page?: BrowserPageState, payload?: Record<string, unknown>, request?: Record<string, unknown>): BrowserEvidence[] {
  const downloadPayload = payload ? isDownloadPayload(payload, request) : false
  const payloadAsset = payload ? asRecord(payload.asset) : null
  return parts.map<BrowserEvidence>((part, index) => {
    const imageUrl = asRecord(part.image_url)
    const rawUrl = toText(imageUrl?.url) || toText(part.url) || toText(part.file_uri)
    const text = toText(part.text) || toText(part.content)
    const mimeType = toText(part.mime_type) || toText(part.mimeType) || undefined
    if (!rawUrl) {
      return {
        id: `${source}-${index}`,
        kind: 'text',
        label: 'Browser note',
        detail: text ? clipText(text, 140) : undefined,
      }
    }
    const resolvedUrl = resolveMediaUrlForRender(rawUrl) || rawUrl
    const kind: BrowserEvidence['kind'] = downloadPayload && part.type === 'file'
      ? 'download'
      : mimeType?.includes('image') || part.type === 'image_url'
        ? 'screenshot'
        : 'asset'
    const width = toNumber(part.width) || toNumber(asRecord(part.coordinate_space)?.viewport_width) || undefined
    const height = toNumber(part.height) || toNumber(asRecord(part.coordinate_space)?.viewport_height) || undefined
    const sourceContext = evidenceSourceFromPart(part, page)
    const label = kind === 'download'
      ? toText(payloadAsset?.suggested_filename) || toText(payloadAsset?.filename) || fileNameFromPathLike(rawUrl) || 'Downloaded file'
      : mimeType?.includes('svg')
        ? 'Grid image'
        : kind === 'screenshot'
          ? 'Screenshot'
          : 'Media asset'
    return {
      id: `${source}-${index}`,
      kind,
      label,
      detail: [mimeType, width && height ? `${width}×${height}` : null].filter(Boolean).join(' · ') || undefined,
      url: resolvedUrl,
      mimeType,
      width,
      height,
      ...sourceContext,
    }
  }).filter((item) => Boolean(item.url || item.detail || item.items?.length || item.count))
}

function collectPartsFromPayload(payload: Record<string, unknown>, parsedParts: Array<Record<string, unknown>>): Array<Record<string, unknown>> {
  const collected: Array<Record<string, unknown>> = [...parsedParts]
  const outputSegments = payload.output_segments
  if (Array.isArray(outputSegments)) {
    outputSegments.forEach((entry) => {
      if (isRecord(entry)) collected.push(entry)
    })
  }
  const screenshot = asRecord(payload.screenshot)
  const screenshotContent = screenshot?.content
  if (Array.isArray(screenshotContent)) {
    screenshotContent.forEach((entry) => {
      if (isRecord(entry)) collected.push(entry)
    })
  }
  return collected
}

function collectEvidence(payload: Record<string, unknown>, parsedParts: Array<Record<string, unknown>>, page: BrowserPageState | undefined, request: Record<string, unknown>): BrowserEvidence[] {
  const evidence: BrowserEvidence[] = []
  const downloadPayload = isDownloadPayload(payload, request)
  const contentParts = collectPartsFromPayload(payload, parsedParts).filter((part) => !(downloadPayload && part.type === 'text'))
  evidence.push(...evidenceFromOutputSegments(contentParts, 'browser-media', page, payload, request))

  const image = asRecord(payload.image) || asRecord(asRecord(payload.result)?.image)
  if (image) {
    const width = toNumber(image.width) || undefined
    const height = toNumber(image.height) || undefined
    evidence.push({
      id: 'image-summary',
      kind: 'screenshot',
      label: 'Image summary',
      detail: width && height ? `${width}×${height}` : undefined,
      width,
      height,
      ...(page?.url ? { sourceUrl: page.url } : {}),
      ...(page?.title ? { sourceTitle: page.title } : {}),
    })
  }

  const asset = asRecord(payload.asset)
  if (asset) {
    const url = toText(asset.url) || toText(asset.file_uri) || toText(asset.path) || toText(asset.canonical_url)
    const download = isDownloadPayload(payload, request)
    const mimeType = toText(asset.mime_type) || undefined
    const byteSize = toText(asset.byte_size) || toText(asset.size_bytes)
    evidence.push({
      id: 'browser-asset',
      kind: download ? 'download' : 'asset',
      label: toText(asset.suggested_filename) || toText(asset.name) || toText(asset.filename) || (download ? 'Downloaded file' : 'Captured asset'),
      detail: [mimeType, byteSize ? `${byteSize} bytes` : null].filter(Boolean).join(' · ') || undefined,
      url: resolveMediaUrlForRender(url || '') || url || undefined,
      path: toText(asset.path) || toText(asset.local_path) || undefined,
      mimeType,
      ...(page?.url ? { sourceUrl: page.url } : {}),
      ...(page?.title ? { sourceTitle: page.title } : {}),
    })
  }

  const tabs = Array.isArray(payload.tabs) ? payload.tabs : null
  if (tabs) {
    evidence.push({
      id: 'browser-tabs',
      kind: 'tabs',
      label: `${tabs.length} tab${tabs.length === 1 ? '' : 's'}`,
      items: extractTextItems(tabs, 4),
      count: tabs.length,
    })
  }

  const sessions = Array.isArray(payload.sessions) ? payload.sessions : null
  if (sessions) {
    evidence.push({
      id: 'browser-sessions',
      kind: payload.kind === 'grid_snapshot' || payload.action === 'grid_snapshot' ? 'grid' : 'tabs',
      label: `${sessions.length} session${sessions.length === 1 ? '' : 's'}`,
      items: extractTextItems(sessions, 4),
      count: sessions.length,
    })
  }

  const result = asRecord(payload.result)
  const items = Array.isArray(result?.items)
    ? result?.items
    : Array.isArray(payload.items)
      ? payload.items
      : Array.isArray(result?.results)
        ? result?.results
        : Array.isArray(payload.results)
          ? payload.results
          : null
  if (items) {
    evidence.push({
      id: 'browser-extract-items',
      kind: 'extract',
      label: `${items.length} item${items.length === 1 ? '' : 's'} extracted`,
      items: extractTextItems(items, 5),
      count: items.length,
    })
  }

  const contentText = toText(payload.content_text) || toText(result?.content) || toText(result?.text)
  if (contentText && evidence.length < 4) {
    evidence.push({
      id: 'browser-text',
      kind: 'text',
      label: 'Text captured',
      detail: clipText(contentText.replace(/<browser_untrusted_content[^>]*>|<\/browser_untrusted_content>/g, ''), 160),
    })
  }

  if (page && (page.changed !== undefined || page.ready !== undefined || page.isLoading !== undefined)) {
    const states = [
      page.changed === true ? 'changed' : page.changed === false ? 'unchanged' : null,
      page.ready === true ? 'ready' : page.ready === false ? 'not ready' : null,
      page.isLoading === true ? 'loading' : page.isLoading === false ? 'idle' : null,
    ].filter(Boolean)
    evidence.push({
      id: 'browser-page-state',
      kind: 'page_state',
      label: 'Page state',
      detail: states.join(' · '),
    })
  }

  const unique = new Map<string, BrowserEvidence>()
  evidence.forEach((item) => {
    const key = item.kind === 'download' && item.url
      ? `download:${item.url}`
      : `${item.kind}:${item.label}:${item.url || item.detail || item.count || ''}:${item.sourceUrl || ''}`
    const current = unique.get(key)
    if (!current || (item.kind === 'download' && item.detail && !current.detail?.includes('bytes'))) unique.set(key, item)
  })
  return Array.from(unique.values()).slice(0, 8)
}

function buildDetails(action: BrowserActionKind, kind: BrowserInteractionKind | undefined, request: Record<string, unknown>, payload: Record<string, unknown>, page: BrowserPageState | undefined): Array<{ label: string; value: string }> {
  const details: Array<{ label: string; value: string }> = []
  const push = (label: string, value: unknown, options?: { clip?: number; redact?: boolean }) => {
    const text = toText(value)
    if (!text) return
    details.push({ label, value: options?.redact ? 'hidden' : clipText(text, options?.clip || 220) })
  }

  push('action', action)
  push('kind', kind)
  push('domain', page?.domain)
  push('page', page?.title)
  push('url', page?.url, { clip: 260 })
  push('target', resolveTargetLabel(request, payload, page))
  if (kind === 'key' || kind === 'press' || kind === 'keydown' || kind === 'keyup') {
    push('key', request.key || request.text)
  } else if (kind === 'type' || kind === 'fill' || kind === 'select') {
    push('value', request.value || request.text || request.values, { redact: true })
  }
  push('viewport', request.viewport_id || payload.viewport_id)
  push('browser session', request.browser_session_id || payload.auto_selected_browser_session_id || asRecord(payload.browser_session)?.browser_session_id)
  const recovery = asRecord(payload.recovery)
  if (recovery) {
    push('next action', recovery.next_action)
    push('retry after', recovery.retry_after)
    push('fallback', recovery.fallback_action)
    push('wait budget', formatDurationMs(recovery.wait_timeout_ms))
  }
  return details
}

function buildTimeline(action: BrowserActionKind, kind: BrowserInteractionKind | undefined, title: string, targetLabel: string | undefined, status: BrowserSegmentStatus, page: BrowserPageState | undefined, evidence: BrowserEvidence[]): BrowserTimelineAction[] {
  const meta = [page?.domain, page?.title, evidence.length ? `${evidence.length} evidence` : null]
    .filter((item): item is string => Boolean(item))
    .slice(0, 3)
  return [{
    id: 'primary',
    action,
    kind,
    verb: resolveVerb(action, kind),
    target: targetLabel,
    summary: title,
    meta,
    page,
    status,
  }]
}

function sanitizeDebugValue(value: unknown, depth: number = 0, parentKey: string = ''): unknown {
  if (depth > 5) {
    if (typeof value === 'string') return clipText(value, 160)
    if (Array.isArray(value)) return `[${value.length} items]`
    if (isRecord(value)) return '[object]'
    return value ?? null
  }
  if (Array.isArray(value)) return value.slice(0, 60).map((item) => sanitizeDebugValue(item, depth + 1, parentKey))
  if (!isRecord(value)) {
    if (typeof value === 'string') return value.length > 600 ? clipText(value, 600) : value
    return value ?? null
  }
  const sanitized: Record<string, unknown> = {}
  Object.entries(value).slice(0, 80).forEach(([key, item]) => {
    if (SENSITIVE_KEY_PATTERN.test(key)) {
      sanitized[key] = '[redacted]'
      return
    }
    const normalizedKey = key.toLowerCase()
    const normalizedParent = parentKey.toLowerCase()
    if ((normalizedKey === 'value' || normalizedKey === 'text') && (normalizedParent === 'request' || normalizedParent === 'params' || normalizedParent === 'command_params' || normalizedParent === 'arguments')) {
      sanitized[key] = '[hidden input]'
      return
    }
    sanitized[key] = sanitizeDebugValue(item, depth + 1, key)
  })
  return sanitized
}

function toDebugJson(value: unknown): string | null {
  try {
    const rendered = JSON.stringify(sanitizeDebugValue(value), null, 2)
    if (!rendered) return null
    if (rendered.length > DEFAULT_DEBUG_MAX_CHARS) {
      return `${rendered.slice(0, DEFAULT_DEBUG_MAX_CHARS)}\n… clipped ${rendered.length - DEFAULT_DEBUG_MAX_CHARS} chars`
    }
    return rendered
  } catch {
    return null
  }
}

function resolveKind(action: BrowserActionKind, request: Record<string, unknown>, payload: Record<string, unknown>): BrowserInteractionKind | undefined {
  const payloadKind = normalizeBrowserKind(payload.kind)
  const requestKind = normalizeBrowserKind(request.kind)
  if (action === 'network' || action === 'storage' || action === 'record' || action === 'asset_capture' || action === 'extract' || action === 'act') {
    return payloadKind || requestKind
  }
  return requestKind || payloadKind
}

function buildSummarySignals(status: BrowserSegmentStatus, action: BrowserActionKind, kind: BrowserInteractionKind | undefined, page: BrowserPageState | undefined, evidence: BrowserEvidence[], payload?: Record<string, unknown>): string[] {
  const signals = [
    statusLabel(status, payload),
    page?.domain,
    kind && action !== 'unknown' ? interactionKindLabel(kind) : null,
    evidence.length ? `${evidence.length} evidence` : null,
  ].filter((item): item is string => Boolean(item))
  return Array.from(new Set(signals)).slice(0, 4)
}

export function buildBrowserActionViewModel(block: BrowserToolBlock): BrowserActionViewModel {
  const args = normalizeArguments(block)
  const parsed = parseBrowserPayload(block.result)
  const payload = parsed.payload
  const request = resolveRequestObject(args, payload)
  const action = normalizeBrowserAction(args.action || payload.action)
  const kind = resolveKind(action, request, payload)
  const page = resolvePageState(payload)
  const status = resolveStatus(block, payload)
  const targetLabel = resolveTargetLabel(request, payload, page)
  const evidence = collectEvidence(payload, parsed.parts, page, request)
  const title = buildActionTitle(action, kind, targetLabel, page)
  const requestSummary = buildRequestSummary(action, kind, request)
  const pendingMessage = status === 'warning'
    ? resolvePendingMessage(payload)
    : undefined
  const errorText = status === 'error'
    ? toText(payload.error_message) || toText(payload.error) || toText(asRecord(payload.result)?.error) || 'Browser action failed'
    : undefined
  const rawDebug = {
    arguments: args,
    payload,
    raw_text: parsed.rawText,
  }
  const debugJson = toDebugJson(rawDebug)
  const subtitle = errorText || pendingMessage || requestSummary || page?.textExcerpt || toText(payload.summary) || toText(asRecord(payload.result)?.summary) || undefined
  const details = buildDetails(action, kind, request, payload, page)
  const timeline = buildTimeline(action, kind, title, targetLabel, status, page, evidence)

  return {
    toolLabel: 'Browser',
    status,
    statusLabel: statusLabel(status, payload),
    action,
    kind,
    title,
    subtitle,
    domain: page?.domain,
    page,
    targetLabel,
    requestSummary,
    summarySignals: buildSummarySignals(status, action, kind, page, evidence, payload),
    evidence,
    timeline,
    details,
    rawDebug,
    debugJson,
    hasDebug: Boolean(debugJson),
    pendingMessage,
    errorText,
  }
}

export const browserActionNormalizeInternals = {
  parseBrowserPayload,
  resolvePageState,
  resolveTargetLabel,
  collectEvidence,
  sanitizeDebugValue,
  normalizeBrowserAction,
  normalizeArguments,
  resolveRequestObject,
  buildActionTitle,
}
