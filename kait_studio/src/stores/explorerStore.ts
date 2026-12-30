/**
 * Explorer Store - 사이드바 데이터 관리
 *
 * Organic Sync 지원:
 * - 낙관적 업데이트 (Optimistic UI) 메서드 제공
 * - SSE 이벤트 수신 시 즉각적인 UI 반영
 */
import type { StateCreator } from 'zustand'

import {
  clearPersistedCurrentAIId,
  persistCurrentAIId,
  readPersistedCurrentAIId,
} from '../services/currentAISelection'

// ============================================
// Types
// ============================================

export interface AIInstance {
  ai_instance_id?: string
  name: string
  isNew?: boolean
  [key: string]: unknown
}

export interface Processor {
  processor_id?: string
  name: string
  isNew?: boolean
  [key: string]: unknown
}

export interface Tool {
  tool_id?: string
  name: string
  isNew?: boolean
  [key: string]: unknown
}

export interface Filter {
  filter_id: string
  name: string
  [key: string]: unknown
}

export interface RefreshTriggers {
  tools: number
  processors: number
  aiInstances: number
  all: number
}

export type RefreshDataType = 'tools' | 'processors' | 'aiInstances' | 'all'

export interface ExplorerState {
  aiInstances: AIInstance[]
  processors: Processor[]
  tools: Tool[]
  filters: Filter[]
  currentAI: AIInstance | null
  refreshTriggers: RefreshTriggers
}

export interface ExplorerActions {
  setAiInstances: (aiInstances: AIInstance[]) => void
  setProcessors: (processors: Processor[]) => void
  setTools: (tools: Tool[]) => void
  setFilters: (filters: Filter[]) => void
  setCurrentAI: (ai: AIInstance | null) => void
  addTool: (tool: Tool) => void
  updateTool: (toolId: string, updates: Partial<Tool>) => void
  removeTool: (toolId: string) => void
  addProcessor: (processor: Processor) => void
  updateProcessor: (processorId: string, updates: Partial<Processor>) => void
  removeProcessor: (processorId: string) => void
  addAIInstance: (aiInstance: AIInstance) => void
  updateAIInstance: (aiInstanceId: string, updates: Partial<AIInstance>) => void
  removeAIInstance: (aiInstanceId: string) => void
  triggerRefresh: (dataType?: RefreshDataType) => void
  refreshTools: () => void
  refreshProcessors: () => void
  refreshAIInstances: () => void
  refreshAll: () => void
}

export type ExplorerStore = ExplorerState & ExplorerActions

type AnyRecord = Record<string, unknown>

