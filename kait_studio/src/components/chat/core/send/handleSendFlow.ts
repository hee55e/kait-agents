import type { Dispatch, SetStateAction } from 'react'
import type { UseVoiceChatReturn } from '../../../../hooks/useVoiceChat'
import { buildUserInputSegments, reorderImageLikePartsBeforeText } from '../helpers/userInputSegments'
import {
  isReferenceUploadBlocking,
  materializeAttachmentsForTransport,
} from '../helpers/localAttachments'
import { isViewportContextAttachment } from '../viewportAttachment'
import { buildViewportContextSummaryPart } from './viewportContextSummary'
import {
  coerceViewportContextEnvelope,
  extractViewportContextTransportAttachments,
} from '../../../viewport/viewportContext'
import {
  buildStudioRequestAnalytics,
  mergeRequestAnalyticsMetadata,
} from '../../../../api/requestAnalytics'
import { schedulePostPaintIdle } from '../../../../utils/postPaintIdle'
import { generateClientSessionId } from '../helpers/sessionRuntime'
import { toComparableUserInputSignature } from '../streaming/inputInjectionPayload'
import type {
  Attachment,
  ChatMessage,
  ContentPart,
  PendingMessagePayload,
  StreamingPhase,
} from '../types'
import {
  DEFAULT_SESSION_KEY,
  isHydratableSessionHistoryKey,
} from '../session/sessionKeyIdentity'

export interface StoreSnapshot {
  sessionId?: string | null
  activeSessionKey?: string | null
  chatSubscriptions?: Record<string, {
    sessionId?: string | null
    aiInstanceId?: string | null
  }>
  viewportInstances?: Array<{
    id?: string | null
    state?: Record<string, unknown> | null
  }>
}

export interface SendSessionTarget {
  sessionKey: string
  sessionId: string | null
}

export interface ResolveSendSessionTargetParams {
  aiId: string
  storeSnapshot: StoreSnapshot
  sessionKey: string
  sessionId: string | null
  fallbackSessionKey: string
  fallbackSessionId: string | null
  aiMismatch: boolean
}

interface SlashCommandRuntime {
  addNode: (params: { nodeType: string; label?: string; position?: { x: number; y: number } }) => void
  exportGraph: () => Record<string, unknown>
  clearChatForSlashCommand: () => void
  setDebugMode: Dispatch<SetStateAction<boolean>>
  debugMode: boolean
}

interface SendChatMessage {
  role: 'user' | 'assistant' | 'system'
  content: unknown
  timestamp: string
  metadata?: ChatMessage['metadata']
  blocks?: ChatMessage['blocks']
  pendingInputState?: ChatMessage['pendingInputState']
}

export type InputInjectionRequestResult = { acceptedExecutionId: string } | 'deferred' | 'stale' | 'not_applied_terminal' | 'already_consumed' | 'unsettled'

