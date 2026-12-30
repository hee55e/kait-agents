import { Suspense, type ComponentType, type ReactElement, type ReactNode } from 'react'

import { isElectronRuntime } from '../../../utils/platform'

import type { ConnectorProfileUseSiteContext } from '../../../stores/uiStore'

interface ProcessorSaveResult {
  processor_id?: string
  name?: string
  processor_type?: string
}

interface ModalComponents {
  ProcessorEditor: ComponentType<any>
  AIInstanceEditor: ComponentType<any>
  ToolBuilderModal: ComponentType<any>
  ConnectorsModal: ComponentType<any>
  UserSettingsModal: ComponentType<any>
  AICreatorModal: ComponentType<any>
  GalleryModal: ComponentType<any>
  ToolBrowser: ComponentType<any>
  FilterBrowser: ComponentType<any>
  ProcessorBrowserModal: ComponentType<any>
  ChatFull: ComponentType<any>
  ExploreAIModal: ComponentType<any>
  NodeConfigModal: ComponentType<any>
  ShortcutHelpOverlay: ComponentType<any>
  ChatSessionTraceInspectorModal: ComponentType<any>
}

interface ModalState {
  processorEditorOpen: boolean
  editingProcessorId: string | null

  editingProcessorConnectorProfileContext: ConnectorProfileUseSiteContext | null
  closeProcessorEditor: () => void
  aiInstanceEditorOpen: boolean
  editingAIInstanceId: string | null
  aiInstanceEditorInitialCategory: string | null
  closeAIInstanceEditor: () => void
  toolBuilderOpen: boolean
  closeToolBuilder: () => void
  chatFullOpen: boolean
  closeChatFull: () => void
  connectorsModalOpen: boolean
  aiCreatorModalOpen: boolean
  userSettingsOpen: boolean
  shortcutHelpOpen: boolean
  chatSessionTraceInspectorOpen: boolean
  toolBrowserOpen: boolean
  filterBrowserOpen: boolean
  processorBrowserOpen: boolean
  galleryOpen: boolean
  exploreAIModalOpen: boolean
  nodeConfigModalOpen: boolean
  editingNodeId: string | null
  editingNodeType: string | null
  editingNodeConfig: Record<string, unknown> | null
  closeNodeConfigModal: () => void
  closeShortcutHelp: () => void
}

interface ModalCallbacks {
  handleProcessorSaved: (result: ProcessorSaveResult) => Promise<void>
  handleAIInstanceSaved: () => Promise<void>
  handleToolSaved: () => Promise<void>
}

interface GlobalModalSurfaceProps {
  surface: string
  children: ReactNode
}

function GlobalModalSurface({ surface, children }: GlobalModalSurfaceProps): ReactElement {
  return (
    <Suspense fallback={<GlobalModalSurfaceFallback surface={surface} />}>
      {children}
    </Suspense>
  )
}

function GlobalModalSurfaceFallback({ surface }: { surface: string }): ReactElement {
  return (
    <div
      className="fixed inset-0 z-50 bg-black/40 flex items-center justify-center"
      data-global-surface-fallback={surface}
      role="status"
      aria-label={`Loading ${surface}`}
    >
      <div className="animate-spin h-7 w-7 rounded-full border-2 border-ide-accent border-t-transparent" />
    </div>
  )
}

function pushSurface(elements: ReactElement[], surface: string, element: ReactElement): void {
  elements.push(
    <GlobalModalSurface key={surface} surface={surface}>
      {element}
    </GlobalModalSurface>
  )
}

export function renderGlobalModalFamilies(params: {
  includeChatFullSurface?: boolean
  includeAIInstanceEditorSurface?: boolean
  components: ModalComponents
  state: ModalState
  callbacks: ModalCallbacks
}): ReactElement[] {
  const { components, state, callbacks } = params
  const elements: ReactElement[] = []

  if (state.processorEditorOpen) {
    pushSurface(
      elements,
      'processor-editor',
      <components.ProcessorEditor
        processorId={state.editingProcessorId}

        connectorProfileUseSiteContext={state.editingProcessorConnectorProfileContext}
        onClose={state.closeProcessorEditor}
        onSave={callbacks.handleProcessorSaved}
      />
    )
  }

  if (state.exploreAIModalOpen) {
    pushSurface(elements, 'explore-ai', <components.ExploreAIModal />)
  }

  if (params.includeAIInstanceEditorSurface !== false && state.aiInstanceEditorOpen) {
    pushSurface(
      elements,
      'ai-instance-editor',
      <components.AIInstanceEditor
        aiInstanceId={state.editingAIInstanceId}
        initialCategory={state.aiInstanceEditorInitialCategory}
        onClose={state.closeAIInstanceEditor}
        onSave={callbacks.handleAIInstanceSaved}
      />
    )
  }

  if (state.connectorsModalOpen) {
    pushSurface(elements, 'connectors', <components.ConnectorsModal />)
  }

  if (state.userSettingsOpen) {
    pushSurface(elements, 'user-settings', <components.UserSettingsModal />)
  }

  if (state.shortcutHelpOpen) {
    pushSurface(
      elements,
      'shortcut-help',
      <components.ShortcutHelpOverlay
        open={state.shortcutHelpOpen}
        onClose={state.closeShortcutHelp}
      />
    )
  }

  if (state.chatSessionTraceInspectorOpen) {
    pushSurface(elements, 'chat-session-trace-inspector', <components.ChatSessionTraceInspectorModal />)
  }

  if (state.aiCreatorModalOpen) {
    pushSurface(elements, 'ai-creator', <components.AICreatorModal />)
  }

  if (state.nodeConfigModalOpen && state.editingNodeId && state.editingNodeType) {
    pushSurface(
      elements,
      'node-config',
      <components.NodeConfigModal
        isOpen
        onClose={state.closeNodeConfigModal}
        nodeId={state.editingNodeId}
        nodeType={state.editingNodeType}
        initialConfig={state.editingNodeConfig || {}}
      />
    )
  }

  if (state.toolBrowserOpen) {
    pushSurface(elements, 'tool-browser', <components.ToolBrowser />)
  }

  if (state.filterBrowserOpen) {
    pushSurface(elements, 'filter-browser', <components.FilterBrowser />)
  }

  if (state.toolBuilderOpen) {
    pushSurface(
      elements,
      'tool-builder',
      <components.ToolBuilderModal onSave={callbacks.handleToolSaved} />
    )
  }

  if (state.processorBrowserOpen) {
    pushSurface(elements, 'processor-browser', <components.ProcessorBrowserModal />)
  }

  if (state.galleryOpen) {
    pushSurface(elements, 'gallery', <components.GalleryModal />)
  }

  if (params.includeChatFullSurface !== false && state.chatFullOpen) {
    // Keep the fullscreen chat surface above the shell chrome but below blocking modal layers
    // so node/processor editors opened from the viewport remain visible and editable.
    pushSurface(
      elements,
      'chat-full',
      <div
        className="fixed inset-x-0 bottom-0 bg-ide-bg overflow-hidden"
        style={{
          top: isElectronRuntime() ? 'var(--titlebar-height)' : 0,
          zIndex: 88,
        }}
        data-global-surface="chat-full"
      >
        <components.ChatFull
          onClose={state.closeChatFull}
          viewportOwnership="external-global"
        />
      </div>
    )
  }

  return elements
}
