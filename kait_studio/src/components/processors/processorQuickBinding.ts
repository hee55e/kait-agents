/**
 * Standalone quick-binding entry points for processor nodes.
 *
 * The graph node's "N Tools" / "N Filters" chips open only the target modal
 * (Bind Connector Tools / Filter Browser) without mounting the full
 * ProcessorEditor behind it. Selections are persisted directly via the
 * processors API on Apply, then synced back into the store so node badges and
 * open lists refresh.
 */
import { readProcessorPresetDraft, applyProcessorPresetConfig } from '../connectors/shared/connectorPresetProcessor'
import useStore from '../../stores/useStore'
import apiClient from '../../api/client'
import type { ProcessorUnit } from '../../api/aiCore.contract'
import type { ConnectorProfileUseSiteContext, OpenConnectorsModalOptions } from '../../stores/uiStore'
import { buildFilterConfigBindingMap, type FilterConfigBindingSource } from './filterConfigBinding'

export interface QuickBindingProcessorSnapshot {
  processor_id: string
  name?: string
  config?: Record<string, unknown>
  perception_pipeline?: string[]
  allowed_tools?: string[]
  connectorProfileUseSiteContext?: ConnectorProfileUseSiteContext | null
}

interface QuickBindingStore {
  processors: Array<{ processor_id: string }>
  setProcessors: (processors: unknown[]) => void
  refreshProcessors?: () => void
  openProcessorSkillBinding: (processorId: string) => void
  initToolSelection: (tools: string[]) => void
  openConnectorsModal: (options?: OpenConnectorsModalOptions) => void
  loadAllFilters: (force?: boolean) => Promise<Record<string, FilterConfigBindingSource[]>>
  initFilterSelection: (
    filterIds: string[],
    configs: Record<string, unknown>,
    initialTools?: string[]
  ) => void
  openFilterBrowser: (
    mode: string,
    callback: (filterIds: string[], configs: Record<string, unknown>, selectedTools?: string[]) => void,
    processorId?: string | null
  ) => void
}

function getQuickBindingStore(): QuickBindingStore {
  return useStore.getState() as unknown as QuickBindingStore
}

function syncUpdatedProcessor(updated: ProcessorUnit) {
  const state = getQuickBindingStore()
  const processors = Array.isArray(state.processors) ? state.processors : []
  state.setProcessors(
    processors.map((item) =>
      item.processor_id === updated.processor_id ? { ...item, ...updated } : item
    )
  )
  state.refreshProcessors?.()
}

async function persistProcessorUpdate(
  processorId: string,
  payload: Parameters<typeof apiClient.updateProcessor>[1]
) {
  try {
    const updated = await apiClient.updateProcessor(processorId, payload)
    syncUpdatedProcessor(updated)
  } catch (error) {
    console.error('[processorQuickBinding] Failed to persist processor update:', error)
  }
}

/** Open the connector tool binding modal for a processor, standalone. */
export function openProcessorToolBinding(processor: QuickBindingProcessorSnapshot) {
  const state = getQuickBindingStore()
  state.initToolSelection(processor.allowed_tools || [])
  state.openConnectorsModal({
    mode: 'processor_tool_binding',
    processorId: processor.processor_id,
    processorName: processor.name || null,
    connectorProfileUseSiteContext: processor.connectorProfileUseSiteContext || null,
    presetDraft: readProcessorPresetDraft(processor.allowed_tools || [], processor.config || {}),
    callback: async (selectedTools, presetDraft) => {
      if (!Array.isArray(selectedTools)) return
      const latest = presetDraft ? await apiClient.getProcessor(processor.processor_id) : null
      const updated = await apiClient.updateProcessor(processor.processor_id, {
        allowed_tools: selectedTools,
        ...(presetDraft ? { config: applyProcessorPresetConfig(latest?.config || {}, presetDraft) } : {}),
      })
      syncUpdatedProcessor(updated)
    },
  })
}

/** Open the skill binding modal for a processor, standalone. */
export function openProcessorSkillBinding(processor: QuickBindingProcessorSnapshot) {
  getQuickBindingStore().openProcessorSkillBinding(processor.processor_id)
}

/** Open the filter selection modal for a processor, standalone. */
export async function openProcessorFilterBinding(processor: QuickBindingProcessorSnapshot) {
  const state = getQuickBindingStore()

  let groupedFilters: Record<string, FilterConfigBindingSource[]> = {}
  try {
    groupedFilters = await state.loadAllFilters()
  } catch (error) {
    // Binding map falls back to `${filterType}_filter` keys; the modal itself
    // surfaces the load error state.
    console.error('[processorQuickBinding] Failed to load filters:', error)
  }

  const bindingMap = buildFilterConfigBindingMap(groupedFilters)
  const processorConfig = processor.config || {}

  const extractedConfigs: Record<string, unknown> = {}
  Object.entries(bindingMap).forEach(([filterType, binding]) => {
    const candidateKeys = [binding.primaryKey, ...binding.aliases]
    const matchedKey = candidateKeys.find(
      (key) => Object.prototype.hasOwnProperty.call(processorConfig, key) && processorConfig[key] != null
    )
    if (matchedKey) {
      extractedConfigs[filterType] = processorConfig[matchedKey]
    }
  })

  state.initFilterSelection(
    processor.perception_pipeline || [],
    extractedConfigs,
    processor.allowed_tools || []
  )
  state.openFilterBrowser('select', (selectedFilterIds, filterConfigs, selectedTools) => {
    const updatedConfig: Record<string, unknown> = { ...processorConfig }
    Object.entries(filterConfigs).forEach(([filterType, cfg]) => {
      const binding = bindingMap[filterType]
      const fallbackKey = filterType ? `${filterType}_filter` : ''
      const configKey = binding?.primaryKey || fallbackKey
      if (configKey) {
        updatedConfig[configKey] = cfg
      }
    })
    void persistProcessorUpdate(processor.processor_id, {
      perception_pipeline: selectedFilterIds,
      config: updatedConfig,
      allowed_tools: Array.isArray(selectedTools) ? selectedTools : processor.allowed_tools || [],
    })
  }, processor.processor_id)
}
