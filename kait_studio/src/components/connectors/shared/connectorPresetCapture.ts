import apiClient from '../../../api/client'
import type { ConnectorProfileUseSiteContext } from '../../../stores/uiStore'
import type { ConnectorPresetSnapshot } from './connectorPresetDraft'
import { fromPresetContents } from './connectorPresetRepository'

/** Backend captures only owned authored settings, never effective auth/env/connection state.
 * An applied unsaved preset is already the current draft; do not overlay persisted overrides on it.
 */
export async function captureConnectorPresetDraft(
  draft: ConnectorPresetSnapshot,
  context: ConnectorProfileUseSiteContext | null,
  processorId?: string | null,
  presetChanged = false,
): Promise<ConnectorPresetSnapshot> {
  const id = context?.processorId || processorId
  if (!id || presetChanged) return structuredClone(draft)
  const result = await apiClient.captureConnectorConfigPreset({
    processor_id: id,
    ...(context ? { ai_instance_id: context.aiInstanceId, ...(context.nodeId ? { node_id: context.nodeId } : {}) } : {}),
  })
  const persisted = fromPresetContents(result.contents)
  return { ...structuredClone(draft), connector_settings: persisted.connector_settings,
    ...(draft.tool_exposure_policy || persisted.tool_exposure_policy
      ? { tool_exposure_policy: draft.tool_exposure_policy ?? persisted.tool_exposure_policy }
      : {}),
  }
}
