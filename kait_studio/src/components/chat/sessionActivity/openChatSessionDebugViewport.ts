import { useCallback } from 'react'

import useStore from '../../../stores/useStore'
import { useResolveChatViewportScopeForOpen } from '../ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../core/viewportScope'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

export interface OpenChatSessionDebugViewportInput {
  debugTargetChatSessionId: string
  debugTargetChatSessionKey?: string | null
  debugTargetViewportId?: string | null
  debugTargetTitle?: string | null
  parentChatSessionId?: string | null
  relationKind?: 'parent' | 'worker' | 'related' | 'unknown'
  sourceOpenedFrom?: 'session_activity_pin' | 'chat_session_viewport' | 'debug_panel' | 'dev_shortcut' | string
  sourceExecutionId?: string | null
  sourceTicketId?: string | null
}

export interface ChatSessionDebugViewportState {
  slot_kind: 'chat_session_debug'
  debug_target_chat_session_id: string
  debug_target_chat_session_key?: string | null
  debug_target_viewport_id?: string | null
  debug_target_title?: string | null
  relation_kind: 'parent' | 'worker' | 'related' | 'unknown'
  parent_chat_session_id?: string | null
  source_opened_from: string
  source_execution_id?: string | null
  source_ticket_id?: string | null
  [key: string]: unknown
}

export function buildChatSessionDebugViewportState(input: OpenChatSessionDebugViewportInput): ChatSessionDebugViewportState {
  const targetSessionId = normalizeText(input.debugTargetChatSessionId)
  if (!targetSessionId) {
    throw new Error('debugTargetChatSessionId is required to open a chat_session_debug viewport')
  }
  return {
    slot_kind: 'chat_session_debug',
    debug_target_chat_session_id: targetSessionId,
    debug_target_chat_session_key: normalizeText(input.debugTargetChatSessionKey) || null,
    debug_target_viewport_id: normalizeText(input.debugTargetViewportId) || null,
    debug_target_title: normalizeText(input.debugTargetTitle) || null,
    relation_kind: input.relationKind || 'unknown',
    parent_chat_session_id: normalizeText(input.parentChatSessionId) || null,
    source_opened_from: normalizeText(input.sourceOpenedFrom) || 'session_activity_pin',
    source_execution_id: normalizeText(input.sourceExecutionId) || null,
    source_ticket_id: normalizeText(input.sourceTicketId) || null,
  }
}

export function useOpenChatSessionDebugViewport() {
  const createViewportInstance = useStore((state) => state.createViewportInstance)
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()

  return useCallback((input: OpenChatSessionDebugViewportInput): string | null => {
    const state = buildChatSessionDebugViewportState(input)
    const scopedState = applyViewportScopeState(state, resolveViewportScopeForOpen())
    const title = state.debug_target_title
      ? `Debug · ${state.debug_target_title}`
      : `Debug · ${state.debug_target_chat_session_id.slice(0, 8)}`
    return createViewportInstance('chat_session_debug', scopedState, title, { activate: true })
  }, [createViewportInstance, resolveViewportScopeForOpen])
}
