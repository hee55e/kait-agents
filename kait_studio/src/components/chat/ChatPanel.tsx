/**
 * ChatPanel - Panel Mode (Sidebar)
 *
 * Full 모드에서 파생된 사이드바용 채팅 패널
 * useChatCore 훅을 사용하여 공통 로직 공유
 *
 * 특징:
 * - 사이드바에 최적화된 컴팩트 UI
 * - 세션 Select기 드롭다운
 * - 음성 모드 지원
 * - Debug mode
 * - 그래프 동기화
 */

import { ArrowLeft, ArrowRight, Bug, Loader2, Maximize2, Plus, Settings, ShieldCheck, Sparkles, X } from 'lucide-react'
import { lazy, memo, Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent as ReactMouseEvent } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'

// UI Primitives
import { Panel, PanelHeader, PanelContent } from '../ui/Panel'
import { IconButton } from '../ui/Button'
import ChatPanelOpeningFrame from './ChatPanelOpeningFrame'
import { AIIdentityAvatar } from '../ui/AIIdentityAvatar'

// Core 훅 및 컴포넌트
import { useChatCore } from './core'
import ChatInput from './ChatInput'
import ChatPlanStatusStrip, { type GoalLifecycleIntent, type GoalLifecycleProjectionOverride } from './ChatPlanStatusStrip'
import { resolveGoalLifecycleProjectionOverride } from './goalLifecycleProjection'

import { resolveSessionPlanningProjectionKey } from './core/session/sessionPlanningProjectionSelection'
import { buildGoalLifecycleProjectionOverride, runSessionGoalLifecycleMutation, shouldAutoDismissGoalLifecycleNotice, type GoalLifecycleNotice } from './goalLifecycle'
import ChatMessageList from './ChatMessageList'
import { ResponseChoiceSubmitContext } from './contracts/responseChoiceSubmit'
import ChatSessionOpeningState from './ChatSessionOpeningState'
import ScrollToLatestButton from './ScrollToLatestButton'
import HITLPromptModal, { type HITLDecision, type HITLRequest as HITLModalRequest } from './HITLPromptModal'
import RuntimeStatusRail from './RuntimeStatusRail'
import SessionGovernanceModal from './SessionGovernanceModal'
import SessionBrowseModal from './SessionBrowseModal'
import SessionSelector from './SessionSelector'
import ChatMiniEmptyState from './modes/ChatMiniEmptyState'
import { ConfirmModal, useConfirm } from '../ui'
import { VoiceModePanel } from '../voice'
import { extractMessageIdentity, useAIIdentityMaps } from './utils/actorIdentity'
import { resolveChatSessionOwnerIdentity, type ChatSessionOwnerMessageLike } from './utils/sessionOwnerIdentity'
import { resolveSessionSubscription, useSessionSubscriptionIndex } from './utils/sessionSubscriptions'
import { resolveSessionDisplayMessageCount } from './utils/sessionMessageCount'
import type { ChatMessage, Session, UseChatCoreOptions } from './core/types'
import { ChatRuntimeScopeProvider } from './ChatRuntimeScopeContext'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { useStableChatSurfaceState } from './chatSurfaceState'
import { resolveBottomOverlayScrollInset, useBottomOverlayInset } from './useBottomOverlayInset'
import {
  SessionActivityPinLayer,
  hasTurnContinuationProjection,
  useSessionActivity,
  type SessionActivityDetailsController,
} from './sessionActivity'
import { startWorkspaceInteractionFastPath } from '../../utils/workspaceInteractionFastPath'

/** Component props */
export interface ChatPanelProps {
  width?: number
  onClose?: () => void
  dockSide?: 'left' | 'right'
  forceVisible?: boolean
  mode?: 'dock' | 'canvas'
  scope?: UseChatCoreOptions['scope']
  embeddedInTabbedPanel?: boolean
}

const LazyVoiceSettingsModal = lazy(() => import('../voice/VoiceSettingsModal'))
const LazyStreamWorkbench = lazy(() => import('../debug/workbench/StreamWorkbench').then((module) => ({ default: module.StreamWorkbench })))

function resolveLatestResidentAIMessageOwnerCandidate(
  messages: Array<{ role?: unknown; metadata?: unknown }> | null | undefined
): ChatSessionOwnerMessageLike[] {
  if (!Array.isArray(messages) || messages.length === 0) return []

  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const candidate = messages[index]
    const identity = extractMessageIdentity(candidate?.metadata)
    const actor = identity.actor
    if (actor?.kind === 'resident_ai' && typeof actor.id === 'string' && actor.id.trim()) {
      return [candidate]
    }
  }

  return []
}

