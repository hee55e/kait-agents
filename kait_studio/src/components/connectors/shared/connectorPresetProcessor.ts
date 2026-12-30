import type { ConnectorPresetSnapshot } from './connectorPresetDraft'
import { normalizeToolExposurePolicy } from './toolExposurePolicy'
import { isSparseConfigs } from './connectorProfileSparse'
import type { ConnectorProfileEntries } from '../../../api/connectorProfiles.contract'

/** Existing backend preset resolver key; unrelated provider config is never snapshotted. */
export const CONNECTOR_PRESET_CONFIG_KEY = 'connector_preset_configs'
export function readProcessorPresetDraft(allowedTools: readonly string[], config: Record<string, unknown>, options: { editorDraft?: boolean } = {}): ConnectorPresetSnapshot {
  const candidate = config[CONNECTOR_PRESET_CONFIG_KEY]
  const entries: ConnectorProfileEntries = {}
  if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
    for (const [id, entry] of Object.entries(candidate)) {
      if (entry && typeof entry === 'object' && !Array.isArray(entry) && 'configs' in entry && isSparseConfigs(entry.configs)) entries[id] = { configs: structuredClone(entry.configs) }
    }
  }
  return { allowed_tools: [...allowedTools], connector_settings: entries,
    ...(options.editorDraft ? { tool_exposure_policy: normalizeToolExposurePolicy(config.tool_exposure_policy, { compatibilityExpandedTools: allowedTools }) } : {}),
  }
}
export function applyProcessorPresetConfig(config: Record<string, unknown>, draft: ConnectorPresetSnapshot): Record<string, unknown> {
  const updated = { ...config, [CONNECTOR_PRESET_CONFIG_KEY]: structuredClone(draft.connector_settings) }
  if (!draft.tool_exposure_policy) return updated
  // Exposure rules are portable; provider/schema caps remain target-owned.
  const { policy_revision: _revision, ...live } = normalizeToolExposurePolicy(config.tool_exposure_policy)
  return { ...updated, tool_exposure_policy: { ...live, ...structuredClone(draft.tool_exposure_policy) } }
}
