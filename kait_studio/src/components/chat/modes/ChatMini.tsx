/**
 * ChatMini - Compact Companion Mode
 *
 * 스마트폰 스타일의 미니멀한 플로팅 채팅 UI
 *
 * 디자인 원칙:
 * - 미니멀: 깔끔한 디자인
 * - 모바일 퍼스트: 스마트폰 채팅 앱 UX
 * - 드래그 가능: 플로팅 윈도우 (브라우저 모드)
 * - 리사이즈: 프리셋 크기
 * - 테마 지원: 라이트/다크 모드 호환
 */

import { lazy, memo, Suspense, useEffect, useLayoutEffect, useState, useRef, useCallback, useMemo, type ChangeEvent, type CSSProperties, type MouseEvent } from 'react'
import {
  Bot,

  BellRing,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  ExternalLink,
  MoreVertical,
  Menu,
  Loader2,
  Palette,
  Settings2,
  Sparkles,
  Sun,
  VolumeX,
  X,
  Moon,
} from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'

import { useChatCore } from '../core'
import { useTranslation } from '../../../locales'
import type { Attachment as ChatAttachment, ChatMessage, Session } from '../core/types'
import { isViewportContextAttachment } from '../ViewportAttachmentChip'
import ChatMessageList from '../ChatMessageList'
import { ResponseChoiceSubmitContext } from '../contracts/responseChoiceSubmit'
import { ConversationResultFollowupContext } from '../ConversationResultPreview'
import ChatPlanStatusStrip, { type GoalLifecycleIntent, type GoalLifecycleProjectionOverride } from '../ChatPlanStatusStrip'
import { buildGoalLifecycleProjectionOverride, runSessionGoalLifecycleMutation, shouldAutoDismissGoalLifecycleNotice, type GoalLifecycleNotice } from '../goalLifecycle'

import { resolveGoalLifecycleProjectionOverride } from '../goalLifecycleProjection'
import { resolveSessionPlanningProjectionKey } from '../core/session/sessionPlanningProjectionSelection'
import ChatSessionOpeningState from '../ChatSessionOpeningState'
import ScrollToLatestButton from '../ScrollToLatestButton'
import RuntimeStatusRail from '../RuntimeStatusRail'
import PromptPinsTrigger from '../PromptPinsTrigger'
import HITLPromptModal, { type HITLDecision, type HITLRequest as HITLModalRequest } from '../HITLPromptModal'
import SessionGovernanceModal from '../SessionGovernanceModal'
import SessionBrowseModal from '../SessionBrowseModal'
import { resolveBottomOverlayScrollInset, useBottomOverlayInset } from '../useBottomOverlayInset'
import TokenGridIndicator from '../TokenGridIndicator'
import AIIdentityAvatar from '../../ui/AIIdentityAvatar'
import useStore from '../../../stores/useStore'
import { clearTransientFilePickerIntent } from '../core/helpers/filePickerLifecycle'
import {
  appendLocalAttachmentsFromFiles,
  mergeAttachmentUpdate,
} from '../core/helpers/localAttachments'
import apiClient from '../../../api/client'
import { loadAIInstancesCached } from '../../../resources/aiCatalogResource'
import { isElectron } from '../../../utils/platform'
import { toRenderableProfileImageUrl } from '../../../utils/profileImageGuard'
import { useAIIdentityMaps } from '../utils/actorIdentity'
import { resolveChatSessionOwnerIdentity } from '../utils/sessionOwnerIdentity'
import { resolveSessionSubscription, useSessionSubscriptionIndex } from '../utils/sessionSubscriptions'
import { useStableChatSurfaceState } from '../chatSurfaceState'
import {
  SessionActivityPinLayer,
  hasTurnContinuationProjection,
  useSessionActivity,
  type SessionActivityDetailsController,
} from '../sessionActivity'
import { QueueWorkbenchPinLayer } from '../queue'
import ChatMiniComposer from './ChatMiniComposer'
import ChatMiniEmptyState from './ChatMiniEmptyState'
import ChatMiniRuntimeActivityStrip from './ChatMiniRuntimeActivityStrip'

import { useChatMiniMobileTextSelection } from './useChatMiniMobileTextSelection'

import WorldlineHorizon from '../scene/WorldlineHorizon'
import { resolveChatScenePhase, resolveChatScenePolicy } from '../scene/chatSceneContract'
import type { ConversationHubScope } from './ChatMiniConversationHub'
import { getColorStyleCatalogForTheme } from '../../../theme/colorStyleCatalog'
import type { ColorStyleMode, ColorStyleSlots } from '../../../theme/colorStyleContract'
import type { ThemeMode } from '../../../theme/themeContract'
import type { AIInstance as ApiAIInstance } from '../../../api/aiCore.contract'
import {
  buildKaitMiniCanonicalUrl,
  buildKaitMiniLatestApkUrl,
  buildKaitMiniUpdatePageUrl,
  MOBILE_PUBLIC_BACK_REQUEST_EVENT,
  openExternalWindow,
  resolveMobilePublicRuntimeOrigin,
} from '../../../utils/mobilePublic'

import {
  isMiniNativeActivityBridgeAvailable,
  openMiniNativeNotificationSettings,
  requestMiniNativeNotificationSettings,
  requestMiniNativeWidgetPin,
  setMiniNativeNotificationsEnabled,
  subscribeMiniNativeNotificationSettings,
  type MiniNativeNotificationSettings,
} from '../../../services/miniNativeActivityBridge'

const LazyAccentColorPicker = lazy(() => import('../../ui/AccentColorPicker'))
const LazyTriggerPanel = lazy(() => import('../../triggers/TriggerPanel'))
const LazyChatMiniAIControlSheet = lazy(() => import('./ChatMiniAIControlSheet'))
const LazyChatMiniConversationHub = lazy(() => import('./ChatMiniConversationHub'))
const LazyMiniViewportCompanion = lazy(() => import('./MiniViewportCompanion'))
const LazyMiniViewportMobileWorkspace = lazy(() => import('./MiniViewportMobileWorkspace'))

/** Size preset definition */
interface SizePreset {
  name: string
  width: number
  height: number
  icon: string
}

/** Position for dragging */
interface Position {
  x: number
  y: number
}

/** Drag start reference */
interface DragStartRef {
  x: number
  y: number
  posX: number
  posY: number
}

/** View mode type */
type ViewMode = 'chat' | 'sessions' | 'menu' | 'triggers'

type AIInstance = ApiAIInstance

/** Store state subset */
interface StoreState {
  aiInstances: AIInstance[]
  setAiInstances: (instances: AIInstance[]) => void
  setCurrentAI: (ai: AIInstance) => void
  theme: ThemeMode
  setTheme: (theme: ThemeMode) => void
  colorStyleSlots: ColorStyleSlots
  setColorStyleForTheme: (theme: ThemeMode, colorStyle: ColorStyleMode) => void
  requestChatSessionOpen: (payload: {
    sessionKey: string
    sessionId?: string | null
    aiInstanceId?: string | null
    aiName?: string | null
    profileImageUrl?: string | null
  }) => void
  openAIInstanceEditor?: (aiInstanceId?: string | null) => void
  openExploreAIModal?: () => void
  openMiniAIProfileSheet?: (aiInstanceId?: string | null) => void
  closeMiniAIProfileSheet?: () => void
  miniAIProfileSheetOpen?: boolean
  openUserSettings?: () => void
  auth?: { user?: Record<string, unknown> | null } | null
  sessionPlanningProjections?: Record<string, import('../../../api/conversationCorpus.contract').SessionPlanningProjection>
}

/**
 * 크기 프리셋
 */
const SIZE_PRESETS: SizePreset[] = [
  { name: 'Compact', width: 320, height: 480, icon: 'S' },
  { name: 'Standard', width: 360, height: 640, icon: 'M' },
  { name: 'Plus', width: 390, height: 720, icon: 'L' },
  { name: 'Tablet', width: 600, height: 400, icon: '📱' },
  { name: 'MacBook', width: 800, height: 500, icon: '💻' },
]

const MINI_BOTTOM_CHROME_SCROLL_CLEARANCE_PX = 28
const MINI_BOTTOM_CHROME_REFLOW_PIN_THRESHOLD_PX = 48

const readAuthUserString = (user: Record<string, unknown> | null | undefined, key: string): string => {
  if (!user) return ''
  const value = user[key]
  return typeof value === 'string' ? value : ''
}

/** ChatMini component props */
export interface ChatMiniProps {
  onClose?: () => void
  onExpand?: () => void
  onAIChange?: (ai: AIInstance) => void
  externalAttachments?: ChatAttachment[]
  initialAI?: AIInstance
  className?: string
  width?: number
  height?: number
  initialPosition?: Position
  embedded?: boolean
  mobileFullscreen?: boolean
  enableMobileViewportWorkspace?: boolean
  scopedInstanceId?: string
  scopedSessionId?: string | null
  scopedSessionKey?: string
  onScopedSessionIdChange?: (sessionId: string | null) => void
}

/**
 * ChatMini Component
 *
 * Props:
 * - onAIChange: AI 변경 시 콜백 (갤러리 연동용)
 * - externalAttachments: 외부에서 주입되는 Attachment (갤러리 Select 이미지 등)
 * - initialAI: 초기 AI Settings (갤러리 바인딩 AI)
 */
