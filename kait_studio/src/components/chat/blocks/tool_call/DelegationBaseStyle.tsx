import { memo, useCallback, useMemo, useState, type Dispatch, type SetStateAction } from 'react'
import { Bot, ChevronDown, ChevronRight } from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import {
  AudioCard,
  DocumentCard,
  ImageCard,
  VideoCard,
} from '../../../common/markdown/renderers/MediaEmbedRenderer'
import { ThemedToolIcon, getThemedToolIconStyle } from '../../../common/ThemedToolIcon'
import { normalizeProfileImageCandidate } from '../../../../utils/profileImageGuard'
import useStore from '../../../../stores/useStore'
import {
  ToolCallFamilyCanvas,
  ToolCallFamilySignals,
  buildToolCallFamilyPanelClassName,
  buildToolCallFamilyRootClassName,
} from './toolCallVisualGrammar'
import {
  buildToolCallExpandButtonClassName,
  resolveToolCallStatusTone,
  useToolCallSegmentChrome,
} from './segmentChrome'
import {
  buildToolResultJsonDisplay,
  buildToolResultMarkdown,
  extractToolResultMediaPreview,
  type ToolResultMediaPreview,
} from './resultRender'
import { VideoWindowReceipt, videoWindowLabel } from './VideoWindowReceipt'
import { useTranslation, type TranslationKey } from '../../../../locales'
import {
  formatCompactCount,
  parsePartialArguments,
  projectLiveArguments,
  type LiveArgumentSpec,
} from '../../utils/liveToolArguments'
import { LiveDraftStrip } from './LiveDraftStrip'
import { isToolResultInterruptedPayload } from '../../utils/toolResultFailure'

export type DelegationVariant =
  | 'delegate_task'
  | 'fetch_delegation_result'
  | 'scan_intelligence_network'
  | 'ai_network_lookup'
  | 'ai_network_delegate'
  | 'ai_network_fetch_result'
  | 'ai_network_cancel'
  | 'ai_network_batch_launch'
  | 'ai_network_batch_collect'
  | 'ai_network_tickets'
  | 'ai_network_queue'
  | 'ai_network_action'

/**
 * What a delegation call's streaming arguments mean: the target is identity,
 * the instruction (or lookup query) is the body being written.
 */
const DELEGATION_LIVE_ARGUMENT_SPEC: LiveArgumentSpec = {
  headerKeys: ['action', 'target_ai_id'],
  bodyKeys: ['instruction', 'query'],
}

export interface DelegationStyleBlock {
  toolName?: string
  status?: 'generating' | 'running' | 'completed' | 'error' | string
  completed?: boolean
  renderSlot?: 'tool_call' | 'skeleton' | 'tool_output'
  arguments?: unknown
  result?: unknown
  resultProjection?: Record<string, unknown>
  error?: string
  [key: string]: unknown
}

interface DelegationBaseStyleProps {
  variant: DelegationVariant
  block: DelegationStyleBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface DelegationTheme {
  label: string
  iconUrl: string
  skeletonSteps: string[]
  runningMessage: string
  doneMessage: string
  unknownTarget: string
}

interface ParsedResult {
  root: Record<string, unknown>
  payload: Record<string, unknown>
  rawText: string | null
  errorText: string | null
  interrupted: boolean
}

interface DelegationTarget {
  id: string | null
  name: string | null
  profileImageUrl: string | null
  role: string | null
}

interface LiveProjectionPreviewInfo {
  owner: string
  projection: Record<string, unknown> | null
  inferredFromOmittedMarker: boolean
}

interface LiveProjectionDebugPayload {
  boundary: {
    type: 'live_projection_preview'
    full_result_owner: string
    inferred_from_omitted_marker: boolean
  }
  projection?: Record<string, unknown>
  request?: Record<string, unknown>
  live_result?: unknown
  parsed_payload?: Record<string, unknown>
}

type DelegationTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const delegationKey = (suffix: string): TranslationKey => `toolSegments.delegation.${suffix}` as TranslationKey
const delegationVariantKey = (variant: DelegationVariant, suffix: string): TranslationKey => `toolSegments.delegation.variants.${variant}.${suffix}` as TranslationKey

const VARIANT_THEME: Record<DelegationVariant, DelegationTheme> = {
  ai_network_lookup: {
    label: 'AI Network Lookup',
    iconUrl: '/tool-icons/agent/scan_intelligence_network.svg',
    skeletonSteps: [
      'Reading intelligence network policy',
      'Scanning reachable AI profiles',
      'Compacting capability matches',
    ],
    runningMessage: 'Looking up AI network candidates',
    doneMessage: 'AI network lookup ready',
    unknownTarget: 'Network lookup scope',
  },
  ai_network_delegate: {
    label: 'AI Network Delegate',
    iconUrl: '/tool-icons/agent/delegate_task.svg',
    skeletonSteps: [
      'Resolving target AI identity',
      'Preparing compressed delegation payload',
      'Registering parent follow-through ticket',
    ],
    runningMessage: 'Delegating through AI Network',
    doneMessage: 'AI Network delegation dispatched',
    unknownTarget: 'Target AI pending',
  },
  ai_network_fetch_result: {
    label: 'AI Network Fetch Result',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Resolving delegation ticket',
      'Waiting for worker terminal evidence',
      'Marking parent follow-through state',
    ],
    runningMessage: 'Fetching AI Network result',
    doneMessage: 'AI Network result synchronized',
    unknownTarget: 'Delegation ticket pending',
  },
  ai_network_cancel: {
    label: 'AI Network Cancel',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Resolving delegation ticket',
      'Recording the stop request',
      'Closing queued follow-ups',
    ],
    runningMessage: 'Requesting worker stop',
    doneMessage: 'Worker stop requested',
    unknownTarget: 'Delegation ticket pending',
  },
  ai_network_batch_launch: {
    label: 'AI Network Batch Launch',
    iconUrl: '/tool-icons/agent/delegate_task.svg',
    skeletonSteps: [
      'Checking every batch item',
      'Registering the batch for one collection',
      'Launching worker AIs',
    ],
    runningMessage: 'Launching a batch of workers',
    doneMessage: 'Batch registered',
    unknownTarget: 'Batch of worker AIs',
  },
  ai_network_batch_collect: {
    label: 'AI Network Batch Collect',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Resolving the batch',
      'Waiting for every worker to finish',
      'Collecting ordered results once',
    ],
    runningMessage: 'Collecting batch results',
    doneMessage: 'Batch checked',
    unknownTarget: 'Delegation batch',
  },
  ai_network_tickets: {
    label: 'AI Network Tickets',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Reading delegation tickets',
      'Checking unread worker results',
      'Summarizing open obligations',
    ],
    runningMessage: 'Reading delegation tickets',
    doneMessage: 'Tickets listed',
    unknownTarget: 'Delegated work in this session',
  },
  ai_network_queue: {
    label: 'AI Network Queue',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Reading queued follow-ups',
      'Ordering by position',
      'Summarizing queue state',
    ],
    runningMessage: 'Reading the follow-up queue',
    doneMessage: 'Queue listed',
    unknownTarget: 'Queued follow-ups',
  },
  ai_network_action: {
    label: 'AI Network',
    iconUrl: '/tool-icons/agent/ai_network.svg',
    skeletonSteps: [
      'Reading the AI Network request',
      'Applying AI Network policy',
      'Waiting for the result',
    ],
    runningMessage: 'Running an AI Network action',
    doneMessage: 'AI Network action finished',
    unknownTarget: 'AI Network action',
  },
  delegate_task: {
    label: 'Delegate Task',
    iconUrl: '/tool-icons/agent/delegate_task.svg',
    skeletonSteps: [
      'Selecting optimal delegate profile',
      'Preparing task handoff payload',
      'Opening delegated execution session',
    ],
    runningMessage: 'Delegation handoff in progress',
    doneMessage: 'Delegation request dispatched',
    unknownTarget: 'Target AI pending',
  },
  fetch_delegation_result: {
    label: 'Fetch Delegation Result',
    iconUrl: '/tool-icons/agent/fetch_delegation_result.svg',
    skeletonSteps: [
      'Locating delegated execution context',
      'Collecting remote result packets',
      'Rehydrating task summary output',
    ],
    runningMessage: 'Fetching delegated result stream',
    doneMessage: 'Delegation result synchronized',
    unknownTarget: 'Delegated source pending',
  },
  scan_intelligence_network: {
    label: 'Scan Intelligence Network',
    iconUrl: '/tool-icons/agent/scan_intelligence_network.svg',
    skeletonSteps: [
      'Discovering reachable intelligence agents',
      'Sampling capability and availability',
      'Ranking viable delegation candidates',
    ],
    runningMessage: 'Scanning intelligence network topology',
    doneMessage: 'Network intelligence snapshot ready',
    unknownTarget: 'Network scan target pending',
  },
}

