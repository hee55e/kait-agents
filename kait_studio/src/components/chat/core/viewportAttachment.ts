import type { AttachmentInput } from './helpers/userInputSegments'
import { resolveCanvasViewportScopeKey } from '../../viewport/canvasBinding'
import { coerceViewportContextEnvelope } from '../../viewport/viewportContext'

export type ViewportAttachment = AttachmentInput & {
  enabled?: boolean
  source_kind?: string
  is_live_context_candidate?: boolean
  label?: string
  viewport_id?: string
  viewport_type?: string
  viewport_instance_id?: string
  viewport_context?: unknown
  local_id?: string
}

export interface ViewportInstanceLike {
  id: string
  type: string
  title?: string
  state?: Record<string, unknown>
}

export type LiveViewportSourceInstance = ViewportInstanceLike

export type LiveViewportCandidateState = {
  viewport_id?: unknown
  session_id?: unknown
  slot_type?: unknown
  file_name?: unknown
  page_title?: unknown
  cwd?: unknown
  line_count?: unknown
  cursor_line?: unknown
  cursor_column?: unknown
  selection_start_line?: unknown
  selection_start_column?: unknown
  selection_end_line?: unknown
  selection_end_column?: unknown
  has_selection?: unknown
  selected_text_preview?: unknown
}

export type LiveViewportCandidateSlice = {
  id: string
  type: string
  title?: string
  scopeKey: string
  contextKey: string
  candidateState: LiveViewportCandidateState | null
}

export interface LiveViewportAttachmentScopeLike {
  scopeKey?: string | null
}

const EMPTY_LIVE_VIEWPORT_CANDIDATE_SLICES: LiveViewportCandidateSlice[] = []

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export function isViewportAttachmentEnabled(
  attachment: ViewportAttachment | null | undefined,
): boolean {
  if (!attachment) return false
  return attachment.enabled !== false
}

export function isViewportContextAttachment(
  attachment: ViewportAttachment | null | undefined,
): attachment is ViewportAttachment {
  return attachment?.source_kind === 'viewport_context' || attachment?.is_live_context_candidate === true
}

export function buildViewportContextAttachment(instance: ViewportInstanceLike | null): ViewportAttachment | null {
  if (!instance) return null
  const candidate = coerceViewportContextEnvelope(instance.state?.chat_context_candidate)
  if (!candidate) return null

  const viewportType = normalizeText(candidate.viewport?.slot_type) || normalizeText(instance.type) || 'viewport'
  const viewportId = normalizeText(candidate.viewport?.viewport_id) || normalizeText(instance.id)
  const filename = `${viewportType}_context.txt`
  const label = normalizeText((candidate.state || {}).file_name)
    || normalizeText((candidate.state || {}).page_title)
    || normalizeText((candidate.state || {}).cwd)
    || normalizeText(instance.title)
    || `${viewportType} context`

  return {
    local_id: `viewport-live:${instance.id}`,
    filename,
    mime: 'application/x.kait.viewport-context',
    type: 'viewport_context',
    source_kind: 'viewport_context',
    is_live_context_candidate: true,
    enabled: false,
    viewport_id: viewportId,
    viewport_type: viewportType,
    viewport_instance_id: instance.id,
    label,
  }
}

export function areEquivalentLiveViewportAttachments(
  previous: ViewportAttachment | null | undefined,
  next: ViewportAttachment | null | undefined,
): boolean {
  if (Object.is(previous, next)) return true
  if (!previous || !next) return false
  return (
    previous.local_id === next.local_id
    && previous.filename === next.filename
    && previous.mime === next.mime
    && previous.type === next.type
    && previous.source_kind === next.source_kind
    && previous.is_live_context_candidate === next.is_live_context_candidate
    && previous.enabled === next.enabled
    && previous.viewport_id === next.viewport_id
    && previous.viewport_type === next.viewport_type
    && previous.viewport_instance_id === next.viewport_instance_id
    && previous.label === next.label
  )
}

