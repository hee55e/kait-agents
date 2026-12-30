import { SyncTarget, type SyncEvent } from '../../eventBus'
import apiClient from '../../../api/client'
import { buildChatMessagesFromHistory } from '../../../components/chat/core/session/historyBuilder'
import type { HistoryMessage } from '../../../components/chat/core/types'
import type { AIInstanceItem, MainStore, StoreApiType } from '../types'
import {
  log,
  normalizeTriggerDeliveryStatus,
  normalizeTriggerExecutionStatus,
  normalizeText,
  toChatSubscriptionStatus,
} from '../utils'

const TERMINAL_EXECUTION_STATUSES = new Set(['completed', 'error', 'hitl'])
const TERMINAL_DELIVERY_STATUSES = new Set(['persisted', 'failed'])
const ACTIVE_RUNTIME_CHAT_STATUSES = new Set(['pending', 'queued', 'running', 'streaming'])
const EXTERNAL_RUNTIME_SOURCES = new Set(['trigger', 'delegation'])
const RUNTIME_SUBSCRIPTION_SOURCES = new Set(['chat', 'trigger', 'delegation'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function resolvePlanningProjection(data: Record<string, unknown>): Record<string, unknown> | null {
  const direct = data.planning_projection ?? data.planningProjection
  return isRecord(direct) ? direct : null
}

function findAIInstanceMeta(
  aiInstances: AIInstanceItem[] | undefined,
  aiInstanceId: string
): AIInstanceItem | undefined {
  if (!Array.isArray(aiInstances)) return undefined
  return aiInstances.find((item) => item?.ai_instance_id === aiInstanceId)
}

function hasOwn(data: Record<string, unknown>, key: string): boolean {
  return Object.prototype.hasOwnProperty.call(data, key)
}

function resolveSubscriptionProfileImageUrl(
  data: Record<string, unknown>,
  aiMeta: AIInstanceItem | undefined,
  existingProfileImageUrl?: unknown,
  options?: { allowExistingReuse?: boolean }
): string | null {
  const hasExplicitProfileImage = hasOwn(data, 'profile_image_url') || hasOwn(data, 'profileImageUrl')
  if (hasExplicitProfileImage) {
    return normalizeText(data.profile_image_url ?? data.profileImageUrl) || null
  }

  if (aiMeta) {
    return normalizeText(aiMeta.profile_image_url) || null
  }

  if (options?.allowExistingReuse) {
    return normalizeText(existingProfileImageUrl) || null
  }

  return null
}

type ChatSubscriptionSnapshot = NonNullable<MainStore['chatSubscriptions']>[string]

function resolveRuntimeAiInstanceId(
  data: Record<string, unknown>,
  existingSubscription?: ChatSubscriptionSnapshot
): string {
  // The activity-bar subscription profile is the execution target AI, not the
  // viewport/state-event owner projection. owner_profile_id/owner_id may point
  // at the caller/orchestrator scope, so they are legacy fallbacks only.
  return (
    normalizeText(data.target_ai_id) ||
    normalizeText(data.target_ai_instance_id) ||
    normalizeText(data.ai_instance_id) ||
    normalizeText(data.bound_ai_id) ||
    normalizeText(data.bound_ai_instance_id) ||
    normalizeText(existingSubscription?.aiInstanceId) ||
    normalizeText(data.owner_profile_id) ||
    normalizeText(data.owner_id) ||
    ''
  )
}

function resolveExternalEventAiInstanceId(data: Record<string, unknown>): string {
  return (
    normalizeText(data.target_ai_id) ||
    normalizeText(data.target_ai_instance_id) ||
    normalizeText(data.ai_instance_id) ||
    normalizeText(data.bound_ai_id) ||
    normalizeText(data.bound_ai_instance_id) ||
    ''
  )
}

function extractRuntimeExecutionIds(data: Record<string, unknown>): string[] {
  const rawIds = Array.isArray(data.runtime_active_execution_ids)
    ? data.runtime_active_execution_ids
    : []
  return rawIds
    .map((value) => normalizeText(value))
    .filter((value): value is string => Boolean(value))
}

function toHistoryMessages(messages: Awaited<ReturnType<typeof apiClient.getSessionHistory>>): HistoryMessage[] {
  return messages.flatMap((message) => {
    const record: Record<string, unknown> = isRecord(message) ? message : {}
    const messageId = normalizeText(message.message_id) || normalizeText(message.id)
    const timestamp = normalizeText(message.timestamp) || normalizeText(message.created_at)
    if (!messageId || !timestamp) return []

    return [{
      message_id: messageId,
      sender_type: normalizeText(message.sender_type) || undefined,
      role: normalizeText(message.role) || undefined,
      content: message.content as HistoryMessage['content'],
      message_metadata: isRecord(message.message_metadata)
        ? message.message_metadata
        : (isRecord(message.metadata) ? message.metadata : undefined),
      tool_calls: Array.isArray(record.tool_calls)
        ? record.tool_calls.filter(isRecord)
        : undefined,
      tool_call_id: normalizeText(record.tool_call_id) || null,
      processor_pipeline: Array.isArray(record.processor_pipeline)
        ? record.processor_pipeline.filter(isRecord)
        : undefined,
      timestamp,
    }]
  })
}

function extractRuntimeActiveCount(data: Record<string, unknown>, executionIds: string[]): number {
  if (executionIds.length > 0) return executionIds.length
  const rawCount = data.runtime_active_count
  if (typeof rawCount === 'number' && Number.isFinite(rawCount)) {
    return Math.max(0, Math.trunc(rawCount))
  }
  return 0
}

function resolveRuntimeSubscriptionSource(
  existingSource: string,
  runtimeSource: string,
  runtimeExecutionSource: string | null
): 'chat' | 'trigger' | 'delegation' {
  if (EXTERNAL_RUNTIME_SOURCES.has(existingSource)) {
    return existingSource as 'trigger' | 'delegation'
  }
  if (runtimeExecutionSource && RUNTIME_SUBSCRIPTION_SOURCES.has(runtimeExecutionSource)) {
    return runtimeExecutionSource as 'chat' | 'trigger' | 'delegation'
  }
  if (runtimeSource.startsWith('trigger_')) {
    return 'trigger'
  }
  return 'chat'
}

function extractRuntimeExecutionSource(
  data: Record<string, unknown>,
  executionId: string
): 'chat' | 'trigger' | 'delegation' | null {
  const sourceMap =
    data.runtime_active_execution_sources &&
    typeof data.runtime_active_execution_sources === 'object' &&
    !Array.isArray(data.runtime_active_execution_sources)
      ? (data.runtime_active_execution_sources as Record<string, unknown>)
      : null
  const sourceFromMap = executionId && sourceMap
    ? normalizeText(sourceMap[executionId])
    : null
  if (sourceFromMap && RUNTIME_SUBSCRIPTION_SOURCES.has(sourceFromMap)) {
    return sourceFromMap as 'chat' | 'trigger' | 'delegation'
  }

  const runtimeExecutionSource = normalizeText(data.runtime_execution_source)
  if (runtimeExecutionSource && RUNTIME_SUBSCRIPTION_SOURCES.has(runtimeExecutionSource)) {
    return runtimeExecutionSource as 'chat' | 'trigger' | 'delegation'
  }

  return null
}

function findMatchingRuntimeSubscription(
  chatSubscriptions: MainStore['chatSubscriptions'] | undefined,
  sessionId: string,
  executionId: string
): {
  subscriptionKey: string
  subscription: NonNullable<MainStore['chatSubscriptions']>[string]
} | null {
  if (!chatSubscriptions) return null

  const direct = chatSubscriptions[sessionId]
  if (direct) {
    return {
      subscriptionKey: sessionId,
      subscription: direct,
    }
  }

  if (!executionId) return null

  for (const [subscriptionKey, subscription] of Object.entries(chatSubscriptions)) {
    const subscriptionExecutionId =
      normalizeText(subscription?.executionId) || normalizeText(subscription?.ticketId)
    if (subscriptionExecutionId !== executionId) continue
    return {
      subscriptionKey,
      subscription,
    }
  }

  return null
}

export function createSessionsSyncHandler(
  store: StoreApiType<MainStore>
): (event: SyncEvent) => void {
  const inFlightHydration = new Set<string>()
  const lastHydrationSignatureBySession = new Map<string, string>()

  const hydrateTerminalSessionHistory = async (
    data: Record<string, unknown>,
    sessionId: string,
    executionStatus: string,
    deliveryStatus: string
  ): Promise<void> => {
    const executionId = normalizeText(data.execution_id) || normalizeText(data.ticket_id) || ''
    const source = normalizeText(data.source) || ''
    const messageCount = typeof data.message_count === 'number' && Number.isFinite(data.message_count)
      ? String(data.message_count)
      : ''
    const signature = [source, sessionId, executionId, executionStatus, deliveryStatus, messageCount].join('|')

    if (lastHydrationSignatureBySession.get(sessionId) === signature) return
    if (inFlightHydration.has(sessionId)) return

    inFlightHydration.add(sessionId)
    try {
      const historyResult = await apiClient.getSessionHistory(sessionId)
      const historyItems = toHistoryMessages(historyResult)
      const chatMessages = buildChatMessagesFromHistory(historyItems)

      const state = store.getState()
      state.setChatMessages?.(chatMessages, sessionId)
      lastHydrationSignatureBySession.set(sessionId, signature)

      if (typeof window !== 'undefined') {
        window.dispatchEvent(
          new CustomEvent('kait:session-terminal-sync', {
            detail: {
              sessionId,
              source,
              executionId: executionId || null,
              executionStatus,
              deliveryStatus,
              hydratedAt: Date.now(),
            },
          })
        )
      }
    } catch (error) {
      console.warn('[StoreSync] Failed to hydrate terminal session history:', error)
    } finally {
      inFlightHydration.delete(sessionId)
    }
  }

  return (event: SyncEvent): void => {
    log(SyncTarget.SESSIONS, event.action, event)
    const state = store.getState()
    const {
      markSessionSync,
      subscribeChatSession,
      aiInstances,
      chatSubscriptions,
      migrateSessionKey,
      migrateChatSubscriptionKey,
      activeSessionKey,
      setActiveSessionKey,
      setSessionId,
      setSessionPlanningProjection,
      clearSessionPlanningProjection,
    } = state
    markSessionSync?.(event.eventType, event.data)

    const data =
      event.data && typeof event.data === 'object' && !Array.isArray(event.data)
        ? (event.data as Record<string, unknown>)
        : null
    if (!data) return

    const eventSessionId = normalizeText(data.session_id) || normalizeText(event.resource_id)
    if (event.action === 'deleted' && eventSessionId) {
      clearSessionPlanningProjection?.(eventSessionId)
    }
    const planningProjection = resolvePlanningProjection(data)
    if (eventSessionId && planningProjection) {
      setSessionPlanningProjection?.(eventSessionId, planningProjection as any)
    }

    if (!subscribeChatSession) return

    const eventTarget = normalizeText(data.target)?.toLowerCase() || ''
    const runtimeKind = normalizeText(data.runtime_kind)?.toLowerCase() || ''
    const isRuntimeStateUpdate =
      event.eventType === 'state_update' &&
      eventTarget === 'sessions' &&
      runtimeKind === 'execution_runtime'
    if (isRuntimeStateUpdate) {
      const sessionId = normalizeText(data.session_id)
      if (!sessionId) return

      const executionIds = extractRuntimeExecutionIds(data)
      const activeCount = extractRuntimeActiveCount(data, executionIds)
      const latestExecutionId = executionIds[executionIds.length - 1]
      const matchedSubscription = findMatchingRuntimeSubscription(
        chatSubscriptions,
        sessionId,
        latestExecutionId || ''
      )
      const existingSubscriptionKey = matchedSubscription?.subscriptionKey || sessionId
      const existingSubscription = matchedSubscription?.subscription
      const existingSource = normalizeText(existingSubscription?.source)
      const runtimeSource = normalizeText(data.runtime_source) || ''
      const runtimeExecutionSource = extractRuntimeExecutionSource(data, latestExecutionId || '')
      const nextSource = resolveRuntimeSubscriptionSource(
        existingSource || '',
        runtimeSource,
        runtimeExecutionSource
      )
      const aiInstanceId = resolveRuntimeAiInstanceId(data, existingSubscription)
      if (!aiInstanceId && !existingSubscription) return

      const existingSubscriptionAiInstanceId = normalizeText(existingSubscription?.aiInstanceId)
      const canReuseExistingAIProfile = Boolean(
        existingSubscriptionAiInstanceId && existingSubscriptionAiInstanceId === aiInstanceId
      )
      const aiMeta = aiInstanceId ? findAIInstanceMeta(aiInstances, aiInstanceId) : undefined
      const aiName =
        normalizeText(data.ai_name) ||
        (canReuseExistingAIProfile ? normalizeText(existingSubscription?.aiName) : '') ||
        normalizeText(aiMeta?.name)
      const sessionName =
        normalizeText(data.session_name) ||
        normalizeText(data.sessionName) ||
        normalizeText(data.name) ||
        normalizeText(existingSubscription?.sessionName)
      const profileImageUrl = resolveSubscriptionProfileImageUrl(
        data,
        aiMeta,
        existingSubscription?.profileImageUrl,
        { allowExistingReuse: canReuseExistingAIProfile }
      )

      if (existingSubscriptionKey !== sessionId) {
        migrateSessionKey?.(existingSubscriptionKey, sessionId)
        migrateChatSubscriptionKey?.(existingSubscriptionKey, sessionId)
        if (activeSessionKey === existingSubscriptionKey) {
          setActiveSessionKey?.(sessionId)
          setSessionId?.(sessionId)
        }
      }

      if (activeCount > 0) {
        const eventsUrl = normalizeText(data.events_url) || (
          latestExecutionId ? `/api/execution/events/${latestExecutionId}` : null
        )
        const statusUrl = normalizeText(data.status_url) || (
          latestExecutionId ? `/api/execution/status/${latestExecutionId}` : null
        )
        const existingStatus = normalizeText(existingSubscription?.status) || 'idle'
        const shouldSyncRuntimeSubscription =
          !existingSubscription ||
          existingSource !== nextSource ||
          existingSubscription.sessionId !== sessionId ||
          normalizeText(existingSubscription.aiInstanceId) !== aiInstanceId ||
          normalizeText(existingSubscription.aiName) !== aiName ||
          normalizeText(existingSubscription.sessionName) !== sessionName ||
          normalizeText(existingSubscription.profileImageUrl) !== normalizeText(profileImageUrl) ||
          normalizeText(existingSubscription.executionId) !== latestExecutionId ||
          normalizeText(existingSubscription.eventsUrl) !== eventsUrl ||
          normalizeText(existingSubscription.statusUrl) !== statusUrl ||
          existingStatus !== 'streaming' ||
          Boolean(existingSubscription.notify)
        if (!shouldSyncRuntimeSubscription) return

        subscribeChatSession({
          sessionKey: sessionId,
          sessionId,
          aiInstanceId: aiInstanceId || '',
          aiName,
          sessionName: sessionName || null,
          profileImageUrl,
          source: nextSource,
          executionId: latestExecutionId || undefined,
          eventsUrl,
          statusUrl,
          ...(nextSource === 'trigger' || nextSource === 'delegation'
            ? { transcriptOwner: 'chat' as const }
            : {}),
          status: 'streaming',
          executionStatus: 'streaming',
          deliveryStatus: undefined,
          messageCount: undefined,
          notify: false,
        })
        return
      }

      if (!existingSubscription || existingSource !== 'chat') return
      const existingStatus = normalizeText(existingSubscription.status) || 'idle'
      if (!ACTIVE_RUNTIME_CHAT_STATUSES.has(existingStatus) && !existingSubscription.notify) return

      // `state_update(active_count=0)` is a weak runtime hint, not terminal authority.
      // Chat completion must converge from stronger evidence such as explicit terminal
      // execution snapshots, terminal delivery updates, or the mounted chat runtime's
      // own reconciliation path.
      return
    }

    const source = normalizeText(data.source)
    const isTriggerSource = source === 'trigger'
    const isDelegationSource = source === 'delegation'
    if (!isTriggerSource && !isDelegationSource) return

    const aiInstanceId = resolveExternalEventAiInstanceId(data)
    if (!aiInstanceId) return

    const sessionId = normalizeText(data.session_id)
    const triggerId = isTriggerSource ? normalizeText(data.trigger_id) : undefined
    const executionId = normalizeText(data.execution_id) || normalizeText(data.ticket_id)
    const eventsUrl = normalizeText(data.events_url) || (
      executionId ? `/api/execution/events/${executionId}` : null
    )
    const statusUrl = normalizeText(data.status_url) || (
      executionId ? `/api/execution/status/${executionId}` : null
    )
    const delegationExecutionId = isDelegationSource
      ? executionId
      : undefined
    const fallbackSessionKey = isDelegationSource
      ? `delegation:${aiInstanceId}:${delegationExecutionId || 'session'}`
      : `trigger:${aiInstanceId}:${triggerId || 'session'}`
    const matchedExternalSubscription = findMatchingRuntimeSubscription(
      chatSubscriptions,
      sessionId || '',
      executionId || ''
    )
    const sessionKey = sessionId || fallbackSessionKey

    const aiMeta = findAIInstanceMeta(aiInstances, aiInstanceId)
    const aiName = normalizeText(data.ai_name) || normalizeText(aiMeta?.name)
    const sessionName =
      normalizeText(data.session_name) ||
      normalizeText(data.sessionName) ||
      normalizeText(data.name)
    const profileImageUrl = resolveSubscriptionProfileImageUrl(data, aiMeta)

    const migrationSourceKey = matchedExternalSubscription?.subscriptionKey || fallbackSessionKey
    if (migrationSourceKey !== sessionKey && chatSubscriptions?.[migrationSourceKey]) {
      migrateSessionKey?.(migrationSourceKey, sessionKey)
      migrateChatSubscriptionKey?.(migrationSourceKey, sessionKey)
      if (activeSessionKey === migrationSourceKey) {
        setActiveSessionKey?.(sessionKey)
        setSessionId?.(sessionId || null)
      }
    }

    const executionStatus = normalizeTriggerExecutionStatus(
      normalizeText(data.execution_status) || normalizeText(data.trigger_status),
      'completed'
    )
    const status = toChatSubscriptionStatus(executionStatus)
    const defaultDeliveryStatus = executionStatus === 'completed'
      ? 'persisted'
      : executionStatus === 'error'
        ? 'failed'
        : 'pending'
    const deliveryStatus = normalizeTriggerDeliveryStatus(
      normalizeText(data.delivery_status),
      defaultDeliveryStatus
    )
    const notify = typeof data.notify === 'boolean'
      ? data.notify
      : executionStatus !== 'streaming' && executionStatus !== 'queued'
    const messageCount = typeof data.message_count === 'number' && Number.isFinite(data.message_count)
      ? data.message_count
      : undefined

    const isTerminalEvent =
      TERMINAL_EXECUTION_STATUSES.has(executionStatus) ||
      TERMINAL_DELIVERY_STATUSES.has(deliveryStatus)
    if (sessionId && isTerminalEvent) {
      void hydrateTerminalSessionHistory(data, sessionId, executionStatus, deliveryStatus)
    }

    subscribeChatSession({
      sessionKey,
      sessionId: sessionId || null,
      aiInstanceId,
      aiName,
      sessionName: sessionName || null,
      profileImageUrl,
      source: isDelegationSource ? 'delegation' : 'trigger',
      triggerId: triggerId || undefined,
      executionId: executionId || undefined,
      eventsUrl,
      statusUrl,
      ...((isTriggerSource || isDelegationSource) && sessionId
        ? { transcriptOwner: 'chat' as const }
        : {}),
      status,
      executionStatus,
      deliveryStatus,
      messageCount,
      notify,
    })
  }
}
