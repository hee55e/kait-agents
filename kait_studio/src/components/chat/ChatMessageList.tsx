import { Loader2 } from 'lucide-react'
import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import ChatMessage, { ChatMessageDeleteStateProvider, type ChatMessageData } from './ChatMessage'
import type { AssistantExecutionPresentationMode } from './utils/assistantExecutionPresentation'
import ChatMessageRenderBoundary from './ChatMessageRenderBoundary'
import { markChatSessionVisibleReady } from './performance/sessionOpenTrace'

import { extractMessageActor } from './utils/actorIdentity'

import { stableComparablePayloadSignature } from '../../utils/chatComparablePayload'
import { resolveTraceIdentityFromUnknown } from './contracts/traceIdentity'
import TurnContinuationStatusRow from './sessionActivity/TurnContinuationStatusRow'
import { buildTurnContinuationProjections } from './sessionActivity/turnContinuationProjection'
import type { SessionActivitySnapshot } from './sessionActivity/sessionActivityTypes'

/** Message type */
export interface Message {
  message_id?: string
  [key: string]: unknown
}

/** Component props */
export interface ChatMessageListProps {
  messages?: Message[]
  compact?: boolean
  surfaceIdentity?: string | null
  sessionId?: string | null
  aiProfileImage?: string
  currentAIId?: string
  userProfileImage?: string
  aiProfileImagesById?: Record<string, string>
  aiNamesById?: Record<string, string>
  onOpenAIProfile?: (aiInstanceId?: string | null) => void
  onInlineHitlDecision?: (decision: string, data?: Record<string, unknown>) => void
  onUpdate?: (id: string, newContent: string) => void
  /** @deprecated Use onDeleteMessage so message-only deletion is never confused with turn deletion. */
  onDelete?: (id: string) => void
  onDeleteMessage?: (id: string) => void
  onDeleteTurn?: (id: string) => void
  deleteBlocked?: boolean
  deletingMessageIds?: Record<string, boolean>
  deletingTurnMessageIds?: Record<string, boolean>
  loadingOlderMessages?: boolean
  hasMoreOlderMessages?: boolean
  onLoadOlderMessages?: () => void | Promise<void>
  /** Local window reveal starts the same scroll-preservation mode as server history prepend. */
  onRevealOlderMessages?: () => void
  /** Debug mode - false면 사용자 친화적 UI */
  debugMode?: boolean
  /** Assistant execution segments stay in source order; adjacent tool/detail runs may collapse as Trace. */
  executionPresentationMode?: AssistantExecutionPresentationMode
  sessionActivity?: SessionActivitySnapshot | null
  currentAIName?: string | null
  onOpenSessionActivity?: () => void
}

const hasMeaningfulBlocks = (blocks: unknown): boolean => {
  if (!Array.isArray(blocks) || blocks.length === 0) return false
  return blocks.some((block) => {
    if (!block || typeof block !== 'object') return false
    const type = String((block as { type?: unknown }).type || '')
    if (!type) return false

    if (type === 'content') {
      const content = (block as { content?: unknown }).content
      return typeof content === 'string' ? content.trim().length > 0 : Boolean(content)
    }

    // Every structured segment is meaningful transcript output. Tool-specific
    // visibility exceptions belong to the segment itself, not the message list.
    return true
  })
}

const hasMeaningfulContent = (content: unknown): boolean => {
  if (typeof content === 'string') return content.trim().length > 0
  if (Array.isArray(content)) {
    return content.some((part) => {
      if (typeof part === 'string') return part.trim().length > 0
      if (!part || typeof part !== 'object') return false
      const type = String((part as { type?: unknown }).type || '')
      if (type && type !== 'text') return true
      const text = (part as { text?: unknown }).text
      return typeof text === 'string' && text.trim().length > 0
    })
  }
  return Boolean(content)
}

const isRenderEmptyAssistantBubble = (message: Message): boolean => {
  const role = String((message as { role?: unknown }).role || '')
  if (role !== 'assistant') return false

  const isStreaming = Boolean((message as { isStreaming?: unknown }).isStreaming)
  if (isStreaming) return false

  const content = (message as { content?: unknown }).content
  if (hasMeaningfulContent(content)) return false

  const blocks = (message as { blocks?: unknown }).blocks
  if (hasMeaningfulBlocks(blocks)) return false

  const messageId = typeof message.message_id === 'string' ? message.message_id.trim() : ''
  if (messageId && !isStreaming) return false
  return true
}


