import clsx from 'clsx'
import { useTranslation, type UseTranslationReturn } from '../../locales'
import { Check, Copy, Edit2, Info, Loader2, MessageSquareX, Paperclip, Sparkles, Trash2, User, X } from 'lucide-react'
import { Fragment, createContext, memo, useContext, useState, useCallback, useMemo, useEffect, useRef, type ChangeEvent, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import MarkdownRenderer from '../common/MarkdownRenderer'
import {
  AudioCard,
  DocumentCard,
  ImageCard,
  VideoCard,
  YouTubeEmbed,
  resolveEmbeddedMediaPreview,
} from '../common/markdown/renderers/MediaEmbedRenderer'
import BlockRenderer from './BlockRenderer'
import { VideoWindowReceipt } from './blocks/tool_call/VideoWindowReceipt'
import { isMetadataOnlyVideoWindowRecord, resolveVideoWindowSelection } from './blocks/tool_call/resultRender'
import { isBrowserAuthId } from './contracts/browserAuth'
import { ResponseLoginMediaContext } from './contracts/responseLoginMedia'
import { resolveTraceIdentityFromUnknown } from './contracts/traceIdentity'
import { extractMessageExecutionId } from './core/session/sessionMessageExecutionIdentity'
import {
  RESTART_HISTORY_LATER_ACTIVITY,
  isRestartHistoryHold,
  resolveDurableAssistantInterruptionState,
} from './core/session/sessionLegacyRoutineCheckpointDecode'
import {
  buildInterruptedApiResponseBlock,
  isPipelineInterruptedBlock,
  isRequestByteBudgetReason,
  isUnspecificInterruptionReason,
  readInterruptionBlockReason,
} from './core/helpers/interruptedReasonUx'
import TurnReceipt from './TurnReceipt'
import { collectConversationResults } from './core/conversationResults'
import ConversationResultPreview from './ConversationResultPreview'
import LongInputReceipt, {
  LongInputIntegrityReceipt,
} from './LongInputReceipt'
import { useLongInputSource } from './useLongInputSource'
import { hasLongInputAssetMetadata, parseLongInputMessage } from './longInputManifest'
import { buildTurnReceipt } from './utils/turnReceipt'
import AssistantExecutionDetails from './AssistantExecutionDetails'
import TurnTimeline from './v2/TurnTimeline'
import SessionStatusLine from './v2/SessionStatusLine'
import { isTimelineV2Enabled } from './v2/flags'
import { Avatar } from '../ui/Avatar'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'
import { ConfirmModal, useConfirm } from '../ui'
import { IconButton } from '../ui/Button'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { stableComparablePayloadSignature } from '../../utils/chatComparablePayload'
import {
  buildChatBlockRenderKeys,
  areChatBlocksRenderEquivalent,
  reconcileChatBlockReferences,
} from '../../utils/chatBlockIdentity'
import { schedulePostPaintIdle } from '../../utils/postPaintIdle'
import { classifyUrl, parseStandaloneUrlLine } from '../common/markdown/urlUtils'
import { extractMessageIdentity, type MessageActorKind } from './utils/actorIdentity'
import { getFileNameFromPath, inferMediaType } from '../viewport/slots/preview/utils'
import useStore from '../../stores/useStore'
import ChatComparePins from './ChatComparePins'
import { isEvidenceId } from '../viewport/slots/board/compareEvidence'
import {
  buildAssistantExecutionRenderEntries,
  buildExecutionDetailSummary,
  shouldDeferHistoricalExecutionDetailGroupMount,
  shouldDeferHistoricalToolOnlyExecutionBlockMount,
  type AssistantExecutionPresentationMode,
} from './utils/assistantExecutionPresentation'
import { extractFallbackMessageText, extractFinalResponseText, extractMessageText } from './utils/messageText'
import { isSessionCompactionBoundaryMessage } from './utils/sessionCompaction'
import { copyTextToClipboard } from '../../utils/clipboard'
import ChatMessageCopyMenu from './ChatMessageCopyMenu'
import {
  SESSION_COMPACTION_PROCESSOR_NAME,
  StreamingIndicatorMinimal,
  type StreamingPhase as IndicatorStreamingPhase,
} from './StreamingIndicator'
import { resolveCurrentTurnProjectionLabel } from './core/streaming/currentTurnProjection'
import { useResolveChatViewportScopeForOpen } from './ChatRuntimeScopeContext'
import { applyViewportScopeState } from './core/viewportScope'

import ActorInputBoundary from './actor-input/ActorInputBoundary'
import { resolveActorInputPresentation } from './actor-input/presentation'

/** Content part for multimodal messages */
interface ContentPart {
  type?: string
  kind?: string
  text?: string
  data?: string
  mime_type?: string
  mime?: string
  filename?: string
  file_name?: string
  url?: string
  reference?: string
  file_url?: string
  audio_url?: string
  video_url?: string
  video_id?: string
  content_base64?: string
  base64?: string
  content?: string
  video_window?: unknown
  image_url?: {
    url?: string
    detail?: string
  }
}

const SESSION_COMPACTION_STATE_KIND = 'session_compaction_state'

function isHiddenCompactionStateContentPart(raw: unknown): boolean {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false
  const kind = typeof (raw as { kind?: unknown }).kind === 'string'
    ? ((raw as { kind?: string }).kind || '').trim().toLowerCase()
    : ''
  return kind === SESSION_COMPACTION_STATE_KIND
}

interface DocumentManifestPage {
  page_number?: number
  page_index?: number
  text?: string
  char_count?: number
  visual?: Record<string, unknown> | null
}

interface DocumentManifest {
  kind?: string
  document_type?: string
  filename?: string
  mime_type?: string
  page_count?: number
  pages?: DocumentManifestPage[]
  citation_map?: unknown[]
  visual_status?: string
  original_file?: Record<string, unknown>
  error?: string
}

interface AttachmentParseResult {
  attachment_index: number
  filename: string
  status: 'completed' | 'skipped' | 'failed' | 'error'
  parsed_text: string
  char_count: number
  truncated: boolean
  url?: string
  mime?: string
  parser?: string
  error?: string
  page_count?: number
  document?: DocumentManifest
  document_manifest?: DocumentManifest
}

interface CompactUserImageTile {
  key: string
  url: string
  alt: string
  fileName?: string
  mimeType?: string
}

interface UserFileAttachmentEntry {
  part: ContentPart
  index: number
}

interface UserRichEmbedEntry {
  part: ContentPart
  index: number
}

/** Message block */
interface MessageBlock {
  type: string
  [key: string]: unknown
}

const EMPTY_MESSAGE_BLOCKS = Object.freeze([]) as unknown as MessageBlock[]

function areMessageBlocksRenderEquivalent(
  previousBlocks: MessageBlock[] | null | undefined,
  nextBlocks: MessageBlock[] | null | undefined
): boolean {
  if (previousBlocks === nextBlocks) return true

  const previous = Array.isArray(previousBlocks) ? previousBlocks : EMPTY_MESSAGE_BLOCKS
  const next = Array.isArray(nextBlocks) ? nextBlocks : EMPTY_MESSAGE_BLOCKS
  if (previous.length !== next.length) return false

  for (let index = previous.length - 1; index >= 0; index -= 1) {
    const previousBlock = previous[index]
    const nextBlock = next[index]
    if (previousBlock === nextBlock) continue
    if (!previousBlock || !nextBlock) return false
    if (!areChatBlocksRenderEquivalent(previousBlock, nextBlock)) {
      return false
    }
  }

  return true
}

function useStableChatBlockReferences<TBlock extends MessageBlock>(
  blocks: readonly TBlock[] | null | undefined
): TBlock[] {
  const previousRef = useRef<readonly TBlock[] | null>(null)
  const stableBlocks = useMemo(
    () => reconcileChatBlockReferences(previousRef.current, blocks),
    [blocks]
  )

  useEffect(() => {
    previousRef.current = stableBlocks
  }, [stableBlocks])

  return stableBlocks
}

/** Chat message data */
type MessageSteeringAnnotations = import('./core/types').SteeringHistoryAnnotation[]
export interface ChatMessageData {
  persistedCompareSources?: import('./core/types').ChatMessage['persistedCompareSources']
  message_id?: string
  role: 'user' | 'assistant' | 'system'
  content?: string | ContentPart[]
  blocks?: MessageBlock[]
  metadata?: Record<string, unknown>
  timestamp: string | Date
  isStreaming?: boolean
  pendingInputState?: 'submitting' | 'accepted' | 'queued' | 'not_applied' | 'unsettled'
  steeringAnnotations?: MessageSteeringAnnotations
  result?: import('./core/types').ChatMessage['result']
  results?: import('./core/types').ChatMessage['results']
}

/** HITL decision handler */
type HITLDecisionHandler = (
  token: string,
  approved: boolean,
  data?: {
    modified_input?: string
    modified_args?: Record<string, unknown>
    session_id?: string
    execution_id?: string
  }
) => void | Promise<void>

interface ChatMessageDeleteStateContextValue {
  deleteBlocked: boolean
  deletingMessageIds: Record<string, boolean>
  deletingTurnMessageIds: Record<string, boolean>
}

const EMPTY_DELETE_STATUS_MAP = Object.freeze({}) as Record<string, boolean>
const ChatMessageDeleteStateContext = createContext<ChatMessageDeleteStateContextValue | null>(null)

export interface ChatMessageDeleteStateProviderProps {
  deleteBlocked?: boolean
  deletingMessageIds?: Record<string, boolean>
  deletingTurnMessageIds?: Record<string, boolean>
  children: ReactNode
}

export const ChatMessageDeleteStateProvider = memo(function ChatMessageDeleteStateProvider({
  deleteBlocked = false,
  deletingMessageIds = EMPTY_DELETE_STATUS_MAP,
  deletingTurnMessageIds = EMPTY_DELETE_STATUS_MAP,
  children,
}: ChatMessageDeleteStateProviderProps): ReactNode {
  const value = useMemo<ChatMessageDeleteStateContextValue>(() => ({
    deleteBlocked,
    deletingMessageIds,
    deletingTurnMessageIds,
  }), [deleteBlocked, deletingMessageIds, deletingTurnMessageIds])

  return (
    <ChatMessageDeleteStateContext.Provider value={value}>
      {children}
    </ChatMessageDeleteStateContext.Provider>
  )
})

interface ChatMessageDeleteActionsProps {
  messageId?: string
  onDeleteMessage?: (messageId: string) => void | Promise<void>
  onDeleteTurn?: (messageId: string) => void | Promise<void>
  deleteBlocked?: boolean
  deletePending?: boolean
  deleteTurnPending?: boolean
}

const ChatMessageDeleteActions = memo(function ChatMessageDeleteActions({
  messageId,
  onDeleteMessage,
  onDeleteTurn,
  deleteBlocked: deleteBlockedProp,
  deletePending: deletePendingProp,
  deleteTurnPending: deleteTurnPendingProp,
}: ChatMessageDeleteActionsProps): ReactNode {
  const { t } = useTranslation()
  const contextState = useContext(ChatMessageDeleteStateContext)
  const [confirmDelete, confirmDeleteModalProps] = useConfirm()
  const deleteBlocked = deleteBlockedProp ?? contextState?.deleteBlocked ?? false
  const deletePending = deletePendingProp ?? Boolean(messageId && contextState?.deletingMessageIds[messageId])
  const deleteTurnPending = deleteTurnPendingProp ?? Boolean(messageId && contextState?.deletingTurnMessageIds[messageId])
  const deleteDisabled = deleteBlocked || deletePending || deleteTurnPending

  const deleteMessageTitle = deletePending
    ? t('chat.message.deletingMessage')
    : deleteTurnPending
      ? t('chat.message.deletingTurn')
      : deleteBlocked
        ? t('chat.message.stopBeforeDeletingMessage')
        : t('chat.message.deleteMessageOnly')
  const deleteTurnTitle = deleteTurnPending
    ? t('chat.message.deletingTurn')
    : deletePending
      ? t('chat.message.deletingMessage')
      : deleteBlocked
        ? t('chat.message.stopBeforeDeletingTurn')
        : t('chat.message.deleteTurnAndContext')

  const handleDeleteMessageOnly = useCallback(async () => {
    if (!onDeleteMessage || !messageId || deleteDisabled) return

    const confirmed = await confirmDelete({
      title: t('chat.message.deleteMessageOnly'),
      message: t('chat.message.deleteMessageConfirm'),
      confirmText: t('chat.message.deleteMessage'),
      cancelText: t('common.cancel'),
      variant: 'danger',
    })
    if (!confirmed) return

    await onDeleteMessage(messageId)
  }, [t, confirmDelete, deleteDisabled, messageId, onDeleteMessage])

  const handleDeleteTurn = useCallback(async () => {
    if (!onDeleteTurn || !messageId || deleteDisabled) return

    const confirmed = await confirmDelete({
      title: t('chat.message.deleteTurnAndContext'),
      message: t('chat.message.deleteTurnConfirm'),
      confirmText: t('chat.message.deleteTurn'),
      cancelText: t('common.cancel'),
      variant: 'danger',
    })
    if (!confirmed) return

    await onDeleteTurn(messageId)
  }, [t, confirmDelete, deleteDisabled, messageId, onDeleteTurn])

  return (
    <>
      {messageId && onDeleteMessage && (
        <IconButton
          onClick={handleDeleteMessageOnly}
          icon={deletePending ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
          size="xs"
          disabled={deleteDisabled}
          aria-busy={deletePending}
          aria-label={deleteMessageTitle}
          className="text-ide-muted hover:!text-ide-error disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:!text-ide-muted"
          title={deleteMessageTitle}
        />
      )}
      {messageId && onDeleteTurn && (
        <IconButton
          onClick={handleDeleteTurn}
          icon={deleteTurnPending ? <Loader2 size={12} className="animate-spin" /> : <MessageSquareX size={12} />}
          size="xs"
          disabled={deleteDisabled}
          aria-busy={deleteTurnPending}
          aria-label={deleteTurnTitle}
          className="text-ide-muted hover:!text-ide-error disabled:cursor-not-allowed disabled:opacity-60 disabled:hover:!text-ide-muted"
          title={deleteTurnTitle}
        />
      )}
      <ConfirmModal {...confirmDeleteModalProps} />
    </>
  )
})

/**
 * content 파트 렌더링 (멀티모달 지원)
 */
function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim().length > 0 ? value : undefined
}

function asFiniteTimestamp(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null
  const text = asString(value)
  if (!text) return null
  const parsed = Date.parse(text)
  return Number.isFinite(parsed) ? parsed : null
}

function isSessionCompactionProcessorBlock(block: Record<string, unknown>): boolean {
  const processorName = asString(block.processorName) || asString(block.processor_name) || ''
  const processorType = asString(block.processorType) || asString(block.processor_type) || ''
  return processorName === SESSION_COMPACTION_PROCESSOR_NAME || processorType === 'session_compaction'
}


function inferAttachmentKindFromMime(mime?: string): 'image' | 'audio' | 'video' | 'file' {
  if (!mime) return 'file'
  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('audio/')) return 'audio'
  if (mime.startsWith('video/')) return 'video'
  return 'file'
}

function inferAttachmentKindFromFilename(filename?: string): 'image' | 'audio' | 'video' | 'file' {
  if (!filename) return 'file'
  const lower = filename.toLowerCase()
  if (/\.(png|jpe?g|gif|webp|bmp|svg|ico|heic|heif)$/.test(lower)) return 'image'
  if (/\.(mp3|wav|m4a|aac|ogg|flac|webm)$/.test(lower)) return 'audio'
  if (/\.(mp4|mov|avi|mkv|webm|m4v)$/.test(lower)) return 'video'
  return 'file'
}

