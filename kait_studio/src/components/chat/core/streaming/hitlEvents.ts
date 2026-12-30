import { isBrowserAuthId, parseBrowserAuthPrompt } from '../../contracts/browserAuth'
import type { ChatBlock } from '../../utils/messageHelpers'
import type { ChatMessage, HITLRequest, SSEEvent, SSEEventData } from '../types'
import type { CurrentTurnProjectionMessageUpdater } from './currentTurnProjection'
import {
  resolveDurableTransitionWatermark,
  validateDurableTransitionEvidence,
} from '../../../../services/durableTransitionEvidence'

interface HitlEventContext {
  event: SSEEvent
  eventType: string | null | undefined
  data: SSEEventData | undefined
  resolvedSessionKey: string
  debugMode: boolean
  updateLastChatMessage: (updater: unknown, sessionKey?: string | null) => void
  applyCurrentTurnProjectionAction?: CurrentTurnProjectionMessageUpdater
  registerHitlRequest: (
    incoming: Partial<HITLRequest> | null,
    sessionKey?: string | null,
    options?: { reveal?: boolean }
  ) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  setHitlForSession: (sessionKey: string, request: HITLRequest | null, visible: boolean) => void
  clearHitlForSessionIfResumeToken?: (
    sessionKey: string,
    resumeToken: string,
    nextSubscriptionStatus?: 'idle' | 'streaming'
  ) => boolean
}

function patchHitlToolLane(
  context: Pick<HitlEventContext, 'eventType' | 'resolvedSessionKey' | 'updateLastChatMessage' | 'applyCurrentTurnProjectionAction'>,
  updater: unknown,
  source = 'hitl_events'
): void {
  if (context.applyCurrentTurnProjectionAction) {
    context.applyCurrentTurnProjectionAction('patchToolLane', updater, context.resolvedSessionKey, {
      eventType: context.eventType || null,
      source,
    })
    return
  }
  context.updateLastChatMessage(updater, context.resolvedSessionKey)
}

function appendTextBlock(
  context: Pick<HitlEventContext, 'eventType' | 'resolvedSessionKey' | 'updateLastChatMessage' | 'applyCurrentTurnProjectionAction'>,
  content: string
): void {
  patchHitlToolLane(
    context,
    (prev: Partial<ChatMessage>) => ({
      blocks: [
        ...((prev.blocks as unknown as ChatBlock[]) || []),
        {
          type: 'content',
          content,
          timestamp: new Date().toISOString(),
        } as unknown as ChatBlock,
      ],
    }),
    'hitl_events_debug_text'
  )
}

function handleHitlApproved(context: HitlEventContext): boolean {
  patchHitlToolLane(
    context,
    (prev: Partial<ChatMessage>) => {
      const blocks = [...((prev.blocks as unknown as ChatBlock[]) || [])]
      for (let i = blocks.length - 1; i >= 0; i -= 1) {
        const blockToken =
          (blocks[i] as { resume_token?: string; resumeToken?: string }).resume_token ||
          (blocks[i] as { resume_token?: string; resumeToken?: string }).resumeToken
        if (
          (blocks[i] as { type: string }).type === 'hitl_request' &&
          !(blocks[i] as { browser_auth?: unknown }).browser_auth &&
          blockToken === context.data?.resume_token &&
          (blocks[i] as { status?: string }).status === 'pending'
        ) {
          blocks[i] = { ...blocks[i], status: 'approved' } as unknown as ChatBlock
          break
        }
      }
      return { blocks }
    }
  )
  return true
}

