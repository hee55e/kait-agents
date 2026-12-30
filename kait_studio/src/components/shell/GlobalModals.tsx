import React, { Suspense, lazy, useEffect, useLayoutEffect, useRef } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import apiClient from '../../api/client'
import { invalidateAICatalogResourceCaches, loadAIInstancesCached } from '../../resources/aiCatalogResource'
import { invalidateProcessorsCache, loadProcessorsCached } from '../../resources/processorDiscoveryResource'
import { invalidateToolDiscoveryCache, loadToolDiscoveryCached } from '../../resources/toolDiscoveryResource'
import { useModalLifecycle } from '../ui/modalLifecycle'
import { renderGlobalModalFamilies } from './modals/modalFamilies'
import { startWorkspaceInteractionFastPath } from '../../utils/workspaceInteractionFastPath'

import { useGlobalViewportSurfaceContext } from '../viewport/GlobalViewportSurfaceContext'

import { hasBlockingGlobalModalOpen, hasGlobalModalSurfaceOpen } from './globalModalActivation'

// Lazy load heavy modals
const ProcessorEditor = lazy(() => import('../processors/ProcessorEditor'))
const AIInstanceEditor = lazy(() => import('../ai-instances/AIInstanceEditor'))
const ToolBuilderModal = lazy(() => import('../tools/ToolBuilderModal'))
const ConnectorsModal = lazy(() => import('../connectors/ConnectorsModal'))
const UserSettingsModal = lazy(() => import('../settings/UserSettingsModal'))
const AICreatorModal = lazy(() => import('../ai-instances/AICreatorModal'))
const GalleryModal = lazy(() => import('../gallery/GalleryModal'))
const ToolBrowser = lazy(() => import('../tools/browser/ToolBrowser'))
const FilterBrowser = lazy(() => import('../context_filters/FilterBrowser'))
const ProcessorBrowserModal = lazy(() => import('../processors/ProcessorBrowserModal'))
const ChatFull = lazy(() => import('../chat/modes/ChatFull'))
const ExploreAIModal = lazy(() => import('../ai-instances/ExploreAIModal'))
const NodeConfigModal = lazy(() => import('../graph/NodeConfigModal'))
const ShortcutHelpOverlay = lazy(() => import('./ShortcutHelpOverlay'))
const ChatSessionTraceInspectorModal = lazy(() => import('../settings/ChatSessionTraceInspectorModal'))
const ProcessorSkillQuickBinding = lazy(() => import('../processors/ProcessorSkillQuickBinding'))

interface ProcessorSaveResult {
  processor_id?: string
  name?: string
  processor_type?: string
}

function GlobalSurfaceOpeningFastPath({ activationKey }: { activationKey: string }): null {
  const previousActivationKeyRef = useRef<string | null>(null)

  useLayoutEffect(() => {
    if (!activationKey) {
      previousActivationKeyRef.current = null
      return
    }

    if (previousActivationKeyRef.current === activationKey) return
    previousActivationKeyRef.current = activationKey

    // Store actions start the workspace fast path before flipping modal state, but
    // lazy global surfaces often commit after the Suspense fallback. Refresh the
    // same CSS fast path when the actual surface commits so first paint avoids
    // modal blur/shadow compositor work instead of paying it as browser other time.
    startWorkspaceInteractionFastPath()
  })

  return null
}

export interface GlobalModalsProps {
  includeChatFullSurface?: boolean
  includeAIInstanceEditorSurface?: boolean
}

