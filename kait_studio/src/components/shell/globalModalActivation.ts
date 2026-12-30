export interface GlobalModalActivationState {
  processorEditorOpen?: boolean
  aiInstanceEditorOpen?: boolean
  toolBuilderOpen?: boolean
  chatFullOpen?: boolean
  connectorsModalOpen?: boolean
  aiCreatorModalOpen?: boolean
  userSettingsOpen?: boolean
  shortcutHelpOpen?: boolean
  chatSessionTraceInspectorOpen?: boolean
  toolBrowserOpen?: boolean
  filterBrowserOpen?: boolean
  processorBrowserOpen?: boolean
  galleryOpen?: boolean
  exploreAIModalOpen?: boolean
  nodeConfigModalOpen?: boolean
  processorSkillBindingProcessorId?: string | null
}

export interface GlobalModalActivationOptions {
  includeChatFullSurface?: boolean
  includeAIInstanceEditorSurface?: boolean
}

export function hasBlockingGlobalModalOpen(
  state: GlobalModalActivationState,
  options: GlobalModalActivationOptions = {},
): boolean {
  const {
    includeAIInstanceEditorSurface = true,
  } = options

  return Boolean(
    state.processorEditorOpen
    || state.exploreAIModalOpen
    || (includeAIInstanceEditorSurface && state.aiInstanceEditorOpen)
    || state.connectorsModalOpen
    || state.userSettingsOpen
    || state.shortcutHelpOpen
    || state.chatSessionTraceInspectorOpen
    || state.aiCreatorModalOpen
    || state.nodeConfigModalOpen
    || state.toolBrowserOpen
    || state.filterBrowserOpen
    || state.toolBuilderOpen
    || state.processorBrowserOpen
    || state.galleryOpen
    || state.processorSkillBindingProcessorId
  )
}

export function hasGlobalModalSurfaceOpen(
  state: GlobalModalActivationState,
  options: GlobalModalActivationOptions = {},
): boolean {
  const {
    includeChatFullSurface = true,
  } = options

  return hasBlockingGlobalModalOpen(state, options)
    || Boolean(includeChatFullSurface && state.chatFullOpen)
}
