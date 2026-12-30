import { lazy, memo, Suspense, useCallback, useLayoutEffect } from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { isElectronRuntime } from '../../utils/platform'

import CustomTitleBar from './CustomTitleBar'
import Header from './Header'
import ActivityBar from './ActivityBar'
import ActivityBarHost from './ActivityBarHost'
import { SideBarViewContainer } from '../sidebar/SideBarViewContainer'
import UniversalViewport from '../viewport/UniversalViewport'

import PersistentGlobalViewportSurface from '../viewport/PersistentGlobalViewportSurface'
import ChatPanelOpeningFrame from '../chat/ChatPanelOpeningFrame'
import MainLayout from '../layout/MainLayout'
import RealtimeActivityOverlay from '../common/RealtimeActivityOverlay'
import UserChromePairingNotice from '../viewport/slots/browser/UserChromePairingNotice'
import DesktopPerformanceAlertOverlay from '../common/DesktopPerformanceAlertOverlay'
import GlobalBackground from '../common/GlobalBackground'

import useStore from '../../stores/useStore'
import { shallow } from 'zustand/shallow'
import { useSpatialShellShortcuts } from '../../features/shortcuts/spatialShellShortcuts'
import { markStartupReadinessGate, markStartupTiming } from '../../utils/startupTiming'

markStartupTiming('renderer:app-shell:module-loaded')

export interface AppShellProps {
  isMaximized: boolean
}

const LazyPropertiesPanel = lazy(() => import('../properties/PropertiesPanel'))
const LazyTriggerPanel = lazy(() => import('../triggers/TriggerPanel'))
const LazyDebugPanel = lazy(() => import('../debug').then((module) => ({ default: module.DebugPanel })))
const LazyMCPServersPanel = lazy(() => import('../mcp').then((module) => ({ default: module.MCPServersPanel })))

const LazyChatPanel = lazy(() => import('../chat/ChatPanel'))


interface LazyDockChatPanelProps {
  dockSide?: 'left' | 'right'
}

function LazyDockChatPanel({ dockSide = 'right' }: LazyDockChatPanelProps) {
  return (
    <Suspense fallback={<ChatPanelOpeningFrame dockSide={dockSide} />}>
      <LazyChatPanel dockSide={dockSide} />
    </Suspense>
  )
}

const PANEL_LAZY_FALLBACK = (
  <div className="flex h-full min-h-[160px] items-center justify-center text-xs text-ide-muted">
    Loading panel…
  </div>
)

function useShellPresentedReady(): void {
  useLayoutEffect(() => {
    markStartupTiming('renderer:app-shell:commit')
    let frameId: number | null = window.requestAnimationFrame(() => {
      frameId = null
      markStartupTiming('renderer:app-shell:presented')
      markStartupReadinessGate('shell_presented')
    })
    return () => {
      if (frameId !== null) window.cancelAnimationFrame(frameId)
    }
  }, [])
}