export default function GlobalModals({
  includeChatFullSurface = true,
  includeAIInstanceEditorSurface = true,
}: GlobalModalsProps = {}) {

  const globalViewportSurface = useGlobalViewportSurfaceContext()
  const setBlockingSurfaceOpen = globalViewportSurface?.setBlockingSurfaceOpen
  const {
    processorEditorOpen,
    editingProcessorId,

    editingProcessorConnectorProfileContext,
    closeProcessorEditor,
    setProcessors,
    aiInstanceEditorOpen,
    editingAIInstanceId,
    aiInstanceEditorInitialCategory,
    closeAIInstanceEditor,
    setAiInstances,
    currentAI,
    setCurrentAI,
    toolBuilderOpen,
    closeToolBuilder,
    setTools,
    chatFullOpen,
    closeChatFull,
    connectorsModalOpen,
    closeConnectorsModal,
    aiCreatorModalOpen,
    closeAICreatorModal,
    userSettingsOpen,
    closeUserSettings,
    shortcutHelpOpen,
    chatSessionTraceInspectorOpen,
    closeChatSessionTraceInspector,
    toolBrowserOpen,
    closeToolBrowser,
    filterBrowserOpen,
    closeFilterBrowser,
    processorBrowserOpen,
    closeProcessorBrowser,
    processorBrowserMode,
    completeProcessorBrowserSelection,
    galleryOpen,
    closeGallery,
    exploreAIModalOpen,
    closeExploreAIModal,
    nodeConfigModalOpen,
    editingNodeId,
    editingNodeType,
    editingNodeConfig,
    closeNodeConfigModal,
    closeShortcutHelp,
    processorSkillBindingOpen,
    closeProcessorSkillBinding,
  } = useStore((state) => ({
    processorEditorOpen: state.processorEditorOpen,
    editingProcessorId: state.editingProcessorId,

    editingProcessorConnectorProfileContext: state.editingProcessorConnectorProfileContext,
    closeProcessorEditor: state.closeProcessorEditor,
    setProcessors: state.setProcessors,
    aiInstanceEditorOpen: state.aiInstanceEditorOpen,
    editingAIInstanceId: state.editingAIInstanceId,
    aiInstanceEditorInitialCategory: state.aiInstanceEditorInitialCategory,
    closeAIInstanceEditor: state.closeAIInstanceEditor,
    setAiInstances: state.setAiInstances,
    currentAI: state.currentAI,
    setCurrentAI: state.setCurrentAI,
    toolBuilderOpen: state.toolBuilderOpen,
    closeToolBuilder: state.closeToolBuilder,
    setTools: state.setTools,
    chatFullOpen: state.chatFullOpen,
    closeChatFull: state.closeChatFull,
    connectorsModalOpen: state.connectorsModalOpen,
    closeConnectorsModal: state.closeConnectorsModal,
    aiCreatorModalOpen: state.aiCreatorModalOpen,
    closeAICreatorModal: state.closeAICreatorModal,
    userSettingsOpen: state.userSettingsOpen,
    closeUserSettings: state.closeUserSettings,
    shortcutHelpOpen: state.shortcutHelpOpen,
    chatSessionTraceInspectorOpen: state.chatSessionTraceInspectorOpen,
    closeChatSessionTraceInspector: state.closeChatSessionTraceInspector,
    toolBrowserOpen: state.toolBrowserOpen,
    closeToolBrowser: state.closeToolBrowser,
    filterBrowserOpen: (state as any).filterBrowserOpen,
    closeFilterBrowser: (state as any).closeFilterBrowser,
    processorBrowserOpen: state.processorBrowserOpen,
    closeProcessorBrowser: state.closeProcessorBrowser,
    processorBrowserMode: state.processorBrowserMode,
    completeProcessorBrowserSelection: state.completeProcessorBrowserSelection,
    galleryOpen: state.galleryOpen,
    closeGallery: state.closeGallery,
    exploreAIModalOpen: state.exploreAIModalOpen,
    closeExploreAIModal: state.closeExploreAIModal,
    nodeConfigModalOpen: state.nodeConfigModalOpen,
    editingNodeId: state.editingNodeId,
    editingNodeType: state.editingNodeType,
    editingNodeConfig: state.editingNodeConfig,
    closeNodeConfigModal: state.closeNodeConfigModal,
    closeShortcutHelp: state.closeShortcutHelp,
    processorSkillBindingOpen: Boolean((state as any).processorSkillBindingProcessorId),
    closeProcessorSkillBinding: (state as any).closeProcessorSkillBinding,
  }), shallow)

  // Save 후 processors 목록 Refresh
  const handleProcessorSaved = async (result: ProcessorSaveResult) => {
    const shouldAutoSelectCreatedProcessor =
      editingProcessorId === null &&
      processorBrowserOpen &&
      processorBrowserMode === 'select' &&
      typeof result.processor_id === 'string' &&
      result.processor_id.trim().length > 0

    if (shouldAutoSelectCreatedProcessor) {
      completeProcessorBrowserSelection([result])
      closeProcessorEditor()
      return
    }

    try {
      invalidateProcessorsCache()
      const processorData = await loadProcessorsCached({ force: true })
      setProcessors(Array.isArray(processorData) ? (processorData as any) : [])
    } catch (error) {
      console.error('Failed to refresh processors:', error)
    }
    closeProcessorEditor()
  }

  // Save 후 AI instances 목록 Refresh
  const handleAIInstanceSaved = async () => {
    try {
      invalidateAICatalogResourceCaches()
      const aiData = await loadAIInstancesCached({ force: true })
      const list = Array.isArray(aiData) ? (aiData as any[]) : []
      setAiInstances(list)

      if (currentAI?.ai_instance_id) {
        const matched = list.find((item) => item.ai_instance_id === currentAI.ai_instance_id)
        setCurrentAI(matched || null)
      }
    } catch (error) {
      console.error('Failed to refresh AI instances:', error)
    }
    closeAIInstanceEditor()
  }

  // Save 후 tools 목록 Refresh
  const handleToolSaved = async () => {
    try {
      invalidateToolDiscoveryCache()
      const { userTools } = await loadToolDiscoveryCached({ force: true })
      setTools(userTools as any)
    } catch (error) {
      console.error('Failed to refresh tools:', error)
    }
    closeToolBuilder()
  }

  const hasBlockingGlobalModalOpenValue = hasBlockingGlobalModalOpen({
    processorEditorOpen,
    exploreAIModalOpen,
    aiInstanceEditorOpen,
    connectorsModalOpen,
    userSettingsOpen,
    shortcutHelpOpen,
    chatSessionTraceInspectorOpen,
    aiCreatorModalOpen,
    nodeConfigModalOpen,
    toolBrowserOpen,
    filterBrowserOpen,
    toolBuilderOpen,
    processorBrowserOpen,
    galleryOpen,
    processorSkillBindingProcessorId: processorSkillBindingOpen ? 'open' : null,
  }, { includeAIInstanceEditorSurface })

  useLayoutEffect(() => {
    setBlockingSurfaceOpen?.(hasBlockingGlobalModalOpenValue)
    return () => setBlockingSurfaceOpen?.(false)
  }, [hasBlockingGlobalModalOpenValue, setBlockingSurfaceOpen])

  const hasGlobalSurfaceOpen = hasGlobalModalSurfaceOpen({
    processorEditorOpen,
    exploreAIModalOpen,
    aiInstanceEditorOpen,
    connectorsModalOpen,
    userSettingsOpen,
    shortcutHelpOpen,
    chatSessionTraceInspectorOpen,
    aiCreatorModalOpen,
    nodeConfigModalOpen,
    toolBrowserOpen,
    filterBrowserOpen,
    toolBuilderOpen,
    processorBrowserOpen,
    galleryOpen,
    processorSkillBindingProcessorId: processorSkillBindingOpen ? 'open' : null,
    chatFullOpen,
  }, {
    includeAIInstanceEditorSurface,
    includeChatFullSurface,
  })

  const closeTopmostBlockingSurface = React.useCallback(() => {
    if (processorSkillBindingOpen) return closeProcessorSkillBinding()
    if (galleryOpen) return closeGallery()
    if (processorBrowserOpen) return closeProcessorBrowser()
    if (toolBuilderOpen) return closeToolBuilder()
    if (filterBrowserOpen) return closeFilterBrowser()
    if (toolBrowserOpen) return closeToolBrowser()
    if (nodeConfigModalOpen) return closeNodeConfigModal()
    if (aiCreatorModalOpen) return closeAICreatorModal()
    if (chatSessionTraceInspectorOpen) return closeChatSessionTraceInspector()
    if (shortcutHelpOpen) return closeShortcutHelp()
    if (userSettingsOpen) return closeUserSettings()
    if (connectorsModalOpen) return closeConnectorsModal()
    if (includeAIInstanceEditorSurface && aiInstanceEditorOpen) return closeAIInstanceEditor()
    if (exploreAIModalOpen) return closeExploreAIModal()
    if (processorEditorOpen) return
  }, [
    aiCreatorModalOpen,
    aiInstanceEditorOpen,
    chatSessionTraceInspectorOpen,
    closeAICreatorModal,
    closeAIInstanceEditor,
    closeChatSessionTraceInspector,
    closeConnectorsModal,
    closeExploreAIModal,
    closeFilterBrowser,
    closeGallery,
    closeNodeConfigModal,
    closeProcessorBrowser,
    closeProcessorEditor,
    closeProcessorSkillBinding,
    closeShortcutHelp,
    closeToolBrowser,
    closeToolBuilder,
    closeUserSettings,
    connectorsModalOpen,
    exploreAIModalOpen,
    filterBrowserOpen,
    galleryOpen,
    includeAIInstanceEditorSurface,
    nodeConfigModalOpen,
    processorBrowserOpen,
    processorEditorOpen,
    processorSkillBindingOpen,
    shortcutHelpOpen,
    toolBrowserOpen,
    toolBuilderOpen,
    userSettingsOpen,
  ])

  useModalLifecycle({
    open: hasBlockingGlobalModalOpenValue,
    onEscape: hasBlockingGlobalModalOpenValue ? closeTopmostBlockingSurface : undefined,
    autoFocus: false,
  })

  const globalSurfaceOpeningKey = [
    processorEditorOpen && 'processor-editor',
    exploreAIModalOpen && 'explore-ai',
    includeAIInstanceEditorSurface && aiInstanceEditorOpen && 'ai-instance-editor',
    connectorsModalOpen && 'connectors',
    userSettingsOpen && 'user-settings',
    shortcutHelpOpen && 'shortcut-help',
    chatSessionTraceInspectorOpen && 'chat-session-trace-inspector',
    aiCreatorModalOpen && 'ai-creator',
    nodeConfigModalOpen && 'node-config',
    toolBrowserOpen && 'tool-browser',
    filterBrowserOpen && 'filter-browser',
    toolBuilderOpen && 'tool-builder',
    processorBrowserOpen && 'processor-browser',
    galleryOpen && 'gallery',
    processorSkillBindingOpen && 'processor-skill-binding',
    includeChatFullSurface && chatFullOpen && 'chat-full',
  ].filter(Boolean).join('|')

  if (!hasGlobalSurfaceOpen) return null

  return (
    <>
      <GlobalSurfaceOpeningFastPath activationKey={globalSurfaceOpeningKey} />
      {renderGlobalModalFamilies({
        includeChatFullSurface,
        includeAIInstanceEditorSurface,
        components: {
          ProcessorEditor,
          AIInstanceEditor,
          ToolBuilderModal,
          ConnectorsModal,
          UserSettingsModal,
          AICreatorModal,
          GalleryModal,
          ToolBrowser,
          FilterBrowser,
          ProcessorBrowserModal,
          ChatFull,
          ExploreAIModal,
          NodeConfigModal,
          ShortcutHelpOverlay,
          ChatSessionTraceInspectorModal,
        },
        state: {
          processorEditorOpen,
          editingProcessorId,

          editingProcessorConnectorProfileContext,
          closeProcessorEditor,
          aiInstanceEditorOpen,
          editingAIInstanceId,
          aiInstanceEditorInitialCategory,
          closeAIInstanceEditor,
          toolBuilderOpen,
          closeToolBuilder,
          chatFullOpen,
          closeChatFull,
          connectorsModalOpen,
          aiCreatorModalOpen,
          userSettingsOpen,
          shortcutHelpOpen,
          chatSessionTraceInspectorOpen,
          toolBrowserOpen,
          filterBrowserOpen,
          processorBrowserOpen,
          galleryOpen,
          exploreAIModalOpen,
          nodeConfigModalOpen,
          editingNodeId,
          editingNodeType,
          editingNodeConfig,
          closeNodeConfigModal,
          closeShortcutHelp,
        },
        callbacks: {
          handleProcessorSaved,
          handleAIInstanceSaved,
          handleToolSaved,
        },
      })}
      {processorSkillBindingOpen && (
        <Suspense
          fallback={(
            <div
              className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center"
              data-global-surface-fallback="processor-skill-binding"
              role="status"
              aria-label="Loading processor-skill-binding"
            >
              <div className="animate-spin h-7 w-7 rounded-full border-2 border-ide-accent border-t-transparent" />
            </div>
          )}
        >
          <ProcessorSkillQuickBinding />
        </Suspense>
      )}
    </>
  )
}
