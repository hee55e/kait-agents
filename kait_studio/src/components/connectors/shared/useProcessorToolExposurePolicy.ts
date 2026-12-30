import { useCallback, useEffect, useRef, useState } from 'react'

import apiClient from '../../../api/client'
import useStore from '../../../stores/useStore'
import {
  createDefaultToolExposurePolicy,
  normalizeToolExposurePolicy,
  type ToolExposurePolicy,
} from './toolExposurePolicy'

interface ProcessorSnapshot {
  processor_id: string
  config?: Record<string, unknown>

  allowed_tools?: string[]
}

export interface ProcessorToolExposurePolicyController {
  policy: ToolExposurePolicy
  loading: boolean
  saving: boolean
  error: string | null
  updatePolicy: (
    mutation: (current: ToolExposurePolicy) => ToolExposurePolicy,
  ) => Promise<boolean>
  reload: () => Promise<void>
}

function readProcessorConfig(processor: unknown): Record<string, unknown> {
  if (!processor || typeof processor !== 'object') return {}
  const config = (processor as ProcessorSnapshot).config
  return config && typeof config === 'object' && !Array.isArray(config) ? config : {}
}


function readProcessorExposurePolicy(processor: unknown): ToolExposurePolicy {
  const snapshot = processor && typeof processor === 'object'
    ? processor as ProcessorSnapshot
    : null
  const config = readProcessorConfig(snapshot)
  const rawPolicy = config.tool_exposure_policy
  return normalizeToolExposurePolicy(rawPolicy, {
    compatibilityExpandedTools: rawPolicy && typeof rawPolicy === 'object'
      ? []
      : snapshot?.allowed_tools || [],
  })
}

/**
 * Processor-owned controller. Exposure updates are immediate and independent
 * from the modal's staged allowed_tools Apply callback.
 */
export function useProcessorToolExposurePolicy(
  processorId: string | null,
): ProcessorToolExposurePolicyController {
  const [policy, setPolicy] = useState<ToolExposurePolicy>(() => createDefaultToolExposurePolicy())
  const [loading, setLoading] = useState(Boolean(processorId))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const policyRef = useRef(policy)
  const mountedRef = useRef(true)
  const activeProcessorIdRef = useRef(processorId)
  const requestRevisionRef = useRef(0)
  const writeQueueRef = useRef<Promise<void>>(Promise.resolve())
  const pendingWriteCountsRef = useRef(new Map<string, number>())

  activeProcessorIdRef.current = processorId

  useEffect(() => {
    policyRef.current = policy
  }, [policy])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      activeProcessorIdRef.current = null
    }
  }, [])

  const commitLocalPolicy = useCallback((nextPolicy: ToolExposurePolicy) => {
    policyRef.current = nextPolicy
    setPolicy(nextPolicy)
  }, [])

  const readPendingWriteCount = useCallback((targetProcessorId: string) => (
    pendingWriteCountsRef.current.get(targetProcessorId) || 0
  ), [])

  const setPendingWriteCount = useCallback((targetProcessorId: string, nextCount: number) => {
    if (nextCount > 0) pendingWriteCountsRef.current.set(targetProcessorId, nextCount)
    else pendingWriteCountsRef.current.delete(targetProcessorId)

    if (mountedRef.current && activeProcessorIdRef.current === targetProcessorId) {
      setSaving(nextCount > 0)
    }
  }, [])

  const reload = useCallback(async () => {
    const requestRevision = ++requestRevisionRef.current
    if (!processorId) {
      commitLocalPolicy(createDefaultToolExposurePolicy())
      setLoading(false)
      setSaving(false)
      setError(null)
      return
    }

    setLoading(true)
    setSaving(readPendingWriteCount(processorId) > 0)
    setError(null)
    try {
      const processor = await apiClient.getProcessor(processorId)
      if (requestRevision !== requestRevisionRef.current) return
      commitLocalPolicy(readProcessorExposurePolicy(processor))
    } catch (loadError) {
      if (requestRevision !== requestRevisionRef.current) return
      setError(loadError instanceof Error ? loadError.message : 'tool_exposure_policy_load_failed')
    } finally {
      if (requestRevision === requestRevisionRef.current) setLoading(false)
    }
  }, [commitLocalPolicy, processorId, readPendingWriteCount])

  useEffect(() => {
    void reload()
    return () => {
      requestRevisionRef.current += 1
    }
  }, [reload])

  const updatePolicy = useCallback((
    mutation: (current: ToolExposurePolicy) => ToolExposurePolicy,
  ): Promise<boolean> => {
    if (!processorId) return Promise.resolve(false)

    const targetProcessorId = processorId
    const rollbackPolicy = policyRef.current
    const optimisticPolicy = normalizeToolExposurePolicy(mutation(rollbackPolicy))
    commitLocalPolicy(optimisticPolicy)
    setPendingWriteCount(targetProcessorId, readPendingWriteCount(targetProcessorId) + 1)
    setError(null)

    const operation = writeQueueRef.current
      .catch(() => undefined)
      .then(async (): Promise<boolean> => {
        let serverPolicy = rollbackPolicy
        try {
          // PUT config merging is caller-owned. Always read the latest processor
          // immediately before each serialized mutation so provider/Skill/editor
          // writes made while the modal is open survive.
          const processor = await apiClient.getProcessor(targetProcessorId)
          const latestConfig = readProcessorConfig(processor)
          serverPolicy = readProcessorExposurePolicy(processor)
          const nextPolicy = normalizeToolExposurePolicy(mutation(serverPolicy))
          const { policy_revision: _serverRevision, ...writablePolicy } = nextPolicy

          const updatedProcessor = await apiClient.updateProcessor(targetProcessorId, {
            config: {
              ...latestConfig,
              tool_exposure_policy: writablePolicy,
            },
          })
          const persistedPolicy = readProcessorExposurePolicy(updatedProcessor)

          if (
            mountedRef.current
            && activeProcessorIdRef.current === targetProcessorId
            && readPendingWriteCount(targetProcessorId) === 1
          ) {
            commitLocalPolicy(persistedPolicy)
          }
          const state = useStore.getState() as { refreshProcessors?: () => void }
          state.refreshProcessors?.()
          return true
        } catch (saveError) {
          if (
            mountedRef.current
            && activeProcessorIdRef.current === targetProcessorId
            && readPendingWriteCount(targetProcessorId) === 1
          ) {
            commitLocalPolicy(serverPolicy)
            setError(saveError instanceof Error ? saveError.message : 'tool_exposure_policy_save_failed')
          }
          return false
        } finally {
          setPendingWriteCount(
            targetProcessorId,
            Math.max(0, readPendingWriteCount(targetProcessorId) - 1),
          )
        }
      })

    writeQueueRef.current = operation.then(() => undefined, () => undefined)
    return operation
  }, [
    commitLocalPolicy,
    processorId,
    readPendingWriteCount,
    setPendingWriteCount,
  ])

  return {
    policy,
    loading,
    saving,
    error,
    updatePolicy,
    reload,
  }
}
