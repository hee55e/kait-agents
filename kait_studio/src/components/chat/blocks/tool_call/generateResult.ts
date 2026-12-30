import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { DEFAULT_LOCALE, resolveLocale, translate, useLocaleStore, type Locale, type TranslationKey } from '../../../../locales'
import {
  buildToolResultJsonDisplay,
  type ToolResultJsonDisplay,
} from './resultRender'

export type GenerateTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
export const generateKey = (suffix: string): TranslationKey => `toolSegments.generate.${suffix}` as TranslationKey

function getActiveLocale(): Locale {
  try {
    return resolveLocale(useLocaleStore.getState().locale, DEFAULT_LOCALE)
  } catch {
    return DEFAULT_LOCALE
  }
}

function tx(key: TranslationKey, params?: Record<string, string | number>): string {
  return translate(key, getActiveLocale(), params)
}

export type GenerateVisualAction =
  | 'run'
  | 'capabilities'
  | 'resolve'
  | 'list_binding_sets'
  | 'get_binding_set'
  | 'upsert_binding_set'
  | 'delete_binding_set'
  | 'activate_binding_set'
  | 'get_task'
  | 'list_tasks'
  | 'wait_task'
  | 'mark_task_seen'
  | 'cancel_task'
  | 'retry_task'
  | 'unknown'

export type GenerateCapabilityStatus =
  | 'available'
  | 'configured_but_blocked'
  | 'supported_but_unconfigured'
  | 'unsupported'
  | 'unknown'

export type GenerateMediaKind = 'image' | 'video' | 'audio' | 'document'

export interface GenerateToolBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  completed?: boolean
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
  [key: string]: unknown
}

export interface GenerateMediaPreview {
  kind: GenerateMediaKind
  url: string
  sourceText: string | null
  fileName: string | null
  mimeType: string | null
  label: string
  segmentType: string | null
}

// AUDIO->STT returns TEXT, not a media asset. A transcript is never projected
// into a media preview, so it cannot be mistaken for an image or generated audio.
export interface GenerateTranscriptView {
  text: string
  languages: string[]
  label: string
}

export interface GenerateRequestSummary {
  action: GenerateVisualAction
  from: string | null
  to: string | null
  transform: string | null
  prompt: string | null
  bindingSet: string | null
  sourceCount: number
  parameters: Array<{ label: string; value: string }>
}

export interface GenerateEngineSummary {
  engineId: string | null
  displayName: string | null
  targetRef: string | null
  routeId: string | null
}

export interface GenerateCapabilityRowView {
  transform: string
  slot: string | null
  status: GenerateCapabilityStatus
  reason: string | null
  selectedEngine: string | null
  outputSegmentType: string | null
}

export interface GenerateSlotRowView {
  slot: string
  selectedEngine: string | null
  candidateCount: number
}

export interface GenerateBindingSetView {
  name: string
  displayName: string | null
  isDefault: boolean
  isActive: boolean
  slotSelections: Record<string, string | null>
}

export interface GenerateFollowupView {
  editTransform: string | null
  sourceCount: number
  selectionSemantics: string | null
  suggestedCallJson: string | null
}

export interface GenerateTaskReceiptView {
  taskId: string
  status: string | null
  statusLabel: string | null
  statusReason: string | null
  transform: string | null
  routeId: string | null
  selectedEngineId: string | null
  waitCompleted: boolean | null
  backgroundContinues: boolean | null
  resultSeen: boolean
  resultAvailable: boolean
  fetchAction: 'generate.get_task'
  nextStep: string | null
  progress: number | null
  taskSummary: string | null

  providerRequestId: string | null
  pointCharged: number | null
  chargeDisplay: string | null
  remoteContinues: boolean | null
  remoteCancelled: boolean | null
  partialSuccess: boolean
  warningCount: number | null
}

export interface GenerateViewModel {
  connectorLabel: 'GENERATE'
  action: GenerateVisualAction
  actionLabel: string
  request: GenerateRequestSummary
  engine: GenerateEngineSummary
  outputKind: GenerateMediaKind | null
  outputLabel: string | null
  mediaPreviews: GenerateMediaPreview[]
  primaryPreview: GenerateMediaPreview | null
  transcript: GenerateTranscriptView | null
  summary: string
  statusLabel: string | null
  statusReason: string | null
  errorText: string | null
  errorCode: string | null
  interrupted: boolean
  success: boolean | null
  capabilityRows: GenerateCapabilityRowView[]
  slotRows: GenerateSlotRowView[]
  capabilityCounts: Record<GenerateCapabilityStatus, number>
  bindingSets: GenerateBindingSetView[]
  followup: GenerateFollowupView | null
  task: GenerateTaskReceiptView | null
  taskRows: GenerateTaskReceiptView[]
  requestJson: ToolResultJsonDisplay | null
  resultJson: ToolResultJsonDisplay | null
  detailJson: ToolResultJsonDisplay | null
}

const ACTION_LABEL_KEYS: Record<GenerateVisualAction, TranslationKey> = {
  run: generateKey('actions.run'),
  capabilities: generateKey('actions.capabilities'),
  resolve: generateKey('actions.resolve'),
  list_binding_sets: generateKey('actions.listBindingSets'),
  get_binding_set: generateKey('actions.getBindingSet'),
  upsert_binding_set: generateKey('actions.upsertBindingSet'),
  delete_binding_set: generateKey('actions.deleteBindingSet'),
  activate_binding_set: generateKey('actions.activateBindingSet'),
  get_task: generateKey('actions.getTask'),
  list_tasks: generateKey('actions.listTasks'),
  wait_task: generateKey('actions.waitTask'),
  mark_task_seen: generateKey('actions.markTaskSeen'),
  cancel_task: generateKey('actions.cancelTask'),
  retry_task: generateKey('actions.retryTask'),
  unknown: generateKey('actions.unknown'),
}

function actionLabel(action: GenerateVisualAction, t: GenerateTranslator = tx): string {
  return t(ACTION_LABEL_KEYS[action])
}

const CAPABILITY_STATUSES: GenerateCapabilityStatus[] = [
  'available',
  'configured_but_blocked',
  'supported_but_unconfigured',
  'unsupported',
  'unknown',
]

const PARAMETER_KEYS = [
  'model',
  'size',
  'width',
  'height',
  'aspect_ratio',
  'aspectRatio',
  'duration',
  'seed',
  'quality',
  'style',
  'voice_id',
  'voice_language',
] as const

