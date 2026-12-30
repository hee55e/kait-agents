/**
 * UI Store - UI 상태 관리 (패널 토글, 에디터 모달 등)
 */
import { applyAmbientLightingToRoot, readInitialAmbientLighting, sanitizeAmbientLighting, persistAmbientLighting, type AmbientLightingSettings } from '../theme/ambientLightingContract'
import type { StateCreator } from 'zustand'
import { isElectronRuntime } from '../utils/platform'
import {
  applyFontToRoot,
  applyTextureToRoot,
  applyEffectToRoot,
  applyThemePreferenceToRoot,
  applyThemeToRoot,
  persistCustomFontFamily,
  persistFont,
  persistFontSizePx,
  persistBackgroundType,
  persistBackgroundUrl,
  persistBackgroundOpacity,
  persistBackgroundBrightness,
  persistBackgroundBlur,
  persistTexture,
  persistEffect,
  persistThemePreference,
  readInitialCustomFontFamily,
  readInitialFont,
  readInitialFontSizePx,
  readInitialTexture,
  readInitialEffect,
  readInitialThemePreference,
  resolveThemePreference,
  readInitialBackgroundType,
  readInitialBackgroundUrl,
  readInitialBackgroundOpacity,
  readInitialBackgroundBrightness,
  readInitialBackgroundBlur,
  sanitizeCustomFontFamily,
  sanitizeFontSizePx,
  applyBackgroundToRoot,
  type FontMode,
  type TextureMode,
  type EffectMode,
  type ThemeMode,
  type ThemePreference,
  type BackgroundType,
} from '../theme/themeContract'
import {
  applyColorStyleToRoot,
  readInitialColorStyleSlots,
  persistColorStyleSlots,
  type ColorStyleSlots,
  type ColorStyleMode,
} from '../theme/colorStyleContract'
import { applyColorStyleGradientSettingsToRoot } from '../theme/colorStyleGradientContract'
import { applyTextureDetailContractToRoot } from '../theme/textureDetailRuntime'
import {
  applyResolvedDiffAppearanceToRoot,
  buildDiffAppearanceFromControls,
  buildThemeDefaultDiffAppearance,
  deriveDiffAppearanceControlState,
  persistDiffAppearance,
  readInitialDiffAppearance,
  resolveDiffAppearanceSettings,
  type DiffAppearanceControlState,
  type DiffAppearanceMode,
  type DiffAppearanceSettings,
  type ResolvedDiffAppearance,
} from '../theme/diffAppearanceContract'
import {
  getNextSemanticIconGlyph,
  resolveSemanticIconGlyph,
  sanitizeIconOverrideMap,
  type IconGlyphId,
  type IconOverrideMap,
  type IconSemanticId,
} from '../icons/semanticIcons'
import {
  closeAllMiniChatWindows as closeAllMiniChatWindowsExternal,
  closeMiniChatWindow as closeMiniChatWindowExternal,
  openMiniChatWindow as openMiniChatWindowExternal,
  type OpenMiniChatWindowResult,
} from '../services/miniChatWindowBridge'
import { startWorkspaceInteractionFastPath } from '../utils/workspaceInteractionFastPath'
import {
  prefetchAIInstanceCatalogCached,
  prefetchAIInstancesCached,
} from '../resources/aiCatalogResource'
import { prefetchConnectorListCached } from '../resources/connectorListResource'
import { prefetchProcessorsCached } from '../resources/processorDiscoveryResource'
import { prefetchAvailableSkillsCached } from '../resources/skillDiscoveryResource'
import { prefetchToolDiscoveryCached } from '../resources/toolDiscoveryResource'

import type { ViewportImmersiveTarget } from '../components/viewport/viewportPresentation'
import { areViewportImmersiveTargetsEqual } from '../components/viewport/viewportPresentation'

// ============================================
// Types
// ============================================


export type Theme = ThemeMode

export type ThemePreferenceMode = ThemePreference

export type Texture = TextureMode

export type Effect = EffectMode

export type ColorStyle = ColorStyleMode

export type Font = FontMode

export type EdgeStyleType = 'bezier' | 'smoothstep'

export type GraphVisualizationMode = 'workflow' | 'signalflow' | 'cascade'

export type SidebarView = 'ai' | 'aiSessions' | 'files' | 'search' | 'plugins' | 'skillsBoard'

export type ToolBrowserMode = 'browse' | 'select'

export type ConnectorsModalMode = 'manage' | 'processor_tool_binding'

export type ConnectorsModalProcessorToolBindingCallback = ((selectedTools: string[], presetDraft?: import('../components/connectors/shared/connectorPresetDraft').ConnectorPresetSnapshot) => void | Promise<void>) | null

export interface OpenConnectorsModalOptions {
  mode?: ConnectorsModalMode
  processorId?: string | null
  processorName?: string | null
  callback?: ConnectorsModalProcessorToolBindingCallback
  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
  presetDraft?: import('../components/connectors/shared/connectorPresetDraft').ConnectorPresetSnapshot | null
}


export interface ConnectorProfileUseSiteContext {
  aiInstanceId: string
  processorId: string
  nodeId?: string | null
}

export interface OpenProcessorEditorOptions {
  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
}

export type FilterBrowserMode = 'browse' | 'select'

export type ToolBrowserCallback = ((selectedTools: string[]) => void) | null

export type FilterBrowserCallback = ((
  selectedFilterIds: string[],
  filterConfigs: Record<string, unknown>,
  selectedTools?: string[]
) => void) | null


export type ChatPanelDock = 'left' | 'right'

export type WorkspaceLayoutMode = 'dock' | 'canvas'

export type ActivityBarVisibilityMode = 'pinned' | 'auto-hide' | 'hidden'

export type ProcessorBrowserMode = 'browse' | 'select'

export interface ProcessorBrowserSelection {
  processor_id?: string
  name?: string
  processor_type?: string
}

export type ProcessorBrowserCallback = ((selectedProcessors: ProcessorBrowserSelection[]) => void) | null

export type UserSettingsInitialTab = 'profile' | 'providers' | 'auxiliary' | 'env' | 'executor' | 'voice' | 'segments' | 'appearance' | 'performance' | 'display'


export interface NodeConfig {
  [key: string]: unknown
}

export interface CanvasChatOpenRequest {
  requestId: number
  aiInstanceId?: string
  aiName?: string
  sessionId?: string | null
  sessionKey?: string | null
  source?: 'activity_subscription' | 'canvas_explorer' | 'canvas_toolbar' | 'external'
}

export interface CanvasSidebarOpenRequest {
  requestId: number
  view: SidebarView
  source?: 'activity_bar' | 'external'
}

export interface TriggerPanelOpenRequest {
  requestId: number
  triggerId?: string
  mode?: 'view' | 'edit'
  source?: 'tool_call_segment' | 'header' | 'external'
}


export interface UIState {
  reasoningKoreanTranslation: boolean
  theme: Theme
  themePreference: ThemePreferenceMode
  texture: Texture
  effect: Effect
  colorStyle: ColorStyle
  colorStyleSlots: ColorStyleSlots
  diffAppearance: DiffAppearanceSettings
  font: Font
  customFontFamily: string
  fontSizePx: number
  ambientLighting: AmbientLightingSettings
  setAmbientLighting: (patch: Partial<AmbientLightingSettings>) => void
  backgroundType: BackgroundType
  backgroundUrl: string
  backgroundOpacity: number
  backgroundBrightness: number
  backgroundBlur: number
  iconOverrides: IconOverrideMap
  edgeStyle: EdgeStyleType
  graphVisualizationMode: GraphVisualizationMode
  sidebarOpen: boolean
  activityBarVisibilityMode: ActivityBarVisibilityMode
  propertiesPanelOpen: boolean
  propertiesAutoFollowSelectionEnabled: boolean
  chatPanelOpen: boolean
  triggerPanelOpen: boolean
  triggerPanelOpenRequest: TriggerPanelOpenRequest | null
  debugPanelOpen: boolean
  mcpPanelOpen: boolean
  miniChatWindowIds: string[]
  chatFullOpen: boolean
  chatPanelDock: ChatPanelDock
  workspaceLayoutMode: WorkspaceLayoutMode
  canvasChatOpenRequest: CanvasChatOpenRequest | null
  canvasSidebarOpenRequest: CanvasSidebarOpenRequest | null
  panelLayoutMode: 'tabs' | 'split'
  viewportPanelOpen: boolean
  viewportFullscreen: boolean

  viewportImmersiveTarget: ViewportImmersiveTarget | null
  headerAdvancedControlsExpanded: boolean
  activeSidebarView: SidebarView
  processorEditorOpen: boolean
  editingProcessorId: string | null

