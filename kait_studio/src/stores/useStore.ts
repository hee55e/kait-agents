/**
 * KAIT Studio Global State Management
 *
 * Unified store combining all slices:
 * - authStore: Authentication state
 * - uiStore: UI state (panels, modals)
 * - explorerStore: Sidebar data
 * - chatStore: AI Copilot chat
 * - graphStore: Graph state (nodes, edges, triggers)
 * - mcpStore: MCP server and tool state
 * - voiceStore: Voice settings (STT/TTS)
 * - toolBrowserStore: Tool browser state (data, filters, selection)
 * - filterBrowserStore: Filter browser state (data, filters, selection, config)
 * - connectorStore: Connector state (connections, tools, real-time updates)
 * - viewportStore: Universal Viewport state (tabs, instances, Keep-Alive)
 */
import { createWithEqualityFn } from 'zustand/traditional'
import { createAuthSlice, type AuthStore } from './authStore'
import { createUISlice, type UIStore } from './uiStore'
import { createExplorerSlice, type ExplorerStore } from './explorerStore'
import { createChatSlice, type ChatStore } from './chatStore'
import { createGraphSlice, EDGE_STYLES, buildEdgeStyle, type GraphStore } from './graphStore'
import { createMCPSlice, type MCPStore } from './mcpStore'
import { createVoiceSlice, type VoiceStore } from './voiceStore'
import { createToolBrowserSlice, type ToolBrowserStore } from './toolBrowserStore'
import { createFilterBrowserSlice, type FilterBrowserStore } from './filterBrowserStore'
import { createConnectorSlice, type ConnectorStore } from './connectorStore'
import { createViewportSlice, VIEW_REGISTRY, type ViewportStore } from './viewportStore'

// ============================================
// Combined Store Type
// ============================================

/**
 * Complete store state combining all slices
 */
export type StoreState = AuthStore &
  UIStore &
  ExplorerStore &
  ChatStore &
  GraphStore &
  MCPStore &
  VoiceStore &
  ToolBrowserStore &
  FilterBrowserStore &
  ConnectorStore &
  ViewportStore

// ============================================
// Store Creation
// ============================================

/**
 * Combined Zustand store with all slices
 *
 * Uses Object.is equality for optimal re-render prevention.
 * Access via useStore hook or useStore.getState() for non-reactive access.
 */
const useStore = createWithEqualityFn<StoreState>(
  (set, get, store) => ({
    ...createAuthSlice(set, get, store),
    ...createUISlice(set, get, store),
    ...createExplorerSlice(set, get, store),
    ...createChatSlice(set, get, store),
    ...createGraphSlice(set, get, store),
    ...createMCPSlice(set, get, store),
    ...createVoiceSlice(set, get, store),
    ...createToolBrowserSlice(set, get, store),
    ...createFilterBrowserSlice(set, get, store),
    ...createConnectorSlice(set, get, store),
    ...createViewportSlice(set, get, store),
  }),
  Object.is
)

// ============================================
// Account-scoped viewport persistence
// ============================================

// Viewport tabs are persisted per signed-in account. Switching accounts (or signing out)
// must move the persistence owner and drop the previous account's tabs from memory, so a
// tab opened by one account never reappears for another.
useStore.subscribe((state, prevState) => {
  if (state.activeAuthAccountId !== prevState.activeAuthAccountId) {
    state.syncViewportPersistenceScope(state.activeAuthAccountId)
  }
})

// ============================================
// Utility Exports
// ============================================

export { EDGE_STYLES, buildEdgeStyle, VIEW_REGISTRY }

export default useStore
