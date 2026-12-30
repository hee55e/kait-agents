import { useCallback } from 'react'

import useStore from '../../../stores/useStore'
import { useResolveChatViewportScopeForOpen } from '../ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../core/viewportScope'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export type ChatSessionRelationKind = 'child' | 'worker' | 'related' | 'fork' | 'unknown'

export interface OpenChatSessionViewportInput {
  chatSessionId: string
  chatSessionKey?: string | null
  parentChatSessionId?: string | null
  relationKind?: ChatSessionRelationKind
  sourceMessageId?: string | null
  sourceTurnId?: string | null
  sourceExecutionId?: string | null
  sourceTicketId?: string | null
  sourceActivityPinId?: string | null
  sourceOpenedFrom?: string | null
  aiInstanceId?: string | null
  aiName?: string | null
  profileImageUrl?: string | null
  sessionName?: string | null
  status?: string | null
  messageCount?: number | null
  title?: string | null
}

export interface ChatSessionViewportState {
  slot_kind: 'chat_session'
  chat_session_id: string
  chat_session_key?: string | null
  relation_kind: ChatSessionRelationKind
  parent_chat_session_id?: string | null
  source_message_id?: string | null
  source_turn_id?: string | null
  source_execution_id?: string | null
  source_ticket_id?: string | null
  source_activity_pin_id?: string | null
  source_opened_from?: string | null
  chat_session_title?: string | null
  session_name?: string | null
  chat_session_ai_instance_id?: string | null
  chat_session_ai_name?: string | null
  chat_session_ai_profile_image_url?: string | null
  message_count?: number | null
  status?: string | null
  transcript_mode: 'read_only'
  hydrate_policy: 'on_mount'
  read_only: true
  prevent_parent_merge: true
  [key: string]: unknown
}

function fallbackTitle(input: OpenChatSessionViewportInput): string {
  const explicitTitle = normalizeText(input.title)
  if (explicitTitle) return explicitTitle
  const sessionName = normalizeText(input.sessionName)
  if (sessionName) return `Chat · ${sessionName}`
  const aiName = normalizeText(input.aiName)
  if (aiName) return `${aiName} · session`
  return `Chat · ${input.chatSessionId.slice(0, 8)}`
}

export function buildChatSessionViewportState(input: OpenChatSessionViewportInput): ChatSessionViewportState {
  const chatSessionId = normalizeText(input.chatSessionId)
  if (!chatSessionId) {
    throw new Error('chatSessionId is required to open a chat_session viewport')
  }

  return {
    slot_kind: 'chat_session',
    chat_session_id: chatSessionId,
    chat_session_key: normalizeText(input.chatSessionKey) || null,
    relation_kind: input.relationKind || 'unknown',
    parent_chat_session_id: normalizeText(input.parentChatSessionId) || null,
    source_message_id: normalizeText(input.sourceMessageId) || null,
    source_turn_id: normalizeText(input.sourceTurnId) || null,
    source_execution_id: normalizeText(input.sourceExecutionId) || null,
    source_ticket_id: normalizeText(input.sourceTicketId) || null,
    source_activity_pin_id: normalizeText(input.sourceActivityPinId) || null,
    source_opened_from: normalizeText(input.sourceOpenedFrom) || null,
    chat_session_title: fallbackTitle(input),
    session_name: normalizeText(input.sessionName) || null,
    chat_session_ai_instance_id: normalizeText(input.aiInstanceId) || null,
    chat_session_ai_name: normalizeText(input.aiName) || null,
    chat_session_ai_profile_image_url: normalizeText(input.profileImageUrl) || null,
    message_count: typeof input.messageCount === 'number' && Number.isFinite(input.messageCount)
      ? input.messageCount
      : null,
    status: normalizeText(input.status) || null,
    transcript_mode: 'read_only',
    hydrate_policy: 'on_mount',
    read_only: true,
    prevent_parent_merge: true,
  }
}

export function useOpenChatSessionViewport() {
  const createViewportInstance = useStore((state) => state.createViewportInstance)
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()

  return useCallback((input: OpenChatSessionViewportInput): string | null => {
    const state = buildChatSessionViewportState(input)
    const scopedState = applyViewportScopeState(state, resolveViewportScopeForOpen())
    return createViewportInstance('chat_session', scopedState, fallbackTitle(input), { activate: true })
  }, [createViewportInstance, resolveViewportScopeForOpen])
}