export interface ExecuteHandleSendArgs {
  textOverride?: string
  input: string
  attachments: Attachment[]
  enableVoice: boolean
  voiceChat: Pick<UseVoiceChatReturn, 'isVoiceMode' | 'sendText'>
  ensureVoiceSessionSeedAsync: () => Promise<string | null>
  setInput: (next: string) => void
  setAttachments: (next: Attachment[]) => void
  addChatMessage: (message: SendChatMessage, sessionKey?: string) => void
  /**
   * Returns a rejected owner input to the composer. Implementations must not
   * clobber text the owner typed after sending.
   */
  restoreRejectedInput?: (text: string) => void
  /**
   * Legacy command-palette wiring. General AI sends must never interpret a
   * leading slash as a command; slash-prefixed text is user content unless a
   * future explicit command surface calls the command executor directly.
   */
  enableSlashCommands: boolean
  slashCommandRuntime: SlashCommandRuntime
  currentAI: { ai_instance_id?: string | null } | null | undefined
  getStoreSnapshot: () => StoreSnapshot
  sessionId: string | null
  fallbackSessionKey: string
  chatLoading: boolean
  isSessionBusyForInputInjection?: (sessionKey: string) => boolean
  addPendingMessage: (payload: PendingMessagePayload, sessionKey?: string) => void
  requestInputInjection?: (
    payload: PendingMessagePayload,
    sessionKey?: string
  ) => Promise<InputInjectionRequestResult>
  setLatestUserPendingInputState?: (
    state: ChatMessage['pendingInputState'] | null,
    sessionKey?: string,
    comparableContentHint?: string,
    injectionId?: string
  ) => void | Promise<void>
  acknowledgeAcceptedInputInjection?: (
    payload: PendingMessagePayload,
    sessionKey: string,
    acceptedExecutionId: string
  ) => void | Promise<void>
  normalizeStaleRuntimeForFreshSend?: (sessionKey?: string) => void | Promise<void>
  resolveSendSessionTarget?: (
    params: ResolveSendSessionTargetParams
  ) => SendSessionTarget | null | undefined
  startStreaming: (payload: PendingMessagePayload) => void | Promise<void>
  setChatLoading?: (loading: boolean, sessionKey?: string | null) => void
  setStreamingPhaseForSession?: (sessionKey: string, phase: StreamingPhase) => void
}

interface PreparedSendPayload {
  messagePayload: string | ContentPart[]
  nonMediaAttachments: Attachment[]
  userMetadata?: ChatMessage['metadata']
}

const isAttachmentEnabled = (attachment: Attachment): boolean => attachment.enabled !== false
const LIVE_VIEWPORT_PREFIX = 'viewport-live:'

function isExistingSessionKeyCandidate(sessionKey: string | null): boolean {
  const normalized = typeof sessionKey === 'string' ? sessionKey.trim() : ''
  if (normalized === DEFAULT_SESSION_KEY) return false
  return isHydratableSessionHistoryKey(normalized)
}

function resolveSessionIdForSend(sessionKey: string, candidateSessionId: unknown): string | null {
  const normalizedCandidate = normalizeSessionIdCandidate(candidateSessionId)
  if (isExistingSessionKeyCandidate(normalizedCandidate)) return normalizedCandidate
  const normalizedSessionKey = normalizeSessionIdCandidate(sessionKey)
  return isExistingSessionKeyCandidate(normalizedSessionKey) ? normalizedSessionKey : null
}

function resolveCurrentSessionId(snapshot: StoreSnapshot, fallbackSessionId: string | null): string | null {
  const hasSessionId = Object.prototype.hasOwnProperty.call(snapshot, 'sessionId')
  if (hasSessionId && snapshot.sessionId !== undefined) {
    return snapshot.sessionId ?? null
  }
  return fallbackSessionId ?? null
}

function normalizeSessionIdCandidate(candidate: unknown): string | null {
  if (typeof candidate !== 'string') return null
  const normalized = candidate.trim()
  return normalized.length > 0 ? normalized : null
}

