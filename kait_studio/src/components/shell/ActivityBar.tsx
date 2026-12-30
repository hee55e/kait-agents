/**
 * ActivityBar - VSCode-style activity bar
 *
 * Thin vertical bar on the left side with icons for switching sidebar views.
 */
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  lazy,
  Suspense,
  type DragEvent as ReactDragEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import { MessagesSquare } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import Tooltip from '../ui/Tooltip'

import AIIdentityAvatar from '../ui/AIIdentityAvatar'
import apiClient from '../../api/client'
import { useTranslation } from '../../locales'
import { resolveSemanticIconComponent, type IconOverrideMap, type IconSemanticId } from '../../icons/semanticIcons'
import type { TextureMode } from '../../theme/themeContract'
import {
  getActivityBarChatSubscriptionGroups,
  SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS,
  SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS,
  getSessionSubscriptionTone,
  type ActivityBarChatSubscriptionGroup,
  type SessionSubscriptionSummary,
} from '../chat/utils/sessionSubscriptions'
import { selectAIOptimistically } from '../../utils/selectAIOptimistically'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { scheduleAfterNextPaint } from '../../utils/postPaintIdle'
import { startWorkspaceInteractionFastPath } from '../../utils/workspaceInteractionFastPath'
import { isSameSessionSelection } from '../chat/core/session/sessionSelectionOwnership'
import ActivityBarSubscriptionMenu from './ActivityBarSubscriptionMenu'
import ActivityBarVisibilityMenu from './ActivityBarVisibilityMenu'
import type { ActivityBarVisibilityMode } from '../../stores/uiStore'
import { SIDEBAR_VIEW_DRAG_MIME } from '../sidebar/sidebarViewDrag'

/**
 * ActivityBar Types
 */
type SidebarViewId = 'files' | 'ai' | 'aiSessions' | 'search' | 'plugins' | 'skillsBoard'

interface ActivityItem {
  id: SidebarViewId
  iconSemanticId: IconSemanticId
  label: string
  shortcut: string
}

interface CanvasAIInstanceDragPayload {
  type: 'canvas-ai-instance'
  aiInstanceId: string
  aiName?: string
}

const Commons = lazy(() => import('../commons/Commons'))
const ACTIVITY_BAR_MENU_WIDTH_PX = 280
const ACTIVITY_BAR_MENU_MAX_HEIGHT_PX = 340
const ACTIVITY_BAR_MENU_MARGIN_PX = 12
const CANVAS_AI_DRAG_MIME = 'application/x-kait-canvas-ai-instance'

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function resolveSubscriptionProfileImageUrl(
  aiMeta: { profile_image_url?: string | null } | undefined,
  fallbackProfileImageUrl: string | null | undefined,
): string | null {
  if (aiMeta) {
    return toRenderableProfileImageUrl(aiMeta.profile_image_url)
  }
  return toRenderableProfileImageUrl(fallbackProfileImageUrl)
}

interface StoreState {
  activeSidebarView: SidebarViewId
  sidebarOpen: boolean
  texture: TextureMode
  iconOverrides: IconOverrideMap
  setActiveSidebarView: (view: SidebarViewId, options?: { source?: 'activity_bar' | 'external' }) => void
  openUserSettings: () => void
  chatSubscriptions: Record<string, any>
  chatSubscriptionOrder: string[]
  unsubscribeChatSession: (sessionKey: string) => void
  markChatSubscriptionSeen: (sessionKey: string) => void
  requestChatSessionOpen: (payload: { sessionKey: string; sessionId?: string | null }) => void
  activeSessionKey: string | null
  sessionId: string | null
  chatPanelOpen: boolean
  chatFullOpen: boolean
  toggleChatPanel: () => void
  currentAI: { ai_instance_id?: string | null } | null
  setCurrentAI: (ai: any) => void
  aiInstances: Array<{
    ai_instance_id?: string
    name?: string
    profile_image_url?: string | null
    visual_identity?: unknown
    cognitive_pipeline?: unknown
  }>
  loadGraph: (graph: any) => void
  workspaceLayoutMode: 'dock' | 'canvas'
  requestCanvasSidebarOpen: (payload: {
    view: SidebarViewId
    source?: 'activity_bar' | 'external'
  }) => void
  requestCanvasChatOpen: (payload: {
    aiInstanceId?: string
    aiName?: string
    sessionId?: string | null
    sessionKey?: string | null
    source?: 'activity_subscription' | 'canvas_explorer' | 'canvas_toolbar' | 'external'
  }) => void
}

