import { useCallback, type Dispatch, type SetStateAction } from 'react'

import apiClient from '../../../../../api/client'
import type { ChatSubscription } from '../../../../../stores/chatStore'
import useStore from '../../../../../stores/useStore'
import type { ChatBlock } from '../../../utils/messageHelpers'
import { streamResume } from '../../../utils/streamChat'
import { appendRuntimeErrorBlock, normalizeRuntimeErrorMessage } from '../../session/sessionRuntimeDiagnostics'
import { resolveHitlDecisionRoute } from '../../session/sessionHitlRequestPolicy'
import { updateHitlRequestBlockStatusByResumeToken } from '../../session/sessionHitlRequestBlockStatus'
import type { CurrentTurnProjectionAction } from '../../streaming/currentTurnProjection'
import type {
  ChatMessage,
  HITLDecisionParams,
  HITLRequest,
  SSEEvent,
  StreamingPhase,
} from '../../types'

interface HitlControllerAI {
  ai_instance_id?: string
}

interface CurrentTurnPatchOptions {
  allowCreate?: boolean
  allowReuseCompletedCurrentTurnOwner?: boolean
  initializeNewTurnState?: boolean
  eventType?: string | null
  projectionAction?: CurrentTurnProjectionAction
  projectionSource?: string
}

interface HitlControllerRefs {
  hitlRequestBySessionRef: { current: Record<string, HITLRequest | null> }
  hitlSubmissionInFlightByTokenRef: { current: Map<string, Promise<unknown>> }
  abortControllersRef: { current: Map<string, AbortController> }
  isMountedRef: { current: boolean }
  startExternalExecutionStreamRef: {
    current: ((params: {
      source: 'chat'
      sessionKey: string
      sessionId: string
      aiInstanceId: string
      aiName?: string
      profileImageUrl?: string | null
      executionId: string
      executionStatus: 'streaming'
      eventsUrl: string
      transcriptOwner: 'chat'
    }) => unknown) | null
  }
}

interface HitlControllerActions {
  resolveSessionKey: () => string
  setHitlSubmitting: Dispatch<SetStateAction<boolean>>
  setHitlForSession: (sessionKey: string, request: HITLRequest | null, visible: boolean) => void
  clearHitlForSessionIfResumeToken: (
    sessionKey: string,
    resumeToken: string,
    nextSubscriptionStatus?: 'idle' | 'streaming'
  ) => boolean
  rememberSettledHitlResumeToken: (sessionKey: string, resumeToken: unknown) => void
  updateChatSubscriptionStatus: (
    sessionKey: string,
    status: 'idle' | 'streaming',
    options: { notify: false }
  ) => void
  setChatLoading: (loading: boolean, sessionKey?: string | null) => void
  setStreamingPhaseForSession: (sessionKey: string, phase: StreamingPhase) => void
  finalizeAssistantTurnForSession: (
    sessionKey?: string | null,
    options?: { eventType?: string | null }
  ) => void
  patchCurrentTurnAssistantMessage: (
    sessionKey: string | null | undefined,
    updater: Partial<ChatMessage> | ((message: ChatMessage) => Partial<ChatMessage> | null),
    options?: CurrentTurnPatchOptions
  ) => unknown
}

interface HitlControllerStreamPorts {
  handleStreamEvent: (event: SSEEvent, sessionKey: string) => void | Promise<void>
}

export interface UseChatHitlControllerParams {
  hitlSubmitting: boolean
  hitlRequest: HITLRequest | null
  currentAI: HitlControllerAI | null
  chatSubscriptionsRecord: Record<string, ChatSubscription>
  refs: HitlControllerRefs
  actions: HitlControllerActions
  stream: HitlControllerStreamPorts
}

export interface UseChatHitlControllerReturn {
  closeHitlPrompt: () => void
  openHitlPrompt: () => void
  handleInlineHitlDecision: (
    resumeToken: string,
    approved: boolean,
    decisionData?: Record<string, unknown> | null
  ) => Promise<unknown>
  handleHitlDecision: (params: HITLDecisionParams) => Promise<void>
}