export function mergeLiveViewportAttachment(
  derivedAttachment: ViewportAttachment | null,
  attachments: ViewportAttachment[],
): ViewportAttachment | null {
  if (!derivedAttachment) return null
  const existingLive = attachments.find((attachment) => isViewportContextAttachment(attachment))
  if (!existingLive) return derivedAttachment
  const existingEnabled = existingLive.enabled
  return {
    ...existingLive,
    ...derivedAttachment,
    enabled:
      typeof existingEnabled === 'boolean'
        ? existingEnabled
        : isViewportAttachmentEnabled(derivedAttachment),
  }
}

function areAttachmentArraysEquivalentForLiveViewportState(
  previous: ViewportAttachment[],
  next: ViewportAttachment[],
): boolean {
  if (Object.is(previous, next)) return true
  if (previous.length !== next.length) return false
  for (let index = 0; index < next.length; index += 1) {
    const previousAttachment = previous[index]
    const nextAttachment = next[index]
    const bothLive = isViewportContextAttachment(previousAttachment)
      && isViewportContextAttachment(nextAttachment)
    if (bothLive && areEquivalentLiveViewportAttachments(previousAttachment, nextAttachment)) {
      continue
    }
    if (Object.is(previousAttachment, nextAttachment)) {
      continue
    }
    return false
  }
  return true
}

export function upsertViewportContextAttachment(
  attachments: ViewportAttachment[],
  nextAttachment: ViewportAttachment | null,
): ViewportAttachment[] {
  const previousLiveIndex = attachments.findIndex((attachment) => isViewportContextAttachment(attachment))
  const previousLive = previousLiveIndex >= 0 ? attachments[previousLiveIndex] : undefined
  if (!nextAttachment) {
    if (previousLiveIndex < 0) return attachments
    return attachments.filter((_, index) => index !== previousLiveIndex)
  }

  const merged: ViewportAttachment = {
    ...previousLive,
    ...nextAttachment,
    enabled: typeof previousLive?.enabled === 'boolean' ? previousLive.enabled : Boolean(nextAttachment.enabled),
  }

  if (
    previousLive
    && previousLiveIndex === 0
    && areEquivalentLiveViewportAttachments(previousLive, merged)
  ) {
    return attachments
  }

  const withoutLive = previousLiveIndex < 0
    ? attachments
    : attachments.filter((_, index) => index !== previousLiveIndex)
  return [merged, ...withoutLive]
}

export function mergeAttachmentsPreservingLiveViewportState(
  previous: ViewportAttachment[],
  nextAttachments: ViewportAttachment[] | null | undefined,
  liveViewportAttachment: ViewportAttachment | null | undefined,
): ViewportAttachment[] {
  const normalized = Array.isArray(nextAttachments)
    ? nextAttachments.filter((attachment): attachment is ViewportAttachment => Boolean(attachment))
    : []
  const next = liveViewportAttachment
    ? upsertViewportContextAttachment(
      normalized.filter((attachment) => !isViewportContextAttachment(attachment)),
      liveViewportAttachment,
    )
    : normalized
  return areAttachmentArraysEquivalentForLiveViewportState(previous, next) ? previous : next
}

function normalizeLiveViewportCandidateState(value: unknown): LiveViewportCandidateState | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const state = (value as { state?: unknown }).state
  if (!state || typeof state !== 'object' || Array.isArray(state)) return null
  const source = state as Record<string, unknown>
  return {
    viewport_id: source.viewport_id,
    session_id: source.session_id,
    slot_type: source.slot_type,
    file_name: source.file_name,
    page_title: source.page_title,
    cwd: source.cwd,
    line_count: source.line_count,
    cursor_line: source.cursor_line,
    cursor_column: source.cursor_column,
    selection_start_line: source.selection_start_line,
    selection_start_column: source.selection_start_column,
    selection_end_line: source.selection_end_line,
    selection_end_column: source.selection_end_column,
    has_selection: source.has_selection,
    selected_text_preview: source.selected_text_preview,
  }
}

function buildLiveViewportCandidateContextKey(candidateState: LiveViewportCandidateState | null): string {
  if (!candidateState) return ''
  return [
    candidateState.viewport_id,
    candidateState.session_id,
    candidateState.slot_type,
    candidateState.file_name,
    candidateState.page_title,
    candidateState.cwd,
    candidateState.line_count,
    candidateState.cursor_line,
    candidateState.cursor_column,
    candidateState.selection_start_line,
    candidateState.selection_start_column,
    candidateState.selection_end_line,
    candidateState.selection_end_column,
    candidateState.has_selection,
    candidateState.selected_text_preview,
  ].map((value) => String(value ?? '')).join('\u001f')
}

