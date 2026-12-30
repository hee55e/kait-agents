import { memo, useCallback, useMemo } from 'react'
import { shallow } from 'zustand/shallow'

import { useTranslation } from '../../../locales'
import useStore from '../../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import {
  useOpenChatSessionViewport,
  useSessionActivity,
} from '../../chat/sessionActivity'
import {
  buildSessionCollaborationEntities,
  resolveSessionObservationPresentation,
  type SessionCollaborationEntity,
} from './sessionCollaborationModel'
import SessionCollaborationPanelView from './SessionCollaborationPanelView'

export interface SessionCollaborationPanelProps {
  sessionId: string
  sessionName?: string | null
  currentAIId: string
  currentAIName: string
  currentAIProfileImageUrl?: string | null
  enabled?: boolean
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readRecordText(record: Record<string, unknown> | null, key: string): string {
  return normalizeText(record?.[key])
}

function resolveUserName(
  user: Record<string, unknown> | null,
  fallbackName: string,
): string {
  const fullName = readRecordText(user, 'full_name')
  if (fullName) return fullName

  const username = readRecordText(user, 'username')
  if (username) return username

  const email = readRecordText(user, 'email')
  if (email.includes('@')) return email.split('@')[0]?.trim() || fallbackName
  return email || fallbackName
}

function SessionCollaborationPanel({
  sessionId,
  sessionName = null,
  currentAIId,
  currentAIName,
  currentAIProfileImageUrl = null,
  enabled = true,
}: SessionCollaborationPanelProps) {
  const { t } = useTranslation()
  const {
    auth,
    subscribeChatSession,
    unsubscribeChatSession,
    markChatSubscriptionSeen,
  } = useStore((state) => ({
    auth: state.auth,
    subscribeChatSession: state.subscribeChatSession,
    unsubscribeChatSession: state.unsubscribeChatSession,
    markChatSubscriptionSeen: state.markChatSubscriptionSeen,
  }), shallow)
  const openChatSessionViewport = useOpenChatSessionViewport()
  const activity = useSessionActivity({
    sessionId,
    sessionKey: sessionId,
    sessionName,
    currentAIId,
    currentAIName,
    enabled,
  })
  const observation = resolveSessionObservationPresentation(activity.runtime)
  const user = auth.user
  const owner = useMemo(() => {
    if (!auth.isAuthenticated && !user) return null
    return {
      id: readRecordText(user, 'user_id')
        || readRecordText(user, 'id')
        || normalizeText(auth.accountId)
        || 'current',
      name: resolveUserName(user, t('aiSessions.collaboration.ownerFallback')),
      profileImageUrl: toRenderableProfileImageUrl(readRecordText(user, 'profile_image_url')),
    }
  }, [auth.accountId, auth.isAuthenticated, t, user])
  const entities = useMemo(() => buildSessionCollaborationEntities({
    owner,
    sessionAI: {
      id: currentAIId,
      name: currentAIName,
      profileImageUrl: currentAIProfileImageUrl,
    },
    observedExternalActors: activity.observedExternalActors,
    workers: activity.workers,
    workerFallbackName: t('aiSessions.collaboration.workerFallback'),
  }), [
    activity.observedExternalActors,
    activity.workers,
    currentAIId,
    currentAIName,
    currentAIProfileImageUrl,
    owner,
    t,
  ])

  const handleStartObservation = useCallback(() => {
    if (!observation.canStart) return
    subscribeChatSession({
      sessionKey: activity.sessionKey,
      sessionId: activity.sessionId,
      sessionName: activity.sessionName || null,
      aiInstanceId: currentAIId,
      aiName: currentAIName,
      profileImageUrl: currentAIProfileImageUrl,
      source: 'activity',
      transcriptOwner: 'activity',
      status: 'idle',
      notify: false,
    })
  }, [
    activity.sessionId,
    activity.sessionKey,
    activity.sessionName,
    currentAIId,
    currentAIName,
    currentAIProfileImageUrl,
    observation.canStart,
    subscribeChatSession,
  ])

  const handleStopObservation = useCallback(() => {
    if (!observation.canStop) return
    unsubscribeChatSession(activity.sessionKey)
  }, [activity.sessionKey, observation.canStop, unsubscribeChatSession])

  const handleMarkSeen = useCallback(() => {
    if (!observation.canMarkSeen) return
    markChatSubscriptionSeen(activity.sessionKey)
  }, [activity.sessionKey, markChatSubscriptionSeen, observation.canMarkSeen])

  const handleOpenWorker = useCallback((entity: SessionCollaborationEntity) => {
    if (entity.relation !== 'called_worker' || !entity.sessionId) return
    const worker = activity.workers.find((candidate) => candidate.id === entity.sourceId)
    openChatSessionViewport({
      chatSessionId: entity.sessionId,
      chatSessionKey: entity.sessionKey,
      parentChatSessionId: activity.sessionId,
      relationKind: 'worker',
      sourceExecutionId: entity.executionId,
      sourceTicketId: entity.ticketId,
      sourceOpenedFrom: 'ai_sessions_collaboration',
      aiInstanceId: worker?.workerAiId || null,
      aiName: entity.name,
      profileImageUrl: entity.profileImageUrl,
      sessionName: worker?.trackingLabel || worker?.summary || null,
      status: entity.status,
      title: t('aiSessions.collaboration.workerViewportTitle', { name: entity.name }),
    })
  }, [activity.sessionId, activity.workers, openChatSessionViewport, t])

  return (
    <SessionCollaborationPanelView
      sessionId={sessionId}
      sessionName={sessionName}
      entities={entities}
      observation={observation}
      t={t}
      onStartObservation={handleStartObservation}
      onStopObservation={handleStopObservation}
      onMarkSeen={handleMarkSeen}
      onOpenEntity={handleOpenWorker}
    />
  )
}

export default memo(SessionCollaborationPanel)