function handleHitlRejectedOrTimeout(context: HitlEventContext): boolean {
  const rejectedToolName = context.data?.tool_name as string
  patchHitlToolLane(
    context,
    (prev: Partial<ChatMessage>) => {
      const blocks = [...((prev.blocks as unknown as ChatBlock[]) || [])]
      for (let i = blocks.length - 1; i >= 0; i -= 1) {
        const blockToken =
          (blocks[i] as { resume_token?: string; resumeToken?: string }).resume_token ||
          (blocks[i] as { resume_token?: string; resumeToken?: string }).resumeToken
        if (
          (blocks[i] as { type: string }).type === 'hitl_request' &&
          !(blocks[i] as { browser_auth?: unknown }).browser_auth &&
          blockToken === context.data?.resume_token &&
          (blocks[i] as { status?: string }).status === 'pending'
        ) {
          blocks[i] = {
            ...blocks[i],
            status: context.eventType === 'hitl_timeout' ? 'timeout' : 'rejected',
          } as unknown as ChatBlock
          break
        }
      }

      if (rejectedToolName) {
        for (let i = blocks.length - 1; i >= 0; i -= 1) {
          const block = blocks[i]
          if (block.type === 'tool_call' && 'toolName' in block && block.toolName === rejectedToolName && !block.result) {
            blocks[i] = {
              ...block,
              status: 'cancelled',
              completed: false,
            }
            break
          }
        }
      }

      return { blocks }
    }
  )
  const resumeToken = context.data?.resume_token
  if (typeof resumeToken === 'string' && resumeToken.trim()) {
    context.clearHitlForSessionIfResumeToken?.(context.resolvedSessionKey, resumeToken)
  }
  return true
}

function admitsActionableHitl(context: HitlEventContext): boolean {
  const evidence = validateDurableTransitionEvidence(context.data, {
    purpose: 'hitl',
    executionId:
      context.data?.execution_id ||
      (context.event as { execution_id?: string })?.execution_id,
    sessionId: context.data?.session_id || context.resolvedSessionKey,
    turnId: context.data?.turn_id,
    journalWatermark: resolveDurableTransitionWatermark(context.data),
  })
  if (evidence.accepted) return true

  context.setChatLoading(false, context.resolvedSessionKey)
  if (context.debugMode) {
    appendTextBlock(context, `HITL evidence pending: ${evidence.reason}`)
  }
  return false
}

function projectBrowserAuth(context: HitlEventContext): boolean {
  const data = context.data as Record<string, unknown> | undefined
  const raw = data?.browser_auth
  if (raw == null) return false
  // Versioned offers must not fall through to the legacy live credential card.
  // Supported durable offers are resolved by their canonical tool result and owner-scoped GET.
  if (data?.lifecycle !== undefined) return true
  const prompt = parseBrowserAuthPrompt(raw)
  if (!prompt || ((prompt.kind === 'official_login' || prompt.kind === 'managed_login') && context.eventType !== 'hitl_request')) return true
  const envelopeExecutionId = (context.event as { execution_id?: string }).execution_id
  if (context.eventType === 'hitl_request' && (
    data?.interrupt_type !== 'browser_auth' ||
    !(prompt.kind === 'official_login' ? data.status === 'available' :
      data.status === 'pending' || ((prompt.kind === 'login' || prompt.kind === 'managed_login') && data.status === 'cancelled') ||
        (prompt.kind === 'managed_login' && data.status === 'verified')) ||
    !isBrowserAuthId(data.request_id) || !isBrowserAuthId(data.execution_id) ||
    !isBrowserAuthId(data.session_id) || data.session_id !== context.resolvedSessionKey ||
    (envelopeExecutionId && envelopeExecutionId !== data.execution_id)
  )) return true
  patchHitlToolLane(context, (prev: Partial<ChatMessage>) => {
    const blocks = (prev.blocks || []) as ChatBlock[]
    if (context.eventType === 'hitl_request' && (data?.status === 'cancelled' || data?.status === 'verified')) {
      const settledStatus = data.status === 'verified' ? 'approved' as const : 'cancelled' as const
      return { blocks: blocks.map(block => (
        block.type === 'hitl_request' && 'status' in block && block.status === 'pending' && 'browser_auth' in block &&
        parseBrowserAuthPrompt(block.browser_auth)?.challenge_id === prompt.challenge_id &&
        parseBrowserAuthPrompt(block.browser_auth)?.kind === prompt.kind
      ) ? { ...block, status: settledStatus } : block) }
    }
    if (blocks.some(block => block.type === 'hitl_request' && 'browser_auth' in block && parseBrowserAuthPrompt(block.browser_auth)?.challenge_id === prompt.challenge_id)) return { blocks }
    return { blocks: [...blocks, { type: 'hitl_request', browser_auth: prompt, status: 'pending', timestamp: new Date().toISOString() }] }
  }, 'browser_auth_prompt')
  if (prompt.kind !== 'official_login' && data?.status === 'pending') context.setChatLoading(false, context.resolvedSessionKey)
  return true
}
function handleAwaitingInput(context: HitlEventContext): boolean {
  if (!admitsActionableHitl(context)) return true
  if (projectBrowserAuth(context)) return true
  const prompt =
    (context.data?.prompt as string) ||
    (context.data?.message as string) ||
    'Approval required.'
  context.registerHitlRequest(
    {
      checkpoint_id: context.data?.checkpoint_id,
      issuer: context.data?.issuer as string,
      execution_id:
        (context.data?.execution_id as string) ||
        (context.event as { execution_id?: string })?.execution_id,
      interrupt_type: context.data?.interrupt_type,
      input_type: context.data?.input_type,
      message: prompt,
      choices: context.data?.choices as string[],
      // 질문 인터럽트는 questions가 곧 본문이다. 여기서 빠지면 리뷰 표면이
      // 선택지 없는 승인 카드로 떨어진다.
      questions: context.data?.questions,
      pending_output: context.data?.pending_output,
      tool_name: context.data?.tool_name,
      skeleton_args: context.data?.skeleton_args as Record<string, unknown>,
      risk_level: context.data?.risk_level as string,
      resume_token: context.data?.resume_token,
      source_node_id:
        (context.data?.node_id as string) || (context.data?.source_node_id as string),
      continue_node_id: context.data?.continue_node_id as string,
      reject_node_id: context.data?.reject_node_id as string,
      timeout_seconds: context.data?.timeout_seconds as number,
      session_id: context.data?.session_id,
    },
    context.resolvedSessionKey
  )
  context.setChatLoading(false, context.resolvedSessionKey)
  if (context.debugMode) {
    appendTextBlock(
      context,
      `HITL Wait: ${prompt}`
    )
  }
  return true
}