const TARGET_RECORD_KEYS = [
  'target',
  'delegate',
  'delegation',
  'delegated_ai',
  'ai_profile',
  'profile',
  'agent',
  'worker',
  'assignee',
  'result',
  'data',
] as const

const TARGET_ID_KEYS = [
  'target_ai_id',
  'target_ai_ids',
  'target_ai_instance_id',
  'targetAiId',
  'delegate_to_ai_instance_id',
  'delegated_ai_instance_id',
  'delegated_ai_id',
  'ai_instance_id',
  'ai_id',
  'target_id',
  'delegate_id',
  'agent_id',
  'worker_id',
  'id',
] as const

const TARGET_NAME_KEYS = [
  'target_ai_name',
  'delegate_ai_name',
  'delegated_ai_name',
  'ai_name',
  'display_name',
  'target_name',
  'agent_name',
  'worker_name',
  'name',
] as const

const TARGET_IMAGE_KEYS = [
  'profile_image_url',
  'profileImageUrl',
  'avatar_url',
  'avatarUrl',
  'image_url',
  'imageUrl',
] as const

const TARGET_ROLE_KEYS = ['role', 'category', 'type'] as const
const STORE_ID_KEYS = ['ai_instance_id', 'aiInstanceId', 'id'] as const
const STORE_NAME_KEYS = ['name', 'display_name', 'ai_name', 'aiName'] as const

const META_FIELDS: Array<[keyof Record<string, unknown>, TranslationKey]> = [
  ['action', delegationKey('meta.action')],
  ['mode', delegationKey('meta.mode')],
  ['route', delegationKey('meta.route')],
  ['batch_id', delegationKey('meta.batch')],
  ['item_count', delegationKey('meta.itemCount')],
  ['launched_count', delegationKey('meta.launched')],
  ['ticket_id', delegationKey('meta.ticket')],
  ['delegation_execution_id', delegationKey('meta.delegation')],
  ['execution_id', delegationKey('meta.execution')],
  ['task_id', delegationKey('meta.task')],
  ['job_id', delegationKey('meta.job')],
  ['session_key', delegationKey('meta.session')],
  ['status', delegationKey('meta.status')],
  ['state', delegationKey('meta.state')],
  ['latency_ms', delegationKey('meta.latency')],
  ['result_count', delegationKey('meta.resultCount')],
  ['count', delegationKey('meta.count')],
  ['total_count', delegationKey('meta.total')],
  ['network_size', delegationKey('meta.networkSize')],
  ['reachable_agents', delegationKey('meta.reachable')],
]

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

function compactText(value: string, max = 160): string {
  const compact = value.replace(/\s+/g, ' ').trim()
  if (compact.length <= max) return compact
  return `${compact.slice(0, max)}...`
}

function parseJsonSafely(raw: string): unknown {
  const text = raw.trim()
  if (!text) return raw
  const parseCandidate =
    (text.startsWith('{') && text.endsWith('}')) ||
    (text.startsWith('[') && text.endsWith(']')) ||
    (text.startsWith('"') && text.endsWith('"'))
  if (!parseCandidate) return raw

  try {
    return JSON.parse(text) as unknown
  } catch {
    try {
      const fixed = text.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
      return JSON.parse(fixed) as unknown
    } catch {
      return raw
    }
  }
}

function parseArguments(block: DelegationStyleBlock): Record<string, unknown> {
  const fallback = (block as { toolArgs?: unknown; tool_args?: unknown })
  const raw = block.arguments ?? fallback.toolArgs ?? fallback.tool_args
  if (isRecord(raw)) return raw
  if (typeof raw === 'string') {
    const parsed = parseJsonSafely(raw)
    if (isRecord(parsed)) return parsed
  }
  return {}
}

function parseResult(raw: unknown, fallbackError?: string): ParsedResult {
  let parsed = raw
  if (typeof parsed === 'string') {
    parsed = parseJsonSafely(parsed)
  }

  if (isRecord(parsed)) {
    const payload =
      isRecord(parsed.data) ? parsed.data : isRecord(parsed.result) ? parsed.result : parsed
    // A call cut off before a durable result: the synthetic closure still carries
    // success:false and an error object, but "started, outcome unknown" is not a
    // confirmed failure.
    const interrupted = isToolResultInterruptedPayload(parsed)
    const errorText = interrupted
      ? null
      : (
        toText(fallbackError) ||
        toText(parsed.error_message) ||
        toText(parsed.error) ||
        toText(payload.error_message) ||
        toText(payload.error)
      )
    return { root: parsed, payload, rawText: null, errorText, interrupted }
  }

  if (Array.isArray(parsed)) {
    return {
      root: {},
      payload: { items: parsed },
      rawText: null,
      errorText: toText(fallbackError),
      interrupted: false,
    }
  }

  return {
    root: {},
    payload: {},
    rawText: toText(parsed),
    errorText: toText(fallbackError),
    interrupted: false,
  }
}

function collectCandidateRecords(records: Record<string, unknown>[]): Record<string, unknown>[] {
  const unique: Record<string, unknown>[] = []
  const seen = new Set<Record<string, unknown>>()

  const push = (value: unknown): void => {
    if (!isRecord(value) || seen.has(value)) return
    seen.add(value)
    unique.push(value)
  }

  records.forEach((record) => push(record))

  records.forEach((record) => {
    TARGET_RECORD_KEYS.forEach((key) => {
      const candidate = record[key]
      if (isRecord(candidate)) {
        push(candidate)
        return
      }
      if (Array.isArray(candidate)) {
        candidate.slice(0, 3).forEach((item) => push(item))
      }
    })
  })

  return unique
}

function pickFirstText(records: Record<string, unknown>[], keys: readonly string[]): string | null {
  for (const record of records) {
    for (const key of keys) {
      const text = toText(record[key])
      if (text) return text
    }
  }
  return null
}