const ACTIONS = new Set<GenerateVisualAction>([
  'run',
  'capabilities',
  'resolve',
  'list_binding_sets',
  'get_binding_set',
  'upsert_binding_set',
  'delete_binding_set',
  'activate_binding_set',
  'get_task',
  'list_tasks',
  'wait_task',
  'mark_task_seen',
  'cancel_task',
  'retry_task',
  'unknown',
])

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

function toBoolean(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function toRecord(value: unknown): Record<string, unknown> | null {
  return isRecord(value) ? value : null
}

function toRecordArray(value: unknown): Array<Record<string, unknown>> {
  return Array.isArray(value) ? value.filter((item): item is Record<string, unknown> => isRecord(item)) : []
}

function toUrlText(value: unknown): string | null {
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return toText(value)
  }
  const record = toRecord(value)
  if (!record) return null
  return (
    toText(record.url)
    || toText(record.uri)
    || toText(record.href)
    || toText(record.src)
    || toText(record.file_url)
    || toText(record.fileUrl)
    || toText(record.file_uri)
    || toText(record.fileUri)
    || toText(record.canonical_url)
    || toText(record.canonicalUrl)
    || toText(record.asset_url)
    || toText(record.assetUrl)
    || toText(record.media_url)
    || toText(record.mediaUrl)
    || toText(record.preview_url)
    || toText(record.previewUrl)
    || toText(record.public_url)
    || toText(record.publicUrl)
    || toText(record.signed_url)
    || toText(record.signedUrl)
    || toText(record.download_url)
    || toText(record.downloadUrl)
    || toText(record.output_url)
    || toText(record.outputUrl)
    || toText(record.value)
    || toText(record.path)
  )
}

function parseRawResult(raw: unknown): unknown {
  let current = raw
  for (let depth = 0; depth < 3; depth += 1) {
    if (typeof current !== 'string') return current
    const text = current.trim()
    if (!text) return ''
    const looksJson = (
      (text.startsWith('{') && text.endsWith('}'))
      || (text.startsWith('[') && text.endsWith(']'))
      || (text.startsWith('"') && text.endsWith('"'))
    )
    if (!looksJson) return text
    try {
      current = JSON.parse(text) as unknown
    } catch {
      return text
    }
  }
  return current
}

function normalizeAction(value: unknown): GenerateVisualAction {
  const normalized = String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
  if (ACTIONS.has(normalized as GenerateVisualAction)) return normalized as GenerateVisualAction
  return 'unknown'
}

function normalizeCapabilityStatus(value: unknown): GenerateCapabilityStatus {
  const normalized = String(value || '').trim().toLowerCase()
  if (CAPABILITY_STATUSES.includes(normalized as GenerateCapabilityStatus)) {
    return normalized as GenerateCapabilityStatus
  }
  return 'unknown'
}

export function formatGenerateTransform(value: string | null): string | null {
  if (!value) return null
  const compact = value.replace(/\s+/g, '').replace(/-/g, '_').toUpperCase()
  const parts = compact.split(/(?:→|->|_TO_)/).filter(Boolean)
  if (parts.length >= 2) return `${parts[0]} → ${parts[1]}`
  return value.replace(/\s*->\s*/g, ' → ')
}

export function formatCapabilityStatus(value: GenerateCapabilityStatus, t: GenerateTranslator = tx): string {
  if (value === 'available') return t(generateKey('capabilityStatus.available'))
  if (value === 'configured_but_blocked') return t(generateKey('capabilityStatus.configuredButBlocked'))
  if (value === 'supported_but_unconfigured') return t(generateKey('capabilityStatus.supportedButUnconfigured'))
  if (value === 'unsupported') return t(generateKey('capabilityStatus.unsupported'))
  return t(generateKey('capabilityStatus.unknown'))
}

function truncateText(value: string, maxLength: number): string {
  const compact = value.replace(/\s+/g, ' ').trim()
  if (compact.length <= maxLength) return compact
  return `${compact.slice(0, Math.max(0, maxLength - 1))}…`
}

function splitTransform(value: string | null): { from: string | null; to: string | null } {
  if (!value) return { from: null, to: null }
  const compact = value.replace(/\s+/g, '').toUpperCase()
  const parts = compact.split(/(?:→|->|_TO_)/).filter(Boolean)
  return {
    from: parts[0] || null,
    to: parts[1] || null,
  }
}

function getFileNameFromPathLike(value: string | null): string | null {
  if (!value || value.startsWith('data:')) return null
  const clean = value.split('?')[0].split('#')[0]
  const fileName = clean.split(/[\\/]/).pop()?.trim() || ''
  return fileName || null
}

function inferMime(kind: GenerateMediaKind, url: string, explicit: string | null): string | null {
  if (explicit) return explicit
  const lower = url.toLowerCase()
  if (kind === 'image') {
    if (lower.endsWith('.webp')) return 'image/webp'
    if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg'
    if (lower.endsWith('.svg')) return 'image/svg+xml'
    return 'image/png'
  }
  if (kind === 'video') return 'video/mp4'
  if (kind === 'audio') return 'audio/mpeg'
  return null
}

function normalizeUrl(rawUrl: string | null): string | null {
  if (!rawUrl) return null
  if (/^data:/i.test(rawUrl)) return null
  const resolved = resolveMediaUrlForRender(rawUrl) || rawUrl
  return resolved.trim() || null
}

function previewFromUrl(
  kind: GenerateMediaKind,
  rawUrl: string | null,
  record: Record<string, unknown> | null,
  segmentType: string | null
): GenerateMediaPreview | null {
  const url = normalizeUrl(rawUrl)
  if (!url) return null
  const mimeType = inferMime(kind, url, toText(record?.mime_type) || toText(record?.mimeType) || toText(record?.media_type))
  const fileName =
    toText(record?.file_name)
    || toText(record?.filename)
    || toText(record?.name)
    || getFileNameFromPathLike(rawUrl)
    || getFileNameFromPathLike(url)
  const label =
    toText(record?.label)
    || toText(record?.title)
    || toText(record?.caption)
    || fileName
    || (kind === 'audio' ? tx(generateKey('media.generatedAudio')) : kind === 'video' ? tx(generateKey('media.generatedVideo')) : tx(generateKey('media.generatedImage')))

  return {
    kind,
    url,
    sourceText: rawUrl && rawUrl !== url ? rawUrl : null,
    fileName,
    mimeType,
    label,
    segmentType,
  }
}