function normalizeAIInstanceId(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function findMatchingAIInstance(aiInstances: AIInstance[], aiInstanceId: unknown): AIInstance | undefined {
  const normalizedId = normalizeAIInstanceId(aiInstanceId)
  if (!normalizedId) return undefined
  return aiInstances.find((ai) => normalizeAIInstanceId(ai.ai_instance_id) === normalizedId)
}

function hasSameShallowRecord(left: AnyRecord, right: AnyRecord): boolean {
  if (Object.is(left, right)) return true
  if (left === null || right === null || typeof left !== 'object' || typeof right !== 'object') {
    return false
  }

  const leftKeys = Object.keys(left)
  const rightKeys = Object.keys(right)
  if (leftKeys.length !== rightKeys.length) return false

  for (const key of leftKeys) {
    if (!Object.prototype.hasOwnProperty.call(right, key)) return false
    if (left[key] !== right[key]) return false
  }

  return true
}

function hasSameShallowCollection<T extends AnyRecord>(
  prev: T[],
  next: T[],
  getId: (item: T) => string
): boolean {
  if (prev === next) return true
  if (prev.length !== next.length) return false

  for (let index = 0; index < prev.length; index += 1) {
    const current = prev[index]
    const incoming = next[index]
    if (getId(current) !== getId(incoming)) return false
    if (!hasSameShallowRecord(current, incoming)) return false
  }

  return true
}

// ============================================
// Slice Creator
// ============================================

export const createExplorerSlice: StateCreator<ExplorerStore, [], [], ExplorerStore> = (set, get) => ({
  // Explorer 데이터
  aiInstances: [],
  processors: [],
  tools: [],
  filters: [],

  setAiInstances: (aiInstances) =>
    set((state) => {
      const normalized = Array.isArray(aiInstances) ? aiInstances : []
      const currentId = normalizeAIInstanceId(state.currentAI?.ai_instance_id)
      const persistedId = currentId ? '' : normalizeAIInstanceId(readPersistedCurrentAIId())
      const lookupId = currentId || persistedId
      const matched = findMatchingAIInstance(normalized, lookupId)
      const shouldRestoreFromPersisted = !currentId && Boolean(persistedId)
      const shouldClearPersistedSelection = Boolean(lookupId) && !matched

      if (shouldClearPersistedSelection) {
        clearPersistedCurrentAIId()
      } else if (shouldRestoreFromPersisted && matched) {
        persistCurrentAIId(matched.ai_instance_id ?? null)
      }

      const nextStateCurrentAI = (() => {
        if (!lookupId) return state.currentAI
        if (!matched) return null
        if (!state.currentAI) return matched

        const nextCurrentAI = { ...state.currentAI, ...matched }
        return hasSameShallowRecord(state.currentAI, nextCurrentAI as AnyRecord)
          ? state.currentAI
          : nextCurrentAI
      })()

      if (hasSameShallowCollection(state.aiInstances, normalized, (ai) => ai.ai_instance_id || '')) {
        if (Object.is(state.currentAI, nextStateCurrentAI)) return {}
        return { currentAI: nextStateCurrentAI }
      }

      return {
        aiInstances: normalized,
        currentAI: nextStateCurrentAI,
      }
    }),
  setProcessors: (processors) =>
    set((state) => {
      const normalized = Array.isArray(processors) ? processors : []
      if (hasSameShallowCollection(state.processors as AnyRecord[], normalized as AnyRecord[], (processor) => (
        String((processor as AnyRecord).processor_id || '')
      ))) {
        return {}
      }
      return { processors: normalized }
    }),
  setTools: (tools) =>
    set((state) => {
      const normalized = Array.isArray(tools) ? tools : []
      if (hasSameShallowCollection(state.tools as AnyRecord[], normalized as AnyRecord[], (tool) => (
        String((tool as AnyRecord).tool_id || (tool as AnyRecord).name || '')
      ))) {
        return {}
      }
      return { tools: normalized }
    }),
  setFilters: (filters) =>
    set((state) => {
      const normalized = Array.isArray(filters) ? filters : []
      if (hasSameShallowCollection(state.filters as AnyRecord[], normalized as AnyRecord[], (filter) => (
        String((filter as AnyRecord).filter_id || (filter as AnyRecord).name || '')
      ))) {
        return {}
      }
      return { filters: normalized }
    }),

  // 현재 AI 인스턴스
  currentAI: null,
  setCurrentAI: (ai) => {
    if (ai?.ai_instance_id) {
      persistCurrentAIId(ai.ai_instance_id)
    }
    set({ currentAI: ai })
  },

  // ========================================
  // Organic Sync: 낙관적 업데이트 메서드
  // SSE 이벤트 수신 시 즉각적인 UI 반영
  // ========================================

  /**
   * 도구 Add (낙관적 업데이트)
   */
  addTool: (tool) => set((state) => ({
    tools: [...state.tools, { ...tool, isNew: true }]
  })),

  /**
   * 도구 업데이트 (낙관적 업데이트)
   */
  updateTool: (toolId, updates) => set((state) => ({
    tools: state.tools.map(tool =>
      (tool.tool_id === toolId || tool.name === toolId)
        ? { ...tool, ...updates }
        : tool
    )
  })),

  /**
   * 도구 제거 (낙관적 업데이트)
   */
  removeTool: (toolId) => set((state) => ({
    tools: state.tools.filter(tool =>
      tool.tool_id !== toolId && tool.name !== toolId
    )
  })),

  /**
   * 프로세서 Add (낙관적 업데이트)
   */
  addProcessor: (processor) => set((state) => ({
    processors: [...state.processors, { ...processor, isNew: true }]
  })),

  /**
   * 프로세서 업데이트 (낙관적 업데이트)
   */
  updateProcessor: (processorId, updates) => set((state) => {
    let matched = false
    const processors = state.processors.map((processor) => {
      if (processor.processor_id !== processorId) return processor
      matched = true
      return { ...processor, ...updates, processor_id: processorId }
    })

    if (!matched) {
      processors.unshift({
        ...(updates as Partial<Processor>),
        processor_id: processorId,
        name: typeof (updates as Partial<Processor>).name === 'string'
          ? (updates as Partial<Processor>).name as string
          : processorId,
      })
    }

    return { processors }
  }),

  /**
   * 프로세서 제거 (낙관적 업데이트)
   */
  removeProcessor: (processorId) => set((state) => ({
    processors: state.processors.filter(p => p.processor_id !== processorId)
  })),

  /**
   * AI 인스턴스 Add (낙관적 업데이트)
   */
  addAIInstance: (aiInstance) => set((state) => ({
    aiInstances: [...state.aiInstances, { ...aiInstance, isNew: true }]
  })),

  /**
   * AI 인스턴스 업데이트 (낙관적 업데이트)
   */
  updateAIInstance: (aiInstanceId, updates) => set((state) => {
    const normalizedId = String(aiInstanceId || '').trim()
    if (!normalizedId) return {}

    let matched = false
    const nextAIInstances = state.aiInstances.map((ai) => {
      if (ai.ai_instance_id !== normalizedId) return ai
      matched = true
      return { ...ai, ...updates, ai_instance_id: normalizedId }
    })

    if (!matched) {
      nextAIInstances.unshift({
        ...(updates as AIInstance),
        ai_instance_id: normalizedId,
      })
    }

    const nextCurrentAI =
      state.currentAI?.ai_instance_id === normalizedId
        ? { ...state.currentAI, ...updates, ai_instance_id: normalizedId }
        : state.currentAI

    return {
      aiInstances: nextAIInstances,
      currentAI: nextCurrentAI,
    }
  }),

  /**
   * AI 인스턴스 제거 (낙관적 업데이트)
   */
  removeAIInstance: (aiInstanceId) => set((state) => {
    const normalizedId = normalizeAIInstanceId(aiInstanceId)
    const persistedId = normalizeAIInstanceId(readPersistedCurrentAIId())

    if (normalizedId && persistedId === normalizedId) {
      clearPersistedCurrentAIId()
    }

    return {
      aiInstances: state.aiInstances.filter(ai => ai.ai_instance_id !== aiInstanceId),
      currentAI:
        state.currentAI?.ai_instance_id === aiInstanceId
          ? null
          : state.currentAI,
    }
  }),

  // ========================================
  // 데이터 Refresh 트리거 시스템
  // ChatPanel 등에서 도구/AI/프로세서 변경 시 Sidebar 자동 갱신
  // ========================================

  // Refresh 트리거 카운터들
  refreshTriggers: {
    tools: 0,
    processors: 0,
    aiInstances: 0,
    all: 0,
  },

  /**
   * 특정 데이터 타입의 Refresh 트리거
   */
  triggerRefresh: (dataType: RefreshDataType = 'all') => {
    set((state) => ({
      refreshTriggers: {
        ...state.refreshTriggers,
        [dataType]: state.refreshTriggers[dataType] + 1,
        ...(dataType === 'all' ? {
          tools: state.refreshTriggers.tools + 1,
          processors: state.refreshTriggers.processors + 1,
          aiInstances: state.refreshTriggers.aiInstances + 1,
        } : {}),
      },
    }))
  },

  /**
   * 도구 Refresh 트리거 (편의 함수)
   */
  refreshTools: () => get().triggerRefresh('tools'),

  /**
   * 프로세서 Refresh 트리거 (편의 함수)
   */
  refreshProcessors: () => get().triggerRefresh('processors'),

  /**
   * AI 인스턴스 Refresh 트리거 (편의 함수)
   */
  refreshAIInstances: () => get().triggerRefresh('aiInstances'),

  /**
   * 전체 Refresh 트리거 (편의 함수)
   */
  refreshAll: () => get().triggerRefresh('all'),
})