/**
 * ActivityBar Component
 */
interface SubscriptionMenuState {
  group: ActivityBarChatSubscriptionGroup
  position: {
    top: number
    left: number
  }
}

interface VisibilityMenuState {
  top: number
  left: number
}

export default function ActivityBar() {
  const { t, locale, setLocale, getLocaleLabel } = useTranslation()
  const [subscriptionMenu, setSubscriptionMenu] = useState<SubscriptionMenuState | null>(null)
  const [visibilityMenu, setVisibilityMenu] = useState<VisibilityMenuState | null>(null)
  const account = useStore(state => state.activeAuthAccountId ?? state.auth?.accountId ?? (state.auth?.user?.user_id as string | undefined))
  const [commonsScope, setCommonsScope] = useState<{ account?: string } | null>(null)
  const showCommons = commonsScope !== null && commonsScope.account === account
  useEffect(() => { setCommonsScope(null) }, [account])
  const pendingSubscriptionOpenCancelRef = useRef<(() => void) | null>(null)

  const {
    activeSidebarView,
    sidebarOpen,
    activityBarVisibilityMode,
    setActivityBarVisibilityMode,
    texture,
    iconOverrides,
    setActiveSidebarView,
    openUserSettings,
    chatSubscriptions,
    chatSubscriptionOrder,
    unsubscribeChatSession,
    markChatSubscriptionSeen,
    activeSessionKey,
    sessionId,
    requestChatSessionOpen,
    currentAI,
    setCurrentAI,
    aiInstances,
    loadGraph,
    workspaceLayoutMode,
    requestCanvasSidebarOpen,
    requestCanvasChatOpen,
  } = useStore(
    (state) => ({
      activeSidebarView: (state as any).activeSidebarView,
      sidebarOpen: (state as any).sidebarOpen,
      activityBarVisibilityMode: (state as any).activityBarVisibilityMode as ActivityBarVisibilityMode,
      setActivityBarVisibilityMode: (state as any).setActivityBarVisibilityMode as (mode: ActivityBarVisibilityMode) => void,
      texture: (state as any).texture,
      iconOverrides: (state as any).iconOverrides,
      setActiveSidebarView: (state as any).setActiveSidebarView,
      openUserSettings: (state as any).openUserSettings,
      chatSubscriptions: (state as any).chatSubscriptions || {},
      chatSubscriptionOrder: (state as any).chatSubscriptionOrder || [],
      unsubscribeChatSession: (state as any).unsubscribeChatSession,
      markChatSubscriptionSeen: (state as any).markChatSubscriptionSeen,
      activeSessionKey: (state as any).activeSessionKey || null,
      sessionId: (state as any).sessionId || null,
      requestChatSessionOpen: (state as any).requestChatSessionOpen as StoreState['requestChatSessionOpen'],
      currentAI: (state as any).currentAI,
      setCurrentAI: (state as any).setCurrentAI,
      aiInstances: (state as any).aiInstances || [],
      loadGraph: (state as any).loadGraph,
      workspaceLayoutMode: (state as any).workspaceLayoutMode as 'dock' | 'canvas',
      requestCanvasSidebarOpen: (state as any).requestCanvasSidebarOpen as StoreState['requestCanvasSidebarOpen'],
      requestCanvasChatOpen: (state as any).requestCanvasChatOpen as StoreState['requestCanvasChatOpen'],
    }),
    shallow
  ) as any

  const nextLocale = locale === 'ko' ? 'en' : 'ko'

  const activityItems: ActivityItem[] = useMemo(
    () => [
      {
        id: 'files',
        iconSemanticId: 'activity.view.files',
        label: t('sidebar.files'),
        shortcut: 'Ctrl+Shift+E',
      },
      {
        id: 'ai',
        iconSemanticId: 'activity.view.ai',
        label: t('sidebar.aiExplorer'),
        shortcut: 'Ctrl+Shift+A',
      },
      {
        id: 'aiSessions',
        iconSemanticId: 'activity.view.aiSessions',
        label: t('sidebar.aiSessions'),
        shortcut: 'Ctrl+Shift+H',
      },
      {
        id: 'search',
        iconSemanticId: 'activity.view.search',
        label: t('sidebar.search'),
        shortcut: 'Ctrl+Shift+F',
      },
      {
        id: 'plugins',
        iconSemanticId: 'activity.view.plugins',
        label: t('sidebar.plugins'),
        shortcut: 'Ctrl+Shift+P',
      },
      {
        id: 'skillsBoard',
        iconSemanticId: 'activity.view.skillsBoard',
        label: t('sidebar.skillsBoard'),
        shortcut: 'Ctrl+Shift+B',
      },
    ],
    [t]
  )

  const icons = useMemo(() => ({
    SubscriptionAIIcon: resolveSemanticIconComponent('activity.subscription.ai', texture, iconOverrides),
    SubscriptionTriggerIcon: resolveSemanticIconComponent('activity.subscription.trigger', texture, iconOverrides),
    SubscriptionDelegationIcon: resolveSemanticIconComponent('activity.subscription.delegation', texture, iconOverrides),
    SubscriptionRemoveIcon: resolveSemanticIconComponent('activity.subscription.remove', texture, iconOverrides),
    LocaleIcon: resolveSemanticIconComponent('activity.action.locale', texture, iconOverrides),
    SettingsIcon: resolveSemanticIconComponent('activity.action.settings', texture, iconOverrides),
  }), [iconOverrides, texture])

  const subscriptionGroups = useMemo(() => {
    return getActivityBarChatSubscriptionGroups(chatSubscriptionOrder, chatSubscriptions)
  }, [chatSubscriptionOrder, chatSubscriptions])

  const applyResolvedAIContext = useCallback((selectedAI: {
    ai_instance_id?: string | null
    cognitive_pipeline?: unknown
    [key: string]: unknown
  }): void => {
    setCurrentAI(selectedAI as any)
    loadGraph((selectedAI.cognitive_pipeline ?? null) as any)
  }, [loadGraph, setCurrentAI])

  const resolveAIContext = useCallback(async (
    aiInstanceId?: string | null,
    fallbackAI?: {
      name?: string
      profile_image_url?: string
      cognitive_pipeline?: unknown
    } | null,
  ) => {
    if (!aiInstanceId) return
    const fallback = aiInstances.find((ai: any) => ai.ai_instance_id === aiInstanceId)
    await selectAIOptimistically({
      currentAIId: currentAI?.ai_instance_id ?? null,
      targetAI: { ...(fallback || {}), ...(fallbackAI || {}), ai_instance_id: aiInstanceId },
      applyAI: applyResolvedAIContext,
      hydrateAI: (targetAIId) => apiClient.getAIInstance(targetAIId),
      readCurrentAIId: () => (useStore.getState().currentAI as { ai_instance_id?: string | null } | null)?.ai_instance_id ?? null,
    })
  }, [aiInstances, applyResolvedAIContext, currentAI?.ai_instance_id])

  const closeSubscriptionMenu = useCallback(() => {
    setSubscriptionMenu(null)
  }, [])

  const cancelPendingSubscriptionOpen = useCallback(() => {
    pendingSubscriptionOpenCancelRef.current?.()
    pendingSubscriptionOpenCancelRef.current = null
  }, [])

  useEffect(() => cancelPendingSubscriptionOpen, [cancelPendingSubscriptionOpen])

  const openSubscriptionMenuAt = useCallback((
    clientX: number,
    clientY: number,
    group: ActivityBarChatSubscriptionGroup,
  ) => {
    if (typeof window === 'undefined') return

    const estimatedHeight = Math.min(
      ACTIVITY_BAR_MENU_MAX_HEIGHT_PX,
      112 + (group.subscriptions.length * 68),
    )
    const left = Math.max(
      ACTIVITY_BAR_MENU_MARGIN_PX,
      Math.min(
        clientX + 10,
        window.innerWidth - ACTIVITY_BAR_MENU_WIDTH_PX - ACTIVITY_BAR_MENU_MARGIN_PX,
      ),
    )
    const top = Math.max(
      ACTIVITY_BAR_MENU_MARGIN_PX,
      Math.min(
        clientY - 8,
        window.innerHeight - estimatedHeight - ACTIVITY_BAR_MENU_MARGIN_PX,
      ),
    )

    setSubscriptionMenu({
      group,
      position: { top, left },
    })
  }, [])

  const handleOpenSubscriptionMenu = useCallback((
    event: ReactMouseEvent<HTMLElement>,
    group: ActivityBarChatSubscriptionGroup,
  ) => {
    event.preventDefault()
    event.stopPropagation()
    openSubscriptionMenuAt(event.clientX, event.clientY, group)
  }, [openSubscriptionMenuAt])

  const handleSubscriptionMenuKeyDown = useCallback((
    event: ReactKeyboardEvent<HTMLButtonElement>,
    group: ActivityBarChatSubscriptionGroup,
  ) => {
    if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) {
      return
    }
    event.preventDefault()
    event.stopPropagation()
    const rect = event.currentTarget.getBoundingClientRect()
    openSubscriptionMenuAt(rect.right, rect.top + (rect.height / 2), group)
  }, [openSubscriptionMenuAt])

  const handleOpenSubscription = useCallback((subscription: SessionSubscriptionSummary) => {
    if (!subscription) return
    const rawSessionKey =
      typeof subscription.sessionKey === 'string' ? subscription.sessionKey.trim() : ''
    const rawSessionId =
      typeof subscription.sessionId === 'string' ? subscription.sessionId.trim() : ''
    const sessionKey = rawSessionKey || rawSessionId
    if (!sessionKey) return

    cancelPendingSubscriptionOpen()
    startWorkspaceInteractionFastPath()
    closeSubscriptionMenu()
    markChatSubscriptionSeen?.(sessionKey)

    const isCurrentLiveSubscription = (
      workspaceLayoutMode !== 'canvas' &&
      (subscription.status === 'streaming' || subscription.status === 'pending' || subscription.status === 'hitl') &&
      isSameSessionSelection(
        { sessionKey: activeSessionKey, sessionId },
        { sessionKey, sessionId: rawSessionId || null }
      )
    )
    if (isCurrentLiveSubscription) {
      const latestStore = useStore.getState() as Partial<StoreState> & Record<string, any>
      if (!latestStore.chatFullOpen && !latestStore.chatPanelOpen) {
        latestStore.toggleChatPanel?.()
      }
      return
    }

    const aiInstanceId = typeof subscription.aiInstanceId === 'string'
      ? subscription.aiInstanceId.trim()
      : ''
    const aiNameFromSubscription = typeof subscription.aiName === 'string'
      ? subscription.aiName.trim()
      : ''
    const aiNameFromStore = aiInstanceId
      ? (aiInstances.find((ai: any) => ai.ai_instance_id === aiInstanceId)?.name || '').trim()
      : ''
    const aiName = aiNameFromSubscription || aiNameFromStore
    const profileImageUrl =
      typeof subscription.profileImageUrl === 'string' && subscription.profileImageUrl.trim()
        ? subscription.profileImageUrl.trim()
        : null

    if (workspaceLayoutMode === 'canvas') {
      requestCanvasChatOpen({
        aiInstanceId: aiInstanceId || undefined,
        aiName: aiName || undefined,
        sessionId: rawSessionId || null,
        sessionKey: rawSessionKey || null,
        source: 'activity_subscription',
      })
      return
    }

    pendingSubscriptionOpenCancelRef.current = scheduleAfterNextPaint(() => {
      pendingSubscriptionOpenCancelRef.current = null

      void resolveAIContext(aiInstanceId || undefined, {
        name: aiName || undefined,
        profile_image_url: profileImageUrl || undefined,
      })

      const latestStore = useStore.getState() as Partial<StoreState> & Record<string, any>
      const openSession = latestStore.requestChatSessionOpen || requestChatSessionOpen
      openSession?.({
        sessionKey,
        sessionId: rawSessionId || null,
        aiInstanceId: aiInstanceId || null,
        aiName: aiName || null,
        profileImageUrl,
      })

      if (!latestStore.chatFullOpen && !latestStore.chatPanelOpen) {
        latestStore.toggleChatPanel?.()
      }
    })
  }, [
    activeSessionKey,
    aiInstances,
    cancelPendingSubscriptionOpen,
    closeSubscriptionMenu,
    markChatSubscriptionSeen,
    requestCanvasChatOpen,
    requestChatSessionOpen,
    resolveAIContext,
    sessionId,
    workspaceLayoutMode,
  ])

  const handleSubscriptionMenuOpen = useCallback((subscription: SessionSubscriptionSummary) => {
    handleOpenSubscription(subscription)
  }, [handleOpenSubscription])

  const handleRemoveSubscription = useCallback((subscription: SessionSubscriptionSummary) => {
    const sessionKey = typeof subscription.sessionKey === 'string' ? subscription.sessionKey.trim() : ''
    if (!sessionKey) return
    unsubscribeChatSession?.(sessionKey)
  }, [unsubscribeChatSession])

  const handleRemoveSubscriptionGroup = useCallback((group: ActivityBarChatSubscriptionGroup) => {
    group.subscriptions.forEach((subscription) => {
      const sessionKey = typeof subscription.sessionKey === 'string' ? subscription.sessionKey.trim() : ''
      if (!sessionKey) return
      unsubscribeChatSession?.(sessionKey)
    })
    closeSubscriptionMenu()
  }, [closeSubscriptionMenu, unsubscribeChatSession])

  useEffect(() => {
    if (!subscriptionMenu) return
    const nextGroup = subscriptionGroups.find((group) => group.profileKey === subscriptionMenu.group.profileKey)
    if (!nextGroup) {
      setSubscriptionMenu(null)
      return
    }
    if (nextGroup !== subscriptionMenu.group) {
      setSubscriptionMenu((current) => {
        if (!current || current.group.profileKey !== nextGroup.profileKey) return current
        return {
          ...current,
          group: nextGroup,
        }
      })
    }
  }, [subscriptionGroups, subscriptionMenu])

  const getStatusLabel = useCallback((status?: string) => {
    const normalized = typeof status === 'string' ? status.trim().toLowerCase() : 'pending'
    const key = SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS[
      (normalized in SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS ? normalized : 'pending') as keyof typeof SESSION_SUBSCRIPTION_STATUS_LABEL_KEYS
    ]
    return t(key)
  }, [t])

  const getStatusClass = useCallback((status?: string) => {
    const tone = getSessionSubscriptionTone(
      (typeof status === 'string' ? status.trim().toLowerCase() : 'pending') as any
    )
    switch (tone) {
      case 'info':
        return 'bg-sky-400 animate-pulse'
      case 'warning':
        return 'bg-amber-400'
      case 'success':
        return 'bg-emerald-400'
      case 'error':
        return 'bg-rose-500'
      default:
        return 'bg-ide-muted/50'
    }
  }, [])

  const handleToggleLocale = useCallback(() => {
    setLocale(nextLocale)
  }, [nextLocale, setLocale])

  const closeVisibilityMenu = useCallback(() => {
    setVisibilityMenu(null)
  }, [])

  const handleRailContextMenu = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
    const target = event.target instanceof Element ? event.target : null
    if (target?.closest('button, a, [role="button"], [role="menuitem"]')) return

    event.preventDefault()
    event.stopPropagation()
    closeSubscriptionMenu()
    setVisibilityMenu({ top: event.clientY, left: event.clientX })
  }, [closeSubscriptionMenu])

  const handleSubscriptionDragStart = useCallback((
    event: ReactDragEvent<HTMLButtonElement>,
    payload: CanvasAIInstanceDragPayload,
  ) => {
    if (workspaceLayoutMode !== 'canvas') return
    if (!event.dataTransfer) return

    const serialized = JSON.stringify(payload)
    event.dataTransfer.effectAllowed = 'copy'
    event.dataTransfer.setData(CANVAS_AI_DRAG_MIME, serialized)
    event.dataTransfer.setData('application/json', serialized)
    event.dataTransfer.setData('text/plain', payload.aiName || payload.aiInstanceId)
  }, [workspaceLayoutMode])

  const handleActivityItemOpen = useCallback((viewId: SidebarViewId) => {
    if (workspaceLayoutMode === 'canvas') {
      if (activeSidebarView !== viewId || !sidebarOpen) {
        setActiveSidebarView(viewId, { source: 'activity_bar' })
      }
      requestCanvasSidebarOpen({
        view: viewId,
        source: 'activity_bar',
      })
      return
    }

    setActiveSidebarView(viewId, { source: 'activity_bar' })
  }, [
    activeSidebarView,
    requestCanvasSidebarOpen,
    setActiveSidebarView,
    sidebarOpen,
    workspaceLayoutMode,
  ])

  return (
    <div
      className="activity-rail panel-surface"
      onContextMenu={handleRailContextMenu}
      data-activity-bar-root="true"
    >
      {/* Main activity items */}
      <div className="activity-rail-group">
        {activityItems.map((item) => {
          const Icon = resolveSemanticIconComponent(item.iconSemanticId, texture, iconOverrides)
          const isActive = activeSidebarView === item.id && sidebarOpen
          const canDrag = workspaceLayoutMode !== 'canvas' || item.id !== 'aiSessions'

          return (
            <Tooltip
              key={item.id}
              content={`${item.label} (${item.shortcut})${canDrag ? ` · ${t('sidebar.dragToViewport')}` : ''}`}
              placement="right"
              offset={12}
            >
              <button
                onClick={() => handleActivityItemOpen(item.id)}
                draggable={canDrag}
                onDragStart={(event) => {
                  event.dataTransfer.effectAllowed = 'copy'
                  event.dataTransfer.setData(SIDEBAR_VIEW_DRAG_MIME, item.id)
                }}
                style={{ cursor: canDrag ? 'grab' : undefined }}
                className={`
                  activity-rail-button relative
                  ${isActive ? 'activity-rail-button-active' : ''}
                `}
                aria-label={item.label}
                title={item.label}
              >
                <Icon size={20} strokeWidth={1.5} />
              </button>
            </Tooltip>
          )
        })}
        <Tooltip content={t('commons.open')} placement="right" offset={12}>
          <button type="button" className="activity-rail-button relative" aria-haspopup="dialog"
            title={t('commons.open')} aria-label={t('commons.open')} aria-expanded={showCommons}
            onClick={() => setCommonsScope({ account })}>
            <MessagesSquare size={20} strokeWidth={1.5} />
          </button>
        </Tooltip>
      </div>

      <div className="activity-rail-scroll scrollbar-thin">
        {subscriptionGroups.length > 0 && (
          <div className="activity-rail-group activity-rail-subscription-group py-1">
            {subscriptionGroups.map((group) => {
              const subscription = group.dominant
              const aiInstanceId = group.aiInstanceId || undefined
              const aiMeta = aiInstances.find((ai: any) => ai.ai_instance_id === aiInstanceId)
              const aiName = group.aiName || aiMeta?.name || t('activityBar.subscriptions.defaultName')
              const dragAiInstanceId = normalizeText(aiInstanceId || subscription.aiInstanceId) || undefined
              const dragPayload = dragAiInstanceId
                ? {
                    type: 'canvas-ai-instance' as const,
                    aiInstanceId: dragAiInstanceId,
                    aiName: normalizeText(aiName) || undefined,
                  }
                : null
              const isCanvasDraggable = workspaceLayoutMode === 'canvas' && Boolean(dragPayload)
              const profileImageUrl = resolveSubscriptionProfileImageUrl(aiMeta, group.profileImageUrl)
              const normalizedStatus = typeof subscription.status === 'string'
                ? subscription.status.trim().toLowerCase()
                : 'pending'
              const isBlockingStatus = normalizedStatus === 'hitl' || normalizedStatus === 'pending'
              const showNotifyPulse = group.notify && !isBlockingStatus
              const statusClass = getStatusClass(normalizedStatus)
              const statusLabel = getStatusLabel(normalizedStatus)
              const sourceLabelKey = SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS[
                subscription.sourceKind as keyof typeof SESSION_SUBSCRIPTION_SOURCE_LABEL_KEYS
              ]
              const sourceLabel = sourceLabelKey ? t(sourceLabelKey) : ''
              const sourceWithId = subscription.sourceKind === 'trigger'
                ? subscription.triggerId
                : subscription.sourceKind === 'delegation'
                  ? subscription.delegationExecutionId
                  : undefined
              const sourceText = sourceLabel
                ? sourceWithId
                  ? t('activityBar.subscriptions.sourceWithId', { source: sourceLabel, id: sourceWithId })
                  : sourceLabel
                : ''
              const isTriggerSubscription = subscription.sourceKind === 'trigger'
              const isDelegationSubscription = subscription.sourceKind === 'delegation'
              const countLabel = t('activityBar.subscriptions.menu.count', { count: group.sessionCount })
              const tooltipLabelBase = sourceText
                ? t('activityBar.subscriptions.tooltip.withSource', {
                  aiName,
                  status: statusLabel,
                  source: sourceText,
                })
                : t('activityBar.subscriptions.tooltip.base', {
                  aiName,
                  status: statusLabel,
                })
              const tooltipLabel = group.sessionCount > 1
                ? `${tooltipLabelBase} · ${countLabel}`
                : tooltipLabelBase
              const removeLabel = group.sessionCount > 1
                ? t('activityBar.subscriptions.menu.clearAll', { count: group.sessionCount })
                : t('activityBar.subscriptions.remove')
              const menuOpen = subscriptionMenu?.group.profileKey === group.profileKey
              return (
                <Tooltip
                  key={group.profileKey}
                  content={tooltipLabel}
                  placement="right"
                  offset={12}
                >
                  <div className="relative group">
                    <button
                      onClick={() => void handleOpenSubscription(subscription)}
                      onContextMenu={(event) => handleOpenSubscriptionMenu(event, group)}
                      onKeyDown={(event) => handleSubscriptionMenuKeyDown(event, group)}
                      draggable={isCanvasDraggable}
                      onDragStart={dragPayload ? (event) => handleSubscriptionDragStart(event, dragPayload) : undefined}
                      className={`activity-rail-button activity-rail-avatar-button relative ${isCanvasDraggable ? 'cursor-grab active:cursor-grabbing' : ''}`}
                      aria-haspopup="menu"
                      aria-expanded={menuOpen}
                      data-activity-subscription-status={normalizedStatus}
                    >
                      <AIIdentityAvatar
                        ai={aiMeta}
                        aiInstanceId={aiInstanceId}
                        profileImageUrl={profileImageUrl}
                        alt={aiName}
                        size={32}
                        state={normalizedStatus === 'streaming' ? 'streaming' : 'idle'}
                        imageShape="rounded"
                      />
                      <span className={`absolute bottom-0 right-0 w-2.5 h-2.5 rounded-full ring-2 ring-ide-bg ${statusClass}`} />
                      {isTriggerSubscription && (
                        <span
                          className="absolute top-1 left-1 w-4 h-4 rounded-md bg-amber-500/90 text-[color:var(--on-success-fill)] flex items-center justify-center"
                          aria-label={sourceText}
                        >
                          <icons.SubscriptionTriggerIcon size={10} />
                        </span>
                      )}
                      {isDelegationSubscription && (
                        <span
                          className="absolute top-1 left-1 w-4 h-4 rounded-md bg-sky-500/90 text-[color:var(--on-success-fill)] flex items-center justify-center"
                          aria-label={sourceText}
                        >
                          <icons.SubscriptionDelegationIcon size={10} />
                        </span>
                      )}
                      {showNotifyPulse && (
                        <span
                          className="absolute top-1 right-1 w-2 h-2 rounded-full bg-ide-accent animate-pulse"
                          data-activity-subscription-notify="true"
                          aria-hidden="true"
                        />
                      )}
                      {group.sessionCount > 1 && (
                        <span className="absolute -bottom-1 -right-1 inline-flex min-w-[18px] items-center justify-center rounded-full border border-ide-border/80 bg-panel-bg px-1 text-[10px] font-semibold leading-4 text-ide-text">
                          {group.sessionCount}
                        </span>
                      )}
                    </button>
                    <button
                      onClick={(event) => {
                        event.stopPropagation()
                        if (group.sessionCount > 1) {
                          handleRemoveSubscriptionGroup(group)
                          return
                        }
                        handleRemoveSubscription(subscription)
                      }}
                      className="absolute -top-1 -right-1 hidden group-hover:flex items-center justify-center w-4 h-4 rounded-full bg-ide-bg border border-ide-border text-ide-muted hover:text-ide-text"
                      aria-label={removeLabel}
                      title={removeLabel}
                    >
                      <icons.SubscriptionRemoveIcon size={10} />
                    </button>
                  </div>
                </Tooltip>
              )
            })}
          </div>
        )}
      </div>

      {/* Bottom items (settings, etc.) */}
      <div className="activity-rail-group py-1">
        <Tooltip
          content={`${t('userSettings.appearance.language.title')}: ${getLocaleLabel(locale)} -> ${getLocaleLabel(nextLocale)}`}
          placement="right"
          offset={12}
        >
          <button
            onClick={handleToggleLocale}
            className="activity-rail-button"
            aria-label={`${t('userSettings.appearance.language.title')} ${getLocaleLabel(nextLocale)}`}
          >
            <icons.LocaleIcon size={18} strokeWidth={1.5} />
          </button>
        </Tooltip>
        <Tooltip content={t('common.settings')} placement="right" offset={12}>
          <button
            onClick={openUserSettings}
            className="activity-rail-button"
          >
            <icons.SettingsIcon size={20} strokeWidth={1.5} />
          </button>
        </Tooltip>
      </div>

      {showCommons && <Suspense fallback={null}>
        <Commons key={account} identities={aiInstances} preferred={currentAI?.ai_instance_id ?? undefined}
          locale={locale} onClose={() => setCommonsScope(null)} />
      </Suspense>}

      <ActivityBarVisibilityMenu
        position={visibilityMenu}
        mode={activityBarVisibilityMode}
        onSelectMode={setActivityBarVisibilityMode}
        onClose={closeVisibilityMenu}
      />

      <ActivityBarSubscriptionMenu
        group={subscriptionMenu?.group ?? null}
        position={subscriptionMenu?.position ?? null}
        onClose={closeSubscriptionMenu}
        onOpenSubscription={handleSubscriptionMenuOpen}
        onRemoveSubscription={handleRemoveSubscription}
        onRemoveGroup={handleRemoveSubscriptionGroup}
      />
    </div>
  )
}
