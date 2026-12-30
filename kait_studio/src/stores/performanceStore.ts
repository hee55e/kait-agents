import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { buildChatSessionOpenReport, type ChatSessionOpenReport } from '../components/chat/performance/sessionOpenTraceReport'
import type { StartupTimingSnapshot } from '../utils/startupTiming'

export type QualityPreset = 'ultra' | 'high' | 'medium' | 'low' | 'potato'

export interface PerformanceMetrics {
  fps: number
  frameTime: number
  memoryUsed: number // MB (if available)
  eventsPerSecond: number
  activeAnimations: number
  graphNodeCount: number
  graphEdgeCount: number
}

export interface EventCounters {
  sse_total: number
  sse_last_sec: number
  ws_total: number
  ws_last_sec: number
  render_total: number
  render_last_sec: number
}

export interface PerformanceSettings {
  qualityPreset: QualityPreset
  enableBlur: boolean
  enableShadows: boolean
  enableAnimations: boolean
  enableParticles: boolean
  enableGradients: boolean
  throttleRender: boolean // Limit to 30fps effectively
  showPerformanceOverlay: boolean
  debugDOMDepth: boolean
}

export interface ChatSessionOpenMark {
  key:
    | 'selection_started'
    | 'selection_committed'
    | 'history_resolved'
    | 'preload_complete'
    | 'messages_applied'
    | 'token_recovery_complete'
    | 'session_ready'
    | 'visible_ready'
    | 'cancelled'
    | 'error'
  label: string
  atMs: number
}

export interface ChatSessionOpenSnapshot {
  sessionKey: string
  actionLabel: string | null
  status: 'loading' | 'ready' | 'cancelled' | 'error'
  totalMs: number | null
  historySource: 'memory_cache' | 'durable_cache' | 'fetched_history' | 'local_fallback' | 'live_stream' | null
  historyTotalMs: number | null
  historyFetchMs: number | null
  historyBuildMs: number | null
  preloadMs: number | null
  applyMs: number | null
  tokenRecoveryMs: number | null
  renderReadyMs: number | null
  renderCommitWaitMs: number | null
  messageCount: number | null
  visibleMessageCount: number | null
  hiddenCountAtReady: number | null
  bottleneckKey: 'history_fetch' | 'history_build' | 'preload' | 'apply' | 'token_recovery' | 'render_commit_wait' | null
  bottleneckMs: number | null
  errorMessage: string | null
  marks: ChatSessionOpenMark[]
}

interface PerformanceState {
  metrics: PerformanceMetrics
  counters: EventCounters
  settings: PerformanceSettings
  latestChatSessionOpen: ChatSessionOpenSnapshot | null
  chatSessionOpenHistory: ChatSessionOpenSnapshot[]
  chatSessionOpenReport: ChatSessionOpenReport | null
  latestStartupPerformance: StartupTimingSnapshot | null
  startupPerformanceHistory: StartupTimingSnapshot[]
  
  // Actions
  updateMetrics: (partial: Partial<PerformanceMetrics>) => void
  incrementEventCounter: (type: 'sse' | 'ws' | 'render') => void
  resetSecCounters: () => void
  setQualityPreset: (preset: QualityPreset) => void
  toggleSetting: (key: keyof PerformanceSettings) => void
  setShowPerformanceOverlay: (show: boolean) => void
  setLatestChatSessionOpen: (snapshot: ChatSessionOpenSnapshot | null) => void
  setLatestStartupPerformance: (snapshot: StartupTimingSnapshot | null) => void
}

const QUALITY_PRESETS: Record<QualityPreset, Partial<PerformanceSettings>> = {
  ultra: {
    enableBlur: true,
    enableShadows: true,
    enableAnimations: true,
    enableParticles: true,
    enableGradients: true,
    throttleRender: false,
  },
  high: {
    enableBlur: true, // Reduced blur via CSS var
    enableShadows: true,
    enableAnimations: true,
    enableParticles: false,
    enableGradients: true,
    throttleRender: false,
  },
  medium: {
    enableBlur: false, // Glass -> Solid opacity
    enableShadows: false,
    enableAnimations: true,
    enableParticles: false,
    enableGradients: true, // Simple gradients
    throttleRender: false,
  },
  low: {
    enableBlur: false,
    enableShadows: false,
    enableAnimations: false, // No layout animations
    enableParticles: false,
    enableGradients: false, // Solid colors
    throttleRender: false,
  },
  potato: {
    enableBlur: false,
    enableShadows: false,
    enableAnimations: false,
    enableParticles: false,
    enableGradients: false,
    throttleRender: true, // Skip frames
  },
}

