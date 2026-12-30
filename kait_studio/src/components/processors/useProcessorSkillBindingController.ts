import { useCallback, useEffect, useRef, useState } from 'react'

import apiClient from '../../api/client'
import {
  loadAvailableSkillsCached,
  type AvailableSkillCatalogItem,
  type AvailableSkillCatalogLimitation,
  type AvailableSkillWorkDomainCatalogFacet,
} from '../../resources/skillDiscoveryResource'
import useStore from '../../stores/useStore'
import {
  isProcessorSkillActive,
  patchProcessorSkillBindingConfig,
  patchProcessorSkillBindingsBulkConfig,
} from './processorEditorConfig'

interface SkillBindingStore {
  processors: Array<{ processor_id: string; config?: Record<string, unknown> }>
  setProcessors: (processors: unknown[]) => void
  refreshProcessors?: () => void
}

export interface ProcessorSkillBindingController {
  config: Record<string, unknown>
  skills: AvailableSkillCatalogItem[]
  limitations: AvailableSkillCatalogLimitation[]
  workDomains: AvailableSkillWorkDomainCatalogFacet[] | null
  loading: boolean
  error: string | null
  pendingSkillName: string | null
  pendingSkillNames: string[]
  bulkPending: boolean
  statusMessage: string | null
  isSkillActive: (skillName: string) => boolean
  toggleSkill: (skillName: string, enabled: boolean) => Promise<void>
  toggleSkillsBulk: (skillNames: string[], mode: 'enable' | 'disable' | 'replace') => Promise<void>
  refresh: () => void
}

function syncProcessorConfigIntoStore(processorId: string, config: Record<string, unknown>) {
  const state = useStore.getState() as unknown as SkillBindingStore
  const processors = Array.isArray(state.processors) ? state.processors : []
  if (typeof state.setProcessors !== 'function') return

  state.setProcessors(
    processors.map((item) =>
      item.processor_id === processorId ? { ...item, config } : item,
    ),
  )
  state.refreshProcessors?.()
}

function processorProjectRootHint(config: Record<string, unknown>): string | null {
  const workspace = config.workspace_filter
  if (!workspace || typeof workspace !== 'object' || Array.isArray(workspace)) return null
  const root = (workspace as Record<string, unknown>).root_path
  return typeof root === 'string' && root.trim() ? root.trim() : null
}

