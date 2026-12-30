import { createWithEqualityFn } from 'zustand/traditional'
import apiClient from '../api/client'
import { translate } from '../locales'
import type { SSEEvent } from '../api/conversationCorpus.contract'
import type { PipelineGraph } from '../api/aiCore.contract'
import type { CognitivePipeline } from './graphStore'

// ============================================
// Types
// ============================================

export interface RunOutput {
  output?: unknown
  error?: string
  processing_time_ms?: number
  node_outputs?: Record<string, unknown>
  events?: SSEEvent[]
  complete: boolean
}

type ExecutablePipeline = PipelineGraph | CognitivePipeline

interface ExecutionState {
  running: boolean
  runOutput: RunOutput | null
  showRunPanel: boolean
  
  // Actions
  setRunning: (running: boolean) => void
  setShowRunPanel: (show: boolean) => void
  runGraph: (pipeline: ExecutablePipeline | null | undefined, testInput: string) => Promise<void>
  resetRunState: () => void
}

// ============================================
// Store Implementation
// ============================================

const useExecutionStore = createWithEqualityFn<ExecutionState>((set, get) => ({
  running: false,
  runOutput: null,
  showRunPanel: false,

  setRunning: (running) => set({ running }),
  setShowRunPanel: (show) => set({ showRunPanel: show }),
  
  resetRunState: () => set({ running: false, runOutput: null }),

  runGraph: async (pipeline, testInput) => {
    if (!testInput.trim()) {
      set({ showRunPanel: true })
      return
    }

    set({ running: true, runOutput: null })

    try {
      if (!pipeline?.nodes || Object.keys(pipeline.nodes).length === 0) {
        throw new Error(translate('processorEditor.systemOne.run.noNodes'))
      }

      let output = ''
      const events: SSEEvent[] = []
      let terminalReceived = false
      let failed = false

      // 스트리밍 콜백
      const handleEvent = (event: SSEEvent) => {
        events.push(event)
        if (failed || terminalReceived) return
        if (['error', 'processor_error', 'pipeline_error', 'node_error', 'pipeline_interrupted'].includes(event.event)) {
          const data = event.data as { error?: string; message?: string; reason?: string }
          failed = true
          set({ runOutput: { error: data?.error || data?.message || data?.reason || translate('processorEditor.systemOne.run.failed'), events, complete: true } })
          return
        }
        if (event.event === 'content_chunk' || event.event === 'llm_token') {
          const data = event.data as { content?: string; delta?: { text?: string } }
          output += data?.delta?.text ?? data?.content ?? ''
          
          // 실시간 업데이트: 전체 Store가 아니라 runOutput만 교체
          // 리렌더링 범위: useExecutionStore(state => state.runOutput) 구독자만
          set({ 
            runOutput: { 
              output, 
              events: [...events], // 참조 변경을 위해 Copy
              complete: false 
            } 
          })
        } else if (event.event === 'graph_test_complete') {
          terminalReceived = true
          const data = event.data as { output?: unknown; processing_time_ms?: number; node_outputs?: Record<string, unknown> }
          set({
            runOutput: {
              output: data?.output ?? output,
              processing_time_ms: data?.processing_time_ms,
              node_outputs: data?.node_outputs,
              events,
              complete: true,
            }
          })
        }
      }

      await apiClient.testGraphStream(
        pipeline as PipelineGraph,
        { message: testInput },
        testInput,
        handleEvent
      )
      if (!terminalReceived && !failed) throw new Error(translate('processorEditor.systemOne.run.incomplete'))

    } catch (error) {
      console.error('Run failed:', error)
      const err = error as Error
      set({ 
        runOutput: { 
          error: err.message, 
          complete: true 
        } 
      })
    } finally {
      set({ running: false })
    }
  }
}))

export default useExecutionStore
