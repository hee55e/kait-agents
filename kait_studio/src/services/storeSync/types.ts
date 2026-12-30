import type { StoreApi } from 'zustand'
import type { SessionPlanningProjection } from '../../api/conversationCorpus.contract'
import type {
  ChatSubscriptionStatus as TriggerSubscriptionStatus,
  TriggerDeliveryStatus,
  TriggerExecutionStatus,
} from '../../types/subscriptions'

export type { TriggerSubscriptionStatus }

interface GraphStoreSlice {
  handleGraphSSEEvent: (eventType: string, data: unknown) => void
  handleGraphExecutionEvent: (eventType: string, data: unknown) => void
}

interface GalleryStoreSlice {
  // Legacy store-level gallery cache is delete-patch compatibility only.
  // Gallery inventory fetch scope is owned by GalleryModal.
  setGalleryItems?: (items: GalleryItem[]) => void
  galleryItems?: GalleryItem[]
}

export interface GalleryItem {
  id: string
  [key: string]: unknown
}

interface ToolsStoreSlice {
  fetchTools?: () => Promise<void>
  loadAllTools?: (force?: boolean) => Promise<unknown>
  loadToolTemplates?: (force?: boolean) => Promise<unknown>
  invalidateToolCache?: () => void
  addTool?: (tool: ToolItem) => void
  removeTool?: (resourceId: string) => void
  updateTool?: (resourceId: string, data: unknown) => void
}

export interface ToolItem {
  isNew?: boolean
  [key: string]: unknown
}

interface ProcessorsStoreSlice {
  addProcessor?: (processor: ProcessorItem) => void
  updateProcessor?: (processorId: string, data: unknown) => void
  removeProcessor?: (processorId: string) => void
  refreshProcessors?: () => void
}

export interface ProcessorItem {
  processor_id?: string
  isNew?: boolean
  [key: string]: unknown
}

interface AIInstancesStoreSlice {
  addAIInstance?: (instance: AIInstanceItem) => void
  updateAIInstance?: (aiInstanceId: string, data: unknown) => void
  removeAIInstance?: (aiInstanceId: string) => void
  refreshAIInstances?: () => void
  aiInstances?: AIInstanceItem[]
}

export interface AIInstanceItem {
  ai_instance_id?: string
  name?: string
  description?: string | null
  profile_image_url?: string | null

  profile_image_urls?: string[] | null
  category?: string | null
  updated_at?: string | null
  created_at?: string | null
  isNew?: boolean
  [key: string]: unknown
}

interface SessionsStoreSlice {
  markSessionSync?: (eventType?: string, data?: unknown) => void
  setSessionPlanningProjection?: (sessionId: string | null | undefined, projection: SessionPlanningProjection | null | undefined) => void
  clearSessionPlanningProjection?: (sessionId: string | null | undefined) => void
  sessionPlanningProjections?: Record<string, SessionPlanningProjection>
  setChatMessages?: (messages: unknown[], sessionKey?: string | null) => void
  sessionId?: string | null
  activeSessionKey?: string
  setSessionId?: (id: string | null) => void
  setActiveSessionKey?: (sessionKey: string) => void
  migrateSessionKey?: (fromKey: string, toKey: string) => void
  migrateChatSubscriptionKey?: (fromKey: string, toKey: string) => void
  updateChatSubscriptionStatus?: (
    sessionKey: string,
    status: TriggerSubscriptionStatus,
    options?: { notify?: boolean }
  ) => void
  chatSubscriptions?: Record<
    string,
    {
      sessionKey: string
      sessionId: string | null
      aiInstanceId: string
      [key: string]: unknown
    }
  >
  subscribeChatSession?: (payload: {
    sessionKey: string
    sessionId: string | null
    sessionName?: string | null
    aiInstanceId: string
    aiName?: string
    profileImageUrl?: string | null
    source?: 'chat' | 'voice' | 'trigger' | (string & {})
    triggerId?: string
    executionId?: string
    eventsUrl?: string | null
    statusUrl?: string | null
    transcriptOwner?: 'chat' | 'activity'
    status?: TriggerSubscriptionStatus
    executionStatus?: TriggerExecutionStatus
    deliveryStatus?: TriggerDeliveryStatus
    messageCount?: number
    notify?: boolean
  }) => void
}

interface NeuralStoreSlice {
  fetchNeuralImprints?: (processorId: string) => Promise<void>
  fetchCorpusGraph?: (processorId: string) => Promise<void>
  fetchCorpusEdges?: (processorId: string) => Promise<void>
}

interface ViewportStoreSlice {
  createViewportInstance?: (
    type: string,
    initialState?: unknown,
    title?: string | null,
    options?: { activate?: boolean }
  ) => string | null
  updateViewportInstance?: (resourceId: string, data: unknown) => void
  updateViewportSession?: (instanceId: string, sessionId: string | null) => void
  activateViewport?: (instanceId: string) => void
  openViewportPanel?: () => void
  closeViewport?: (instanceId: string) => boolean
  wasViewportRecentlyClosed?: (keys: unknown[]) => boolean
  activeViewportId?: string | null
  viewportInstances?: {
    sessionId: string | null
    id: string
    type?: string
    state?: Record<string, unknown>
  }[]
}

interface TerminalStoreSlice {
  appendTerminalOutput?: (sessionId: string, output: string) => void
  terminalSessions?: unknown
  markTerminalExited?: (sessionId: string, exitCode?: number) => void
}

interface ConnectorsStoreSlice {
  loadConnectors?: () => Promise<void>
  updateConnectorState?: (connectorId: string, updates: Record<string, unknown>) => void
  fetchConnectors?: () => Promise<void>
  updateConnectorStatus?: (connectorId: string, connected: boolean) => void
}

interface MCPStoreSlice {
  loadMCPServers?: () => Promise<void>
}

interface EnvStoreSlice {
  loadEnvVars?: (force?: boolean) => Promise<void>
}

export type MainStore = GraphStoreSlice &
  GalleryStoreSlice &
  ToolsStoreSlice &
  MCPStoreSlice &
  ProcessorsStoreSlice &
  AIInstancesStoreSlice &
  SessionsStoreSlice &
  ViewportStoreSlice &
  TerminalStoreSlice &
  ConnectorsStoreSlice &
  EnvStoreSlice

export type NeuralStore = NeuralStoreSlice
export type StoreApiType<T> = StoreApi<T> | { getState: () => T }
