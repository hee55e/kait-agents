/**
 * ChatFull - Full Screen Chat Mode
 *
 * 아키텍처의 Source of Truth
 * 모든 기능이 Enable된 최대 버전
 *
 * Panel/Mini 모드는 이 컴포넌트를 기준으로 축소/파생됨
 *
 * Features:
 * - Fullscreen 레이아웃
 * - 세션 사이드바 (왼쪽)
 * - 전체 헤더 (AI Info, Settings)
 * - 음성 모드 완전 지원
 * - Debug mode
 * - Attachment 지원
 * - 슬래시 명령어
 * - 그래프 동기화
 * - 유니버설 뷰포트 (오른쪽 사이드바)
 */

import { lazy, memo, Suspense, useState, useCallback, useEffect, useRef, useMemo, type CSSProperties, type MouseEvent as ReactMouseEvent, type UIEvent as ReactUIEvent } from 'react'
import {
  ChevronLeft,
  Loader2,
  MessageSquare,
  MoreHorizontal,
  Plus,
  Settings,
  X,
  PanelRight,
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import UniversalViewport from '../../viewport/UniversalViewport'

import { useGlobalViewportSurfaceContext } from '../../viewport/GlobalViewportSurfaceContext'
import { ResponseChoiceSubmitContext } from '../contracts/responseChoiceSubmit'
import Resizer from '../../shell/Resizer'
import apiClient from '../../../api/client'
import { useTranslation } from '../../../locales'
import { loadAIInstancesCached } from '../../../resources/aiCatalogResource'
import useStore from '../../../stores/useStore'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { selectAIOptimistically } from '../../../utils/selectAIOptimistically'
import { useAIIdentityMaps } from '../utils/actorIdentity'
import { resolveChatSessionOwnerIdentity } from '../utils/sessionOwnerIdentity'

import { useChatCore } from '../core'
import ChatInput, { type InterruptMode } from '../ChatInput'
import ChatPlanStatusStrip, { type GoalLifecycleIntent, type GoalLifecycleProjectionOverride } from '../ChatPlanStatusStrip'
import { buildGoalLifecycleProjectionOverride, runSessionGoalLifecycleMutation, shouldAutoDismissGoalLifecycleNotice, type GoalLifecycleNotice } from '../goalLifecycle'

import { resolveGoalLifecycleProjectionOverride } from '../goalLifecycleProjection'
import { resolveSessionPlanningProjectionKey } from '../core/session/sessionPlanningProjectionSelection'
import ChatMessageList from '../ChatMessageList'
import ChatSessionOpeningState from '../ChatSessionOpeningState'
import ScrollToLatestButton from '../ScrollToLatestButton'
import AIIdentityAvatar from '../../ui/AIIdentityAvatar'
import ChatFullAIIdentityPicker from './ChatFullAIIdentityPicker'
import ChatFullSessionNav from './ChatFullSessionNav'
import ChatFullSessionSidebarRow from './ChatFullSessionSidebarRow'
import RuntimeAIProfilesRail from '../RuntimeAIProfilesRail'
import HITLPromptModal, { type HITLRequest as HITLModalRequest, type HITLDecision } from '../HITLPromptModal'
import RuntimeStatusRail from '../RuntimeStatusRail'
import PromptPinsTrigger from '../PromptPinsTrigger'
import SessionGovernanceModal from '../SessionGovernanceModal'
import SessionBrowseModal from '../SessionBrowseModal'
import { VoiceModePanel } from '../../voice'
import { useStableChatSurfaceState } from '../chatSurfaceState'
import type { ChatMessage, Session } from '../core/types'
import { resolveSessionDisplayMessageCount } from '../utils/sessionMessageCount'
import {
  resolveSessionAttentionSubscription,
  resolveSessionSubscription,
  useActiveRuntimeAIProfiles,
  useSessionSubscriptionIndex,
  type RuntimeAIProfileSummary,
  type SessionSubscriptionSummary,
} from '../utils/sessionSubscriptions'
import { resolveBottomOverlayScrollInset, useBottomOverlayInset } from '../useBottomOverlayInset'
import {
  SessionActivityPinLayer,
  hasTurnContinuationProjection,
  useSessionActivity,
  type SessionActivityDetailsController,
} from '../sessionActivity'
import { QueueWorkbenchPinLayer } from '../queue'

import WorldlineHorizon from '../scene/WorldlineHorizon'
import { resolveChatScenePhase, resolveChatScenePolicy } from '../scene/chatSceneContract'

const LazyVoiceSettingsModal = lazy(() => import('../../voice/VoiceSettingsModal'))
const LazyStreamWorkbench = lazy(() => import('../../debug/workbench/StreamWorkbench').then((module) => ({ default: module.StreamWorkbench })))

/** AI Instance type for currentAI */
interface AIInstance {
  ai_instance_id?: string
  name?: string
  description?: string
  profile_image_url?: string | null
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

/** Auth user type */
interface AuthUser {
  profile_image_url?: string
  [key: string]: unknown
}

/** Auth state type */
interface AuthState {
  user?: AuthUser | null
  [key: string]: unknown
}

/** Component props */
export interface ChatFullProps {
  onClose?: () => void
  className?: string
  initialSessionId?: string | null

  viewportOwnership?: 'internal' | 'external-global'
}

const MIN_SESSION_WIDTH = 248
const MAX_SESSION_WIDTH = 420
const MIN_VIEWPORT_WIDTH = 400
const MAX_VIEWPORT_WIDTH = 1200
const MIN_CHAT_WORKSPACE_WIDTH = 480
const VIEWPORT_RESIZER_WIDTH = 10
const SESSION_ROW_HEIGHT = 48
const SESSION_ROW_GAP = 3
const SESSION_ITEM_HEIGHT = SESSION_ROW_HEIGHT + SESSION_ROW_GAP
const SESSION_LIST_OVERSCAN = 5
const DEFAULT_SESSION_LIST_VIEWPORT_HEIGHT = 640
const SESSION_LIST_VIRTUALIZATION_THRESHOLD = 80

const DEFAULT_VIEWPORT_WIDTH = 620
const MAX_PREFERRED_VIEWPORT_WIDTH = 720

const clampViewportWidth = (desiredWidth: number, workspaceWidth?: number | null): number => {
  const configuredWidth = Math.max(MIN_VIEWPORT_WIDTH, Math.min(MAX_VIEWPORT_WIDTH, desiredWidth))
  if (!workspaceWidth || workspaceWidth <= 0) return configuredWidth

  const hostAvailableWidth = Math.max(
    0,
    Math.floor(workspaceWidth - MIN_CHAT_WORKSPACE_WIDTH - VIEWPORT_RESIZER_WIDTH),
  )
  return Math.min(configuredWidth, hostAvailableWidth)
}

const resolvePreferredViewportWidth = (workspaceWidth: number): number => (
  Math.max(
    MIN_VIEWPORT_WIDTH,
    Math.min(MAX_PREFERRED_VIEWPORT_WIDTH, Math.round(workspaceWidth * 0.36)),
  )
)

const resolveSessionListWindowStartIndex = (scrollTop: number): number => {
  if (!Number.isFinite(scrollTop) || scrollTop <= 0) return 0
  return Math.max(0, Math.floor(scrollTop / SESSION_ITEM_HEIGHT) - SESSION_LIST_OVERSCAN)
}

/**
 * ChatFull Component
 */
function ChatFull({
  onClose,
  className,
  initialSessionId = null,
  viewportOwnership = 'internal',
}: ChatFullProps) {
  const { t } = useTranslation()
  const globalViewportSurface = useGlobalViewportSurfaceContext()
  const registerChatFullHost = globalViewportSurface?.registerChatFullHost
  const setChatFullViewportHostRef = useCallback((node: HTMLDivElement | null) => {
    if (viewportOwnership === 'external-global') {
      registerChatFullHost?.(node)
    }
  }, [registerChatFullHost, viewportOwnership])
  const {
    // 상태
    input,
    setInput,
    sessions,
    sessionId,
    sessionsOpen,
    setSessionsOpen,
    loadingSessions,
    loadingMoreSessions,
    loadingOlderSessionHistory,
    hasMoreOlderSessionHistory,
    requestOlderSessionHistory,
    hasMoreSessions,
    debugMode,
    setDebugMode,
    attachments,
    setAttachments,
    snapshotComposerDraft,
    liveViewportAttachment,
    toggleLiveViewportAttachmentEnabled,
    interruptMode,
    activeSessionKey,
    hitlRequest,
    hasPendingHitl,
    hitlResidue,
    hitlSubmitting,
    hitlVisible,
    voiceSettingsOpen,
    setVoiceSettingsOpen,
    messagesEndRef,
    scrollContainerRef,
    handleScroll,
    showScrollToLatest,
    handleScrollToLatest,
    handleOlderHistoryReveal,
    handleScrollSurfaceLayoutShift,
    handleResizeStart,
    handleResizeEnd,

    // Store 상태
    chatMessages,
    chatLoading,
    canStop,
    streamingPhase,
    effectiveStreamingPhase,
    tokenGrid,
    tokenSession,
    goalLifecycleOverride: goalLifecycleSyncOverride,
    currentAI,
    auth,

    // 세션 관리
    handleSelectSession,
    loadMoreSessions,
    handleNewSession,
    handleDeleteSession,
    handleRenameSession,
    handleTogglePinSession,
    ensureComposerSessionSeedAsync,
    currentSession,

    // 메시지 관리
    handleSend,
    handleStop,
    toggleInterruptMode,
    handleUpdateMessage,
    handleDeleteMessage,
    handleDeleteTurn,
    isDeleteBlocked,
    deletingMessageIds,
    deletingTurnMessageIds,
    handleHitlDecision,
    handleInlineHitlDecision,
    openHitlPrompt,
    closeHitlPrompt,

    // 음성
    voice,
  } = useChatCore({
    enableVoice: true,
    enableGraphSync: true,
    enableSidebarRefresh: true,
    enableSlashCommands: false,
    enableDebugMode: false,
    enableSessionSelector: true,
    enableAutoCloseSidebar: false,
  })

  // Local state for sidebar widths and visibility
  const [sessionWidth, setSessionWidth] = useState(284)
  const [goalLifecycleNotice, setGoalLifecycleNotice] = useState<GoalLifecycleNotice | null>(null)
  const [goalLifecycleOverride, setGoalLifecycleOverride] = useState<GoalLifecycleProjectionOverride | null>(null)
  const [viewportWidth, setViewportWidth] = useState(DEFAULT_VIEWPORT_WIDTH)
  const [aiPickerOpen, setAiPickerOpen] = useState(false)
  const [aiPickerLoading, setAiPickerLoading] = useState(false)
  const [aiSwitchingId, setAiSwitchingId] = useState<string | null>(null)
  const [aiSearchQuery, setAiSearchQuery] = useState('')
  const [dismissedRuntimeAIIds, setDismissedRuntimeAIIds] = useState<string[]>([])
  const [isStreamWorkbenchOpen, setIsStreamWorkbenchOpen] = useState(false)
  const [governanceModalOpen, setGovernanceModalOpen] = useState(false)
  const [sessionBrowseOpen, setSessionBrowseOpen] = useState(false)
  const handleCloseGovernanceModal = useCallback(() => setGovernanceModalOpen(false), [])
  const handleOpenSessionBrowse = useCallback(() => setSessionBrowseOpen(true), [])
  const handleCloseSessionBrowse = useCallback(() => setSessionBrowseOpen(false), [])
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null)
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null)
  const [sessionListStartIndex, setSessionListStartIndex] = useState(0)
  const [sessionListViewportHeight, setSessionListViewportHeight] = useState(DEFAULT_SESSION_LIST_VIEWPORT_HEIGHT)
  const initialSessionAppliedRef = useRef<string | null>(null)
  const aiPickerRef = useRef<HTMLDivElement | null>(null)
  const sessionsListRef = useRef<HTMLDivElement | null>(null)

  const workspaceRef = useRef<HTMLDivElement | null>(null)
  const workspaceWidthRef = useRef<number | null>(null)
  const viewportDesiredWidthRef = useRef(DEFAULT_VIEWPORT_WIDTH)
  const workspaceMeasuredRef = useRef(false)

  const {
    aiInstances,
    setAiInstances,
    setCurrentAI,
    loadGraph,
    viewportPanelOpen,
    toggleViewportPanel,
    chatSubscriptions,
    unsubscribeChatSession,
    requestChatSessionOpen,
    sessionPlanningProjections,
  } = useStore((state) => ({
    aiInstances: state.aiInstances,
    setAiInstances: state.setAiInstances,
    setCurrentAI: state.setCurrentAI,
    loadGraph: state.loadGraph,
    viewportPanelOpen: state.viewportPanelOpen,
    toggleViewportPanel: state.toggleViewportPanel,
    chatSubscriptions: (state as any).chatSubscriptions || {},
    unsubscribeChatSession: (state as any).unsubscribeChatSession as ((sessionKey: string) => void) | undefined,
    requestChatSessionOpen: (state as any).requestChatSessionOpen,
    sessionPlanningProjections: state.sessionPlanningProjections,
  }), shallow)

  // Type casts
  const ai = currentAI as AIInstance | null
  const authState = auth as AuthState | null
  const aiProfileImageUrl = useMemo(
    () => toRenderableProfileImageUrl(ai?.profile_image_url),
    [ai?.profile_image_url]
  )
  const userProfileImageUrl = useMemo(
    () => toRenderableProfileImageUrl(authState?.user?.profile_image_url),
    [authState?.user?.profile_image_url]
  )
  // The launch session is a navigation request, not a fallback for the active chat.
  const visibleSessionId = currentSession?.session_id || sessionId || null
  const surfaceIdentity = visibleSessionId || activeSessionKey || 'default'
  const chatSurfaceState = useStableChatSurfaceState<ChatMessage>({
    surfaceIdentity,
    messages: chatMessages,
    chatLoading,
    streamingPhase: effectiveStreamingPhase,
  })

  const fullScenePhase = resolveChatScenePhase({
    requiresAttention: hasPendingHitl || hitlVisible,
    isWriting: effectiveStreamingPhase.phase === 'writing',
    isRuntimeBusy: chatLoading || canStop,
  })

  const fullScenePolicy = resolveChatScenePolicy('full')
  const { aiProfileImagesById, aiNamesById } = useAIIdentityMaps(aiInstances as AIInstance[])
  const sessionSubscriptionIndex = useSessionSubscriptionIndex()
  const selectedSessionSubscription = useMemo(() => (
    resolveSessionSubscription(
      sessionSubscriptionIndex,
      visibleSessionId,
      activeSessionKey,
    )
  ), [activeSessionKey, visibleSessionId, sessionSubscriptionIndex])
  const chatSessionOwner = useMemo(() => (
    resolveChatSessionOwnerIdentity({
      session: currentSession as Record<string, unknown> | null,
      subscription: selectedSessionSubscription,
      currentAI: ai as { ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null } | null,
      aiInstances: aiInstances as Array<{ ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null }>,
      messages: chatMessages as Array<{ role?: unknown; metadata?: unknown }>,
    })
  ), [ai, aiInstances, chatMessages, currentSession, selectedSessionSubscription])
  const chatSessionOwnerProfileImageUrl = chatSessionOwner.profileImageUrl || (!chatSessionOwner.explicit ? aiProfileImageUrl : null)
  const chatSessionOwnerName = chatSessionOwner.aiName || (!chatSessionOwner.explicit ? ai?.name : null) || t('chat.aiChat')
  const chatSessionOwnerId = chatSessionOwner.aiInstanceId || (!chatSessionOwner.explicit ? ai?.ai_instance_id : undefined)
  const openingSessionName = useMemo(() => {
    const name = typeof currentSession?.name === 'string' ? currentSession.name.trim() : ''
    if (name) return name
    return visibleSessionId ? `Session ${visibleSessionId.slice(0, 8)}` : null
  }, [currentSession?.name, visibleSessionId])
  const sessionActivity = useSessionActivity({
    messages: chatSurfaceState.renderedMessages,
    sessionId: visibleSessionId,
    sessionKey: activeSessionKey,
    sessionName: currentSession?.name || openingSessionName || null,
    currentAIId: chatSessionOwnerId || null,
    currentAIName: chatSessionOwnerName,
    pollActiveCoordination: true,
  })
  const sessionActivityDetailsController = useMemo<SessionActivityDetailsController>(
    () => ({ open: () => undefined }),
    [activeSessionKey],
  )
  const openSessionActivityDetails = useCallback(
    () => sessionActivityDetailsController.open(),
    [sessionActivityDetailsController],
  )
  const hasTurnAdjacentCoordination = useMemo(
    () => hasTurnContinuationProjection(chatSurfaceState.renderedMessages as any, sessionActivity),
    [chatSurfaceState.renderedMessages, sessionActivity],
  )
  const chatSessionOwnerMeta = useMemo(() => (
    chatSessionOwnerId
      ? (aiInstances as AIInstance[]).find((item) => item.ai_instance_id === chatSessionOwnerId) || null
      : null
  ), [aiInstances, chatSessionOwnerId])
  const chatSessionOwnerDescription = chatSessionOwnerMeta?.description || (!chatSessionOwner.explicit ? ai?.description : '') || ''
  const hasSessionOwnerMismatch = Boolean(
    chatSessionOwner.explicit &&
    chatSessionOwnerId &&
    ai?.ai_instance_id &&
    chatSessionOwnerId !== ai.ai_instance_id
  )
  const activeRuntimeAIProfiles = useActiveRuntimeAIProfiles()
  const runtimeSessionKeysByAIId = useMemo(() => {
    const grouped = new Map<string, string[]>()
    Object.entries(chatSubscriptions as Record<string, { aiInstanceId?: string | null }>).forEach(([sessionKey, subscription]) => {
      const aiInstanceId = typeof subscription?.aiInstanceId === 'string' ? subscription.aiInstanceId : null
      if (!aiInstanceId) return
      const next = grouped.get(aiInstanceId) || []
      next.push(sessionKey)
      grouped.set(aiInstanceId, next)
    })
    return grouped
  }, [chatSubscriptions])
  const visibleRuntimeAIProfiles = useMemo(
    () => activeRuntimeAIProfiles.filter((profile) => !dismissedRuntimeAIIds.includes(profile.aiInstanceId)),
    [activeRuntimeAIProfiles, dismissedRuntimeAIIds]
  )
  const runtimeRailVisible = visibleRuntimeAIProfiles.length > 0
  const lastFullBottomOverlayInsetRef = useRef<number | null>(null)
  const applyBottomOverlayInset = useCallback((height: number): void => {
    const container = scrollContainerRef.current
    if (!container) return

    const bottomOverlayScrollInset = resolveBottomOverlayScrollInset(height, container, {
      maxInset: null,
    })
    const nextInsetValue = `${bottomOverlayScrollInset}px`
    if (
      lastFullBottomOverlayInsetRef.current === bottomOverlayScrollInset &&
      container.style.getPropertyValue('--chat-full-bottom-overlay-inset') === nextInsetValue
    ) {
      return
    }

    lastFullBottomOverlayInsetRef.current = bottomOverlayScrollInset
    container.style.setProperty('--chat-full-bottom-overlay-inset', nextInsetValue)

    handleScrollSurfaceLayoutShift()
  }, [handleScrollSurfaceLayoutShift, scrollContainerRef])
  const { overlayRef: bottomOverlayRef } = useBottomOverlayInset({
    stateful: false,
    onHeightChange: applyBottomOverlayInset,
  })
  const fullScrollInsetStyle = useMemo<CSSProperties>(() => ({
    paddingBottom: 'calc(var(--chat-full-bottom-overlay-inset, 0px) + 16px)',
    scrollPaddingBottom: 'calc(var(--chat-full-bottom-overlay-inset, 0px) + 16px)',
  }), [])
  const inlineHitlDecisionRef = useRef(handleInlineHitlDecision)
  const updateMessageRef = useRef(handleUpdateMessage)
  const deleteMessageRef = useRef(handleDeleteMessage)
  const deleteTurnRef = useRef(handleDeleteTurn)
  const planningProjectionKey = resolveSessionPlanningProjectionKey({
    projections: sessionPlanningProjections,
    sessionId,
    activeSessionKey,
    currentSessionId: visibleSessionId,
  })
  const livePlanningProjection = planningProjectionKey
    ? sessionPlanningProjections?.[planningProjectionKey] ?? null
    : null
  const resolvedGoalLifecycleOverride = useMemo(() => resolveGoalLifecycleProjectionOverride({
    syncOverride: goalLifecycleSyncOverride,
    localOverride: goalLifecycleOverride,
  }), [goalLifecycleOverride, goalLifecycleSyncOverride])
  const sendMessageRef = useRef(handleSend)
  const stopMessageRef = useRef(handleStop)
  const selectSessionRef = useRef(handleSelectSession)
  const deleteSessionRef = useRef(handleDeleteSession)
  const voiceToggleModeRef = useRef(voice?.toggleVoiceMode)
  const voiceToggleListeningRef = useRef(voice?.toggleListening)
  const voiceStopAudioPlaybackRef = useRef(voice?.stopAudioPlayback)

  useEffect(() => {
    inlineHitlDecisionRef.current = handleInlineHitlDecision
  }, [handleInlineHitlDecision])

  useEffect(() => {
    updateMessageRef.current = handleUpdateMessage
  }, [handleUpdateMessage])

  useEffect(() => {
    deleteMessageRef.current = handleDeleteMessage
  }, [handleDeleteMessage])

  useEffect(() => {
    deleteTurnRef.current = handleDeleteTurn
  }, [handleDeleteTurn])

  useEffect(() => {
    sendMessageRef.current = handleSend
  }, [handleSend])

  useEffect(() => {
    stopMessageRef.current = handleStop
  }, [handleStop])

  useEffect(() => {
    selectSessionRef.current = handleSelectSession
  }, [handleSelectSession])

  useEffect(() => {
    deleteSessionRef.current = handleDeleteSession
  }, [handleDeleteSession])

  useEffect(() => {
    voiceToggleModeRef.current = voice?.toggleVoiceMode
  }, [voice?.toggleVoiceMode])

  useEffect(() => {
    voiceToggleListeningRef.current = voice?.toggleListening
  }, [voice?.toggleListening])

  useEffect(() => {
    voiceStopAudioPlaybackRef.current = voice?.stopAudioPlayback
  }, [voice?.stopAudioPlayback])

  const handleInlineHitlDecisionStable = useCallback((...args: Parameters<typeof handleInlineHitlDecision>) => {
    return inlineHitlDecisionRef.current(...args)
  }, [])

  const handleUpdateMessageStable = useCallback((...args: Parameters<typeof handleUpdateMessage>) => {
    return updateMessageRef.current(...args)
  }, [])

  const handleDeleteMessageStable = useCallback((...args: Parameters<typeof handleDeleteMessage>) => {
    return deleteMessageRef.current(...args)
  }, [])

  const handleDeleteTurnStable = useCallback((...args: Parameters<typeof handleDeleteTurn>) => {
    return deleteTurnRef.current(...args)
  }, [])

  const handleSendStable = useCallback((...args: Parameters<typeof handleSend>) => {
    return sendMessageRef.current(...args)
  }, [])

  const handleStopStable = useCallback(() => {
    return stopMessageRef.current()
  }, [])

  const handleGoalLifecycleActionStable = useCallback((intent: GoalLifecycleIntent) => {
    void runSessionGoalLifecycleMutation({
      sessionId,
      intent,
      setNotice: setGoalLifecycleNotice,
    }).then((response) => {
      const override = response ? buildGoalLifecycleProjectionOverride(response, intent) : null
      if (override) setGoalLifecycleOverride(override)
    })
  }, [sessionId])

  useEffect(() => {
    setGoalLifecycleNotice(null)
    setGoalLifecycleOverride(null)
  }, [activeSessionKey, visibleSessionId])

  useEffect(() => {
    if (!shouldAutoDismissGoalLifecycleNotice(goalLifecycleNotice)) return
    const timer = window.setTimeout(() => setGoalLifecycleNotice(null), 3500)
    return () => window.clearTimeout(timer)
  }, [goalLifecycleNotice])

  const handleSelectSidebarSessionStable = useCallback((session: Session) => {
    void selectSessionRef.current(session, { actionLabel: 'chat_full_session_sidebar' })
  }, [])

  const handleSelectBrowseSessionStable = useCallback((session: Session) => {
    void selectSessionRef.current(session, { actionLabel: 'chat_full_session_browse' })
  }, [])

  const handleDeleteSidebarSessionStable = useCallback((sessionIdToDelete: string) => {
    void deleteSessionRef.current(sessionIdToDelete)
  }, [])

  const handleTogglePinSidebarSessionStable = useCallback((sessionIdToToggle: string, pinned: boolean) => {
    void handleTogglePinSession(sessionIdToToggle, pinned)
  }, [handleTogglePinSession])

  const handleVoiceToggleModeStable = useCallback(() => {
    return voiceToggleModeRef.current?.()
  }, [])

  const handleVoiceToggleListeningStable = useCallback(() => {
    return voiceToggleListeningRef.current?.()
  }, [])

  const handleVoiceStopAudioPlaybackStable = useCallback(() => {
    return voiceStopAudioPlaybackRef.current?.()
  }, [])

  const handleSessionResize = useCallback((delta: number) => {
    setSessionWidth(prev => Math.max(MIN_SESSION_WIDTH, Math.min(MAX_SESSION_WIDTH, prev + delta)))
  }, [])

  const handleViewportResize = useCallback((delta: number) => {
    // Right sidebar resize: dragging left (negative delta) increases width.
    // Start from the rendered width so a host-clamped panel responds immediately.
    setViewportWidth((currentWidth) => {
      const desiredWidth = Math.max(
        MIN_VIEWPORT_WIDTH,
        Math.min(MAX_VIEWPORT_WIDTH, currentWidth - delta),
      )
      viewportDesiredWidthRef.current = desiredWidth
      return clampViewportWidth(desiredWidth, workspaceWidthRef.current)
    })
  }, [])

  useEffect(() => {
    const workspace = workspaceRef.current
    if (!workspace) return

    let frameId: number | null = null
    const measureWorkspace = () => {
      const nextWidth = Math.round(workspace.getBoundingClientRect().width)
      if (nextWidth <= 0) return

      workspaceWidthRef.current = nextWidth
      if (!workspaceMeasuredRef.current) {
        workspaceMeasuredRef.current = true
        viewportDesiredWidthRef.current = resolvePreferredViewportWidth(nextWidth)
      }

      setViewportWidth((currentWidth) => {
        const nextViewportWidth = clampViewportWidth(viewportDesiredWidthRef.current, nextWidth)
        return currentWidth === nextViewportWidth ? currentWidth : nextViewportWidth
      })
    }
    const scheduleMeasure = () => {
      if (frameId !== null) window.cancelAnimationFrame(frameId)
      frameId = window.requestAnimationFrame(() => {
        frameId = null
        measureWorkspace()
      })
    }

    measureWorkspace()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', scheduleMeasure)
      return () => {
        window.removeEventListener('resize', scheduleMeasure)
        if (frameId !== null) window.cancelAnimationFrame(frameId)
      }
    }

    const observer = new ResizeObserver(scheduleMeasure)
    observer.observe(workspace)
    return () => {
      observer.disconnect()
      if (frameId !== null) window.cancelAnimationFrame(frameId)
    }
  }, [])

  const startSessionRename = useCallback((session: { session_id: string; name?: string | null }) => {
    setEditingSessionId(session.session_id)
  }, [])

  const cancelSessionRename = useCallback(() => {
    setEditingSessionId(null)
    setRenamingSessionId(null)
  }, [])

  const submitSessionRename = useCallback(async (sessionIdToRename: string, nextName: string) => {
    const trimmedName = typeof nextName === 'string' ? nextName.trim() : ''
    if (!trimmedName || renamingSessionId === sessionIdToRename) return

    setRenamingSessionId(sessionIdToRename)
    try {
      await handleRenameSession(sessionIdToRename, trimmedName)
      setEditingSessionId(null)
    } finally {
      setRenamingSessionId(null)
    }
  }, [handleRenameSession, renamingSessionId])
  const submitSessionRenameRef = useRef(submitSessionRename)

  useEffect(() => {
    submitSessionRenameRef.current = submitSessionRename
  }, [submitSessionRename])

  const submitSessionRenameStable = useCallback((sessionIdToRename: string, nextName: string) => {
    return submitSessionRenameRef.current(sessionIdToRename, nextName)
  }, [])

  const handleToggleDebugMode = useCallback(() => {
    if (debugMode) {
      setIsStreamWorkbenchOpen(false)
    }
    setDebugMode(!debugMode)
  }, [debugMode, setDebugMode])

  const handleOpenStreamWorkbench = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
    event.preventDefault()
    if (!debugMode) {
      setDebugMode(true)
    }
    setIsStreamWorkbenchOpen(true)
  }, [debugMode, setDebugMode])

  const isSessionListVirtualized = editingSessionId === null && sessions.length > SESSION_LIST_VIRTUALIZATION_THRESHOLD

  const updateSessionListMetrics = useCallback((element?: HTMLDivElement | null) => {
    if (!isSessionListVirtualized) return

    const nextElement = element || sessionsListRef.current
    if (!nextElement) return

    const nextViewportHeight = nextElement.clientHeight || DEFAULT_SESSION_LIST_VIEWPORT_HEIGHT
    const nextStartIndex = resolveSessionListWindowStartIndex(nextElement.scrollTop)

    setSessionListViewportHeight((prev) => (prev === nextViewportHeight ? prev : nextViewportHeight))
    setSessionListStartIndex((prev) => (prev === nextStartIndex ? prev : nextStartIndex))
  }, [isSessionListVirtualized])

  const setSessionsListElement = useCallback((node: HTMLDivElement | null) => {
    sessionsListRef.current = node
    if (!node || !isSessionListVirtualized) return
    updateSessionListMetrics(node)
  }, [isSessionListVirtualized, updateSessionListMetrics])

  const handleSessionsListScroll = useCallback((event: ReactUIEvent<HTMLDivElement>) => {
    if (!isSessionListVirtualized) return

    const { scrollTop, clientHeight } = event.currentTarget
    const nextStartIndex = resolveSessionListWindowStartIndex(scrollTop)
    setSessionListStartIndex((prev) => (prev === nextStartIndex ? prev : nextStartIndex))
    setSessionListViewportHeight((prev) => (prev === clientHeight ? prev : clientHeight))
  }, [isSessionListVirtualized])

  useEffect(() => {
    const listElement = sessionsListRef.current
    if (!isSessionListVirtualized || !listElement || typeof ResizeObserver === 'undefined') return

    const resizeObserver = new ResizeObserver(() => {
      updateSessionListMetrics(listElement)
    })

    resizeObserver.observe(listElement)
    return () => resizeObserver.disconnect()
  }, [isSessionListVirtualized, updateSessionListMetrics])

  useEffect(() => {
    if (!initialSessionId) {
      initialSessionAppliedRef.current = null
      return
    }
    if (initialSessionAppliedRef.current === initialSessionId) return
    const target = sessions.find((session) => session.session_id === initialSessionId)
    if (!target) return
    initialSessionAppliedRef.current = initialSessionId
    void handleSelectSession(target, { actionLabel: 'chat_full_initial_session' })
  }, [initialSessionId, sessions, handleSelectSession])

  useEffect(() => {
    if (!aiPickerOpen) return
    const onPointerDown = (event: globalThis.MouseEvent): void => {
      const target = event.target as Node | null
      if (!target) return
      if (aiPickerRef.current?.contains(target)) return
      setAiPickerOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    return () => {
      document.removeEventListener('mousedown', onPointerDown)
    }
  }, [aiPickerOpen])

  const ensureAIList = useCallback(async () => {
    if ((aiInstances as AIInstance[]).length > 0) return
    setAiPickerLoading(true)
    try {
      const list = await loadAIInstancesCached().catch(() => [])
      setAiInstances(Array.isArray(list) ? (list as any) : [])
    } finally {
      setAiPickerLoading(false)
    }
  }, [aiInstances, setAiInstances])

  useEffect(() => {
    if (!aiPickerOpen) return
    void ensureAIList()
  }, [aiPickerOpen, ensureAIList])

  useEffect(() => {
    if (!aiPickerOpen) {
      setAiSearchQuery('')
    }
  }, [aiPickerOpen])

  const filteredAIInstances = useMemo(() => {
    const list = aiInstances as AIInstance[]
    const query = aiSearchQuery.trim().toLowerCase()
    if (!query) return list
    return list.filter((item) => (item.name || '').toLowerCase().includes(query))
  }, [aiInstances, aiSearchQuery])

  const {
    startIndex: visibleSessionStartIndex,
    endIndex: visibleSessionEndIndex,
    totalHeight: totalSessionListHeight,
  } = useMemo(() => {
    if (!isSessionListVirtualized) {
      return {
        startIndex: 0,
        endIndex: sessions.length,
        totalHeight: sessions.length * SESSION_ITEM_HEIGHT,
      }
    }

    const visibleCount = Math.max(1, Math.ceil(sessionListViewportHeight / SESSION_ITEM_HEIGHT))
    const maxStartIndex = Math.max(0, sessions.length - visibleCount)
    const startIndex = Math.min(sessionListStartIndex, maxStartIndex)
    const endIndex = Math.min(
      sessions.length,
      startIndex + visibleCount + (SESSION_LIST_OVERSCAN * 2)
    )

    return {
      startIndex,
      endIndex,
      totalHeight: sessions.length * SESSION_ITEM_HEIGHT,
    }
  }, [isSessionListVirtualized, sessionListStartIndex, sessionListViewportHeight, sessions.length])

  const renderedSessions = useMemo(
    () => (isSessionListVirtualized
      ? sessions.slice(visibleSessionStartIndex, visibleSessionEndIndex)
      : sessions),
    [isSessionListVirtualized, sessions, visibleSessionStartIndex, visibleSessionEndIndex]
  )

  const applySelectedAIContext = useCallback((selectedAI: AIInstance): void => {
    setCurrentAI(selectedAI as any)
    loadGraph((selectedAI.cognitive_pipeline ?? null) as any)
  }, [loadGraph, setCurrentAI])

  const switchAIContext = useCallback(async (
    targetId: string,
    fallbackAI?: Partial<AIInstance> | null,
  ): Promise<void> => {
    if (!targetId) return
    if (targetId === ai?.ai_instance_id) {
      setAiPickerOpen(false)
      return
    }

    // A manual switch supersedes a launch-session request still waiting on the list.
    initialSessionAppliedRef.current = initialSessionId
    setAiPickerOpen(false)
    setAiSwitchingId(targetId)
    try {
      await selectAIOptimistically({
        currentAIId: ai?.ai_instance_id ?? null,
        targetAI: { ...(fallbackAI || {}), ai_instance_id: targetId } as AIInstance,
        applyAI: applySelectedAIContext,
        hydrateAI: (aiInstanceId) => apiClient.getAIInstance(aiInstanceId),
        readCurrentAIId: () => (useStore.getState().currentAI as AIInstance | null)?.ai_instance_id ?? null,
      })
    } finally {
      setAiSwitchingId((current) => (current === targetId ? null : current))
    }
  }, [ai?.ai_instance_id, applySelectedAIContext, initialSessionId])

  const handleSelectAI = useCallback(async (targetAI: AIInstance): Promise<void> => {
    const targetId = targetAI.ai_instance_id
    if (!targetId) return
    await switchAIContext(targetId, targetAI)
  }, [switchAIContext])

  const handleSelectRuntimeAI = useCallback((profile: RuntimeAIProfileSummary): void => {
    void switchAIContext(profile.aiInstanceId, {
      name: profile.aiName || undefined,
      profile_image_url: profile.profileImageUrl || undefined,
    })
  }, [switchAIContext])

  const handleDismissRuntimeAI = useCallback((profile: RuntimeAIProfileSummary): void => {
    setDismissedRuntimeAIIds((current) => (
      current.includes(profile.aiInstanceId)
        ? current
        : [...current, profile.aiInstanceId]
    ))
    const sessionKeys = runtimeSessionKeysByAIId.get(profile.aiInstanceId) || []
    if (!unsubscribeChatSession) return
    sessionKeys.forEach((sessionKey) => {
      unsubscribeChatSession(sessionKey)
    })
  }, [runtimeSessionKeysByAIId, unsubscribeChatSession])

  return (
    <div
      className={clsx('chat-full chat-material-surface chat-material-surface--full flex h-full min-h-0 flex-col bg-ide-bg', className)}
      data-chat-immersive="true"
      data-chat-scene-phase={fullScenePhase}
    >
      {/* 메인 컨텐츠 (Flex Row) */}
      <div className="relative z-[1] flex flex-1 min-h-0 overflow-hidden">
        {/* 세션 사이드바 (왼쪽) */}
        <div
          className={clsx(
            'chat-full-sidebar flex flex-col bg-panel-bg transition-[width] duration-0 ease-linear', // Disable transition while resizing
            !sessionsOpen && '!w-0 overflow-hidden'
          )}
          style={{ width: sessionsOpen ? sessionWidth : 0 }}
        >
          <div className="flex min-h-0 min-w-[220px] flex-1">
            <ChatFullSessionNav
              activeItem="sessions"
              hasSession={Boolean(currentSession?.session_id)}
              debugActive={debugMode}
              viewportActive={viewportPanelOpen}
              onNewSession={handleNewSession}
              onBrowseSessions={handleOpenSessionBrowse}
              onOpenTriggers={() => setIsStreamWorkbenchOpen(true)}
              onToggleDebug={handleToggleDebugMode}
              onOpenGovernance={currentSession?.session_id ? () => setGovernanceModalOpen(true) : undefined}
              onToggleViewport={toggleViewportPanel}
            />

            <div className="flex min-w-0 flex-1 flex-col">
              <div className="flex h-11 items-center justify-between gap-2 border-b border-ide-border/60 px-3 min-w-[176px]">
                <div className="min-w-0">
                  <h3 className="truncate text-[13px] font-semibold leading-5 text-ide-text">{t('chat.sessions')}</h3>
                  <p className="truncate text-[10.5px] leading-4 text-ide-muted">
                    {t('chat.savedSessionsCount', { count: sessions.length })}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setSessionsOpen(false)}
                  className="btn-icon-sm shrink-0"
                  title={t('common.close')}
                >
                  <ChevronLeft size={14} />
                </button>
              </div>

              {runtimeRailVisible ? (
                <div className="min-w-[176px] px-2 py-1">
                  <RuntimeAIProfilesRail
                    variant="dock"
                    profiles={visibleRuntimeAIProfiles}
                    currentAIId={ai?.ai_instance_id || null}
                    switchingAIId={aiSwitchingId}
                    onSelectAI={handleSelectRuntimeAI}
                    onDismissAI={handleDismissRuntimeAI}
                  />
                </div>
              ) : null}

              {/* 세션 목록 */}
              <div className="relative flex-1 min-h-0 min-w-[176px]">
                {loadingSessions && (sessions as unknown[]).length > 0 && (
                  <div className="pointer-events-none absolute right-3 top-2 z-10">
                    <div className="inline-flex items-center gap-2 rounded-full border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-2.5 py-1 text-[11px] text-[var(--accent-palette-tag-fg)]">
                      <Loader2 size={12} className="loading-spinner" />
                      {t('chat.refreshing')}
                    </div>
                  </div>
                )}

                <div className="absolute inset-0 p-2">
                  <div
                    ref={setSessionsListElement}
                    onScroll={handleSessionsListScroll}
                    className="h-full min-w-0 overflow-y-auto"
                  >
                    {loadingSessions && (sessions as unknown[]).length === 0 ? (
                      <div className="flex items-center justify-center py-4 text-ide-muted">
                        <Loader2 size={16} className="loading-spinner" />
                      </div>
                    ) : (sessions as unknown[]).length === 0 ? (
                      <div className="text-center text-ide-muted text-xs py-4">
                        {t('chat.noConversationHistory')}
                      </div>
                    ) : (
                      <>
                      <div className="relative" style={isSessionListVirtualized ? { height: totalSessionListHeight } : undefined}>
                        {renderedSessions.map((session, renderedSessionIndex) => {
                          const isActive = currentSession?.session_id === session.session_id
                          const isEditing = editingSessionId === session.session_id
                          const sessionSubscription = resolveSessionAttentionSubscription(
                            sessionSubscriptionIndex,
                            session.session_id,
                            session.session_id,
                            ai?.ai_instance_id || null
                          )
                          const displayMessageCount = resolveSessionDisplayMessageCount(session)
                          const sessionIndex = isSessionListVirtualized
                            ? visibleSessionStartIndex + renderedSessionIndex
                            : renderedSessionIndex

                          return (
                            <ChatFullSessionSidebarRow
                              key={session.session_id}
                              session={session}
                              sessionIndex={sessionIndex}
                              rowItemHeight={SESSION_ITEM_HEIGHT}
                              rowHeight={SESSION_ROW_HEIGHT}
                              rowGap={SESSION_ROW_GAP}
                              isVirtualized={isSessionListVirtualized}
                              isActive={isActive}
                              isEditing={isEditing}
                              saving={renamingSessionId === session.session_id}
                              subscription={sessionSubscription}
                              showStatusLabel={sessionWidth >= 330}
                              displayMessageCount={displayMessageCount}
                              onSelectSession={handleSelectSidebarSessionStable}
                              onStartRename={startSessionRename}
                              onSubmitRename={submitSessionRenameStable}
                              onCancelRename={cancelSessionRename}
                              onDeleteSession={handleDeleteSidebarSessionStable}
                              onTogglePinSession={handleTogglePinSidebarSessionStable}
                            />
                          )
                        })}
                      </div>
                      {hasMoreSessions ? (
                        <div className="pb-2 pt-1">
                          <button
                            type="button"
                            onClick={() => { void loadMoreSessions() }}
                            disabled={loadingMoreSessions}
                            className="w-full rounded-lg border border-[var(--accent-palette-border)] bg-[var(--accent-palette-surface-soft)] px-3 py-2 text-xs font-medium text-[var(--accent-palette-tag-fg)] transition-colors hover:bg-[var(--accent-palette-support-a-muted)] disabled:cursor-wait disabled:opacity-70"
                          >
                            <span className="inline-flex items-center justify-center gap-2">
                              {loadingMoreSessions ? (
                                <Loader2 size={13} className="loading-spinner" />
                              ) : (
                                <MoreHorizontal size={13} />
                              )}
                              {t('chat.sessionBrowse.loadMore')}
                            </span>
                          </button>
                        </div>
                      ) : null}
                      </>
                    )}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>

        {sessionsOpen && (
          <Resizer
            direction="horizontal"
            onResize={handleSessionResize}
            onResizeStart={handleResizeStart}
            onResizeEnd={handleResizeEnd}
            resizeTarget="prev"
            ignoreInteractionBlockers
            className="resizer-split-left chat-full-resizer"
          />
        )}

        {/* Chat Area & Viewport Wrapper */}
        <div ref={workspaceRef} className="chat-full-workspace flex-1 flex min-w-0 overflow-hidden relative">
          {/* Chat Area (Flex-1) */}
          <div className="chat-full-chat-area relative isolate flex-1 flex flex-col min-w-0 min-h-0 overflow-hidden bg-ide-bg">
            {fullScenePolicy.eligible ? (
              <WorldlineHorizon density={fullScenePolicy.density} />
            ) : null}
            {/* 헤더 */}
            <div className="chat-full-header flex h-12 min-w-0 items-center gap-2 border-b border-ide-border/60 bg-panel-bg/80 px-3">
              {!sessionsOpen && (
                <button
                  type="button"
                  onClick={() => setSessionsOpen(true)}
                  className="btn-icon-sm shrink-0"
                  title={t('chat.sessions')}
                  aria-label={t('chat.sessions')}
                >
                  <MessageSquare size={14} />
                </button>
              )}

              <ChatFullAIIdentityPicker
                aiPickerRef={aiPickerRef}
                open={aiPickerOpen}
                loading={aiPickerLoading}
                searchQuery={aiSearchQuery}
                currentAI={ai}
                ownerName={chatSessionOwnerName}
                ownerAIInstanceId={chatSessionOwnerId}
                ownerDescription={chatSessionOwnerDescription}
                ownerProfileImageUrl={chatSessionOwnerProfileImageUrl}
                ownerExplicit={chatSessionOwner.explicit}
                hasOwnerMismatch={hasSessionOwnerMismatch}
                filteredAIInstances={filteredAIInstances}
                onToggleOpen={() => setAiPickerOpen((prev) => !prev)}
                onSearchQueryChange={setAiSearchQuery}
                onSelectAI={handleSelectAI}
              />

              <div className="ml-auto flex min-w-0 shrink-0 items-center gap-1">
                <PromptPinsTrigger sessionId={visibleSessionId} busy={chatLoading || canStop} variant="full" />
                <button
                  type="button"
                  onClick={toggleViewportPanel}
                  className={viewportPanelOpen ? 'btn-icon-active shrink-0' : 'btn-icon-sm shrink-0'}
                  title={viewportPanelOpen ? t('chat.closeViewport') : t('chat.openViewport')}
                  aria-label={viewportPanelOpen ? t('chat.closeViewport') : t('chat.openViewport')}
                >
                  <PanelRight size={15} />
                </button>
                <button
                  type="button"
                  onClick={() => setVoiceSettingsOpen(true)}
                  className="btn-icon-sm shrink-0"
                  title={t('chat.voiceSettings')}
                  aria-label={t('chat.voiceSettings')}
                >
                  <Settings size={15} />
                </button>
                <button
                  type="button"
                  onClick={handleNewSession}
                  className="btn-icon-sm shrink-0"
                  title={t('chat.newChat')}
                  aria-label={t('chat.newChat')}
                >
                  <Plus size={15} />
                </button>
                {onClose && (
                  <button type="button" onClick={onClose} className="btn-icon-sm shrink-0" title={t('common.close')} aria-label={t('common.close')}>
                    <X size={15} />
                  </button>
                )}
              </div>
            </div>

            {/* 음성 모드 패널 */}
            {voice && (
              <VoiceModePanel
                isEnabled={voice.isVoiceMode}
                isListening={voice.isListening}
                isProcessing={voice.isProcessing}
                isSpeaking={voice.isSpeaking}
                isSupported={voice.isSupported}
                error={voice.error}
                onToggleMic={handleVoiceToggleListeningStable}
                onStopAudio={handleVoiceStopAudioPlaybackStable}
                continuousMode={voice.continuousMode}
                transportMode={voice.transportMode}
                voiceSLO={voice.voiceSLO}
                liveTranscript={voice.liveTranscript}
              />
            )}

            <div className="relative z-[1] flex flex-col flex-1 min-h-0 overflow-hidden">
              {/* 메시지 영역 */}
              <div
                ref={scrollContainerRef}
                onScroll={handleScroll}
                className="chat-full-message-scroll flex-1 min-h-0 overflow-y-auto px-6 py-4"
                style={fullScrollInsetStyle}
              >
              <div className="max-w-4xl mx-auto w-full space-y-4 chat-message-list">
                {loadingOlderSessionHistory ? (
                  <div
                    className="sticky top-2 z-20 mb-1 flex justify-center"
                    role="status"
                    aria-live="polite"
                    aria-label={t('chat.loadingOlderConversation')}
                  >
                    <div className="inline-flex items-center gap-2 rounded-full border border-ide-border/70 px-3 py-1.5 text-[11px] font-medium text-ide-muted shadow-[0_8px_24px_rgba(0,0,0,0.18)] backdrop-blur-sm">
                      <Loader2 size={13} className="animate-spin text-ide-accent" aria-hidden="true" />
                      <span>{t('chat.loadingOlderConversation')}</span>
                    </div>
                  </div>
                ) : null}
                {chatSurfaceState.showOpeningState ? (
                  <ChatSessionOpeningState sessionName={openingSessionName} className="h-[calc(100vh-200px)]" />
                ) : chatSurfaceState.showEmptyState ? (
                  <div className="flex flex-col items-center justify-center h-[calc(100vh-200px)] text-center">
                    <AIIdentityAvatar
                      ai={chatSessionOwnerMeta || (!chatSessionOwner.explicit ? ai : null)}
                      aiInstanceId={chatSessionOwnerId}
                      profileImageUrl={chatSessionOwnerProfileImageUrl}
                      alt={chatSessionOwnerName}
                      size={64}
                      className="mb-4"
                    />
                    <h3 className="text-xl font-semibold text-ide-text mb-2">
                      {t('chat.askAi', { name: chatSessionOwnerName })}
                    </h3>
                    <p className="text-ide-muted text-sm max-w-md">
                      {t('chat.empty.commandHint')}
                    </p>
                  </div>
                ) : (
                  <ResponseChoiceSubmitContext.Provider value={handleSendStable}>
                  <ChatMessageList
                    messages={chatSurfaceState.renderedMessages as any}
                    surfaceIdentity={surfaceIdentity}
                    sessionId={visibleSessionId}
                    onUpdate={handleUpdateMessageStable}
                    onDeleteMessage={handleDeleteMessageStable}
                    onDeleteTurn={handleDeleteTurnStable}
                    deleteBlocked={isDeleteBlocked}
                    deletingMessageIds={deletingMessageIds}
                    deletingTurnMessageIds={deletingTurnMessageIds}
                    aiProfileImage={chatSessionOwnerProfileImageUrl || undefined}
                    currentAIId={chatSessionOwnerId || undefined}
                    userProfileImage={userProfileImageUrl || undefined}
                    aiProfileImagesById={aiProfileImagesById}
                    aiNamesById={aiNamesById}
                    onInlineHitlDecision={handleInlineHitlDecisionStable as any}
                    loadingOlderMessages={loadingOlderSessionHistory}
                    hasMoreOlderMessages={hasMoreOlderSessionHistory}
                    onLoadOlderMessages={requestOlderSessionHistory}
                    onRevealOlderMessages={handleOlderHistoryReveal}
                    debugMode={debugMode}
                    sessionActivity={sessionActivity}
                    currentAIName={chatSessionOwnerName}
                    onOpenSessionActivity={openSessionActivityDetails}
                  />
                  </ResponseChoiceSubmitContext.Provider>
                )}

                <div ref={messagesEndRef} className="chat-scroll-anchor" aria-hidden="true" />
              </div>
              </div>

              <SessionActivityPinLayer
                variant="full"
                sessionId={sessionId}
                sessionKey={activeSessionKey}
                sessionName={currentSession?.name || openingSessionName || null}
                currentAIId={chatSessionOwnerId || null}
                currentAIName={chatSessionOwnerName}
                activity={sessionActivity}
                detailsController={sessionActivityDetailsController}
                hasTurnAdjacentCoordination={hasTurnAdjacentCoordination}
              />
              <QueueWorkbenchPinLayer
                variant="full"
                sessionId={sessionId}
                sessionKey={activeSessionKey}
                sessionName={currentSession?.name || openingSessionName || null}
                currentAIId={chatSessionOwnerId || null}
                currentAIName={chatSessionOwnerName}
                activity={sessionActivity}
              />

              {/* Input 영역 - Floating Island */}
              <div className="chat-bottom-overlay-shell pointer-events-none absolute inset-x-0 bottom-0 z-10">
                <div ref={bottomOverlayRef} className="chat-bottom-overlay-stack relative pointer-events-none">
                  <div className="chat-bottom-overlay-support chat-bottom-overlay-support--full" aria-hidden="true" />
                  <div className="chat-bottom-overlay-content chat-bottom-overlay-content--full chat-full-input relative z-[1] pointer-events-auto">
                    <div className="pointer-events-none absolute inset-x-0 -top-9 z-10 flex justify-center sm:-top-10">
                      <ScrollToLatestButton
                        visible={showScrollToLatest}
                        onClick={handleScrollToLatest}
                        size="compact"
                      />
                    </div>
                    <RuntimeStatusRail
                      variant="full"
                      activeSessionKey={activeSessionKey}
                      sessionId={sessionId}
                      currentAIId={chatSessionOwnerId || null}
                      effectiveStreamingPhase={effectiveStreamingPhase}
                      streamingActive={chatLoading || canStop}
                      hitlRequest={hitlRequest}
                      hasPendingHitl={hasPendingHitl}
                      hitlVisible={hitlVisible}
                      hitlResidue={hitlResidue}
                      onReviewHitl={openHitlPrompt}
                    />
                    {goalLifecycleNotice ? (
                      <div className={`mx-3 mb-1 rounded-lg border px-2 py-1 text-[10.5px] ${goalLifecycleNotice.type === 'error' ? 'border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] text-[color:var(--status-danger-text)]' : 'border-ide-border chat-plan-subsurface text-ide-muted'}`}>
                        {goalLifecycleNotice.message}
                      </div>
                    ) : null}
                    <ChatPlanStatusStrip
                      key={`full:${planningProjectionKey || 'no-session'}`}
                      surfaceMode="full"
                      messages={chatSurfaceState.renderedMessages as any}
                      livePlanningProjection={livePlanningProjection}
                      projectionKey={planningProjectionKey}
                      goalLifecycleOverride={resolvedGoalLifecycleOverride}
                      onGoalLifecycleAction={handleGoalLifecycleActionStable}
                    />
                    <div className="chat-input-container">
                      <ChatInput
                        surfaceMode="full"
                        input={input}
                        setInput={setInput}
                        inputScopeKey={activeSessionKey}
                        sessionId={visibleSessionId}
                        attachments={attachments}
                        setAttachments={setAttachments}
                        onBeforeOpenAttachmentPicker={snapshotComposerDraft}
                        liveViewportAttachment={liveViewportAttachment}
                        onToggleLiveViewportAttachment={toggleLiveViewportAttachmentEnabled}
                        canStop={canStop}
                        interruptMode={interruptMode as InterruptMode}
                        toggleInterruptMode={toggleInterruptMode}
                        onSend={handleSendStable}
                        onStop={handleStopStable}
                        enableSlashCommands={false}
                        voiceMode={voice?.isVoiceMode}
                        isListening={voice?.isListening}
                        isProcessing={voice?.isProcessing}
                        isSpeaking={voice?.isSpeaking}
                        isVoiceSupported={voice?.isSupported}
                        onToggleVoiceMode={voice?.toggleVoiceMode ? handleVoiceToggleModeStable : undefined}
                        onToggleListening={voice?.toggleListening ? handleVoiceToggleListeningStable : undefined}
                        onStopAudio={voice?.stopAudioPlayback ? handleVoiceStopAudioPlaybackStable : undefined}
                        currentAIId={currentAI?.ai_instance_id || null}
                        ensureSessionId={ensureComposerSessionSeedAsync}
                        tokenGrid={tokenGrid}
                        tokenSession={tokenSession}
                      />
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Right Sidebar (Viewport) */}
          {viewportPanelOpen && (
            <>
              <Resizer
                direction="horizontal"
                onResize={handleViewportResize}
                onResizeStart={handleResizeStart}
                onResizeEnd={handleResizeEnd}
                resizeTarget="next"
                ignoreInteractionBlockers
                className="resizer-split-right chat-full-resizer"
              />
              <aside
                className="chat-full-viewport-panel relative flex min-h-0 flex-col"
                style={{ '--chat-full-viewport-width': `${viewportWidth}px` } as CSSProperties}
                aria-label={t('chat.viewportWorkspace')}
                data-testid="chat-full-viewport-panel"
                data-viewport-ownership={viewportOwnership}
              >
                <div
                  ref={viewportOwnership === 'external-global' ? setChatFullViewportHostRef : undefined}
                  className="chat-full-viewport-host flex min-h-0 min-w-0 flex-1"
                  data-chat-full-viewport-host={viewportOwnership}
                >
                  {viewportOwnership === 'internal' ? <UniversalViewport hideFullscreenButton /> : null}
                </div>
              </aside>
            </>
          )}
        </div>
      </div>

      <SessionBrowseModal
        open={sessionBrowseOpen}
        onClose={handleCloseSessionBrowse}
        sessions={sessions}
        currentSession={currentSession || null}
        currentAI={currentAI}
        loadingSessions={loadingSessions}
        loadingMoreSessions={loadingMoreSessions}
        hasMoreSessions={hasMoreSessions}
        onLoadMoreSessions={loadMoreSessions}
        onSelectSession={handleSelectBrowseSessionStable}
        onNewSession={handleNewSession}
        onDeleteSession={handleDeleteSidebarSessionStable}
        onRenameSession={handleRenameSession}
        onOpenRuntimeSession={requestChatSessionOpen}
      />

      {governanceModalOpen ? (
        <SessionGovernanceModal
          open={governanceModalOpen}
          onClose={handleCloseGovernanceModal}
          session={currentSession || null}
          aiInstances={aiInstances as Array<{ ai_instance_id?: string; name?: string; profile_image_url?: string | null }>}
        />
      ) : null}

      {/* Voice settings 모달 */}
      {voiceSettingsOpen ? (
        <Suspense fallback={null}>
          <LazyVoiceSettingsModal
            isOpen={voiceSettingsOpen}
            onClose={() => setVoiceSettingsOpen(false)}
          />
        </Suspense>
      ) : null}
      <HITLPromptModal
        open={Boolean(hitlRequest) && hitlVisible}
        request={hitlRequest as HITLModalRequest | null}
        submitting={hitlSubmitting}
        onDecision={(decision: HITLDecision) => handleHitlDecision({
          approved: decision.approved,
          userResponse: decision.userResponse?.modified_input,
          answer: decision.userResponse?.answer,
        })}
        onClose={closeHitlPrompt}
      />
      {isStreamWorkbenchOpen ? (
        <Suspense fallback={null}>
          <LazyStreamWorkbench
            debugMode={debugMode}
            isOpen={isStreamWorkbenchOpen}
            onClose={() => setIsStreamWorkbenchOpen(false)}
          />
        </Suspense>
      ) : null}
    </div>
  )
}

export default memo(ChatFull)
