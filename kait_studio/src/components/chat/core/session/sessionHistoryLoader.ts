import type { ChatMessage, HistoryMessage } from '../types'
import type { SessionHistoryLoadDiagnostics } from '../../performance/sessionOpenTrace'
import { mergeLocalRuntimeDiagnosticsIntoRecoveredHistory } from './sessionRuntimeDiagnostics'

interface LoadSessionHistoryMessagesParams {
  sessionKey: string
  readSessionHistoryCache: (sessionKey: string) => ChatMessage[] | null
  writeSessionHistoryCache: (sessionKey: string, messages: ChatMessage[]) => void
  abortSessionHistoryRequest: (sessionKey: string) => void
  historyAbortControllers: Map<string, AbortController>
  fetchSessionHistory: (sessionKey: string, signal?: AbortSignal) => Promise<HistoryMessage[]>
  getLocalMessages: (sessionKey: string) => ChatMessage[]
  buildChatMessagesFromHistory: (history: HistoryMessage[]) => ChatMessage[]
  isCancelledRequestError: (error: unknown) => boolean
  onDiagnostics?: (diagnostics: SessionHistoryLoadDiagnostics) => void
}

export async function loadSessionHistoryMessages({
  sessionKey,
  readSessionHistoryCache,
  writeSessionHistoryCache,
  abortSessionHistoryRequest,
  historyAbortControllers,
  fetchSessionHistory,
  getLocalMessages,
  buildChatMessagesFromHistory,
  isCancelledRequestError,
  onDiagnostics,
}: LoadSessionHistoryMessagesParams): Promise<ChatMessage[] | null> {
  const startedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
  const localMessages = getLocalMessages(sessionKey)
  const cachedMessages = readSessionHistoryCache(sessionKey)
  if (cachedMessages) {
    const reconciledCachedMessages = mergeLocalRuntimeDiagnosticsIntoRecoveredHistory(
      localMessages,
      cachedMessages,
    )
    if (reconciledCachedMessages !== cachedMessages) {
      writeSessionHistoryCache(sessionKey, reconciledCachedMessages)
    }
    onDiagnostics?.({
      source: 'memory_cache',
      totalMs: (typeof performance !== 'undefined' ? performance.now() : Date.now()) - startedAt,
      fetchMs: null,
      buildMs: null,
      historyRowCount: null,
      messageCount: reconciledCachedMessages.length,
    })
    return reconciledCachedMessages
  }
  abortSessionHistoryRequest(sessionKey)
  const controller = new AbortController()
  historyAbortControllers.set(sessionKey, controller)
  try {
    const fetchStartedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    const history = await fetchSessionHistory(sessionKey, controller.signal)
    const fetchCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (historyAbortControllers.get(sessionKey) !== controller) {
      return null
    }
    const buildStartedAt = fetchCompletedAt
    const processedMessages = buildChatMessagesFromHistory(history)
    const buildCompletedAt = typeof performance !== 'undefined' ? performance.now() : Date.now()
    if (processedMessages.length === 0) {
      if (localMessages.length > 0) {
        writeSessionHistoryCache(sessionKey, localMessages)
        onDiagnostics?.({
          source: 'local_fallback',
          totalMs: buildCompletedAt - startedAt,
          fetchMs: fetchCompletedAt - fetchStartedAt,
          buildMs: buildCompletedAt - buildStartedAt,
          historyRowCount: history.length,
          messageCount: localMessages.length,
        })
        return [...localMessages]
      }
    }
    const reconciledMessages = mergeLocalRuntimeDiagnosticsIntoRecoveredHistory(
      localMessages,
      processedMessages,
    )
    writeSessionHistoryCache(sessionKey, reconciledMessages)
    onDiagnostics?.({
      source: 'fetched_history',
      totalMs: buildCompletedAt - startedAt,
      fetchMs: fetchCompletedAt - fetchStartedAt,
      buildMs: buildCompletedAt - buildStartedAt,
      historyRowCount: history.length,
      messageCount: reconciledMessages.length,
    })
    return reconciledMessages
  } catch (error) {
    if (isCancelledRequestError(error)) {
      return null
    }
    throw error
  } finally {
    if (historyAbortControllers.get(sessionKey) === controller) {
      historyAbortControllers.delete(sessionKey)
    }
  }
}