const isHiddenTerminalWorkerActorInput = (
  message: Message,
  index: number,
  visibleMessages: Message[],
  debugMode: boolean
): boolean => {
  if (debugMode || index !== visibleMessages.length - 1) return false
  if (String((message as { role?: unknown }).role || '') !== 'user') return false

  const metadata = (message as { metadata?: unknown }).metadata
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return false
  const metadataRecord = metadata as Record<string, unknown>
  if (metadataRecord.user_visible_projection !== false) return false

  return extractMessageActor(metadata)?.kind === 'worker_fact'
}

function getMessageRenderKey(message: Message, absoluteIndex: number): string {
  return message.message_id || `msg-${absoluteIndex}`
}


interface MountedMessageContinuitySnapshot {
  key: string
  semanticSignature: string
  executionId: string
  hadMessageId: boolean
}

function buildMountedMessageSemanticSignature(message: Message): string {
  return stableComparablePayloadSignature({
    role: (message as { role?: unknown }).role,
    content: (message as { content?: unknown }).content,
    blocks: (message as { blocks?: unknown }).blocks,
    actor: extractMessageActor((message as { metadata?: unknown }).metadata),
  })
}

function extractMountedMessageExecutionId(message: Message): string {
  const identity = resolveTraceIdentityFromUnknown(message)
  return typeof identity?.executionId === 'string' ? identity.executionId.trim() : ''
}

function buildMountedMessageContinuitySnapshot(
  message: Message,
  absoluteIndex: number,
): MountedMessageContinuitySnapshot {
  return {
    key: getMessageRenderKey(message, absoluteIndex),
    semanticSignature: buildMountedMessageSemanticSignature(message),
    executionId: extractMountedMessageExecutionId(message),
    hadMessageId: Boolean(message.message_id),
  }
}

function preservesOrderedMountedRowsDuringInsertOrHydration(
  previousEntries: MountedMessageContinuitySnapshot[],
  nextEntries: MountedMessageContinuitySnapshot[],
): boolean {
  if (previousEntries.length === 0 || nextEntries.length <= previousEntries.length) return false

  const previousSignatureCounts = new Map<string, number>()
  const nextSignatureCounts = new Map<string, number>()
  previousEntries.forEach((entry) => {
    previousSignatureCounts.set(
      entry.semanticSignature,
      (previousSignatureCounts.get(entry.semanticSignature) || 0) + 1,
    )
  })
  nextEntries.forEach((entry) => {
    nextSignatureCounts.set(
      entry.semanticSignature,
      (nextSignatureCounts.get(entry.semanticSignature) || 0) + 1,
    )
  })

  let nextIndex = 0
  let observedIdentityOrPositionChange = false
  for (let previousIndex = 0; previousIndex < previousEntries.length; previousIndex += 1) {
    const previous = previousEntries[previousIndex]
    if (!previous) return false

    let matched = false
    while (nextIndex < nextEntries.length) {
      const candidate = nextEntries[nextIndex]
      if (!candidate) return false

      if (previous.key === candidate.key) {
        if (nextIndex !== previousIndex) observedIdentityOrPositionChange = true
        matched = true
        nextIndex += 1
        break
      }

      const identitylessSemanticMatch =
        !previous.hadMessageId &&
        previous.key === `msg-${previousIndex}` &&
        previous.semanticSignature === candidate.semanticSignature &&
        previousSignatureCounts.get(previous.semanticSignature) === 1 &&
        nextSignatureCounts.get(candidate.semanticSignature) === 1 &&
        !(
          previous.executionId &&
          candidate.executionId &&
          previous.executionId !== candidate.executionId
        )

      if (identitylessSemanticMatch) {
        observedIdentityOrPositionChange = true
        matched = true
        nextIndex += 1
        break
      }

      nextIndex += 1
    }

    if (!matched) return false
  }

  return observedIdentityOrPositionChange
}