/** Owns HITL prompt visibility and inline/checkpoint decision submission orchestration only. */
export function useChatHitlController({
  hitlSubmitting,
  hitlRequest,
  currentAI,
  chatSubscriptionsRecord,
  refs,
  actions,
  stream,
}: UseChatHitlControllerParams): UseChatHitlControllerReturn {
  const {
    hitlRequestBySessionRef,
    hitlSubmissionInFlightByTokenRef,
    abortControllersRef,
    isMountedRef,
    startExternalExecutionStreamRef,
  } = refs
  const {
    resolveSessionKey,
    setHitlSubmitting,
    setHitlForSession,
    clearHitlForSessionIfResumeToken,
    rememberSettledHitlResumeToken,
    updateChatSubscriptionStatus,
    setChatLoading,
    setStreamingPhaseForSession,
    finalizeAssistantTurnForSession,
    patchCurrentTurnAssistantMessage,
  } = actions
  const { handleStreamEvent } = stream

  const closeHitlPrompt = useCallback((): void => {
    if (hitlSubmitting) return
    const sessionKey = resolveSessionKey()
    setHitlForSession(
      sessionKey,
      hitlRequestBySessionRef.current[sessionKey] || null,
      false
    )
  }, [hitlRequestBySessionRef, hitlSubmitting, resolveSessionKey, setHitlForSession])

  const openHitlPrompt = useCallback((): void => {
    const sessionKey = resolveSessionKey()
    if (hitlRequestBySessionRef.current[sessionKey]) {
      setHitlForSession(
        sessionKey,
        hitlRequestBySessionRef.current[sessionKey],
        true
      )
    }
  }, [hitlRequestBySessionRef, resolveSessionKey, setHitlForSession])

  const handleInlineHitlDecision = useCallback(
    async (
      resumeToken: string,
      approved: boolean,
      decisionData: {
        modified_input?: string
        modified_args?: Record<string, unknown>
        answer?: Record<string, unknown>
        session_id?: string
        execution_id?: string
      } | null = null
    ): Promise<unknown> => {
      const existingSubmission = hitlSubmissionInFlightByTokenRef.current.get(resumeToken)
      if (existingSubmission) return existingSubmission

      const sessionKey = resolveSessionKey()
      const requestAtSubmission = hitlRequestBySessionRef.current[sessionKey]
      const matchingRequestAtSubmission =
        requestAtSubmission?.resume_token === resumeToken ? requestAtSubmission : null
      const subscriptionAtSubmission = (
        (useStore.getState().chatSubscriptions || {}) as Record<string, ChatSubscription>
      )[sessionKey] || chatSubscriptionsRecord[sessionKey]
      const modifiedArgs =
        decisionData?.modified_args ??
        (typeof decisionData?.modified_input === 'string'
          ? { modified_input: decisionData.modified_input }
          : null)
      // 답변은 modified_args로 접히면 안 된다 — 백엔드가 그걸 도구 인자로 실행한다.
      const answer =
        decisionData?.answer && typeof decisionData.answer === 'object'
          ? decisionData.answer
          : null
      const binding = {
        session_id:
          typeof decisionData?.session_id === 'string' ? decisionData.session_id : undefined,
        execution_id:
          typeof decisionData?.execution_id === 'string'
            ? decisionData.execution_id
            : undefined,
      }

      if (isMountedRef.current) setHitlSubmitting(true)
      const submission = (async (): Promise<unknown> => {
        // Yield once so the token-owned promise is registered before any mocked or
        // transport failure can settle it synchronously.
        await Promise.resolve()
        try {
          const response = await apiClient.resolveHitlDecision(
            resumeToken,
            approved,
            modifiedArgs,
            binding,
            answer
          )
          const responseStatus = typeof response.status === 'string' ? response.status : ''

          if (responseStatus === 'resolved') {
            const normalizedInterruptType = (
              matchingRequestAtSubmission?.interrupt_type ||
              matchingRequestAtSubmission?.input_type ||
              ''
            ).trim().toLowerCase()
            const isQuestionResolution = normalizedInterruptType === 'question'

            if (isQuestionResolution) {
              rememberSettledHitlResumeToken(sessionKey, resumeToken)
              const currentRequest = hitlRequestBySessionRef.current[sessionKey]
              const newerHitlRequestOwnsSession = Boolean(
                currentRequest?.resume_token && currentRequest.resume_token !== resumeToken
              )

              if (!newerHitlRequestOwnsSession) {
                const clearedMatchingRequest = clearHitlForSessionIfResumeToken(
                  sessionKey,
                  resumeToken,
                  'streaming'
                )
                if (!clearedMatchingRequest) {
                  updateChatSubscriptionStatus(sessionKey, 'streaming', { notify: false })
                }

                const liveSubscription = (
                  (useStore.getState().chatSubscriptions || {}) as Record<string, ChatSubscription>
                )[sessionKey]
                const locatorSubscription = liveSubscription || subscriptionAtSubmission
                const resolvedSessionId = (
                  matchingRequestAtSubmission?.session_id ||
                  decisionData?.session_id ||
                  locatorSubscription?.sessionId ||
                  sessionKey
                ).trim()
                const continuationExecutionId = (
                  typeof response.continuation_execution_id === 'string'
                    ? response.continuation_execution_id
                    : ''
                ).trim()
                const resolvedExecutionId = (
                  continuationExecutionId ||
                  matchingRequestAtSubmission?.execution_id ||
                  decisionData?.execution_id ||
                  locatorSubscription?.executionId ||
                  ''
                ).trim()
                const resolvedAiInstanceId = (
                  locatorSubscription?.aiInstanceId ||
                  (typeof currentAI?.ai_instance_id === 'string' ? currentAI.ai_instance_id : '')
                ).trim()
                const resolvedEventsUrl = continuationExecutionId
                  ? `/api/execution/events/${encodeURIComponent(continuationExecutionId)}`
                  : locatorSubscription?.eventsUrl ||
                    (resolvedExecutionId
                      ? `/api/execution/events/${encodeURIComponent(resolvedExecutionId)}`
                      : null)

                if (
                  resolvedSessionId &&
                  resolvedExecutionId &&
                  resolvedAiInstanceId &&
                  resolvedEventsUrl &&
                  (Boolean(continuationExecutionId) || !abortControllersRef.current.has(sessionKey))
                ) {
                  void startExternalExecutionStreamRef.current?.({
                    source: 'chat',
                    sessionKey,
                    sessionId: resolvedSessionId,
                    aiInstanceId: resolvedAiInstanceId,
                    aiName: locatorSubscription?.aiName,
                    profileImageUrl: locatorSubscription?.profileImageUrl || null,
                    executionId: resolvedExecutionId,
                    executionStatus: 'streaming',
                    eventsUrl: resolvedEventsUrl,
                    transcriptOwner: 'chat',
                  })
                }
              }
            }

            patchCurrentTurnAssistantMessage(
              sessionKey,
              (prev) => ({
                blocks: updateHitlRequestBlockStatusByResumeToken(
                  prev.blocks as unknown as ChatBlock[] | null | undefined,
                  resumeToken,
                  approved ? 'approved' : 'rejected',
                ),
              }),
              {
                allowCreate: false,
                allowReuseCompletedCurrentTurnOwner: true,
                eventType: approved ? 'hitl_approved' : 'hitl_rejected',
              }
            )
            console.log('[HITL] Decision resolved:', response)
            return response
          }

          const statusMessage =
            (typeof response.message === 'string' && response.message.trim()) ||
            `The server did not accept this response (${responseStatus || 'unknown status'}).`
          patchCurrentTurnAssistantMessage(
            sessionKey,
            (prev) => ({
              blocks: updateHitlRequestBlockStatusByResumeToken(
                prev.blocks as unknown as ChatBlock[] | null | undefined,
                resumeToken,
                'not_accepted',
                statusMessage,
              ),
            }),
            {
              allowCreate: false,
              allowReuseCompletedCurrentTurnOwner: true,
              eventType: 'hitl_not_accepted',
            }
          )
          const currentRequest = hitlRequestBySessionRef.current[sessionKey]
          if (currentRequest?.resume_token === resumeToken) {
            setHitlForSession(
              sessionKey,
              {
                ...currentRequest,
                status: 'not_accepted',
                status_message: statusMessage,
              },
              true
            )
          }
          console.warn('[HITL] Decision was not accepted:', response)
          return response
        } catch (error) {
          console.error('[HITL] Failed to resolve decision:', error)
          const detail = (error as { response?: { data?: { detail?: unknown } } } | null)
            ?.response?.data?.detail
          const statusMessage = typeof detail === 'string' && detail.trim()
            ? detail.trim()
            : normalizeRuntimeErrorMessage(error)
          // Transport failure does not prove rejection: the decision may already
          // be durable. Keep the same form mounted and token retryable.
          patchCurrentTurnAssistantMessage(
            sessionKey,
            (prev) => ({
              blocks: updateHitlRequestBlockStatusByResumeToken(
                prev.blocks as unknown as ChatBlock[] | null | undefined,
                resumeToken,
                'pending',
                statusMessage,
              ),
            }),
            { allowCreate: false, allowReuseCompletedCurrentTurnOwner: true, eventType: 'hitl_submit_failed' }
          )
          const currentRequest = hitlRequestBySessionRef.current[sessionKey]
          if (currentRequest?.resume_token === resumeToken) {
            setHitlForSession(sessionKey, { ...currentRequest, status_message: statusMessage }, true)
          }
          return { status: 'submission_failed', message: statusMessage }
        } finally {
          hitlSubmissionInFlightByTokenRef.current.delete(resumeToken)
          if (isMountedRef.current) {
            setHitlSubmitting(hitlSubmissionInFlightByTokenRef.current.size > 0)
          }
        }
      })()

      hitlSubmissionInFlightByTokenRef.current.set(resumeToken, submission)
      return submission
    },
    [
      chatSubscriptionsRecord,
      abortControllersRef,
      hitlRequestBySessionRef,
      hitlSubmissionInFlightByTokenRef,
      isMountedRef,
      clearHitlForSessionIfResumeToken,
      currentAI,
      patchCurrentTurnAssistantMessage,
      rememberSettledHitlResumeToken,
      resolveSessionKey,
      setHitlForSession,
      setHitlSubmitting,
      startExternalExecutionStreamRef,
      updateChatSubscriptionStatus,
    ]
  )

  const handleHitlDecision = useCallback(
    async ({ approved, userResponse, answer }: HITLDecisionParams): Promise<void> => {
      // 답변은 registry 토큰으로만 되돌아간다. checkpoint resume 경로는 답변
      // 페이로드를 실을 자리가 없어서, 있으면 조용히 버려진다.
      const hasAnswer = Boolean(answer && Array.isArray(answer.answers))
      const decisionRoute = resolveHitlDecisionRoute(hitlRequest, { hasAnswer })
      if (decisionRoute === 'registry') {
        if (!hitlRequest?.resume_token) {
          console.warn('[HITL] Registry decision is missing resume_token')
          return
        }
        const response = await handleInlineHitlDecision(
          hitlRequest.resume_token,
          approved,
          {
            modified_input: typeof userResponse === 'string' ? userResponse : undefined,
            answer: hasAnswer ? (answer as unknown as Record<string, unknown>) : undefined,
            session_id: hitlRequest.session_id,
            execution_id: hitlRequest.execution_id,
          }
        )
        if ((response as { status?: string } | null)?.status === 'resolved') {
          const sessionKey = resolveSessionKey()
          clearHitlForSessionIfResumeToken(sessionKey, hitlRequest.resume_token)
        }
        return
      }
      if (decisionRoute === 'missing') {
        console.warn('[HITL] Missing checkpoint_id and resume_token for resume')
        return
      }
      const graphCheckpointId = hitlRequest?.checkpoint_id
      if (!graphCheckpointId) {
        console.warn('[HITL] Graph decision is missing checkpoint_id')
        return
      }

      setHitlSubmitting(true)
      const sessionKey = resolveSessionKey()
      setChatLoading(true, sessionKey)
      setStreamingPhaseForSession(sessionKey, {
        phase: 'connecting',
        toolName: null,
        processorName: null,
        step: null,
        startTime: Date.now(),
      })
      updateChatSubscriptionStatus(sessionKey, 'streaming', { notify: false })

      patchCurrentTurnAssistantMessage(
        sessionKey,
        { isStreaming: true },
        {
          allowCreate: true,
          allowReuseCompletedCurrentTurnOwner: true,
          initializeNewTurnState: false,
          eventType: 'hitl_resume',
          projectionAction: 'patchToolLane',
          projectionSource: 'hitl_resume_preflight',
        }
      )

      let shouldClearRequest = true
      try {
        const controller = new AbortController()
        abortControllersRef.current.set(sessionKey, controller)
        await streamResume(
          graphCheckpointId,
          approved,
          userResponse,
          hitlRequest?.execution_id ?? '',
          (event) => handleStreamEvent(event as SSEEvent, sessionKey),
          controller.signal
        )
      } catch (error) {
        shouldClearRequest = false
        if ((error as Error).name !== 'AbortError') {
          console.error('HITL resume error:', error)
          patchCurrentTurnAssistantMessage(
            sessionKey,
            (prev) => ({
              blocks: appendRuntimeErrorBlock(
                prev.blocks as unknown as ChatBlock[] | null | undefined,
                error,
                'hitl_resume'
              ),
            }),
            {
              allowCreate: false,
              allowReuseCompletedCurrentTurnOwner: true,
              eventType: 'execution_error',
            }
          )
        }
      } finally {
        finalizeAssistantTurnForSession(sessionKey, { eventType: 'hitl_resume_finally' })
        if (isMountedRef.current) {
          setHitlSubmitting(false)
        }
        if (shouldClearRequest) {
          setHitlForSession(sessionKey, null, false)
        }
        abortControllersRef.current.delete(sessionKey)
      }
    },
    [
      abortControllersRef,
      clearHitlForSessionIfResumeToken,
      handleInlineHitlDecision,
      handleStreamEvent,
      hitlRequest,
      isMountedRef,
      resolveSessionKey,
      setChatLoading,
      setHitlSubmitting,
      setHitlForSession,
      setStreamingPhaseForSession,
      updateChatSubscriptionStatus,
      finalizeAssistantTurnForSession,
      patchCurrentTurnAssistantMessage,
    ]
  )

  return {
    closeHitlPrompt,
    openHitlPrompt,
    handleInlineHitlDecision,
    handleHitlDecision,
  }
}

export default useChatHitlController
