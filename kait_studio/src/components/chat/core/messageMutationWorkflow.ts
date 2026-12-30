import type { DeletePendingState } from './helpers/deletePendingState'
import {
  beginDeletePendingState,
  completeDeletePendingState,
} from './helpers/deletePendingState'

// Owner: imperative message update/delete orchestration and authoritative
// post-delete history rebuild; React state/ref wiring remains in useChatCore.

export interface MessageUpdateWorkflowParams {
  messageId: string
  newContent: string
  updateRemote: (messageId: string, newContent: string) => Promise<unknown>
  findLocalMessageIndex: (messageId: string) => number
  updateLocalMessage: (messageIndex: number, newContent: string) => void
  rebuildAuthoritativeHistory?: () => Promise<unknown>
  reportError: (error: unknown) => void
}

export async function executeMessageUpdateWorkflow(
  params: MessageUpdateWorkflowParams,
): Promise<boolean> {
  const {
    messageId,
    newContent,
    updateRemote,
    findLocalMessageIndex,
    updateLocalMessage,
    rebuildAuthoritativeHistory,
    reportError,
  } = params

  try {
    await updateRemote(messageId, newContent)
    if (rebuildAuthoritativeHistory) {
      await rebuildAuthoritativeHistory()
    } else {
      const messageIndex = findLocalMessageIndex(messageId)
      if (messageIndex !== -1) {
        updateLocalMessage(messageIndex, newContent)
      }
    }
    return true
  } catch (error) {
    reportError(error)
    return false
  }
}

export interface AuthoritativeHistoryRebuildPort<HistoryRow, Message> {
  invalidate: (sessionKey: string) => void
  fetchHistory: (sessionKey: string) => Promise<HistoryRow[]>
  buildMessages: (history: HistoryRow[]) => Message[]
  writeCache: (sessionKey: string, messages: Message[]) => void
  applyMessages: (sessionKey: string, messages: Message[]) => void
  pruneEmptyAssistantTail: (sessionKey: string) => void
}

export async function rebuildAuthoritativeHistoryAfterMessageMutation<HistoryRow, Message>(
  sessionKey: string,
  port: AuthoritativeHistoryRebuildPort<HistoryRow, Message>,
): Promise<Message[]> {
  port.invalidate(sessionKey)
  const history = await port.fetchHistory(sessionKey)
  const messages = port.buildMessages(history)
  port.writeCache(sessionKey, messages)
  port.applyMessages(sessionKey, messages)
  port.pruneEmptyAssistantTail(sessionKey)
  return messages
}

export interface DeletePendingLane {
  read: () => DeletePendingState
  readCompeting: () => DeletePendingState
  write: (pending: DeletePendingState) => void
}

export interface MessageDeleteWorkflowParams {
  messageId: string
  sessionKey: string
  isDeleteBlocked: (sessionKey: string) => boolean
  pendingLane: DeletePendingLane
  deleteRemote: (messageId: string) => Promise<unknown>
  rebuildAuthoritativeHistory: (sessionKey: string) => Promise<unknown>
  reportError: (error: unknown) => void
}

export async function executeMessageDeleteWorkflow(
  params: MessageDeleteWorkflowParams,
): Promise<boolean> {
  const {
    messageId,
    sessionKey,
    isDeleteBlocked,
    pendingLane,
    deleteRemote,
    rebuildAuthoritativeHistory,
    reportError,
  } = params

  if (!messageId || isDeleteBlocked(sessionKey)) return false

  const admittedPending = beginDeletePendingState({
    messageId,
    pending: pendingLane.read(),
    competingPending: pendingLane.readCompeting(),
  })
  if (!admittedPending) return false
  pendingLane.write(admittedPending)

  try {
    await deleteRemote(messageId)
    await rebuildAuthoritativeHistory(sessionKey)
    return true
  } catch (error) {
    reportError(error)
    return false
  } finally {
    pendingLane.write(completeDeletePendingState(pendingLane.read(), messageId))
  }
}