function escapeSelectorValue(value: string): string {
  if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
    return CSS.escape(value)
  }
  return value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')
}

function findScrollParent(startNode: HTMLElement | null): HTMLElement | null {
  let current = startNode?.parentElement || null
  while (current) {
    const styles = window.getComputedStyle(current)
    const overflowY = styles.overflowY || styles.overflow
    const isScrollable = /(auto|scroll|overlay)/.test(overflowY)
    if (isScrollable) {
      // The viewport may not overflow until hidden history is revealed. The CSS
      // overflow owner is still the element whose scroll position must be restored.
      return current
    }
    current = current.parentElement
  }
  return null
}

const EMPTY_ROW_DELETE_STATUS_MAP = Object.freeze({}) as Record<string, boolean>

interface ChatMessageRowProps {
  message: Message
  compact: boolean
  sessionId?: string | null
  aiProfileImage?: string
  currentAIId?: string
  userProfileImage?: string
  aiProfileImagesById?: Record<string, string>
  aiNamesById?: Record<string, string>
  onOpenAIProfile?: ChatMessageListProps['onOpenAIProfile']
  onInlineHitlDecision?: ChatMessageListProps['onInlineHitlDecision']
  onUpdate?: ChatMessageListProps['onUpdate']
  onDeleteMessage?: ChatMessageListProps['onDeleteMessage']
  onDeleteTurn?: ChatMessageListProps['onDeleteTurn']
  debugMode: boolean
  executionPresentationMode: AssistantExecutionPresentationMode
}

function ChatMessageRowBase({
  message,
  compact,
  sessionId,
  aiProfileImage,
  currentAIId,
  userProfileImage,
  aiProfileImagesById,
  aiNamesById,
  onOpenAIProfile,
  onInlineHitlDecision,
  onUpdate,
  onDeleteMessage,
  onDeleteTurn,
  debugMode,
  executionPresentationMode,
}: ChatMessageRowProps): ReactNode {
  return (
    <ChatMessageRenderBoundary message={message}>
      <ChatMessage
        message={message as unknown as ChatMessageData}
        aiProfileImage={aiProfileImage}
        currentAIId={currentAIId}
        userProfileImage={userProfileImage}
        aiProfileImagesById={aiProfileImagesById}
        aiNamesById={aiNamesById}
        onOpenAIProfile={onOpenAIProfile}
        onInlineHitlDecision={onInlineHitlDecision as any}
        compact={compact}
        sessionId={sessionId}
        onUpdate={onUpdate}
        onDeleteMessage={onDeleteMessage}
        onDeleteTurn={onDeleteTurn}
        debugMode={debugMode}
        executionPresentationMode={executionPresentationMode}
      />
    </ChatMessageRenderBoundary>
  )
}

const ChatMessageRow = memo(ChatMessageRowBase, (prevProps, nextProps) => (
  prevProps.message === nextProps.message &&
  prevProps.compact === nextProps.compact &&
  prevProps.sessionId === nextProps.sessionId &&
  prevProps.aiProfileImage === nextProps.aiProfileImage &&
  prevProps.currentAIId === nextProps.currentAIId &&
  prevProps.userProfileImage === nextProps.userProfileImage &&
  prevProps.aiProfileImagesById === nextProps.aiProfileImagesById &&
  prevProps.aiNamesById === nextProps.aiNamesById &&
  prevProps.onOpenAIProfile === nextProps.onOpenAIProfile &&
  prevProps.onInlineHitlDecision === nextProps.onInlineHitlDecision &&
  prevProps.onUpdate === nextProps.onUpdate &&
  prevProps.onDeleteMessage === nextProps.onDeleteMessage &&
  prevProps.onDeleteTurn === nextProps.onDeleteTurn &&
  prevProps.debugMode === nextProps.debugMode &&
  prevProps.executionPresentationMode === nextProps.executionPresentationMode
))

interface ChatMessageListItemProps extends ChatMessageRowProps {
  messageKey: string
  deleteBlocked: boolean
  deletePending: boolean
  deleteTurnPending: boolean
}