function useEventHandler<T extends (...args: any[]) => any>(handler: T): T {
  const handlerRef = useRef(handler)
  useEffect(() => {
    handlerRef.current = handler
  }, [handler])
  return useCallback((...args: Parameters<T>) => handlerRef.current(...args), []) as T
}

function useStableOptionalEventHandler<T extends (...args: any[]) => any>(handler: T | undefined): [T, boolean] {
  const handlerRef = useRef(handler)
  useEffect(() => {
    handlerRef.current = handler
  }, [handler])
  const stableHandler = useCallback((...args: Parameters<T>) => handlerRef.current?.(...args), []) as T
  return [stableHandler, Boolean(handler)]
}

/**
 * ChatPanel Component
 */
function ChatPanel({
  width: _width = 384,
  onClose: _onClose,
  dockSide = 'right',
  forceVisible = false,
  mode = 'dock',
  scope,
  embeddedInTabbedPanel = false,
}: ChatPanelProps) {
  const chatPanelOpen = useStore((state) => (state as any).chatPanelOpen)
  if (!forceVisible && !chatPanelOpen) return null
  return (
    <ChatRuntimeScopeProvider scope={scope}>
      <ChatPanelContent width={_width} onClose={_onClose} dockSide={dockSide} mode={mode} scope={scope} embeddedInTabbedPanel={embeddedInTabbedPanel} />
    </ChatRuntimeScopeProvider>
  )
}

function ChatPanelContent(props: ChatPanelProps) {
  const {
    dockSide = 'right',
    mode = 'dock',
    embeddedInTabbedPanel = false,
  } = props
  // Both dock and canvas chat surfaces mount the full useChatCore runtime + input on
  // first render. A canvas node spawned by AI activation (often collapsed) therefore
  // ran the whole session-lifecycle cascade synchronously on the interaction frame
  // (ChatPanelBody re-rendered ~10x, propagating to ChatInput/sidebar/canvas). Stage
  // canvas behind the same cheap opening frame as dock so the heavy mount lands AFTER
  // the click frame. (Hook keeps its historical name; it now covers canvas too.)
  const isInitialDockPanelBodyReady = useDeferredInitialDockPanelBodyReady(mode === 'dock' || mode === 'canvas')

  if (!isInitialDockPanelBodyReady) {
    return <ChatPanelOpeningFrame dockSide={dockSide} embeddedInTabbedPanel={embeddedInTabbedPanel} />
  }

  return (
    <ChatPanelBody
      {...props}
      dockSide={dockSide}
      mode={mode}
      embeddedInTabbedPanel={embeddedInTabbedPanel}
    />
  )
}

function useDeferredInitialDockPanelBodyReady(enabled: boolean): boolean {
  const [ready, setReady] = useState(() => !enabled)

  useEffect(() => {
    if (!enabled) {
      setReady(true)
      return undefined
    }

    startWorkspaceInteractionFastPath()
    setReady(false)

    let cancelled = false
    let timeoutId: number | null = null
    let firstFrameId: number | null = null
    let secondFrameId: number | null = null

    const markReady = () => {
      if (cancelled) return
      setReady(true)
    }

    if (typeof window.requestAnimationFrame !== 'function') {
      timeoutId = window.setTimeout(markReady, 0)
    } else {
      firstFrameId = window.requestAnimationFrame(() => {
        firstFrameId = null
        secondFrameId = window.requestAnimationFrame(() => {
          secondFrameId = null
          markReady()
        })
      })
    }

    return () => {
      cancelled = true
      if (timeoutId !== null) window.clearTimeout(timeoutId)
      if (firstFrameId !== null) window.cancelAnimationFrame(firstFrameId)
      if (secondFrameId !== null) window.cancelAnimationFrame(secondFrameId)
    }
  }, [enabled])

  return ready
}

