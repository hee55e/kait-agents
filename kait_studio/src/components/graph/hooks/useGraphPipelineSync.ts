import { useCallback } from 'react'
import { shallow } from 'zustand/shallow'
import apiClient from '../../../api/client'
import { useVFSStore } from '../../../features/vfs/store/useVFSStore'
import useGraphStoreContext, { useGraphStoreApi } from '@/components/graph/state/useGraphStoreContext'

type SaveReason = 'toolbar' | 'context_menu' | 'design_to_code' | 'manual'

interface SaveGraphPipelineOptions {
  force?: boolean
  reason?: SaveReason
}

interface SaveGraphPipelineResult {
  saved: boolean
  skipped: 'no_ai' | 'unchanged' | null
}

interface GraphPipelineSyncAI {
  ai_instance_id?: string
  cognitive_pipeline?: unknown
  [key: string]: unknown
}

interface UseGraphPipelineSyncOptions {
  currentAIOverride?: GraphPipelineSyncAI | null
  syncCurrentAIStore?: boolean
}

const pipelineSignatureByAI = new Map<string, string>()
const inFlightSaveByAI = new Map<string, Promise<void>>()

const buildPipelineSignature = (pipeline: unknown): string => {
  try {
    return JSON.stringify(pipeline ?? null)
  } catch {
    return ''
  }
}

const ensureBaselineSignature = (aiId: string, pipeline: unknown): void => {
  if (pipelineSignatureByAI.has(aiId)) return
  pipelineSignatureByAI.set(aiId, buildPipelineSignature(pipeline))
}

export const primeGraphPipelineSignature = (
  aiId: string | null | undefined,
  pipeline: unknown
): void => {
  if (!aiId) return
  pipelineSignatureByAI.set(aiId, buildPipelineSignature(pipeline))
}

export function useGraphPipelineSync(options: UseGraphPipelineSyncOptions = {}) {
  const shouldSyncCurrentAIStore = options.syncCurrentAIStore !== false
  const graphStoreApi = useGraphStoreApi()
  const currentAIFromStore = useGraphStoreContext(
    useCallback((state: any) => (options.currentAIOverride ? null : state.currentAI), [options.currentAIOverride]),
    shallow
  )
  const exportGraph = useGraphStoreContext((state) => state.exportGraph)
  const currentAI = options.currentAIOverride || currentAIFromStore
  const invalidateSync = useVFSStore((state) => state.invalidateSync)

  const saveGraphPipeline = useCallback(
    async (options: SaveGraphPipelineOptions = {}): Promise<SaveGraphPipelineResult> => {
      if (!currentAI?.ai_instance_id) {
        return { saved: false, skipped: 'no_ai' }
      }

      const aiId = currentAI.ai_instance_id
      ensureBaselineSignature(aiId, currentAI.cognitive_pipeline)

      const pipeline = exportGraph()
      const nextSignature = buildPipelineSignature(pipeline)

      if (!options.force && pipelineSignatureByAI.get(aiId) === nextSignature) {
        return { saved: false, skipped: 'unchanged' }
      }

      const inFlight = inFlightSaveByAI.get(aiId)
      if (inFlight) {
        await inFlight
        if (!options.force && pipelineSignatureByAI.get(aiId) === nextSignature) {
          return { saved: false, skipped: 'unchanged' }
        }
      }

      const savePromise = (async () => {
        await apiClient.updateAIInstancePipeline(aiId, pipeline as any)
        pipelineSignatureByAI.set(aiId, nextSignature)

        if (shouldSyncCurrentAIStore) {
          const state = graphStoreApi.getState() as any
          const latestAI = state.currentAI
          if (latestAI?.ai_instance_id === aiId) {
            state.setCurrentAI({
              ...latestAI,
              cognitive_pipeline: pipeline,
            })
          }
        }

        invalidateSync(aiId, options.reason || 'manual')
      })()

      inFlightSaveByAI.set(aiId, savePromise)
      try {
        await savePromise
        return { saved: true, skipped: null }
      } finally {
        if (inFlightSaveByAI.get(aiId) === savePromise) {
          inFlightSaveByAI.delete(aiId)
        }
      }
    },
    [currentAI, exportGraph, graphStoreApi, invalidateSync, shouldSyncCurrentAIStore]
  )

  return {
    saveGraphPipeline,
  }
}