function ChatMessageListItemBase({
  messageKey,
  message,
  deleteBlocked,
  deletePending,
  deleteTurnPending,
  ...rowProps
}: ChatMessageListItemProps): ReactNode {
  const messageId = typeof message.message_id === 'string' ? message.message_id : ''
  const rowDeletingMessageIds = useMemo(
    () => (deletePending && messageId ? { [messageId]: true } : EMPTY_ROW_DELETE_STATUS_MAP),
    [deletePending, messageId]
  )
  const rowDeletingTurnMessageIds = useMemo(
    () => (deleteTurnPending && messageId ? { [messageId]: true } : EMPTY_ROW_DELETE_STATUS_MAP),
    [deleteTurnPending, messageId]
  )

  return (
    <div
      data-chat-message-key={messageKey}
      className="chat-message-list-item"
    >
      <ChatMessageDeleteStateProvider
        deleteBlocked={deleteBlocked}
        deletingMessageIds={rowDeletingMessageIds}
        deletingTurnMessageIds={rowDeletingTurnMessageIds}
      >
        <ChatMessageRow
          message={message}
          {...rowProps}
        />
      </ChatMessageDeleteStateProvider>
    </div>
  )
}

const ChatMessageListItem = memo(ChatMessageListItemBase, (prevProps, nextProps) => (
  prevProps.messageKey === nextProps.messageKey &&
  prevProps.message === nextProps.message &&
  prevProps.compact === nextProps.compact &&
  prevProps.sessionId === nextProps.sessionId &&
  prevProps.aiProfileImage === nextProps.aiProfileImage &&
  prevProps.currentAIId === nextProps.currentAIId &&
  prevProps.userProfileImage === nextProps.userProfileImage &&
  prevProps.aiProfileImagesById === nextProps.aiProfileImagesById &&
  prevProps.aiNamesById === nextProps.aiNamesById &&
  prevProps.onOpenAIProfile === nextProps.onOpenAIProfile &&
  prevProps.onInlineHitlDecision === nextProps.onInlineHitlDecision &&
  prevProps.onUpdate === nextProps.onUpdate &&
  prevProps.onDeleteMessage === nextProps.onDeleteMessage &&
  prevProps.onDeleteTurn === nextProps.onDeleteTurn &&
  prevProps.deleteBlocked === nextProps.deleteBlocked &&
  prevProps.deletePending === nextProps.deletePending &&
  prevProps.deleteTurnPending === nextProps.deleteTurnPending &&
  prevProps.debugMode === nextProps.debugMode &&
  prevProps.executionPresentationMode === nextProps.executionPresentationMode
))