  editingProcessorConnectorProfileContext: ConnectorProfileUseSiteContext | null
  aiInstanceEditorOpen: boolean
  editingAIInstanceId: string | null
  aiInstanceEditorInitialCategory: string | null
  miniAIProfileSheetOpen: boolean
  miniEditingAIInstanceId: string | null
  toolBuilderOpen: boolean
  editingToolId: string | null
  connectorsModalOpen: boolean
  connectorsModalMode: ConnectorsModalMode
  connectorsModalProcessorId: string | null
  connectorsModalProcessorName: string | null
  connectorsModalPresetDraft: import('../components/connectors/shared/connectorPresetDraft').ConnectorPresetSnapshot | null
  connectorsModalConnectorProfileContext: ConnectorProfileUseSiteContext | null
  connectorsModalProcessorToolBindingCallback: ConnectorsModalProcessorToolBindingCallback
  /** Standalone skill quick-binding modal (opened from the processor node). */
  processorSkillBindingProcessorId: string | null
  aiCreatorModalOpen: boolean
  userSettingsOpen: boolean
  userSettingsInitialTab: UserSettingsInitialTab | null
  /** True while the settings modal was opened from onboarding signup (hides the reopen-setup link). */
  userSettingsInSignup: boolean
  shortcutHelpOpen: boolean
  chatSessionTraceInspectorOpen: boolean
  galleryOpen: boolean
  processorBrowserOpen: boolean
  processorBrowserMode: ProcessorBrowserMode
  processorBrowserCallback: ProcessorBrowserCallback
  nodeConfigModalOpen: boolean
  editingNodeId: string | null
  editingNodeType: string | null
  editingNodeConfig: NodeConfig | null
  toolBrowserOpen: boolean
  toolBrowserMode: ToolBrowserMode
  toolBrowserCallback: ToolBrowserCallback
  filterBrowserOpen: boolean
  filterBrowserMode: FilterBrowserMode
  filterBrowserCallback: FilterBrowserCallback
  filterBrowserProcessorId: string | null
  exploreAIModalOpen: boolean
}

export interface UIActions {
  setReasoningKoreanTranslation: (enabled: boolean) => void
  setThemePreference: (preference: ThemePreferenceMode) => void
  setTheme: (theme: Theme) => void
  toggleTheme: () => void
  setTexture: (texture: Texture) => void
  setEffect: (effect: Effect) => void
  setColorStyle: (colorStyle: ColorStyle) => void
  setColorStyleForTheme: (theme: Theme, colorStyle: ColorStyle) => void
  setDiffAppearanceMode: (mode: DiffAppearanceMode) => void
  setDiffAppearanceInsertedBaseColor: (color: string) => void
  setDiffAppearanceRemovedBaseColor: (color: string) => void
  setDiffAppearanceTextHighlightIntensity: (intensity: number) => void
  setDiffAppearanceLineHighlightIntensity: (intensity: number) => void
  setDiffAppearanceGutterTintIntensity: (intensity: number) => void
  setDiffAppearanceUnchangedRegionTintIntensity: (intensity: number) => void
  setDiffAppearanceHighContrast: (enabled: boolean) => void
  setDiffAppearanceAutoContrastText: (enabled: boolean) => void
  setFont: (font: Font) => void
  setCustomFontFamily: (fontFamily: string) => void
  setFontSizePx: (fontSizePx: number) => void
  setBackgroundType: (type: BackgroundType) => void
  setBackgroundUrl: (url: string) => void
  setBackgroundOpacity: (opacity: number) => void
  setBackgroundBrightness: (brightness: number) => void
  setBackgroundBlur: (blur: number) => void
  setIconOverride: (semanticId: IconSemanticId, glyphId: IconGlyphId | null) => void
  clearIconOverride: (semanticId: IconSemanticId) => void
  resetIconOverrides: () => void
  cycleIconOverride: (semanticId: IconSemanticId) => void
  setEdgeStyle: (style: EdgeStyleType) => void
  toggleEdgeStyle: () => void
  setGraphVisualizationMode: (mode: GraphVisualizationMode) => void
  toggleGraphVisualizationMode: () => void
  setActiveSidebarView: (view: SidebarView, options?: { source?: 'activity_bar' | 'external' }) => void
  toggleSidebar: () => void
  setActivityBarVisibilityMode: (mode: ActivityBarVisibilityMode) => void
  toggleActivityBarVisibility: () => void
  setPropertiesPanelOpen: (open: boolean) => void
  openPropertiesPanel: () => void
  closePropertiesPanel: () => void
  togglePropertiesPanel: () => void
  setPropertiesAutoFollowSelectionEnabled: (enabled: boolean) => void
  togglePropertiesAutoFollowSelection: () => void
  toggleChatPanel: () => void
  openChatPanel: () => void
  toggleTriggerPanel: () => void
  openTriggerPanel: (payload?: Omit<TriggerPanelOpenRequest, 'requestId'>) => void
  clearTriggerPanelOpenRequest: (requestId?: number) => void
  toggleDebugPanel: () => void
  toggleMCPPanel: () => void
  openMiniChatWindow: () => Promise<OpenMiniChatWindowResult>
  registerMiniChatWindow: (windowId: string) => void
  unregisterMiniChatWindow: (windowId: string) => void
  replaceMiniChatWindowIds: (windowIds: string[]) => void
  clearMiniChatWindows: () => void
  closeMiniChatWindow: (windowId: string) => void
  closeAllMiniChatWindows: () => void
  openChatFull: () => void
  closeChatFull: () => void
  openChatSessionTraceInspector: () => void
  closeChatSessionTraceInspector: () => void
  setChatPanelDock: (dock: ChatPanelDock) => void
  toggleChatPanelDock: () => void
  setWorkspaceLayoutMode: (mode: WorkspaceLayoutMode) => void
  toggleWorkspaceLayoutMode: () => void
  requestCanvasChatOpen: (payload: Omit<CanvasChatOpenRequest, 'requestId'>) => void
  requestCanvasSidebarOpen: (payload: Omit<CanvasSidebarOpenRequest, 'requestId'>) => void
  setPanelLayoutMode: (mode: 'tabs' | 'split') => void
  togglePanelLayoutMode: () => void
  openViewportPanel: () => void
  openViewportFullscreen: () => void
  closeViewportFullscreen: () => void
  toggleViewportFullscreen: () => void

  enterViewportImmersive: (target: ViewportImmersiveTarget) => void
  exitViewportImmersive: () => void
  toggleViewportImmersive: (target: ViewportImmersiveTarget) => void
  toggleViewportPanel: () => void
  setHeaderAdvancedControlsExpanded: (expanded: boolean) => void
  toggleHeaderAdvancedControls: () => void
  openProcessorEditor: (processorId?: string | null, options?: OpenProcessorEditorOptions) => void
  closeProcessorEditor: () => void
  openAIInstanceEditor: (
    aiInstanceId?: string | null,
    options?: { initialCategory?: string | null }
  ) => void
  closeAIInstanceEditor: () => void
  openMiniAIProfileSheet: (aiInstanceId?: string | null) => void
  closeMiniAIProfileSheet: () => void
  openToolBuilder: (toolId?: string | null) => void
  closeToolBuilder: () => void
  openConnectorsModal: (options?: OpenConnectorsModalOptions) => void
  closeConnectorsModal: () => void
  openProcessorSkillBinding: (processorId: string) => void
  closeProcessorSkillBinding: () => void
  openAICreatorModal: () => void
  closeAICreatorModal: () => void
  openUserSettings: (options?: { initialTab?: UserSettingsInitialTab | null; inSignup?: boolean }) => void
  closeUserSettings: () => void
  clearUserSettingsInitialTab: () => void
  openShortcutHelp: () => void
  closeShortcutHelp: () => void
  openGallery: () => void
  closeGallery: () => void
  openProcessorBrowser: (mode?: ProcessorBrowserMode, callback?: ProcessorBrowserCallback) => void
  closeProcessorBrowser: () => void
  completeProcessorBrowserSelection: (selectedProcessors: ProcessorBrowserSelection[]) => void
  openNodeConfigModal: (nodeId: string, nodeType: string, config: NodeConfig | null) => void
  closeNodeConfigModal: () => void
  openToolBrowser: (mode?: ToolBrowserMode, callback?: ToolBrowserCallback) => void
  closeToolBrowser: () => void
  completeToolBrowserSelection: (selectedTools: string[]) => void
  openFilterBrowser: (mode?: FilterBrowserMode, callback?: FilterBrowserCallback, processorId?: string | null) => void
  closeFilterBrowser: () => void
  completeFilterBrowserSelection: (
    selectedFilterIds: string[],
    filterConfigs: Record<string, unknown>,
    selectedTools?: string[]
  ) => void
  openExploreAIModal: () => void
  closeExploreAIModal: () => void
}

export type UIStore = UIState & UIActions

export type ExtendedStore = UIStore & {
  updateAllEdgesRenderType?: (style: EdgeStyleType) => void
}

type UIPanelPersistenceState = Pick<
  UIState,
  | 'iconOverrides'
  | 'sidebarOpen'
  | 'activityBarVisibilityMode'
  | 'propertiesPanelOpen'
  | 'propertiesAutoFollowSelectionEnabled'
  | 'chatPanelOpen'
  | 'triggerPanelOpen'
  | 'debugPanelOpen'
  | 'mcpPanelOpen'
  | 'viewportPanelOpen'
  | 'headerAdvancedControlsExpanded'
  | 'workspaceLayoutMode'
  | 'panelLayoutMode'
  | 'activeSidebarView'
>

type UIPanelPersistenceDocument = Omit<UIPanelPersistenceState, 'headerAdvancedControlsExpanded'> & {
  headerAdvancedControlsExpanded?: boolean
  headerAdvancedControlsDesktopExpanded?: boolean
}

const UI_PANEL_PERSISTENCE_STORAGE_KEY = 'kait-ui-panel-state'

const DEFAULT_UI_PANEL_PERSISTENCE_STATE: UIPanelPersistenceState = {
  iconOverrides: {},
  sidebarOpen: true,
  activityBarVisibilityMode: 'pinned',
  propertiesPanelOpen: false,
  propertiesAutoFollowSelectionEnabled: true,
  chatPanelOpen: true,
  triggerPanelOpen: false,
  debugPanelOpen: false,
  mcpPanelOpen: false,
  viewportPanelOpen: true,
  headerAdvancedControlsExpanded: true,
  workspaceLayoutMode: 'dock',
  panelLayoutMode: 'split',
  activeSidebarView: 'ai',
}