export function selectLiveViewportCandidateSlices(params: {
  viewportInstances?: Array<LiveViewportSourceInstance | null | undefined>
  previousSlices?: LiveViewportCandidateSlice[] | null
}): LiveViewportCandidateSlice[] {
  const instances = Array.isArray(params.viewportInstances)
    ? params.viewportInstances
    : []
  const slices = instances.flatMap((instance): LiveViewportCandidateSlice[] => {
    const id = normalizeText(instance?.id)
    if (!id || !instance) return []
    const candidateState = normalizeLiveViewportCandidateState(instance.state?.chat_context_candidate)
    if (!candidateState) return []
    return [{
      id,
      type: normalizeText(instance.type),
      title: normalizeText(instance.title) || undefined,
      scopeKey: resolveCanvasViewportScopeKey(instance.state || {}) || '',
      contextKey: buildLiveViewportCandidateContextKey(candidateState),
      candidateState,
    }]
  })
  const nextSlices = slices.length > 0 ? slices : EMPTY_LIVE_VIEWPORT_CANDIDATE_SLICES
  return params.previousSlices && areLiveViewportCandidateSlicesEqual(params.previousSlices, nextSlices)
    ? params.previousSlices
    : nextSlices
}

export function areLiveViewportCandidateSlicesEqual(
  previous: LiveViewportCandidateSlice[],
  next: LiveViewportCandidateSlice[],
): boolean {
  if (Object.is(previous, next)) return true
  if (previous.length !== next.length) return false
  for (let index = 0; index < previous.length; index += 1) {
    const previousSlice = previous[index]
    const nextSlice = next[index]
    if (
      previousSlice.id !== nextSlice.id
      || previousSlice.type !== nextSlice.type
      || previousSlice.title !== nextSlice.title
      || previousSlice.scopeKey !== nextSlice.scopeKey
      || previousSlice.contextKey !== nextSlice.contextKey
    ) {
      return false
    }
  }
  return true
}

function buildLiveViewportAttachmentFromSlice(slice: LiveViewportCandidateSlice): ViewportAttachment {
  const viewportType = normalizeText(slice.candidateState?.slot_type) || slice.type || 'viewport'
  const viewportId = normalizeText(slice.candidateState?.viewport_id) || slice.id
  const label = normalizeText(slice.candidateState?.file_name)
    || normalizeText(slice.candidateState?.page_title)
    || normalizeText(slice.candidateState?.cwd)
    || normalizeText(slice.title)
    || `${viewportType} context`

  return {
    local_id: `viewport-live:${slice.id}`,
    filename: `${viewportType}_context.txt`,
    mime: 'application/x.kait.viewport-context',
    type: 'viewport_context',
    source_kind: 'viewport_context',
    is_live_context_candidate: true,
    enabled: false,
    viewport_id: viewportId,
    viewport_type: viewportType,
    viewport_instance_id: slice.id,
    label,
  }
}

export function resolveLiveViewportAttachmentCandidateFromSlices(params: {
  activeViewportId?: string | null
  candidateSlices: LiveViewportCandidateSlice[]
  scope?: LiveViewportAttachmentScopeLike | null
}): ViewportAttachment | null {
  const activeViewportId = normalizeText(params.activeViewportId)
  const activeSlice = activeViewportId
    ? (params.candidateSlices.find((slice) => slice.id === activeViewportId) || null)
    : null

  if (!params.scope) {
    return activeSlice ? buildLiveViewportAttachmentFromSlice(activeSlice) : null
  }

  const scopeKey = normalizeText(params.scope.scopeKey)
  const scopedSlices = params.candidateSlices.filter((slice) => slice.scopeKey === scopeKey)
  if (scopedSlices.length === 0) return null
  if (activeSlice && activeSlice.scopeKey === scopeKey) {
    return buildLiveViewportAttachmentFromSlice(activeSlice)
  }
  return buildLiveViewportAttachmentFromSlice(scopedSlices[0])
}