function ChatMessageList({
  messages,
  compact = false,
  surfaceIdentity,
  sessionId,
  aiProfileImage,
  currentAIId,
  userProfileImage,
  aiProfileImagesById,
  aiNamesById,
  onOpenAIProfile,
  onInlineHitlDecision,
  onUpdate,
  onDelete,
  onDeleteMessage,
  onDeleteTurn,
  deleteBlocked = false,
  deletingMessageIds = {},
  deletingTurnMessageIds = {},
  loadingOlderMessages = false,
  hasMoreOlderMessages = false,
  onLoadOlderMessages,
  onRevealOlderMessages,
  debugMode = false,
  executionPresentationMode = 'trace',
  sessionActivity = null,
  currentAIName = null,
  onOpenSessionActivity,
}: ChatMessageListProps): ReactNode {
  const normalizedSurfaceIdentity =
    typeof surfaceIdentity === 'string' && surfaceIdentity.trim().length > 0
      ? surfaceIdentity.trim()
      : 'default'
  const defaultVisibleCount = compact ? 24 : 48
  const revealChunkSize = compact ? 16 : 32

  const filteredMessages = useMemo(() => {
    if (!messages || messages.length === 0) return []
    const renderableMessages = messages.filter((message) => !isRenderEmptyAssistantBubble(message))
    // A model-context worker boundary remains durable and inspectable, but it
    // cannot become the owner-visible terminal row when no continuation output
    // follows it. A successful/live continuation keeps its following assistant
    // row (including a streaming placeholder), so the actor boundary remains in
    // its original ordered position instead of being removed unconditionally.
    return renderableMessages.filter((message, index) => (
      !isHiddenTerminalWorkerActorInput(message, index, renderableMessages, debugMode)
    ))
  }, [messages, debugMode])

  // Compaction is a durable transcript boundary, not a viewport reset. Apply
  // the same bounded render window as every other chat update so inserting a
  // summary row cannot hide commentary/tool rows that were visible immediately
  // before the boundary.
  const collapsedBaselineVisibleCount = useMemo(() => (
    filteredMessages.length > 0
      ? Math.min(defaultVisibleCount, filteredMessages.length)
      : defaultVisibleCount
  ), [defaultVisibleCount, filteredMessages.length])

  const visibleCountScopeKey = `${normalizedSurfaceIdentity}:${defaultVisibleCount}:transcript-window`
  const [visibleCountState, setVisibleCountState] = useState(() => ({
    scopeKey: visibleCountScopeKey,
    count: collapsedBaselineVisibleCount,
    userRevealedBeforeCompaction: false,
  }))
  const listRootRef = useRef<HTMLDivElement | null>(null)
  const pendingRevealAnchorRef = useRef<{
    scrollParent: HTMLElement
    anchorTop: number
    anchorMessageKey: string
  } | null>(null)
  const previousFilteredOrderRef = useRef<{
    scopeKey: string
    length: number
    firstKey: string
    lastKey: string
    keys: string[]
    entries: MountedMessageContinuitySnapshot[]
    lastRole: string
    lastWasStreaming: boolean
    lastHadMessageId: boolean
  } | null>(null)

  const requestedVisibleCount = visibleCountState.scopeKey === visibleCountScopeKey
    ? visibleCountState.count
    : collapsedBaselineVisibleCount
  const userRevealedBeforeCompaction = visibleCountState.scopeKey === visibleCountScopeKey
    ? visibleCountState.userRevealedBeforeCompaction
    : false

  const effectiveVisibleCount = useMemo(() => {
    const requestedCount = userRevealedBeforeCompaction
      ? requestedVisibleCount
      : Math.max(requestedVisibleCount, collapsedBaselineVisibleCount)

    if (filteredMessages.length === 0) return requestedCount
    return Math.min(filteredMessages.length, Math.max(1, requestedCount))
  }, [collapsedBaselineVisibleCount, filteredMessages.length, requestedVisibleCount, userRevealedBeforeCompaction])

  useEffect(() => {
    setVisibleCountState((prev) => (
      prev.scopeKey === visibleCountScopeKey
        ? prev
        : {
          scopeKey: visibleCountScopeKey,
          count: collapsedBaselineVisibleCount,
          userRevealedBeforeCompaction: false,
        }
    ))
  }, [collapsedBaselineVisibleCount, visibleCountScopeKey])

  const hiddenCount = debugMode ? 0 : Math.max(0, filteredMessages.length - effectiveVisibleCount)
  const visibleMessages = hiddenCount > 0 ? filteredMessages.slice(hiddenCount) : filteredMessages
  const turnContinuationProjections = useMemo(
    () => buildTurnContinuationProjections(filteredMessages as any, sessionActivity),
    [filteredMessages, sessionActivity],
  )

  const captureRevealAnchor = useCallback((anchorMessageKey: string): void => {
    const scrollParent = findScrollParent(listRootRef.current)
    if (!anchorMessageKey || !scrollParent || !listRootRef.current) return

    const anchorNode = listRootRef.current.querySelector<HTMLElement>(
      `[data-chat-message-key="${escapeSelectorValue(anchorMessageKey)}"]`
    )
    if (!anchorNode) return

    pendingRevealAnchorRef.current = {
      scrollParent,
      anchorTop: anchorNode.getBoundingClientRect().top,
      anchorMessageKey,
    }
  }, [])

  const handleRevealOlderMessages = useCallback(() => {
    if (hiddenCount <= 0) {
      if (!loadingOlderMessages) {
        void onLoadOlderMessages?.()
      }
      return
    }

    onRevealOlderMessages?.()

    const firstVisibleMessage = visibleMessages[0]
    const anchorMessageKey = firstVisibleMessage
      ? getMessageRenderKey(firstVisibleMessage, hiddenCount)
      : ''
    captureRevealAnchor(anchorMessageKey)

    setVisibleCountState((prev) => {
      const baseCount = prev.scopeKey === visibleCountScopeKey
        ? Math.max(prev.count, effectiveVisibleCount)
        : effectiveVisibleCount
      return {
        scopeKey: visibleCountScopeKey,
        count: Math.min(filteredMessages.length, baseCount + revealChunkSize),
        userRevealedBeforeCompaction: true,
      }
    })
  }, [captureRevealAnchor, effectiveVisibleCount, filteredMessages.length, hiddenCount, loadingOlderMessages, onLoadOlderMessages, onRevealOlderMessages, revealChunkSize, visibleCountScopeKey, visibleMessages])

  useLayoutEffect(() => {
    const lastMessage = filteredMessages[filteredMessages.length - 1]
    const nextKeys = filteredMessages.map((message, index) => getMessageRenderKey(message, index))
    const nextOrder = {
      scopeKey: visibleCountScopeKey,
      length: filteredMessages.length,
      firstKey: nextKeys[0] || '',
      lastKey: nextKeys[nextKeys.length - 1] || '',
      keys: nextKeys,

      entries: filteredMessages.map(buildMountedMessageContinuitySnapshot),
      lastRole: String((lastMessage as { role?: unknown } | undefined)?.role || ''),
      lastWasStreaming: Boolean((lastMessage as { isStreaming?: unknown } | undefined)?.isStreaming),
      lastHadMessageId: Boolean(lastMessage?.message_id),
    }
    const previousOrder = previousFilteredOrderRef.current

    if (
      previousOrder
      && previousOrder.scopeKey === visibleCountScopeKey
      && filteredMessages.length > previousOrder.length
      && previousOrder.firstKey
      && previousOrder.lastKey
    ) {
      const previousFirstIndex = filteredMessages.findIndex((message, index) => (
        getMessageRenderKey(message, index) === previousOrder.firstKey
      ))
      const previousLastIndex = filteredMessages.findIndex((message, index) => (
        getMessageRenderKey(message, index) === previousOrder.lastKey
      ))
      const prependedCount = previousFirstIndex > 0 && previousLastIndex >= previousFirstIndex
        ? previousFirstIndex
        : 0
      const insertedCount = filteredMessages.length - previousOrder.length
      const isPureAppend =
        previousFirstIndex === 0 &&
        previousLastIndex === previousOrder.length - 1
      const currentPreviousTail = filteredMessages[previousOrder.length - 1]
      const stablePrefixBeforePreviousTail = previousOrder.keys
        .slice(0, -1)
        .every((key, index) => nextKeys[index] === key)
      const isTerminalizedStreamingTailAppend =
        stablePrefixBeforePreviousTail &&
        previousOrder.lastRole === 'assistant' &&
        previousOrder.lastWasStreaming &&
        !previousOrder.lastHadMessageId &&
        String((currentPreviousTail as { role?: unknown } | undefined)?.role || '') === 'assistant' &&
        Boolean(currentPreviousTail?.message_id) &&
        !(currentPreviousTail as { isStreaming?: unknown } | undefined)?.isStreaming
      const preservesOrderedMountedRows =
        preservesOrderedMountedRowsDuringInsertOrHydration(
          previousOrder.entries,
          nextOrder.entries,
        )
      const preservesMountedTranscriptWhileAppending =
        isPureAppend ||
        isTerminalizedStreamingTailAppend ||
        preservesOrderedMountedRows

      if (prependedCount > 0) {
        const firstVisibleMessage = visibleMessages[0]
        const anchorMessageKey = firstVisibleMessage
          ? getMessageRenderKey(firstVisibleMessage, hiddenCount)
          : ''
        captureRevealAnchor(anchorMessageKey)
        setVisibleCountState((prev) => {
          if (prev.scopeKey !== visibleCountScopeKey) return prev
          const baseCount = Math.max(prev.count, effectiveVisibleCount)
          // Older history pagination prepends messages before the already loaded local window.
          // Reveal the full loaded transcript slice so the freshly fetched page is reachable by
          // normal upward scrolling instead of remaining trapped behind the local render window.
          const nextCount = filteredMessages.length
          if (nextCount <= baseCount) return prev
          return {
            scopeKey: visibleCountScopeKey,
            count: nextCount,
            userRevealedBeforeCompaction: true,
          }
        })
      } else if (preservesMountedTranscriptWhileAppending && insertedCount > 0) {
        setVisibleCountState((prev) => {
          if (prev.scopeKey !== visibleCountScopeKey) return prev
          const baseCount = Math.max(prev.count, effectiveVisibleCount)
          // A mounted live append must extend the rendered window rather than
          // roll it forward and evict commentary/tool rows that were already
          // visible. Input injection may terminalize the previous streaming
          // tail, while history hydration can assign canonical ids and insert
          // newly durable tool/commentary rows before an identityless live tail.
          // Preserve the mounted transcript only when every previous row remains
          // an ordered, uniquely identifiable occurrence under the fail-closed
          // identity checks above. Initial/remounted history remains bounded by
          // defaultVisibleCount.
          const nextCount = Math.min(filteredMessages.length, baseCount + insertedCount)
          if (nextCount <= baseCount) return prev
          return {
            ...prev,
            count: nextCount,
          }
        })
      }
    }

    previousFilteredOrderRef.current = nextOrder
  }, [captureRevealAnchor, effectiveVisibleCount, filteredMessages, hiddenCount, visibleCountScopeKey, visibleMessages])

  useLayoutEffect(() => {
    const pendingAnchor = pendingRevealAnchorRef.current
    if (!pendingAnchor || !listRootRef.current) return

    const anchorNode = listRootRef.current.querySelector<HTMLElement>(
      `[data-chat-message-key="${escapeSelectorValue(pendingAnchor.anchorMessageKey)}"]`
    )
    if (anchorNode) {
      const nextTop = anchorNode.getBoundingClientRect().top
      const delta = nextTop - pendingAnchor.anchorTop
      if (Math.abs(delta) > 0.5) {
        pendingAnchor.scrollParent.scrollTop += delta
      }
    }
    pendingRevealAnchorRef.current = null
  }, [effectiveVisibleCount])

  useEffect(() => {
    if (!normalizedSurfaceIdentity || visibleMessages.length === 0) return
    const rafId = window.requestAnimationFrame(() => {
      markChatSessionVisibleReady(normalizedSurfaceIdentity, {
        visibleMessageCount: visibleMessages.length,
        hiddenCount,
      })
    })
    return () => {
      window.cancelAnimationFrame(rafId)
    }
  }, [hiddenCount, normalizedSurfaceIdentity, visibleMessages.length])

  const renderedMessages = useMemo(() => {
    if (visibleMessages.length === 0) return null
    return visibleMessages.map((message, idx) => {
      const absoluteIndex = hiddenCount + idx
      const renderKey = getMessageRenderKey(message, absoluteIndex)
      const messageId = typeof message.message_id === 'string' ? message.message_id : ''
      const deletePending = Boolean(messageId && deletingMessageIds[messageId])
      const deleteTurnPending = Boolean(messageId && deletingTurnMessageIds[messageId])
      const turnContinuationProjection = turnContinuationProjections.get(absoluteIndex) || null
      return (
        <Fragment key={renderKey}>
          <ChatMessageListItem
            messageKey={renderKey}
            message={message}
            aiProfileImage={aiProfileImage}
            currentAIId={currentAIId}
            userProfileImage={userProfileImage}
            aiProfileImagesById={aiProfileImagesById}
            aiNamesById={aiNamesById}
            onOpenAIProfile={onOpenAIProfile}
            onInlineHitlDecision={onInlineHitlDecision}
            compact={compact}
            sessionId={sessionId}
            onUpdate={onUpdate}
            onDeleteMessage={onDeleteMessage || onDelete}
            onDeleteTurn={onDeleteTurn}
            deleteBlocked={deleteBlocked}
            deletePending={deletePending}
            deleteTurnPending={deleteTurnPending}
            debugMode={debugMode}
            executionPresentationMode={executionPresentationMode}
          />
          {turnContinuationProjection ? (
            <TurnContinuationStatusRow
              projection={turnContinuationProjection}
              currentAIName={currentAIName}
              compact={compact}
              onOpenActivity={onOpenSessionActivity}
            />
          ) : null}
        </Fragment>
      )
    })
  }, [visibleMessages, hiddenCount, aiProfileImage, currentAIId, currentAIName, userProfileImage, aiProfileImagesById, aiNamesById, onOpenAIProfile, onInlineHitlDecision, compact, sessionId, onUpdate, onDeleteMessage, onDelete, onDeleteTurn, deleteBlocked, deletingMessageIds, deletingTurnMessageIds, debugMode, executionPresentationMode, onOpenSessionActivity, turnContinuationProjections])

  const showOlderControl = !debugMode && (hiddenCount > 0 || hasMoreOlderMessages || loadingOlderMessages)
  const olderStatusLabel = hiddenCount > 0
    ? `${hiddenCount} earlier messages hidden`
    : (hasMoreOlderMessages || loadingOlderMessages ? 'More history available' : '')
  const olderActionLabel = loadingOlderMessages
    ? 'Loading older conversation'
    : (hiddenCount > 0 ? 'Show older' : 'Load older')

  return (
    <div ref={listRootRef} className="contents">
      {showOlderControl && (
        <div className="flex justify-center pb-2">
          <button
            type="button"
            onClick={handleRevealOlderMessages}
            disabled={loadingOlderMessages || (hiddenCount <= 0 && !hasMoreOlderMessages)}
            className="inline-flex items-center gap-2 rounded-full border border-ide-border px-4 py-2 text-xs font-medium text-ide-muted transition-colors hover:text-ide-text disabled:cursor-wait disabled:opacity-75"
          >
            {loadingOlderMessages ? <Loader2 size={13} className="loading-spinner text-ide-accent" aria-hidden="true" /> : null}
            <span>{olderStatusLabel}</span>
            <span className="text-ide-accent">{olderActionLabel}</span>
          </button>
        </div>
      )}
      {renderedMessages}
    </div>
  )
}