const getRuntimeDefaultUIPanelPersistenceState = (): UIPanelPersistenceState => ({
  ...DEFAULT_UI_PANEL_PERSISTENCE_STATE,
  headerAdvancedControlsExpanded: !isElectronRuntime(),
})

let uiPanelPersistenceRawCache: string | null | undefined
let uiPanelPersistenceStateCache: UIPanelPersistenceState | null = null

const isSidebarView = (value: unknown): value is SidebarView => (
  value === 'ai' || value === 'aiSessions' || value === 'files' || value === 'search' || value === 'plugins' || value === 'skillsBoard'
)

const isPanelLayoutMode = (value: unknown): value is UIState['panelLayoutMode'] => (
  value === 'tabs' || value === 'split'
)

const isWorkspaceLayoutMode = (value: unknown): value is WorkspaceLayoutMode => (
  value === 'dock' || value === 'canvas'
)

const isActivityBarVisibilityMode = (value: unknown): value is ActivityBarVisibilityMode => (
  value === 'pinned' || value === 'auto-hide' || value === 'hidden'
)

const cloneUIPanelPersistenceState = (
  state: UIPanelPersistenceState,
): UIPanelPersistenceState => ({
  ...state,
  iconOverrides: { ...state.iconOverrides },
})

const cacheUIPanelPersistenceState = (
  state: UIPanelPersistenceState,
  raw: string | null,
): UIPanelPersistenceState => {
  const snapshot = cloneUIPanelPersistenceState(state)
  uiPanelPersistenceStateCache = snapshot
  uiPanelPersistenceRawCache = raw
  return cloneUIPanelPersistenceState(snapshot)
}

const getInitialUIPanelPersistenceState = (): UIPanelPersistenceState => {
  const runtimeDefaults = getRuntimeDefaultUIPanelPersistenceState()
  if (typeof window === 'undefined') {
    return cloneUIPanelPersistenceState(runtimeDefaults)
  }

  try {
    const raw = localStorage.getItem(UI_PANEL_PERSISTENCE_STORAGE_KEY)
    if (!raw) {
      return cacheUIPanelPersistenceState(runtimeDefaults, null)
    }

    if (uiPanelPersistenceRawCache === raw && uiPanelPersistenceStateCache) {
      return cloneUIPanelPersistenceState(uiPanelPersistenceStateCache)
    }

    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return cacheUIPanelPersistenceState(runtimeDefaults, null)
    }

    const source = parsed as Record<string, unknown>
    return cacheUIPanelPersistenceState({
      iconOverrides: sanitizeIconOverrideMap(source.iconOverrides),
      sidebarOpen: typeof source.sidebarOpen === 'boolean' ? source.sidebarOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.sidebarOpen,
      activityBarVisibilityMode: isActivityBarVisibilityMode(source.activityBarVisibilityMode)
        ? source.activityBarVisibilityMode
        : DEFAULT_UI_PANEL_PERSISTENCE_STATE.activityBarVisibilityMode,
      propertiesPanelOpen: typeof source.propertiesPanelOpen === 'boolean' ? source.propertiesPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.propertiesPanelOpen,
      propertiesAutoFollowSelectionEnabled: typeof source.propertiesAutoFollowSelectionEnabled === 'boolean'
        ? source.propertiesAutoFollowSelectionEnabled
        : DEFAULT_UI_PANEL_PERSISTENCE_STATE.propertiesAutoFollowSelectionEnabled,
      chatPanelOpen: typeof source.chatPanelOpen === 'boolean' ? source.chatPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.chatPanelOpen,
      triggerPanelOpen: typeof source.triggerPanelOpen === 'boolean' ? source.triggerPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.triggerPanelOpen,
      debugPanelOpen: typeof source.debugPanelOpen === 'boolean' ? source.debugPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.debugPanelOpen,
      mcpPanelOpen: typeof source.mcpPanelOpen === 'boolean' ? source.mcpPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.mcpPanelOpen,
      viewportPanelOpen: typeof source.viewportPanelOpen === 'boolean' ? source.viewportPanelOpen : DEFAULT_UI_PANEL_PERSISTENCE_STATE.viewportPanelOpen,
      headerAdvancedControlsExpanded: isElectronRuntime()
        ? (typeof source.headerAdvancedControlsDesktopExpanded === 'boolean'
            ? source.headerAdvancedControlsDesktopExpanded
            : false)
        : (typeof source.headerAdvancedControlsExpanded === 'boolean'
            ? source.headerAdvancedControlsExpanded
            : DEFAULT_UI_PANEL_PERSISTENCE_STATE.headerAdvancedControlsExpanded),
      workspaceLayoutMode: isWorkspaceLayoutMode(source.workspaceLayoutMode)
        ? source.workspaceLayoutMode
        : DEFAULT_UI_PANEL_PERSISTENCE_STATE.workspaceLayoutMode,
      panelLayoutMode: isPanelLayoutMode(source.panelLayoutMode) ? source.panelLayoutMode : DEFAULT_UI_PANEL_PERSISTENCE_STATE.panelLayoutMode,
      activeSidebarView: isSidebarView(source.activeSidebarView) ? source.activeSidebarView : DEFAULT_UI_PANEL_PERSISTENCE_STATE.activeSidebarView,
    }, raw)
  } catch {
    return cacheUIPanelPersistenceState(runtimeDefaults, null)
  }
}

const persistUIPanelPersistencePatch = (patch: Partial<UIPanelPersistenceDocument>): void => {
  if (typeof window === 'undefined') return

  try {
    const current = uiPanelPersistenceStateCache ?? getInitialUIPanelPersistenceState()
    const persisted = (() => {
      try {
        const raw = localStorage.getItem(UI_PANEL_PERSISTENCE_STORAGE_KEY)
        const parsed = raw ? JSON.parse(raw) : null
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
          ? parsed as Partial<UIPanelPersistenceDocument>
          : {}
      } catch {
        return {}
      }
    })()
    const next = { ...current, ...persisted, ...patch } as UIPanelPersistenceDocument
    if (
      isElectronRuntime()
      && typeof persisted.headerAdvancedControlsExpanded !== 'boolean'
      && typeof patch.headerAdvancedControlsExpanded !== 'boolean'
    ) {
      delete next.headerAdvancedControlsExpanded
    }
    const raw = JSON.stringify(next)
    const resolvedCacheState: UIPanelPersistenceState = {
      ...next,
      headerAdvancedControlsExpanded: typeof patch.headerAdvancedControlsDesktopExpanded === 'boolean'
        ? patch.headerAdvancedControlsDesktopExpanded
        : (typeof next.headerAdvancedControlsExpanded === 'boolean'
            ? next.headerAdvancedControlsExpanded
            : current.headerAdvancedControlsExpanded),
    }
    cacheUIPanelPersistenceState(resolvedCacheState, raw)
    localStorage.setItem(UI_PANEL_PERSISTENCE_STORAGE_KEY, raw)
  } catch {
    // no-op: localStorage 접근 불가 환경(privacy mode 등)
  }
}

// 테마 preference는 저장 authority이며 theme는 소비자용 resolved light/dark 값이다.
const getInitialThemePreference = (): ThemePreferenceMode => {
  return readInitialThemePreference()
}

// 텍스처 Reset
const getInitialTexture = (): Texture => {
  return readInitialTexture()
}

const getInitialEffect = (): Effect => {
  return readInitialEffect()
}

const getInitialColorStyleSlots = (theme: Theme, texture: Texture): ColorStyleSlots => {
  return readInitialColorStyleSlots({ theme, texture })
}

const getInitialDiffAppearance = (theme: Theme, colorStyle: ColorStyle): DiffAppearanceSettings => {
  return readInitialDiffAppearance({
    theme,
    colorStyle,
    root: typeof document !== 'undefined' ? document.documentElement : null,
  })
}

// 폰트 Reset
const getInitialFont = (): Font => {
  return readInitialFont()
}

const getInitialCustomFontFamily = (): string => {
  return readInitialCustomFontFamily()
}

const getInitialFontSizePx = (): number => {
  return readInitialFontSizePx()
}

const getInitialBackgroundType = (): BackgroundType => {
  return readInitialBackgroundType()
}

const getInitialBackgroundUrl = (): string => {
  return readInitialBackgroundUrl()
}

const getInitialBackgroundOpacity = (): number => {
  return readInitialBackgroundOpacity()
}

const getInitialBackgroundBrightness = (): number => {
  return readInitialBackgroundBrightness()
}

const getInitialBackgroundBlur = (): number => {
  return readInitialBackgroundBlur()
}

// 엣지 스타일 Reset (localStorage에서 읽기)
const getInitialEdgeStyle = (): EdgeStyleType => {
  if (typeof window === 'undefined') return 'bezier'
  const stored = localStorage.getItem('kait-edge-style')
  return stored === 'smoothstep' ? 'smoothstep' : 'bezier'
}

const isGraphVisualizationMode = (value: unknown): value is GraphVisualizationMode => (
  value === 'workflow' || value === 'signalflow' || value === 'cascade'
)

const getInitialGraphVisualizationMode = (): GraphVisualizationMode => {
  if (typeof window === 'undefined') return 'workflow'
  const stored = localStorage.getItem('kait-graph-viz-mode')
  return isGraphVisualizationMode(stored) ? stored : 'workflow'
}