function mediaKindFromUrlOrMime(url: string | null, mimeHint: string | null): GenerateMediaKind | null {
  const mime = String(mimeHint || '').trim().toLowerCase()
  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('video/')) return 'video'
  if (mime.startsWith('audio/')) return 'audio'

  const normalizedUrl = String(url || '').trim().toLowerCase()
  if (!normalizedUrl) return null
  if (normalizedUrl.startsWith('data:image/') || normalizedUrl.includes('/image-search/assets/') || /\.(png|jpe?g|gif|webp|svg|bmp|ico)(?:[?#].*)?$/i.test(normalizedUrl)) return 'image'
  if (normalizedUrl.startsWith('data:video/') || normalizedUrl.includes('/video-search/assets/') || /\.(mp4|mov|webm|m4v|ogv|ogg)(?:[?#].*)?$/i.test(normalizedUrl)) return 'video'
  if (normalizedUrl.startsWith('data:audio/') || normalizedUrl.includes('/audio-search/assets/') || /\.(mp3|wav|m4a|aac|flac|oga|opus|weba)(?:[?#].*)?$/i.test(normalizedUrl)) return 'audio'
  return null
}

function mediaKindFromSegment(segment: Record<string, unknown>): GenerateMediaKind | null {
  const type = String(segment.type || '').trim().toLowerCase()
  if (['image_generation', 'image_url', 'image', 'input_image', 'output_image', 'generated_image', 'image_asset'].includes(type)) return 'image'
  if (['video_generation', 'video_url', 'video', 'input_video', 'output_video', 'generated_video', 'video_asset'].includes(type)) return 'video'
  if (['audio_generation', 'audio_url', 'audio', 'input_audio', 'output_audio', 'generated_audio', 'tts', 'audio_asset'].includes(type)) return 'audio'

  if (segment.image_url || segment.image) return 'image'
  if (segment.video_url || segment.video) return 'video'
  if (segment.audio_url || segment.audio) return 'audio'

  if (type === 'file') {
    return mediaKindFromUrlOrMime(
      toUrlText(segment.file_url) || toUrlText(segment.file) || toUrlText(segment.url) || toUrlText(segment.uri),
      toText(segment.mime_type) || toText(segment.mimeType) || toText(segment.media_type)
    )
  }
  return null
}

function previewFromSegment(segment: Record<string, unknown>): GenerateMediaPreview | null {
  const kind = mediaKindFromSegment(segment)
  if (!kind) return null
  const url = kind === 'image'
    ? (toUrlText(segment.image_url) || toUrlText(segment.image) || toUrlText(segment.file_url) || toUrlText(segment.file) || toUrlText(segment.asset) || toUrlText(segment.url))
    : kind === 'video'
      ? (toUrlText(segment.video_url) || toUrlText(segment.video) || toUrlText(segment.file_url) || toUrlText(segment.file) || toUrlText(segment.asset) || toUrlText(segment.url))
      : (toUrlText(segment.audio_url) || toUrlText(segment.audio) || toUrlText(segment.file_url) || toUrlText(segment.file) || toUrlText(segment.asset) || toUrlText(segment.url))
  const metadata = toRecord(segment.metadata)
  const label = metadata && toText(metadata.audio_kind) === 'tts' ? tx(generateKey('media.generatedSpeech')) : null
  const preview = previewFromUrl(kind, url, segment, toText(segment.type))
  return label && preview ? { ...preview, label } : preview
}

function previewFromPrimaryOutput(primaryOutput: Record<string, unknown>): GenerateMediaPreview | null {
  const modality = String(primaryOutput.modality || '').trim().toUpperCase()
  // TEXT output (STT transcription) carries no media asset. Never infer a kind
  // from incidental URL-shaped fields on a TEXT-modality payload.
  if (modality === 'TEXT') return null
  const imageUrl = toUrlText(primaryOutput.image_url) || toUrlText(primaryOutput.image) || toUrlText(primaryOutput.asset) || toUrlText(primaryOutput.output) || toUrlText(primaryOutput.url) || toUrlText(primaryOutput.file_url) || toUrlText(primaryOutput.canonical_url) || toUrlText(primaryOutput.output_url)
  const videoUrl = toUrlText(primaryOutput.video_url) || toUrlText(primaryOutput.video) || toUrlText(primaryOutput.asset) || toUrlText(primaryOutput.output) || toUrlText(primaryOutput.url) || toUrlText(primaryOutput.file_url) || toUrlText(primaryOutput.canonical_url) || toUrlText(primaryOutput.output_url)
  const audioUrl = toUrlText(primaryOutput.audio_url) || toUrlText(primaryOutput.audio) || toUrlText(primaryOutput.asset) || toUrlText(primaryOutput.output) || toUrlText(primaryOutput.url) || toUrlText(primaryOutput.file_url) || toUrlText(primaryOutput.canonical_url) || toUrlText(primaryOutput.output_url)

  if (modality === 'VIDEO') return previewFromUrl('video', videoUrl, primaryOutput, 'video_generation')
  if (modality === 'AUDIO' || modality === 'TTS') return previewFromUrl('audio', audioUrl, primaryOutput, 'audio_generation')
  if (modality === 'IMAGE') return previewFromUrl('image', imageUrl, primaryOutput, 'image_generation')

  const inferredKind = mediaKindFromUrlOrMime(
    imageUrl || videoUrl || audioUrl,
    toText(primaryOutput.mime_type) || toText(primaryOutput.mimeType) || toText(primaryOutput.media_type)
  )
  if (inferredKind === 'video') return previewFromUrl('video', videoUrl || imageUrl || audioUrl, primaryOutput, 'video_generation')
  if (inferredKind === 'audio') return previewFromUrl('audio', audioUrl || imageUrl || videoUrl, primaryOutput, 'audio_generation')
  return previewFromUrl('image', imageUrl || videoUrl || audioUrl, primaryOutput, 'image_generation')
}

function collectTranscript(
  payload: Record<string, unknown>,
  envelope: Record<string, unknown>,
  request: GenerateRequestSummary,
  t: GenerateTranslator = tx,
): GenerateTranscriptView | null {
  const candidates: Array<Record<string, unknown>> = []
  const push = (value: unknown) => {
    const record = toRecord(value)
    if (record) candidates.push(record)
  }
  // Only full results contain a primary output. Never infer silence from
  // summary/digest metadata or surface the first transcript of a task list.
  for (const root of [payload, toRecord(payload.data), toRecord(envelope.data), envelope]) {
    if (!root) continue
    push(root.primary_output)
    push(toRecord(root.result_payload)?.primary_output)
    push(toRecord(toRecord(root.task)?.result_payload)?.primary_output)
  }

  const isTranscriptRequest = request.to === 'STT'
  for (const candidate of candidates) {
    const modality = String(candidate.modality || '').trim().toUpperCase()
    const isTextModality = modality === 'TEXT'
    if (!isTextModality && (modality || !isTranscriptRequest)) continue
    const raw = candidate.text ?? (isTextModality ? candidate.transcript : null)
    if (typeof raw !== 'string') continue
    const text = raw.trim() ? raw : t(generateKey('media.noSpeech'))
    const languages = Array.isArray(candidate.languages)
      ? candidate.languages
        .map((item) => toText(toRecord(item)?.code) || toText(item))
        .filter((item): item is string => Boolean(item))
      : []
    return {
      text,
      languages: Array.from(new Set(languages)),
      label: t(generateKey('media.transcript')),
    }
  }
  return null
}

function collectSavedMediaPreviews(payload: Record<string, unknown>): GenerateMediaPreview[] {
  const previews: GenerateMediaPreview[] = []
  for (const image of toRecordArray(payload.saved_images)) {
    previews.push(...[previewFromUrl('image', image.image_id ? `/api/v1/image-search/assets/${String(image.image_id)}` : toText(image.url), image, 'image_generation')].filter((item): item is GenerateMediaPreview => Boolean(item)))
  }
  for (const video of toRecordArray(payload.saved_videos)) {
    previews.push(...[previewFromUrl('video', video.video_id ? `/api/v1/video-search/assets/${String(video.video_id)}` : toText(video.url), video, 'video_generation')].filter((item): item is GenerateMediaPreview => Boolean(item)))
  }
  for (const audio of toRecordArray(payload.saved_audios)) {
    previews.push(...[previewFromUrl('audio', audio.audio_id ? `/api/v1/audio-search/assets/${String(audio.audio_id)}` : toText(audio.url), audio, 'audio_generation')].filter((item): item is GenerateMediaPreview => Boolean(item)))
  }
  return previews
}

function collectMediaPreviewsFromPayload(payload: Record<string, unknown>): GenerateMediaPreview[] {
  const previews: GenerateMediaPreview[] = []
  const payloadSegmentPreview = previewFromSegment(payload)
  if (payloadSegmentPreview) previews.push(payloadSegmentPreview)
  const primaryOutput = toRecord(payload.primary_output)
  if (primaryOutput) {
    const preview = previewFromPrimaryOutput(primaryOutput)
    if (preview) previews.push(preview)
  }


  for (const output of toRecordArray(payload.outputs)) {
    const preview = previewFromPrimaryOutput(output)
    if (preview) previews.push(preview)
  }

  for (const segment of toRecordArray(payload.studio_segments)) {
    const preview = previewFromSegment(segment)
    if (preview) previews.push(preview)
  }

  for (const key of ['segments', 'output_segments', 'content'] as const) {
    for (const segment of toRecordArray(payload[key])) {
      const preview = previewFromSegment(segment)
      if (preview) previews.push(preview)
    }
  }

  const directImage = previewFromUrl('image', toUrlText(payload.image_url) || toUrlText(payload.image), payload, 'image_generation')
  const directVideo = previewFromUrl('video', toUrlText(payload.video_url) || toUrlText(payload.video), payload, 'video_generation')
  const directAudio = previewFromUrl('audio', toUrlText(payload.audio_url) || toUrlText(payload.audio), payload, 'audio_generation')
  ;[directImage, directVideo, directAudio].forEach((preview) => {
    if (preview) previews.push(preview)
  })

  previews.push(...collectSavedMediaPreviews(payload))
  return previews
}

function collectNestedMediaPayloads(payload: Record<string, unknown>): Array<Record<string, unknown>> {
  const nested: Array<Record<string, unknown>> = []
  const push = (candidate: unknown) => {
    const record = toRecord(candidate)
    if (record) nested.push(record)
  }

  const pushMany = (candidate: unknown) => {
    toRecordArray(candidate).forEach((record) => nested.push(record))
  }

  push(payload.data)
  pushMany(payload.data)
  push(payload.result_payload)
  push(payload.result)
  pushMany(payload.result)
  push(payload.output)
  pushMany(payload.output)
  push(payload.payload)
  pushMany(payload.payload)
  push(payload.response)
  pushMany(payload.response)
  push(payload.asset)
  push(payload.provision)
  const task = toRecord(payload.task)
  pushMany(payload.results)
  pushMany(payload.items)
  pushMany(payload.content)
  pushMany(payload.segments)
  pushMany(payload.output_segments)
  pushMany(payload.attachments)
  push(toRecord(payload.result)?.data)
  push(toRecord(payload.output)?.data)
  push(toRecord(payload.payload)?.data)
  push(task?.result_payload)
  push(toRecord(task?.result)?.data)
  for (const taskRow of toRecordArray(payload.tasks)) {
    push(taskRow.result_payload)
    push(toRecord(taskRow.result)?.data)
    push(toRecord(taskRow.output)?.data)
    push(toRecord(taskRow.payload)?.data)
  }
  return nested
}

function collectMediaPreviews(
  payload: Record<string, unknown>,
  ...extraSources: Array<Record<string, unknown> | null>
): GenerateMediaPreview[] {
  const previews: GenerateMediaPreview[] = []
  const visited = new Set<Record<string, unknown>>()
  const collectFrom = (candidate: Record<string, unknown> | null) => {
    if (!candidate || visited.has(candidate)) return
    visited.add(candidate)
    previews.push(...collectMediaPreviewsFromPayload(candidate))
    for (const nestedPayload of collectNestedMediaPayloads(candidate)) {
      collectFrom(nestedPayload)
    }
  }

  collectFrom(payload)
  extraSources.forEach(collectFrom)

  const deduped = new Map<string, GenerateMediaPreview>()
  previews.forEach((preview) => {
    if (!deduped.has(preview.url)) deduped.set(preview.url, preview)
  })
  return Array.from(deduped.values())
}

function humanizeParameterKey(key: string): string {
  const normalized = key
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[_-]+/g, ' ')
    .trim()
  if (!normalized) return key
  const compact = normalized.toLowerCase()
  if (compact === 'voice id') return 'Voice ID'
  return normalized.charAt(0).toUpperCase() + normalized.slice(1).toLowerCase()
}

function parameterLabel(key: string, t: GenerateTranslator): string {
  const translationKey = generateKey(`parameters.${key}`)
  const translated = t(translationKey)
  return translated === translationKey ? humanizeParameterKey(key) : translated
}

function collectParameters(requestPayload: Record<string, unknown> | null, t: GenerateTranslator = tx): Array<{ label: string; value: string }> {
  if (!requestPayload) return []
  const targetOptions = toRecord(requestPayload.target_options) || toRecord(requestPayload.options) || {}
  const merged: Record<string, unknown> = { ...targetOptions, ...requestPayload }
  const parameters: Array<{ label: string; value: string }> = []
  for (const key of PARAMETER_KEYS) {
    const value = toText(merged[key])
    if (!value) continue
    parameters.push({ label: parameterLabel(key, t), value: truncateText(value, 32) })
    if (parameters.length >= 6) break
  }
  return parameters
}

function resolveRequestPayload(block: GenerateToolBlock): Record<string, unknown> | null {
  if (isRecord(block.arguments)) return block.arguments
  if (isRecord(block.toolArgs)) return block.toolArgs
  return null
}

function resolveRawResultCandidate(block: GenerateToolBlock): unknown {
  const candidates = [
    block.result,
    block.data,
    block.output,
    block.response,
    block.payload,
    block.content,
  ]
  for (const candidate of candidates) {
    if (candidate === undefined || candidate === null) continue
    if (typeof candidate === 'string' && candidate.trim().length === 0) continue
    return candidate
  }
  return undefined
}

function parseResult(block: GenerateToolBlock): {
  envelope: Record<string, unknown>
  payload: Record<string, unknown>
  rawText: string | null
  success: boolean | null
  errorText: string | null
  errorCode: string | null
  interrupted: boolean
} {
  const parsed = parseRawResult(resolveRawResultCandidate(block))
  if (typeof parsed === 'string') {
    return {
      envelope: {},
      payload: {},
      rawText: parsed.trim() || null,
      success: null,
      errorText: null,
      errorCode: null,
      interrupted: false,
    }
  }
  if (Array.isArray(parsed)) {
    return {
      envelope: { result: parsed },
      payload: { result: parsed },
      rawText: null,
      success: null,
      errorText: null,
      errorCode: null,
      interrupted: false,
    }
  }
  if (!isRecord(parsed)) {
    return {
      envelope: {},
      payload: {},
      rawText: null,
      success: null,
      errorText: null,
      errorCode: null,
      interrupted: false,
    }
  }

  const payload = isRecord(parsed.data) ? parsed.data : parsed
  // A call cut off before a durable result carries the synthetic closure's
  // success:false and error object, but "started, outcome unknown" is not a
  // confirmed failure and must not render as one.
  const parsedStatus = (toText(parsed.status) || '').toLowerCase()
  const interrupted =
    parsedStatus === 'interrupted'
    || parsedStatus === 'outcome_unknown'
    || parsedStatus === 'outcome-unknown'
    || parsed.outcome_unknown === true
  const success = interrupted ? null : (toBoolean(parsed.success) ?? toBoolean(parsed.ok))
  const errorText = interrupted
    ? null
    : (
      toText(parsed.error)
      || toText(parsed.error_message)
      || toText(payload.error)
      || toText(payload.error_message)
    )
  const errorCode = interrupted
    ? null
    : (toText(parsed.error_code) || toText(parsed.code) || toText(payload.error_code) || toText(payload.code))
  return {
    envelope: parsed,
    payload,
    rawText: null,
    success,
    errorText,
    errorCode,
    interrupted,
  }
}

function normalizeCapabilityRow(value: Record<string, unknown>): GenerateCapabilityRowView | null {
  const transform = toText(value.transform)
  if (!transform) return null
  const selectedEngine = toRecord(value.selected_engine)
  return {
    transform,
    slot: toText(value.slot),
    status: normalizeCapabilityStatus(value.status),
    reason: toText(value.reason) || toText(value.reason_code),
    selectedEngine: toText(selectedEngine?.display_name) || toText(selectedEngine?.engine_id),
    outputSegmentType: toText(value.output_segment_type),
  }
}

function normalizeSlotRow(value: Record<string, unknown>): GenerateSlotRowView | null {
  const slot = toText(value.slot)
  if (!slot) return null
  const selectedEngine = toRecord(value.selected_engine)
  const candidates = toRecordArray(value.candidate_engines)
  return {
    slot,
    selectedEngine: toText(selectedEngine?.display_name) || toText(value.selected_engine_id),
    candidateCount: candidates.length,
  }
}

function normalizeBindingSet(value: Record<string, unknown>): GenerateBindingSetView | null {
  const name = toText(value.name) || toText(value.binding_set_id)
  if (!name) return null
  const slotSelections: Record<string, string | null> = {}
  const selections = toRecord(value.slot_selections)
  Object.entries(selections || {}).forEach(([key, selection]) => {
    slotSelections[key] = toText(selection)
  })
  return {
    name,
    displayName: toText(value.display_name),
    isDefault: Boolean(value.is_default),
    isActive: value.is_active !== false,
    slotSelections,
  }
}

function collectCapabilityRows(payload: Record<string, unknown>): GenerateCapabilityRowView[] {
  return toRecordArray(payload.transforms)
    .map((row) => normalizeCapabilityRow(row))
    .filter((row): row is GenerateCapabilityRowView => Boolean(row))
}

function collectSlotRows(payload: Record<string, unknown>): GenerateSlotRowView[] {
  return toRecordArray(payload.slots)
    .map((row) => normalizeSlotRow(row))
    .filter((row): row is GenerateSlotRowView => Boolean(row))
}

function collectBindingSets(payload: Record<string, unknown>): GenerateBindingSetView[] {
  const list = toRecordArray(payload.binding_sets)
    .map((item) => normalizeBindingSet(item))
    .filter((item): item is GenerateBindingSetView => Boolean(item))
  const single = toRecord(payload.binding_set)
  if (single) {
    const normalized = normalizeBindingSet(single)
    if (normalized && !list.some((item) => item.name === normalized.name)) list.unshift(normalized)
  }
  return list
}

function buildCapabilityCounts(
  rows: GenerateCapabilityRowView[],
  payload: Record<string, unknown>
): Record<GenerateCapabilityStatus, number> {
  const counts: Record<GenerateCapabilityStatus, number> = {
    available: 0,
    configured_but_blocked: 0,
    supported_but_unconfigured: 0,
    unsupported: 0,
    unknown: 0,
  }
  rows.forEach((row) => {
    counts[row.status] += 1
  })
  const statusCounts = toRecord(payload.status_counts)
  if (statusCounts) {
    CAPABILITY_STATUSES.forEach((status) => {
      const value = Number(statusCounts[status])
      if (Number.isFinite(value)) counts[status] = value
    })
  }
  return counts
}

function resolveEngineSummary(...sources: Array<Record<string, unknown> | null>): GenerateEngineSummary {
  for (const payload of sources) {
    if (!payload) continue
    const selectedEngine = toRecord(payload.selected_engine)
    const resolvedRoute = toRecord(payload.resolved_route)
    const engineId = toText(selectedEngine?.engine_id) || toText(payload.selected_engine_id) || toText(resolvedRoute?.engine_id)
    const displayName = toText(selectedEngine?.display_name) || toText(selectedEngine?.name)
    const targetRef = toText(resolvedRoute?.target_ref)
    const routeId = toText(resolvedRoute?.route_id) || toText(payload.route_id)
    if (engineId || displayName || targetRef || routeId) {
      return { engineId, displayName, targetRef, routeId }
    }
  }
  return { engineId: null, displayName: null, targetRef: null, routeId: null }
}

function resolveFollowup(payload: Record<string, unknown>): GenerateFollowupView | null {
  const followup = toRecord(payload.followup_affordance)
  if (!followup) return null
  const sources = Array.isArray(followup.sources) ? followup.sources : []
  const suggestedCallJson = followup.suggested_generate_call
    ? JSON.stringify(followup.suggested_generate_call, null, 2)
    : null
  return {
    editTransform: toText(followup.edit_transform),
    sourceCount: sources.length,
    selectionSemantics: toText(followup.selection_semantics),
    suggestedCallJson,
  }
}

function normalizeTaskStatusLabel(status: string | null, t: GenerateTranslator = tx): string | null {
  if (!status) return null
  const normalized = status.trim().toLowerCase().replace(/[\s-]+/g, '_')
  if (normalized === 'queued') return t(generateKey('taskStatus.queued'))
  if (normalized === 'running') return t(generateKey('taskStatus.running'))
  if (normalized === 'completed') return t(generateKey('taskStatus.completed'))
  if (normalized === 'failed') return t(generateKey('taskStatus.failed'))
  if (normalized === 'timeout') return t(generateKey('taskStatus.timeout'))
  if (normalized === 'cancelled') return t(generateKey('taskStatus.cancelled'))
  if (normalized === 'expired') return t(generateKey('taskStatus.expired'))
  return status
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => `${part.charAt(0).toLocaleUpperCase()}${part.slice(1).toLocaleLowerCase()}`)
    .join(' ')
}

function normalizeProgress(value: unknown): number | null {
  const numeric = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : Number.NaN
  if (!Number.isFinite(numeric)) return null
  return Math.max(0, Math.min(100, numeric))
}


function toFiniteNumber(value: unknown): number | null {
  const numeric = typeof value === 'number' ? value : typeof value === 'string' ? Number(value) : Number.NaN
  return Number.isFinite(numeric) ? numeric : null
}

function firstText(records: Array<Record<string, unknown> | null>, keys: string[]): string | null {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const value = toText(record[key])
      if (value) return value
    }
  }
  return null
}

function firstBoolean(records: Array<Record<string, unknown> | null>, keys: string[]): boolean | null {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const value = toBoolean(record[key])
      if (value !== null) return value
    }
  }
  return null
}

function firstNumber(records: Array<Record<string, unknown> | null>, keys: string[]): number | null {
  for (const record of records) {
    if (!record) continue
    for (const key of keys) {
      const value = toFiniteNumber(record[key])
      if (value !== null) return value
    }
  }
  return null
}

function isTerminalTaskStatus(status: string | null): boolean {
  return status === 'completed' || status === 'failed' || status === 'timeout' || status === 'cancelled' || status === 'expired'
}

function normalizeTaskReceipt(
  value: Record<string, unknown>,
  fallback: Record<string, unknown> = {},
  t: GenerateTranslator = tx,
): GenerateTaskReceiptView | null {
  const taskId = toText(value.task_id) || toText(fallback.task_id)
  if (!taskId) return null
  const status = (toText(value.status) || toText(fallback.status))?.toLowerCase() || null
  const resultNotification = toRecord(value.result_notification) || toRecord(value.resultNotification)
  const resultPayload = toRecord(value.result_payload) || toRecord(value.resultPayload)
  const resultDigest = toRecord(value.result_digest) || toRecord(value.resultDigest)
  const providerReceipt = toRecord(value.provider_receipt)
    || toRecord(value.providerReceipt)
    || toRecord(resultPayload?.provider_receipt)
    || toRecord(resultPayload?.providerReceipt)
    || toRecord(fallback.provider_receipt)
    || toRecord(fallback.providerReceipt)
  const providerTask = toRecord(value.provider_task)
    || toRecord(value.providerTask)
    || toRecord(fallback.provider_task)
    || toRecord(fallback.providerTask)
  const receipt = toRecord(value.receipt) || toRecord(fallback.receipt)
  const valueError = toRecord(value.error) || toRecord(value.error_info) || toRecord(value.errorInfo)
  const fallbackError = toRecord(fallback.error) || toRecord(fallback.error_info) || toRecord(fallback.errorInfo)
  const valueErrorDetail = toRecord(valueError?.detail) || toRecord(valueError?.details)
  const fallbackErrorDetail = toRecord(fallbackError?.detail) || toRecord(fallbackError?.details)
  const directRecords = [value, fallback]
  const providerRecords = [providerReceipt, providerTask, receipt]
  const lifecycleRecords = [...directRecords, ...providerRecords, valueErrorDetail, fallbackErrorDetail]
  const resultRecords = [resultDigest, resultPayload, resultNotification]
  const resultSeenAt = toText(value.result_seen_at) || toText(value.resultSeenAt)
  const taskSummary =
    toText(value.task_summary)
    || toText(value.taskSummary)
    || toText(value.summary)
    || toText(fallback.summary)
    || toText(resultNotification?.task_summary)
    || toText(resultNotification?.taskSummary)
  const warningCount = firstNumber([...lifecycleRecords, ...resultRecords], ['warning_count', 'warningCount'])
    ?? (Array.isArray(resultPayload?.warnings) ? resultPayload.warnings.length : null)
  const explicitPartialSuccess = firstBoolean([...lifecycleRecords, ...resultRecords], ['partial_success', 'partialSuccess'])
  const receiptStatus = firstText([...providerRecords, ...resultRecords], ['status'])?.toLowerCase().replace(/[\s-]+/g, '_')
  return {
    taskId,
    status,
    statusLabel: normalizeTaskStatusLabel(status, t),
    statusReason: toText(value.status_reason) || toText(value.statusReason) || toText(value.reason) || toText(fallback.status_reason) || toText(fallback.statusReason),
    transform: toText(value.transform) || toText(fallback.transform),
    routeId: toText(value.route_id) || toText(value.routeId) || toText(fallback.route_id) || toText(fallback.routeId),
    selectedEngineId: toText(value.selected_engine_id) || toText(value.selectedEngineId) || toText(fallback.selected_engine_id) || toText(fallback.selectedEngineId),
    waitCompleted: toBoolean(fallback.wait_completed) ?? toBoolean(fallback.waitCompleted),
    backgroundContinues: toBoolean(fallback.background_continues) ?? toBoolean(fallback.backgroundContinues),
    resultSeen: Boolean(resultSeenAt),
    resultAvailable: Boolean(resultNotification?.result_available ?? resultNotification?.resultAvailable) || Boolean(resultPayload),
    fetchAction: 'generate.get_task',
    nextStep: toText(fallback.next_step) || toText(fallback.nextStep) || toText(value.next_step) || toText(value.nextStep),
    progress: normalizeProgress(value.progress ?? fallback.progress),
    taskSummary,
    providerRequestId: firstText(providerRecords, ['provider_request_id', 'providerRequestId', 'request_id', 'requestId'])
      || firstText(directRecords, ['provider_request_id', 'providerRequestId', 'request_id', 'requestId']),
    pointCharged: firstNumber(lifecycleRecords, ['point_charged', 'pointCharged']),
    chargeDisplay: firstText(lifecycleRecords, ['charge_display', 'chargeDisplay', 'display_charge', 'displayCharge']),
    remoteContinues: firstBoolean(lifecycleRecords, ['remote_continues', 'remoteContinues']),
    remoteCancelled: firstBoolean(lifecycleRecords, ['remote_cancelled', 'remoteCancelled']),
    partialSuccess: explicitPartialSuccess === true || receiptStatus === 'partial_success',
    warningCount,
  }
}

function collectTaskReceipts(payload: Record<string, unknown>, envelope: Record<string, unknown>, t: GenerateTranslator = tx): GenerateTaskReceiptView[] {
  const tasks: GenerateTaskReceiptView[] = []
  const pushTask = (candidate: Record<string, unknown> | null, fallback: Record<string, unknown> = {}) => {
    if (!candidate) return
    const receipt = normalizeTaskReceipt(candidate, fallback, t)
    if (!receipt) return
    if (!tasks.some((item) => item.taskId === receipt.taskId)) tasks.push(receipt)
  }

  pushTask(toRecord(payload.task), payload)
  pushTask(toRecord(envelope.task), envelope)
  pushTask(payload, envelope)
  toRecordArray(payload.tasks).forEach((task) => pushTask(task, payload))
  toRecordArray(envelope.tasks).forEach((task) => pushTask(task, envelope))
  return tasks
}

function resolveOutputKind(
  previews: GenerateMediaPreview[],
  payload: Record<string, unknown>,
  request: GenerateRequestSummary
): GenerateMediaKind | null {
  if (previews[0]) return previews[0].kind
  const primary = toRecord(payload.primary_output)
  const modality = String(primary?.modality || request.to || '').trim().toUpperCase()
  if (modality === 'VIDEO') return 'video'
  if (modality === 'AUDIO' || modality === 'TTS') return 'audio'
  if (modality === 'IMAGE') return 'image'
  // TEXT (STT) is not a media kind and must not fall through to an image guess.
  return null
}

function resolveOutputLabel(kind: GenerateMediaKind | null, request: GenerateRequestSummary, t: GenerateTranslator = tx): string | null {
  if (!kind) return null
  if (kind === 'audio' && request.to === 'TTS') return t(generateKey('media.speech'))
  if (kind === 'audio') return t(generateKey('media.audio'))
  if (kind === 'video') return t(generateKey('media.video'))
  if (kind === 'image') return t(generateKey('media.image'))
  return t(generateKey('media.document'))
}

function pluralKey(count: number, singularKey: TranslationKey, pluralKeyValue: TranslationKey, t: GenerateTranslator, params?: Record<string, string | number>): string {
  return t(count === 1 ? singularKey : pluralKeyValue, { count, ...(params || {}) })
}

function buildSummary(args: {
  action: GenerateVisualAction
  payload: Record<string, unknown>
  envelope: Record<string, unknown>
  request: GenerateRequestSummary
  engine: GenerateEngineSummary
  previews: GenerateMediaPreview[]
  transcript?: GenerateTranscriptView | null
  capabilityRows: GenerateCapabilityRowView[]
  capabilityCounts: Record<GenerateCapabilityStatus, number>
  bindingSets: GenerateBindingSetView[]
  taskRows: GenerateTaskReceiptView[]
  errorText: string | null
  rawText: string | null
  t?: GenerateTranslator
}): string {
  const t = args.t || tx
  if (args.errorText) return args.errorText
  const directSummary = toText(args.envelope.summary) || toText(args.payload.summary)
  if (args.action === 'run') {
    const output = resolveOutputLabel(resolveOutputKind(args.previews, args.payload, args.request), args.request)
    const transform = formatGenerateTransform(args.request.transform)
    const engine = args.engine.displayName || args.engine.targetRef || args.engine.engineId
    if (args.previews.length > 0) {
      return [output ? t(generateKey('summary.outputReady'), { output }) : t(generateKey('summary.assetReady')), transform, engine].filter(Boolean).join(' · ')
    }
    const transcript = args.transcript
    if (transcript) {
      return [t(generateKey('summary.transcriptReady')), transform, engine].filter(Boolean).join(' · ')
    }
    const task = args.taskRows[0]
    if (task) {
      const taskStatus = task.statusLabel || t(generateKey('taskStatus.active'))
      if (task.resultAvailable && !task.resultSeen) return t(generateKey('summary.resultAvailableFetch'), { action: task.fetchAction, taskId: task.taskId })
      if (task.backgroundContinues === true || !isTerminalTaskStatus(task.status)) return t(generateKey('summary.taskStatusWithId'), { status: taskStatus, taskId: task.taskId })
      return t(generateKey('summary.taskStatusWithId'), { status: taskStatus, taskId: task.taskId })
    }
    if (directSummary) return directSummary
    return [transform ? t(generateKey('summary.generatedVia'), { transform }) : t(generateKey('summary.runCompleted')), engine].filter(Boolean).join(' · ')
  }
  if (args.action === 'get_task' || args.action === 'wait_task' || args.action === 'cancel_task' || args.action === 'retry_task' || args.action === 'mark_task_seen') {
    const task = args.taskRows[0]
    if (task) {
      if (task.resultAvailable && !task.resultSeen) return t(generateKey('summary.resultAvailableFetch'), { action: task.fetchAction, taskId: task.taskId })
      return t(generateKey('summary.taskStatusWithId'), { status: task.statusLabel || t(generateKey('labels.status')), taskId: task.taskId })
    }
  }
  if (args.action === 'list_tasks') {
    const unseen = args.taskRows.filter((task) => task.resultAvailable && !task.resultSeen).length
    const tasksLabel = pluralKey(args.taskRows.length, generateKey('counts.generateTask'), generateKey('counts.generateTasks'), t)
    const unseenLabel = unseen ? pluralKey(unseen, generateKey('counts.resultAvailable'), generateKey('counts.resultsAvailable'), t) : null
    return [tasksLabel, unseenLabel].filter(Boolean).join(' · ')
  }
  if (args.action === 'capabilities') {
    const total = args.capabilityRows.length
    const available = args.capabilityCounts.available
    const needsSetup = args.capabilityCounts.supported_but_unconfigured
    const blocked = args.capabilityCounts.configured_but_blocked
    if (total > 0) return [
      t(generateKey('summary.transformsAvailable'), { available, total }),
      needsSetup ? t(generateKey('summary.needSetup'), { count: needsSetup }) : null,
      blocked ? t(generateKey('summary.blocked'), { count: blocked }) : null,
    ].filter(Boolean).join(' · ')
  }
  if (args.action === 'resolve') {
    const status = normalizeCapabilityStatus(args.payload.status)
    const transform = formatGenerateTransform(args.request.transform || toText(args.payload.transform))
    return [transform, formatCapabilityStatus(status, t), toText(args.payload.reason)].filter(Boolean).join(' · ')
  }
  if (args.action === 'list_binding_sets') {
    return pluralKey(args.bindingSets.length, generateKey('counts.bindingSet'), generateKey('counts.bindingSets'), t)
  }
  if (args.action === 'get_binding_set' || args.action === 'upsert_binding_set' || args.action === 'activate_binding_set' || args.action === 'delete_binding_set') {
    const binding = args.bindingSets[0]
    if (directSummary) return directSummary
    return binding ? `${actionLabel(args.action, t)} · ${binding.displayName || binding.name}` : t(generateKey('summary.actionCompleted'), { action: actionLabel(args.action, t) })
  }
  if (directSummary) return directSummary
  if (args.rawText) return truncateText(args.rawText, 180)
  return t(generateKey('summary.actionCompleted'), { action: actionLabel(args.action, t) })
}

export function buildGenerateViewModel(block: GenerateToolBlock, translator?: GenerateTranslator): GenerateViewModel {
  const t = translator || tx
  const requestPayload = resolveRequestPayload(block)
  const { envelope, payload, rawText, success, errorText, errorCode, interrupted } = parseResult(block)
  const action = normalizeAction(
    requestPayload?.action
    || envelope.action
    || payload.action
    || (requestPayload?.from || requestPayload?.to || requestPayload?.prompt ? 'run' : null)
  )
  const nestedResultPayload = collectNestedMediaPayloads(payload)[0] || null
  const taskPayload = toRecord(payload.task) || toRecord(envelope.task)
  const payloadTransform = toText(payload.transform) || toText(nestedResultPayload?.transform) || toText(taskPayload?.transform)
  const splitPayloadTransform = splitTransform(payloadTransform)
  const from =
    toText(requestPayload?.from)
    || toText(payload.from)
    || toText(nestedResultPayload?.from)
    || toText(taskPayload?.from_modality)
    || toText(taskPayload?.from)
    || splitPayloadTransform.from
  const to =
    toText(requestPayload?.to)
    || toText(payload.to)
    || toText(nestedResultPayload?.to)
    || toText(taskPayload?.to_modality)
    || toText(taskPayload?.to)
    || splitPayloadTransform.to
  const transform = payloadTransform || (from && to ? `${from}->${to}` : null)
  const request: GenerateRequestSummary = {
    action,
    from: from ? from.toUpperCase() : null,
    to: to ? to.toUpperCase() : null,
    transform: transform ? transform.toUpperCase() : null,
    prompt: toText(requestPayload?.prompt) || toText(payload.prompt),
    bindingSet: toText(requestPayload?.binding_set) || toText(payload.binding_set),
    sourceCount: Array.isArray(requestPayload?.sources) ? requestPayload.sources.length : 0,
    parameters: collectParameters(requestPayload, t),
  }
  const mediaPreviews = collectMediaPreviews(payload, envelope, block)
  const primaryPreview = mediaPreviews[0] || null
  const transcript = collectTranscript(payload, envelope, request, t)
  const capabilityRows = collectCapabilityRows(payload)
  if (action === 'resolve' && capabilityRows.length === 0) {
    const row = normalizeCapabilityRow(payload)
    if (row) capabilityRows.push(row)
  }
  const slotRows = collectSlotRows(payload)
  const bindingSets = collectBindingSets(payload)
  const capabilityCounts = buildCapabilityCounts(capabilityRows, payload)
  const engine = resolveEngineSummary(nestedResultPayload, payload, taskPayload, envelope)
  const outputKind = resolveOutputKind(mediaPreviews, nestedResultPayload || payload, request)
  const taskRows = collectTaskReceipts(payload, envelope, t)
  const task = taskRows[0] || null
  const status = normalizeCapabilityStatus(payload.status)
  const statusLabel = status !== 'unknown' ? formatCapabilityStatus(status, t) : null
  const statusReason = toText(payload.reason) || toText(payload.reason_code) || null
  const summary = buildSummary({
    action,
    payload,
    envelope,
    request,
    engine,
    previews: mediaPreviews,
    transcript,
    capabilityRows,
    capabilityCounts,
    bindingSets,
    taskRows,
    errorText,
    rawText,
    t,
  })

  return {
    connectorLabel: 'GENERATE',
    action,
    actionLabel: actionLabel(action, t),
    request,
    engine,
    outputKind,
    outputLabel: resolveOutputLabel(outputKind, request, t),
    mediaPreviews,
    primaryPreview,
    transcript,
    summary,
    statusLabel,
    statusReason,
    errorText,
    errorCode,
    interrupted,
    success,
    capabilityRows,
    slotRows,
    capabilityCounts,
    bindingSets,
    followup: resolveFollowup(payload),
    task,
    taskRows,
    requestJson: buildToolResultJsonDisplay(requestPayload),
    resultJson: buildToolResultJsonDisplay(payload),
    detailJson: buildToolResultJsonDisplay(envelope),
  }
}