const AppShell = memo(function AppShell({ isMaximized }: AppShellProps) {
  markStartupTiming('renderer:app-shell:render:start', { isMaximized })
  useShellPresentedReady()
  // Store subscriptions (moved from App.tsx)
  const {
    sidebarOpen,
    activityBarVisibilityMode,
    toggleActivityBarVisibility,
    viewportPanelOpen,
    propertiesPanelOpen,
    chatPanelOpen,
    chatFullOpen,
    triggerPanelOpen,
    toggleTriggerPanel,
    debugPanelOpen,
    toggleDebugPanel,
    mcpPanelOpen,
    toggleMCPPanel,
    toggleSidebar,
    togglePropertiesPanel,
    openPropertiesPanel,
    chatPanelDock,
    toggleChatPanel,
    headerAdvancedControlsExpanded,
    toggleHeaderAdvancedControls,
  } = useStore((state) => ({
    sidebarOpen: state.sidebarOpen,
    activityBarVisibilityMode: state.activityBarVisibilityMode,
    toggleActivityBarVisibility: state.toggleActivityBarVisibility,
    viewportPanelOpen: state.viewportPanelOpen,
    propertiesPanelOpen: state.propertiesPanelOpen,
    chatPanelOpen: state.chatPanelOpen,
    chatFullOpen: state.chatFullOpen,
    triggerPanelOpen: state.triggerPanelOpen,
    toggleTriggerPanel: state.toggleTriggerPanel,
    debugPanelOpen: state.debugPanelOpen,
    toggleDebugPanel: state.toggleDebugPanel,
    mcpPanelOpen: state.mcpPanelOpen,
    toggleMCPPanel: state.toggleMCPPanel,
    toggleSidebar: state.toggleSidebar,
    togglePropertiesPanel: state.togglePropertiesPanel,
    openPropertiesPanel: state.openPropertiesPanel,
    chatPanelDock: state.chatPanelDock,
    toggleChatPanel: state.toggleChatPanel,
    headerAdvancedControlsExpanded: state.headerAdvancedControlsExpanded,
    toggleHeaderAdvancedControls: state.toggleHeaderAdvancedControls,
  }), shallow) as any

  const toggleRightPanelZone = useCallback(() => {
    const chatIsInRightZone = chatPanelDock === 'right' && chatPanelOpen
    const hasRightZoneOpen = propertiesPanelOpen || chatIsInRightZone || triggerPanelOpen || debugPanelOpen || mcpPanelOpen

    if (!hasRightZoneOpen) {
      openPropertiesPanel()
      return
    }

    if (propertiesPanelOpen) togglePropertiesPanel()
    if (chatIsInRightZone) toggleChatPanel()
    if (triggerPanelOpen) toggleTriggerPanel()
    if (debugPanelOpen) toggleDebugPanel()
    if (mcpPanelOpen) toggleMCPPanel()
  }, [
    chatPanelDock,
    chatPanelOpen,
    debugPanelOpen,
    mcpPanelOpen,
    openPropertiesPanel,
    propertiesPanelOpen,
    toggleChatPanel,
    toggleDebugPanel,
    toggleMCPPanel,
    togglePropertiesPanel,
    toggleTriggerPanel,
    triggerPanelOpen,
  ])

  useSpatialShellShortcuts({
    onToggleActivityBar: toggleActivityBarVisibility,
    onToggleLeftExplorer: toggleSidebar,
    onToggleRightPanel: toggleRightPanelZone,
    onToggleTopChrome: toggleHeaderAdvancedControls,
  })

  const dockViewportPanelOpen = viewportPanelOpen && !chatFullOpen
  const canvasViewportTemplate = <UniversalViewport />
  const pinnedActivityBar = activityBarVisibilityMode === 'pinned' ? <ActivityBar /> : null
  const autoHideActivityBarOverlay = activityBarVisibilityMode === 'auto-hide' && typeof document !== 'undefined'
    ? createPortal(
      <ActivityBarHost mode="auto-hide">
        <ActivityBar />
      </ActivityBarHost>,
      document.body,
    )
    : null

  return (
    <div className={clsx(
      "h-screen app-shell flex flex-col overflow-hidden",
      isElectronRuntime() && "electron-app",
      isMaximized && "is-maximized"
    )} data-bento-shell data-top-chrome-collapsed={!headerAdvancedControlsExpanded}>
      <GlobalBackground />
      <div className="top-chrome-shell" data-top-chrome-owner>
        {/* Electron Frameless 타이틀바 */}
        <CustomTitleBar
          compactStudioControls={!headerAdvancedControlsExpanded}
          onRevealHeader={toggleHeaderAdvancedControls}
        />

        {/* 헤더 */}
        <Header />
      </div>

      {/* 메인 컨텐츠 - Bento Layout */}
      <MainLayout
        // Visibility State
        sidebarOpen={sidebarOpen}
        viewportPanelOpen={dockViewportPanelOpen}
        propertiesPanelOpen={propertiesPanelOpen}
        chatPanelOpen={chatPanelOpen}
        triggerPanelOpen={triggerPanelOpen}
        debugPanelOpen={debugPanelOpen}
        mcpPanelOpen={mcpPanelOpen}

        // Slots
        activityBar={pinnedActivityBar}
        sidebar={<SideBarViewContainer />}
        viewport={canvasViewportTemplate}

        // Panels
        propertiesPanel={propertiesPanelOpen ? (
          <Suspense fallback={PANEL_LAZY_FALLBACK}>
            <LazyPropertiesPanel />
          </Suspense>
        ) : null}
        chatPanel={chatPanelOpen ? <LazyDockChatPanel /> : null}
        triggerPanel={(
          <Suspense fallback={PANEL_LAZY_FALLBACK}>
            <LazyTriggerPanel onClose={toggleTriggerPanel} />
          </Suspense>
        )}
        debugPanel={(
          <Suspense fallback={PANEL_LAZY_FALLBACK}>
            <LazyDebugPanel onClose={toggleDebugPanel} />
          </Suspense>
        )}
        mcpPanel={(
          <Suspense fallback={PANEL_LAZY_FALLBACK}>
            <LazyMCPServersPanel onClose={toggleMCPPanel} />
          </Suspense>
        )}
      />

      {autoHideActivityBarOverlay}

      <PersistentGlobalViewportSurface
        viewportPanelOpen={dockViewportPanelOpen}
        chatFullOpen={chatFullOpen}
      />

      <RealtimeActivityOverlay />
      <UserChromePairingNotice />
      <DesktopPerformanceAlertOverlay />
    </div>
  )
})

export default AppShell