const getInitialChatPanelDock = (): ChatPanelDock => {
  if (typeof window === 'undefined') return 'right'
  const stored = localStorage.getItem('kait-chat-panel-dock')
  return stored === 'left' ? 'left' : 'right'
}

const SYSTEM_THEME_MEDIA_QUERY = '(prefers-color-scheme: light)'

let systemThemeMediaQuery: MediaQueryList | null = null
let systemThemeMediaQueryListener: ((event: MediaQueryListEvent) => void) | null = null
let themeSwitchRaf: number | null = null
let themeSwitchCleanupRaf: number | null = null
let colorStyleApplyRaf: number | null = null
let diffAppearanceApplyRaf: number | null = null
let pendingColorStyleApply: ColorStyle | null = null
let pendingColorStylePostApply: (() => void) | null = null
let pendingResolvedDiffAppearance: ResolvedDiffAppearance | null = null

const clearSystemThemeListener = (): void => {
  if (systemThemeMediaQuery && systemThemeMediaQueryListener) {
    if (typeof systemThemeMediaQuery.removeEventListener === 'function') {
      systemThemeMediaQuery.removeEventListener('change', systemThemeMediaQueryListener)
    } else {
      systemThemeMediaQuery.removeListener(systemThemeMediaQueryListener)
    }
  }
  systemThemeMediaQuery = null
  systemThemeMediaQueryListener = null
}

const replaceSystemThemeListener = (
  preference: ThemePreferenceMode,
  onResolvedThemeChange: (theme: Theme) => void,
): void => {
  clearSystemThemeListener()
  if (preference !== 'system' || typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return
  }

  systemThemeMediaQuery = window.matchMedia(SYSTEM_THEME_MEDIA_QUERY)
  systemThemeMediaQueryListener = (event) => {
    onResolvedThemeChange(event.matches ? 'light' : 'dark')
  }
  if (typeof systemThemeMediaQuery.addEventListener === 'function') {
    systemThemeMediaQuery.addEventListener('change', systemThemeMediaQueryListener)
  } else {
    systemThemeMediaQuery.addListener(systemThemeMediaQueryListener)
  }
}

const clearThemeSwitchRafs = (): void => {
  if (typeof window === 'undefined') return

  if (themeSwitchRaf !== null) {
    window.cancelAnimationFrame(themeSwitchRaf)
    themeSwitchRaf = null
  }

  if (themeSwitchCleanupRaf !== null) {
    window.cancelAnimationFrame(themeSwitchCleanupRaf)
    themeSwitchCleanupRaf = null
  }
}

const clearColorStyleApplyRaf = (): void => {
  if (typeof window === 'undefined') return

  if (colorStyleApplyRaf !== null) {
    window.cancelAnimationFrame(colorStyleApplyRaf)
    colorStyleApplyRaf = null
  }
  pendingColorStylePostApply = null
}

const clearDiffAppearanceApplyRaf = (): void => {
  if (typeof window === 'undefined') return

  if (diffAppearanceApplyRaf !== null) {
    window.cancelAnimationFrame(diffAppearanceApplyRaf)
    diffAppearanceApplyRaf = null
  }
}

const startThemeSwitchFastPath = (root: HTMLElement): void => {
  root.setAttribute('data-theme-switching', 'true')

  if (typeof window === 'undefined') return

  clearThemeSwitchRafs()

  themeSwitchRaf = window.requestAnimationFrame(() => {
    themeSwitchRaf = null
    themeSwitchCleanupRaf = window.requestAnimationFrame(() => {
      themeSwitchCleanupRaf = null
      root.removeAttribute('data-theme-switching')
    })
  })
}

const startWorkspaceFastPath = (): void => {
  if (typeof document === 'undefined') return
  startWorkspaceInteractionFastPath(document.documentElement)
}

// resolved theme Apply 함수 - preference 저장은 호출자가 별도로 소유한다.
const applyResolvedTheme = (theme: Theme, options?: { syncSurface?: boolean }): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  startThemeSwitchFastPath(root)
  applyThemeToRoot(root, theme, options)
}

// 텍스처 Apply 함수
const applyTexture = (texture: Texture): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  applyTextureToRoot(root, texture)
  applyTextureDetailContractToRoot(root, texture)
  persistTexture(texture)
}

// 효과 Apply 함수
const applyEffect = (effect: Effect): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  applyEffectToRoot(root, effect)
  persistEffect(effect)
}

const applyColorStyleNow = (root: HTMLElement, colorStyle: ColorStyle): void => {
  clearColorStyleApplyRaf()
  pendingColorStyleApply = null
  startThemeSwitchFastPath(root)
  applyColorStyleToRoot(root, colorStyle)
  applyColorStyleGradientSettingsToRoot(root, colorStyle)
}

const scheduleColorStyleApply = (colorStyle: ColorStyle, onApplied?: () => void): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  clearColorStyleApplyRaf()
  pendingColorStyleApply = colorStyle
  pendingColorStylePostApply = onApplied ?? null

  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    const afterApply = pendingColorStylePostApply
    pendingColorStylePostApply = null
    applyColorStyleNow(root, colorStyle)
    pendingColorStyleApply = null
    afterApply?.()
    return
  }

  colorStyleApplyRaf = window.requestAnimationFrame(() => {
    colorStyleApplyRaf = null
    const nextColorStyle = pendingColorStyleApply
    const afterApply = pendingColorStylePostApply
    pendingColorStyleApply = null
    pendingColorStylePostApply = null
    if (!nextColorStyle) return

    applyColorStyleNow(root, nextColorStyle)
    afterApply?.()
  })
}

// 폰트 Apply 함수
const applyFont = (font: Font, customFontFamily: string, fontSizePx: number): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  const sanitizedCustomFontFamily = sanitizeCustomFontFamily(customFontFamily)
  const sanitizedFontSizePx = sanitizeFontSizePx(fontSizePx)
  applyFontToRoot(root, font, {
    customFontFamily: sanitizedCustomFontFamily,
    fontSizePx: sanitizedFontSizePx,
  })
  persistFont(font)
  persistCustomFontFamily(sanitizedCustomFontFamily)
  persistFontSizePx(sanitizedFontSizePx)
}

// 배경 Apply 함수
const applyBackground = (
  type: BackgroundType,
  url: string,
  opacity: number,
  brightness: number,
  blur: number
): void => {
  if (typeof document === 'undefined') return

  const root = document.documentElement
  applyBackgroundToRoot(root, {
    type,
    url,
    opacity,
    brightness,
    blur,
  })
  persistBackgroundType(type)
  persistBackgroundUrl(url)
  persistBackgroundOpacity(opacity)
  persistBackgroundBrightness(brightness)
  persistBackgroundBlur(blur)
}

const scheduleResolvedDiffAppearanceApply = (
  root: HTMLElement,
  resolved: ResolvedDiffAppearance,
): void => {
  pendingResolvedDiffAppearance = resolved

  if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
    applyResolvedDiffAppearanceToRoot(root, resolved)
    persistDiffAppearance(resolved.settings)
    pendingResolvedDiffAppearance = null
    return
  }

  clearDiffAppearanceApplyRaf()

  diffAppearanceApplyRaf = window.requestAnimationFrame(() => {
    diffAppearanceApplyRaf = null
    const nextResolved = pendingResolvedDiffAppearance
    pendingResolvedDiffAppearance = null
    if (!nextResolved) return

    applyResolvedDiffAppearanceToRoot(root, nextResolved)
    persistDiffAppearance(nextResolved.settings)
  })
}

const applyDiffAppearance = (
  diffAppearance: DiffAppearanceSettings,
  theme: Theme,
  colorStyle: ColorStyle,
  options?: { deferRootApply?: boolean },
): DiffAppearanceSettings => {
  if (typeof document === 'undefined') return diffAppearance

  const root = document.documentElement
  const resolved = resolveDiffAppearanceSettings({
    settings: diffAppearance,
    theme,
    colorStyle,
    root,
  })
  if (options?.deferRootApply) {
    scheduleResolvedDiffAppearanceApply(root, resolved)
  } else {
    applyResolvedDiffAppearanceToRoot(root, resolved)
    persistDiffAppearance(resolved.settings)
  }
  return resolved.settings
}

const buildCustomDiffAppearanceFromCurrentControls = (
  diffAppearance: DiffAppearanceSettings,
  theme: Theme,
  colorStyle: ColorStyle,
  patch: Partial<DiffAppearanceControlState>,
): DiffAppearanceSettings => {
  const resolved = resolveDiffAppearanceSettings({
    settings: diffAppearance,
    theme,
    colorStyle,
    root: typeof document !== 'undefined' ? document.documentElement : null,
  })
  const controls = deriveDiffAppearanceControlState(resolved.settings, resolved.ambient)
  return buildDiffAppearanceFromControls({
    mode: 'custom',
    controls: {
      ...controls,
      ...patch,
    },
    ambient: resolved.ambient,
    useHighContrastDiff: resolved.settings.useHighContrastDiff,
    autoContrastText: resolved.settings.autoContrastText,
  })
}


// ============================================
// Slice Creator
// ============================================

