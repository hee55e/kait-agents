/**
 * MCP Store - MCP 서버 및 도구 상태 관리
 */
import type { StateCreator } from 'zustand'
import { apiClient, type MCPServer, type MCPServerConfig as ClientMCPServerConfig } from '../api/client'
import type { MCPTestResult } from '../api/integrationOps.contract'

// ============================================
// Types
// ============================================


export type MCPServerConfig = ClientMCPServerConfig

export interface MCPTool {
  name: string
  description?: string
  [key: string]: unknown
}

export interface MCPConnectionTestResult extends MCPTestResult {
  success: boolean
}

export interface MCPOperationResult {
  success: boolean
  message?: string
}

export interface MCPState {
  mcpServers: MCPServer[]
  mcpLoading: boolean
  mcpError: string | null
  selectedMCPServer: MCPServer | null
}

export interface MCPActions {
  loadMCPServers: () => Promise<void>
  addMCPServer: (serverConfig: MCPServerConfig) => Promise<MCPOperationResult>
  syncMCPServer: (serverId: string) => Promise<MCPOperationResult>
  updateMCPServer: (serverId: string, updates: { name?: string; description?: string; icon_url?: string }) => Promise<MCPOperationResult>
  removeMCPServer: (serverId: string) => Promise<MCPOperationResult>
  testMCPConnection: (provider: MCPServerConfig) => Promise<MCPConnectionTestResult>
  registerMCPToolDefinitions: (tools: MCPTool[]) => Promise<MCPOperationResult>
  selectMCPServer: (server: MCPServer | null) => void
  clearMCPError: () => void
}

export type MCPStore = MCPState & MCPActions

function toMCPConnectionTestResult(result: MCPTestResult): MCPConnectionTestResult {
  if (result.error) {
    return {
      ...result,
      success: false,
      message: result.error,
    }
  }

  return {
    ...result,
    success: true,
  }
}

// ============================================
// Slice Creator
// ============================================

export const createMCPSlice: StateCreator<MCPStore, [], [], MCPStore> = (set, get) => ({
  // MCP 상태
  mcpServers: [],
  mcpLoading: false,
  mcpError: null,
  selectedMCPServer: null,

  // MCP 서버 목록 로드
  loadMCPServers: async () => {
    set({ mcpLoading: true, mcpError: null })
    try {
      const servers = await apiClient.listMCPServers()
      set({ mcpServers: servers, mcpLoading: false })
    } catch (error) {
      console.error('Failed to load MCP servers:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ mcpError: errorMessage, mcpLoading: false })
    }
  },

  // MCP 서버 Add
  addMCPServer: async (serverConfig) => {
    set({ mcpLoading: true, mcpError: null })
    try {
      const result = await apiClient.addMCPServer(serverConfig)
      if (result.success) {
        // 서버 목록 Refresh
        await get().loadMCPServers()
      }
      set({ mcpLoading: false })
      return result
    } catch (error) {
      console.error('Failed to add MCP server:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ mcpError: errorMessage, mcpLoading: false })
      throw error
    }
  },

  // MCP 서버 동기화 (도구 재발견)
  syncMCPServer: async (serverId) => {
    set({ mcpLoading: true, mcpError: null })
    try {
      const result = await apiClient.syncMCPServer(serverId)
      if (result.success) {
        // 서버 목록 Refresh
        await get().loadMCPServers()
      }
      set({ mcpLoading: false })
      return result
    } catch (error) {
      console.error('Failed to sync MCP server:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ mcpError: errorMessage, mcpLoading: false })
      throw error
    }
  },

  // MCP 서버 Info 업데이트
  updateMCPServer: async (serverId, updates) => {
    set({ mcpLoading: true, mcpError: null })
    try {
      const result = await apiClient.updateMCPServer(serverId, updates)
      if (result.success) {
        await get().loadMCPServers()
      }
      set({ mcpLoading: false })
      return result
    } catch (error) {
      console.error('Failed to update MCP server:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ mcpError: errorMessage, mcpLoading: false })
      throw error
    }
  },

  // MCP 서버 Delete
  removeMCPServer: async (serverId) => {
    set({ mcpLoading: true, mcpError: null })
    try {
      const result = await apiClient.removeMCPServer(serverId)
      if (result.success) {
        // 서버 목록 Refresh
        await get().loadMCPServers()
        // Select된 서버가 Delete된 서버라면 Clear selection
        if (get().selectedMCPServer?.id === serverId) {
          set({ selectedMCPServer: null })
        }
      }
      set({ mcpLoading: false })
      return result
    } catch (error) {
      console.error('Failed to remove MCP server:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ mcpError: errorMessage, mcpLoading: false })
      throw error
    }
  },

  // MCP 연결 테스트
  testMCPConnection: async (provider) => {
    try {
      const result = await apiClient.testMCPConnection({ ...provider })
      return toMCPConnectionTestResult(result)
    } catch (error) {
      console.error('MCP connection test failed:', error)
      throw error
    }
  },

  // MCP 도구 등록
  registerMCPToolDefinitions: async (tools) => {
    try {
      const result = await apiClient.registerMCPTools(tools)
      if (result.success) {
        // 서버 목록 Refresh
        await get().loadMCPServers()
      }
      return result
    } catch (error) {
      console.error('Failed to register MCP tools:', error)
      throw error
    }
  },

  // MCP 서버 Select
  selectMCPServer: (server) => set({ selectedMCPServer: server }),

  // MCP 에러 클리어
  clearMCPError: () => set({ mcpError: null }),
})