function resolveTarget(
  backendPayload: Record<string, unknown>,
  backendRoot: Record<string, unknown>,
  requestArgs: Record<string, unknown>
): DelegationTarget {
  const records = collectCandidateRecords([backendPayload, backendRoot, requestArgs])
  const id = pickFirstText(records, TARGET_ID_KEYS)
  const name = pickFirstText(records, TARGET_NAME_KEYS)
  const role = pickFirstText(records, TARGET_ROLE_KEYS)
  const imageCandidate = pickFirstText(records, TARGET_IMAGE_KEYS)
  const profileImageUrl = normalizeProfileImageCandidate(imageCandidate)
  return {
    id,
    name: name || (id ? `AI ${id.slice(0, 8)}` : null),
    profileImageUrl,
    role,
  }
}

function normalizeLookup(value: string | null | undefined): string {
  return (value || '').trim().toLowerCase()
}

function resolveImageFromRecord(record: Record<string, unknown>): string | null {
  const records = collectCandidateRecords([record])
  const imageCandidate = pickFirstText(records, TARGET_IMAGE_KEYS)
  return normalizeProfileImageCandidate(imageCandidate)
}

function getCandidateRecords(
  aiInstances: Array<Record<string, unknown>> | undefined,
  currentAI: Record<string, unknown> | null | undefined,
  chatSubscriptions: Array<Record<string, unknown>> | undefined
): Record<string, unknown>[] {
  const candidates: Record<string, unknown>[] = []
  if (Array.isArray(aiInstances)) {
    aiInstances.forEach((item) => {
      if (!isRecord(item)) return
      candidates.push(item)
    })
  }
  if (isRecord(currentAI)) candidates.push(currentAI)
  if (Array.isArray(chatSubscriptions)) {
    chatSubscriptions.forEach((subscription) => {
      if (!isRecord(subscription)) return
      candidates.push({
        aiInstanceId: subscription.aiInstanceId,
        aiName: subscription.aiName,
        profileImageUrl: subscription.profileImageUrl,
      })
    })
  }
  return candidates
}

function findStoreMatchedTarget(
  target: DelegationTarget,
  aiInstances: Array<Record<string, unknown>> | undefined,
  currentAI: Record<string, unknown> | null | undefined,
  chatSubscriptions: Array<Record<string, unknown>> | undefined
): Partial<DelegationTarget> {
  const candidates = getCandidateRecords(aiInstances, currentAI, chatSubscriptions)
  if (candidates.length === 0) return {}

  const targetId = normalizeLookup(target.id)
  const targetName = normalizeLookup(target.name)

  const byId = targetId
    ? candidates.find((candidate) => {
        const candidateId = pickFirstText([candidate], STORE_ID_KEYS)
        return normalizeLookup(candidateId) === targetId
      })
    : undefined

  const byName = !byId && targetName
    ? candidates.find((candidate) => {
        const candidateName = pickFirstText([candidate], STORE_NAME_KEYS)
        return normalizeLookup(candidateName) === targetName
      })
    : undefined

  const matched = byId || byName
  if (!matched) return {}

  const profileImageUrl = resolveImageFromRecord(matched)
  const storeName = pickFirstText([matched], STORE_NAME_KEYS)
  const storeId = pickFirstText([matched], STORE_ID_KEYS)
  const storeRole = pickFirstText([matched], TARGET_ROLE_KEYS)

  return {
    id: storeId || target.id,
    name: storeName || target.name,
    role: storeRole || target.role,
    profileImageUrl: profileImageUrl || target.profileImageUrl,
  }
}

function buildJsonDisplay(value: unknown) {
  return buildToolResultJsonDisplay(value)
}

const MEDIA_RESULT_KEYS = [
  'asset',
  'assets',
  'attachments',
  'content',
  'final_response',
  'generated_assets',
  'images',
  'media',
  'output',
  'output_segments',
  'result',
  'saved_audios',
  'saved_images',
  'saved_videos',
  'segments',
  'visual_artifacts',
] as const

function hasRichResultShape(value: Record<string, unknown>): boolean {
  return MEDIA_RESULT_KEYS.some((key) => value[key] !== undefined)
}

function resolveRenderableResultValue(parsed: ParsedResult): unknown {
  if (hasRichResultShape(parsed.payload)) return parsed.payload
  if (hasRichResultShape(parsed.root)) return parsed.root

  const candidates = [
    parsed.payload.output_markdown,
    parsed.payload.details_markdown,
    parsed.payload.markdown,
    parsed.payload.final_response,
    parsed.payload.result_text,
    parsed.payload.output,
    parsed.payload.result,
    parsed.payload.content,
    parsed.root.output_markdown,
    parsed.root.markdown,
    parsed.root.final_response,
    parsed.root.result_text,
    parsed.root.output,
    parsed.root.result,
    parsed.rawText,
  ]

  for (const candidate of candidates) {
    if (candidate === null || candidate === undefined) continue
    return candidate
  }

  return Object.keys(parsed.payload).length > 0 ? parsed.payload : parsed.root
}

function stripMediaOnlyMarkdown(value: string): string {
  return value
    .replace(/!\[[^\]]*]\([^)]+\)/g, '')
    .replace(/\[(?:Video Source|Audio Source)[^\]]*]\([^)]+\)/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

function hasNonMediaMarkdownText(value: string | null): boolean {
  return Boolean(value && stripMediaOnlyMarkdown(value).length > 0)
}

function isMediaOnlyResultText(value: string | null): boolean {
  if (!value) return false
  const mediaPreview = extractToolResultMediaPreview(value)
  if (!mediaPreview) return false
  const mediaMarkdown = buildToolResultMarkdown(value)
  return !hasNonMediaMarkdownText(mediaMarkdown)
}

function mediaReadySummary(preview: ToolResultMediaPreview, t: DelegationTranslator): string {
  if (preview.kind === 'video' && preview.videoWindow) return videoWindowLabel(preview.videoWindow, t)
  if (preview.kind === 'image') return t(delegationKey('media.imageReady'))
  if (preview.kind === 'video') return t(delegationKey('media.videoReady'))
  if (preview.kind === 'audio') return t(delegationKey('media.audioReady'))
  return t(delegationKey('media.fileReady'))
}

function renderDelegationMediaPreview(preview: ToolResultMediaPreview) {
  if (preview.kind === 'image') {
    return (
      <ImageCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        alt={preview.label || preview.fileName || 'AI Network result image'}
        surfaceAction="preview"
        className="my-0"
        surfaceClassName="w-full"
        mediaClassName="block h-auto max-h-64 w-full object-contain"
      />
    )
  }

  if (preview.kind === 'video' && preview.videoWindow) {
    return <VideoWindowReceipt url={preview.url} fileName={preview.fileName} videoWindow={preview.videoWindow} />
  }

  if (preview.kind === 'video') {
    return (
      <VideoCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        className="my-0"
        surfaceClassName="w-full"
        mediaClassName="block max-h-64 w-full rounded-lg object-contain"
      />
    )
  }

  if (preview.kind === 'audio') {
    return (
      <AudioCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        className="my-0"
      />
    )
  }

  return (
    <DocumentCard
      url={preview.url}
      fileName={preview.fileName || undefined}
      mimeType={preview.mimeType || undefined}
      className="my-0"
    />
  )
}