export const usePerformanceStore = create<PerformanceState>()(
  persist(
    (set, _get) => ({
      metrics: {
        fps: 60,
        frameTime: 16.6,
        memoryUsed: 0,
        eventsPerSecond: 0,
        activeAnimations: 0,
        graphNodeCount: 0,
        graphEdgeCount: 0,
      },
      counters: {
        sse_total: 0,
        sse_last_sec: 0,
        ws_total: 0,
        ws_last_sec: 0,
        render_total: 0,
        render_last_sec: 0,
      },
      settings: {
        qualityPreset: 'high',
        enableBlur: true,
        enableShadows: true,
        enableAnimations: true,
        enableParticles: false,
        enableGradients: true,
        throttleRender: false,
        showPerformanceOverlay: false,
        debugDOMDepth: false,
      },
      latestChatSessionOpen: null,
      chatSessionOpenHistory: [],
      chatSessionOpenReport: null,
      latestStartupPerformance: null,
      startupPerformanceHistory: [],

      updateMetrics: (partial) => 
        set((state) => ({ metrics: { ...state.metrics, ...partial } })),

      incrementEventCounter: (type) => 
        set((state) => ({
          counters: {
            ...state.counters,
            [`${type}_total`]: state.counters[`${type}_total` as keyof EventCounters] + 1,
            [`${type}_last_sec`]: state.counters[`${type}_last_sec` as keyof EventCounters] + 1,
          }
        })),

      resetSecCounters: () => 
        set((state) => {
          const totalEvents = state.counters.sse_last_sec + state.counters.ws_last_sec + state.counters.render_last_sec
          return {
            metrics: { ...state.metrics, eventsPerSecond: totalEvents },
            counters: {
              ...state.counters,
              sse_last_sec: 0,
              ws_last_sec: 0,
              render_last_sec: 0,
            }
          }
        }),

      setQualityPreset: (preset) => 
        set((state) => ({
          settings: {
            ...state.settings,
            ...QUALITY_PRESETS[preset],
            qualityPreset: preset
          }
        })),

      toggleSetting: (key) => 
        set((state) => {
          const newSettings = { ...state.settings, [key]: !state.settings[key as keyof PerformanceSettings] }
          // Preset becomes 'custom' if manually toggled, but for simplicity we keep the last preset name or switch to custom logic later
          return { settings: newSettings }
        }),

      setShowPerformanceOverlay: (show) =>
        set((state) => ({ settings: { ...state.settings, showPerformanceOverlay: show } })),

      setLatestChatSessionOpen: (snapshot) =>
        set((state) => {
          const history = (() => {
            if (!snapshot || snapshot.status === 'loading') return state.chatSessionOpenHistory
            const previous = state.chatSessionOpenHistory
            const last = previous[previous.length - 1]
            const shouldReplaceLast = Boolean(
              last
              && last.sessionKey === snapshot.sessionKey
              && last.status === snapshot.status
              && last.totalMs === snapshot.totalMs
            )
            const next = shouldReplaceLast
              ? [...previous.slice(0, -1), snapshot]
              : [...previous, snapshot]
            return next.slice(-30)
          })()
          return {
            latestChatSessionOpen: snapshot,
            chatSessionOpenHistory: history,
            chatSessionOpenReport: buildChatSessionOpenReport(history),
          }
        }),

      setLatestStartupPerformance: (snapshot) =>
        set((state) => ({
          latestStartupPerformance: snapshot,
          startupPerformanceHistory: snapshot?.status === 'ready'
            ? [...state.startupPerformanceHistory, snapshot].slice(-30)
            : state.startupPerformanceHistory,
        }))
    }),
    {
      name: 'kait-performance-settings',
      partialize: (state) => ({ settings: state.settings }), // Persist settings only
    }
  )
)
