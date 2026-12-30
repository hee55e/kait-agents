/**
 * Connector Store - 커넥터 및 도구 상태 관리
 *
 * 특징:
 * - 전역 상태로 모든 컴포넌트에서 접근 가능
 * - Optimistic Update로 즉각적인 UI 반영
 * - Failed 시 자동 롤백
 */
import type { StateCreator } from 'zustand'
import { apiClient } from '../api/client'
import type {
  ConnectorAuthCapability,
  ConnectorAvailability,
  ConnectorProviderHealth,
  OAuthStartResponse,
} from '../api/integrationOps.contract'
import {
  invalidateConnectorListCache,
  loadConnectorListCached,
} from '../resources/connectorListResource'

import { invalidateToolDiscoveryCache } from '../resources/toolDiscoveryResource'
import { safeErrorType } from '../utils/safeErrorType'

// ============================================
// Types
// ============================================

export interface Connector {
  id: string
  name?: string
  display_name?: string
  is_connected: boolean
  is_ready?: boolean
  status?: string
  status_message?: string
  auth_mode?: string
  selected_auth_mode?: string
  auth_capability?: ConnectorAuthCapability
  availability?: ConnectorAvailability
  available_auth_modes?: string[]
  auth_type?: string
  token_env?: string

  dynamic_client_registration?: Record<string, unknown>
  metadata?: Record<string, unknown>
  provider_health?: ConnectorProviderHealth
}

export interface ConnectorTool {
  name: string
  registered: boolean
}

export type ConnectorToolsState = ConnectorTool[] | 'loading' | null

export type MCPToolsLoadingState = 'registering' | 'removing' | null

export interface ConnectorState {
  connectors: Connector[]
  connectorTools: Record<string, ConnectorToolsState>
  connectorsLoading: boolean
  connectorsError: string | null
  connectingId: string | null
  mcpToolsLoading: Record<string, MCPToolsLoadingState>
}

export interface ConnectorActions {
  loadConnectors: (options?: { force?: boolean }) => Promise<Connector[]>
  updateConnectorState: (connectorId: string, updates: Partial<Connector>) => void
  startOAuthConnect: (connector: Connector) => Promise<OAuthStartResponse>
  completeOAuthConnect: (connectorId: string, oauthAttemptId: string) => Promise<boolean>

  completeOAuthError: (connectorId: string, oauthAttemptId: string) => boolean
  cancelConnect: (connectorId?: string, oauthAttemptId?: string) => Promise<boolean>
  disconnectConnector: (connectorId: string) => Promise<boolean>
  loadConnectorTools: (connectorId: string) => Promise<ConnectorTool[]>
  invalidateConnectorTools: (connectorId: string) => void
  toggleTool: (connectorId: string, toolName: string, isCurrentlyRegistered: boolean) => Promise<boolean>
  registerMCPTools: (connectorId: string) => Promise<unknown>
  removeMCPTools: (connectorId: string) => Promise<unknown>
  clearConnectorsError: () => void
  getConnector: (connectorId: string) => Connector | undefined
  getConnectedCount: () => number
}

export type ConnectorStore = ConnectorState & ConnectorActions

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function resolveConnectorRuntimeErrorMessage(error: unknown): string {
  if (isRecord(error) && isRecord(error.response)) {
    const responseData = isRecord(error.response.data) ? error.response.data : null
    const detail = responseData?.detail
    if (typeof detail === 'string' && detail.trim()) return detail.trim()
    if (isRecord(detail)) {
      const message = detail.message
      if (typeof message === 'string' && message.trim()) return message.trim()
      const err = detail.error
      if (typeof err === 'string' && err.trim()) return err.trim()
    }
  }
  if (error instanceof Error && error.message.trim()) return error.message.trim()
  return 'Connector runtime check failed'
}

// ============================================
// Slice Creator
// ============================================