export function useProcessorSkillBindingController(processorId: string): ProcessorSkillBindingController {
  const [config, setConfig] = useState<Record<string, unknown>>({})
  const configRef = useRef<Record<string, unknown>>({})
  const catalogGeneration = useRef(0)
  const [skills, setSkills] = useState<AvailableSkillCatalogItem[]>([])
  const [limitations, setLimitations] = useState<AvailableSkillCatalogLimitation[]>([])
  const [workDomains, setWorkDomains] = useState<AvailableSkillWorkDomainCatalogFacet[] | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [pendingSkillName, setPendingSkillName] = useState<string | null>(null)
  const [pendingSkillNames, setPendingSkillNames] = useState<string[]>([])
  const [bulkPending, setBulkPending] = useState(false)
  const [catalogStale, setCatalogStale] = useState(false)
  const [catalogRevalidating, setCatalogRevalidating] = useState(false)

  const commitConfig = useCallback((nextConfig: Record<string, unknown>) => {
    configRef.current = nextConfig
    setConfig(nextConfig)
  }, [])

  useEffect(() => {
    let cancelled = false
    const generation = ++catalogGeneration.current
    const isCurrent = () => !cancelled && catalogGeneration.current === generation
    setLoading(true)
    setError(null)
    setSkills([])
    setLimitations([])
    setWorkDomains(null)
    commitConfig({})

    apiClient.getProcessor(processorId)
      .then(async (processor) => {
        if (!isCurrent()) return
        const nextConfig = (processor as { config?: Record<string, unknown> }).config || {}
        const projectRoot = processorProjectRootHint(nextConfig)
        commitConfig(nextConfig)
        const catalog = await loadAvailableSkillsCached({ processorId, projectRoot })
        if (!isCurrent()) return
        setSkills((catalog.skills || []) as AvailableSkillCatalogItem[])
        setLimitations((catalog.limitations || []) as AvailableSkillCatalogLimitation[])
        setWorkDomains(catalog.workDomains)
        setCatalogStale(Boolean(catalog.stale))
        setCatalogRevalidating(Boolean(catalog.revalidating))
        if (catalog.stale) {
          setLoading(true)
          return loadAvailableSkillsCached({ force: true, processorId, projectRoot })
            .then((freshCatalog) => {
              if (!isCurrent()) return
              setSkills((freshCatalog.skills || []) as AvailableSkillCatalogItem[])
              setLimitations((freshCatalog.limitations || []) as AvailableSkillCatalogLimitation[])
              setWorkDomains(freshCatalog.workDomains)
              setCatalogStale(false)
              setCatalogRevalidating(false)
            })
            .catch((revalidateError) => {
              console.warn('[ProcessorSkillBinding] Catalog revalidation failed:', revalidateError)
              if (isCurrent()) {
                setCatalogRevalidating(false)
                setError("Couldn't refresh. Showing the last available catalog.")
              }
            })
            .finally(() => {
              if (isCurrent()) setLoading(false)
            })
        }
      })
      .catch((loadError) => {
        console.error('[ProcessorSkillBinding] Failed to load processor Skill binding:', loadError)
        if (isCurrent()) setError('Failed to load processor Skill binding')
      })
      .finally(() => {
        if (isCurrent()) setLoading(false)
      })

    return () => {
      cancelled = true
      catalogGeneration.current += 1
    }
  }, [commitConfig, processorId])

  const refresh = useCallback(() => {
    const generation = ++catalogGeneration.current
    const isCurrent = () => catalogGeneration.current === generation
    const projectRoot = processorProjectRootHint(configRef.current)
    setLoading(true)
    setError(null)
    loadAvailableSkillsCached({ force: true, processorId, projectRoot })
      .then((catalog) => {
        if (!isCurrent()) return
        setSkills((catalog.skills || []) as AvailableSkillCatalogItem[])
        setLimitations((catalog.limitations || []) as AvailableSkillCatalogLimitation[])
        setWorkDomains(catalog.workDomains)
        setCatalogStale(Boolean(catalog.stale))
        setCatalogRevalidating(Boolean(catalog.revalidating))
      })
      .catch((refreshError) => {
        if (!isCurrent()) return
        console.error('[ProcessorSkillBinding] Failed to refresh Skill catalog:', refreshError)
        setError('Failed to load skills catalog')
      })
      .finally(() => { if (isCurrent()) setLoading(false) })
  }, [processorId])

  const isSkillActive = useCallback(
    (skillName: string) => isProcessorSkillActive(config, skillName),
    [config],
  )

  const toggleSkill = useCallback(async (skillName: string, enabled: boolean) => {
    const previousConfig = configRef.current
    const optimisticConfig = patchProcessorSkillBindingConfig(previousConfig, skillName, enabled)
    setPendingSkillName(skillName)
    setError(null)
    commitConfig(optimisticConfig)

    try {
      const binding = await apiClient.setProcessorSkillBinding(skillName, processorId, enabled)
      const confirmedConfig = patchProcessorSkillBindingConfig(previousConfig, skillName, enabled, binding.skills)
      commitConfig(confirmedConfig)
      syncProcessorConfigIntoStore(processorId, confirmedConfig)
    } catch (toggleError) {
      console.error('[ProcessorSkillBinding] Failed to update Skill binding:', toggleError)
      commitConfig(previousConfig)
      setError('Failed to update Skill binding')
    } finally {
      setPendingSkillName(null)
    }
  }, [commitConfig, processorId])

  const toggleSkillsBulk = useCallback(async (
    skillNames: string[],
    mode: 'enable' | 'disable' | 'replace',
  ) => {
    const normalizedNames = Array.from(new Set(
      skillNames.map((name) => String(name || '').trim()).filter(Boolean),
    ))
    const previousConfig = configRef.current
    const optimisticConfig = patchProcessorSkillBindingsBulkConfig(previousConfig, normalizedNames, mode)
    setPendingSkillNames(normalizedNames)
    setBulkPending(true)
    setError(null)
    commitConfig(optimisticConfig)

    try {
      const binding = await apiClient.setProcessorSkillBindingsBulk(processorId, normalizedNames, mode)
      const confirmedConfig = patchProcessorSkillBindingsBulkConfig(previousConfig, normalizedNames, mode, binding.skills)
      commitConfig(confirmedConfig)
      syncProcessorConfigIntoStore(processorId, confirmedConfig)
    } catch (bulkError) {
      console.error('[ProcessorSkillBinding] Failed to update bulk Skill bindings:', bulkError)
      commitConfig(previousConfig)
      setError('Failed to update Skill bindings')
    } finally {
      setPendingSkillNames([])
      setBulkPending(false)
    }
  }, [commitConfig, processorId])

  return {
    config,
    skills,
    limitations,
    workDomains,
    loading,
    error,
    pendingSkillName,
    pendingSkillNames,
    bulkPending,
    statusMessage: catalogStale && catalogRevalidating ? 'Updating Skill catalog…' : null,
    isSkillActive,
    toggleSkill,
    toggleSkillsBulk,
    refresh,
  }
}