function inferAttachmentKindFromReference(reference?: string): 'image' | 'audio' | 'video' | 'file' {
  if (!reference) return 'file'
  const lowerRef = reference.toLowerCase()
  if (lowerRef.startsWith('data:image/')) return 'image'
  if (lowerRef.startsWith('data:audio/')) return 'audio'
  if (lowerRef.startsWith('data:video/')) return 'video'
  if (
    lowerRef.includes('/api/v1/image-search/assets/') ||
    lowerRef.startsWith('api/v1/image-search/assets/')
  ) {
    return 'image'
  }
  if (
    lowerRef.includes('/api/v1/audio-search/assets/') ||
    lowerRef.startsWith('api/v1/audio-search/assets/')
  ) {
    return 'audio'
  }
  if (
    lowerRef.includes('/api/v1/video-search/assets/') ||
    lowerRef.startsWith('api/v1/video-search/assets/')
  ) {
    return 'video'
  }

  const base = reference.split('#')[0]?.split('?')[0] || ''
  const tail = base.split('/').pop()
  if (!tail) return 'file'
  return inferAttachmentKindFromFilename(tail)
}

function inferMimeFromFilename(filename?: string): string | undefined {
  if (!filename) return undefined
  const lower = filename.toLowerCase()
  if (lower.endsWith('.pdf')) return 'application/pdf'
  if (lower.endsWith('.doc')) return 'application/msword'
  if (lower.endsWith('.docx')) return 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
  if (lower.endsWith('.xls')) return 'application/vnd.ms-excel'
  if (lower.endsWith('.xlsx')) return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
  if (lower.endsWith('.ppt')) return 'application/vnd.ms-powerpoint'
  if (lower.endsWith('.pptx')) return 'application/vnd.openxmlformats-officedocument.presentationml.presentation'
  if (lower.endsWith('.rtf')) return 'application/rtf'
  if (lower.endsWith('.png')) return 'image/png'
  if (lower.endsWith('.jpg') || lower.endsWith('.jpeg')) return 'image/jpeg'
  if (lower.endsWith('.gif')) return 'image/gif'
  if (lower.endsWith('.webp')) return 'image/webp'
  if (lower.endsWith('.bmp')) return 'image/bmp'
  if (lower.endsWith('.svg')) return 'image/svg+xml'
  if (lower.endsWith('.mp3')) return 'audio/mpeg'
  if (lower.endsWith('.wav')) return 'audio/wav'
  if (lower.endsWith('.m4a')) return 'audio/mp4'
  if (lower.endsWith('.aac')) return 'audio/aac'
  if (lower.endsWith('.ogg')) return 'audio/ogg'
  if (lower.endsWith('.flac')) return 'audio/flac'
  if (lower.endsWith('.mp4') || lower.endsWith('.m4v')) return 'video/mp4'
  if (lower.endsWith('.mov')) return 'video/quicktime'
  if (lower.endsWith('.webm')) return 'video/webm'
  return undefined
}

function inferMimeFromReference(reference?: string): string | undefined {
  if (!reference) return undefined
  const dataMatch = reference.match(/^data:([^;]+);/i)
  if (dataMatch && dataMatch[1]) return dataMatch[1].toLowerCase()
  const base = reference.split('#')[0]?.split('?')[0] || ''
  const tail = base.split('/').pop()
  if (!tail) return undefined
  return inferMimeFromFilename(tail)
}

function inferAttachmentKind(mime?: string, filename?: string, reference?: string): 'image' | 'audio' | 'video' | 'file' {
  const byMime = inferAttachmentKindFromMime(mime)
  if (byMime !== 'file') return byMime
  const byFilename = inferAttachmentKindFromFilename(filename)
  if (byFilename !== 'file') return byFilename
  return inferAttachmentKindFromReference(reference)
}

function isMediaMime(mime?: string): boolean {
  if (!mime) return false
  return mime.startsWith('image/') || mime.startsWith('audio/') || mime.startsWith('video/')
}

function buildDataUrl(mime: string, data?: string): string | null {
  if (!data) return null
  return `data:${mime};base64,${data}`
}

function resolveMediaUrl(value: string | undefined | null): string | null {
  if (!value) return null
  const resolved = resolveMediaUrlForRender(value)
  return resolved && resolved.length > 0 ? resolved : null
}

function inferPreviewableDocumentType(
  mime?: string,
  filename?: string,
  reference?: string
): 'pdf' | 'document' | null {
  const resolvedFileName = filename || getFileNameFromPath(reference || null)
  const mediaType = inferMediaType({
    explicitType: null,
    mimeType: mime || inferMimeFromFilename(resolvedFileName || undefined) || inferMimeFromReference(reference) || null,
    fileName: resolvedFileName || null,
  })

  if (mediaType === 'pdf' || mediaType === 'document') return mediaType
  return null
}

function partIdentity(part: ContentPart): string {
  return stableComparablePayloadSignature(part)
}

function mergeContentParts(primary: ContentPart[], secondary: ContentPart[]): ContentPart[] {
  if (secondary.length === 0) return primary
  const merged = [...primary]
  const seen = new Set(primary.map((part) => partIdentity(part)))
  secondary.forEach((part) => {
    const id = partIdentity(part)
    if (seen.has(id)) return
    seen.add(id)
    merged.push(part)
  })
  return merged
}

function hasTextPart(parts: ContentPart[]): boolean {
  return parts.some((part) => part.type === 'text' && typeof part.text === 'string' && part.text.trim().length > 0)
}

const STANDALONE_MEDIA_URL_PATTERN = /^(?:https?:\/\/|\/(?:api|files)\/|(?:api\/v1|files)\/)[^\s]+$/i

function buildStandaloneMediaContentPart(rawUrl: string): ContentPart | null {
  const parsed = parseStandaloneUrlLine(rawUrl)
  const candidateUrl = parsed?.url?.trim() || ''
  if (!candidateUrl || !STANDALONE_MEDIA_URL_PATTERN.test(candidateUrl)) return null

  const classified = classifyUrl(candidateUrl)
  if (classified.type === 'youtube' && classified.videoId) {
    return {
      type: 'youtube',
      url: candidateUrl,
      reference: candidateUrl,
      video_id: classified.videoId,
    }
  }

  const filename = getFileNameFromPath(candidateUrl) || undefined
  const mime = inferMimeFromFilename(filename) || inferMimeFromReference(candidateUrl)
  const kind = inferAttachmentKind(mime, filename, candidateUrl)

  if (kind === 'image') {
    return {
      type: 'image_url',
      image_url: { url: candidateUrl },
      filename,
      file_name: filename,
      mime_type: mime,
      reference: candidateUrl,
    }
  }

  if (kind === 'audio') {
    return {
      type: 'audio',
      audio_url: candidateUrl,
      filename,
      file_name: filename,
      mime_type: mime,
      reference: candidateUrl,
    }
  }

  if (kind === 'video') {
    return {
      type: 'video',
      video_url: candidateUrl,
      filename,
      file_name: filename,
      mime_type: mime,
      reference: candidateUrl,
    }
  }

  return null
}

function parseMediaMetadataLine(line: string): ContentPart | null {
  const match = line.trim().match(/^-\s*(image|audio|video|file|pdf|document)\s*:\s*(.+)$/i)
  if (!match) return null

  const declaredKind = match[1].toLowerCase()
  const payload = match[2]
  const fields = new Map<string, string>()
  payload.split(',').forEach((entry) => {
    const [rawKey, ...rawValueParts] = entry.split('=')
    const key = rawKey?.trim().toLowerCase()
    const value = rawValueParts.join('=').trim()
    if (!key || !value) return
    fields.set(key, value)
  })

  const filename = fields.get('filename') || fields.get('file_name') || ''
  const mime = fields.get('mime') || fields.get('mime_type') || ''
  const url = fields.get('url') || fields.get('file_url') || fields.get('reference') || ''
  const kind = declaredKind === 'pdf' || declaredKind === 'document'
    ? 'file'
    : declaredKind === 'file'
      ? inferAttachmentKind(mime, filename, url)
      : declaredKind

  if (kind === 'image' && url) {
    return {
      type: 'image_url',
      image_url: { url },
      filename,
      file_name: filename,
      mime_type: mime || 'image/png',
      reference: url,
    }
  }
  if (kind === 'audio' && url) {
    return { type: 'audio', audio_url: url, filename, file_name: filename, mime_type: mime, reference: url }
  }
  if (kind === 'video' && url) {
    return { type: 'video', video_url: url, filename, file_name: filename, mime_type: mime, reference: url }
  }
  if (url || filename || mime) {
    return {
      type: 'file',
      file_url: url,
      reference: url,
      filename,
      file_name: filename,
      mime_type: mime || (declaredKind === 'pdf' ? 'application/pdf' : undefined),
    }
  }
  return null
}

interface TextNormalizationOptions {
  deriveMediaFromText?: boolean
}

function shouldDeriveMediaFromText(options: TextNormalizationOptions = {}): boolean {
  return options.deriveMediaFromText !== false
}

function extractVisibleMediaMetadata(text: string, options: TextNormalizationOptions = {}): { text: string, parts: ContentPart[] } {
  if (!shouldDeriveMediaFromText(options)) {
    return { text: String(text || '').trim(), parts: [] }
  }

  const lines = String(text || '').split(/\r?\n/)
  const keptLines: string[] = []
  const parts: ContentPart[] = []
  let inMediaMetadata = false

  lines.forEach((line) => {
    if (/^---\s*📎?\s*Media Metadata\s*---$/i.test(line.trim())) {
      inMediaMetadata = true
      return
    }

    if (inMediaMetadata) {
      const parsedPart = parseMediaMetadataLine(line)
      if (parsedPart) {
        parts.push(parsedPart)
        return
      }
      if (line.trim().length === 0) return
      inMediaMetadata = false
    }

    keptLines.push(line)
  })

  return { text: keptLines.join('\n').trim(), parts: dedupeContentParts(parts) }
}

function normalizeTextToContentParts(text: string, options: TextNormalizationOptions = {}): ContentPart[] {
  const extracted = extractVisibleMediaMetadata(String(text || ''), options)
  const normalizedText = extracted.text
  if (!normalizedText) return extracted.parts
  if (!shouldDeriveMediaFromText(options)) return [{ type: 'text', text: normalizedText }]

  const parts: ContentPart[] = []
  const pendingTextLines: string[] = []
  let foundStandaloneMedia = false

  const flushPendingText = (): void => {
    if (pendingTextLines.length === 0) return
    const pendingText = pendingTextLines.join('\n')
    pendingTextLines.length = 0
    if (!pendingText) return
    parts.push({ type: 'text', text: pendingText })
  }

  normalizedText.split(/\r?\n/).forEach((line) => {
    const standaloneMedia = buildStandaloneMediaContentPart(line)
    if (standaloneMedia) {
      foundStandaloneMedia = true
      flushPendingText()
      parts.push(standaloneMedia)
      return
    }
    pendingTextLines.push(line)
  })

  flushPendingText()

  if (!foundStandaloneMedia) {
    return dedupeContentParts([{ type: 'text', text: normalizedText }, ...extracted.parts])
  }

  return dedupeContentParts([
    ...parts.filter((part) => {
      if (part.type !== 'text') return true
      return typeof part.text === 'string' && part.text.length > 0
    }),
    ...extracted.parts,
  ])
}

function isSanitizedMediaOmissionMarker(value: unknown): boolean {
  const normalized = asString(value)?.trim() || ''
  if (!normalized) return false
  return /^\[(?:inline-data|data-url|base64) omitted(?:\s*\([^\]]+\)|:\s*[^\]]+)?\]$/i.test(normalized)
}

function resolveRawMediaReference(part: Record<string, unknown>): string | undefined {
  const imageUrl = part.image_url
  const nestedImageUrl = imageUrl && typeof imageUrl === 'object'
    ? asString((imageUrl as Record<string, unknown>).url)
    : asString(imageUrl)
  return nestedImageUrl
    || asString(part.audio_url)
    || asString(part.video_url)
    || asString(part.file_url)
    || asString(part.url)
    || asString(part.reference)
}

function normalizeRawContentPart(raw: unknown): ContentPart | null {
  if (!raw || typeof raw !== 'object') return null
  if (isHiddenCompactionStateContentPart(raw)) return null
  const part = raw as Record<string, unknown>
  const type = asString(part.type)
  const filename = asString(part.filename) || asString(part.file_name)
  const mime = asString(part.mime) || asString(part.mime_type)
  const reference = asString(part.file_url) || asString(part.url) || asString(part.reference)

  if (type === 'text') {
    const text = asString(part.text)
    if (!text) return null
    return { type: 'text', text }
  }

  if (type === 'inline_data') {
    const data = asString(part.data)
      || asString(part.content_base64)
      || asString(part.base64)
      || asString(part.content)
    if (!data || isSanitizedMediaOmissionMarker(data)) return null
    return part as unknown as ContentPart
  }

  if (type === 'image_url' || type === 'audio' || type === 'video') {
    const mediaReference = resolveRawMediaReference(part)
    if (!mediaReference || isSanitizedMediaOmissionMarker(mediaReference)) return null
    return part as unknown as ContentPart
  }

  if (type === 'file') {
    return part as unknown as ContentPart
  }

  if (filename || mime || reference) {
    return {
      type: 'file',
      filename,
      file_name: filename,
      mime_type: mime,
      file_url: reference,
      reference,
    }
  }

  return null
}

function normalizeContentEntry(raw: unknown, options: TextNormalizationOptions = {}): ContentPart[] {
  if (typeof raw === 'string') {
    return normalizeTextToContentParts(raw, options)
  }

  if (!raw || typeof raw !== 'object') {
    return []
  }

  if (isHiddenCompactionStateContentPart(raw)) {
    return []
  }

  const part = raw as Record<string, unknown>
  const type = asString(part.type)
  const text = asString(part.text)
  if (type === 'text' || (!type && text)) {
    return normalizeTextToContentParts(text || '', options)
  }

  const normalized = normalizeRawContentPart(raw)
  return normalized ? [normalized] : []
}

function dedupeContentParts(parts: ContentPart[]): ContentPart[] {
  const deduped: ContentPart[] = []
  const seen = new Set<string>()
  parts.forEach((part) => {
    const key = partIdentity(part)
    if (seen.has(key)) return
    seen.add(key)
    deduped.push(part)
  })
  return deduped
}

function normalizeContentPartsValue(value: unknown, options: TextNormalizationOptions = {}): ContentPart[] {
  if (Array.isArray(value)) {
    const normalizedParts: ContentPart[] = []
    value.forEach((entry) => {
      normalizedParts.push(...normalizeContentEntry(entry, options))
    })
    return dedupeContentParts(normalizedParts)
  }

  return normalizeContentEntry(value, options)
}

function normalizeAttachmentParseResult(raw: unknown): AttachmentParseResult | null {
  if (!raw || typeof raw !== 'object') return null
  const item = raw as Record<string, unknown>
  const filename = asString(item.filename) || 'unknown'
  const statusRaw = asString(item.status) || 'completed'
  const status = statusRaw === 'skipped' || statusRaw === 'failed' || statusRaw === 'error'
    ? statusRaw
    : 'completed'
  const parsedText = typeof item.parsed_text === 'string' ? item.parsed_text : ''
  const charCount = typeof item.char_count === 'number' && item.char_count >= 0
    ? item.char_count
    : parsedText.length
  const attachmentIndex = typeof item.attachment_index === 'number' && item.attachment_index >= 0
    ? item.attachment_index
    : -1

  const normalized: AttachmentParseResult = {
    attachment_index: attachmentIndex,
    filename,
    status,
    parsed_text: parsedText,
    char_count: charCount,
    truncated: Boolean(item.truncated),
  }

  const url = asString(item.url)
  if (url) normalized.url = url

  const mime = asString(item.mime)
  if (mime) normalized.mime = mime

  const parser = asString(item.parser)
  if (parser) normalized.parser = parser

  const error = asString(item.error)
  if (error) normalized.error = error

  const pageCount = typeof item.page_count === 'number' && item.page_count >= 0 ? item.page_count : undefined
  if (typeof pageCount === 'number') normalized.page_count = pageCount

  const rawDocument = item.document || item.document_manifest
  if (rawDocument && typeof rawDocument === 'object') {
    normalized.document = rawDocument as DocumentManifest
    normalized.document_manifest = rawDocument as DocumentManifest
  }

  return normalized
}