// Custom comparator for React.memo to prevent unnecessary re-renders
export default memo(ChatMessageList, (prevProps, nextProps) => (
  prevProps.messages === nextProps.messages &&
  prevProps.compact === nextProps.compact &&
  prevProps.surfaceIdentity === nextProps.surfaceIdentity &&
  prevProps.aiProfileImage === nextProps.aiProfileImage &&
  prevProps.currentAIId === nextProps.currentAIId &&
  prevProps.userProfileImage === nextProps.userProfileImage &&
  prevProps.aiProfileImagesById === nextProps.aiProfileImagesById &&
  prevProps.aiNamesById === nextProps.aiNamesById &&
  prevProps.onOpenAIProfile === nextProps.onOpenAIProfile &&
  prevProps.onInlineHitlDecision === nextProps.onInlineHitlDecision &&
  prevProps.onUpdate === nextProps.onUpdate &&
  prevProps.onDelete === nextProps.onDelete &&
  prevProps.onDeleteMessage === nextProps.onDeleteMessage &&
  prevProps.onDeleteTurn === nextProps.onDeleteTurn &&
  prevProps.deleteBlocked === nextProps.deleteBlocked &&
  prevProps.deletingMessageIds === nextProps.deletingMessageIds &&
  prevProps.deletingTurnMessageIds === nextProps.deletingTurnMessageIds &&
  prevProps.loadingOlderMessages === nextProps.loadingOlderMessages &&
  prevProps.hasMoreOlderMessages === nextProps.hasMoreOlderMessages &&
  prevProps.onLoadOlderMessages === nextProps.onLoadOlderMessages &&
  prevProps.onRevealOlderMessages === nextProps.onRevealOlderMessages &&
  prevProps.debugMode === nextProps.debugMode &&
  prevProps.executionPresentationMode === nextProps.executionPresentationMode &&
  prevProps.sessionActivity === nextProps.sessionActivity &&
  prevProps.currentAIName === nextProps.currentAIName &&
  prevProps.onOpenSessionActivity === nextProps.onOpenSessionActivity
))