export const createUISlice: StateCreator<ExtendedStore, [], [], UIStore> = (set, get) => {
  const initialPanelState = getInitialUIPanelPersistenceState()
  const initialThemePreference = getInitialThemePreference()
  const initialTheme = resolveThemePreference(initialThemePreference)
  const initialTexture = getInitialTexture()
  const initialEffect = getInitialEffect()
  const initialColorStyleSlots = getInitialColorStyleSlots(initialTheme, initialTexture)
  const initialColorStyle = initialColorStyleSlots[initialTheme]
  const initialDiffAppearance = getInitialDiffAppearance(initialTheme, initialColorStyle)
  const initialCustomFontFamily = getInitialCustomFontFamily()
  const initialFontSizePx = getInitialFontSizePx()

  const transitionResolvedTheme = (theme: Theme, preference: ThemePreferenceMode): void => {
    applyResolvedTheme(theme, { syncSurface: false })
    const state = get()
    const nextColorStyle = state.colorStyleSlots[theme]
    let nextDiffAppearance = state.diffAppearance
    if (typeof document !== 'undefined') {
      applyColorStyleNow(document.documentElement, nextColorStyle)
      nextDiffAppearance = applyDiffAppearance(state.diffAppearance, theme, nextColorStyle, {
        deferRootApply: true,
      })
    }
    set({
      theme,
      themePreference: preference,
      colorStyle: nextColorStyle,
      diffAppearance: nextDiffAppearance,
    })
  }

  const handleSystemThemeChange = (theme: Theme): void => {
    if (get().themePreference !== 'system') return
    transitionResolvedTheme(theme, 'system')
  }

  const selectThemePreference = (preference: ThemePreferenceMode): void => {
    persistThemePreference(preference)
    if (typeof document !== 'undefined') {
      applyThemePreferenceToRoot(document.documentElement, preference)
    }
    replaceSystemThemeListener(preference, handleSystemThemeChange)
    transitionResolvedTheme(resolveThemePreference(preference), preference)
  }

  if (typeof document !== 'undefined') {
    applyThemePreferenceToRoot(document.documentElement, initialThemePreference)
  }
  replaceSystemThemeListener(initialThemePreference, handleSystemThemeChange)

  return ({
  reasoningKoreanTranslation: (() => {
    try { return localStorage.getItem('kait-reasoning-korean-translation') === 'true' } catch { return false }
  })(),
  setReasoningKoreanTranslation: (enabled) => {
    try { localStorage.setItem('kait-reasoning-korean-translation', String(enabled)) } catch { /* Memory-only when storage is unavailable. */ }
    set({ reasoningKoreanTranslation: enabled })
  },
  // 테마 상태
  theme: initialTheme,
  themePreference: initialThemePreference,
  texture: initialTexture,
  effect: initialEffect,
  colorStyle: initialColorStyle,
  colorStyleSlots: initialColorStyleSlots,
  diffAppearance: initialDiffAppearance,
  font: getInitialFont(),
  customFontFamily: initialCustomFontFamily,
  fontSizePx: initialFontSizePx,
  ambientLighting: readInitialAmbientLighting(),
  setAmbientLighting: (patch) => {
    const ambientLighting = sanitizeAmbientLighting({ ...get().ambientLighting, ...patch })
    persistAmbientLighting(ambientLighting)
    if (typeof document !== 'undefined') applyAmbientLightingToRoot(document.documentElement, ambientLighting)
    set({ ambientLighting })
  },
  backgroundType: getInitialBackgroundType(),
  backgroundUrl: getInitialBackgroundUrl(),
  backgroundOpacity: getInitialBackgroundOpacity(),
  backgroundBrightness: getInitialBackgroundBrightness(),
  backgroundBlur: getInitialBackgroundBlur(),
  iconOverrides: initialPanelState.iconOverrides,

  setThemePreference: selectThemePreference,

  setTheme: (theme) => {
    selectThemePreference(theme)
  },

  toggleTheme: () => {
    selectThemePreference(get().theme === 'dark' ? 'light' : 'dark')
  },

  setTexture: (texture) => {
    applyTexture(texture)
    const nextDiffAppearance = applyDiffAppearance(get().diffAppearance, get().theme, get().colorStyle)
    set({ texture, diffAppearance: nextDiffAppearance })
  },

  setEffect: (effect) => {
    applyEffect(effect)
    set({ effect })
  },

  setColorStyle: (colorStyle) => {
    const theme = get().theme
    if (get().colorStyleSlots[theme] === colorStyle && get().colorStyle === colorStyle) {
      return
    }

    scheduleColorStyleApply(colorStyle, () => {
      set((state) => ({
        diffAppearance: applyDiffAppearance(state.diffAppearance, state.theme, colorStyle),
      }))
    })
    const nextColorStyleSlots = {
      ...get().colorStyleSlots,
      [theme]: colorStyle,
    }
    persistColorStyleSlots(nextColorStyleSlots)
    set({ colorStyle, colorStyleSlots: nextColorStyleSlots })
  },

  setColorStyleForTheme: (theme, colorStyle) => {
    const currentSlots = get().colorStyleSlots
    const isActiveTheme = get().theme === theme
    if (currentSlots[theme] === colorStyle && (!isActiveTheme || get().colorStyle === colorStyle)) {
      return
    }

    const nextColorStyleSlots = {
      ...currentSlots,
      [theme]: colorStyle,
    }
    persistColorStyleSlots(nextColorStyleSlots)
    if (isActiveTheme) {
      scheduleColorStyleApply(colorStyle, () => {
        set((state) => ({
          diffAppearance: applyDiffAppearance(state.diffAppearance, state.theme, colorStyle),
        }))
      })
      set({ colorStyle, colorStyleSlots: nextColorStyleSlots })
      return
    }
    set({ colorStyleSlots: nextColorStyleSlots })
  },

  setDiffAppearanceMode: (mode) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance: DiffAppearanceSettings = mode === 'theme-default'
      ? buildThemeDefaultDiffAppearance({
          theme,
          colorStyle,
          root: typeof document !== 'undefined' ? document.documentElement : null,
          useHighContrastDiff: diffAppearance.useHighContrastDiff,
          autoContrastText: diffAppearance.autoContrastText,
        })
      : {
          ...buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {}),
          mode: 'custom',
        }

    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceInsertedBaseColor: (color) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      insertedBaseColor: color,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceRemovedBaseColor: (color) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      removedBaseColor: color,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceTextHighlightIntensity: (intensity) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      textHighlightIntensity: intensity,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceLineHighlightIntensity: (intensity) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      lineHighlightIntensity: intensity,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceGutterTintIntensity: (intensity) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      gutterTintIntensity: intensity,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceUnchangedRegionTintIntensity: (intensity) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = buildCustomDiffAppearanceFromCurrentControls(diffAppearance, theme, colorStyle, {
      unchangedRegionTintIntensity: intensity,
    })
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceHighContrast: (enabled) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = diffAppearance.mode === 'theme-default'
      ? buildThemeDefaultDiffAppearance({
          theme,
          colorStyle,
          root: typeof document !== 'undefined' ? document.documentElement : null,
          useHighContrastDiff: enabled,
          autoContrastText: diffAppearance.autoContrastText,
        })
      : {
          ...diffAppearance,
          useHighContrastDiff: enabled,
        }
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setDiffAppearanceAutoContrastText: (enabled) => {
    const { theme, colorStyle, diffAppearance } = get()
    const nextDiffAppearance = diffAppearance.mode === 'theme-default'
      ? buildThemeDefaultDiffAppearance({
          theme,
          colorStyle,
          root: typeof document !== 'undefined' ? document.documentElement : null,
          useHighContrastDiff: diffAppearance.useHighContrastDiff,
          autoContrastText: enabled,
        })
      : {
          ...diffAppearance,
          autoContrastText: enabled,
        }
    const applied = applyDiffAppearance(nextDiffAppearance, theme, colorStyle)
    set({ diffAppearance: applied })
  },

  setFont: (font) => {
    applyFont(font, get().customFontFamily, get().fontSizePx)
    set({ font })
  },

  setCustomFontFamily: (fontFamily) => {
    const sanitized = sanitizeCustomFontFamily(fontFamily)
    applyFont(get().font, sanitized, get().fontSizePx)
    set({ customFontFamily: sanitized })
  },

  setFontSizePx: (fontSizePx) => {
    const sanitized = sanitizeFontSizePx(fontSizePx)
    applyFont(get().font, get().customFontFamily, sanitized)
    set({ fontSizePx: sanitized })
  },

  setBackgroundType: (type) => {
    applyBackground(
      type,
      get().backgroundUrl,
      get().backgroundOpacity,
      get().backgroundBrightness,
      get().backgroundBlur
    )
    set({ backgroundType: type })
  },

  setBackgroundUrl: (url) => {
    applyBackground(
      get().backgroundType,
      url,
      get().backgroundOpacity,
      get().backgroundBrightness,
      get().backgroundBlur
    )
    set({ backgroundUrl: url })
  },

  setBackgroundOpacity: (opacity) => {
    applyBackground(
      get().backgroundType,
      get().backgroundUrl,
      opacity,
      get().backgroundBrightness,
      get().backgroundBlur
    )
    set({ backgroundOpacity: opacity })
  },

  setBackgroundBrightness: (brightness) => {
    applyBackground(
      get().backgroundType,
      get().backgroundUrl,
      get().backgroundOpacity,
      brightness,
      get().backgroundBlur
    )
    set({ backgroundBrightness: brightness })
  },

  setBackgroundBlur: (blur) => {
    applyBackground(
      get().backgroundType,
      get().backgroundUrl,
      get().backgroundOpacity,
      get().backgroundBrightness,
      blur
    )
    set({ backgroundBlur: blur })
  },

  setIconOverride: (semanticId, glyphId) => {
    const current = get().iconOverrides
    const next: IconOverrideMap = { ...current }
    if (!glyphId) {
      delete next[semanticId]
    } else {
      next[semanticId] = glyphId
    }
    set({ iconOverrides: next })
    persistUIPanelPersistencePatch({ iconOverrides: next })
  },
  clearIconOverride: (semanticId) => {
    const current = get().iconOverrides
    if (!current[semanticId]) return
    const next: IconOverrideMap = { ...current }
    delete next[semanticId]
    set({ iconOverrides: next })
    persistUIPanelPersistencePatch({ iconOverrides: next })
  },
  resetIconOverrides: () => {
    set({ iconOverrides: {} })
    persistUIPanelPersistencePatch({ iconOverrides: {} })
  },
  cycleIconOverride: (semanticId) => {
    const texture = get().texture
    const overrides = get().iconOverrides
    const currentGlyph = resolveSemanticIconGlyph(semanticId, texture, overrides)
    const nextGlyph = getNextSemanticIconGlyph(semanticId, currentGlyph)
    if (nextGlyph === currentGlyph) return
    const next: IconOverrideMap = { ...overrides, [semanticId]: nextGlyph }
    set({ iconOverrides: next })
    persistUIPanelPersistencePatch({ iconOverrides: next })
  },

  // 엣지 스타일 상태 ('bezier' | 'smoothstep')
  edgeStyle: getInitialEdgeStyle(),

  setEdgeStyle: (style) => {
    localStorage.setItem('kait-edge-style', style)
    set({ edgeStyle: style })
    get().updateAllEdgesRenderType?.(style)
  },

  toggleEdgeStyle: () => {
    const newStyle = get().edgeStyle === 'bezier' ? 'smoothstep' : 'bezier'
    localStorage.setItem('kait-edge-style', newStyle)
    set({ edgeStyle: newStyle })
    get().updateAllEdgesRenderType?.(newStyle)
  },

  // 그래프 시각화 모드 ('workflow' | 'signalflow')
  graphVisualizationMode: getInitialGraphVisualizationMode(),

  setGraphVisualizationMode: (mode) => {
    localStorage.setItem('kait-graph-viz-mode', mode)
    set({ graphVisualizationMode: mode })
  },

  toggleGraphVisualizationMode: () => {
    const current = get().graphVisualizationMode
    const newMode: GraphVisualizationMode = current === 'workflow'
      ? 'signalflow'
      : current === 'signalflow'
        ? 'cascade'
        : 'workflow'
    localStorage.setItem('kait-graph-viz-mode', newMode)
    set({ graphVisualizationMode: newMode })
  },

  // 패널 상태
  sidebarOpen: initialPanelState.sidebarOpen,
  activityBarVisibilityMode: initialPanelState.activityBarVisibilityMode,
  propertiesPanelOpen: initialPanelState.propertiesPanelOpen,
  propertiesAutoFollowSelectionEnabled: initialPanelState.propertiesAutoFollowSelectionEnabled,
  chatPanelOpen: initialPanelState.chatPanelOpen,
  triggerPanelOpen: initialPanelState.triggerPanelOpen,
  triggerPanelOpenRequest: null,
  debugPanelOpen: initialPanelState.debugPanelOpen,
  mcpPanelOpen: initialPanelState.mcpPanelOpen,
  miniChatWindowIds: [],
  chatFullOpen: false,
  chatSessionTraceInspectorOpen: false,
  chatPanelDock: getInitialChatPanelDock(),
  workspaceLayoutMode: initialPanelState.workspaceLayoutMode,
  canvasChatOpenRequest: null,
  canvasSidebarOpenRequest: null,

  // Right Panel Layout Mode ('tabs' | 'split')
  panelLayoutMode: initialPanelState.panelLayoutMode,
  viewportPanelOpen: initialPanelState.viewportPanelOpen,
  viewportFullscreen: false,

  viewportImmersiveTarget: null,
  headerAdvancedControlsExpanded: initialPanelState.headerAdvancedControlsExpanded,

  setPanelLayoutMode: (mode: 'tabs' | 'split') => {
    startWorkspaceFastPath()
    set({ panelLayoutMode: mode })
    persistUIPanelPersistencePatch({ panelLayoutMode: mode })
  },
  togglePanelLayoutMode: () => {
    const nextMode = get().panelLayoutMode === 'tabs' ? 'split' : 'tabs'
    startWorkspaceFastPath()
    set({ panelLayoutMode: nextMode })
    persistUIPanelPersistencePatch({ panelLayoutMode: nextMode })
  },
  openViewportPanel: () => {
    if (get().viewportPanelOpen) return
    startWorkspaceFastPath()
    set({ viewportPanelOpen: true })
    persistUIPanelPersistencePatch({ viewportPanelOpen: true })
  },
  openViewportFullscreen: () => {
    if (get().viewportFullscreen && get().viewportPanelOpen) return
    startWorkspaceFastPath()
    const needsViewportPanelOpen = !get().viewportPanelOpen
    set({ viewportPanelOpen: true, viewportFullscreen: true })
    if (needsViewportPanelOpen) {
      persistUIPanelPersistencePatch({ viewportPanelOpen: true })
    }
  },
  closeViewportFullscreen: () => {
    if (!get().viewportFullscreen) return
    startWorkspaceFastPath()
    set({ viewportFullscreen: false })
  },
  toggleViewportFullscreen: () => {
    const nextFullscreen = !get().viewportFullscreen
    const currentViewportPanelOpen = get().viewportPanelOpen
    startWorkspaceFastPath()
    set({
      viewportPanelOpen: nextFullscreen ? true : currentViewportPanelOpen,
      viewportFullscreen: nextFullscreen,
    })
    if (nextFullscreen && !currentViewportPanelOpen) {
      persistUIPanelPersistencePatch({ viewportPanelOpen: true })
    }
  },

  enterViewportImmersive: (target) => {
    if (areViewportImmersiveTargetsEqual(get().viewportImmersiveTarget, target)) return
    set({ viewportImmersiveTarget: target })
  },
  exitViewportImmersive: () => {
    if (!get().viewportImmersiveTarget) return
    set({ viewportImmersiveTarget: null })
  },
  toggleViewportImmersive: (target) => {
    set({
      viewportImmersiveTarget: areViewportImmersiveTargetsEqual(get().viewportImmersiveTarget, target)
        ? null
        : target,
    })
  },
  toggleViewportPanel: () => {
    const nextOpen = !get().viewportPanelOpen
    startWorkspaceFastPath()
    set({
      viewportPanelOpen: nextOpen,
      viewportFullscreen: nextOpen ? get().viewportFullscreen : false,
    })
    persistUIPanelPersistencePatch({ viewportPanelOpen: nextOpen })
  },
  setHeaderAdvancedControlsExpanded: (expanded) => {
    set({ headerAdvancedControlsExpanded: expanded })
    persistUIPanelPersistencePatch(isElectronRuntime()
      ? { headerAdvancedControlsDesktopExpanded: expanded }
      : { headerAdvancedControlsExpanded: expanded })
  },
  toggleHeaderAdvancedControls: () => {
    const nextExpanded = !get().headerAdvancedControlsExpanded
    set({ headerAdvancedControlsExpanded: nextExpanded })
    persistUIPanelPersistencePatch(isElectronRuntime()
      ? { headerAdvancedControlsDesktopExpanded: nextExpanded }
      : { headerAdvancedControlsExpanded: nextExpanded })
  },

  // Activity Bar & Sidebar View (VSCode-like)
  activeSidebarView: initialPanelState.activeSidebarView,

  setActiveSidebarView: (view) => {
    const current = get().activeSidebarView
    startWorkspaceFastPath()
    if (current === view && get().sidebarOpen) {
      set({ sidebarOpen: false })
      persistUIPanelPersistencePatch({ activeSidebarView: view, sidebarOpen: false })
    } else {
      set({ activeSidebarView: view, sidebarOpen: true })
      persistUIPanelPersistencePatch({ activeSidebarView: view, sidebarOpen: true })
    }
  },

  toggleSidebar: () => {
    const nextOpen = !get().sidebarOpen
    startWorkspaceFastPath()
    set({ sidebarOpen: nextOpen })
    persistUIPanelPersistencePatch({ sidebarOpen: nextOpen })
  },
  setActivityBarVisibilityMode: (mode) => {
    if (get().activityBarVisibilityMode === mode) return
    startWorkspaceFastPath()
    set({ activityBarVisibilityMode: mode })
    persistUIPanelPersistencePatch({ activityBarVisibilityMode: mode })
  },
  toggleActivityBarVisibility: () => {
    const nextMode: ActivityBarVisibilityMode = get().activityBarVisibilityMode === 'hidden'
      ? 'pinned'
      : 'hidden'
    startWorkspaceFastPath()
    set({ activityBarVisibilityMode: nextMode })
    persistUIPanelPersistencePatch({ activityBarVisibilityMode: nextMode })
  },
  setPropertiesPanelOpen: (open) => {
    startWorkspaceFastPath()
    set({ propertiesPanelOpen: open })
    persistUIPanelPersistencePatch({ propertiesPanelOpen: open })
  },
  openPropertiesPanel: () => {
    startWorkspaceFastPath()
    set({ propertiesPanelOpen: true })
    persistUIPanelPersistencePatch({ propertiesPanelOpen: true })
  },
  closePropertiesPanel: () => {
    startWorkspaceFastPath()
    set({ propertiesPanelOpen: false })
    persistUIPanelPersistencePatch({ propertiesPanelOpen: false })
  },
  togglePropertiesPanel: () => {
    const nextOpen = !get().propertiesPanelOpen
    startWorkspaceFastPath()
    set({ propertiesPanelOpen: nextOpen })
    persistUIPanelPersistencePatch({ propertiesPanelOpen: nextOpen })
  },
  setPropertiesAutoFollowSelectionEnabled: (enabled) => {
    set({ propertiesAutoFollowSelectionEnabled: enabled })
    persistUIPanelPersistencePatch({ propertiesAutoFollowSelectionEnabled: enabled })
  },
  togglePropertiesAutoFollowSelection: () => {
    const nextEnabled = !get().propertiesAutoFollowSelectionEnabled
    set({ propertiesAutoFollowSelectionEnabled: nextEnabled })
    persistUIPanelPersistencePatch({ propertiesAutoFollowSelectionEnabled: nextEnabled })
  },
  toggleChatPanel: () => {
    const nextOpen = !get().chatPanelOpen
    startWorkspaceFastPath()
    set({ chatPanelOpen: nextOpen })
    persistUIPanelPersistencePatch({ chatPanelOpen: nextOpen })
  },
  openChatPanel: () => {
    startWorkspaceFastPath()
    set({ chatPanelOpen: true, chatFullOpen: false })
    persistUIPanelPersistencePatch({ chatPanelOpen: true })
  },
  toggleTriggerPanel: () => {
    const nextOpen = !get().triggerPanelOpen
    startWorkspaceFastPath()
    set({
      triggerPanelOpen: nextOpen,
      triggerPanelOpenRequest: nextOpen ? get().triggerPanelOpenRequest : null,
    })
    persistUIPanelPersistencePatch({ triggerPanelOpen: nextOpen })
  },
  openTriggerPanel: (payload = {}) => {
    const triggerId = typeof payload.triggerId === 'string' ? payload.triggerId.trim() : ''
    const mode = payload.mode === 'edit' ? 'edit' : 'view'
    const source = payload.source || 'external'
    startWorkspaceFastPath()
    set((state) => {
      const previousId = state.triggerPanelOpenRequest?.requestId || 0
      return {
        triggerPanelOpen: true,
        triggerPanelOpenRequest: {
          requestId: previousId + 1,
          triggerId: triggerId || undefined,
          mode,
          source,
        },
      }
    })
    persistUIPanelPersistencePatch({ triggerPanelOpen: true })
  },
  clearTriggerPanelOpenRequest: (requestId) => {
    set((state) => {
      if (!state.triggerPanelOpenRequest) return state
      if (typeof requestId === 'number' && state.triggerPanelOpenRequest.requestId !== requestId) {
        return state
      }
      return { triggerPanelOpenRequest: null }
    })
  },
  toggleDebugPanel: () => {
    const nextOpen = !get().debugPanelOpen
    startWorkspaceFastPath()
    set({ debugPanelOpen: nextOpen })
    persistUIPanelPersistencePatch({ debugPanelOpen: nextOpen })
  },
  toggleMCPPanel: () => {
    const nextOpen = !get().mcpPanelOpen
    startWorkspaceFastPath()
    set({ mcpPanelOpen: nextOpen })
    persistUIPanelPersistencePatch({ mcpPanelOpen: nextOpen })
  },
  openMiniChatWindow: async () => {
    const result = await openMiniChatWindowExternal()
    if (!result.opened) return result
    set((state) => {
      if (state.miniChatWindowIds.includes(result.windowId)) return state
      return {
        miniChatWindowIds: [...state.miniChatWindowIds, result.windowId],
      }
    })
    return result
  },
  registerMiniChatWindow: (windowId) => {
    const targetId = windowId.trim()
    if (!targetId) return
    set((state) => {
      if (state.miniChatWindowIds.includes(targetId)) return state
      return {
        miniChatWindowIds: [...state.miniChatWindowIds, targetId],
      }
    })
  },
  unregisterMiniChatWindow: (windowId) => {
    const targetId = windowId.trim()
    if (!targetId) return
    set((state) => {
      if (!state.miniChatWindowIds.includes(targetId)) return state
      return {
        miniChatWindowIds: state.miniChatWindowIds.filter((id) => id !== targetId),
      }
    })
  },
  replaceMiniChatWindowIds: (windowIds) => {
    const nextWindowIds = Array.from(new Set(
      Array.isArray(windowIds)
        ? windowIds
          .filter((value): value is string => typeof value === 'string')
          .map((value) => value.trim())
          .filter((value) => value.length > 0)
        : []
    ))

    set((state) => {
      if (
        state.miniChatWindowIds.length === nextWindowIds.length
        && state.miniChatWindowIds.every((value, index) => value === nextWindowIds[index])
      ) {
        return state
      }

      return {
        miniChatWindowIds: nextWindowIds,
      }
    })
  },
  clearMiniChatWindows: () => set({ miniChatWindowIds: [] }),
  closeMiniChatWindow: (windowId) => {
    const targetId = windowId.trim()
    if (!targetId) return
    closeMiniChatWindowExternal(targetId)
    set((state) => ({
      miniChatWindowIds: state.miniChatWindowIds.filter((id) => id !== targetId),
    }))
  },
  closeAllMiniChatWindows: () => {
    closeAllMiniChatWindowsExternal()
    get().clearMiniChatWindows()
  },
  openChatFull: () => {
    startWorkspaceFastPath()
    set({ chatFullOpen: true, chatPanelOpen: false })
  },
  closeChatFull: () => {
    startWorkspaceFastPath()
    set({ chatFullOpen: false, chatPanelOpen: true })
  },
  openChatSessionTraceInspector: () => {
    startWorkspaceFastPath()
    set({ chatSessionTraceInspectorOpen: true })
  },
  closeChatSessionTraceInspector: () => {
    startWorkspaceFastPath()
    set({ chatSessionTraceInspectorOpen: false })
  },
  setChatPanelDock: (dock) => {
    localStorage.setItem('kait-chat-panel-dock', dock)
    set({ chatPanelDock: dock })
  },
  toggleChatPanelDock: () => {
    const nextDock = get().chatPanelDock === 'left' ? 'right' : 'left'
    localStorage.setItem('kait-chat-panel-dock', nextDock)
    set({ chatPanelDock: nextDock })
  },
  setWorkspaceLayoutMode: (mode) => {
    startWorkspaceFastPath()
    set({
      workspaceLayoutMode: mode,
      viewportFullscreen: mode === 'dock' ? get().viewportFullscreen : false,
    })
    persistUIPanelPersistencePatch({ workspaceLayoutMode: mode })
  },
  toggleWorkspaceLayoutMode: () => {
    const nextMode = get().workspaceLayoutMode === 'dock' ? 'canvas' : 'dock'
    startWorkspaceFastPath()
    set({
      workspaceLayoutMode: nextMode,
      viewportFullscreen: nextMode === 'dock' ? get().viewportFullscreen : false,
    })
    persistUIPanelPersistencePatch({ workspaceLayoutMode: nextMode })
  },
  requestCanvasChatOpen: (payload) => {
    const aiInstanceId = typeof payload.aiInstanceId === 'string' ? payload.aiInstanceId.trim() : ''
    const aiName = typeof payload.aiName === 'string' ? payload.aiName.trim() : ''
    const sessionId = typeof payload.sessionId === 'string' ? payload.sessionId.trim() : payload.sessionId ?? null
    const sessionKey = typeof payload.sessionKey === 'string' ? payload.sessionKey.trim() : payload.sessionKey ?? null
    const source = payload.source || 'external'

    set((state) => {
      const previousId = state.canvasChatOpenRequest?.requestId || 0
      return {
        canvasChatOpenRequest: {
          requestId: previousId + 1,
          aiInstanceId: aiInstanceId || undefined,
          aiName: aiName || undefined,
          sessionId,
          sessionKey,
          source,
        },
      }
    })
  },
  requestCanvasSidebarOpen: (payload) => {
    const view: SidebarView = isSidebarView(payload.view) ? payload.view : 'ai'
    const source = payload.source || 'external'

    set((state) => {
      const previousId = state.canvasSidebarOpenRequest?.requestId || 0
      return {
        canvasSidebarOpenRequest: {
          requestId: previousId + 1,
          view,
          source,
        },
      }
    })
  },

  // Processor Editor
  processorEditorOpen: false,
  editingProcessorId: null,
  editingProcessorConnectorProfileContext: null,

  openProcessorEditor: (processorId = null, options = {}) => {
    startWorkspaceFastPath()
    prefetchToolDiscoveryCached()
    prefetchAvailableSkillsCached()
    const normalizedProcessorId = typeof processorId === 'string' ? processorId.trim() : ''
    const candidate = options.connectorProfileUseSiteContext
    const normalizedAIInstanceId = typeof candidate?.aiInstanceId === 'string'
      ? candidate.aiInstanceId.trim()
      : ''
    const normalizedContextProcessorId = typeof candidate?.processorId === 'string'
      ? candidate.processorId.trim()
      : ''
    const normalizedNodeId = typeof candidate?.nodeId === 'string'
      ? candidate.nodeId.trim()
      : ''
    const connectorProfileUseSiteContext = (
      normalizedProcessorId
      && normalizedAIInstanceId
      && normalizedContextProcessorId === normalizedProcessorId
    ) ? {
        aiInstanceId: normalizedAIInstanceId,
        processorId: normalizedProcessorId,
        nodeId: normalizedNodeId || null,
      } : null
    set({
      processorEditorOpen: true,
      editingProcessorId: normalizedProcessorId || null,
      editingProcessorConnectorProfileContext: connectorProfileUseSiteContext,
    })
  },

  closeProcessorEditor: () => set({
    processorEditorOpen: false,
    editingProcessorId: null,
    editingProcessorConnectorProfileContext: null,
  }),

  // AI Instance Editor
  aiInstanceEditorOpen: false,
  editingAIInstanceId: null,
  aiInstanceEditorInitialCategory: null,
  miniAIProfileSheetOpen: false,
  miniEditingAIInstanceId: null,

  openAIInstanceEditor: (aiInstanceId = null, options) => set({
    aiInstanceEditorOpen: true,
    editingAIInstanceId: aiInstanceId ?? null,
    aiInstanceEditorInitialCategory:
      aiInstanceId === null ? (options?.initialCategory ?? null) : null,
  }),

  closeAIInstanceEditor: () => set({
    aiInstanceEditorOpen: false,
    editingAIInstanceId: null,
    aiInstanceEditorInitialCategory: null,
  }),

  openMiniAIProfileSheet: (aiInstanceId = null) => set({
    miniAIProfileSheetOpen: true,
    miniEditingAIInstanceId: aiInstanceId ?? null,
  }),

  closeMiniAIProfileSheet: () => set({
    miniAIProfileSheetOpen: false,
    miniEditingAIInstanceId: null,
  }),

  // Tool Builder
  toolBuilderOpen: false,
  editingToolId: null,

  openToolBuilder: (toolId = null) => set({
    toolBuilderOpen: true,
    editingToolId: toolId ?? null,
  }),

  closeToolBuilder: () => set({
    toolBuilderOpen: false,
    editingToolId: null,
  }),

  // Connectors Modal
  connectorsModalOpen: false,
  connectorsModalMode: 'manage',
  connectorsModalProcessorId: null,
  connectorsModalProcessorName: null,
  connectorsModalPresetDraft: null,
  connectorsModalProcessorToolBindingCallback: null,
  connectorsModalConnectorProfileContext: null,

  openConnectorsModal: (options = {}) => {
    startWorkspaceFastPath()
    prefetchConnectorListCached()
    prefetchAIInstancesCached()
    if (options.mode === 'processor_tool_binding') {
      prefetchToolDiscoveryCached()
    }
    const mode = options.mode || 'manage'
    const normalizedProcessorId = typeof options.processorId === 'string'
      ? options.processorId.trim()
      : ''
    const candidate = mode === 'processor_tool_binding'
      ? options.connectorProfileUseSiteContext
      : null
    const normalizedAIInstanceId = typeof candidate?.aiInstanceId === 'string'
      ? candidate.aiInstanceId.trim()
      : ''
    const normalizedContextProcessorId = typeof candidate?.processorId === 'string'
      ? candidate.processorId.trim()
      : ''
    const normalizedNodeId = typeof candidate?.nodeId === 'string'
      ? candidate.nodeId.trim()
      : ''
    const connectorProfileUseSiteContext = (
      normalizedProcessorId
      && normalizedAIInstanceId
      && normalizedContextProcessorId === normalizedProcessorId
    ) ? {
        aiInstanceId: normalizedAIInstanceId,
        processorId: normalizedProcessorId,
        nodeId: normalizedNodeId || null,
      } : null
    set({
      connectorsModalOpen: true,
      connectorsModalMode: mode,
      connectorsModalProcessorId: normalizedProcessorId || null,
      connectorsModalProcessorName: options.processorName ?? null,
      connectorsModalPresetDraft: options.presetDraft ?? null,
      connectorsModalConnectorProfileContext: connectorProfileUseSiteContext,
      connectorsModalProcessorToolBindingCallback: options.callback ?? null,
    })
  },
  closeConnectorsModal: () => set({
    connectorsModalOpen: false,
    connectorsModalMode: 'manage',
    connectorsModalProcessorId: null,
    connectorsModalProcessorName: null,
  connectorsModalPresetDraft: null,
    connectorsModalConnectorProfileContext: null,
    connectorsModalProcessorToolBindingCallback: null,
  }),

  // Standalone skill quick-binding (processor node "N Skills" segment).
  processorSkillBindingProcessorId: null,
  openProcessorSkillBinding: (processorId) => {
    if (!processorId) return
    prefetchAvailableSkillsCached()
    set({ processorSkillBindingProcessorId: processorId })
  },
  closeProcessorSkillBinding: () => set({ processorSkillBindingProcessorId: null }),

  // AI Creator Modal (Phase 6)
  aiCreatorModalOpen: false,

  openAICreatorModal: () => {
    prefetchAIInstancesCached()
    set({ aiCreatorModalOpen: true })
  },
  closeAICreatorModal: () => set({ aiCreatorModalOpen: false }),

  // User Settings Modal
  userSettingsOpen: false,
  userSettingsInitialTab: null,
  userSettingsInSignup: false,

  openUserSettings: (options) => {
    startWorkspaceFastPath()
    set({
      userSettingsOpen: true,
      userSettingsInitialTab: options?.initialTab ?? null,
      userSettingsInSignup: options?.inSignup === true,
    })
  },
  closeUserSettings: () => set({
    userSettingsOpen: false,
    userSettingsInitialTab: null,
    userSettingsInSignup: false,
  }),
  clearUserSettingsInitialTab: () => set({ userSettingsInitialTab: null }),

  // Shortcut Help Overlay
  shortcutHelpOpen: false,

  openShortcutHelp: () => {
    startWorkspaceFastPath()
    set({ shortcutHelpOpen: true })
  },
  closeShortcutHelp: () => set({ shortcutHelpOpen: false }),

  // Gallery Modal (미디어 갤러리)
  galleryOpen: false,

  openGallery: () => {
    startWorkspaceFastPath()
    set({ galleryOpen: true })
  },
  closeGallery: () => set({ galleryOpen: false }),

  // Processor Browser Modal
  processorBrowserOpen: false,
  processorBrowserMode: 'browse',
  processorBrowserCallback: null,

  openProcessorBrowser: (mode = 'browse', callback = null) => {
    prefetchProcessorsCached()
    set({
      processorBrowserOpen: true,
      processorBrowserMode: mode,
      processorBrowserCallback: callback
    })
  },

  closeProcessorBrowser: () => set({
    processorBrowserOpen: false,
    processorBrowserMode: 'browse',
    processorBrowserCallback: null
  }),

  completeProcessorBrowserSelection: (selectedProcessors) => {
    const callback = get().processorBrowserCallback
    if (callback && typeof callback === 'function') {
      callback(selectedProcessors)
    }
    set({
      processorBrowserOpen: false,
      processorBrowserMode: 'browse',
      processorBrowserCallback: null,
    })
  },
  nodeConfigModalOpen: false,
  editingNodeId: null,
  editingNodeType: null,
  editingNodeConfig: null,

  openNodeConfigModal: (nodeId, nodeType, config) => set({
    nodeConfigModalOpen: true,
    editingNodeId: nodeId,
    editingNodeType: nodeType,
    editingNodeConfig: config,
  }),

  closeNodeConfigModal: () => set({
    nodeConfigModalOpen: false,
    editingNodeId: null,
    editingNodeType: null,
    editingNodeConfig: null,
  }),

  // Tool Browser Modal
  toolBrowserOpen: false,
  toolBrowserMode: 'browse',
  toolBrowserCallback: null,

  openToolBrowser: (mode = 'browse', callback = null) => {
    prefetchToolDiscoveryCached()
    set({
      toolBrowserOpen: true,
      toolBrowserMode: mode,
      toolBrowserCallback: callback,
    })
  },

  closeToolBrowser: () => set({
    toolBrowserOpen: false,
    toolBrowserMode: 'browse',
    toolBrowserCallback: null,
  }),

  completeToolBrowserSelection: (selectedTools) => {
    const callback = get().toolBrowserCallback
    if (callback && typeof callback === 'function') {
      callback(selectedTools)
    }
    set({
      toolBrowserOpen: false,
      toolBrowserMode: 'browse',
      toolBrowserCallback: null,
    })
  },

  // Filter Browser Modal
  filterBrowserOpen: false,
  filterBrowserMode: 'browse',
  filterBrowserCallback: null,
  filterBrowserProcessorId: null,

  openFilterBrowser: (mode = 'browse', callback = null, processorId = null) => set({
    filterBrowserOpen: true,
    filterBrowserMode: mode,
    filterBrowserCallback: callback,
    filterBrowserProcessorId: processorId ?? null,
  }),

  closeFilterBrowser: () => set({
    filterBrowserOpen: false,
    filterBrowserMode: 'browse',
    filterBrowserCallback: null,
    filterBrowserProcessorId: null,
  }),

  completeFilterBrowserSelection: (selectedFilterIds, filterConfigs, selectedTools) => {
    const callback = get().filterBrowserCallback
    if (callback && typeof callback === 'function') {
      callback(selectedFilterIds, filterConfigs, selectedTools)
    }
    set({
      filterBrowserOpen: false,
      filterBrowserMode: 'browse',
      filterBrowserCallback: null,
      filterBrowserProcessorId: null,
    })
  },
  // Explore AI Modal
  exploreAIModalOpen: false,
  openExploreAIModal: () => {
    prefetchAIInstanceCatalogCached()
    set({ exploreAIModalOpen: true })
  },
  closeExploreAIModal: () => set({ exploreAIModalOpen: false }),


})
}