function mergeAttachmentParseResults(
  primary: AttachmentParseResult[],
  secondary: AttachmentParseResult[]
): AttachmentParseResult[] {
  if (secondary.length === 0) return primary
  const merged = [...primary]
  const seen = new Set(primary.map((item) =>
    `${item.attachment_index}|${item.filename}|${item.status}|${item.url || ''}|${item.char_count}`
  ))

  secondary.forEach((item) => {
    const key = `${item.attachment_index}|${item.filename}|${item.status}|${item.url || ''}|${item.char_count}`
    if (seen.has(key)) return
    seen.add(key)
    merged.push(item)
  })
  return merged
}

function metadataAttachmentParseResults(metadata?: Record<string, unknown>): AttachmentParseResult[] {
  const fromSegments: AttachmentParseResult[] = []
  const rawSegments = Array.isArray((metadata as { user_input_segments?: unknown[] } | undefined)?.user_input_segments)
    ? ((metadata as { user_input_segments?: unknown[] }).user_input_segments || [])
    : []

  rawSegments.forEach((segmentRaw) => {
    if (!segmentRaw || typeof segmentRaw !== 'object') return
    const segment = segmentRaw as Record<string, unknown>
    if (asString(segment.type) !== 'attachment_parse_result') return
    const content = segment.content
    if (!Array.isArray(content)) return
    content.forEach((entryRaw) => {
      const normalized = normalizeAttachmentParseResult(entryRaw)
      if (normalized) fromSegments.push(normalized)
    })
  })

  const rawStandalone = Array.isArray((metadata as { attachment_parse_results?: unknown[] } | undefined)?.attachment_parse_results)
    ? ((metadata as { attachment_parse_results?: unknown[] }).attachment_parse_results || [])
    : []
  const fromStandalone = rawStandalone
    .map((entryRaw) => normalizeAttachmentParseResult(entryRaw))
    .filter((entry): entry is AttachmentParseResult => Boolean(entry))

  return mergeAttachmentParseResults(fromSegments, fromStandalone)
}

function metadataUserInputSegmentsToParts(
  metadata?: Record<string, unknown>,
  options: TextNormalizationOptions = {}
): ContentPart[] {
  const rawSegments = Array.isArray((metadata as { user_input_segments?: unknown[] } | undefined)?.user_input_segments)
    ? ((metadata as { user_input_segments?: unknown[] }).user_input_segments || [])
    : []

  const parsedParts: ContentPart[] = []
  rawSegments.forEach((segmentRaw) => {
    if (!segmentRaw || typeof segmentRaw !== 'object') return
    const segment = segmentRaw as Record<string, unknown>
    if (asString(segment.type) !== 'content') return
    const content = segment.content

    parsedParts.push(...normalizeContentPartsValue(content, options))
  })

  return parsedParts
}

function metadataAttachmentsToParts(metadata?: Record<string, unknown>): ContentPart[] {
  const rawAttachments = Array.isArray((metadata as { attachments?: unknown[] } | undefined)?.attachments)
    ? ((metadata as { attachments?: unknown[] }).attachments || [])
    : []

  return rawAttachments
    .map((raw): ContentPart | null => {
      if (!raw || typeof raw !== 'object') return null
      const attachment = raw as Record<string, unknown>
      const filename = asString(attachment.filename) || asString(attachment.file_name)
      const mime = asString(attachment.mime) || asString(attachment.mime_type)
      const explicitType = asString(attachment.type)
      const reference =
        asString(attachment.url) ||
        asString(attachment.file_url) ||
        asString(attachment.reference)
      const base64 =
        asString(attachment.content_base64) ||
        asString(attachment.base64) ||
        asString(attachment.data) ||
        asString(attachment.content)

      if (base64 && !isSanitizedMediaOmissionMarker(base64)) {
        return {
          type: 'inline_data',
          mime_type: mime || 'application/octet-stream',
          data: base64,
          filename,
          file_name: filename,
        }
      }

      const normalizedExplicitType =
        explicitType === 'image_url'
          ? 'image'
          : explicitType === 'audio_url'
            ? 'audio'
            : explicitType === 'video_url'
              ? 'video'
              : explicitType === 'file_url'
                ? 'file'
                : explicitType
      const kind = normalizedExplicitType || inferAttachmentKind(mime, filename, reference)
      if (kind === 'image' && reference) {
        return {
          type: 'image_url',
          image_url: { url: reference },
          filename,
          file_name: filename,
          mime_type: mime,
          reference,
        }
      }
      if (kind === 'audio' && reference) {
        return {
          type: 'audio',
          audio_url: reference,
          filename,
          file_name: filename,
          mime_type: mime,
          reference,
        }
      }
      if (kind === 'video' && reference) {
        return {
          type: 'video',
          video_url: reference,
          filename,
          file_name: filename,
          mime_type: mime,
          reference,
        }
      }
      // 이미지/오디오/비디오는 URL/데이터가 없으면 본문 렌더(inline_data)만 신뢰한다.
      // 그렇지 않으면 "Attachment N" 중복 칩이 생긴다.
      if (kind === 'image' || kind === 'audio' || kind === 'video') {
        return null
      }
      if (reference || filename || mime || explicitType) {
        return {
          type: 'file',
          file_url: reference,
          filename,
          file_name: filename,
          mime_type: mime,
          reference,
        }
      }
      return null
    })
    .filter((part): part is ContentPart => Boolean(part))
}

function resolvePartReference(part: ContentPart): string | undefined {
  const reference = part.file_url || part.url || part.reference || part.image_url?.url || part.audio_url || part.video_url
  return typeof reference === 'string' && reference.trim().length > 0 ? reference : undefined
}

function buildFilePartMatchKey(part: ContentPart): string | null {
  const reference = resolvePartReference(part)
  const filename = (part.filename || part.file_name || getFileNameFromPath(reference || null) || '').trim().toLowerCase()
  const mime = (part.mime_type || part.mime || inferMimeFromFilename(filename) || inferMimeFromReference(reference) || '').trim().toLowerCase()
  if (!filename && !mime) return null
  return `${filename}|${mime}`
}

function hydrateFilePartsWithAttachmentReferences(
  parts: ContentPart[],
  attachmentParts: ContentPart[]
): ContentPart[] {
  if (parts.length === 0 || attachmentParts.length === 0) return parts

  const referenceByKey = new Map<string, ContentPart>()
  attachmentParts.forEach((attachmentPart) => {
    const reference = resolvePartReference(attachmentPart)
    if (!reference) return
    const mime = attachmentPart.mime_type || attachmentPart.mime
    const filename = attachmentPart.filename || attachmentPart.file_name
    if (inferAttachmentKind(mime, filename, reference) !== 'file') return
    const key = buildFilePartMatchKey(attachmentPart)
    if (!key || referenceByKey.has(key)) return
    referenceByKey.set(key, attachmentPart)
  })

  if (referenceByKey.size === 0) return parts

  return parts.map((part) => {
    if (part.type !== 'file') return part
    if (resolvePartReference(part)) return part
    const key = buildFilePartMatchKey(part)
    const source = key ? referenceByKey.get(key) : undefined
    if (!source) return part

    const sourceReference = resolvePartReference(source)
    if (!sourceReference) return part

    return {
      ...part,
      file_url: source.file_url || sourceReference,
      reference: source.reference || sourceReference,
      ...(source.url ? { url: source.url } : {}),
      mime_type: part.mime_type || source.mime_type || source.mime,
      filename: part.filename || source.filename || source.file_name,
      file_name: part.file_name || source.file_name || source.filename,
    }
  })
}

function videoWindowPartSignature(part: ContentPart): string {
  const selection = resolveVideoWindowSelection(part)
  if (selection) {
    const modalities = [...selection.modalities].sort().join('+')
    return `${modalities}|${selection.startSeconds ?? ''}|${selection.endSeconds ?? ''}`
  }
  return 'video_window' in part ? 'window:empty' : ''
}

function filterRedundantFileParts(parts: ContentPart[]): ContentPart[] {
  if (parts.length <= 1) return parts

  const mediaRefs = new Set<string>()
  const mediaNames = new Set<string>()
  const inlineMediaSignatures = new Set<string>()
  const inlineMediaKinds = new Set<'image' | 'audio' | 'video' | 'file'>()

  parts.forEach((part) => {
    if (!part || typeof part !== 'object') return
    const mime = part.mime_type || part.mime
    const filenameRaw = part.filename || part.file_name || ''
    const filename = filenameRaw.toLowerCase()
    const ref = part.image_url?.url || part.audio_url || part.video_url || part.file_url || part.url || part.reference
    const kind = inferAttachmentKind(mime, filenameRaw, ref)
    if (kind === 'file') return
    // A perceived video selection is its own receipt: the same file sampled at
    // different windows must survive as separate parts instead of collapsing
    // into one full-file player.
    const windowSignature = videoWindowPartSignature(part)
    if (windowSignature) return
    if (part.type === 'inline_data' && (filename || mime)) {
      inlineMediaSignatures.add(`${kind}|${filename}|${mime || ''}`)
      inlineMediaKinds.add(kind)
    }
    if (typeof ref === 'string' && ref) mediaRefs.add(ref)
    if (filename || mime) mediaNames.add(`${filename}|${mime || ''}`)
  })

  return parts.filter((part) => {
    if (!part) return true

    const mime = part.mime_type || part.mime
    const filename = part.filename || part.file_name
    const normalizedFilename = (filename || '').toLowerCase()
    const ref = part.file_url || part.url || part.reference
    const mediaRef = part.image_url?.url || part.audio_url || part.video_url || ref
    const kind = inferAttachmentKind(mime, filename, mediaRef)
    const signature = `${kind}|${normalizedFilename}|${mime || ''}`

    if (videoWindowPartSignature(part)) {
      if (part.type !== 'file' && part.type !== 'video') return true
      if (inlineMediaKinds.has(kind) && inlineMediaSignatures.has(signature)) return false
      return true
    }

    if (part.type === 'image_url' || part.type === 'audio' || part.type === 'video') {
      if (inlineMediaKinds.has(kind)) return false
      if (inlineMediaSignatures.has(signature)) return false
      return true
    }

    if (part.type !== 'file') return true
    if (kind === 'file') return true

    if (inlineMediaKinds.has(kind)) return false
    if (inlineMediaSignatures.has(signature)) return false
    if (!ref) return false
    if (mediaRefs.has(ref)) return false
    if (mediaNames.has(`${normalizedFilename}|${mime || ''}`)) return false
    return true
  })
}

function resolveFileTypeLabel(mime?: string, filename?: string): string {
  const normalizedMime = (mime || '').toLowerCase()
  const extension = filename?.split('.').pop()?.toLowerCase() || ''
  if (normalizedMime === 'application/pdf' || extension === 'pdf') return 'PDF'
  if (normalizedMime.includes('wordprocessingml') || normalizedMime === 'application/msword' || extension === 'doc' || extension === 'docx') return extension === 'doc' ? 'DOC' : 'DOCX'
  if (normalizedMime.includes('spreadsheetml') || normalizedMime.includes('excel') || extension === 'xls' || extension === 'xlsx') return extension === 'xls' ? 'XLS' : 'XLSX'
  if (normalizedMime.includes('presentationml') || normalizedMime.includes('powerpoint') || extension === 'ppt' || extension === 'pptx') return extension === 'ppt' ? 'PPT' : 'PPTX'
  if (normalizedMime.includes('csv') || extension === 'csv') return 'CSV'
  if (normalizedMime.includes('json') || extension === 'json') return 'JSON'
  if (normalizedMime.includes('markdown') || extension === 'md' || extension === 'markdown') return 'MD'
  if (normalizedMime.startsWith('text/') || extension === 'txt') return 'TXT'
  if (extension && extension.length <= 5) return extension.toUpperCase()
  if (normalizedMime) return normalizedMime.split('/').pop()?.split('+').pop()?.toUpperCase() || 'FILE'
  return 'FILE'
}

function renderFileChip(part: ContentPart, idx: number): ReactNode {
  const mime = part.mime_type || part.mime
  const filename = part.filename || part.file_name
  const href = part.file_url || part.url || part.reference
  const resolvedHref = resolveMediaUrl(href)
  if (isMediaMime(mime) || inferAttachmentKind(mime, filename, href) !== 'file') return null

  const hrefFilename = href ? href.split('/').pop()?.split('?')[0] : undefined
  const label = part.filename || part.file_name || hrefFilename || 'Attachment'
  if (label === 'Attachment' && !href && !mime) return null
  const documentType = inferPreviewableDocumentType(mime, filename, href)
  if (documentType && (resolvedHref || href)) {
    return (
      <DocumentCard
        key={`document-${idx}`}
        url={resolvedHref || href || ''}
        fileName={label}
        mimeType={mime || inferMimeFromFilename(label) || inferMimeFromReference(href)}
        className="my-0 max-w-[360px]"
      />
    )
  }

  const typeLabel = resolveFileTypeLabel(mime, label)
  const title = mime ? `${label} · ${mime}` : label
  const chip = (
    <span className="chat-message-file-attachment__surface" title={title}>
      <span className="chat-message-file-attachment__icon" aria-hidden="true">
        <Paperclip size={13} />
      </span>
      <span className="chat-message-file-attachment__name">{label}</span>
      <span className="chat-message-file-attachment__type">{typeLabel}</span>
    </span>
  )

  if (!href) {
    return (
      <span key={`file-${idx}`} className="chat-message-file-attachment">
        {chip}
      </span>
    )
  }
  return (
    <a
      key={`file-${idx}`}
      href={resolvedHref || href}
      target="_blank"
      rel="noreferrer"
      className="chat-message-file-attachment chat-message-file-attachment--link"
      title={title}
    >
      {chip}
    </a>
  )
}

function getAttachmentDocumentManifest(item: AttachmentParseResult): DocumentManifest | undefined {
  const manifest = item.document || item.document_manifest
  return manifest && typeof manifest === 'object' ? manifest : undefined
}

function renderDocumentManifestSummary(item: AttachmentParseResult, t: UseTranslationReturn['t']): ReactNode {
  const manifest = getAttachmentDocumentManifest(item)
  if (!manifest) return null
  const pageCount = typeof manifest.page_count === 'number' && manifest.page_count >= 0
    ? manifest.page_count
    : item.page_count
  const pages = Array.isArray(manifest.pages) ? manifest.pages : []
  const citationCount = Array.isArray(manifest.citation_map) ? manifest.citation_map.length : 0
  const visualStatus = asString(manifest.visual_status)
  const originalFile = manifest.original_file && typeof manifest.original_file === 'object'
    ? (manifest.original_file as Record<string, unknown>)
    : undefined
  const originalRef = asString(originalFile?.url) || asString(originalFile?.reference)
  const visualPages = pages.filter((page) => page?.visual && typeof page.visual === 'object').length

  return (
    <div className="mt-2 rounded-md border border-ide-border/40 p-2 text-[11px] text-ide-muted">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-ide-text">
        <span className="font-medium">{t('chat.message.documentManifest')}</span>
        {typeof pageCount === 'number' ? <span>{t('chat.message.pageCount', { count: pageCount.toLocaleString() })}</span> : null}
        {visualStatus ? <span>{t('chat.message.visualStatus', { status: visualStatus })}</span> : null}
        {visualPages > 0 ? <span>{t('chat.message.visualReferences', { count: visualPages.toLocaleString() })}</span> : null}
        {citationCount > 0 ? <span>{t('chat.message.citationCount', { count: citationCount.toLocaleString() })}</span> : null}
      </div>
      {originalRef ? (
        <a
          href={resolveMediaUrl(originalRef) || originalRef}
          target="_blank"
          rel="noreferrer"
          className="mt-1 block truncate hover:underline"
          title={originalRef}
        >
          {t('chat.message.original', { reference: originalRef })}
        </a>
      ) : null}
      {pages.length > 0 ? (
        <div className="mt-1 truncate">
          {t('chat.message.firstPage')} {(pages[0]?.text || '').slice(0, 90)}{(pages[0]?.text || '').length > 90 ? '…' : ''}
        </div>
      ) : null}
    </div>
  )
}