export function handleHitlStreamEvent(context: HitlEventContext): boolean {
  switch (context.eventType) {
    case 'execution_resumed': {
      const resumeToken = context.data?.resume_token
      if (typeof resumeToken === 'string' && resumeToken.trim()) {
        context.clearHitlForSessionIfResumeToken?.(
          context.resolvedSessionKey,
          resumeToken,
          'streaming'
        )
      } else {
        context.setHitlForSession(context.resolvedSessionKey, null, false)
      }
      return true
    }
    case 'execution_rejected':
      appendTextBlock(
        context,
        (context.data?.message as string) || 'Approval rejected.'
      )
      return true
    case 'hitl_request':
      // Login cards are live projections. Key/submit validity does not depend on this stream.
      return projectBrowserAuth(context)
    case 'hitl_required':
      if (!admitsActionableHitl(context)) return true
      if (projectBrowserAuth(context)) return true
      context.registerHitlRequest(
        {
          checkpoint_id: context.data?.checkpoint_id,
      issuer: context.data?.issuer as string,
          execution_id:
            (context.data?.execution_id as string) ||
            (context.event as { execution_id?: string })?.execution_id,
          interrupt_type: context.data?.interrupt_type ?? 'approval',
          input_type: context.data?.input_type,
          message:
            (context.data?.message as string) ||
            (context.data?.reason as string) ||
            'Approval required.',
          choices: context.data?.choices as string[],
          questions: context.data?.questions,
          pending_output: context.data?.pending_output,
          tool_name: context.data?.tool_name,
          skeleton_args:
            (context.data?.skeleton_args as Record<string, unknown>) ||
            (context.data?.tool_args as Record<string, unknown>),
          risk_level: context.data?.risk_level as string,
          resume_token: context.data?.resume_token,
          source_node_id:
            (context.data?.node_id as string) || (context.data?.source_node_id as string),
          continue_node_id: context.data?.continue_node_id as string,
          reject_node_id: context.data?.reject_node_id as string,
          timeout_seconds: context.data?.timeout_seconds as number,
          session_id: context.data?.session_id,
        },
        context.resolvedSessionKey
      )
      context.setChatLoading(false, context.resolvedSessionKey)
      return true
    case 'hitl_approved':
      return handleHitlApproved(context)
    case 'hitl_rejected':
    case 'hitl_timeout':
      return handleHitlRejectedOrTimeout(context)
    case 'awaiting_input':
    case 'interrupt_requested':
    case 'execution_paused':
      return handleAwaitingInput(context)
    default:
      return false
  }
}