function ChatPanelBody({
  width: _width = 384,
  onClose: _onClose,
  dockSide = 'right',
  mode = 'dock',
  scope,
  embeddedInTabbedPanel = false,
}: ChatPanelProps) {
  const [isStreamWorkbenchOpen, setIsStreamWorkbenchOpen] = useState(false)
  const [governanceModalOpen, setGovernanceModalOpen] = useState(false)
  const [sessionBrowseOpen, setSessionBrowseOpen] = useState(false)
  const { t } = useTranslation()
  const [goalLifecycleNotice, setGoalLifecycleNotice] = useState<GoalLifecycleNotice | null>(null)
  const [goalLifecycleOverride, setGoalLifecycleOverride] = useState<GoalLifecycleProjectionOverride | null>(null)
  const {
    toggleChatPanel,
    chatPanelDock,
    toggleChatPanelDock,
    openChatFull,
    aiInstances,
    subscribeChatSession,
    requestChatSessionOpen,
    sessionPlanningProjections,
    openAIInstanceEditor,
    setCurrentAI,
  } = useStore((state) => ({
    toggleChatPanel: (state as any).toggleChatPanel,
    chatPanelDock: (state as any).chatPanelDock,
    toggleChatPanelDock: (state as any).toggleChatPanelDock,
    openChatFull: (state as any).openChatFull,
    aiInstances: (state as any).aiInstances,
    subscribeChatSession: (state as any).subscribeChatSession,
    requestChatSessionOpen: (state as any).requestChatSessionOpen,
    sessionPlanningProjections: state.sessionPlanningProjections,
    openAIInstanceEditor: state.openAIInstanceEditor,
    setCurrentAI: (state as any).setCurrentAI,
  }), shallow)
  const { aiProfileImagesById, aiNamesById } = useAIIdentityMaps(
    aiInstances as Array<{ ai_instance_id?: string; profile_image_url?: string; name?: string }>
  )
  const handleOpenChatFull = useCallback(() => {
    openChatFull()
  }, [openChatFull])

  // Confirm 모달
  const [confirmDelete, confirmModalProps] = useConfirm('delete-session')
  const isCanvasMode = mode === 'canvas'
  const handleOpenGovernanceModal = useCallback(() => setGovernanceModalOpen(true), [])
  const handleCloseGovernanceModal = useCallback(() => setGovernanceModalOpen(false), [])
  const handleOpenSessionBrowse = useCallback(() => setSessionBrowseOpen(true), [])
  const handleCloseSessionBrowse = useCallback(() => setSessionBrowseOpen(false), [])

  // Core 훅 사용 (모든 옵션 Enable - Panel은 Full과 동일한 기능)
  const {
    // 상태
    input,
    setInput,
    sessions,
    sessionId,
    loadingSessions,
    loadingMoreSessions,
    refreshingSessions,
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
    refreshSessions,
    handleNewSession,
    handleDeleteSession: coreDeleteSession,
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
    enableGraphSync: !isCanvasMode,
    enableSidebarRefresh: !isCanvasMode,
    enableSlashCommands: true,
    enableDebugMode: true,
    enableSessionSelector: true,
    enableAutoCloseSidebar: false,
    scope,
  })

  const planningProjectionKey = resolveSessionPlanningProjectionKey({
    projections: sessionPlanningProjections,
    sessionId,
    activeSessionKey,
    currentSessionId: currentSession?.session_id || null,
  })
  const livePlanningProjection = planningProjectionKey
    ? sessionPlanningProjections?.[planningProjectionKey] ?? null
    : null
  const resolvedGoalLifecycleOverride = useMemo(() => resolveGoalLifecycleProjectionOverride({
    syncOverride: goalLifecycleSyncOverride,
    localOverride: goalLifecycleOverride,
  }), [goalLifecycleOverride, goalLifecycleSyncOverride])

  const stableHandleSend = useEventHandler(handleSend as (textOverride?: string) => Promise<void> | void)

  const stableHandleStop = useEventHandler(handleStop)
  const stableToggleInterruptMode = useEventHandler(toggleInterruptMode)
  const handleOpenVoiceSettings = useCallback(() => setVoiceSettingsOpen(true), [setVoiceSettingsOpen])
  const stableHandleInlineHitlDecision = useEventHandler(handleInlineHitlDecision)
  const stableHandleGoalLifecycleAction = useEventHandler((intent: GoalLifecycleIntent) => {
    void runSessionGoalLifecycleMutation({
      sessionId,
      intent,
      setNotice: setGoalLifecycleNotice,
    }).then((response) => {
      const override = response ? buildGoalLifecycleProjectionOverride(response, intent) : null
      if (override) setGoalLifecycleOverride(override)
    })
  })
  const stableHandleUpdateMessage = useEventHandler(handleUpdateMessage)
  const stableHandleDeleteMessage = useEventHandler(handleDeleteMessage)
  const stableHandleDeleteTurn = useEventHandler(handleDeleteTurn)
  const [stableToggleVoiceMode, hasToggleVoiceMode] = useStableOptionalEventHandler(voice?.toggleVoiceMode)
  const [stableToggleListening, hasToggleListening] = useStableOptionalEventHandler(voice?.toggleListening)
  const [stableStopAudioPlayback, hasStopAudioPlayback] = useStableOptionalEventHandler(voice?.stopAudioPlayback)
  const currentAIProfileImage = useMemo(
    () => toRenderableProfileImageUrl((currentAI as { profile_image_url?: string } | null)?.profile_image_url),
    [currentAI]
  )
  useEffect(() => {
    setGoalLifecycleNotice(null)
    setGoalLifecycleOverride(null)
  }, [activeSessionKey, sessionId])

  useEffect(() => {
    if (!shouldAutoDismissGoalLifecycleNotice(goalLifecycleNotice)) return
    const timer = window.setTimeout(() => setGoalLifecycleNotice(null), 3500)
    return () => window.clearTimeout(timer)
  }, [goalLifecycleNotice])

  const sessionSubscriptionIndex = useSessionSubscriptionIndex()

  // Delete Confirm 모달과 함께 Delete session
  const handleDeleteSession = useCallback(async (targetSessionId: string) => {
    const confirmed = await confirmDelete({
      title: 'Delete conversation',
      message: 'Delete this conversation?\nThis action cannot be undone.',
      confirmText: 'Delete',
      cancelText: 'Cancel',
      variant: 'danger',
    })

    if (confirmed) {
      await coreDeleteSession(targetSessionId)
    }
  }, [confirmDelete, coreDeleteSession])

  const closeHandler = _onClose ?? toggleChatPanel
  const dockLeft = chatPanelDock === 'left'
  const governanceIcon = useMemo(() => <ShieldCheck size={14} />, [])
  const voiceSettingsIcon = useMemo(() => <Settings size={14} />, [])
  const debugIcon = useMemo(() => <Bug size={14} />, [])
  const newChatIcon = useMemo(() => <Plus size={14} />, [])
  const dockSideIcon = useMemo(() => (dockLeft ? <ArrowRight size={14} /> : <ArrowLeft size={14} />), [dockLeft])
  const maximizeIcon = useMemo(() => <Maximize2 size={14} />, [])
  const closeIcon = useMemo(() => <X size={14} />, [])

  const selectedSessionTarget = useMemo(() => {
    if (!sessionId) return null
    if (currentSession && currentSession.session_id === sessionId) return currentSession
    return sessions.find((session) => session.session_id === sessionId) || null
  }, [currentSession, sessionId, sessions])

  const selectedSessionName = useMemo(() => {
    const rawName = typeof selectedSessionTarget?.name === 'string'
      ? selectedSessionTarget.name.trim()
      : ''
    if (rawName) return rawName
    if (!sessionId) return null
    return `Session ${sessionId.slice(0, 8)}`
  }, [selectedSessionTarget, sessionId])

  const selectedSessionMessageCount = useMemo(() => {
    return resolveSessionDisplayMessageCount(selectedSessionTarget)
  }, [selectedSessionTarget])

  const selectedSessionSubscription = useMemo(() => (
    resolveSessionSubscription(
      sessionSubscriptionIndex,
      selectedSessionTarget?.session_id || sessionId,
      activeSessionKey,
    )
  ), [activeSessionKey, selectedSessionTarget?.session_id, sessionId, sessionSubscriptionIndex])

  const latestMessageIdentityMetadata = Array.isArray(chatMessages) && chatMessages.length > 0
    ? (chatMessages[chatMessages.length - 1] as { metadata?: unknown } | null | undefined)?.metadata
    : null
  const chatSessionOwnerMessageCandidates = useMemo(() => (
    resolveLatestResidentAIMessageOwnerCandidate(chatMessages as Array<{ role?: unknown; metadata?: unknown }>)
  ), [chatMessages.length, latestMessageIdentityMetadata])

  const chatSessionOwner = useMemo(() => (
    resolveChatSessionOwnerIdentity({
      session: selectedSessionTarget as Record<string, unknown> | null,
      subscription: selectedSessionSubscription,
      currentAI: currentAI as { ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null } | null,
      aiInstances: aiInstances as Array<{ ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null }>,
      messages: chatSessionOwnerMessageCandidates,
    })
  ), [aiInstances, chatSessionOwnerMessageCandidates, currentAI, selectedSessionSubscription, selectedSessionTarget])

  const chatSessionOwnerProfileImage = chatSessionOwner.profileImageUrl || (!chatSessionOwner.explicit ? currentAIProfileImage : null)
  const chatSessionOwnerName = chatSessionOwner.aiName || (!chatSessionOwner.explicit ? String((currentAI as { name?: string } | null)?.name || 'AI') : 'AI')
  const chatSessionOwnerId = chatSessionOwner.aiInstanceId || (!chatSessionOwner.explicit ? (currentAI as { ai_instance_id?: string } | null)?.ai_instance_id : undefined)
  const aiDescription = typeof currentAI?.description === 'string' ? currentAI.description.trim() : ''
  const showAIIntroduction = aiDescription.length > 0 && aiDescription.length <= 120 && !/[\r\n]/.test(aiDescription)
  const sessionActivity = useSessionActivity({
    messages: chatMessages,
    sessionId,
    sessionKey: activeSessionKey,
    sessionName: selectedSessionName,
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
    () => hasTurnContinuationProjection(chatMessages as any, sessionActivity),
    [chatMessages, sessionActivity],
  )

  useEffect(() => {
    if (!selectedSessionSubscription) return
    if (!chatSessionOwner.explicit || !chatSessionOwner.aiInstanceId) return
    if (selectedSessionSubscription.aiInstanceId === chatSessionOwner.aiInstanceId) return

    subscribeChatSession?.({
      sessionKey: selectedSessionSubscription.sessionKey,
      sessionId: selectedSessionSubscription.sessionId,
      sessionName: selectedSessionSubscription.sessionName,
      aiInstanceId: chatSessionOwner.aiInstanceId,
      aiName: chatSessionOwner.aiName || selectedSessionSubscription.aiName || undefined,
      profileImageUrl: chatSessionOwner.profileImageUrl || selectedSessionSubscription.profileImageUrl || null,
      source: selectedSessionSubscription.sourceKind,
      triggerId: selectedSessionSubscription.triggerId,
      executionId: selectedSessionSubscription.executionId,
      status: selectedSessionSubscription.status,
      executionStatus: selectedSessionSubscription.executionStatus,
      deliveryStatus: selectedSessionSubscription.deliveryStatus,
      notify: selectedSessionSubscription.notify,
    })
  }, [chatSessionOwner, selectedSessionSubscription, subscribeChatSession])

  const handleOpenSelectedSession = useCallback(() => {
    if (!selectedSessionTarget) return
    void handleSelectSession(selectedSessionTarget, { actionLabel: 'chat_panel_selected_session' })
  }, [handleSelectSession, selectedSessionTarget])

  const handleSelectSessionFromPanel = useCallback((session: Session) => {
    void handleSelectSession(session, { actionLabel: 'chat_panel_session_list' })
  }, [handleSelectSession])

  const handleSelectSessionFromBrowse = useCallback((session: Session) => {
    void handleSelectSession(session, { actionLabel: 'chat_panel_session_browse' })
  }, [handleSelectSession])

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

  const chatSurfaceState = useStableChatSurfaceState<ChatMessage>({
    surfaceIdentity: selectedSessionTarget?.session_id || sessionId || 'default',
    messages: chatMessages,
    chatLoading,
    streamingPhase: effectiveStreamingPhase,
  })
  // React Scan showed ChatPanelContent spending most of its render time in an
  // internal deferred state update during token streaming. The panel is already a
  // compact secondary surface; defer work inside message/tool block owners, not by
  // duplicating the entire panel message array as component state.
  const renderedMessages = chatSurfaceState.renderedMessages
  const lastPanelBottomOverlayInsetRef = useRef<number | null>(null)
  const handleBottomOverlayHeightChange = useCallback((height: number) => {
    const scrollNode = scrollContainerRef.current
    if (!scrollNode) return
    const nextInset = resolveBottomOverlayScrollInset(height, scrollNode, {
      maxInset: null,
    })
    const nextInsetValue = `${nextInset}px`
    if (
      lastPanelBottomOverlayInsetRef.current === nextInset &&
      scrollNode.style.getPropertyValue('--chat-panel-bottom-overlay-inset') === nextInsetValue
    ) {
      return
    }

    lastPanelBottomOverlayInsetRef.current = nextInset
    scrollNode.style.setProperty('--chat-panel-bottom-overlay-inset', nextInsetValue)

    handleScrollSurfaceLayoutShift()
  }, [handleScrollSurfaceLayoutShift, scrollContainerRef])
  const { overlayRef: bottomOverlayRef } = useBottomOverlayInset({
    stateful: false,
    // React Scan reports for the header chat-panel toggle were dominated by
    // browser "other time", not React render time. Avoid a sync layout read in
    // the mount commit; the ResizeObserver/RAF path can apply the inset after
    // the first paint without re-rendering ChatPanelContent.
    deferInitialMeasure: true,
    notifyOnUnchangedHeight: false,
    onHeightChange: handleBottomOverlayHeightChange,
  })
  const panelScrollInsetStyle = useMemo<CSSProperties>(() => ({
    paddingBottom: 'calc(var(--chat-panel-bottom-overlay-inset, 0px) + 16px)',
    scrollPaddingBottom: 'calc(var(--chat-panel-bottom-overlay-inset, 0px) + 16px)',
  }), [])

  return (
    <Panel
      variant={dockSide === 'left' ? 'surface-left' : 'surface-right'}
      className={embeddedInTabbedPanel
        ? 'chat-panel-root chat-panel-root--tabbed chat-material-surface chat-material-surface--panel'
        : 'chat-panel-root chat-material-surface chat-material-surface--panel'}
    >
      {/* 헤더 */}
      <PanelHeader className="chat-panel-header space-y-3">
        <div className="chat-panel-header-main flex items-center justify-between">
          <div className="chat-panel-identity flex items-center gap-2">
            <AIIdentityAvatar
              aiInstanceId={chatSessionOwnerId}
              profileImageUrl={chatSessionOwnerProfileImage}
              alt={chatSessionOwnerName}
              size={20}
              className="chat-panel-identity-avatar"
            />
            <div className="chat-panel-title-stack min-w-0">
              <h2 className="chat-panel-title text-sm font-semibold leading-4 text-ide-text">AI Chat</h2>
              {chatSessionOwnerName ? (
                <p className="chat-panel-subtitle max-w-[180px] truncate text-[10px] leading-3 text-ide-muted">
                  {chatSessionOwner.explicit ? `${chatSessionOwnerName} session` : chatSessionOwnerName}
                </p>
              ) : null}
            </div>
          </div>
          <div className="action-bar chat-panel-action-bar">
            {currentSession?.session_id ? (
              <IconButton
                icon={governanceIcon}
                size="sm"
                onClick={handleOpenGovernanceModal}
                title={t('chatGovernance.openAction')}
              />
            ) : null}
            <IconButton
              icon={voiceSettingsIcon}
              size="sm"
              onClick={handleOpenVoiceSettings}
              title="Voice settings"
            />
            {mode !== 'canvas' && (
              <IconButton
                icon={debugIcon}
                size="sm"
                active={debugMode}
                onClick={handleToggleDebugMode}
                onContextMenu={handleOpenStreamWorkbench}
                title="Debug mode (right-click: Stream Workbench)"
              />
            )}
            <IconButton
              icon={newChatIcon}
              size="sm"
              onClick={handleNewSession}
              title="New chat"
            />
            {mode !== 'canvas' && (
              <IconButton
                icon={dockSideIcon}
                size="sm"
                onClick={toggleChatPanelDock}
                title={dockLeft ? 'Move right' : 'Move left'}
              />
            )}
            {mode !== 'canvas' && (
              <IconButton
                icon={maximizeIcon}
                size="sm"
                onClick={handleOpenChatFull}
                title="Fullscreen"
              />
            )}
            <IconButton
              icon={closeIcon}
              size="sm"
              onClick={closeHandler}
            />
          </div>
        </div>

        {/* 세션 Select */}
        {currentAI && (
          <SessionSelector
            sessions={sessions}
            sessionId={sessionId || undefined}
            currentSession={currentSession}
            currentAiInstanceId={currentAI.ai_instance_id}
            loadingSessions={loadingSessions}
            loadingMoreSessions={loadingMoreSessions}
            refreshingSessions={refreshingSessions}
            hasMoreSessions={hasMoreSessions}
            onLoadMoreSessions={loadMoreSessions}
            onRefreshSessions={refreshSessions}
            onOpenBrowse={handleOpenSessionBrowse}
            onSelectSession={handleSelectSessionFromPanel}
            onNewSession={handleNewSession}
            onDeleteSession={handleDeleteSession}
            onRenameSession={handleRenameSession}
            onTogglePinSession={handleTogglePinSession}
          />
        )}
      </PanelHeader>

      {/* 음성 모드 패널 */}
      {voice && (
        <VoiceModePanel
          isEnabled={voice.isVoiceMode}
          isListening={voice.isListening}
          isProcessing={voice.isProcessing}
          isSpeaking={voice.isSpeaking}
          isSupported={voice.isSupported}
          error={voice.error}
          onToggleMic={hasToggleListening ? stableToggleListening : undefined}
          onStopAudio={hasStopAudioPlayback ? stableStopAudioPlayback : undefined}
          continuousMode={voice.continuousMode}
          transportMode={voice.transportMode}
          voiceSLO={voice.voiceSLO}
          liveTranscript={voice.liveTranscript}
        />
      )}

      <div className="relative flex flex-col flex-1 min-h-0 overflow-hidden">
        {/* 메시지 영역 */}
        <PanelContent
          ref={scrollContainerRef}
          onScroll={handleScroll}
          className="space-y-4 chat-message-list"
          style={panelScrollInsetStyle}
        >
          {loadingOlderSessionHistory ? (
            <div
              className="sticky top-2 z-20 mb-1 flex justify-center"
              role="status"
              aria-live="polite"
              aria-label="Loading older conversation"
            >
              <div className="inline-flex items-center gap-2 rounded-full border border-ide-border/70 px-3 py-1.5 text-[11px] font-medium text-ide-muted shadow-[0_8px_24px_rgba(0,0,0,0.18)] backdrop-blur-sm">
                <Loader2 size={13} className="animate-spin text-ide-accent" aria-hidden="true" />
                <span>Loading older conversation</span>
              </div>
            </div>
          ) : null}
          {chatSurfaceState.showOpeningState ? (
            <ChatSessionOpeningState sessionName={selectedSessionName} />
          ) : chatSurfaceState.showEmptyState ? (
          sessionId ? (
          <div className="empty-state">
            <div className="empty-state-icon-gradient">
              <AIIdentityAvatar
                aiInstanceId={chatSessionOwnerId}
                profileImageUrl={chatSessionOwnerProfileImage}
                alt={chatSessionOwnerName}
                size={64}
              />
            </div>
            <>
                <p className="empty-state-title">Selected session</p>
                <p className="empty-state-description">
                  {selectedSessionName ? `Current: ${selectedSessionName}` : 'A session is selected.'}
                  {selectedSessionMessageCount === 0
                    ? ' This session has no messages yet.'
                    : selectedSessionMessageCount !== null
                      ? ` Expected messages: ${selectedSessionMessageCount}.`
                      : ' Open it to synchronize messages.'}
                </p>
                <div className="mt-4 flex flex-wrap justify-center gap-2 px-2">
                  <button
                    type="button"
                    className="chip text-left"
                    onClick={handleOpenSelectedSession}
                    disabled={!selectedSessionTarget || loadingSessions}
                  >
                    Open this session
                  </button>
                  <button
                    type="button"
                    className="chip text-left"
                    onClick={handleNewSession}
                    disabled={chatLoading}
                  >
                    Start new chat
                  </button>
                </div>
                <p className="mt-2 text-[11px] text-ide-muted font-mono">
                  {sessionId}
                </p>
              </>
          </div>
          ) : (
            <div className="chat-panel-empty w-full">
              <ChatMiniEmptyState
                currentAI={(currentAI as any) || null}
                onOpenAIControls={() => openAIInstanceEditor((currentAI as any)?.ai_instance_id ?? null)}
                onOpenConversationList={handleOpenSessionBrowse}
              />
            </div>
          )
        ) : (
          <ResponseChoiceSubmitContext.Provider value={stableHandleSend}>
          <ChatMessageList
            messages={renderedMessages as any}
            surfaceIdentity={selectedSessionTarget?.session_id || sessionId || 'default'}
            sessionId={selectedSessionTarget?.session_id || sessionId || null}
            compact
            onUpdate={stableHandleUpdateMessage}
            onDeleteMessage={stableHandleDeleteMessage}
            onDeleteTurn={stableHandleDeleteTurn}
            deleteBlocked={isDeleteBlocked}
            deletingMessageIds={deletingMessageIds}
            deletingTurnMessageIds={deletingTurnMessageIds}
            aiProfileImage={chatSessionOwnerProfileImage || undefined}
            currentAIId={chatSessionOwnerId || undefined}
            userProfileImage={(auth?.user as { profile_image_url?: string })?.profile_image_url}
            aiProfileImagesById={aiProfileImagesById}
            aiNamesById={aiNamesById}
            onInlineHitlDecision={stableHandleInlineHitlDecision as any}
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
        </PanelContent>

        <SessionActivityPinLayer
          variant="panel"
          sessionId={sessionId}
          sessionKey={activeSessionKey}
          sessionName={selectedSessionName}
          currentAIId={chatSessionOwnerId || null}
          currentAIName={chatSessionOwnerName}
          activity={sessionActivity}
          detailsController={sessionActivityDetailsController}
          hasTurnAdjacentCoordination={hasTurnAdjacentCoordination}
        />

        <div className="chat-bottom-overlay-shell pointer-events-none absolute inset-x-0 bottom-0 z-10">
          <div ref={bottomOverlayRef} className="chat-bottom-overlay-stack relative pointer-events-none">
            <div className="chat-bottom-overlay-support chat-bottom-overlay-support--panel" aria-hidden="true" />
            <div className="chat-bottom-overlay-content chat-bottom-overlay-content--panel relative z-[1] pointer-events-auto">
              <div className="pointer-events-none absolute inset-x-0 -top-9 z-10 flex justify-center sm:-top-10">
                <ScrollToLatestButton
                  visible={showScrollToLatest}
                  onClick={handleScrollToLatest}
                  size="compact"
                />
              </div>
              <RuntimeStatusRail
                variant="panel"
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
                key={`panel:${planningProjectionKey || 'no-session'}`}
                surfaceMode="panel"
                messages={renderedMessages as any}
                livePlanningProjection={livePlanningProjection}
                projectionKey={planningProjectionKey}
                goalLifecycleOverride={resolvedGoalLifecycleOverride}
                onGoalLifecycleAction={stableHandleGoalLifecycleAction}
              />

              {/* Input 영역 */}
              <ChatInput
                surfaceMode="panel"
                input={input}
                setInput={setInput}
                inputScopeKey={activeSessionKey}
                sessionId={selectedSessionTarget?.session_id || sessionId || null}
                attachments={attachments}
                setAttachments={setAttachments}
                onBeforeOpenAttachmentPicker={snapshotComposerDraft}
                liveViewportAttachment={liveViewportAttachment}
                onToggleLiveViewportAttachment={toggleLiveViewportAttachmentEnabled}
                canStop={canStop}
                interruptMode={interruptMode as any}
                toggleInterruptMode={stableToggleInterruptMode}
                onSend={stableHandleSend}
                onStop={stableHandleStop}
                // 음성 모드
                voiceMode={voice?.isVoiceMode}
                isListening={voice?.isListening}
                isProcessing={voice?.isProcessing}
                isSpeaking={voice?.isSpeaking}
                isVoiceSupported={voice?.isSupported}
                onToggleVoiceMode={hasToggleVoiceMode ? stableToggleVoiceMode : undefined}
                onToggleListening={hasToggleListening ? stableToggleListening : undefined}
                onStopAudio={hasStopAudioPlayback ? stableStopAudioPlayback : undefined}
                currentAIId={currentAI?.ai_instance_id || null}
                ensureSessionId={ensureComposerSessionSeedAsync}
                tokenGrid={tokenGrid}
                tokenSession={tokenSession}
              />
            </div>
          </div>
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
        onSelectSession={handleSelectSessionFromBrowse}
        onNewSession={handleNewSession}
        onDeleteSession={handleDeleteSession}
        onRenameSession={handleRenameSession}
        onTogglePinSession={handleTogglePinSession}
        onOpenRuntimeSession={requestChatSessionOpen}
      />

      {/* Confirm 모달 */}
      <ConfirmModal {...confirmModalProps} />

      {/* Session governance modal */}
      {governanceModalOpen ? (
        <SessionGovernanceModal
          open={governanceModalOpen}
          onClose={handleCloseGovernanceModal}
          session={currentSession || null}
          aiInstances={aiInstances as Array<{ ai_instance_id?: string; name?: string; profile_image_url?: string }>}
        />
      ) : null}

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
        // 모달은 userResponse를 객체로 준다. 그대로 넘기면 문자열을 기대하는
        // handleHitlDecision이 입력값과 답변을 조용히 버린다.
        onDecision={(decision: HITLDecision) => {
          void handleHitlDecision({
            approved: decision.approved,
            userResponse: decision.userResponse?.modified_input,
            answer: decision.userResponse?.answer,
          })
        }}
        onClose={closeHitlPrompt}
      />
      {mode !== 'canvas' && isStreamWorkbenchOpen ? (
        <Suspense fallback={null}>
          <LazyStreamWorkbench
            debugMode={debugMode}
            isOpen={isStreamWorkbenchOpen}
            onClose={() => setIsStreamWorkbenchOpen(false)}
          />
        </Suspense>
      ) : null}
    </Panel>
  )
}

export default memo(ChatPanel)