function renderAttachmentParseResultCard(item: AttachmentParseResult, idx: number, t: UseTranslationReturn['t']): ReactNode {
  const isEmptySuccessfulImageLike =
    item.status === 'completed' &&
    (!item.parsed_text || item.parsed_text.trim().length === 0) &&
    item.char_count === 0 &&
    (!item.parser || item.parser === 'multimodal_image')
  if (isEmptySuccessfulImageLike) return null

  const failureText =
    item.status === 'failed' || item.status === 'error'
      ? (item.error || asString(item.document?.error))
      : ''
  const statusLabel =
    item.status === 'completed'
      ? t('chat.message.completed')
      : item.status === 'skipped'
        ? t('chat.message.skipped')
        : item.status === 'failed'
          ? t('chat.message.failed')
          : t('common.error')
  const statusClass =
    item.status === 'completed'
      ? 'text-emerald-300'
      : item.status === 'skipped'
        ? 'text-amber-300'
        : 'text-rose-300'

  const parsedText = item.parsed_text?.trim().length ? item.parsed_text : t('chat.message.noContent')
  const summary = item.parsed_text?.trim().length
    ? item.parsed_text.slice(0, 140)
    : failureText

  return (
    <div
      key={`attachment-parse-${idx}-${item.attachment_index}`}
      className="rounded-lg border border-ide-border/60 bg-ide-panel px-2.5 py-2"
    >
      <div className="text-xs text-ide-text flex items-center gap-2">
        <span className="truncate max-w-[220px]">{item.filename}</span>
        <span className={statusClass}>{statusLabel}</span>
        <span className="text-ide-muted">{t('chat.message.characterCount', { count: item.char_count.toLocaleString() })}</span>
        {typeof item.page_count === 'number' ? (
          <span className="text-ide-muted">{t('chat.message.pageCount', { count: item.page_count.toLocaleString() })}</span>
        ) : null}
      </div>
      {item.url ? (
        <a
          href={resolveMediaUrl(item.url) || item.url}
          target="_blank"
          rel="noreferrer"
          className="mt-2 block text-[11px] truncate hover:underline"
          title={item.url}
        >
          {item.url}
        </a>
      ) : null}
      {item.parser ? (
        <div className="mt-1 text-[11px] text-ide-muted">
          {t('chat.message.parser', { parser: item.parser })}{item.truncated ? t('chat.message.truncatedSuffix') : ''}
        </div>
      ) : item.truncated ? (
        <div className="mt-1 text-[11px] text-ide-muted">{t('chat.message.truncated')}</div>
      ) : null}
      {renderDocumentManifestSummary(item, t)}
      {summary ? (
        <div className="mt-1 text-[11px] text-ide-muted">
          {summary}{item.parsed_text.length > 140 ? '…' : ''}
        </div>
      ) : null}
      <pre className="mt-2 text-[11px] whitespace-pre-wrap break-all max-h-60 overflow-auto rounded bg-ide-bg border border-ide-border/40 p-2 text-ide-text">
        {parsedText}
      </pre>
    </div>
  )
}

function actorKindLabel(kind: MessageActorKind | undefined): string {
  if (kind === 'resident_ai') return 'Resident AI'
  if (kind === 'external_user') return 'External User'
  if (kind === 'worker_fact') return 'Worker Result'
  if (kind === 'tool_result') return 'Tool Result'
  return 'Owner User'
}

function shortenActorId(actorId: string | undefined): string | null {
  if (!actorId) return null
  if (actorId.length <= 12) return actorId
  return `${actorId.slice(0, 8)}…`
}

function renderContentPart(
  part: ContentPart,
  idx: number,
  options: { renderTextAsMarkdown?: boolean; deferCodeHighlighting?: boolean; manualCodeHighlighting?: boolean; deriveMediaFromText?: boolean; streaming?: boolean } = {}
) {
  if (!part || typeof part !== 'object') return null

  if (part.type === 'text' && part.text) {
    const normalizedTextParts = normalizeTextToContentParts(part.text, {
      deriveMediaFromText: options.deriveMediaFromText,
    })
    const hasDerivedMediaParts = normalizedTextParts.some((candidate) => candidate.type !== 'text')

    if (hasDerivedMediaParts) {
      return (
        <div key={`text-media-${idx}`} className="space-y-2 max-w-full min-w-0">
          {normalizedTextParts.map((candidate, candidateIndex) => (
            <Fragment key={`text-media-${idx}-${candidateIndex}`}>
              {renderContentPart(candidate, (idx * 1000) + candidateIndex, options)}
            </Fragment>
          ))}
        </div>
      )
    }

    if (options.renderTextAsMarkdown) {
      return (
        <MarkdownRenderer
          key={`text-${idx}`}
          content={part.text}
          className="text-sm"
          deferCodeHighlighting={Boolean(options.deferCodeHighlighting)}
          manualCodeHighlighting={Boolean(options.manualCodeHighlighting)}
          streaming={Boolean(options.streaming)}
        />
      )
    }

    return (
      <div key={`text-${idx}`} className="text-sm text-ide-text whitespace-pre-wrap break-words [overflow-wrap:anywhere]">
        {part.text}
      </div>
    )
  }

  const mimeType = part.mime_type || part.mime
  const filename = part.filename || part.file_name
  const fallbackUrl = part.file_url || part.url || part.reference
  const resolvedFallbackUrl = resolveMediaUrl(fallbackUrl)
  const resolvedInlineMime =
    part.type === 'inline_data'
      ? (mimeType || inferMimeFromFilename(filename) || inferMimeFromReference(fallbackUrl))
      : mimeType
  const inlineData =
    part.data || part.content_base64 || part.base64 || part.content
  const inlineDocumentType = part.type === 'inline_data'
    ? inferPreviewableDocumentType(resolvedInlineMime, filename, fallbackUrl)
    : null

  if (part.type === 'inline_data' && resolvedInlineMime?.startsWith('image/')) {
    const dataUrl = buildDataUrl(
      resolvedInlineMime,
      inlineData
    )
    if (!dataUrl) return null
    return (
      <ImageCard
        key={`img-${idx}`}
        url={dataUrl}
        fileName={filename}
        mimeType={resolvedInlineMime}
        surfaceAction="preview"
        className="my-0"
        surfaceClassName="max-w-[200px]"
        mediaClassName="block h-auto max-w-full max-h-[150px] rounded-lg object-cover"
      />
    )
  }

  if (part.type === 'inline_data' && resolvedInlineMime?.startsWith('audio/')) {
    const dataUrl = buildDataUrl(
      resolvedInlineMime,
      inlineData
    )
    if (!dataUrl) return renderFileChip(part, idx)
    return (
      <AudioCard
        key={`audio-${idx}`}
        url={dataUrl}
        fileName={filename}
        mimeType={resolvedInlineMime}
        className="my-0 max-w-[280px]"
      />
    )
  }

  if (part.type === 'inline_data' && resolvedInlineMime?.startsWith('video/')) {
    const dataUrl = buildDataUrl(
      resolvedInlineMime,
      inlineData
    )
    if (!dataUrl) return renderFileChip(part, idx)
    return (
      <VideoCard
        key={`video-${idx}`}
        url={dataUrl}
        fileName={filename}
        mimeType={resolvedInlineMime}
        className="my-0"
        surfaceClassName="max-w-[320px]"
        mediaClassName="block h-auto max-w-full max-h-[240px] rounded-lg border border-ide-border/40"
      />
    )
  }

  if (part.type === 'inline_data' && inlineDocumentType) {
    const dataUrl = resolvedInlineMime ? buildDataUrl(resolvedInlineMime, inlineData) : null
    if (dataUrl) {
      return (
        <DocumentCard
          key={`document-inline-${idx}`}
          url={dataUrl}
          fileName={filename || `attachment-${idx + 1}`}
          mimeType={resolvedInlineMime}
          className="my-0 max-w-[360px]"
        />
      )
    }
  }

  if (part.type === 'inline_data') {
    const patchedInlinePart =
      resolvedInlineMime && !mimeType
        ? { ...part, mime_type: resolvedInlineMime }
        : part
    return renderFileChip(patchedInlinePart, idx)
  }

  if (part.type === 'image_url' && part.image_url?.url) {
    const resolvedImageUrl = resolveMediaUrl(part.image_url.url)
    if (!resolvedImageUrl) return null
    return (
      <ImageCard
        key={`img-url-${idx}`}
        url={resolvedImageUrl}
        fileName={filename}
        mimeType={mimeType}
        surfaceAction="preview"
        className="my-0"
        surfaceClassName="max-w-[320px]"
        mediaClassName="block h-auto max-w-full max-h-[320px] rounded-lg object-contain border border-ide-border/40"
      />
    )
  }

  if (part.type === 'audio' && part.audio_url) {
    const resolvedAudioUrl = resolveMediaUrl(part.audio_url)
    if (!resolvedAudioUrl) return null
    return (
      <AudioCard
        key={`audio-url-${idx}`}
        url={resolvedAudioUrl}
        fileName={filename}
        mimeType={mimeType || 'audio/*'}
        className="my-0 max-w-[280px]"
      />
    )
  }

  const videoWindowSelection = resolveVideoWindowSelection(part)
  if (videoWindowSelection && (part.type === 'file' || part.type === 'video')) {
    const windowReference = resolvePartReference(part)
    const windowUrl = resolveMediaUrl(windowReference) || windowReference
    if (windowUrl) {
      return (
        <VideoWindowReceipt
          key={`video-window-${idx}`}
          url={windowUrl}
          videoWindow={videoWindowSelection}
          fileName={filename}
          className="max-w-full"
        />
      )
    }
  }

  // Metadata-only perceive results carry an empty selection and no sampled
  // part: the original must not be mounted as a whole-file player.
  if (isMetadataOnlyVideoWindowRecord(part) && (part.type === 'file' || part.type === 'video')) {
    return null
  }

  if (part.type === 'video' && part.video_url) {
    const resolvedVideoUrl = resolveMediaUrl(part.video_url)
    if (!resolvedVideoUrl) return null
    return (
      <VideoCard
        key={`video-url-${idx}`}
        url={resolvedVideoUrl}
        fileName={filename}
        mimeType={mimeType || 'video/*'}
        className="my-0"
        surfaceClassName="max-w-[320px]"
        mediaClassName="block h-auto max-w-full max-h-[240px] rounded-lg border border-ide-border/40"
      />
    )
  }

  if (part.type === 'youtube') {
    const videoId = part.video_id || classifyUrl(part.url || part.reference).videoId
    if (!videoId) return null
    return (
      <YouTubeEmbed
        key={`youtube-${idx}`}
        videoId={videoId}
        className="my-0 w-[min(360px,72vw)] max-w-full"
      />
    )
  }

  const fallbackKind = inferAttachmentKind(mimeType, filename, fallbackUrl)
  if (part.type === 'file' && fallbackKind === 'image' && fallbackUrl) {
    return (
      <ImageCard
        key={`img-file-${idx}`}
        url={resolvedFallbackUrl || fallbackUrl}
        fileName={filename}
        mimeType={mimeType}
        surfaceAction="preview"
        className="my-0"
        surfaceClassName="max-w-[320px]"
        mediaClassName="block h-auto max-w-full max-h-[320px] rounded-lg object-contain border border-ide-border/40"
      />
    )
  }

  if (part.type === 'file' && fallbackKind === 'audio' && fallbackUrl) {
    return (
      <AudioCard
        key={`audio-file-${idx}`}
        url={resolvedFallbackUrl || fallbackUrl}
        fileName={filename}
        mimeType={mimeType || inferMimeFromFilename(filename) || inferMimeFromReference(fallbackUrl) || 'audio/*'}
        className="my-0 max-w-[280px]"
      />
    )
  }

  if (part.type === 'file' && fallbackKind === 'video' && fallbackUrl) {
    return (
      <VideoCard
        key={`video-file-${idx}`}
        url={resolvedFallbackUrl || fallbackUrl}
        fileName={filename}
        mimeType={mimeType || inferMimeFromFilename(filename) || inferMimeFromReference(fallbackUrl) || 'video/*'}
        className="my-0"
        surfaceClassName="max-w-[320px]"
        mediaClassName="block h-auto max-w-full max-h-[240px] rounded-lg border border-ide-border/40"
      />
    )
  }

  if (part.type === 'file') {
    return renderFileChip(part, idx)
  }

  if (isMediaMime(mimeType)) {
    return null
  }

  if (fallbackUrl || filename || mimeType) {
    return renderFileChip(part, idx)
  }

  return null
}

interface UserImageTileButtonProps {
  tile: CompactUserImageTile
  onPreview: (tile: CompactUserImageTile) => void
}

function UserImageTileButton({ tile, onPreview }: UserImageTileButtonProps) {
  const { t } = useTranslation()
  const [loadFailed, setLoadFailed] = useState(false)
  const previewTitle = tile.fileName || tile.alt

  return (
    <button
      key={tile.key}
      type="button"
      onClick={() => onPreview(tile)}
      className="group relative aspect-square overflow-hidden rounded-[1.35rem] border border-ide-border/40 shadow-[0_10px_24px_-16px_rgba(15,23,42,0.55)] transition-[transform,border-color,box-shadow] duration-150 hover:-translate-y-[1px] hover:border-ide-border/70 hover:shadow-[0_16px_30px_-18px_rgba(15,23,42,0.62)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/40"
      aria-label={t('chat.message.openPreview', { name: tile.alt })}
      title={previewTitle}
    >
      {loadFailed ? (
        <span className="flex h-full w-full flex-col items-center justify-center gap-1.5 p-3 text-center text-[11px] text-ide-muted">
          <Paperclip size={16} className="" />
          <span className="font-medium">{t('chat.message.imageUnavailable')}</span>
          <span className="max-w-full truncate">{tile.fileName || t('chat.message.attachmentReference')}</span>
        </span>
      ) : (
        <img
          src={tile.url}
          alt={tile.alt}
          loading="lazy"
          className="h-full w-full object-cover"
          onError={() => setLoadFailed(true)}
        />
      )}
      <span aria-hidden="true" className="pointer-events-none absolute inset-0 bg-gradient-to-b from-transparent via-transparent to-black/18 opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-visible:opacity-100" />
    </button>
  )
}

function resolveCompactUserImageTile(part: ContentPart, idx: number): CompactUserImageTile | null {
  if (!part || typeof part !== 'object') return null

  const explicitMimeType = part.mime_type || part.mime
  const filename = part.filename || part.file_name || undefined
  const fallbackUrl = part.file_url || part.url || part.reference
  const resolvedFallbackUrl = resolveMediaUrl(fallbackUrl)
  const resolvedInlineMime = part.type === 'inline_data'
    ? (explicitMimeType || inferMimeFromFilename(filename) || inferMimeFromReference(fallbackUrl))
    : explicitMimeType
  const inlineData = part.data || part.content_base64 || part.base64 || part.content

  if (part.type === 'inline_data' && resolvedInlineMime?.startsWith('image/')) {
    const dataUrl = buildDataUrl(resolvedInlineMime, inlineData)
    if (!dataUrl) return null
    return {
      key: `user-image-inline-${idx}`,
      url: dataUrl,
      alt: filename || `User image ${idx + 1}`,
      fileName: filename,
      mimeType: resolvedInlineMime,
    }
  }

  if (part.type === 'image_url' && part.image_url?.url) {
    const resolvedImageUrl = resolveMediaUrl(part.image_url.url)
    if (!resolvedImageUrl) return null
    const inferredFileName = filename || getFileNameFromPath(resolvedImageUrl) || undefined
    return {
      key: `user-image-url-${idx}`,
      url: resolvedImageUrl,
      alt: inferredFileName || `User image ${idx + 1}`,
      fileName: inferredFileName,
      mimeType: explicitMimeType || inferMimeFromReference(resolvedImageUrl),
    }
  }

  const fallbackKind = inferAttachmentKind(explicitMimeType, filename, fallbackUrl)
  if (fallbackKind === 'image' && fallbackUrl) {
    const resolvedUrl = resolvedFallbackUrl || fallbackUrl
    const inferredFileName = filename || getFileNameFromPath(resolvedUrl) || undefined
    return {
      key: `user-image-file-${idx}`,
      url: resolvedUrl,
      alt: inferredFileName || `User image ${idx + 1}`,
      fileName: inferredFileName,
      mimeType: explicitMimeType || inferMimeFromFilename(inferredFileName) || inferMimeFromReference(resolvedUrl),
    }
  }

  return null
}