type ConnectorStoreWithToolDiscovery = ConnectorStore & {
  invalidateToolCache?: () => void
  loadAllTools?: (force?: boolean) => Promise<unknown>
}

function refreshConnectorToolProjectionsBestEffort(
  get: () => ConnectorStoreWithToolDiscovery,
  connectorId: string,
  action: 'registered' | 'removed',
): void {
  const capture = (label: string, operation: () => unknown): void => {
    try {
      const result = operation()
      if (result && typeof (result as PromiseLike<unknown>).then === 'function') {
        void Promise.resolve(result).catch((error) => {
          console.warn(`MCP tools ${action}, but ${label} failed (error_type=${safeErrorType(error)})`)
        })
      }
    } catch (error) {
      console.warn(`MCP tools ${action}, but ${label} failed (error_type=${safeErrorType(error)})`)
    }
  }

  capture('connector tool cache invalidation', () => get().invalidateConnectorTools(connectorId))
  capture('shared discovery cache invalidation', () => invalidateToolDiscoveryCache())
  capture('shared tool-store invalidation', () => get().invalidateToolCache?.())
  capture('connector tool projection refresh', () => get().loadConnectorTools(connectorId))
  capture('shared tool projection refresh', () => get().loadAllTools?.(true))
}

export const createConnectorSlice: StateCreator<ConnectorStoreWithToolDiscovery, [], [], ConnectorStore> = (set, get) => {
  let latestConnectorLoadRequestId = 0
  let connectorMutationEpoch = 0
  const pendingConnectorMutationIds = new Set<string>()
  const committedConnectedIds = new Set<string>()
  const currentOAuthAttemptByConnectorId = new Map<string, string>()

  return ({
  // ==================== 상태 ====================
  connectors: [],
  connectorTools: {},
  connectorsLoading: false,
  connectorsError: null,
  connectingId: null,
  mcpToolsLoading: {},

  // ==================== 커넥터 목록 ====================

  /**
   * 커넥터 목록 로드
   */
  loadConnectors: async (options) => {
    const requestId = ++latestConnectorLoadRequestId
    const requestMutationEpoch = connectorMutationEpoch
    set({ connectorsLoading: true, connectorsError: null })
    try {
      const loaded = await loadConnectorListCached({ force: options?.force === true }) as Connector[]
      const connectors = loaded.map((connector) => committedConnectedIds.has(connector.id)
        ? { ...connector, is_connected: true }
        : connector)
      const isCurrent = requestId === latestConnectorLoadRequestId
        && requestMutationEpoch === connectorMutationEpoch
        && pendingConnectorMutationIds.size === 0
      if (isCurrent) {
        for (const connector of loaded) {
          if (connector.is_connected) committedConnectedIds.delete(connector.id)
        }
        set({ connectors, connectorsLoading: false })
      } else if (requestId === latestConnectorLoadRequestId) {
        set({ connectorsLoading: false })
      }
      return connectors
    } catch (error) {
      console.error(`Failed to load connectors (error_type=${safeErrorType(error)})`)
      const isCurrent = requestId === latestConnectorLoadRequestId
        && requestMutationEpoch === connectorMutationEpoch
        && pendingConnectorMutationIds.size === 0
      if (isCurrent) {
        set({ connectorsError: 'Failed to load connectors', connectorsLoading: false })
      } else if (requestId === latestConnectorLoadRequestId) {
        set({ connectorsLoading: false })
      }
      throw error
    }
  },

  /**
   * 단일 커넥터 상태 업데이트 (Optimistic)
   */
  updateConnectorState: (connectorId, updates) => {
    set((state) => ({
      connectors: state.connectors.map((c) =>
        c.id === connectorId ? { ...c, ...updates } : c
      ),
    }))
  },

  // ==================== 연결/Clear ====================

  /**
   * OAuth 연결 시작
   */
  startOAuthConnect: async (connector) => {
    set({ connectingId: connector.id })
    try {
      const start = await apiClient.startConnectorOAuth(connector.id)
      currentOAuthAttemptByConnectorId.set(connector.id, start.oauth_attempt_id)
      return start
    } catch (error) {
      currentOAuthAttemptByConnectorId.delete(connector.id)
      set({ connectingId: null })
      throw error
    }
  },

  /**
   * OAuth 연결 Done 처리
   */
  completeOAuthConnect: async (connectorId, oauthAttemptId) => {
    if (!oauthAttemptId || currentOAuthAttemptByConnectorId.get(connectorId) !== oauthAttemptId) {
      return false
    }
    currentOAuthAttemptByConnectorId.delete(connectorId)

    // OAuth callback은 서버에서 이미 commit됐다. 즉시 연결 상태를 투영하고,
    // 이후 catalog reconciliation 실패는 성공한 OAuth를 재분류하지 않는다.
    connectorMutationEpoch += 1
    committedConnectedIds.add(connectorId)
    get().updateConnectorState(connectorId, { is_connected: true })
    set({ connectingId: null })
    try {
      invalidateConnectorListCache()
      void get().loadConnectors({ force: true }).catch((error) => {
        console.warn(`OAuth connected, but connector list refresh failed (error_type=${safeErrorType(error)})`)
      })
    } catch (error) {
      console.warn(`OAuth connected, but connector list refresh failed (error_type=${safeErrorType(error)})`)
    }
    return true
  },


  /**
   * A matching backend OAuth error callback is already terminal evidence.
   * Consume only the exact active local attempt without issuing a second cancel.
   */
  completeOAuthError: (connectorId, oauthAttemptId) => {
    if (!oauthAttemptId || currentOAuthAttemptByConnectorId.get(connectorId) !== oauthAttemptId) {
      return false
    }
    currentOAuthAttemptByConnectorId.delete(connectorId)
    set((state) => state.connectingId === connectorId
      ? { connectingId: null }
      : {})
    return true
  },

  /**
   * 연결 Cancel/Failed
   */
  cancelConnect: async (connectorId, oauthAttemptId) => {
    const targetConnectorId = connectorId || get().connectingId
    if (!targetConnectorId) return false

    const currentAttemptId = currentOAuthAttemptByConnectorId.get(targetConnectorId)
    const targetAttemptId = oauthAttemptId || currentAttemptId
    if (!targetAttemptId || currentAttemptId !== targetAttemptId) return false

    const receipt = await apiClient.cancelConnectorOAuthAttempt(targetConnectorId, targetAttemptId)
    const hasExactAttemptIdentity = receipt.connector_id === targetConnectorId
      && receipt.oauth_attempt_id === targetAttemptId
    const isMatchingCancelledReceipt = receipt.cancelled === true
      && receipt.terminal_status === 'cancelled'
    const isMatchingCallbackFailureReceipt = receipt.cancelled === false
      && (receipt.terminal_status === 'callback_failed' || receipt.terminal_status === 'callback_aborted')
    if (!hasExactAttemptIdentity || (!isMatchingCancelledReceipt && !isMatchingCallbackFailureReceipt)) return false
    if (currentOAuthAttemptByConnectorId.get(targetConnectorId) !== targetAttemptId) return false

    currentOAuthAttemptByConnectorId.delete(targetConnectorId)
    set((state) => state.connectingId === targetConnectorId
      ? { connectingId: null }
      : {})
    return true
  },

  /**
   * 커넥터 연결 Clear (Optimistic Update)
   */
  disconnectConnector: async (connectorId) => {
    // 1. 현재 상태 백업 (롤백용)
    const prevConnectors = get().connectors
    const prevTools = get().connectorTools[connectorId]

    const hadCommittedConnectedPin = committedConnectedIds.delete(connectorId)
    const oauthAttemptBeforeDisconnect = currentOAuthAttemptByConnectorId.get(connectorId)
    currentOAuthAttemptByConnectorId.delete(connectorId)

    // Mutation start invalidates older reads. Pending mutation membership also prevents
    // reads started during the disconnect from replacing the optimistic projection.
    connectorMutationEpoch += 1
    pendingConnectorMutationIds.add(connectorId)

    // 2. Optimistic Update: 즉시 UI 반영
    set((state) => ({
      connectors: state.connectors.map((c) =>
        c.id === connectorId ? { ...c, is_connected: false } : c
      ),
      connectorTools: { ...state.connectorTools, [connectorId]: null },
    }))

    // 3. API call
    try {
      await apiClient.disconnectConnector(connectorId)
      pendingConnectorMutationIds.delete(connectorId)
      committedConnectedIds.delete(connectorId)
      currentOAuthAttemptByConnectorId.delete(connectorId)
      // Commit invalidates reads that started while the disconnect was pending and
      // reasserts the authoritative disconnected projection over late callbacks.
      connectorMutationEpoch += 1
      get().updateConnectorState(connectorId, { is_connected: false })
      invalidateConnectorListCache()
      return true
    } catch (error) {
      // 4. Failed 시 롤백
      console.error(`Failed to disconnect connector (error_type=${safeErrorType(error)})`)
      set({
        connectors: prevConnectors,
        connectorTools: { ...get().connectorTools, [connectorId]: prevTools },
      })

      pendingConnectorMutationIds.delete(connectorId)
      connectorMutationEpoch += 1
      if (oauthAttemptBeforeDisconnect && !currentOAuthAttemptByConnectorId.has(connectorId)) {
        currentOAuthAttemptByConnectorId.set(connectorId, oauthAttemptBeforeDisconnect)
      }
      if (hadCommittedConnectedPin) committedConnectedIds.add(connectorId)
      throw error
    }
  },

  // ==================== 커넥터 도구 ====================

  /**
   * 커넥터 도구 목록 로드
   */
  loadConnectorTools: async (connectorId) => {
    const currentTools = get().connectorTools[connectorId]
    // 이미 로드됨
    if (currentTools && currentTools !== 'loading') {
      return currentTools as ConnectorTool[]
    }

    set((state) => ({
      connectorTools: { ...state.connectorTools, [connectorId]: 'loading' },
    }))

    try {
      const data = await apiClient.listConnectorTools(connectorId)
      const tools = data.tools || []
      set((state) => ({
        connectors: state.connectors.map((c) =>
          c.id === connectorId
            ? { ...c, status: c.is_connected ? 'connected' : c.status, status_message: undefined }
            : c
        ),
        connectorTools: { ...state.connectorTools, [connectorId]: tools },
      }))
      return tools
    } catch (error) {
      console.error(`Failed to load connector tools (error_type=${safeErrorType(error)})`)
      const runtimeErrorMessage = resolveConnectorRuntimeErrorMessage(error)
      set((state) => ({
        connectors: state.connectors.map((c) =>
          c.id === connectorId
            ? { ...c, status: 'error', status_message: runtimeErrorMessage }
            : c
        ),
        connectorTools: { ...state.connectorTools, [connectorId]: null },
      }))
      throw error
    }
  },

  /**
   * 커넥터 도구 캐시 무효화 (Refresh 강제)
   */
  invalidateConnectorTools: (connectorId) => {
    set((state) => ({
      connectorTools: { ...state.connectorTools, [connectorId]: null },
    }))
  },

  /**
   * 개별 도구 등록/Clear 토글
   */
  toggleTool: async (connectorId, toolName, isCurrentlyRegistered) => {
    // 1. 현재 도구 목록 백업
    const prevTools = get().connectorTools[connectorId]

    // 2. Optimistic Update
    if (Array.isArray(prevTools)) {
      set((state) => ({
        connectorTools: {
          ...state.connectorTools,
          [connectorId]: prevTools.map((t) =>
            t.name === toolName ? { ...t, registered: !isCurrentlyRegistered } : t
          ),
        },
      }))
    }

    // 3. API mutation boundary. 실제 mutation 실패만 optimistic state를 롤백한다.
    try {
      if (isCurrentlyRegistered) {
        await apiClient.removeConnectorTool(connectorId, toolName)
      } else {
        await apiClient.registerConnectorTool(connectorId, toolName)
      }
    } catch (error) {
      console.error(`Failed to toggle tool (error_type=${safeErrorType(error)})`)
      set((state) => ({
        connectorTools: { ...state.connectorTools, [connectorId]: prevTools },
      }))
      throw error
    }

    // 개별 등록/제거도 bulk lifecycle과 같은 shared binding projection을 갱신한다.
    refreshConnectorToolProjectionsBestEffort(
      get as () => ConnectorStoreWithToolDiscovery,
      connectorId,
      isCurrentlyRegistered ? 'removed' : 'registered',
    )
    return true
  },

  // ==================== MCP 도구 일괄 작업 ====================

  /**
   * MCP 도구 일괄 등록
   */
  registerMCPTools: async (connectorId) => {
    set((state) => ({
      mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: 'registering' },
    }))

    let result: unknown
    try {
      result = await apiClient.registerAllMCPTools(connectorId)
    } catch (error) {
      console.error(`Failed to register MCP tools (error_type=${safeErrorType(error)})`)
      set((state) => ({
        mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: null },
      }))
      throw error
    }

    // 서버 mutation은 이미 commit됐다. 이후 projection refresh는 best-effort이며
    // 동기 throw/비동기 reject 모두 등록 성공을 실패처럼 재분류하지 않는다.
    refreshConnectorToolProjectionsBestEffort(
      get as () => ConnectorStoreWithToolDiscovery,
      connectorId,
      'registered',
    )
    set((state) => ({
      mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: null },
    }))
    return result
  },

  /**
   * MCP 도구 일괄 제거
   */
  removeMCPTools: async (connectorId) => {
    // 1. 현재 도구 백업
    const prevTools = get().connectorTools[connectorId]

    // 2. Optimistic: 등록된 도구들을 미등록으로 표시
    if (Array.isArray(prevTools)) {
      set((state) => ({
        connectorTools: {
          ...state.connectorTools,
          [connectorId]: prevTools.map((t) => ({ ...t, registered: false })),
        },
        mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: 'removing' },
      }))
    } else {
      set((state) => ({
        mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: 'removing' },
      }))
    }

    // 3. API mutation boundary. 이 구간 실패만 optimistic state를 롤백한다.
    let result: unknown
    try {
      result = await apiClient.removeAllMCPTools(connectorId)
    } catch (error) {
      console.error(`Failed to remove MCP tools (error_type=${safeErrorType(error)})`)
      set((state) => ({
        connectorTools: { ...state.connectorTools, [connectorId]: prevTools },
        mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: null },
      }))
      throw error
    }

    // 서버 mutation은 이미 commit됐다. 이후 projection refresh의 동기/비동기 실패는
    // 제거 성공을 재분류하거나 이전 등록 상태를 롤백하지 않는다.
    refreshConnectorToolProjectionsBestEffort(
      get as () => ConnectorStoreWithToolDiscovery,
      connectorId,
      'removed',
    )
    set((state) => ({
      mcpToolsLoading: { ...state.mcpToolsLoading, [connectorId]: null },
    }))
    return result
  },

  // ==================== 유틸리티 ====================

  /**
   * 에러 클리어
   */
  clearConnectorsError: () => set({ connectorsError: null }),

  /**
   * 커넥터 찾기
   */
  getConnector: (connectorId) => {
    return get().connectors.find((c) => c.id === connectorId)
  },

  /**
   * 연결된 커넥터 수
   */
  getConnectedCount: () => {
    return get().connectors.filter((c) => c.is_connected).length
  },
  })
}