function renderDelegationMediaSource(preview: ToolResultMediaPreview) {
  const sourceText = preview.sourceText || preview.fileName || preview.label || null
  if (!sourceText) return null

  return (
    <div className={clsx('mt-1 text-[10px] text-ide-muted', preview.videoWindow ? '[overflow-wrap:anywhere]' : 'truncate')} title={sourceText}>
      {preview.videoWindow && preview.fileName ? preview.fileName : sourceText}
    </div>
  )
}

const OMITTED_CHARS_PREVIEW_PATTERN = /\.\.\.\s+\d+\s+chars omitted\s+\.\.\./i

function containsOmittedCharsPreviewMarker(value: unknown, depth = 8, seen = new WeakSet<object>()): boolean {
  if (depth <= 0 || value === null || value === undefined) return false
  if (typeof value === 'string') return OMITTED_CHARS_PREVIEW_PATTERN.test(value)
  if (typeof value !== 'object') return false
  if (seen.has(value)) return false
  seen.add(value)

  if (Array.isArray(value)) {
    return value.some((item) => containsOmittedCharsPreviewMarker(item, depth - 1, seen))
  }

  return Object.values(value as Record<string, unknown>).some((item) =>
    containsOmittedCharsPreviewMarker(item, depth - 1, seen)
  )
}

function looksStructuredText(value: string): boolean {
  const text = value.trim()
  return text.startsWith('{') || text.startsWith('[')
}

function resolveProjectionRecord(block: DelegationStyleBlock, parsed: ParsedResult): Record<string, unknown> | null {
  if (isRecord(block.resultProjection)) return block.resultProjection

  const markers: Record<string, unknown> = {}
  ;[
    block,
    parsed.root,
    parsed.payload,
  ].forEach((record) => {
    if (!isRecord(record)) return
    ;[
      'stream_payload_sanitized',
      'stream_projection_full_result_ssot',
      'stream_payload_policy',
      'tool_result_budget',
    ].forEach((key) => {
      if (record[key] !== undefined) markers[key] = record[key]
    })
  })

  return Object.keys(markers).length > 0 ? markers : null
}

function isSanitizedLiveProjection(projection: Record<string, unknown> | null): boolean {
  if (!projection) return false
  if (projection.stream_payload_sanitized === true) return true
  if (projection.stream_projection_full_result_ssot === 'tool_message_history') return true
  const budget = projection.tool_result_budget
  return isRecord(budget) && budget.truncated === true
}

function resolveLiveProjectionPreviewInfo(
  variant: DelegationVariant,
  block: DelegationStyleBlock,
  parsed: ParsedResult,
  resultValue: unknown
): LiveProjectionPreviewInfo | null {
  const projection = resolveProjectionRecord(block, parsed)
  if (isSanitizedLiveProjection(projection)) {
    return {
      owner: toText(projection?.stream_projection_full_result_ssot) || 'tool_message_history',
      projection,
      inferredFromOmittedMarker: false,
    }
  }

  if (
    variant.startsWith('ai_network')
    && (
      containsOmittedCharsPreviewMarker(resultValue)
      || containsOmittedCharsPreviewMarker(parsed.root)
      || containsOmittedCharsPreviewMarker(parsed.payload)
    )
  ) {
    return {
      owner: 'tool_message_history',
      projection,
      inferredFromOmittedMarker: true,
    }
  }

  return null
}

function buildLiveProjectionDebugPayload(
  args: Record<string, unknown>,
  parsed: ParsedResult,
  preview: LiveProjectionPreviewInfo
): LiveProjectionDebugPayload {
  const debugPayload: LiveProjectionDebugPayload = {
    boundary: {
      type: 'live_projection_preview',
      full_result_owner: preview.owner,
      inferred_from_omitted_marker: preview.inferredFromOmittedMarker,
    },
  }

  if (preview.projection && Object.keys(preview.projection).length > 0) {
    debugPayload.projection = preview.projection
  }
  if (Object.keys(args).length > 0) {
    debugPayload.request = args
  }
  if (Object.keys(parsed.root).length > 0) {
    debugPayload.live_result = parsed.root
  } else if (parsed.rawText) {
    debugPayload.live_result = parsed.rawText
  }
  if (Object.keys(parsed.payload).length > 0 && parsed.payload !== parsed.root) {
    debugPayload.parsed_payload = parsed.payload
  }

  return debugPayload
}

function resolveStatus(
  block: DelegationStyleBlock,
  hasError: boolean,
  interrupted: boolean
): { running: boolean; done: boolean; error: boolean; skeleton: boolean; interrupted: boolean } {
  const status = typeof block.status === 'string' ? block.status.trim().toLowerCase() : ''
  if (hasError || status === 'error' || status === 'failed' || status === 'cancelled') {
    return { running: false, done: false, error: true, skeleton: false, interrupted: false }
  }

  // Checked before the completed branch: an interrupted call is marked
  // completed:true by the synthetic closure, but it did not finish.
  if (interrupted || status === 'interrupted' || status === 'outcome_unknown' || status === 'outcome-unknown') {
    return { running: false, done: false, error: false, skeleton: false, interrupted: true }
  }

  if (block.completed === true || status === 'completed' || status === 'done' || status === 'success') {
    return { running: false, done: true, error: false, skeleton: false, interrupted: false }
  }

  const skeleton = block.renderSlot === 'skeleton' || status === 'generating' || status === 'pending'
  if (skeleton || status === 'running' || status === 'in_progress' || status === 'in-progress' || !status) {
    return { running: true, done: false, error: false, skeleton, interrupted: false }
  }

  return { running: false, done: true, error: false, skeleton: false, interrupted: false }
}

function resolveSummary(
  theme: DelegationTheme,
  parsed: ParsedResult,
  running: boolean,
  error: boolean,
  interrupted: boolean,
  t: DelegationTranslator
): string {
  if (error) return parsed.errorText || t(delegationKey('messages.flowFailed'))
  if (running) return theme.runningMessage

  const summary =
    toText(parsed.payload.summary) ||
    toText(parsed.payload.message) ||
    toText(parsed.payload.status_message) ||
    toText(parsed.root.summary) ||
    toText(parsed.root.message)
  if (summary) return compactText(summary)

  if (parsed.rawText && !looksStructuredText(parsed.rawText)) {
    return compactText(parsed.rawText)
  }
  // An interrupted call did not finish: "done" would claim a result it never returned.
  if (interrupted) return t('workHub.status.interrupted' as TranslationKey)
  return theme.doneMessage
}

function collectMetaLines(
  args: Record<string, unknown>,
  parsed: ParsedResult,
  target: DelegationTarget,
  t: DelegationTranslator
): Array<{ key: string; value: string }> {
  const lines: Array<{ key: string; value: string }> = []
  const values = [parsed.payload, parsed.root, args]

  META_FIELDS.forEach(([field, labelKey]) => {
    for (const candidate of values) {
      const text = toText(candidate[field])
      if (!text) continue
      lines.push({ key: t(labelKey), value: text })
      break
    }
  })

  if (target.id) {
    lines.push({ key: t(delegationKey('meta.targetAiId')), value: target.id })
  }
  if (target.role) {
    lines.push({ key: t(delegationKey('meta.targetRole')), value: target.role })
  }

  const deduped: Array<{ key: string; value: string }> = []
  const seen = new Set<string>()
  lines.forEach((line) => {
    const fingerprint = `${line.key}:${line.value}`
    if (seen.has(fingerprint)) return
    seen.add(fingerprint)
    deduped.push(line)
  })
  return deduped
}