/** ChatMessage props */
export interface ChatMessageProps {
  message: ChatMessageData
  onUpdate?: (messageId: string, content: string) => void
  /** @deprecated Use onDeleteMessage so message-only deletion is never confused with turn deletion. */
  onDelete?: (messageId: string) => void
  onDeleteMessage?: (messageId: string) => void
  onDeleteTurn?: (messageId: string) => void
  deleteBlocked?: boolean
  deletePending?: boolean
  deleteTurnPending?: boolean
  aiProfileImage?: string
  currentAIId?: string
  userProfileImage?: string
  aiProfileImagesById?: Record<string, string>
  aiNamesById?: Record<string, string>
  onOpenAIProfile?: (aiInstanceId?: string | null) => void
  onInlineHitlDecision?: HITLDecisionHandler
  compact?: boolean
  sessionId?: string | null
  /** Debug mode - false면 사용자 친화적 UI (꾸며진 블럭만 표시) */
  debugMode?: boolean
  /** Assistant execution segments stay in source order; adjacent tool/detail runs may collapse as Trace. */
  executionPresentationMode?: AssistantExecutionPresentationMode
}

/**
 * 채팅 메시지 컴포넌트
 */
function ChatMessage({
  message,
  onUpdate,
  onDelete,
  onDeleteMessage,
  onDeleteTurn,
  deleteBlocked,
  deletePending,
  deleteTurnPending,
  aiProfileImage,
  currentAIId: currentAIIdOverride,
  userProfileImage,
  aiProfileImagesById,
  aiNamesById,
  onOpenAIProfile,
  onInlineHitlDecision,
  compact = false,
  sessionId,
  debugMode = false,
  executionPresentationMode = 'trace',
}: ChatMessageProps) {
  const { t, locale } = useTranslation()
  const openAIInstanceEditor = useStore((state) => (state as any).openAIInstanceEditor as ((aiInstanceId?: string | null) => void) | undefined)
  const openAIProfile = onOpenAIProfile || openAIInstanceEditor
  const storeCurrentAIId = useStore((state) => ((state as any).currentAI?.ai_instance_id as string | undefined))
  const storeCurrentAIName = useStore((state) => ((state as any).currentAI?.name as string | undefined))
  const currentAIId = currentAIIdOverride || storeCurrentAIId
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const openEmbeddedPreview = useCallback((descriptor: ReturnType<typeof resolveEmbeddedMediaPreview>) => {
    if (!descriptor) return null
    const viewportScope = resolveViewportScopeForOpen()
    const store = useStore.getState() as {
      createViewportInstance?: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
      activateViewport?: (instanceId: string) => void
      viewportPanelOpen?: boolean
      toggleViewportPanel?: () => void
    }
    const scopedInitialState = applyViewportScopeState(descriptor.initialState, viewportScope ?? null)
    const instanceId = store.createViewportInstance?.('preview', scopedInitialState, descriptor.title) || null
    if (instanceId && typeof store.activateViewport === 'function') {
      store.activateViewport(instanceId)
    }
    if (!viewportScope && store.viewportPanelOpen === false && typeof store.toggleViewportPanel === 'function') {
      store.toggleViewportPanel()
    }
    return instanceId
  }, [resolveViewportScopeForOpen])
  const projectedMessageMetadata = useMemo(() => {
    const metadata = message.metadata
    const ingressActorKind = extractMessageIdentity(metadata).actor?.kind
    if (
      !metadata
      || message.role !== 'assistant'
      || ingressActorKind !== 'worker_fact'
    ) {
      return metadata
    }
    const { actor: _ingressActor, ...rest } = metadata
    return rest
  }, [message.metadata, message.role])
  const messageIdentity = useMemo(
    () => extractMessageIdentity(projectedMessageMetadata),
    [projectedMessageMetadata]
  )
  const messageActor = messageIdentity.actor
  const actorKind = messageActor?.kind
  const isNonOwnerUserActor = Boolean(actorKind && actorKind !== 'owner_user')
  const isUser = message.role === 'user'
  const actorInputPresentation = useMemo(() => resolveActorInputPresentation({
    role: message.role,
    content: message.content,
    metadata: message.metadata,
    actor: messageActor,
    currentAIId,
    currentAIName: storeCurrentAIName,
    currentAIProfileImage: aiProfileImage,
    aiNamesById,
    aiProfileImagesById,
    toRenderableProfileImageUrl,
  }), [
    aiNamesById,
    aiProfileImage,
    aiProfileImagesById,
    currentAIId,
    message.content,
    message.metadata,
    message.role,
    messageActor,
    storeCurrentAIName,
  ])
  const isMinimalActorInput = Boolean(actorInputPresentation)
  const pendingInputState =
    message.pendingInputState === 'submitting' ||
      message.pendingInputState === 'accepted' || message.pendingInputState === 'queued' ||
      message.pendingInputState === 'not_applied' || message.pendingInputState === 'unsettled'
      ? message.pendingInputState
      : null
  const hasLongInputAsset = useMemo(
    () => hasLongInputAssetMetadata(message.metadata),
    [message.metadata],
  )
  const parsedLongInputMessage = useMemo(
    () => (hasLongInputAsset ? parseLongInputMessage(message.content, message.metadata) : null),
    [hasLongInputAsset, message.content, message.metadata],
  )
  const hasExecutionBoundOwnerInputAttestation = Boolean(
    message.metadata?.owner_input_attestation
    && typeof message.metadata.owner_input_attestation === 'object'
    && !Array.isArray(message.metadata.owner_input_attestation)
  )
  const canReviseLongInput = Boolean(
    isUser
    && parsedLongInputMessage
    && !hasExecutionBoundOwnerInputAttestation
    && message.message_id
    && onUpdate
  )
  const formattedTimestamp = useMemo(
    () => new Date(message.timestamp).toLocaleTimeString(),
    [message.timestamp]
  )

  const renderableAIProfileImage = useMemo(
    () => toRenderableProfileImageUrl(aiProfileImage),
    [aiProfileImage]
  )
  const renderableUserProfileImage = useMemo(
    () => toRenderableProfileImageUrl(userProfileImage),
    [userProfileImage]
  )
  const actorAIProfileImage = useMemo(() => {
    if (actorKind !== 'resident_ai') return null
    const actorId = messageActor?.id?.trim()
    if (!actorId) return null
    const mapped = aiProfileImagesById?.[actorId]
    return toRenderableProfileImageUrl(mapped || undefined)
  }, [actorKind, messageActor?.id, aiProfileImagesById])
  const explicitActorAIId = actorKind === 'resident_ai' ? messageActor?.id?.trim() : ''
  const resolvedAIAvatarImage = actorKind === 'resident_ai'
    ? actorAIProfileImage || (!explicitActorAIId || explicitActorAIId === currentAIId ? renderableAIProfileImage : null)
    : !actorKind
      ? renderableAIProfileImage
      : null
  const shouldRenderResidentAIIdentityAvatar = actorKind !== 'resident_ai'
    || !explicitActorAIId
    || explicitActorAIId === currentAIId
    || Boolean(actorAIProfileImage)
  const actorDisplayName = useMemo(() => {
    if (messageActor?.name) return messageActor.name
    if (actorKind === 'resident_ai') {
      const actorId = messageActor?.id?.trim()
      if (actorId && aiNamesById?.[actorId]) return aiNamesById[actorId]
      if (!actorId || actorId === currentAIId) {
        if (currentAIId && aiNamesById?.[currentAIId]) return aiNamesById[currentAIId]
        if (typeof storeCurrentAIName === 'string' && storeCurrentAIName.trim().length > 0) return storeCurrentAIName.trim()
      }
      return 'AI'
    }
    if (actorKind === 'external_user') return 'External User'
    if (actorKind === 'worker_fact') return 'Worker Result'
    if (actorKind === 'tool_result') return 'Tool Result'
    if (!isUser) {
      if (currentAIId && aiNamesById?.[currentAIId]) return aiNamesById[currentAIId]
      if (typeof storeCurrentAIName === 'string' && storeCurrentAIName.trim().length > 0) return storeCurrentAIName.trim()
    }
    return 'AI'
  }, [messageActor?.name, messageActor?.id, actorKind, aiNamesById, currentAIId, isUser, storeCurrentAIName])
  const showActorBanner = Boolean(
    messageActor
      ? actorKind !== 'owner_user'
      : !isUser && (currentAIId || resolvedAIAvatarImage || renderableAIProfileImage)
  )
  const actorIdShort = useMemo(() => shortenActorId(messageActor?.id), [messageActor?.id])
  const assistantActorMetaLabel = useMemo(() => {
    if (actorKind === 'external_user' || actorKind === 'worker_fact' || actorKind === 'tool_result') {
      return actorKindLabel(actorKind)
    }
    return null
  }, [actorKind])
  const actorBannerTitle = useMemo(() => {
    if (!showActorBanner) return undefined
    const details = [
      actorKind ? actorKindLabel(actorKind) : (!isUser ? 'Resident AI' : null),
      messageActor?.id?.trim() || currentAIId || null,
    ].filter((value): value is string => Boolean(value))
    return details.length > 0 ? details.join(' • ') : undefined
  }, [showActorBanner, actorKind, currentAIId, isUser, messageActor?.id])
  const renderActorBanner = useCallback((): ReactNode => {
    if (!showActorBanner) return null
    return (
      <div
        className="chat-message-actor-banner chat-message-actor-banner--assistant flex max-w-full min-w-0 items-center gap-1.5 text-[11px] leading-none text-ide-muted"
        title={actorBannerTitle}
      >
        <span className="max-w-[220px] truncate text-[12px] font-medium">{actorDisplayName}</span>
        {assistantActorMetaLabel ? (
          <>
            <span aria-hidden="true" className="">•</span>
            <span className="truncate text-ide-muted">{assistantActorMetaLabel}</span>
          </>
        ) : null}
      </div>
    )
  }, [showActorBanner, actorBannerTitle, actorDisplayName, assistantActorMetaLabel])
  const renderUserActorTag = useCallback((): ReactNode => {
    if (!isUser || !showActorBanner) return null
    return (
      <div className="chat-message-actor-tag inline-flex max-w-full items-center gap-1.5 rounded-full border border-ide-border/60 bg-ide-panel px-2 py-0.5 text-[11px]">
        <span className="truncate font-medium max-w-[180px]">{actorDisplayName}</span>
        <span className="">{actorKindLabel(actorKind)}</span>
        {actorIdShort ? <span className="">id:{actorIdShort}</span> : null}
      </div>
    )
  }, [isUser, showActorBanner, actorDisplayName, actorKind, actorIdShort])

  const renderUserPendingState = useCallback((): ReactNode => {
    if (!isUser || !pendingInputState) return null
    const label = pendingInputState === 'not_applied'
      ? t('chat.message.steeringNotApplied')
      : pendingInputState === 'unsettled'
        ? t('chat.message.steeringUnsettled')
        : pendingInputState === 'submitting'
          ? t('chat.message.steeringSubmitting')
          : pendingInputState === 'queued' ? 'Queued' : 'Pending'
    const showsSpinner =
      pendingInputState === 'accepted' || pendingInputState === 'submitting'
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-ide-border/60 bg-ide-panel px-2 py-0.5 text-[11px]">
        {showsSpinner && (
          <Loader2 size={11} className="animate-spin" />
        )}
        <span>{label}</span>
      </span>
    )
  }, [isUser, pendingInputState, t])

  const renderSteeringAnnotations = () => message.steeringAnnotations?.map((attempt) => (
    <div key={attempt.input_injection_id} className="min-w-0 space-y-1 px-2 py-1 text-xs">
      <p className="whitespace-pre-wrap break-words">{attempt.text}</p>
      <p className="text-ide-text-secondary">{t('chat.message.steeringNotApplied')}</p>
    </div>
  ))
  const assistantSettingsTargetId = useMemo(() => {
    const actorAIId = messageActor?.id?.trim()
    if (actorKind === 'resident_ai' && actorAIId) return actorAIId
    if (!actorKind) return currentAIId || null
    return null
  }, [actorKind, currentAIId, messageActor?.id])

  const canOpenAssistantSettings = Boolean(
    openAIProfile &&
    actorKind !== 'external_user' &&
    assistantSettingsTargetId
  )

  const handleAssistantAvatarClick = useCallback(() => {
    if (!openAIProfile || !assistantSettingsTargetId) return
    openAIProfile(assistantSettingsTargetId)
  }, [assistantSettingsTargetId, openAIProfile])

  // 아바타 렌더링
  const renderAssistantAvatar = useCallback(() => {
    const isSystemResultActor = actorKind === 'worker_fact' || actorKind === 'tool_result'
    const baseAvatar = actorKind === 'external_user' ? (
      <Avatar
        alt={actorDisplayName}
        fallback={<User size={16} className="text-ide-accent" />}
        containerClassName="bg-ide-accent/10"
      />
    ) : isSystemResultActor ? (
      <Avatar
        alt={actorDisplayName}
        fallback={<Sparkles size={16} className="text-ide-muted" />}
        containerClassName="bg-ide-panel"
      />
    ) : actorKind === 'resident_ai' && !shouldRenderResidentAIIdentityAvatar ? (
      <Avatar
        alt={actorDisplayName}
        fallback={<Sparkles size={16} className="text-ide-accent" />}
        containerClassName="bg-ide-accent/10"
      />
    ) : (
      <AIIdentityAvatar
        aiInstanceId={assistantSettingsTargetId}
        profileImageUrl={resolvedAIAvatarImage}
        alt={actorDisplayName}
        size="sm"
        state={message.isStreaming ? 'streaming' : 'idle'}
      />
    )

    if (!canOpenAssistantSettings) {
      return baseAvatar
    }

    return (
      <button
        type="button"
        onClick={handleAssistantAvatarClick}
        className="nodrag nopan inline-flex rounded-full transition-transform hover:scale-[1.03] focus-visible:outline-none focus-visible:ring-2"
        title={t('chat.message.openAiSettings')}
        aria-label={t('chat.message.openNamedAiSettings', { name: actorDisplayName })}
      >
        {baseAvatar}
      </button>
    )
  }, [t, actorKind, actorDisplayName, assistantSettingsTargetId, canOpenAssistantSettings, handleAssistantAvatarClick, message.isStreaming, resolvedAIAvatarImage, shouldRenderResidentAIIdentityAvatar])

  const renderUserAvatar = useCallback(() => {
    if (isNonOwnerUserActor) {
      if (actorKind === 'resident_ai') {
        if (!shouldRenderResidentAIIdentityAvatar) {
          return (
            <Avatar
              alt={actorDisplayName}
              fallback={<Sparkles size={16} className="text-ide-accent" />}
              containerClassName="bg-ide-accent/10"
            />
          )
        }
        return (
          <AIIdentityAvatar
            aiInstanceId={explicitActorAIId || currentAIId}
            profileImageUrl={resolvedAIAvatarImage}
            alt={actorDisplayName}
            size="sm"
            state={message.isStreaming ? 'streaming' : 'idle'}
          />
        )
      }
      return (
        <Avatar
          alt={actorDisplayName}
          fallback={<User size={16} className="text-ide-accent" />}
          containerClassName="bg-ide-accent/10"
        />
      )
    }

    return (
      <Avatar
        src={renderableUserProfileImage || undefined}
        alt="User"
        fallback={<User size={16} className="text-ide-accent" />}
        containerClassName="bg-ide-accent/10"
      />
    )
  }, [isNonOwnerUserActor, actorKind, actorDisplayName, currentAIId, explicitActorAIId, message.isStreaming, resolvedAIAvatarImage, renderableUserProfileImage, shouldRenderResidentAIIdentityAvatar])

  const [showMetadata, setShowMetadata] = useState(false)
  const [isCompactionSummaryExpanded, setIsCompactionSummaryExpanded] = useState(false)
  const [isActorInputExpanded, setIsActorInputExpanded] = useState(false)
  const [isEditing, setIsEditing] = useState(false)
  const [editContent, setEditContent] = useState('')
  const [longInputEditLoading, setLongInputEditLoading] = useState(false)
  const longInputSource = useLongInputSource(message.message_id, parsedLongInputMessage)
  const [copied, setCopied] = useState(false)
  const [copyMenuPosition, setCopyMenuPosition] = useState<{ x: number; y: number } | null>(null)

  // 타이머 정리를 위한 ref
  const copyTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  // 언마운트 시 타이머 정리
  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current) {
        clearTimeout(copyTimeoutRef.current)
      }
    }
  }, [])

  // 메시지 텍스트 추출 (Edit용)
  const getMessageText = useCallback(() => {
    return extractMessageText({
      content: message.content,
      blocks: message.blocks,
    })
  }, [message.blocks, message.content])

  // 메시지 텍스트 추출 (Copy용): rendered answer가 structured/fallback block에만 있을 때도 복사한다.
  const getCopyMessageText = useCallback(() => {
    return extractFallbackMessageText({
      content: message.content,
      blocks: message.blocks,
    })
  }, [message.blocks, message.content])

  // 최종 응답 텍스트 추출: 턴의 마지막 답변 런만. 재귀 중간 설명·사고·도구 기록은 제외한다.
  const getFinalResponseText = useCallback(() => {
    return extractFinalResponseText({
      content: message.content,
      blocks: message.blocks,
    })
  }, [message.blocks, message.content])

  // Edit 시작
  const handleStartEdit = useCallback(async () => {
    if (parsedLongInputMessage) {
      if (!canReviseLongInput || !message.message_id || longInputEditLoading) return
      setLongInputEditLoading(true)
      try {
        const completeSource = await longInputSource.load()
        setEditContent(completeSource)
        setIsEditing(true)
      } catch (error) {
        console.error('Failed to load durable source for editing:', error)
      } finally {
        setLongInputEditLoading(false)
      }
      return
    }

    setEditContent(getMessageText())
    setIsEditing(true)
  }, [
    canReviseLongInput,
    getMessageText,
    longInputEditLoading,
    longInputSource.load,
    message.message_id,
    parsedLongInputMessage,
  ])

  // Edit Save
  const handleSaveEdit = useCallback(() => {
    if (onUpdate && message.message_id) {
      onUpdate(message.message_id, editContent)
    }
    setIsEditing(false)
  }, [editContent, message.message_id, onUpdate])

  // Copy (타이머 정리 포함)
  const commitCopy = useCallback(async (text: string) => {
    if (!text.trim()) return
    await copyTextToClipboard(text)
    setCopied(true)
    // 기존 타이머 정리 후 새 타이머 Settings
    if (copyTimeoutRef.current) {
      clearTimeout(copyTimeoutRef.current)
    }
    copyTimeoutRef.current = setTimeout(() => {
      setCopied(false)
      copyTimeoutRef.current = null
    }, 2000)
  }, [])

  // 기본 복사는 최종 응답만. 최종 응답 텍스트가 없으면 전체 기록으로 폴백한다.
  const handleCopy = useCallback(async (scope: 'final' | 'full' = 'final') => {
    if (hasLongInputAsset && (!parsedLongInputMessage || !message.message_id)) return
    try {
      if (parsedLongInputMessage) {
        await commitCopy(await longInputSource.load())
        return
      }
      const fullText = getCopyMessageText()
      const finalText = scope === 'final' ? getFinalResponseText() : ''
      await commitCopy(finalText || fullText)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }, [commitCopy, getCopyMessageText, getFinalResponseText, hasLongInputAsset, parsedLongInputMessage, message.message_id, longInputSource.load])

  const copyScopeSelectable = message.role === 'assistant' && !hasLongInputAsset
  const finalResponseText = useMemo(() => getFinalResponseText(), [getFinalResponseText])

  const handleCopyContextMenu = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    if (!copyScopeSelectable) return
    event.preventDefault()
    event.stopPropagation()
    setCopyMenuPosition({ x: event.clientX, y: event.clientY })
  }, [copyScopeSelectable])

  const effectiveOnDeleteMessage = onDeleteMessage || onDelete

  // 액션 버튼 그룹 (useMemo로 불필요한 함수 컴포넌트 재Create 방지)
  const actionButtons = useMemo(() => (
    <>
      <div className={clsx('chat-message-actions nodrag nopan', copied && 'chat-message-actions--active')}>
        <IconButton
          onClick={() => void handleCopy('final')}
          onContextMenu={handleCopyContextMenu}
          disabled={hasLongInputAsset && (!parsedLongInputMessage || !message.message_id || longInputSource.loading)}
          icon={copied ? <Check size={12} /> : <Copy size={12} />}
          size="xs"
          className={clsx('nodrag nopan', copied ? '!text-ide-success !bg-ide-elevated' : 'text-ide-muted')}
          title={copied ? t('chat.message.copied') : t('chat.message.copy')}
        />
        {message.message_id && onUpdate && (!hasLongInputAsset || canReviseLongInput) && (
          <IconButton
            onClick={() => void handleStartEdit()}
            icon={longInputEditLoading ? <Loader2 size={12} className="animate-spin" /> : <Edit2 size={12} />}
            size="xs"
            disabled={longInputEditLoading}
            className="text-ide-muted"
            title={longInputEditLoading ? t('chat.message.loadingSource') : t('common.edit')}
          />
        )}
        {(effectiveOnDeleteMessage || onDeleteTurn) && (
          <ChatMessageDeleteActions
            messageId={message.message_id}
            onDeleteMessage={effectiveOnDeleteMessage}
            onDeleteTurn={onDeleteTurn}
            deleteBlocked={deleteBlocked}
            deletePending={deletePending}
            deleteTurnPending={deleteTurnPending}
          />
        )}
      </div>
      {copyMenuPosition && (
        <ChatMessageCopyMenu
          x={copyMenuPosition.x}
          y={copyMenuPosition.y}
          hasFinalResponse={Boolean(finalResponseText)}
          onSelect={(scope) => void handleCopy(scope)}
          onClose={() => setCopyMenuPosition(null)}
          t={t}
        />
      )}
    </>
  ), [t, copied, message.message_id, onUpdate, hasLongInputAsset, parsedLongInputMessage, longInputSource.loading, canReviseLongInput, longInputEditLoading, effectiveOnDeleteMessage, onDeleteTurn, handleCopy, handleStartEdit, deleteBlocked, deletePending, deleteTurnPending, copyMenuPosition, finalResponseText, handleCopyContextMenu])

  const isCompactionBoundary = useMemo(
    () => isSessionCompactionBoundaryMessage(message),
    [message]
  )
  const hideCompactionActorChrome = isUser && isCompactionBoundary
  const hideUserActorChrome = hideCompactionActorChrome || isMinimalActorInput
  const textNormalizationOptions = useMemo<TextNormalizationOptions>(() => ({
    deriveMediaFromText: !isCompactionBoundary,
  }), [isCompactionBoundary])

  const renderCompactionSummaryToggle = useCallback((): ReactNode => {
    if (!isUser || !isCompactionBoundary) return null
    const label = isCompactionSummaryExpanded ? t('chat.message.hideCompactedContext') : t('chat.message.showCompactedContext')
    return (
      <button
        type="button"
        className={clsx(
          'chat-message-compaction-toggle nodrag nopan',
          isCompactionSummaryExpanded && 'chat-message-compaction-toggle--expanded'
        )}
        onClick={() => setIsCompactionSummaryExpanded((expanded) => !expanded)}
        aria-expanded={isCompactionSummaryExpanded}
        aria-label={label}
        title={label}
      >
        <span aria-hidden="true" className="chat-message-compaction-toggle__rule" />
        <span className="chat-message-compaction-toggle__label">{t('chat.message.summaryContext')}</span>
        <span aria-hidden="true" className="chat-message-compaction-toggle__rule" />
      </button>
    )
  }, [t, isCompactionBoundary, isCompactionSummaryExpanded, isUser])

  const metadataUserSegmentParts = useMemo(
    () => (isUser ? metadataUserInputSegmentsToParts(message.metadata, textNormalizationOptions) : []),
    [isUser, message.metadata, textNormalizationOptions]
  )

  const metadataAttachmentParts = useMemo(
    () => (isCompactionBoundary ? [] : metadataAttachmentsToParts(message.metadata)),
    [isCompactionBoundary, message.metadata]
  )

  const userAttachmentParseResults = useMemo(
    () => (isUser ? metadataAttachmentParseResults(message.metadata) : []),
    [isUser, message.metadata]
  )
  const userAttachmentParseResultsForDisplay = useMemo(
    () => userAttachmentParseResults.filter((result) => {
      return !(
        result.status === 'completed' &&
        (!result.parsed_text || result.parsed_text.trim().length === 0) &&
        result.char_count === 0 &&
        (!result.parser || result.parser === 'multimodal_image')
      )
    }),
    [userAttachmentParseResults]
  )

  const userContentParts = useMemo(() => {
    if (!isUser) return []

    const baseContentParts = normalizeContentPartsValue(message.content, textNormalizationOptions)

    if (metadataUserSegmentParts.length > 0) {
      let preferredParts = hydrateFilePartsWithAttachmentReferences(metadataUserSegmentParts, metadataAttachmentParts)
      if (!hasTextPart(preferredParts) && hasTextPart(baseContentParts)) {
        const textOnlyBase = baseContentParts.filter(
          (part) => part.type === 'text' && typeof part.text === 'string' && part.text.trim().length > 0
        )
        preferredParts = mergeContentParts(textOnlyBase, preferredParts)
      }
      return filterRedundantFileParts(preferredParts)
    }

    if (baseContentParts.length > 0) {
      const baseHasNonText = baseContentParts.some((part) => part.type !== 'text')
      if (baseHasNonText) {
        return filterRedundantFileParts(baseContentParts)
      }
      return filterRedundantFileParts(mergeContentParts(baseContentParts, metadataAttachmentParts))
    }

    return filterRedundantFileParts(metadataAttachmentParts)
  }, [isUser, message.content, metadataAttachmentParts, metadataUserSegmentParts, textNormalizationOptions])

  const userContentPartition = useMemo(() => {
    const imageTiles: CompactUserImageTile[] = []
    const fileAttachments: UserFileAttachmentEntry[] = []
    const richEmbeds: UserRichEmbedEntry[] = []
    const nonImageParts: Array<{ part: ContentPart, index: number }> = []

    userContentParts.forEach((part, index) => {
      const imageTile = resolveCompactUserImageTile(part, index)
      if (imageTile) {
        imageTiles.push(imageTile)
        return
      }
      if (part.type === 'youtube') {
        richEmbeds.push({ part, index })
        return
      }
      const mime = part.mime_type || part.mime
      const filename = part.filename || part.file_name
      const reference = resolvePartReference(part)
      if (part.type === 'file' && inferAttachmentKind(mime, filename, reference) === 'file') {
        fileAttachments.push({ part, index })
        return
      }
      nonImageParts.push({ part, index })
    })

    return { imageTiles, fileAttachments, richEmbeds, nonImageParts }
  }, [userContentParts])

  const renderedUserAttachmentParseResults = useMemo(() => {
    if (!debugMode || !isUser || userAttachmentParseResultsForDisplay.length === 0) return null
    return (
      <details className="rounded-lg border border-ide-border/60 bg-ide-panel px-2.5 py-2">
        <summary className="cursor-pointer list-none text-xs text-ide-text flex items-center gap-2">
          <Paperclip size={12} className="text-ide-muted" />
          <span className="truncate">{t('chat.message.attachmentParseResults')}</span>
          <span className="text-ide-muted">{t('chat.message.itemCount', { count: userAttachmentParseResultsForDisplay.length })}</span>
        </summary>
        <div className="mt-2 space-y-2">
          {userAttachmentParseResultsForDisplay.map((result, idx) => renderAttachmentParseResultCard(result, idx, t))}
        </div>
      </details>
    )
  }, [t, debugMode, isUser, userAttachmentParseResultsForDisplay])

  const handleUserImageTilePreview = useCallback((tile: CompactUserImageTile) => {
    const preview = resolveEmbeddedMediaPreview(tile.url, {
      fileName: tile.fileName,
      mimeType: tile.mimeType,
      explicitType: 'image',
    })
    if (!preview) return
    openEmbeddedPreview(preview)
  }, [openEmbeddedPreview])

  const renderedUserImageGallery = useMemo(() => {
    if (!isUser) return null

    const { imageTiles } = userContentPartition
    if (imageTiles.length === 0) return null

    const widthClass = imageTiles.length === 1
      ? 'max-w-[156px]'
      : imageTiles.length === 2
        ? 'max-w-[236px]'
        : 'max-w-[336px]'
    const gridClass = imageTiles.length === 1
      ? 'grid-cols-1'
      : imageTiles.length === 2
        ? 'grid-cols-2'
        : 'grid-cols-3'

    return (
      <div className={`w-full ${widthClass}`}>
        <div role="group" aria-label={t('chat.message.imageAttachments')} className={`grid ${gridClass} gap-2`}>
          {imageTiles.map((tile) => (
            <UserImageTileButton
              key={tile.key}
              tile={tile}
              onPreview={handleUserImageTilePreview}
            />
          ))}
        </div>
      </div>
    )
  }, [t, handleUserImageTilePreview, isUser, userContentPartition])

  const renderedUserFileAttachments = useMemo(() => {
    if (!isUser) return null
    const { fileAttachments } = userContentPartition
    if (fileAttachments.length === 0) return null
    return (
      <div role="group" aria-label={t('chat.message.fileAttachments')} className="flex w-full max-w-[420px] flex-col gap-2">
        {fileAttachments.map(({ part, index }) => renderContentPart(part, index, {
          renderTextAsMarkdown: false,
          deriveMediaFromText: textNormalizationOptions.deriveMediaFromText,
        }))}
      </div>
    )
  }, [t, isUser, textNormalizationOptions, userContentPartition])

  const renderedUserRichEmbeds = useMemo(() => {
    if (!isUser) return null
    const { richEmbeds } = userContentPartition
    if (richEmbeds.length === 0) return null
    return (
      <div role="group" aria-label={t('chat.message.richLinkPreviews')} className="flex w-full max-w-[420px] flex-col items-end gap-2">
        {richEmbeds.map(({ part, index }) => renderContentPart(part, index, {
          renderTextAsMarkdown: false,
          deriveMediaFromText: textNormalizationOptions.deriveMediaFromText,
        }))}
      </div>
    )
  }, [t, isUser, textNormalizationOptions, userContentPartition])

  const renderedLongInputContent = useMemo((): ReactNode => {
    if (parsedLongInputMessage) {
      return (
        <LongInputReceipt
          messageId={message.message_id}
          parsed={parsedLongInputMessage}
          source={longInputSource}
        />
      )
    }
    return hasLongInputAsset ? <LongInputIntegrityReceipt /> : null
  }, [hasLongInputAsset, longInputSource, message.message_id, parsedLongInputMessage])

  const renderedUserTextBubbleContent = useMemo(() => {
    if (!isUser) return null

    const renderBaseUserTextBubbleContent = (): ReactNode => {
      if (renderedLongInputContent) return renderedLongInputContent

      if (userContentPartition.nonImageParts.length > 0 || renderedUserAttachmentParseResults) {
        return (
          <div className="space-y-2 max-w-full min-w-0">
            {userContentPartition.nonImageParts.map(({ part, index }) => renderContentPart(part, index, {
              renderTextAsMarkdown: false,
              deriveMediaFromText: textNormalizationOptions.deriveMediaFromText,
            }))}
            {renderedUserAttachmentParseResults}
          </div>
        )
      }

      if (
        typeof message.content === 'string' &&
        message.content.trim().length > 0 &&
        userContentPartition.imageTiles.length === 0 &&
        userContentPartition.fileAttachments.length === 0 &&
        userContentPartition.richEmbeds.length === 0
      ) {
        const visibleText = extractVisibleMediaMetadata(message.content, textNormalizationOptions).text || message.content
        return <div className="text-sm text-ide-text whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{visibleText}</div>
      }

      if (
        userContentPartition.imageTiles.length > 0 ||
        userContentPartition.fileAttachments.length > 0 ||
        userContentPartition.richEmbeds.length > 0
      ) {
        return null
      }

      return <div className="text-sm text-ide-text whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{t('chat.message.attachmentSent')}</div>
    }

    const baseContent = renderBaseUserTextBubbleContent()
    if (actorInputPresentation) {
      return (
        <ActorInputBoundary
          presentation={actorInputPresentation}
          expanded={isActorInputExpanded}
          onToggle={() => setIsActorInputExpanded((expanded) => !expanded)}
        >
          {baseContent}
        </ActorInputBoundary>
      )
    }

    if (!isCompactionBoundary) return baseContent

    if (!isCompactionSummaryExpanded) {
      return renderCompactionSummaryToggle()
    }

    return (
      <div className="chat-message-compaction-panel">
        {renderCompactionSummaryToggle()}
        {baseContent ? (
          <div className="chat-message-compaction-panel__body">
            {baseContent}
          </div>
        ) : null}
      </div>
    )
  }, [t, 
    isCompactionBoundary,
    isCompactionSummaryExpanded,
    isUser,
    actorInputPresentation,
    isActorInputExpanded,
    message.content,
    message.message_id,
    renderedLongInputContent,
    renderCompactionSummaryToggle,
    renderedUserAttachmentParseResults,
    textNormalizationOptions,
    userContentPartition,
  ])

  const assistantContentParts = useMemo(() => {
    if (isUser || hasLongInputAsset) return []

    const baseContentParts = normalizeContentPartsValue(message.content, textNormalizationOptions)
    if (baseContentParts.length === 0) return metadataAttachmentParts
    if (metadataAttachmentParts.length === 0) return baseContentParts
    return mergeContentParts(baseContentParts, metadataAttachmentParts)
  }, [hasLongInputAsset, isUser, message.content, metadataAttachmentParts, textNormalizationOptions])

  const renderedAssistantContent = useMemo(() => {
    if (isUser) return null
    if (renderedLongInputContent) return renderedLongInputContent

    if (assistantContentParts.length > 0) {
      return (
        <div className="space-y-2">
          {assistantContentParts.map((part, idx) =>
            renderContentPart(part, idx, {
              renderTextAsMarkdown: true,
              deferCodeHighlighting: Boolean(message.isStreaming),
              manualCodeHighlighting: true,
              deriveMediaFromText: textNormalizationOptions.deriveMediaFromText,
              streaming: Boolean(message.isStreaming),
            })
          )}
        </div>
      )
    }

    if (typeof message.content === 'string' && message.content.trim().length === 0) {
      return null
    }

    if (typeof message.content === 'string' && message.isStreaming) {
      return (
        <MarkdownRenderer
          content={message.content}
          className="text-sm"
          deferCodeHighlighting={Boolean(message.isStreaming)}
          manualCodeHighlighting
          streaming
        />
      )
    }

    return <MarkdownRenderer content={message.content as string} className="text-sm" manualCodeHighlighting />
  }, [assistantContentParts, isUser, message.content, message.isStreaming, renderedLongInputContent])

  // History restores the terminal marker, not a live receipt. Project it for
  // display only so live/history reconciliation cannot store a second card.
  const savedInterruption = useMemo(() => {
    const reason = message.metadata?.interrupt_reason
    const historyHold = isRestartHistoryHold(reason)
    if (message.isStreaming || typeof reason !== 'string' || (!historyHold && !isRequestByteBudgetReason(reason))
      || resolveDurableAssistantInterruptionState({ role: message.role, metadata: message.metadata }) !== 'interrupted') return null
    if (message.blocks?.some(block => {
      if (!isPipelineInterruptedBlock(block)) return false
      const existing = readInterruptionBlockReason(block)
      if (historyHold && (existing === 'backend_restart_orphaned_execution' || existing === reason)) return false
      return !isUnspecificInterruptionReason(existing)
    })) return null
    const ko = locale === 'ko'
    const laterActivity = reason === RESTART_HISTORY_LATER_ACTIVITY
    const policy = historyHold ? {
      ui_title: ko ? '재시작 후 작업이 멈췄습니다' : 'Task stopped after restart',
      ui_badge: ko ? '기록 확인 필요' : 'CHECK HISTORY',
      ui_message: ko
        ? (laterActivity
          ? '이후 대화의 순서를 지키기 위해 이전 작업을 자동으로 이어가지 않았습니다. '
          : '저장된 도구 기록을 확인할 수 없어 이 작업을 자동으로 이어가지 않았습니다. ')
          + '복구 과정에서 도구를 다시 실행하지 않았습니다. 계속하려면 마지막 결과부터 확인해 달라고 요청하세요.'
        : (laterActivity
          ? 'This task did not resume because doing so would put earlier work after newer messages. '
          : 'The saved tool history could not be verified, so this task did not resume. ')
          + 'Recovery did not rerun the tools. To continue, ask to check the last result first.',
    } : undefined
    return {
      ...buildInterruptedApiResponseBlock({ reason, reason_policy: policy }),
      timestamp: message.timestamp,
    }
  }, [locale, message.blocks, message.isStreaming, message.metadata, message.role, message.timestamp])
  const renderedSavedInterruption = savedInterruption
    ? <BlockRenderer block={savedInterruption} isLast />
    : null

  const rawAssistantBlocks = useMemo(
    () => {
      if (isUser || hasLongInputAsset) return EMPTY_MESSAGE_BLOCKS
      const blocks = (message.blocks || EMPTY_MESSAGE_BLOCKS) as MessageBlock[]
      // RuntimeStatusRail owns live compaction. Debug Trace keeps terminal results,
      // but a start without a matching terminal must not render a stale spinner.
      return blocks.filter((block) => !(savedInterruption && isPipelineInterruptedBlock(block))
        && (!isSessionCompactionProcessorBlock(block) || (debugMode && block.completed === true)))
    },
    [debugMode, hasLongInputAsset, isUser, message.blocks, savedInterruption]
  )
  const assistantBlocks = useStableChatBlockReferences(rawAssistantBlocks)
  const turnReceipt = useMemo(
    () => {
      if (isUser || message.isStreaming || assistantBlocks.length === 0) return null
      return buildTurnReceipt({ blocks: assistantBlocks, metadata: message.metadata, finalized: !message.isStreaming })
    },
    [assistantBlocks, isUser, message.isStreaming, message.metadata]
  )
  const shouldDeferHistoricalExecutionDetailMount = useMemo(
    () => executionPresentationMode !== 'none'
      && shouldDeferHistoricalExecutionDetailGroupMount(assistantBlocks, Boolean(message.isStreaming)),
    [assistantBlocks, executionPresentationMode, message.isStreaming]
  )
  const shouldDeferHistoricalToolOnlyExecutionMount = useMemo(
    () => executionPresentationMode === 'trace'
      && shouldDeferHistoricalToolOnlyExecutionBlockMount(assistantBlocks, Boolean(message.isStreaming)),
    [assistantBlocks, executionPresentationMode, message.isStreaming]
  )
  const shouldDeferHistoricalExecutionMount =
    !compact && (shouldDeferHistoricalExecutionDetailMount || shouldDeferHistoricalToolOnlyExecutionMount)
  const [historicalExecutionDetailsReady, setHistoricalExecutionDetailsReady] = useState(
    () => !shouldDeferHistoricalExecutionMount
  )

  useEffect(() => {
    if (!shouldDeferHistoricalExecutionMount) {
      if (!historicalExecutionDetailsReady) setHistoricalExecutionDetailsReady(true)
      return
    }
    if (historicalExecutionDetailsReady) return
    return schedulePostPaintIdle(() => {
      setHistoricalExecutionDetailsReady(true)
    })
  }, [historicalExecutionDetailsReady, shouldDeferHistoricalExecutionMount])

  const inlineHeaderProcessorStart = useMemo(() => {
    if (!compact || !message.isStreaming) return null

    for (let index = assistantBlocks.length - 1; index >= 0; index -= 1) {
      const block = assistantBlocks[index] as Record<string, unknown>
      const type = typeof block.type === 'string' ? block.type.trim().toLowerCase() : ''
      if (type !== 'processor_start') continue
      if (isSessionCompactionProcessorBlock(block)) return null
      if (block.completed === true) {
        continue
      }

      const processorName = asString(block.processorName) || asString(block.processor_name) || 'Processor'
      const processorType = asString(block.processorType) || asString(block.processor_type) || ''
      const startTime = asFiniteTimestamp(block.timestamp)
      return {
        index,
        processorName,
        processorType,
        startTime,
      }
    }

    return null
  }, [assistantBlocks, compact, message.isStreaming])

  const renderedAssistantBlocks = useMemo(() => {
    const blocks = assistantBlocks
    if (blocks.length === 0) return null

    // v2 timeline stack (DESIGN.md session rendering grammar) — opt-in flag.
    // Legacy path below stays frozen until the v2 default flip.
    if (isTimelineV2Enabled()) {
      return (
        <TurnTimeline
          blocks={blocks as never}
          isStreaming={message.isStreaming}
          onInlineHitlDecision={onInlineHitlDecision as never}
          sessionId={sessionId}
        />
      )
    }

    const renderBlocks = blocks
    const renderKeys = buildChatBlockRenderKeys(renderBlocks)

    const inlineHeaderProcessorRenderIndex = inlineHeaderProcessorStart
      ? renderBlocks.indexOf(blocks[inlineHeaderProcessorStart.index])
      : -1
    const renderEntries = buildAssistantExecutionRenderEntries(
      renderBlocks,
      renderKeys,
      Boolean(message.isStreaming),
      executionPresentationMode
    )

    if (shouldDeferHistoricalToolOnlyExecutionMount && !historicalExecutionDetailsReady) {
      const detailSummary = buildExecutionDetailSummary(
        renderBlocks,
        renderBlocks.map((_block, index) => index)
      )
      return (
        <div
          className="chat-execution-tree-row chat-execution-tree-row--placeholder"
          aria-label={detailSummary ? t('chat.message.executionTraceSummary', { summary: detailSummary }) : t('chat.message.executionTrace')}
        >
          {detailSummary ? t('chat.message.executionTraceCaption', { summary: detailSummary }) : t('chat.message.executionTrace')}
        </div>
      )
    }

    return renderEntries.map((entry) => {
      const projectedEntry = inlineHeaderProcessorStart
        ? {
            ...entry,
            indices: entry.indices.filter((index) => index !== inlineHeaderProcessorRenderIndex),
          }
        : entry
      if (projectedEntry.indices.length === 0) return null

      if (projectedEntry.kind === 'detail_group') {
        if (!historicalExecutionDetailsReady) {
          const detailSummary = buildExecutionDetailSummary(renderBlocks, projectedEntry.indices)
          return (
            <div
              key={projectedEntry.key}
              className="chat-execution-tree-row chat-execution-tree-row--placeholder"
              aria-label={detailSummary ? t('chat.message.executionDetailsSummary', { summary: detailSummary }) : t('chat.message.executionDetails')}
            >
              {detailSummary ? t('chat.message.executionDetailsCaption', { summary: detailSummary }) : t('chat.message.executionDetails')}
            </div>
          )
        }
        return (
          <AssistantExecutionDetails
            key={projectedEntry.key}
            entry={projectedEntry}
            blocks={renderBlocks}
            renderKeys={renderKeys}
            isStreaming={message.isStreaming}
            onInlineHitlDecision={onInlineHitlDecision as any}
            sessionId={sessionId}
          />
        )
      }

      const index = projectedEntry.indices[0]
      const block = renderBlocks[index]
      if (!block) return null

      return (
        <BlockRenderer
          key={projectedEntry.key}
          block={block}
          isLast={index === renderBlocks.length - 1}
          isStreaming={message.isStreaming}
          onInlineHitlDecision={onInlineHitlDecision as any}
          sessionId={sessionId}
        />
      )
    })
  }, [t, 
    assistantBlocks,
    compact,
    historicalExecutionDetailsReady,
    inlineHeaderProcessorStart,
    message.isStreaming,
    onInlineHitlDecision,
    sessionId,
    shouldDeferHistoricalToolOnlyExecutionMount,
    executionPresentationMode,
  ])

  const renderedAssistantDebugMetadata = useMemo(() => {
    if (!debugMode || !message.metadata) return null

    return (
      <>
        <button
          onClick={() => setShowMetadata(!showMetadata)}
          className="mt-2 text-xs text-ide-muted flex items-center gap-1"
        >
          <Info size={12} />
          {showMetadata ? 'Hide' : 'Show'} metadata
        </button>
        {showMetadata && (
          <pre className="mt-2 text-xs bg-ide-bg rounded p-2 overflow-x-auto text-ide-muted max-w-full">
            {JSON.stringify(message.metadata, null, 2)}
          </pre>
        )}
      </>
    )
  }, [debugMode, message.metadata, showMetadata])

  const renderedStreamingFallback = useMemo(() => {
    if (!message.isStreaming || assistantBlocks.length > 0) return null
    return debugMode ? <div className="text-ide-muted text-sm">...</div> : null
  }, [debugMode, message.isStreaming, assistantBlocks.length])

  const assistantStreamingStatus = useMemo<{
    phase: IndicatorStreamingPhase
    toolName?: string | null
    processorName?: string | null
    startTime?: number | null
  } | null>(() => {
    if (isUser || !message.isStreaming) return null

    const hasRenderableAssistantContent =
      assistantContentParts.length > 0 ||
      (typeof message.content === 'string' && message.content.trim().length > 0) ||
      assistantBlocks.some((block) => {
        if (typeof block.type !== 'string' || block.type.trim().toLowerCase() !== 'content') return false
        const content = asString((block as Record<string, unknown>).content)
        return Boolean(content)
      })

    if (hasRenderableAssistantContent) {
      return { phase: 'writing' }
    }

    for (let index = assistantBlocks.length - 1; index >= 0; index -= 1) {
      const block = assistantBlocks[index] as Record<string, unknown>
      const type = typeof block.type === 'string' ? block.type.trim().toLowerCase() : ''
      if (!type) continue
      if (type === 'processor_start' && isSessionCompactionProcessorBlock(block)) return null
      if (block.completed === true) {
        continue
      }

      if (type === 'thinking') {
        return { phase: 'thinking' }
      }

      if (type === 'processor_start') {
        return {
          phase: 'processing',
          processorName: asString(block.processorName) || asString(block.processor_name) || null,
          startTime: asFiniteTimestamp(block.timestamp),
        }
      }

      if (type === 'native_tool_call') {
        return {
          phase: 'native_tool',
          toolName: asString(block.toolName) || asString(block.tool_name) || null,
        }
      }

      if (type === 'tool_call') {
        const status = asString(block.status)?.toLowerCase()
        if (status === 'completed' || status === 'done' || status === 'error' || status === 'cancelled') {
          continue
        }
        return {
          phase: 'tool_call',
          toolName: asString(block.toolName) || asString(block.tool_name) || null,
        }
      }
    }

    return null
  }, [assistantBlocks, assistantContentParts.length, isUser, message.content, message.isStreaming])

  const assistantProjectionLabel = useMemo(() => {
    if (isUser) return null
    const label = resolveCurrentTurnProjectionLabel(message as unknown as Record<string, unknown>)
    if (!message.isStreaming && label === 'Finalizing') return null
    return label
  }, [isUser, message.isStreaming, message.metadata])

  const hasVisibleAssistantBlockBody = useMemo(() => {
    if (assistantBlocks.length === 0) return false

    return assistantBlocks.some((block, index) => {
      const blockType = typeof block.type === 'string' ? block.type.trim().toLowerCase() : ''
      if (!blockType) return false

      return true
    })
  }, [assistantBlocks, compact, inlineHeaderProcessorStart, message.isStreaming])

  const renderedAssistantLiveWaitLayer = useMemo(() => {
    if (isUser || isEditing || !compact || !message.isStreaming) return null
    if (hasVisibleAssistantBlockBody) return null
    if (inlineHeaderProcessorStart || assistantStreamingStatus) return null
    if (!assistantStreamingStatus && !assistantProjectionLabel) return null

    return (
      <div
        className="chat-message-live-projection-row"
        aria-live="polite"
        aria-label={t('chat.message.liveStreamActive')}
      >
        {isTimelineV2Enabled() ? (
          <SessionStatusLine
            phase="processing"
            processorName={assistantProjectionLabel}
            className="chat-message-live-projection-row__status"
          />
        ) : (
          <StreamingIndicatorMinimal
            phase="processing"
            processorName={assistantProjectionLabel}
            className="chat-message-live-projection-row__status text-[12px] !rounded-none !border-0 !bg-transparent !px-0 !py-0 !shadow-none"
          />
        )}
      </div>
    )
  }, [t, assistantProjectionLabel, assistantStreamingStatus, compact, executionPresentationMode, hasVisibleAssistantBlockBody, inlineHeaderProcessorStart, isEditing, isUser, message.isStreaming])

  const showCompactAssistantInlineActivity = compact
    && !isEditing
    && Boolean(inlineHeaderProcessorStart || assistantStreamingStatus)
  const showInlineAssistantHeader = compact && !isEditing && Boolean(showActorBanner || showCompactAssistantInlineActivity)
  const shouldRenderStandaloneAssistantBanner = showActorBanner && !showInlineAssistantHeader

  const renderCompactAssistantInlineActivity = useCallback((): ReactNode => {
    if (!showCompactAssistantInlineActivity) return null

    const inlinePhase = inlineHeaderProcessorStart
      ? 'processing'
      : assistantStreamingStatus?.phase

    if (!inlinePhase) return null

    return (
      <span className="chat-message-inline-activity" aria-live="polite">
        <StreamingIndicatorMinimal
          phase={inlinePhase}
          toolName={assistantStreamingStatus?.toolName}
          processorName={inlineHeaderProcessorStart?.processorName || assistantStreamingStatus?.processorName}
          startTime={inlineHeaderProcessorStart?.startTime ?? assistantStreamingStatus?.startTime}
          className="chat-message-inline-activity__status text-[11px] !rounded-none !border-0 !bg-transparent !px-0 !py-0 !shadow-none"
        />
      </span>
    )
  }, [assistantStreamingStatus, inlineHeaderProcessorStart, showCompactAssistantInlineActivity])

  const renderCompactAssistantInlineIdentity = useCallback((): ReactNode => {
    if (!showActorBanner) return null
    return (
      <span className="chat-message-inline-identity" title={actorBannerTitle}>
        <span className="chat-message-inline-identity__name">{actorDisplayName}</span>
        {assistantActorMetaLabel ? (
          <>
            <span aria-hidden="true" className="chat-message-inline-identity__separator">•</span>
            <span className="chat-message-inline-identity__meta">{assistantActorMetaLabel}</span>
          </>
        ) : null}
      </span>
    )
  }, [actorBannerTitle, actorDisplayName, assistantActorMetaLabel, showActorBanner])

  const renderAssistantFooter = useCallback((): ReactNode => {
    if (message.isStreaming && !assistantStreamingStatus) {
      return null
    }

    const showInlineHeaderStatus = compact && !isEditing && showCompactAssistantInlineActivity

    return (
      <div className="chat-message-footer chat-message-footer--assistant flex min-h-6 items-center gap-1.5 self-start px-2 ml-10">
        <div className="chat-message-footer__meta min-w-0" aria-live={assistantStreamingStatus && !showInlineHeaderStatus ? 'polite' : undefined}>
          <div className="flex min-w-0 items-center gap-1.5 text-xs text-ide-muted">
            {assistantStreamingStatus && !showInlineHeaderStatus ? (
              isTimelineV2Enabled() ? (
                <SessionStatusLine
                  phase={assistantStreamingStatus.phase}
                  toolName={assistantStreamingStatus.toolName}
                  processorName={assistantStreamingStatus.processorName}
                  startTime={assistantStreamingStatus.startTime}
                />
              ) : (
                <StreamingIndicatorMinimal
                  phase={assistantStreamingStatus.phase}
                  toolName={assistantStreamingStatus.toolName}
                  processorName={assistantStreamingStatus.processorName}
                  startTime={assistantStreamingStatus.startTime}
                  className="w-fit max-w-full text-[11px] text-ide-muted !rounded-none !border-0 !bg-transparent !px-0 !py-0 !shadow-none"
                />
              )
            ) : null}
            {assistantProjectionLabel ? (
              <span className="chat-message-footer__projection-state rounded-full border border-ide-border/70 px-1.5 py-0.5 text-[10px] uppercase tracking-[0.12em] text-ide-muted whitespace-nowrap">
                {assistantProjectionLabel}
              </span>
            ) : null}
            {!message.isStreaming ? (
              <span className="chat-message-footer__timestamp whitespace-nowrap">{formattedTimestamp}</span>
            ) : null}
          </div>
        </div>
        {!isEditing && actionButtons}
      </div>
    )
  }, [actionButtons, assistantProjectionLabel, assistantStreamingStatus, compact, formattedTimestamp, isEditing, message.isStreaming, showCompactAssistantInlineActivity])

  // 사용자 메시지 렌더링
  const comparePins = !isEditing && !message.isStreaming && !isCompactionBoundary && (message.role === 'user' || message.role === 'assistant')
    && isEvidenceId(sessionId) && isEvidenceId(currentAIId)
    ? message.persistedCompareSources?.map(source => isEvidenceId(source.messageId) ? (
      <ChatComparePins key={source.messageId} markdown={source.markdown} sessionId={sessionId} messageId={source.messageId} chatAiId={currentAIId} />
    ) : null)
    : null

  const renderedResultCards = message.role === 'assistant' ? collectConversationResults(message).map(result => (
    <ConversationResultPreview key={`${result.messageId}:${result.descriptor.id}`} result={result} />
  )) : null

  if (isUser) {
    return (
      <>
        <div className="chat-message-virtual flex flex-col gap-2 items-end group">
          <div className={clsx(
            'chat-message-row chat-message-row--user flex items-start gap-2 flex-row-reverse max-w-[90%] min-w-0',
            hideCompactionActorChrome && 'chat-message-row--compaction-summary',
            isMinimalActorInput && 'chat-message-row--actor-input'
          )}>
            {!hideUserActorChrome ? (
              <div className="chat-message-avatar-slot chat-message-avatar-slot--user">{renderUserAvatar()}</div>
            ) : null}
            <div className="chat-message-column chat-message-column--user flex min-w-0 max-w-full flex-col items-end gap-2">
              {!hideUserActorChrome && !isEditing && !renderedUserTextBubbleContent ? renderUserActorTag() : null}
              {!isEditing && !isMinimalActorInput && (!isCompactionBoundary || isCompactionSummaryExpanded) ? renderedUserImageGallery : null}
              {!isEditing && !isMinimalActorInput && (!isCompactionBoundary || isCompactionSummaryExpanded) ? renderedUserFileAttachments : null}
              {!isEditing && !isMinimalActorInput && (!isCompactionBoundary || isCompactionSummaryExpanded) ? renderedUserRichEmbeds : null}
              {isEditing ? (
                <div className="chat-message-bubble chat-message-bubble--user rounded-[1.8rem] rounded-tr-[0.7rem] px-4 py-3 min-w-[220px] max-w-full min-w-0">
                  <div className="flex flex-col gap-2 min-w-[200px]">
                    <textarea
                      value={editContent}
                      onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setEditContent(e.target.value)}
                      className="w-full bg-ide-bg text-ide-text border border-ide-border rounded p-2 text-sm focus:outline-none resize-none"
                      rows={Math.max(3, editContent.split('\n').length)}
                    />
                    <div className="flex justify-end gap-2">
                      <IconButton onClick={() => setIsEditing(false)} icon={<X size={14} />} size="xs" />
                      <span data-testid={parsedLongInputMessage ? 'long-input-edit-save' : undefined}>
                        <IconButton onClick={handleSaveEdit} icon={<Check size={14} />} size="xs" />
                      </span>
                    </div>
                  </div>
                </div>
              ) : renderedUserTextBubbleContent ? (
                <div className={clsx(
                  'chat-message-bubble chat-message-bubble--user rounded-[1.8rem] rounded-tr-[0.7rem] px-4 py-3 space-y-2 min-w-[100px] max-w-full min-w-0',
                  isCompactionBoundary && 'chat-message-bubble--compaction-summary',
                  isMinimalActorInput && 'chat-message-bubble--actor-input'
                )}>
                  {!hideUserActorChrome ? renderUserActorTag() : null}
                  {renderedUserTextBubbleContent}
                  {comparePins}
                </div>
              ) : null}
            </div>
          </div>
          <div className="chat-message-footer chat-message-footer--user flex min-h-6 items-center justify-end gap-1.5 self-end px-2">
            {renderUserPendingState()}
            <div className="chat-message-footer__timestamp text-xs text-ide-muted">
              {formattedTimestamp}
            </div>
            {!isEditing && actionButtons}
          </div>
        </div>
      </>
    )
  }

  const executionId = extractMessageExecutionId(message)
  const trace = resolveTraceIdentityFromUnknown({ metadata: message.metadata })
  const responseLoginScope = message.role === 'assistant' && isBrowserAuthId(sessionId) && isBrowserAuthId(executionId)
    ? { sessionId, executionId, turnId: trace?.turnId } : null

  // AI 메시지 - blocks가 있으면 blocks 기반, 없으면 content 기반
  const hasBlocks = assistantBlocks.length > 0

  // 기존 content 기반 메시지 (blocks가 없는 경우)
  if (!hasBlocks && message.content !== undefined) {
    return (
      <>
        <div className="chat-message-virtual flex flex-col gap-2 group">
          <div className={clsx(
            'chat-message-row chat-message-row--assistant flex items-start gap-2 w-full',
            showInlineAssistantHeader && 'chat-message-row--assistant-has-banner'
          )}>
            {!showInlineAssistantHeader ? (
              <div className="chat-message-avatar-slot chat-message-avatar-slot--assistant mt-1">{renderAssistantAvatar()}</div>
            ) : null}
            <div className="chat-message-column chat-message-column--assistant flex min-w-0 flex-1 flex-col gap-2 overflow-hidden py-1">
              {showInlineAssistantHeader ? (
                <div className="chat-message-inline-header chat-message-inline-header--assistant">
                  <div className="chat-message-avatar-slot chat-message-avatar-slot--assistant-inline">{renderAssistantAvatar()}</div>
                  {showCompactAssistantInlineActivity
                  ? renderCompactAssistantInlineActivity()
                  : renderCompactAssistantInlineIdentity()}
                </div>
              ) : null}
              {isEditing ? (
                <div className="flex flex-col gap-2">
                  <textarea
                    value={editContent}
                    onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setEditContent(e.target.value)}
                    className="w-full bg-ide-bg text-ide-text border border-ide-border rounded p-2 text-sm focus:outline-none focus:border-ide-accent resize-none"
                    rows={Math.max(3, editContent.split('\n').length)}
                  />
                  <div className="flex justify-end gap-2">
                    <IconButton onClick={() => setIsEditing(false)} icon={<X size={14} />} size="xs" />
                    <IconButton onClick={handleSaveEdit} icon={<Check size={14} />} size="xs" />
                  </div>
                </div>
              ) : (
                <>
                  {shouldRenderStandaloneAssistantBanner ? renderActorBanner() : null}
                  <ResponseLoginMediaContext.Provider value={responseLoginScope}>
                    {renderedAssistantContent}
                  </ResponseLoginMediaContext.Provider>
                  {renderedSavedInterruption}
                  {comparePins}
                  {renderedResultCards}
                  {renderedAssistantLiveWaitLayer}
                  {renderedAssistantDebugMetadata}
                </>
              )}
            </div>
          </div>
          {renderSteeringAnnotations()}
          {renderAssistantFooter()}
        </div>
      </>
    )
  }

  // blocks 기반 메시지
  return (
    <>
      <div className="chat-message-virtual flex flex-col gap-2 group">
        <div className={clsx(
          'chat-message-row chat-message-row--assistant flex items-start gap-2 w-full',
          showInlineAssistantHeader && 'chat-message-row--assistant-has-banner'
        )}>
          {!showInlineAssistantHeader ? (
            <div className="chat-message-avatar-slot chat-message-avatar-slot--assistant mt-1">{renderAssistantAvatar()}</div>
          ) : null}
          <div className="chat-message-column chat-message-column--assistant flex min-w-0 flex-1 flex-col gap-2 overflow-hidden py-1">
            {showInlineAssistantHeader ? (
              <div className="chat-message-inline-header chat-message-inline-header--assistant">
                <div className="chat-message-avatar-slot chat-message-avatar-slot--assistant-inline">{renderAssistantAvatar()}</div>
                {showCompactAssistantInlineActivity
                  ? renderCompactAssistantInlineActivity()
                  : renderCompactAssistantInlineIdentity()}
              </div>
            ) : null}
            {isEditing ? (
              <div className="flex flex-col gap-2">
                <textarea
                  value={editContent}
                  onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setEditContent(e.target.value)}
                  className="w-full bg-ide-bg text-ide-text border border-ide-border rounded p-2 text-sm focus:outline-none focus:border-ide-accent resize-none"
                  rows={Math.max(3, editContent.split('\n').length)}
                />
                <div className="flex justify-end gap-2">
                  <IconButton onClick={() => setIsEditing(false)} icon={<X size={14} />} size="xs" />
                  <IconButton onClick={handleSaveEdit} icon={<Check size={14} />} size="xs" />
                </div>
              </div>
            ) : (
              <>
                {shouldRenderStandaloneAssistantBanner ? renderActorBanner() : null}
                <ResponseLoginMediaContext.Provider value={responseLoginScope}>
                  {renderedAssistantBlocks}
                </ResponseLoginMediaContext.Provider>
                {renderedSavedInterruption}
                {comparePins}
                {renderedResultCards}
                {turnReceipt && (
                  <TurnReceipt receipt={turnReceipt} />
                )}
                {renderedAssistantLiveWaitLayer}
                {renderedStreamingFallback}
              </>
            )}
          </div>
        </div>
        {renderSteeringAnnotations()}
        {renderAssistantFooter()}
      </div>
    </>
  )
}

