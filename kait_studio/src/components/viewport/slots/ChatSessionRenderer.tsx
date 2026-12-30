import { memo, useCallback, useMemo } from 'react'
import { AlertTriangle, Bug } from 'lucide-react'

import useStore from '../../../stores/useStore'
import type { ViewportInstance } from '../../../stores/viewportStore'
import ChatPanel from '../../chat/ChatPanel'
import { useOpenChatSessionDebugViewport } from '../../chat/sessionActivity/openChatSessionDebugViewport'
import type { UseChatCoreOptions } from '../../chat/core/types'

interface ChatSessionRendererProps {
  instance: ViewportInstance
  isActive?: boolean
}

interface ChatSessionState {
  chat_session_id?: unknown
  chat_session_key?: unknown
  chat_session_title?: unknown
  session_name?: unknown
  chat_session_ai_instance_id?: unknown
  chat_session_ai_name?: unknown
  chat_session_ai_profile_image_url?: unknown
  relation_kind?: unknown
  parent_chat_session_id?: unknown
  source_execution_id?: unknown
  source_ticket_id?: unknown
  [key: string]: unknown
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function ChatSessionRenderer({ instance }: ChatSessionRendererProps) {
  const updateViewportState = useStore((state) => state.updateViewportState)
  const auth = useStore((store) => (store as any).auth)
  const canDebug = Boolean(auth?.user?.is_admin === true || import.meta.env.DEV)
  const openChatSessionDebugViewport = useOpenChatSessionDebugViewport()
  const state = (instance.state || {}) as ChatSessionState
  const chatSessionId = normalizeText(state.chat_session_id)
  const chatSessionKey = normalizeText(state.chat_session_key) || chatSessionId
  const aiInstanceId = normalizeText(state.chat_session_ai_instance_id)
  const aiName = normalizeText(state.chat_session_ai_name)
  const aiProfileImageUrl = normalizeText(state.chat_session_ai_profile_image_url)

  const title = normalizeText(state.chat_session_title)
    || normalizeText(state.session_name)
    || instance.title
    || 'Chat Session'
  const relationKind = normalizeText(state.relation_kind) || 'related'
  const parentSessionId = normalizeText(state.parent_chat_session_id)
  const externalTranscriptOwner = relationKind === 'worker' || relationKind === 'child'
    ? 'chat'
    : 'auto'

  const scope = useMemo<NonNullable<UseChatCoreOptions['scope']>>(() => ({
    id: `viewport-chat-session:${instance.id}`,
    initialSessionId: chatSessionId,
    initialSessionKey: chatSessionKey || chatSessionId,
    currentAI: aiInstanceId
      ? {
        ai_instance_id: aiInstanceId,
        name: aiName || undefined,
        profile_image_url: aiProfileImageUrl || undefined,
      }
      : null,
    externalTranscriptOwner,
    onSessionSelectionChange: (selection) => {
      updateViewportState(instance.id, {
        chat_session_id: selection.sessionId || chatSessionId,
        chat_session_key: selection.sessionKey || selection.sessionId || chatSessionKey || chatSessionId,
      })
    },
  }), [
    aiInstanceId,
    aiName,
    aiProfileImageUrl,
    chatSessionId,
    chatSessionKey,
    externalTranscriptOwner,
    instance.id,
    updateViewportState,
  ])

  const handleSessionIdChange = useCallback((nextSessionId: string | null) => {
    if (!nextSessionId || nextSessionId === chatSessionId) return
    updateViewportState(instance.id, {
      chat_session_id: nextSessionId,
      chat_session_key: nextSessionId,
    })
  }, [chatSessionId, instance.id, updateViewportState])

  const scopedChatPanel = useMemo<NonNullable<UseChatCoreOptions['scope']>>(() => ({
    ...scope,
    onSessionIdChange: handleSessionIdChange,
  }), [handleSessionIdChange, scope])
  const handleOpenDebug = useCallback(() => {
    if (!chatSessionId) return
    openChatSessionDebugViewport({
      debugTargetChatSessionId: chatSessionId,
      debugTargetChatSessionKey: chatSessionKey,
      debugTargetViewportId: instance.id,
      debugTargetTitle: title,
      parentChatSessionId: parentSessionId || null,
      relationKind: relationKind === 'worker' || relationKind === 'parent' || relationKind === 'related' ? relationKind : 'unknown',
      sourceOpenedFrom: 'chat_session_viewport',
      sourceExecutionId: normalizeText(state.source_execution_id) || null,
      sourceTicketId: normalizeText(state.source_ticket_id) || null,
    })
  }, [
    chatSessionId,
    chatSessionKey,
    instance.id,
    openChatSessionDebugViewport,
    parentSessionId,
    relationKind,
    state.source_execution_id,
    state.source_ticket_id,
    title,
  ])

  if (!chatSessionId) {
    return (
      <div className="flex h-full w-full items-center justify-center bg-ide-bg p-6 text-ide-muted">
        <div className="max-w-md rounded-2xl border border-status-error/30 bg-status-error/10 p-5 text-sm">
          <div className="mb-2 flex items-center gap-2 font-semibold text-status-error">
            <AlertTriangle size={16} /> Missing chat session target
          </div>
          <p>This `chat_session` viewport requires `state.chat_session_id`.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="chat-session-viewport-shell flex h-full min-h-0 w-full flex-col text-ide-text" data-chat-session-viewport="true">
      <div className="chat-session-viewport-header shrink-0 px-4 py-2 text-[11px] text-ide-muted">
        <div className="flex min-w-0 items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
            <span className="truncate text-xs font-semibold text-ide-text">{title}</span>
            <span className="rounded-full border border-ide-border/70 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.08em]">{relationKind}</span>
            {aiName ? <span>AI {aiName}</span> : null}
            {parentSessionId ? <span>parent {parentSessionId.slice(0, 8)}</span> : null}
            <span>interactive session</span>
          </div>
          {canDebug ? (
            <button
              type="button"
              onClick={handleOpenDebug}
              className="btn-icon-sm shrink-0"
              title="Open raw debug viewport"
              aria-label="Open raw debug viewport"
            >
              <Bug size={13} />
            </button>
          ) : null}
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        <ChatPanel
          forceVisible
          mode="canvas"
          scope={scopedChatPanel}
          embeddedInTabbedPanel
          onClose={() => null}
        />
      </div>
    </div>
  )
}

export default memo(ChatSessionRenderer)