function resolveDetailsMarkdown(parsed: ParsedResult, liveProjectionPreview: LiveProjectionPreviewInfo | null): string | null {
  if (liveProjectionPreview) return null

  const candidates = [
    parsed.payload.details_markdown,
    parsed.payload.markdown,
    parsed.payload.output_markdown,
    parsed.payload.result_text,
    parsed.payload.output,
    parsed.payload.result,
    parsed.root.details_markdown,
    parsed.root.markdown,
    parsed.root.result_text,
  ]

  for (const candidate of candidates) {
    const text = toText(candidate)
    if (!text || looksStructuredText(text)) continue
    return text
  }

  if (parsed.rawText && !looksStructuredText(parsed.rawText)) {
    return parsed.rawText
  }

  return null
}

function formatAiNetworkScalar(value: unknown): string | null {
  const text = toText(value)
  return text ? text.replace(/\s+/g, ' ').trim() : null
}

function formatAiNetworkSummaryRecord(record: unknown): string | null {
  if (!isRecord(record)) return null
  const entries = Object.entries(record)
    .map(([key, value]) => {
      const text = formatAiNetworkScalar(value)
      return text ? `- ${key}: ${text}` : null
    })
    .filter((entry): entry is string => Boolean(entry))
  return entries.length > 0 ? entries.join('\n') : null
}

const AI_NETWORK_CARD_ROW_LIMIT = 12
/** Per-item result preview inside a batch-collect card; the full body stays in "all results". */
export const AI_NETWORK_BATCH_RESULT_PREVIEW_CHARS = 1500

function formatAiNetworkRowHead(row: Record<string, unknown>, index: number, t: DelegationTranslator): string {
  const itemIndex = typeof row.item_index === 'number' ? row.item_index : null
  const id =
    formatAiNetworkScalar(row.ticket_id)
    || formatAiNetworkScalar(row.launched_ticket_id)
    || formatAiNetworkScalar(row.queue_item_id)
    || formatAiNetworkScalar(row.ai_instance_id)
  const item = formatAiNetworkScalar(row.item_id)
  const position = typeof row.position === 'number' ? `#${row.position}` : null
  const status =
    formatAiNetworkScalar(row.status)
    || formatAiNetworkScalar(row.execution_status)
    || formatAiNetworkScalar(row.worker_status)
    || formatAiNetworkScalar(row.launch_status)
  const name = formatAiNetworkScalar(row.worker_name) || formatAiNetworkScalar(row.name)
  const head = [item, id, position, status, name].filter(Boolean).join(' · ')
  if (head) return head
  return t(delegationKey('semantic.itemFallback'), { index: itemIndex !== null ? itemIndex + 1 : index + 1 })
}

function formatAiNetworkRows(title: string, rows: unknown, t: DelegationTranslator): string | null {
  if (!Array.isArray(rows) || rows.length === 0) return null
  const lines = [`### ${title}`]
  rows.slice(0, AI_NETWORK_CARD_ROW_LIMIT).forEach((row, index) => {
    if (!isRecord(row)) {
      const text = formatAiNetworkScalar(row)
      if (text) lines.push(`${index + 1}. ${text}`)
      return
    }
    const summary = formatAiNetworkScalar(row.task_summary) || formatAiNetworkScalar(row.summary)
    lines.push(`${index + 1}. ${formatAiNetworkRowHead(row, index, t)}`)
    if (summary) lines.push(`   - ${summary}`)
    const cancelReason = formatAiNetworkScalar(row.cancel_reason)
    if (cancelReason) lines.push(`   - ${t(delegationKey('semantic.cancelReason'))}: ${cancelReason}`)
  })
  if (rows.length > AI_NETWORK_CARD_ROW_LIMIT) {
    lines.push(`- ${t(delegationKey('semantic.moreOmitted'), { count: rows.length - AI_NETWORK_CARD_ROW_LIMIT })}`)
  }
  return lines.length > 1 ? lines.join('\n') : null
}

function toCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function aiNetworkPayload(parsed: ParsedResult): Record<string, unknown> {
  return Object.keys(parsed.payload).length > 0 ? parsed.payload : parsed.root
}

function isAlreadyCollectedBatch(payload: Record<string, unknown>): boolean {
  return payload.status === 'already_collected' || payload.duplicate_collection === true
}

/** One sentence for batch and continue_ticket results (the backend sends no summary). */
function resolveAiNetworkActionSummary(
  variant: DelegationVariant,
  parsed: ParsedResult,
  t: DelegationTranslator
): string | null {
  const payload = aiNetworkPayload(parsed)
  if (variant === 'ai_network_batch_launch') {
    const total = toCount(payload.item_count)
    const launched = toCount(payload.launched_count)
    if (total === null || launched === null) return null
    const failed = toCount(payload.launch_failed_count) || 0
    const sentence = t(delegationKey('batch.launchSummary'), { launched, total })
    return failed > 0 ? `${sentence} · ${t(delegationKey('batch.launchFailed'), { failed })}` : sentence
  }
  if (variant === 'ai_network_batch_collect') {
    if (isAlreadyCollectedBatch(payload)) return t(delegationKey('batch.alreadyCollected'))
    if (payload.collected === true && Array.isArray(payload.results)) {
      const unavailable = toCount(payload.unavailable_item_count) || 0
      const sentence = t(delegationKey('batch.collected'), { count: payload.results.length })
      return unavailable > 0 ? `${sentence} · ${t(delegationKey('batch.unavailable'), { count: unavailable })}` : sentence
    }
    if (payload.status === 'processing') {
      const outstanding = toCount(payload.outstanding_item_count)
      const total = toCount(payload.item_count)
      if (outstanding === null || total === null) return null
      const sentence = t(delegationKey('batch.processing'), { outstanding, total })
      return payload.timed_out === true ? `${sentence} · ${t(delegationKey('batch.timedOut'))}` : sentence
    }
    return null
  }
  if (variant === 'ai_network_delegate' && payload.mode === 'continue_ticket') {
    if (payload.route === 'steer') return t(delegationKey('continue.steer'))
    if (payload.route === 'queue') {
      const queue = isRecord(payload.queue) ? payload.queue : {}
      const position = toCount(queue.position)
      return position === null
        ? t(delegationKey('continue.queueNoPosition'))
        : t(delegationKey('continue.queue'), { position })
    }
  }
  return null
}

function buildAiNetworkBatchResultRows(results: unknown, t: DelegationTranslator): string | null {
  if (!Array.isArray(results) || results.length === 0) return null
  const lines = [`### ${t(delegationKey('semantic.batchResults'))}`]
  results.slice(0, AI_NETWORK_CARD_ROW_LIMIT).forEach((row, index) => {
    if (!isRecord(row)) return
    lines.push(`${index + 1}. ${formatAiNetworkRowHead(row, index, t)}`)
    const launchError = isRecord(row.launch_error) ? formatAiNetworkScalar(row.launch_error.message) || formatAiNetworkScalar(row.launch_error.code) : null
    if (launchError) lines.push(`   - ${launchError}`)
    // worker_fact result: final_output is the answer; summary/other keys are the fallback.
    const result = row.result
    const preview =
      (isRecord(result) && result.final_output !== undefined ? buildToolResultMarkdown(result.final_output) : null)
      || buildToolResultMarkdown(result)
    if (preview) {
      const clipped = preview.length > AI_NETWORK_BATCH_RESULT_PREVIEW_CHARS
      const body = clipped ? `${preview.slice(0, AI_NETWORK_BATCH_RESULT_PREVIEW_CHARS)}...` : preview
      lines.push(body.split('\n').map((line) => `   > ${line}`).join('\n'))
      if (clipped) {
        lines.push(`   - ${t(delegationKey('batch.previewTruncated'), { limit: AI_NETWORK_BATCH_RESULT_PREVIEW_CHARS })}`)
      }
    }
  })
  if (results.length > AI_NETWORK_CARD_ROW_LIMIT) {
    lines.push(`- ${t(delegationKey('semantic.moreOmitted'), { count: results.length - AI_NETWORK_CARD_ROW_LIMIT })}`)
  }
  return lines.join('\n')
}