// memo로 감싸서 불필요한 리렌더링 방지
export default memo(ChatMessage, (prevProps, nextProps) => {
  // 1. Basic props comparison (Fastest)
  if (
    prevProps.message.message_id !== nextProps.message.message_id ||
    prevProps.message.persistedCompareSources !== nextProps.message.persistedCompareSources ||
    prevProps.sessionId !== nextProps.sessionId ||
    prevProps.message.content !== nextProps.message.content ||
    prevProps.message.isStreaming !== nextProps.message.isStreaming ||
    prevProps.message.pendingInputState !== nextProps.message.pendingInputState ||
    prevProps.message.steeringAnnotations !== nextProps.message.steeringAnnotations ||
    prevProps.message.result !== nextProps.message.result ||
    prevProps.message.results !== nextProps.message.results ||
    prevProps.aiProfileImage !== nextProps.aiProfileImage ||
    prevProps.currentAIId !== nextProps.currentAIId ||
    prevProps.userProfileImage !== nextProps.userProfileImage ||
    prevProps.aiProfileImagesById !== nextProps.aiProfileImagesById ||
    prevProps.aiNamesById !== nextProps.aiNamesById ||
    prevProps.onUpdate !== nextProps.onUpdate ||
    prevProps.onDelete !== nextProps.onDelete ||
    prevProps.onDeleteMessage !== nextProps.onDeleteMessage ||
    prevProps.onDeleteTurn !== nextProps.onDeleteTurn ||
    prevProps.deleteBlocked !== nextProps.deleteBlocked ||
    prevProps.deletePending !== nextProps.deletePending ||
    prevProps.deleteTurnPending !== nextProps.deleteTurnPending ||
    prevProps.onInlineHitlDecision !== nextProps.onInlineHitlDecision ||
    prevProps.debugMode !== nextProps.debugMode ||
    prevProps.executionPresentationMode !== nextProps.executionPresentationMode
  ) {
    return false
  }

  // 2. Metadata comparison (Fast)
  // If reference is same, return true. If not, shallow compare keys length.
  // JSON.stringify is only needed if we really expect deep metadata changes without ref change (rare)
  if (prevProps.message.metadata !== nextProps.message.metadata) {
    // If one is undefined and other is not
    if (!prevProps.message.metadata || !nextProps.message.metadata) return false
    // If referentially different, assume changed for safety (metadata is usually small)
    // Or do a quick JSON stringify only on metadata
    if (JSON.stringify(prevProps.message.metadata) !== JSON.stringify(nextProps.message.metadata)) return false
  }

  // 3. Blocks comparison (Optimized)
  const prevBlocks = prevProps.message.blocks
  const nextBlocks = nextProps.message.blocks

  return areMessageBlocksRenderEquivalent(prevBlocks, nextBlocks)
})