function normalizeAiInstanceIdCandidate(candidate: unknown): string | null {
  if (typeof candidate !== 'string') return null
  const normalized = candidate.trim()
  return normalized.length > 0 ? normalized : null
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function resolveActiveSubscriptionSessionCandidate(
  snapshot: StoreSnapshot,
  sessionKey: string,
  aiId: string | null | undefined
): { sessionId: string | null; aiMismatch: boolean } {
  if (!sessionKey) return { sessionId: null, aiMismatch: false }
  const subscription = snapshot.chatSubscriptions?.[sessionKey]
  if (!subscription) return { sessionId: null, aiMismatch: false }

  const subscriptionAiId = normalizeAiInstanceIdCandidate(subscription.aiInstanceId)
  const currentAiId = normalizeAiInstanceIdCandidate(aiId)
  if (subscriptionAiId && currentAiId && subscriptionAiId !== currentAiId) {
    return { sessionId: null, aiMismatch: true }
  }

  return {
    sessionId: normalizeSessionIdCandidate(subscription.sessionId),
    aiMismatch: false,
  }
}

const isMediaAttachment = (attachment: Attachment): boolean => {
  return Boolean(
    attachment.mime?.startsWith('image/') ||
    attachment.mime?.startsWith('audio/') ||
    attachment.mime?.startsWith('video/')
  )
}

function resolveAttachmentReference(attachment: Attachment): string | null {
  const reference = readAttachmentStringField(attachment, 'url')
    ?? readAttachmentStringField(attachment, 'file_url')
  return reference?.trim() || null
}

function buildMediaReferencePart(attachment: Attachment): ContentPart | null {
  const reference = resolveAttachmentReference(attachment)
  const mime = normalizeText(attachment.mime).toLowerCase()
  if (!reference || !mime) return null

  const shared = {
    ...attachmentIdentityFields(attachment),
    filename: attachment.filename,
    file_name: attachment.filename,
    mime_type: attachment.mime,
    reference,
  }
  if (mime.startsWith('image/')) {
    return {
      type: 'image_url',
      ...shared,
      image_url: { url: reference },
    }
  }
  if (mime.startsWith('audio/')) {
    return {
      type: 'audio',
      ...shared,
      audio_url: reference,
    }
  }
  if (mime.startsWith('video/')) {
    return {
      type: 'video',
      ...shared,
      video_url: reference,
    }
  }
  return null
}

function buildInlineMediaPart(attachment: Attachment): ContentPart | null {
  const data = normalizeText(attachment.content_base64)
  if (!data) return null
  return {
    type: 'inline_data',
    ...attachmentIdentityFields(attachment),
    mime_type: attachment.mime,
    data,
    filename: attachment.filename,
    file_name: attachment.filename,
  }
}

function readAttachmentStringField(attachment: Attachment, key: string): string | undefined {
  const value = (attachment as Record<string, unknown>)[key]
  return typeof value === 'string' && value.trim().length > 0 ? value : undefined
}

function attachmentIdentityFields(attachment: Attachment): Partial<ContentPart> {
  const id = readAttachmentStringField(attachment, 'id')
  const attachmentId = readAttachmentStringField(attachment, 'attachment_id') ?? readAttachmentStringField(attachment, 'attachmentId')
  const fileId = readAttachmentStringField(attachment, 'file_id') ?? readAttachmentStringField(attachment, 'openai_file_id')
  const assetId = readAttachmentStringField(attachment, 'asset_id') ?? readAttachmentStringField(attachment, 'assetId')
  return {
    ...(id ? { id } : {}),
    ...(attachmentId ? { attachment_id: attachmentId } : {}),
    ...(fileId ? { file_id: fileId } : {}),
    ...(assetId ? { asset_id: assetId } : {}),
  }
}

function normalizeViewportNestedAttachment(attachment: Record<string, unknown>): Attachment | null {
  if (!attachment || typeof attachment !== 'object' || Array.isArray(attachment)) return null

  const type = typeof attachment.type === 'string' ? attachment.type : 'file'
  const mime = typeof attachment.mime === 'string'
    ? attachment.mime
    : typeof attachment.mime_type === 'string'
      ? attachment.mime_type
      : undefined
  const filename = typeof attachment.filename === 'string' ? attachment.filename : undefined
  const content_base64 = typeof attachment.content_base64 === 'string' ? attachment.content_base64 : undefined
  const url = typeof attachment.url === 'string'
    ? attachment.url
    : typeof attachment.file_url === 'string'
      ? attachment.file_url
      : undefined

  if (!mime && !filename && !content_base64 && !url) return null

  return {
    ...(attachment as Attachment),
    type,
    ...(mime ? { mime } : {}),
    ...(filename ? { filename } : {}),
    ...(content_base64 ? { content_base64 } : {}),
    ...(url ? { url } : {}),
  }
}

function resolveViewportInstanceId(attachment: Attachment): string | null {
  const explicitId = normalizeText((attachment as { viewport_instance_id?: unknown }).viewport_instance_id)
  if (explicitId) return explicitId
  const localId = normalizeText((attachment as { local_id?: unknown }).local_id)
  if (!localId.startsWith(LIVE_VIEWPORT_PREFIX)) return null
  const derivedId = localId.slice(LIVE_VIEWPORT_PREFIX.length).trim()
  return derivedId || null
}

function resolveViewportContextEnvelope(
  attachment: Attachment,
  storeSnapshot: StoreSnapshot,
): ReturnType<typeof coerceViewportContextEnvelope> {
  const viewportInstances = Array.isArray(storeSnapshot.viewportInstances)
    ? storeSnapshot.viewportInstances
    : []
  const targetInstanceId = resolveViewportInstanceId(attachment)

  if (targetInstanceId) {
    const currentInstance = viewportInstances.find((instance) => normalizeText(instance?.id) === targetInstanceId)
    const currentEnvelope = coerceViewportContextEnvelope(currentInstance?.state?.chat_context_candidate)
    if (currentEnvelope) {
      return currentEnvelope
    }
  }

  return coerceViewportContextEnvelope((attachment as { viewport_context?: unknown }).viewport_context)
}

function resolveBoardProjectionDescriptor(
  envelope: NonNullable<ReturnType<typeof coerceViewportContextEnvelope>>,
): Record<string, unknown> | null {
  if (normalizeText(envelope.viewport?.slot_type) !== 'board') return null
  const state = envelope.state && typeof envelope.state === 'object' && !Array.isArray(envelope.state)
    ? envelope.state as Record<string, unknown>
    : null
  const meta = envelope.meta && typeof envelope.meta === 'object' && !Array.isArray(envelope.meta)
    ? envelope.meta as Record<string, unknown>
    : null
  const descriptorCandidate = state?.projection_descriptor ?? meta?.board_projection_descriptor
  if (!descriptorCandidate || typeof descriptorCandidate !== 'object' || Array.isArray(descriptorCandidate)) return null
  const descriptor = descriptorCandidate as Record<string, unknown>
  const selectedFrameIds = Array.isArray(descriptor.selected_frame_ids)
    ? descriptor.selected_frame_ids
        .map((value) => normalizeText(value))
        .filter(Boolean)
    : []
  if (
    descriptor.descriptor_version !== 'board_projection_descriptor.v1'
    || !normalizeText(descriptor.board_id)
    || typeof descriptor.basis_revision !== 'number'
    || !Number.isInteger(descriptor.basis_revision)
    || descriptor.basis_revision < 1
    || !['brief', 'active', 'selected'].includes(normalizeText(descriptor.detail))
    || !normalizeText(descriptor.selection_digest)
    || !normalizeText(descriptor.projection_digest)
    || !normalizeText(descriptor.descriptor_digest)
  ) {
    return null
  }
  return {
    ...descriptor,
    selected_frame_ids: [...selectedFrameIds],
  }
}

function buildBoardProjectionDescriptorSegments(
  envelopes: Array<NonNullable<ReturnType<typeof coerceViewportContextEnvelope>>>,
): Array<Record<string, unknown>> {
  const segments: Array<Record<string, unknown>> = []
  const seen = new Set<string>()
  envelopes.forEach((envelope) => {
    const descriptor = resolveBoardProjectionDescriptor(envelope)
    const digest = normalizeText(descriptor?.descriptor_digest)
    if (!descriptor || !digest || seen.has(digest)) return
    seen.add(digest)
    segments.push({
      type: 'board_projection_descriptor',
      content: descriptor,
    })
  })
  return segments
}

async function prepareSendPayload(
  messageText: string,
  attachments: Attachment[],
  storeSnapshot: StoreSnapshot,
): Promise<PreparedSendPayload> {
  const enabledAttachments = attachments.filter((attachment) => isAttachmentEnabled(attachment))
  const viewportContextAttachments = enabledAttachments.filter((attachment) => isViewportContextAttachment(attachment))
  const directAttachments = enabledAttachments.filter((attachment) => !isViewportContextAttachment(attachment))
  const viewportContextEnvelopes = viewportContextAttachments
    .map((attachment) => resolveViewportContextEnvelope(attachment, storeSnapshot))
    .filter((envelope): envelope is NonNullable<ReturnType<typeof coerceViewportContextEnvelope>> => envelope !== null)
  const viewportSummaryParts = viewportContextEnvelopes
    .map((envelope) => buildViewportContextSummaryPart(envelope))
    .filter((part): part is ContentPart => part !== null)
  const viewportTransportAttachments = viewportContextEnvelopes.flatMap((envelope) => {
    return extractViewportContextTransportAttachments(envelope)
      .map((nestedAttachment) => normalizeViewportNestedAttachment(nestedAttachment))
      .filter((nestedAttachment): nestedAttachment is Attachment => nestedAttachment !== null)
  })
  const directMediaAttachments = directAttachments.filter((attachment) => isMediaAttachment(attachment))
  const directNonMediaAttachments = directAttachments.filter((attachment) => !isMediaAttachment(attachment))
  const blockedDirectMedia = directMediaAttachments.find((attachment) => (
    isReferenceUploadBlocking(attachment) || !resolveAttachmentReference(attachment)
  ))
  if (blockedDirectMedia) {
    throw new Error(
      `[handleSendFlow] Media attachment requires a durable reference before send: ${blockedDirectMedia.filename || 'attachment'}`
    )
  }

  const transportAttachments = await materializeAttachmentsForTransport({
    attachments: [...directNonMediaAttachments, ...viewportTransportAttachments],
    yieldEvery: 0,
  })

  const contentParts: ContentPart[] = []
  if (messageText) {
    contentParts.push({ type: 'text', text: messageText })
  }
  contentParts.push(...viewportSummaryParts)

  const directMediaParts = directMediaAttachments
    .map((attachment) => buildMediaReferencePart(attachment))
    .filter((part): part is ContentPart => part !== null)
  const viewportMediaParts = transportAttachments
    .filter((attachment) => isMediaAttachment(attachment))
    .map((attachment) => buildMediaReferencePart(attachment) ?? buildInlineMediaPart(attachment))
    .filter((part): part is ContentPart => part !== null)
  contentParts.push(...directMediaParts, ...viewportMediaParts)

  const nonMediaAttachments = transportAttachments.filter((attachment) => !isMediaAttachment(attachment))
  const mediaPartCount = directMediaParts.length + viewportMediaParts.length
  const hasStructuredContent = viewportSummaryParts.length > 0 || mediaPartCount > 0
  const orderedContentParts = reorderImageLikePartsBeforeText(contentParts)
  const messagePayload: string | ContentPart[] = hasStructuredContent ? orderedContentParts : messageText

  const userInputSegments = [
    ...buildUserInputSegments(messagePayload, transportAttachments),
    ...buildBoardProjectionDescriptorSegments(viewportContextEnvelopes),
  ]
  const userMetadata = userInputSegments.length > 0
    ? ({ user_input_segments: userInputSegments } as ChatMessage['metadata'])
    : undefined

  return {
    messagePayload,
    nonMediaAttachments,
    userMetadata,
  }
}

function scheduleStreamingStart(
  payload: PendingMessagePayload,
  startStreaming: ExecuteHandleSendArgs['startStreaming'],
  errorMessage = '[handleSendFlow] Failed to start streaming:'
): void {
  schedulePostPaintIdle(() => {
    void Promise.resolve(startStreaming(payload))
      .catch((error) => {
        console.error(errorMessage, error)
      })
  })
}

export async function executeHandleSend({
  textOverride,
  input,
  attachments,
  enableVoice,
  voiceChat,
  ensureVoiceSessionSeedAsync,
  setInput,
  setAttachments,
  addChatMessage,
  restoreRejectedInput,
  currentAI,
  getStoreSnapshot,
  sessionId,
  fallbackSessionKey,
  chatLoading,
  isSessionBusyForInputInjection,
  addPendingMessage,
  requestInputInjection,
  setLatestUserPendingInputState,
  acknowledgeAcceptedInputInjection,
  normalizeStaleRuntimeForFreshSend,
  resolveSendSessionTarget,
  startStreaming,
}: ExecuteHandleSendArgs): Promise<void> {
  const currentInput = textOverride ?? input
  const currentAttachments = attachments
  const normalizedInput = currentInput.trim()
  if (!normalizedInput && currentAttachments.length === 0) return

  const messageText = normalizedInput
  const aiId = normalizeAiInstanceIdCandidate(currentAI?.ai_instance_id)
  const storeSnapshot = getStoreSnapshot()
  let currentSessionKey = storeSnapshot.activeSessionKey || fallbackSessionKey || 'default'
  let subscriptionSessionCandidate = resolveActiveSubscriptionSessionCandidate(
    storeSnapshot,
    currentSessionKey,
    aiId
  )

  const snapshotSessionId = resolveCurrentSessionId(storeSnapshot, sessionId)
  const hasExistingSessionAuthority = Boolean(
    !subscriptionSessionCandidate.aiMismatch &&
    (
      isExistingSessionKeyCandidate(subscriptionSessionCandidate.sessionId) ||
      isExistingSessionKeyCandidate(normalizeSessionIdCandidate(snapshotSessionId))
    )
  )
  let currentSessionId = subscriptionSessionCandidate.aiMismatch
    ? null
    : subscriptionSessionCandidate.sessionId ?? resolveSessionIdForSend(
      currentSessionKey,
      snapshotSessionId
    )
  let sendTargetWasRebased = false

  if (aiId && resolveSendSessionTarget) {
    const resolvedTarget = resolveSendSessionTarget({
      aiId,
      storeSnapshot,
      sessionKey: currentSessionKey,
      sessionId: currentSessionId,
      fallbackSessionKey,
      fallbackSessionId: sessionId ?? null,
      aiMismatch: subscriptionSessionCandidate.aiMismatch,
    })
    const resolvedSessionKey = normalizeSessionIdCandidate(resolvedTarget?.sessionKey)
    if (resolvedSessionKey) {
      const resolvedSessionId = resolveSessionIdForSend(
        resolvedSessionKey,
        resolvedTarget?.sessionId
      )
      sendTargetWasRebased =
        resolvedSessionKey !== currentSessionKey || resolvedSessionId !== currentSessionId
      currentSessionKey = resolvedSessionKey
      currentSessionId = resolvedSessionId
      subscriptionSessionCandidate = resolveActiveSubscriptionSessionCandidate(
        storeSnapshot,
        currentSessionKey,
        aiId
      )
    }
  }

  if (!aiId) {
    throw new Error('[handleSendFlow] Cannot send chat message before AI instance is ready')
  }

  if (enableVoice && voiceChat.isVoiceMode && messageText && currentAttachments.length === 0) {
    const effectiveVoiceSessionId = await ensureVoiceSessionSeedAsync()
    setInput('')
    void voiceChat.sendText(messageText, null, effectiveVoiceSessionId).catch((error) => {
      console.error('[ChatCore] voice text send failed:', error)
    })
    return
  }

  const { messagePayload, nonMediaAttachments, userMetadata } = await prepareSendPayload(
    messageText,
    currentAttachments,
    storeSnapshot,
  )
  let enrichedUserMetadata = mergeRequestAnalyticsMetadata(
    userMetadata,
    buildStudioRequestAnalytics({ surface: 'chat' })
  ) as ChatMessage['metadata']
  const comparablePendingInputHint =
    typeof messagePayload === 'string' ? messagePayload : messageText
  const shouldRouteToInputInjection = Boolean(
    aiId &&
    requestInputInjection &&
    !subscriptionSessionCandidate.aiMismatch &&
    !sendTargetWasRebased &&
    (
      chatLoading ||
      isSessionBusyForInputInjection?.(currentSessionKey) === true ||
      hasExistingSessionAuthority
    )
  )
  const injectionId = shouldRouteToInputInjection ? generateClientSessionId() : undefined
  if (injectionId) enrichedUserMetadata = { ...enrichedUserMetadata, input_injection_id: injectionId }
  const appendUserMessage = () => {
    addChatMessage({
      role: 'user',
      content: messagePayload as unknown as string,
      timestamp: new Date().toISOString(),
      metadata: enrichedUserMetadata,
      // Pre-admission. The backend has not admitted this injection yet, so the
      // row must render as in-flight rather than as a committed owner turn.
      ...(injectionId ? { pendingInputState: 'submitting' as const } : {}),
    }, currentSessionKey)
  }

  appendUserMessage()
  if (currentInput !== '') {
    setInput('')
  }
  if (currentAttachments.length > 0) {
    setAttachments([])
  }

  const payload: PendingMessagePayload = {
    aiId,
    sessionId: currentSessionId,
    sessionKey: currentSessionKey,
    messagePayload,
    nonMediaAttachments,
    metadata: enrichedUserMetadata,
  }

  if (shouldRouteToInputInjection) {
    const injectionResult = await requestInputInjection?.(payload as any, currentSessionKey)

    if (injectionResult && typeof injectionResult === 'object') {
      await setLatestUserPendingInputState?.(
        'accepted',
        currentSessionKey,
        comparablePendingInputHint,
        injectionId
      )
      await acknowledgeAcceptedInputInjection?.(payload, currentSessionKey, injectionResult.acceptedExecutionId)
      return
    }

    if (injectionResult === 'deferred') {
      await setLatestUserPendingInputState?.(
        'queued',
        currentSessionKey,
        comparablePendingInputHint,
        injectionId
      )
      addPendingMessage(payload as any, currentSessionKey)
      return
    }

    if (injectionResult === 'not_applied_terminal' || injectionResult === 'unsettled' || injectionResult === 'already_consumed') {
      await setLatestUserPendingInputState?.(
        injectionResult === 'already_consumed' ? null : injectionResult === 'unsettled' ? 'unsettled' : 'not_applied',
        currentSessionKey, comparablePendingInputHint, injectionId
      )
      // A terminal rejection means the owner's words exist nowhere else: the
      // composer was cleared before admission. Return them so nothing is lost.
      // `unsettled` is deliberately excluded — its outcome is unknown, so
      // restoring the text would invite an accidental duplicate send.
      if (injectionResult === 'not_applied_terminal') {
        restoreRejectedInput?.(messageText)
      }
      return
    }
    if (injectionResult === 'stale') {
      await setLatestUserPendingInputState?.(
        null,
        currentSessionKey,
        comparablePendingInputHint,
        injectionId
      )
      await normalizeStaleRuntimeForFreshSend?.(currentSessionKey)
      scheduleStreamingStart(
        payload,
        startStreaming,
        '[handleSendFlow] Failed to recover stale send with fresh streaming:'
      )
      return
    }

    await setLatestUserPendingInputState?.(
      'queued',
      currentSessionKey,
      comparablePendingInputHint,
      injectionId
    )
    addPendingMessage(payload as any, currentSessionKey)
    return
  }

  scheduleStreamingStart(
    payload,
    startStreaming
  )
}