function buildAiNetworkSemanticMarkdown(
  variant: DelegationVariant,
  parsed: ParsedResult,
  t: DelegationTranslator
): string | null {
  const payload = aiNetworkPayload(parsed)
  if (!isRecord(payload)) return null

  const sections: string[] = []
  const socialContract = isRecord(payload.social_contract) ? payload.social_contract : null
  const summary =
    formatAiNetworkScalar(payload.summary)
    || formatAiNetworkScalar(payload.message)
    || (socialContract ? formatAiNetworkScalar(socialContract.summary) : null)
    || resolveAiNetworkActionSummary(variant, parsed, t)
  if (summary) sections.push(summary)

  if (variant === 'ai_network_batch_launch') {
    const rows = formatAiNetworkRows(t(delegationKey('semantic.batchItems')), payload.items, t)
    if (rows) sections.push(rows)
    return sections.length > 0 ? sections.join('\n\n') : null
  }
  if (variant === 'ai_network_batch_collect') {
    const resultRows = buildAiNetworkBatchResultRows(payload.results, t)
    if (resultRows) sections.push(resultRows)
    else {
      const itemRows = formatAiNetworkRows(t(delegationKey('semantic.batchItems')), payload.items, t)
      if (itemRows) sections.push(itemRows)
    }
    return sections.length > 0 ? sections.join('\n\n') : null
  }

  const finalOutputMarkdown = buildToolResultMarkdown(payload.final_output)
  if (finalOutputMarkdown) sections.push(`### ${t(delegationKey('semantic.workerResult'))}\n${finalOutputMarkdown}`)

  const obligationSummary = formatAiNetworkSummaryRecord(payload.obligation_summary)
  if (obligationSummary) sections.push(`### ${t(delegationKey('semantic.obligationSummary'))}\n${obligationSummary}`)

  const ledgerSummary = formatAiNetworkSummaryRecord(payload.ledger_summary)
  if (ledgerSummary) sections.push(`### ${t(delegationKey('semantic.ledgerSummary'))}\n${ledgerSummary}`)

  const queueDispatch = isRecord(payload.queue) ? formatAiNetworkSummaryRecord(payload.queue) : null
  if (queueDispatch) sections.push(`### ${t(delegationKey('semantic.queue'))}\n${queueDispatch}`)

  const ticketRows = formatAiNetworkRows(t(delegationKey('semantic.tickets')), payload.tickets, t)
  if (ticketRows) sections.push(ticketRows)

  const progressRows = formatAiNetworkRows(t(delegationKey('semantic.activeProgress')), payload.active_progress, t)
  if (progressRows) sections.push(progressRows)

  const itemTitle = variant === 'ai_network_queue'
    ? t(delegationKey('semantic.queueItems'))
    : t(delegationKey('semantic.items'))
  const itemRows = formatAiNetworkRows(itemTitle, payload.items, t)
  if (itemRows) sections.push(itemRows)

  const intelligenceRows = formatAiNetworkRows(t(delegationKey('semantic.aiCandidates')), payload.intelligences, t)
  if (intelligenceRows) sections.push(intelligenceRows)

  return sections.length > 0 ? sections.join('\n\n') : null
}

function hasAiNetworkSemanticPayload(parsed: ParsedResult): boolean {
  const payload = aiNetworkPayload(parsed)
  return isRecord(payload) && (
    Array.isArray(payload.tickets)
    || Array.isArray(payload.active_progress)
    || Array.isArray(payload.items)
    || Array.isArray(payload.results)
    || Array.isArray(payload.intelligences)
    || Array.isArray(payload.final_output)
    || typeof payload.batch_id === 'string'
    || isRecord(payload.obligation_summary)
    || isRecord(payload.ledger_summary)
    || isRecord(payload.queue)
    || isRecord(payload.social_contract)
  )
}

/** Items being written into a streaming delegate_batch call. */
function countLiveBatchItems(block: DelegationStyleBlock, args: Record<string, unknown>): number | null {
  const live = parsePartialArguments(block.partialArguments, args)
  const items = live?.items
  return Array.isArray(items) ? items.length : null
}