function ChatMini({
  onClose,
  onExpand,
  onAIChange,
  externalAttachments,
  initialAI,
  className,
  width: initialWidth = 360,
  height: initialHeight = 640,
  initialPosition,
  embedded = false,
  mobileFullscreen = false,
  enableMobileViewportWorkspace = true,
  scopedInstanceId,
  scopedSessionId,
  scopedSessionKey,
  onScopedSessionIdChange,
}: ChatMiniProps) {
  const { t } = useTranslation()
  const {
    aiInstances,
    setAiInstances,
    setCurrentAI,
    theme,
    setTheme,
    colorStyleSlots,
    setColorStyleForTheme,
    requestChatSessionOpen,
    openAIInstanceEditor,
    openExploreAIModal,
    openMiniAIProfileSheet,
    closeMiniAIProfileSheet,
    miniAIProfileSheetOpen,
    openUserSettings,
    auth,
    sessionPlanningProjections,
  } = useStore((state) => ({
    aiInstances: state.aiInstances,
    setAiInstances: state.setAiInstances,
    setCurrentAI: state.setCurrentAI,
    theme: state.theme,
    setTheme: state.setTheme,
    colorStyleSlots: state.colorStyleSlots,
    setColorStyleForTheme: state.setColorStyleForTheme,
    requestChatSessionOpen: (state as any).requestChatSessionOpen as StoreState['requestChatSessionOpen'],
    openAIInstanceEditor: (state as any).openAIInstanceEditor as ((aiInstanceId?: string | null) => void) | undefined,
    openExploreAIModal: (state as any).openExploreAIModal as (() => void) | undefined,
    openMiniAIProfileSheet: (state as any).openMiniAIProfileSheet as ((aiInstanceId?: string | null) => void) | undefined,
    closeMiniAIProfileSheet: (state as any).closeMiniAIProfileSheet as (() => void) | undefined,
    miniAIProfileSheetOpen: ((state as any).miniAIProfileSheetOpen ?? false) as boolean,
    openUserSettings: (state as any).openUserSettings as (() => void) | undefined,
    auth: (state as any).auth as StoreState['auth'],
    sessionPlanningProjections: state.sessionPlanningProjections,
  }), shallow) as StoreState
  const ownerUser = (auth?.user || null) as Record<string, unknown> | null
  const ownerProfileName = readAuthUserString(ownerUser, 'full_name') || readAuthUserString(ownerUser, 'username') || t('chatMini.aiControlSheet.owner.fallbackName')
  const ownerProfileImageUrl = toRenderableProfileImageUrl(readAuthUserString(ownerUser, 'profile_image_url')) || null
  const isScopedRuntime = Boolean(
    embedded &&
    typeof scopedInstanceId === 'string' &&
    scopedInstanceId.trim().length > 0
  )
  const [scopedAI, setScopedAI] = useState<AIInstance | null>(initialAI || null)

  // 뷰 모드: 'chat' | 'sessions' | 'menu'
  const [viewMode, setViewMode] = useState<ViewMode>('chat')
  const [mobileWorkspaceSurface, setMobileWorkspaceSurface] = useState<'chat' | 'viewport'>('chat')
  const [goalLifecycleNotice, setGoalLifecycleNotice] = useState<GoalLifecycleNotice | null>(null)
  const [goalLifecycleOverride, setGoalLifecycleOverride] = useState<GoalLifecycleProjectionOverride | null>(null)
  const [showQuickSettings, setShowQuickSettings] = useState(false)
  const [governanceModalOpen, setGovernanceModalOpen] = useState(false)
  const [sessionBrowseOpen, setSessionBrowseOpen] = useState(false)
  const handleCloseGovernanceModal = useCallback(() => setGovernanceModalOpen(false), [])
  const handleOpenSessionBrowse = useCallback(() => setSessionBrowseOpen(true), [])
  const handleCloseSessionBrowse = useCallback(() => setSessionBrowseOpen(false), [])
  const [showPalettePicker, setShowPalettePicker] = useState(false)
  const [conversationHubScope, setConversationHubScope] = useState<ConversationHubScope>('all')
  const sessionsScrollContainerRef = useRef<HTMLDivElement | null>(null)
  const menuScrollContainerRef = useRef<HTMLDivElement | null>(null)
  const triggersScrollContainerRef = useRef<HTMLDivElement | null>(null)
  const viewScrollMemoryRef = useRef<Record<ViewMode, number>>({ chat: 0, sessions: 0, menu: 0, triggers: 0 })
  const nextChatViewScrollModeRef = useRef<'restore' | 'bottom'>('restore')
  const lastObservedChatSurfaceIdentityRef = useRef<string | null>(null)

  // 크기 프리셋 상태
  const [sizeIndex, setSizeIndex] = useState(1) // Standard가 기본
  const currentSize = SIZE_PRESETS[sizeIndex]
  const activeTheme = theme === 'light' ? 'light' : 'dark'
  const activeColorStyle = colorStyleSlots[activeTheme]
  const activePaletteOptions = useMemo(() => getColorStyleCatalogForTheme(activeTheme), [activeTheme])
  const mobileRuntimeOrigin = useMemo(() => resolveMobilePublicRuntimeOrigin(), [])
  const mobileReleaseLinks = useMemo(() => ({
    tailnetMini: buildKaitMiniCanonicalUrl(mobileRuntimeOrigin),
    latestApk: buildKaitMiniLatestApkUrl(mobileRuntimeOrigin),
    updatePage: buildKaitMiniUpdatePageUrl(mobileRuntimeOrigin),
  }), [mobileRuntimeOrigin])

  const nativeMiniBridgeAvailable = isMiniNativeActivityBridgeAvailable()
  const [nativeNotificationSettings, setNativeNotificationSettings] = useState<MiniNativeNotificationSettings | null>(null)
  const nativeNotificationToggleBusyRef = useRef(false)
  const nativeNotificationEnabled = nativeNotificationSettings?.enabled ?? false
  const nativeNotificationActive = nativeNotificationSettings?.active ?? false
  const nativeNotificationSystemBlocked = Boolean(
    nativeNotificationSettings?.enabled && !nativeNotificationSettings.active,
  )
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null)
  const [renamingSessionId, setRenamingSessionId] = useState<string | null>(null)

  // 드래그 상태 (브라우저 모드용)
  const [position, setPosition] = useState<Position>(initialPosition || { x: 0, y: 0 })
  const canOpenAIProfile = Boolean(
    mobileFullscreen
      ? (openMiniAIProfileSheet || openAIInstanceEditor)
      : openAIInstanceEditor
  )
  const openAIProfile = useCallback((aiInstanceId?: string | null) => {
    if (mobileFullscreen && openMiniAIProfileSheet) {
      openMiniAIProfileSheet(aiInstanceId)
      return
    }
    openAIInstanceEditor?.(aiInstanceId)
  }, [mobileFullscreen, openAIInstanceEditor, openMiniAIProfileSheet])

  const handleCreateAI = useCallback(() => {
    if (mobileFullscreen && openMiniAIProfileSheet) {
      openMiniAIProfileSheet(null)
      return
    }
    openAIInstanceEditor?.(null)
  }, [mobileFullscreen, openAIInstanceEditor, openMiniAIProfileSheet])
  const [isDragging, setIsDragging] = useState(false)
  const dragStartRef = useRef<DragStartRef>({ x: 0, y: 0, posX: 0, posY: 0 })

  const {
    input,
    setInput,
    messagesEndRef,
    scrollContainerRef,
    handleScroll,
    showScrollToLatest,
    handleScrollToLatest,
    handleOlderHistoryReveal,
    handleScrollSurfaceLayoutShift,
    sessions,
    loadingSessions,
    loadingMoreSessions,
    hasMoreSessions,
    attachments,
    setAttachments,
    snapshotComposerDraft,
    liveViewportAttachment,
    toggleLiveViewportAttachmentEnabled,
    activeSessionKey,
    chatMessages,
    chatLoading,
    canStop,
    effectiveStreamingPhase,
    tokenGrid,
    tokenSession,
    goalLifecycleOverride: goalLifecycleSyncOverride,
    currentAI,
    hitlRequest,
    hasPendingHitl,
    hitlResidue,
    hitlVisible,
    hitlSubmitting,
    openHitlPrompt,
    closeHitlPrompt,
    handleHitlDecision,
    handleSelectSession,
    loadMoreSessions,
    handleNewSession,
    handleDeleteSession,
    handleRenameSession,
    handleTogglePinSession,
    currentSession,
    handleSend,
    handleStop,
    handleDeleteMessage,
    isDeleteBlocked,
    deletingMessageIds,
    handleInlineHitlDecision,  // ✅ 인라인 HITL 결정
    voice,
  } = useChatCore({
    enableVoice: true,
    enableGraphSync: false,
    enableSidebarRefresh: false,
    enableSlashCommands: false,
    enableDebugMode: false,
    enableSessionSelector: true,
    scope: isScopedRuntime
      ? {
        id: scopedInstanceId as string,
        initialSessionId: scopedSessionId ?? null,
        initialSessionKey: scopedSessionKey || scopedSessionId || `canvas:${scopedInstanceId}`,
        currentAI: (scopedAI || initialAI || null) as unknown as { ai_instance_id: string; [key: string]: unknown } | null,
        onSessionIdChange: onScopedSessionIdChange,
      }
      : undefined,
  })
  const resultSessionId = currentSession?.session_id || scopedSessionId || null
  const [selectedFollowup, setSelectedFollowup] = useState<{ sessionId: string; result: NonNullable<ChatMessage['result']> } | null>(null)
  const activeFollowup = selectedFollowup?.sessionId === resultSessionId ? selectedFollowup?.result : undefined
  const selectFollowup = useCallback((result: NonNullable<ChatMessage['result']>) => {
    if (resultSessionId) setSelectedFollowup({ sessionId: resultSessionId, result })
  }, [resultSessionId])
  const sendWithFollowup = useCallback(async (text: string) => {
    if (!activeFollowup) return handleSend(text)
    setSelectedFollowup(null)
    await handleSend(`${text}\n\n[[kait-result:${activeFollowup.messageId}:${activeFollowup.descriptor.id}]]`)
  }, [activeFollowup, handleSend])
  const attachmentsRef = useRef<ChatAttachment[]>((attachments || []) as ChatAttachment[])
  attachmentsRef.current = (attachments || []) as ChatAttachment[]

  const handleGoalLifecycleAction = useCallback((intent: GoalLifecycleIntent) => {
    void runSessionGoalLifecycleMutation({
      sessionId: currentSession?.session_id || scopedSessionId || null,
      intent,
      setNotice: setGoalLifecycleNotice,
    }).then((response) => {
      const override = response ? buildGoalLifecycleProjectionOverride(response, intent) : null
      if (override) setGoalLifecycleOverride(override)
    })
  }, [currentSession?.session_id, scopedSessionId])

  useEffect(() => {
    setGoalLifecycleNotice(null)
    setGoalLifecycleOverride(null)
  }, [activeSessionKey, currentSession?.session_id, scopedSessionId])

  useEffect(() => {
    if (!shouldAutoDismissGoalLifecycleNotice(goalLifecycleNotice)) return
    const timer = window.setTimeout(() => setGoalLifecycleNotice(null), 3500)
    return () => window.clearTimeout(timer)
  }, [goalLifecycleNotice])

  // Mini Chat 독립 실행 - AI 인스턴스 로드
  useEffect(() => {
    const liveCurrentAI = useStore.getState().currentAI as AIInstance | null
    const liveCurrentAIId = typeof liveCurrentAI?.ai_instance_id === 'string'
      ? liveCurrentAI.ai_instance_id.trim()
      : ''

    if (aiInstances && aiInstances.length > 0) {
      if (isScopedRuntime) {
        setScopedAI((prev) => prev || initialAI || aiInstances[0])
      } else if (!liveCurrentAIId) {
        setCurrentAI(aiInstances[0])
      }
      return
    }

    const bootstrap = async () => {
      try {
        const data = await loadAIInstancesCached().catch(() => [])
        const list = (Array.isArray(data) ? data : []) as AIInstance[]
        setAiInstances(list)
        if (list.length > 0) {
          if (isScopedRuntime) {
            setScopedAI((prev) => prev || initialAI || list[0])
          } else {
            const restoredAI = useStore.getState().currentAI as AIInstance | null
            const restoredAIId = typeof restoredAI?.ai_instance_id === 'string'
              ? restoredAI.ai_instance_id.trim()
              : ''
            if (!restoredAIId) {
              setCurrentAI(list[0])
            }
          }
        }
      } catch {
        // ignore
      }
    }
    void bootstrap()
  }, [aiInstances, currentAI?.ai_instance_id, initialAI, isScopedRuntime, setAiInstances, setCurrentAI])

  useEffect(() => {
    if (!showQuickSettings) {
      setShowPalettePicker(false)
    }
  }, [showQuickSettings])

  useEffect(() => {
    if (!nativeMiniBridgeAvailable) return
    return subscribeMiniNativeNotificationSettings((settings) => {
      nativeNotificationToggleBusyRef.current = false
      setNativeNotificationSettings(settings)
    })
  }, [nativeMiniBridgeAvailable])

  useEffect(() => {
    if (!nativeMiniBridgeAvailable || !showQuickSettings) return
    requestMiniNativeNotificationSettings()
  }, [nativeMiniBridgeAvailable, showQuickSettings])

  const handleNativeNotificationToggle = useCallback(() => {
    if (!nativeMiniBridgeAvailable || nativeNotificationToggleBusyRef.current) return
    nativeNotificationToggleBusyRef.current = true
    const nextEnabled = !(nativeNotificationSettings?.enabled ?? false)
    if (!setMiniNativeNotificationsEnabled(nextEnabled)) {
      nativeNotificationToggleBusyRef.current = false
      return
    }
    window.setTimeout(() => {
      if (!nativeNotificationToggleBusyRef.current) return
      nativeNotificationToggleBusyRef.current = false
      requestMiniNativeNotificationSettings()
    }, 1_500)
  }, [nativeMiniBridgeAvailable, nativeNotificationSettings?.enabled])

  useEffect(() => {
    setShowPalettePicker(false)
  }, [activeTheme])

  // 초기 AI Settings (갤러리에서 전달받은 경우)
  useEffect(() => {
    if (!initialAI) return
    if (isScopedRuntime) {
      setScopedAI((prev) => (prev?.ai_instance_id === initialAI.ai_instance_id ? prev : initialAI))
      return
    }
    if (initialAI.ai_instance_id !== currentAI?.ai_instance_id) {
      setCurrentAI(initialAI)
    }
  }, [currentAI?.ai_instance_id, initialAI, isScopedRuntime, setCurrentAI])

  // 외부 Attachment 동기화 (갤러리 Select 이미지 등)
  // 갤러리 Select이 변경되면 Attachment을 교체 (실시간 동기화)
  useEffect(() => {
    if (externalAttachments !== undefined) {
      (setAttachments as (attachments: ChatAttachment[]) => void)(externalAttachments || [])
    }
  }, [externalAttachments, setAttachments])

  const inlineHitlDecisionRef = useRef(handleInlineHitlDecision)

  useEffect(() => {
    inlineHitlDecisionRef.current = handleInlineHitlDecision
  }, [handleInlineHitlDecision])

  const handleInlineHitlDecisionStable = useCallback((...args: Parameters<typeof handleInlineHitlDecision>) => {
    return inlineHitlDecisionRef.current?.(...args)
  }, [])

  useChatMiniMobileTextSelection({
    enabled: mobileFullscreen && viewMode === 'chat',
    scrollContainerRef,
  })

  const rememberCurrentViewScroll = useCallback(() => {
    const activeContainer =
      viewMode === 'chat'
        ? scrollContainerRef.current
        : viewMode === 'sessions'
          ? sessionsScrollContainerRef.current
          : viewMode === 'menu'
            ? menuScrollContainerRef.current
            : triggersScrollContainerRef.current
    if (!activeContainer) return
    viewScrollMemoryRef.current[viewMode] = activeContainer.scrollTop
  }, [scrollContainerRef, viewMode])

  const forceChatViewToLatest = useCallback(() => {
    const container = scrollContainerRef.current
    if (container) {
      const targetScrollTop = Math.max(0, container.scrollHeight - container.clientHeight)
      container.scrollTop = targetScrollTop
      viewScrollMemoryRef.current.chat = targetScrollTop
    }
    handleScrollToLatest()
  }, [handleScrollToLatest, scrollContainerRef])

  const switchViewMode = useCallback((
    nextMode: ViewMode,
    options?: { chatScrollMode?: 'restore' | 'bottom' }
  ) => {
    rememberCurrentViewScroll()
    if (nextMode === 'chat') {
      nextChatViewScrollModeRef.current = options?.chatScrollMode || 'restore'
    }
    setViewMode(nextMode)
  }, [rememberCurrentViewScroll])

  const handleOpenConversationList = useCallback(() => {
    setShowQuickSettings(false)
    switchViewMode('sessions')
  }, [switchViewMode])

  useEffect(() => {
    const handleMobilePublicBackRequest = (event: Event) => {
      let handled = false

      if (miniAIProfileSheetOpen) {
        closeMiniAIProfileSheet?.()
        handled = true
      } else if (sessionBrowseOpen) {
        setSessionBrowseOpen(false)
        handled = true
      } else if (governanceModalOpen) {
        setGovernanceModalOpen(false)
        handled = true
      } else if (showQuickSettings) {
        setShowQuickSettings(false)
        handled = true
      } else if (viewMode !== 'chat') {
        switchViewMode('chat')
        handled = true
      }

      if (handled) {
        event.preventDefault()
      }
    }

    window.addEventListener(MOBILE_PUBLIC_BACK_REQUEST_EVENT, handleMobilePublicBackRequest, true)
    return () => {
      window.removeEventListener(MOBILE_PUBLIC_BACK_REQUEST_EVENT, handleMobilePublicBackRequest, true)
    }
  }, [closeMiniAIProfileSheet, governanceModalOpen, miniAIProfileSheetOpen, sessionBrowseOpen, showQuickSettings, switchViewMode, viewMode])

  useLayoutEffect(() => {
    const targetContainer =
      viewMode === 'chat'
        ? scrollContainerRef.current
        : viewMode === 'sessions'
          ? sessionsScrollContainerRef.current
          : viewMode === 'menu'
            ? menuScrollContainerRef.current
            : triggersScrollContainerRef.current
    if (!targetContainer) return

    if (viewMode === 'chat' && nextChatViewScrollModeRef.current === 'bottom') {
      nextChatViewScrollModeRef.current = 'restore'
      forceChatViewToLatest()
      return
    }

    const restoreScrollTop = viewScrollMemoryRef.current[viewMode] || 0
    targetContainer.scrollTop = restoreScrollTop
  }, [forceChatViewToLatest, scrollContainerRef, viewMode])
  const { aiProfileImagesById, aiNamesById } = useAIIdentityMaps(aiInstances as AIInstance[])
  const sessionSubscriptionIndex = useSessionSubscriptionIndex()
  const chatSurfaceIdentity = currentSession?.session_id || scopedSessionId || scopedSessionKey || 'default'
  const openingSessionName = useMemo(() => {
    const name = typeof currentSession?.name === 'string' ? currentSession.name.trim() : ''
    if (name) return name
    const id = currentSession?.session_id || scopedSessionId || scopedSessionKey || ''
    return id && id !== 'default' ? `Session ${id.slice(0, 8)}` : null
  }, [currentSession?.name, currentSession?.session_id, scopedSessionId, scopedSessionKey])
  const selectedSessionSubscription = useMemo(
    () => resolveSessionSubscription(
      sessionSubscriptionIndex,
      currentSession?.session_id || scopedSessionId || null,
      activeSessionKey,
    ),
    [activeSessionKey, currentSession?.session_id, scopedSessionId, sessionSubscriptionIndex]
  )
  const activeRuntimeSubscription = useMemo(
    () => resolveSessionSubscription(
      sessionSubscriptionIndex,
      currentSession?.session_id || scopedSessionId || null,
      activeSessionKey,
    ),
    [activeSessionKey, currentSession?.session_id, scopedSessionId, sessionSubscriptionIndex]
  )
  const chatSessionOwner = useMemo(() => (
    resolveChatSessionOwnerIdentity({
      session: currentSession as Record<string, unknown> | null,
      subscription: selectedSessionSubscription,
      currentAI: currentAI as { ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null } | null,
      aiInstances: aiInstances as Array<{ ai_instance_id?: string | null; profile_image_url?: string | null; name?: string | null }>,
      messages: chatMessages as Array<{ role?: unknown; metadata?: unknown }>,
    })
  ), [aiInstances, chatMessages, currentAI, currentSession, selectedSessionSubscription])
  const chatSessionOwnerId = chatSessionOwner.aiInstanceId || (!chatSessionOwner.explicit ? (currentAI as { ai_instance_id?: string } | null)?.ai_instance_id : undefined)
  const chatSessionOwnerMeta = useMemo(() => (
    chatSessionOwnerId
      ? (aiInstances as AIInstance[]).find((item) => item.ai_instance_id === chatSessionOwnerId) || null
      : null
  ), [aiInstances, chatSessionOwnerId])
  const chatSessionOwnerName = chatSessionOwner.aiName || (!chatSessionOwner.explicit ? (currentAI as { name?: string } | null)?.name : null) || 'AI'
  const chatSessionOwnerProfileImageUrl = chatSessionOwner.profileImageUrl || (!chatSessionOwner.explicit ? toRenderableProfileImageUrl((currentAI as { profile_image_url?: string } | null)?.profile_image_url) : null)
  const chatSessionOwnerAI = useMemo<AIInstance | null>(() => {
    if (!chatSessionOwnerId && !chatSessionOwnerName) return null
    return {
      ...(chatSessionOwnerMeta || {}),
      ai_instance_id: chatSessionOwnerId,
      name: chatSessionOwnerName,
      profile_image_url: chatSessionOwnerProfileImageUrl || undefined,
    } as AIInstance
  }, [chatSessionOwnerId, chatSessionOwnerMeta, chatSessionOwnerName, chatSessionOwnerProfileImageUrl])
  const hasSessionOwnerMismatch = Boolean(
    chatSessionOwner.explicit &&
    chatSessionOwnerId &&
    (currentAI as { ai_instance_id?: string } | null)?.ai_instance_id &&
    chatSessionOwnerId !== (currentAI as { ai_instance_id?: string } | null)?.ai_instance_id
  )
  const chatSurfaceState = useStableChatSurfaceState<ChatMessage>({
    surfaceIdentity: chatSurfaceIdentity,
    messages: chatMessages as unknown as ChatMessage[],
    chatLoading,
    streamingPhase: effectiveStreamingPhase,
  })
  const sessionActivity = useSessionActivity({
    messages: chatSurfaceState.renderedMessages,
    sessionId: currentSession?.session_id || scopedSessionId || null,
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

  useEffect(() => {
    const previousIdentity = lastObservedChatSurfaceIdentityRef.current
    lastObservedChatSurfaceIdentityRef.current = chatSurfaceIdentity

    if (viewMode !== 'chat') return
    if (previousIdentity === chatSurfaceIdentity && previousIdentity !== null) return

    forceChatViewToLatest()
  }, [chatSurfaceIdentity, forceChatViewToLatest, viewMode])

  useLayoutEffect(() => {
    if (viewMode !== 'chat' || showScrollToLatest) return
    handleScrollSurfaceLayoutShift()
  }, [handleScrollSurfaceLayoutShift, showScrollToLatest, viewMode])

  // 크기 변경 (순환)
  const cycleSize = useCallback(() => {
    const nextIndex = (sizeIndex + 1) % SIZE_PRESETS.length
    const nextSize = SIZE_PRESETS[nextIndex]
    setSizeIndex(nextIndex)

    if (embedded && isElectron() && (window as { kaitDesktop?: { windowControls?: { resize?: (w: number, h: number) => void } } }).kaitDesktop?.windowControls?.resize) {
      (window as { kaitDesktop: { windowControls: { resize: (w: number, h: number) => void } } }).kaitDesktop.windowControls.resize(nextSize.width, nextSize.height)
    }
  }, [sizeIndex, embedded])

  // 드래그 핸들러 (브라우저 모드)
  const handleDragStart = useCallback((e: MouseEvent) => {
    if (embedded) return
    const target = e.target as HTMLElement
    if (target.closest('button') || target.closest('input') || target.closest('textarea')) return
    setIsDragging(true)
    dragStartRef.current = {
      x: e.clientX,
      y: e.clientY,
      posX: position.x,
      posY: position.y,
    }
  }, [position, embedded])

  const handleDragMove = useCallback((e: MouseEvent) => {
    if (!isDragging) return
    const dx = e.clientX - dragStartRef.current.x
    const dy = e.clientY - dragStartRef.current.y
    setPosition({
      x: dragStartRef.current.posX + dx,
      y: dragStartRef.current.posY + dy,
    })
  }, [isDragging])

  const handleDragEnd = useCallback(() => {
    setIsDragging(false)
  }, [])

  // AI Select
  const handleSelectAI = (ai: AIInstance) => {
    const nextAIId = typeof ai.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''
    const currentAIId = typeof currentAI?.ai_instance_id === 'string' ? currentAI.ai_instance_id.trim() : ''

    if (nextAIId && currentAIId && nextAIId === currentAIId) {
      switchViewMode('chat')
      return
    }

    if (isScopedRuntime) {
      setScopedAI(ai)
    } else {
      setCurrentAI(ai)
    }
    handleNewSession()
    switchViewMode('chat', { chatScrollMode: 'bottom' })
    // 외부로 AI 변경 알림 (갤러리 연동)
    onAIChange?.(ai)
  }

  // 세션 Select
  const handleSessionClick = (session: Session) => {
    if (editingSessionId === session.session_id) return

    const runtimeSessionKey = typeof (session as { __runtimeSessionKey?: unknown }).__runtimeSessionKey === 'string'
      ? ((session as { __runtimeSessionKey?: string }).__runtimeSessionKey || '').trim()
      : ''
    const runtimeSessionId = typeof (session as { __runtimeSessionId?: unknown }).__runtimeSessionId === 'string'
      ? ((session as { __runtimeSessionId?: string }).__runtimeSessionId || '').trim()
      : ''
    const runtimeOnly = Boolean((session as { __runtimeOnly?: unknown }).__runtimeOnly)

    switchViewMode('chat', { chatScrollMode: 'bottom' })

    if (runtimeSessionKey) {
      requestAnimationFrame(() => {
        requestChatSessionOpen({
          sessionKey: runtimeSessionKey,
          sessionId: runtimeSessionId || null,
          aiInstanceId: typeof currentAI?.ai_instance_id === 'string' ? currentAI.ai_instance_id : null,
          aiName: typeof currentAI?.name === 'string' ? currentAI.name : null,
          profileImageUrl: typeof currentAI?.profile_image_url === 'string' ? currentAI.profile_image_url : null,
        })
      })
      return
    }

    if (runtimeOnly) return

    requestAnimationFrame(() => {
      void handleSelectSession(session as any, { actionLabel: 'chat_mini_session_reopen' })
    })
  }

  const startSessionRename = (session: Session) => {
    setEditingSessionId(session.session_id)
  }

  const cancelSessionRename = () => {
    setEditingSessionId(null)
    setRenamingSessionId(null)
  }

  const submitSessionRename = async (sessionId: string, nextName: string) => {
    const trimmedName = typeof nextName === 'string' ? nextName.trim() : ''
    if (!trimmedName || renamingSessionId === sessionId) return

    setRenamingSessionId(sessionId)
    try {
      await handleRenameSession(sessionId, trimmedName)
      setEditingSessionId(null)
    } finally {
      setRenamingSessionId(null)
    }
  }

  const handleAttachFiles = useCallback(async (
    files: File[],
    awaitBackgroundPreparation = false,
  ) => {
    if (files.length === 0) return []

    return appendLocalAttachmentsFromFiles({
      files,
      materializeForTransport: true,
      awaitBackgroundPreparation,
      uploadToReference: (file) => apiClient.uploadConversationAttachment(file, {
        sessionId: currentSession?.session_id || scopedSessionId || null,
        temporary: true,
      }),
      appendAttachment: (attachment) => {
        setAttachments((prev: ChatAttachment[]) => {
          const next = [...(prev || []), attachment as ChatAttachment]
          attachmentsRef.current = next
          return next
        })
      },
      updateAttachment: (attachment) => {
        setAttachments((prev: ChatAttachment[]) => {
          const next = mergeAttachmentUpdate(
            prev || [],
            attachment as ChatAttachment,
          ) as ChatAttachment[]
          attachmentsRef.current = next
          return next
        })
      },
    })
  }, [currentSession?.session_id, scopedSessionId, setAttachments])

  const handlePasteFiles = useCallback(async (files: File[]): Promise<void> => {
    await handleAttachFiles(files)
  }, [handleAttachFiles])

  // Attach file
  const handleFileSelect = async (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])

    try {
      if (files.length === 0) return

      await handleAttachFiles(files, true)
      snapshotComposerDraft(undefined, attachmentsRef.current)
    } finally {
      clearTransientFilePickerIntent()
      e.target.value = ''
    }
  }

  // 첨부 제거
  const visibleComposerAttachments = useMemo(
    () => (attachments || []).filter((attachment) => !isViewportContextAttachment(attachment)),
    [attachments]
  )

  const handleRemoveComposerAttachment = useCallback((visibleIndex: number) => {
    if (!Number.isInteger(visibleIndex) || visibleIndex < 0) return
    let nextVisibleIndex = 0
    setAttachments((prev: ChatAttachment[]) => {
      const next = (prev || []).filter((attachment) => {
        if (isViewportContextAttachment(attachment)) return true
        const keep = nextVisibleIndex !== visibleIndex
        nextVisibleIndex += 1
        return keep
      })
      attachmentsRef.current = next
      return next
    })
  }, [setAttachments])

  const isElectronEmbedded = embedded && isElectron()
  const activeAIEditorTargetId = chatSessionOwnerId || (currentAI as { ai_instance_id?: string } | null)?.ai_instance_id || null
  const showWindowChrome = !mobileFullscreen
  const showMiniHeader = viewMode === 'chat' || viewMode === 'menu'

  const showSizeCycle = !mobileFullscreen
  const lastMiniBottomOverlayInsetRef = useRef<number | null>(null)
  const applyMiniBottomOverlayInset = useCallback((height: number): void => {
    const scrollNode = scrollContainerRef.current
    if (!scrollNode) return

    const previousBottomDistance = Math.max(
      0,
      scrollNode.scrollHeight - scrollNode.clientHeight - scrollNode.scrollTop,
    )
    const wasPinnedToBottom = previousBottomDistance <= MINI_BOTTOM_CHROME_REFLOW_PIN_THRESHOLD_PX
    const nextInset = resolveBottomOverlayScrollInset(height, scrollNode, {
      // ChatMini's bottom chrome can exceed the generic 192px reserve when the
      // session/plan strip and composer are visible together. Reserve the real
      // measured height so the final conversation bubble clears the overlay.
      maxInset: null,
      minViewportRemainder: mobileFullscreen ? 0 : undefined,
    })
    const nextInsetValue = `${nextInset}px`
    if (
      lastMiniBottomOverlayInsetRef.current === nextInset &&
      scrollNode.style.getPropertyValue('--chat-mini-bottom-overlay-inset') === nextInsetValue
    ) {
      return
    }

    lastMiniBottomOverlayInsetRef.current = nextInset
    scrollNode.style.setProperty('--chat-mini-bottom-overlay-inset', nextInsetValue)

    if (wasPinnedToBottom) {
      // ResizeObserver reports after the absolute bottom chrome has changed, but
      // the scroll surface is still parked at the previous maximum. Samsung
      // Chromium can then paint the final bubble beneath the composer even though
      // the terminal spacer has grown. Re-pin against the new scrollHeight.
      scrollNode.scrollTop = Math.max(0, scrollNode.scrollHeight - scrollNode.clientHeight)
      requestAnimationFrame(() => {
        const currentScrollNode = scrollContainerRef.current
        if (!currentScrollNode) return
        currentScrollNode.scrollTop = Math.max(
          0,
          currentScrollNode.scrollHeight - currentScrollNode.clientHeight,
        )
      })
      return
    }

    handleScrollSurfaceLayoutShift()
  }, [handleScrollSurfaceLayoutShift, mobileFullscreen, scrollContainerRef])
  const { overlayRef: bottomChromeRef } = useBottomOverlayInset({
    enabled: viewMode === 'chat',
    stateful: false,
    onHeightChange: applyMiniBottomOverlayInset,
  })
  const hasSubscriptionStreamingSignal = Boolean(
    activeRuntimeSubscription && (
      activeRuntimeSubscription.status === 'streaming' ||
      activeRuntimeSubscription.status === 'pending' ||
      activeRuntimeSubscription.status === 'hitl'
    )
  )
  // 보류 중인 결정은 구독 신호와 무관하게 레일을 띄워야 한다. 스트리밍
  // 신호만으로 게이트를 걸면, 새로 연 세션에서 답할 질문이 있는데도
  // 진입점이 아예 그려지지 않는다.
  const shouldShowMiniStreamingRail =
    hasPendingHitl ||
    (chatLoading && effectiveStreamingPhase.phase !== 'idle') ||
    chatSurfaceState.isStreamingRecovery ||
    hasSubscriptionStreamingSignal
  const miniScenePhase = resolveChatScenePhase({
    requiresAttention: hasPendingHitl || hitlVisible,
    isWriting: effectiveStreamingPhase.phase === 'writing',
    isRuntimeBusy: shouldShowMiniStreamingRail,
  })

  const miniScenePolicy = resolveChatScenePolicy('mini')
  const chatBottomScrollPadding = `calc(var(--chat-mini-bottom-overlay-inset, 0px) + ${mobileFullscreen ? 'env(safe-area-inset-bottom)' : '0px'} + ${MINI_BOTTOM_CHROME_SCROLL_CLEARANCE_PX}px)`
  const chatScrollSurfaceStyle = useMemo<CSSProperties>(() => ({
    // Reserve the absolute bottom chrome with a real terminal flow spacer below.
    // Chromium can report the scroll surface at its maximum while painting the
    // final message inside padding and underneath the composer/plan overlay.
    scrollPaddingBottom: chatBottomScrollPadding,
  }), [chatBottomScrollPadding])
  const bottomScrollSpacerStyle = useMemo<CSSProperties>(() => ({
    height: chatBottomScrollPadding,
    minHeight: chatBottomScrollPadding,
    flexShrink: 0,
  }), [chatBottomScrollPadding])

  const planningProjectionKey = resolveSessionPlanningProjectionKey({
    projections: sessionPlanningProjections,
    sessionId: currentSession?.session_id || null,
    currentSessionId: currentSession?.session_id || null,
    scopedSessionId,
    activeSessionKey,
  })
  const livePlanningProjection = planningProjectionKey
    ? sessionPlanningProjections?.[planningProjectionKey] ?? null
    : null
  const resolvedGoalLifecycleOverride = useMemo(() => resolveGoalLifecycleProjectionOverride({
    syncOverride: goalLifecycleSyncOverride,
    localOverride: goalLifecycleOverride,
  }), [goalLifecycleOverride, goalLifecycleSyncOverride])

  const chatConversationContent = (
    <div className="chat-mini-narrative-stage absolute inset-0 flex flex-col">
      {!mobileFullscreen ? (
        <Suspense fallback={null}>
          <LazyMiniViewportCompanion />
        </Suspense>
      ) : null}
      <SessionActivityPinLayer
        variant="mini"
        sessionId={currentSession?.session_id || scopedSessionId || null}
        sessionKey={activeSessionKey}
        sessionName={currentSession?.name || openingSessionName || null}
        currentAIId={chatSessionOwnerId || null}
        currentAIName={chatSessionOwnerName}
        activity={sessionActivity}
        detailsController={sessionActivityDetailsController}
        hasTurnAdjacentCoordination={hasTurnAdjacentCoordination}
      />
      <QueueWorkbenchPinLayer
        variant="mini"
        sessionId={currentSession?.session_id || scopedSessionId || null}
        sessionKey={activeSessionKey}
        sessionName={currentSession?.name || openingSessionName || null}
        currentAIId={chatSessionOwnerId || null}
        currentAIName={chatSessionOwnerName}
        activity={sessionActivity}
      />
      <div
        ref={scrollContainerRef}
        onScroll={handleScroll}
        className={clsx(
          'flex-1 min-h-0 overflow-y-auto chat-message-list',
          mobileFullscreen ? 'chat-mini-mobile-scroll-surface px-1 py-1.5' : 'px-3 py-2'
        )}
        style={chatScrollSurfaceStyle}
      >
        <div className="chat-mini-scroll-content-root flex min-h-full flex-col space-y-2">
          {chatSurfaceState.showOpeningState ? (
            <ChatSessionOpeningState sessionName={openingSessionName} compact />
          ) : chatSurfaceState.showEmptyState ? (
            !mobileFullscreen && <ChatMiniEmptyState
              currentAI={chatSessionOwnerAI || ((currentAI as AIInstance | null) || null)}
              onOpenAIControls={() => switchViewMode('menu')}
              onOpenConversationList={handleOpenConversationList}
            />
          ) : (
            <ConversationResultFollowupContext.Provider value={resultSessionId ? selectFollowup : null}>
            <ResponseChoiceSubmitContext.Provider value={sendWithFollowup}>
            <ChatMessageList
              messages={chatSurfaceState.renderedMessages as any}
              surfaceIdentity={chatSurfaceIdentity}
              sessionId={currentSession?.session_id || scopedSessionId || null}
              compact
              aiProfileImage={chatSessionOwnerProfileImageUrl || undefined}
              currentAIId={chatSessionOwnerId || undefined}
              userProfileImage={ownerProfileImageUrl || undefined}
              aiProfileImagesById={aiProfileImagesById}
              aiNamesById={aiNamesById}
              onOpenAIProfile={canOpenAIProfile ? openAIProfile : undefined}
              onInlineHitlDecision={handleInlineHitlDecisionStable as unknown as (decision: string, data?: Record<string, unknown>) => void}
              onDeleteMessage={handleDeleteMessage}
              deleteBlocked={isDeleteBlocked}
              deletingMessageIds={deletingMessageIds}
              onRevealOlderMessages={handleOlderHistoryReveal}
              debugMode={false}
              sessionActivity={sessionActivity}
              currentAIName={chatSessionOwnerName}
              onOpenSessionActivity={openSessionActivityDetails}
            />
            </ResponseChoiceSubmitContext.Provider>
            </ConversationResultFollowupContext.Provider>
          )}
          <div
            className="chat-mini-bottom-scroll-spacer"
            style={bottomScrollSpacerStyle}
            aria-hidden="true"
          />
          <div ref={messagesEndRef} className="chat-scroll-anchor" aria-hidden="true" />
        </div>
      </div>

      <div className={'chat-bottom-overlay-shell pointer-events-none absolute inset-x-0 bottom-0 z-[2]'}>
        <div ref={bottomChromeRef} className="chat-bottom-overlay-stack relative pointer-events-none">
          <div className="chat-bottom-overlay-support chat-bottom-overlay-support--mini" aria-hidden="true" />
          <div className="chat-mini-command-deck chat-bottom-overlay-content chat-bottom-overlay-content--mini relative z-[1] pointer-events-auto">
        {shouldShowMiniStreamingRail ? (
          <RuntimeStatusRail
            variant="panel"
            activeSessionKey={activeSessionKey}
            sessionId={currentSession?.session_id || scopedSessionId || null}
            currentAIId={chatSessionOwnerId || null}
            effectiveStreamingPhase={effectiveStreamingPhase}
            streamingActive={chatLoading || canStop || chatSurfaceState.isStreamingRecovery || hasSubscriptionStreamingSignal}
            hitlRequest={hitlRequest}
            hasPendingHitl={hasPendingHitl}
            hitlVisible={hitlVisible}
            hitlResidue={hitlResidue}
            onReviewHitl={openHitlPrompt}
          />
        ) : null}

        {!mobileFullscreen && (tokenGrid || tokenSession) && (
          <div className="px-3 pb-1 shrink-0">
            <TokenGridIndicator tokenGrid={tokenGrid} tokenSession={tokenSession} compact />
          </div>
        )}

        {goalLifecycleNotice ? (
          <div className={`mx-2 mb-1 rounded-lg border px-2 py-1 text-[10.5px] ${goalLifecycleNotice.type === 'error' ? 'border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] text-[color:var(--status-danger-text)]' : 'border-ide-border chat-plan-subsurface text-ide-muted'}`}>
            {goalLifecycleNotice.message}
          </div>
        ) : null}
        <ChatPlanStatusStrip
          key={`mini:${planningProjectionKey || 'no-session'}`}
          surfaceMode="mini"
          messages={chatSurfaceState.renderedMessages as any}
          livePlanningProjection={livePlanningProjection}
          projectionKey={planningProjectionKey}
          className={mobileFullscreen ? 'px-1 pb-1' : 'px-2 pb-1'}
          goalLifecycleOverride={resolvedGoalLifecycleOverride}
          onGoalLifecycleAction={handleGoalLifecycleAction}
        />

        <div className={clsx('relative shrink-0', mobileFullscreen ? 'chat-mini-mobile-composer-rail px-0 py-0.5' : 'px-2 py-1.5')}>
          <div
            className={clsx(
              'pointer-events-none absolute inset-x-0 z-10 flex justify-center',
              mobileFullscreen ? '-top-[46px]' : '-top-10'
            )}
          >
            <ScrollToLatestButton
              visible={showScrollToLatest}
              onClick={handleScrollToLatest}
              size="compact"
            />
          </div>

          {activeFollowup && (
            <div className="flex min-w-0 items-center gap-2 px-3 text-sm text-ide-muted">
              <span className="min-w-0 truncate" role="status">{t('chat.conversationResult.selected', { filename: activeFollowup.descriptor.filename })}</span>
              <button className="ml-auto shrink-0 px-2 text-ide-accent" style={{ minHeight: 44 }} type="button"
                onClick={() => setSelectedFollowup(null)}>{t('chat.conversationResult.clearSelection')}</button>
            </div>
          )}
          <ChatMiniComposer
            input={input}
            setInput={setInput}
            inputScopeKey={activeSessionKey}
            attachments={visibleComposerAttachments}
            onBeforeOpenAttachmentPicker={snapshotComposerDraft}
            liveViewportAttachment={liveViewportAttachment}
            onToggleLiveViewportAttachment={toggleLiveViewportAttachmentEnabled}
            onRemoveAttachment={handleRemoveComposerAttachment}
            canStop={canStop}
            embedded={embedded}
            mobileFullscreen={mobileFullscreen}
            voice={voice}
            onSendText={sendWithFollowup}
            onStop={handleStop}
            onFileSelect={handleFileSelect}
            onPasteFiles={handlePasteFiles}
          />

          {(voice?.isVoiceMode || voice?.isListening || voice?.isSpeaking) && (
            <div className={clsx(
              'chat-mini-voice-status-rail flex items-center justify-center gap-2 mt-1 text-xs',
              mobileFullscreen && 'chat-mini-voice-status-rail--mobile'
            )}>
              <div className="chat-mini-voice-status-copy flex min-w-0 items-center justify-center" aria-live="polite">
                {voice.isListening ? (
                  <span className="flex items-center gap-1 text-ide-error">
                    <span className="w-1.5 h-1.5 rounded-full bg-ide-error animate-pulse" />
                    Listening...
                  </span>
                ) : voice.isSpeaking ? (
                  <button
                    type="button"
                    onClick={voice.stopAudioPlayback}
                    className="flex items-center gap-1 text-ide-accent hover:opacity-80"
                    aria-label={t('chatInput.stopVoicePlayback')}
                    title={t('chatInput.stopVoicePlayback')}
                  >
                    <VolumeX size={12} />
                    Speaking...
                  </button>
                ) : (
                  <span className="flex items-center gap-1 text-ide-accent">
                    <span className="w-1.5 h-1.5 rounded-full bg-ide-accent" />
                    Voice mode
                  </span>
                )}
              </div>
              {mobileFullscreen && voice.isVoiceMode ? (
                <button
                  type="button"
                  onClick={voice.exitVoiceMode}
                  className="chat-mini-voice-exit-button inline-flex shrink-0 items-center justify-center gap-1.5"
                  aria-label={t('chatInput.turnOffVoiceMode')}
                  title={t('chatInput.turnOffVoiceMode')}
                >
                  <X size={13} aria-hidden="true" />
                  <span>{t('chatInput.turnOffVoiceMode')}</span>
                </button>
              ) : null}
            </div>
          )}
        </div>
          </div>
        </div>
      </div>
    </div>
  )

  return (
    <div
      className={clsx(
        'chat-mini chat-mini-surface-system chat-material-surface chat-material-surface--mini relative isolate flex flex-col overflow-hidden bg-ide-bg',
        embedded ? 'chat-mini-embedded' : 'chat-mini-floating',
        mobileFullscreen && 'chat-mini-mobile-fullscreen',
        isDragging && 'cursor-grabbing select-none',
        className
      )}
      style={{
        width: embedded ? '100%' : currentSize.width,
        height: embedded ? '100%' : currentSize.height,
        transform: embedded ? undefined : `translate(${position.x}px, ${position.y}px)`,
        transition: isDragging ? 'none' : 'width 0.2s ease, height 0.2s ease',
      }}
      data-chat-immersive="true"
      data-chat-scene-phase={miniScenePhase}
      onMouseMove={embedded ? undefined : handleDragMove}
      onMouseUp={embedded ? undefined : handleDragEnd}
      onMouseLeave={embedded ? undefined : handleDragEnd}
    >
      <div className="chat-mini__canvas-tone pointer-events-none absolute inset-0 z-0" />
      <div className="chat-mini__chrome-tone pointer-events-none absolute inset-x-0 top-0 z-0" />
      {viewMode === 'chat' && miniScenePolicy.eligible ? (
        <WorldlineHorizon density={miniScenePolicy.density} />
      ) : null}

      {/* ===== 드래그 핸들 (노치) ===== */}
      {showWindowChrome && (
        <div
          className={clsx(
            'relative z-[1] flex items-center justify-center py-2 shrink-0',
            !embedded && 'cursor-grab'
          )}
          style={isElectronEmbedded ? { WebkitAppRegion: 'drag' } as React.CSSProperties : undefined}
          onMouseDown={handleDragStart}
        >
          <div className="w-12 h-1 rounded-full" />
        </div>
      )}

      {/* ===== 헤더 ===== */}
      {showMiniHeader && (
        <div
          className={clsx(
            'chat-mini-header chat-mini-title-card chat-mini-topbar chat-mini-tone-header relative z-[1] flex items-center gap-2 shrink-0',
            mobileFullscreen
              ? 'mx-1.5 mb-0.5 rounded-[20px] px-2.5 py-1.5'
              : 'mx-2 mb-1 rounded-2xl px-3 py-2'
          )}
          style={isElectronEmbedded ? { WebkitAppRegion: 'drag' } as React.CSSProperties : undefined}
          onMouseDown={handleDragStart}
        >
          {mobileFullscreen && viewMode === 'chat' ? (
            <>
              <button
                type="button"
                onClick={handleOpenConversationList}
                className="chat-mini-mobile-header-button"
                title={t('header.conversations')}
                aria-label={t('header.conversations')}
              >
                <Menu size={22} aria-hidden="true" />
              </button>

              <div className="chat-mini-mobile-surface-switch" role="group" aria-label={t('chatMini.viewport.navigationLabel')}>
                <button
                  type="button"
                  onClick={() => setMobileWorkspaceSurface('chat')}
                  className={clsx('chat-mini-mobile-surface-switch__option', mobileWorkspaceSurface === 'chat' && 'is-active')}
                  aria-pressed={mobileWorkspaceSurface === 'chat'}
                >
                  {t('chatMini.viewport.chatSurface')}
                </button>
                <button
                  type="button"
                  onClick={() => setMobileWorkspaceSurface('viewport')}
                  className={clsx('chat-mini-mobile-surface-switch__option', mobileWorkspaceSurface === 'viewport' && 'is-active')}
                  aria-pressed={mobileWorkspaceSurface === 'viewport'}
                >
                  {t('chatMini.viewport.workSurface')}
                </button>
              </div>

              <button
                type="button"
                onClick={() => switchViewMode('menu')}
                className="chat-mini-mobile-header-button chat-mini-mobile-header-button--identity"
                title={chatSessionOwnerName}
                aria-label={t('chatMini.aiControlSheet.title')}
              >
                <AIIdentityAvatar
                  ai={chatSessionOwnerAI}
                  aiInstanceId={chatSessionOwnerId}
                  profileImageUrl={chatSessionOwnerProfileImageUrl}
                  alt={chatSessionOwnerName}
                  size={32}
                />
              </button>

              <PromptPinsTrigger sessionId={currentSession?.session_id || scopedSessionId || null} busy={shouldShowMiniStreamingRail || canStop} variant="panel" />
            </>
          ) : (
            <>
              {viewMode !== 'chat' ? (
                <button
                  onClick={() => switchViewMode('chat')}
                  className="btn-icon"
                  style={isElectronEmbedded ? { WebkitAppRegion: 'no-drag' } as React.CSSProperties : undefined}
                >
                  <ChevronLeft size={18} className="text-ide-muted" />
                </button>
              ) : (
                <button
                  onClick={() => switchViewMode('menu')}
                  className="chat-mini-identity-trigger flex min-w-0 items-center gap-2"
                  style={isElectronEmbedded ? { WebkitAppRegion: 'no-drag' } as React.CSSProperties : undefined}
                >
                  <AIIdentityAvatar
                    ai={chatSessionOwnerAI}
                    aiInstanceId={chatSessionOwnerId}
                    profileImageUrl={chatSessionOwnerProfileImageUrl}
                    alt={chatSessionOwnerName}
                    size={32}
                  />
                </button>
              )}

              <div className="flex-1 min-w-0">
                <h3 className="text-sm font-medium text-ide-text truncate">
                  {viewMode === 'menu' ? t('chatMini.aiControlSheet.title') : chatSessionOwnerName}
                </h3>
                {viewMode === 'chat' && hasSessionOwnerMismatch ? (
                  <p className="truncate text-[10px] leading-3 text-ide-muted">
                    Current context: {(currentAI as { name?: string } | null)?.name || 'AI'}
                  </p>
                ) : null}
              </div>

              <div
                className="chat-mini-header-actions flex items-center gap-1.5"
                style={isElectronEmbedded ? { WebkitAppRegion: 'no-drag' } as React.CSSProperties : undefined}
              >
                {viewMode === 'menu' ? (
                  <>
                    <button
                      type="button"
                      onClick={openUserSettings}
                      disabled={!openUserSettings}
                      className={clsx(
                        'chat-mini-owner-chip inline-flex max-w-[132px] items-center gap-2 rounded-full px-2 py-1.5 text-left transition-colors',
                        openUserSettings
                          ? ''
                          : 'cursor-default opacity-75'
                      )}
                      title={ownerProfileName}
                      aria-label={t('chatMini.aiControlSheet.utilities.owner.label')}
                    >
                      {ownerProfileImageUrl ? (
                        <img
                          src={ownerProfileImageUrl}
                          alt=""
                          className="h-7 w-7 rounded-full object-cover border border-ide-border/70"
                          decoding="async"
                        />
                      ) : (
                        <div className="flex h-7 w-7 items-center justify-center rounded-full border border-ide-border/70 text-ide-text">
                          <Sparkles size={12} />
                        </div>
                      )}
                      <span className="truncate text-[12px] font-medium text-ide-text">{ownerProfileName}</span>
                    </button>

                    {onClose && (
                      <button
                        onClick={onClose}
                        className="btn-icon-sm"
                        title={t('common.close')}
                        aria-label={t('common.close')}
                      >
                        <X size={16} className="text-ide-muted" />
                      </button>
                    )}
                  </>
                ) : (
                  <>
                    {showSizeCycle && (
                      <button
                        onClick={(e: MouseEvent<HTMLButtonElement>) => { e.stopPropagation(); cycleSize(); }}
                        className="btn-icon-sm"
                        title={t('chatMini.conversationHub.actions.cycleSize', { size: currentSize.name })}
                        aria-label={t('chatMini.conversationHub.actions.cycleSize', { size: currentSize.name })}
                      >
                        <span className="text-xs font-bold text-ide-muted">{currentSize.icon}</span>
                      </button>
                    )}

                    {viewMode === 'chat' && mobileFullscreen && activeAIEditorTargetId && canOpenAIProfile && (
                      <button
                        onClick={() => openAIProfile(activeAIEditorTargetId)}
                        className="btn-icon"
                        title={t('chatMini.conversationHub.actions.openAiProfile')}
                        aria-label={t('chatMini.conversationHub.actions.openAiProfile')}
                      >
                        <Bot size={16} className="text-ide-muted" />
                      </button>
                    )}

                    {viewMode === 'chat' && (
                      <PromptPinsTrigger sessionId={currentSession?.session_id || scopedSessionId || null} busy={shouldShowMiniStreamingRail || canStop} variant="panel" />
                    )}

                    {viewMode === 'chat' && (
                      <button
                        onClick={() => setShowQuickSettings(true)}
                        className="btn-icon"
                        title={t('chatMini.quickSettings.open')}
                        aria-label={t('chatMini.quickSettings.open')}
                      >
                        <Settings2 size={16} className="text-ide-muted" />
                      </button>
                    )}

                    {viewMode === 'chat' && (
                      <button
                        onClick={() => switchViewMode('sessions')}
                        className="btn-icon-sm"
                        title={t('header.conversations')}
                        aria-label={t('header.conversations')}
                      >
                        <MoreVertical size={16} className="text-ide-muted" />
                      </button>
                    )}

                    {onClose && (
                      <button
                        onClick={onClose}
                        className="btn-icon-sm"
                        title={t('common.close')}
                        aria-label={t('common.close')}
                      >
                        <X size={16} className="text-ide-muted" />
                      </button>
                    )}
                  </>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {showMiniHeader && viewMode === 'chat' ? (
        <ChatMiniRuntimeActivityStrip
          currentAIId={chatSessionOwnerId || null}
          onOpenConversationList={handleOpenConversationList}
          className={clsx('relative z-[1]', mobileFullscreen ? 'mx-1.5 mb-0.5' : 'mx-2 mb-1')}
        />
      ) : null}

      {/* ===== 콘텐츠 영역 ===== */}
      <div className="relative z-[1] flex-1 min-h-0 overflow-hidden">
        {/* 채팅 뷰 */}
        {viewMode === 'chat' && (
          mobileFullscreen && enableMobileViewportWorkspace ? (
            <Suspense fallback={chatConversationContent}>
              <LazyMiniViewportMobileWorkspace
                chatContent={chatConversationContent}
                chatTitle={chatSessionOwnerName}
                chatSubtitle={currentSession?.name || null}
                activeSurface={mobileWorkspaceSurface}
                onActiveSurfaceChange={setMobileWorkspaceSurface}
                hideSurfaceEdgeControls
                onOwnerDone={() => { void handleSend(t('chatMini.viewport.liveDone')) }}
              />
            </Suspense>
          ) : (
            chatConversationContent
          )
        )}

        {/* 세션 목록 뷰 */}
        {viewMode === 'sessions' && (
          <Suspense fallback={(
            <div className="flex h-full items-center justify-center gap-2 text-sm text-ide-muted">
              <Loader2 size={16} className="animate-spin" />
              {t('common.loading')}
            </div>
          )}>
            <LazyChatMiniConversationHub
              currentAI={(currentAI as AIInstance | null) || null}
              currentSession={currentSession}
              sessions={sessions}
              loading={loadingSessions}
              loadingMore={loadingMoreSessions}
              hasMore={hasMoreSessions}
              onLoadMore={loadMoreSessions}
              scrollContainerRef={sessionsScrollContainerRef}
              activeScope={conversationHubScope}
              onScopeChange={setConversationHubScope}
              onBack={() => switchViewMode('chat')}
              onNewConversation={() => {
                handleNewSession()
                switchViewMode('chat', { chatScrollMode: 'bottom' })
              }}
              onSelectSession={handleSessionClick}
              onStartSessionRename={startSessionRename}
              onCancelSessionRename={cancelSessionRename}
              onSubmitSessionRename={submitSessionRename}
              onDeleteSession={handleDeleteSession}
              onTogglePinSession={handleTogglePinSession}
              editingSessionId={editingSessionId}
              renamingSessionId={renamingSessionId}
              onOpenTriggers={() => switchViewMode('triggers')}
              onOpenSessionBrowse={handleOpenSessionBrowse}
              onOpenAIProfile={activeAIEditorTargetId && canOpenAIProfile
                ? () => openAIProfile(activeAIEditorTargetId)
                : undefined}
              onClose={onClose}
              showSizeCycle={showSizeCycle}
              sizeCycleIcon={currentSize.icon}
              sizeCycleLabel={t('chatMini.conversationHub.actions.cycleSize', { size: currentSize.name })}
              onCycleSize={cycleSize}
              mobileFullscreen={mobileFullscreen}
            />
          </Suspense>
        )}

        {/* 트리거 뷰 */}
        {viewMode === 'triggers' && (
          <div ref={triggersScrollContainerRef} className="absolute inset-0 min-h-0 overflow-hidden bg-ide-bg">
            <Suspense fallback={(
              <div className="flex h-full items-center justify-center gap-2 text-sm text-ide-muted">
                <Loader2 size={16} className="animate-spin" />
                {t('common.loading')}
              </div>
            )}>
              <LazyTriggerPanel
                onClose={() => switchViewMode('sessions')}
                canvasNodeId={isScopedRuntime ? (scopedInstanceId || 'mini-trigger-panel') : undefined}
                canvasBindMode={isScopedRuntime ? 'pinned' : undefined}
                canvasTargetAiId={isScopedRuntime ? ((currentAI as { ai_instance_id?: string } | null)?.ai_instance_id || undefined) : undefined}
                canvasTargetAiName={isScopedRuntime ? ((currentAI as { name?: string } | null)?.name || undefined) : undefined}
              />
            </Suspense>
          </div>
        )}

        {/* AI Select 뷰 */}
        {viewMode === 'menu' && (
          <div className="absolute inset-0 flex flex-col bg-ide-bg">
            <Suspense fallback={(
              <div className="flex h-full items-center justify-center gap-2 text-sm text-ide-muted">
                <Loader2 size={16} className="animate-spin" />
                {t('common.loading')}
              </div>
            )}>
              <LazyChatMiniAIControlSheet
                currentAI={(currentAI as AIInstance | null) || null}
                aiInstances={aiInstances}
                scrollContainerRef={menuScrollContainerRef}
                onSelectAI={handleSelectAI}
                onOpenTriggers={() => switchViewMode('triggers')}
                onOpenAIProfile={canOpenAIProfile ? (aiInstanceId) => openAIProfile(aiInstanceId) : undefined}
                onOpenAIChat={() => switchViewMode('chat')}
                onOpenConversationList={handleOpenConversationList}
                onCreateAI={handleCreateAI}
                currentSession={currentSession || null}
                onOpenGovernance={() => setGovernanceModalOpen(true)}
              />
            </Suspense>
          </div>
        )}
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
        onSelectSession={handleSessionClick}
        onNewSession={() => {
          handleNewSession()
          switchViewMode('chat', { chatScrollMode: 'bottom' })
        }}
        onDeleteSession={handleDeleteSession}
        onRenameSession={handleRenameSession}
        onTogglePinSession={handleTogglePinSession}
        onOpenRuntimeSession={requestChatSessionOpen}
      />

      {governanceModalOpen ? (
        <SessionGovernanceModal
          open={governanceModalOpen}
          onClose={handleCloseGovernanceModal}
          session={currentSession || null}
          aiInstances={aiInstances}
        />
      ) : null}

      {/* 모바일도 리뷰 표면을 가져야 한다. 이게 없으면 상태 레일의 검토 버튼이
          hitlVisible만 뒤집고 아무 것도 열지 않는다 — 질문에 답할 길이 없었다. */}
      <HITLPromptModal
        open={Boolean(hitlRequest) && hitlVisible}
        request={hitlRequest as HITLModalRequest | null}
        submitting={hitlSubmitting}
        onDecision={(decision: HITLDecision) => {
          void handleHitlDecision({
            approved: decision.approved,
            userResponse: decision.userResponse?.modified_input,
            answer: decision.userResponse?.answer,
          })
        }}
        onClose={closeHitlPrompt}
      />

      {showQuickSettings && (
        <>
          <button
            type="button"
            className={clsx(
              'chat-mini-settings-scrim absolute inset-0 z-[79]',
              mobileFullscreen ? 'chat-mini-settings-scrim--mobile' : 'chat-mini-settings-scrim--floating'
            )}
            onClick={() => setShowQuickSettings(false)}
            aria-label={t('chatMini.quickSettings.close')}
          />

          <div
            className={clsx(
              'absolute z-[80]',
              mobileFullscreen
                ? 'inset-0 flex items-end justify-center'
                : 'right-3 top-[72px] w-[min(320px,calc(100%-1.5rem))]'
            )}
          >
            <div
              role="dialog"
              aria-modal="true"
              aria-labelledby="chat-mini-quick-settings-title"
              className={clsx(
                'modal-surface-solid chat-mini-tone-sheet chat-mini-settings-sheet relative z-[81] overflow-hidden overscroll-contain',
                mobileFullscreen
                  ? 'flex w-full min-h-[68svh] max-h-[86svh] flex-col rounded-t-[28px]'
                  : 'rounded-[24px] px-3.5 py-3.5'
              )}
            >
              <div className={clsx('relative z-[1]', mobileFullscreen && 'border-b border-ide-border/50 px-4 pb-4 pt-4')}>
                {mobileFullscreen ? (
                  <div className="mx-auto mb-4 h-1.5 w-12 rounded-full" />
                ) : null}

                <div className={clsx('flex items-center justify-between gap-3', mobileFullscreen ? '' : 'mb-4')}>
                  <div>
                    <h4 id="chat-mini-quick-settings-title" className={clsx('font-semibold text-ide-text', mobileFullscreen ? 'text-base' : 'text-sm')}>
                      {t('chatMini.quickSettings.title')}
                    </h4>
                    <p className="max-w-[24rem] text-xs leading-5 text-ide-muted">{t('chatMini.quickSettings.subtitle')}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowQuickSettings(false)}
                    className="btn-icon"
                    aria-label={t('chatMini.quickSettings.close')}
                  >
                    <X size={16} className="text-ide-muted" />
                  </button>
                </div>
              </div>

              <div
                className={clsx(
                  'relative z-[1] space-y-3.5',
                  mobileFullscreen
                    ? 'flex-1 min-h-0 overflow-y-auto px-4 pb-[calc(1.5rem+env(safe-area-inset-bottom))] pt-4'
                    : 'space-y-3'
                )}
              >
                <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                  <div className="mb-2 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                    {t('chatMini.quickSettings.themeLabel')}
                  </div>
                  <div className="grid grid-cols-2 gap-2">
                    <button
                      type="button"
                      onClick={() => setTheme('light')}
                      className={clsx(
                        'flex items-center justify-center gap-2 rounded-2xl border px-3 py-2.5 text-sm font-medium transition-colors',
                        theme === 'light'
                          ? 'chat-mini-tone-toggle-active text-ide-text'
                          : 'border-transparent text-ide-text'
                      )}
                    >
                      <Sun size={16} />
                      {t('theme.light')}
                    </button>
                    <button
                      type="button"
                      onClick={() => setTheme('dark')}
                      className={clsx(
                        'flex items-center justify-center gap-2 rounded-2xl border px-3 py-2.5 text-sm font-medium transition-colors',
                        theme === 'dark'
                          ? 'chat-mini-tone-toggle-active text-ide-text'
                          : 'border-transparent text-ide-text'
                      )}
                    >
                      <Moon size={16} />
                      {t('theme.dark')}
                    </button>
                  </div>
                </div>

                <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                  <div className="mb-2 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                    {t('chatMini.quickSettings.paletteLabel')}
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <div className="min-w-0">
                      <p className="truncate text-sm text-ide-text">{t('chatMini.quickSettings.paletteSubtitle')}</p>
                      <p className="truncate text-[11px] text-ide-muted">
                        {t(activePaletteOptions.find((option) => option.id === activeColorStyle)?.titleKey || activePaletteOptions[0]?.titleKey || 'theme.dark')}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => setShowPalettePicker((prev) => !prev)}
                      data-theme={activeTheme}
                      data-color-style={activeColorStyle}
                      className="chat-mini-tone-palette-trigger chat-mini-tone-option flex shrink-0 items-center gap-2 rounded-full border border-ide-border/70 bg-ide-bg px-2.5 py-1.5 text-ide-text transition-colors hover:border-ide-accent/30"
                      aria-expanded={showPalettePicker}
                      aria-label={t('chatMini.quickSettings.togglePalette')}
                    >
                      <span className={clsx(
                        'inline-flex h-7 w-7 items-center justify-center rounded-full border text-[10px] font-semibold',
                        activePaletteOptions.find((option) => option.id === activeColorStyle)?.previewClass || 'border-ide-border text-ide-text'
                      )}>
                        {activePaletteOptions.find((option) => option.id === activeColorStyle)?.previewLabel || 'PL'}
                      </span>
                      <Palette size={14} className="text-ide-muted" />
                      <ChevronDown size={14} className={clsx('text-ide-muted transition-transform', showPalettePicker && 'rotate-180')} />
                    </button>
                  </div>

                  {showPalettePicker ? (
                    <div className="chat-mini-tone-subsurface chat-mini-settings-subsection mt-3 rounded-2xl p-2.5">
                      <div className="mb-2 flex flex-wrap gap-2">
                        {activePaletteOptions.map((option) => {
                          const isSelected = option.id === activeColorStyle
                          return (
                            <button
                              key={option.id}
                              type="button"
                              data-theme={activeTheme}
                              data-color-style={option.id}
                              onClick={() => setColorStyleForTheme(activeTheme, option.id)}
                              className={clsx(
                                'chat-mini-tone-option inline-flex items-center gap-2 rounded-full border px-2 py-1.5 text-left transition-all',
                                isSelected
                                  ? 'chat-mini-tone-selection-active border-ide-accent/40 shadow-none'
                                  : 'border-ide-border/70 bg-ide-bg'
                              )}
                            >
                              <span className={clsx(
                                'inline-flex h-8 w-8 items-center justify-center rounded-full border text-[10px] font-semibold',
                                option.previewClass
                              )}>
                                {option.previewLabel}
                              </span>
                              <span className="min-w-0">
                                <span className="block truncate text-xs font-medium text-ide-text">{t(option.titleKey)}</span>
                              </span>
                            </button>
                          )
                        })}
                      </div>
                      <p className="text-[11px] leading-5 text-ide-muted">
                        {t(activePaletteOptions.find((option) => option.id === activeColorStyle)?.descriptionKey || activePaletteOptions[0]?.descriptionKey || 'chatMini.quickSettings.paletteSubtitle')}
                      </p>
                    </div>
                  ) : null}
                </div>

                <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                  <div className="mb-2 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                    {t('chatMini.quickSettings.accentLabel')}
                  </div>
                  <div className="flex items-center justify-between gap-3">
                    <p className="text-sm text-ide-text">{t('chatMini.quickSettings.accentSubtitle')}</p>
                    <Suspense fallback={<div className="shrink-0 rounded-full border border-ide-border/60 bg-ide-bg px-3 py-1.5 text-[11px] text-ide-muted">Loading accent…</div>}>
                      <LazyAccentColorPicker className="shrink-0" />
                    </Suspense>
                  </div>
                </div>

                {nativeMiniBridgeAvailable ? (
                  <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                    <div className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                      {t('chatMini.quickSettings.nativeNotifications.label')}
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-ide-text">{t('chatMini.quickSettings.nativeNotifications.title')}</p>
                        <p className="mt-1 text-[12px] leading-5 text-ide-muted">{t('chatMini.quickSettings.nativeNotifications.subtitle')}</p>
                      </div>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={nativeNotificationEnabled}
                        onClick={handleNativeNotificationToggle}
                        className={clsx(
                          'relative inline-flex h-8 w-14 shrink-0 items-center rounded-full border p-1 transition-colors',
                          nativeNotificationEnabled
                            ? 'border-ide-accent/50 bg-ide-accent/25'
                            : 'border-ide-border/70 bg-ide-bg',
                        )}
                      >
                        <span className={clsx(
                          'h-5 w-5 rounded-full transition-transform',
                          nativeNotificationEnabled
                            ? 'translate-x-6 bg-ide-accent'
                            : 'translate-x-0 bg-ide-muted',
                        )} />
                        <span className="sr-only">
                          {nativeNotificationEnabled
                            ? t('chatMini.quickSettings.nativeNotifications.disable')
                            : t('chatMini.quickSettings.nativeNotifications.enable')}
                        </span>
                      </button>
                    </div>
                    <div className="mt-2 flex items-center justify-between gap-3 border-t border-ide-border/50 pt-2">
                      <div className="inline-flex items-center gap-1.5 text-[11px] font-medium text-ide-muted">
                        <BellRing size={13} className={nativeNotificationActive ? 'text-ide-accent' : 'text-ide-muted'} />
                        {nativeNotificationActive
                          ? t('chatMini.quickSettings.nativeNotifications.statusOn')
                          : nativeNotificationSystemBlocked
                            ? t('chatMini.quickSettings.nativeNotifications.statusBlocked')
                            : t('chatMini.quickSettings.nativeNotifications.statusOff')}
                      </div>
                      {nativeNotificationSystemBlocked ? (
                        <button
                          type="button"
                          onClick={() => openMiniNativeNotificationSettings()}
                          className="rounded-full border border-ide-border/70 bg-ide-bg px-2.5 py-1.5 text-[11px] font-medium text-ide-text"
                        >
                          {t('chatMini.quickSettings.nativeNotifications.openSettings')}
                        </button>
                      ) : null}
                    </div>
                  </div>
                ) : null}

                {nativeMiniBridgeAvailable ? (
                  <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                    <div className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                      {t('chatMini.quickSettings.nativeWidget.label')}
                    </div>
                    <div className="flex items-center justify-between gap-3">
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-ide-text">{t('chatMini.quickSettings.nativeWidget.title')}</p>
                        <p className="mt-1 text-[12px] leading-5 text-ide-muted">{t('chatMini.quickSettings.nativeWidget.subtitle')}</p>
                      </div>
                      <button
                        type="button"
                        onClick={() => requestMiniNativeWidgetPin()}
                        className="inline-flex shrink-0 items-center gap-2 rounded-full border border-ide-border/70 bg-ide-bg px-3 py-2 text-[12px] font-medium text-ide-text transition-colors"
                      >
                        <Sparkles size={14} className="text-ide-accent" />
                        {t('chatMini.quickSettings.nativeWidget.action')}
                      </button>
                    </div>
                  </div>
                ) : null}

                <div className="chat-mini-tone-card chat-mini-settings-card rounded-2xl px-3 py-3">
                  <div className="mb-1.5 text-[11px] font-medium uppercase tracking-[0.14em] text-ide-muted">
                    {t('chatMini.quickSettings.mobileRelease.label')}
                  </div>
                  <div className="space-y-3">
                    <div>
                      <p className="text-sm font-medium text-ide-text">{t('chatMini.quickSettings.mobileRelease.title')}</p>
                      <p className="mt-1 text-[12px] leading-5 text-ide-muted">{t('chatMini.quickSettings.mobileRelease.subtitle')}</p>
                    </div>

                    <div className="chat-mini-tone-subsurface chat-mini-settings-subsection rounded-2xl p-2.5">
                      <div className="space-y-2">
                        <button
                          type="button"
                          onClick={() => openExternalWindow(mobileReleaseLinks.tailnetMini)}
                          className="flex w-full items-center justify-between gap-3 rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-2.5 text-left transition-colors"
                        >
                          <span className="min-w-0">
                            <span className="flex items-center gap-2 text-sm font-medium text-ide-text">
                              <ExternalLink size={14} className="text-ide-accent" />
                              {t('chatMini.quickSettings.mobileRelease.actions.tailnetTitle')}
                            </span>
                            <span className="mt-1 block truncate text-[11px] text-ide-muted">{mobileReleaseLinks.tailnetMini}</span>
                          </span>
                          <ChevronRight size={16} className="shrink-0 text-ide-muted" />
                        </button>

                        <button
                          type="button"
                          onClick={() => openExternalWindow(mobileReleaseLinks.latestApk)}
                          className="flex w-full items-center justify-between gap-3 rounded-2xl border border-ide-border/70 bg-ide-bg px-3 py-2.5 text-left transition-colors"
                        >
                          <span className="min-w-0">
                            <span className="flex items-center gap-2 text-sm font-medium text-ide-text">
                              <Download size={14} className="text-ide-accent" />
                              {t('chatMini.quickSettings.mobileRelease.actions.apkTitle')}
                            </span>
                            <span className="mt-1 block text-[11px] text-ide-muted">{t('chatMini.quickSettings.mobileRelease.actions.apkSubtitle')}</span>
                          </span>
                          <ChevronRight size={16} className="shrink-0 text-ide-muted" />
                        </button>

                      </div>
                    </div>

                    <button
                      type="button"
                      onClick={() => openExternalWindow(mobileReleaseLinks.updatePage)}
                      className="inline-flex items-center gap-2 rounded-full border border-ide-border/70 bg-ide-bg px-3 py-1.5 text-[12px] font-medium text-ide-text transition-colors"
                    >
                      <ExternalLink size={13} className="text-ide-accent" />
                      {t('chatMini.quickSettings.mobileRelease.actions.updatePage')}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </>
      )}

    </div>
  )
}

export default memo(ChatMini)