function DelegationBaseStyle({
  variant,
  block,
  expanded: propExpanded,
  setExpanded: propSetExpanded,
}: DelegationBaseStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const theme = VARIANT_THEME[variant]
  const localizedTheme = useMemo(() => ({
    ...theme,
    label: t(delegationVariantKey(variant, 'label')),
    skeletonSteps: [0, 1, 2].map((index) => t(delegationVariantKey(variant, `skeleton.${index}`))),
    runningMessage: t(delegationVariantKey(variant, 'runningMessage')),
    doneMessage: t(delegationVariantKey(variant, 'doneMessage')),
    unknownTarget: t(delegationVariantKey(variant, 'unknownTarget')),
  }), [theme, t, variant])

  const args = useMemo(() => parseArguments(block), [block])
  const parsed = useMemo(() => parseResult(block.result, block.error), [block.result, block.error])
  const admissionErrorText = useMemo(() => {
    if (!variant.startsWith('ai_network')) return null
    if (parsed.interrupted) return null
    const success = parsed.payload.success ?? parsed.root.success
    const errorRecord = isRecord(parsed.payload.error)
      ? parsed.payload.error
      : isRecord(parsed.root.error)
        ? parsed.root.error
        : null
    const errorCode =
      toText(parsed.payload.error_code)
      || toText(parsed.root.error_code)
      || toText(errorRecord?.code)
    const errorMessage =
      parsed.errorText
      || toText(errorRecord?.message)
      || toText(parsed.payload.message)
      || toText(parsed.root.message)
    if (success === false || errorCode) {
      return [errorCode, errorMessage].filter(Boolean).join(' · ') || t(delegationKey('messages.flowFailed'))
    }
    return null
  }, [variant, parsed, t])
  const status = useMemo(
    () => resolveStatus(block, Boolean(admissionErrorText || parsed.errorText), parsed.interrupted),
    [block, admissionErrorText, parsed.errorText, parsed.interrupted]
  )
  // Minimal live flavour: show the instruction (or lookup query) being written
  // instead of only an abstract skeleton. Argument echo, never a result.
  const liveDraft = useMemo(
    () => (
      status.running
        ? projectLiveArguments(block.partialArguments, DELEGATION_LIVE_ARGUMENT_SPEC, args)
        : null
    ),
    [args, block.partialArguments, status.running]
  )
  const detectedTarget = useMemo(
    () => resolveTarget(parsed.payload, parsed.root, args),
    [args, parsed.payload, parsed.root]
  )
  const storeMatchedTarget = useStore(
    useCallback((state) => {
      const typedState = state as {
        aiInstances?: unknown
        currentAI?: unknown
        chatSubscriptions?: unknown
      }
      const subscriptionMap = typedState.chatSubscriptions as Record<string, Record<string, unknown>> | undefined
      return findStoreMatchedTarget(
        detectedTarget,
        typedState.aiInstances as Array<Record<string, unknown>> | undefined,
        typedState.currentAI as Record<string, unknown> | null | undefined,
        subscriptionMap ? Object.values(subscriptionMap) : undefined
      )
    }, [
      detectedTarget.id,
      detectedTarget.name,
      detectedTarget.profileImageUrl,
      detectedTarget.role,
    ]),
    shallow
  ) as Partial<DelegationTarget>
  const target = useMemo(() => {
    return {
      ...detectedTarget,
      ...storeMatchedTarget,
      profileImageUrl: storeMatchedTarget.profileImageUrl || detectedTarget.profileImageUrl,
    }
  }, [detectedTarget, storeMatchedTarget])
  const resultValue = useMemo(() => resolveRenderableResultValue(parsed), [parsed])
  const aiNetworkSemanticMarkdown = useMemo(
    () => variant.startsWith('ai_network') ? buildAiNetworkSemanticMarkdown(variant, parsed, t) : null,
    [variant, parsed, t]
  )
  const aiNetworkActionSummary = useMemo(
    () => variant.startsWith('ai_network') ? resolveAiNetworkActionSummary(variant, parsed, t) : null,
    [variant, parsed, t]
  )
  // A collected batch keeps every worker's full result reachable in the card;
  // the semantic view shows bounded previews only.
  const batchFullResultsJson = useMemo(() => {
    if (variant !== 'ai_network_batch_collect') return null
    const payload = aiNetworkPayload(parsed)
    return Array.isArray(payload.results) ? buildJsonDisplay(payload.results) : null
  }, [variant, parsed])
  const liveBatchItemCount = useMemo(
    () => (variant === 'ai_network_batch_launch' && status.running ? countLiveBatchItems(block, args) : null),
    [variant, status.running, block, args]
  )
  const aiNetworkHasSemanticPayload = useMemo(
    () => variant.startsWith('ai_network') && hasAiNetworkSemanticPayload(parsed),
    [variant, parsed]
  )
  const liveProjectionPreview = useMemo(
    () => resolveLiveProjectionPreviewInfo(variant, block, parsed, resultValue),
    [variant, block, parsed, resultValue]
  )
  const mediaPreview = useMemo(
    () => liveProjectionPreview ? null : extractToolResultMediaPreview(resultValue),
    [resultValue, liveProjectionPreview]
  )
  const resultMarkdown = useMemo(
    () => {
      if (liveProjectionPreview) return null
      return aiNetworkSemanticMarkdown || buildToolResultMarkdown(resultValue)
    },
    [resultValue, liveProjectionPreview, aiNetworkSemanticMarkdown]
  )
  const resultJson = useMemo(
    () => (liveProjectionPreview || aiNetworkHasSemanticPayload) ? null : buildJsonDisplay(resultValue),
    [resultValue, liveProjectionPreview, aiNetworkHasSemanticPayload]
  )
  const summary = useMemo(() => {
    if (status.error && admissionErrorText) return admissionErrorText
    if (!status.running && !status.error && aiNetworkActionSummary) return aiNetworkActionSummary
    const resolved = resolveSummary(localizedTheme, parsed, status.running, status.error, status.interrupted, t)
    if (!status.running && !status.error && liveProjectionPreview) {
      if (resolved === localizedTheme.doneMessage || containsOmittedCharsPreviewMarker(resolved)) {
        return t(delegationKey('messages.liveProjectionPreview'), { owner: liveProjectionPreview.owner })
      }
    }
    if (
      !status.running
      && !status.error
      && mediaPreview
      && (resolved === localizedTheme.doneMessage || isMediaOnlyResultText(resolved))
    ) {
      return mediaReadySummary(mediaPreview, t)
    }
    return resolved
  }, [localizedTheme, parsed, status.running, status.error, status.interrupted, admissionErrorText, aiNetworkActionSummary, liveProjectionPreview, mediaPreview, t])
  const metaLines = useMemo(() => collectMetaLines(args, parsed, target, t), [args, parsed, target, t])
  const detailsMarkdown = useMemo(() => resolveDetailsMarkdown(parsed, liveProjectionPreview), [parsed, liveProjectionPreview])
  const showDetailsMarkdown = Boolean(detailsMarkdown && !isMediaOnlyResultText(detailsMarkdown))
  const liveProjectionDebugJson = useMemo(
    () => liveProjectionPreview ? buildJsonDisplay(buildLiveProjectionDebugPayload(args, parsed, liveProjectionPreview)) : null,
    [args, parsed, liveProjectionPreview]
  )
  const payloadJson = useMemo(() => {
    if (liveProjectionPreview) return null
    if (aiNetworkHasSemanticPayload) return null
    const source = Object.keys(parsed.payload).length > 0 ? parsed.payload : parsed.root
    return buildJsonDisplay(source)
  }, [parsed.payload, parsed.root, liveProjectionPreview, aiNetworkHasSemanticPayload])
  const showPayloadJson = Boolean(payloadJson && payloadJson.text !== resultJson?.text)
  const showResultMarkdown = Boolean(resultMarkdown && resultMarkdown !== detailsMarkdown && (!mediaPreview || hasNonMediaMarkdownText(resultMarkdown)))
  const canExpand = !status.running && (
    metaLines.length > 0
    || Boolean(liveProjectionPreview || liveProjectionDebugJson || showDetailsMarkdown || mediaPreview || showResultMarkdown || resultJson || showPayloadJson || batchFullResultsJson)
  )
  const targetName = target.name || localizedTheme.unknownTarget
  // Lookup calls have no delegation target; showing an "unknown target"
  // identity for them was noise, so the tool mark leads instead.
  const hasTarget = Boolean(target.name || target.profileImageUrl || target.id)
  const family = 'token' as const
  const { mode, chrome } = useToolCallSegmentChrome(family)
  const visualStatus = status.error ? 'error' : status.interrupted ? 'interrupted' : status.running ? 'running' : 'done'
  const statusTone = resolveToolCallStatusTone(visualStatus)
  const statusLabel = status.error
    ? t(delegationKey('status.error'))
    : status.interrupted
      ? t('workHub.status.interrupted' as TranslationKey)
      : status.running
        ? (status.skeleton ? t(delegationKey('status.preparing')) : t(delegationKey('status.running')))
        : t(delegationKey('status.done'))
  const summarySignals = metaLines.slice(0, 2).map((line) => `${line.key} ${line.value}`)

  return (
    <div
      className={buildToolCallFamilyRootClassName(chrome, family, visualStatus)}
      data-segment-family={family}
      data-segment-mode={mode}
    >
      {/*
        One identity line. This family is declared "quiet administrative,
        slimmer than ordinary tool blocks" (segmentModes.ts), so the target AI
        owns the icon slot and the name line instead of getting a second boxed
        panel below the header. Status is a toned word, not a chip — the rail
        canvas already carries the status colour.
      */}
      <div className="flex items-start gap-2 min-w-0">
        <ToolCallFamilyCanvas family={family} status={visualStatus} className="mt-0.5" />

        <div className={chrome.iconWrapClassName}>
          <div className={clsx(chrome.iconShellClassName, 'rounded-full', statusTone.iconShellClassName)}>
            {hasTarget && target.profileImageUrl ? (
              <img
                src={target.profileImageUrl}
                alt={targetName}
                className="h-full w-full object-cover"
                loading="lazy"
                decoding="async"
              />
            ) : hasTarget ? (
              <Bot size={11} className="text-[var(--on-surface-control-muted)]" />
            ) : (
              <ThemedToolIcon
                iconUrl={theme.iconUrl}
                className={chrome.iconGraphicClassName}
                style={getThemedToolIconStyle(theme.iconUrl)}
              />
            )}
          </div>
        </div>

        <div className="flex-1 min-w-0">
          <div className="flex items-baseline gap-1.5 min-w-0 flex-wrap">
            <span className={chrome.labelClassName}>{hasTarget ? targetName : localizedTheme.label}</span>
            {hasTarget ? (
              <>
                <span className={chrome.secondaryLabelClassName}>{localizedTheme.label}</span>
                {target.role && (
                  <span className={chrome.secondaryLabelClassName}>{target.role}</span>
                )}
              </>
            ) : (
              // Per-variant scope phrase ("Network lookup scope",
              // "Delegation ticket pending") — meaning, not a placeholder.
              <span className={chrome.secondaryLabelClassName}>{localizedTheme.unknownTarget}</span>
            )}
            <span className={clsx('ml-auto shrink-0 text-[10px] leading-4', statusTone.statusGlyphClassName)}>
              {statusLabel}
            </span>
          </div>

          <div className={chrome.summaryClassName}>{summary}</div>
          <ToolCallFamilySignals family={family} items={summarySignals} />
        </div>
      </div>

      {status.running && (
        <>
          <div className="mt-1 space-y-0.5 pl-6">
            {localizedTheme.skeletonSteps.map((line, idx) => (
              <div key={line} className="flex min-w-0 items-center gap-1.5">
                <span
                  className={clsx(
                    'h-1 w-1 shrink-0 rounded-full bg-current',
                    idx === 0 ? statusTone.statusGlyphClassName : 'text-[var(--on-surface-control-muted)]/40',
                    status.skeleton && idx === 0 && 'animate-pulse'
                  )}
                  style={status.skeleton ? { animationDelay: `${idx * 120}ms` } : undefined}
                />
                <div className="truncate text-[10px] leading-4 text-[var(--on-surface-control-muted)]/75">{line}</div>
              </div>
            ))}
          </div>
          {liveBatchItemCount !== null ? (
            <div className="mt-1 pl-6 text-[10px] leading-4 text-[var(--on-surface-control-muted)]/75" data-testid="delegation-live-batch-items">
              {t(delegationKey('batch.liveItems'), { count: liveBatchItemCount })}
            </div>
          ) : null}
          {liveDraft?.body?.text ? (
            <LiveDraftStrip
              text={liveDraft.body.text}
              label={liveDraft.body.key === 'query' ? 'query' : 'instruction'}
              meter={formatCompactCount(liveDraft.body.text.length)}
              maxHeightClassName="max-h-24"
              testId="delegation-live-draft"
            />
          ) : null}
        </>
      )}

      {!status.running && canExpand && (
        <>
          <button
            onClick={() => setExpanded(!expanded)}
            className={clsx(buildToolCallExpandButtonClassName(chrome, expanded), 'mt-1.5 inline-flex items-center gap-1 text-xs')}
          >
            {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {expanded ? t(delegationKey('actions.hideDetails')) : t(delegationKey('actions.showDetails'))}
          </button>

          {expanded && (
            <div className={chrome.detailStackClassName}>
              {liveProjectionPreview && (
                <div className={buildToolCallFamilyPanelClassName(chrome, family)}>
                  <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">
                    {t(delegationKey('sections.liveProjection'))}
                  </div>
                  <div className="text-[11px]">
                    {t(delegationKey('messages.liveProjectionPreview'), { owner: liveProjectionPreview.owner })}
                  </div>
                  {liveProjectionPreview.inferredFromOmittedMarker && (
                    <div className="mt-1 text-[10px] text-ide-muted">
                      {t(delegationKey('messages.liveProjectionInferred'))}
                    </div>
                  )}
                </div>
              )}

              {liveProjectionDebugJson && (
                <details className={chrome.previewShellClassName} open>
                  <summary className="cursor-pointer text-[11px] text-ide-muted">
                    {t(delegationKey('sections.debugPayload'))}
                  </summary>
                  <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">
                    {liveProjectionDebugJson.text}
                  </pre>
                </details>
              )}

              {metaLines.length > 0 && (
                <div className={buildToolCallFamilyPanelClassName(chrome, family)}>
                  {metaLines.map((line) => (
                    <div key={`${line.key}:${line.value}`} className="flex items-start gap-2">
                      <span className="w-24 shrink-0 text-ide-muted">{line.key}</span>
                      <span className="break-all text-ide-text">{line.value}</span>
                    </div>
                  ))}
                </div>
              )}

              {showDetailsMarkdown && detailsMarkdown && (
                <div className={buildToolCallFamilyPanelClassName(chrome, family)}>
                  <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">{t(delegationKey('sections.details'))}</div>
                  <MarkdownRenderer content={detailsMarkdown} className="text-[11px]" />
                </div>
              )}

              {mediaPreview && (
                <div className={buildToolCallFamilyPanelClassName(chrome, family)}>
                  <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">{t(delegationKey('sections.resultMedia'))}</div>
                  {renderDelegationMediaPreview(mediaPreview)}
                  {renderDelegationMediaSource(mediaPreview)}
                </div>
              )}

              {showResultMarkdown && resultMarkdown && (
                <div className={buildToolCallFamilyPanelClassName(chrome, family)}>
                  <div className="mb-1 text-[10px] uppercase tracking-wide text-ide-muted">
                    {t(delegationKey('sections.result'))}
                  </div>
                  <MarkdownRenderer content={resultMarkdown} className="text-[11px]" />
                </div>
              )}

              {batchFullResultsJson && (
                <details className={chrome.previewShellClassName}>
                  <summary className="cursor-pointer text-[11px] text-ide-muted">
                    {t(delegationKey('batch.fullResults'))}
                  </summary>
                  <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">
                    {batchFullResultsJson.text}
                  </pre>
                </details>
              )}

              {resultJson && (
                <details className={chrome.previewShellClassName}>
                  <summary className="cursor-pointer text-[11px] text-ide-muted">
                    {t(delegationKey('sections.resultJson'))}
                  </summary>
                  <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">
                    {resultJson.text}
                  </pre>
                </details>
              )}

              {showPayloadJson && payloadJson && (
                <details className={chrome.previewShellClassName}>
                  <summary className="cursor-pointer text-[11px] text-ide-muted">
                    {t(delegationKey('sections.debugPayload'))}
                  </summary>
                  <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]">
                    {payloadJson.text}
                  </pre>
                </details>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}

export default memo(DelegationBaseStyle, (prevProps, nextProps) => (
  prevProps.variant === nextProps.variant &&
  prevProps.block === nextProps.block &&
  prevProps.expanded === nextProps.expanded &&
  prevProps.setExpanded === nextProps.setExpanded
))
