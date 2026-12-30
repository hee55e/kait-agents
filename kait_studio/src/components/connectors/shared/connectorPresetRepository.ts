import apiClient from '../../../api/client'
import type { ConnectorConfigPreset, ConnectorConfigPresetCollection, ConnectorPresetContents } from '../../../api/connectorConfigPresets.contract'
import type { ConnectorPresetRecord, ConnectorPresetRepository } from '../ConnectorPresetToolbar'
import type { ConnectorPresetSnapshot } from './connectorPresetDraft'
import { copyPortableToolExposurePolicy } from './toolExposurePolicy'

export const toPresetContents = (snapshot: ConnectorPresetSnapshot): ConnectorPresetContents => ({
  allowed_tools: snapshot.allowed_tools,
  connector_configs: snapshot.connector_settings,
  ...(snapshot.tool_exposure_policy ? { tool_exposure_policy: copyPortableToolExposurePolicy(snapshot.tool_exposure_policy, snapshot.allowed_tools) } : {}),
})
export const fromPresetContents = (contents: ConnectorPresetContents): ConnectorPresetSnapshot => ({
  allowed_tools: contents.allowed_tools,
  connector_settings: contents.connector_configs,
  ...(contents.tool_exposure_policy ? { tool_exposure_policy: contents.tool_exposure_policy } : {}),
})
const project = (row: ConnectorConfigPreset, collection: ConnectorConfigPresetCollection): ConnectorPresetRecord => ({
  preset_id: row.preset_id,
  name: row.name,
  description: row.description,
  snapshot: fromPresetContents(row.contents),
  is_default: row.preset_id === collection.default_preset_id,
  exclusions: row.exclusions.map(x => `${x.path} (${x.code})`),
  warnings: row.warnings.map(x => `${x.path} (${x.code})`),
})
function requireRecord(collection: ConnectorConfigPresetCollection, id: string): ConnectorPresetRecord {
  const row = collection.presets.find(x => x.preset_id === id)
  if (!row) throw new Error('Preset response did not contain the saved snapshot.')
  return project(row, collection)
}

/** Stable, uncached user-scoped facade; all canonical filtering remains backend-owned. */
export const connectorPresetRepository: ConnectorPresetRepository = {
  async list() {
    const collection = await apiClient.listConnectorConfigPresets()
    return collection.presets.map(row => project(row, collection))
  },
  async create(value) {
    const collection = await apiClient.createConnectorConfigPreset({ name: value.name, description: value.description, contents: toPresetContents(value.snapshot) })
    const row = collection.presets.find(x => x.name === value.name)
    if (!row) throw new Error('Preset response did not contain the created snapshot.')
    return project(row, collection)
  },
  async update(id, value) {
    const collection = value.is_default !== undefined
      ? await apiClient.setDefaultConnectorConfigPreset(value.is_default ? id : null)
      : await apiClient.updateConnectorConfigPreset(id, {
        ...(value.name !== undefined ? { name: value.name } : {}),
        ...(value.description !== undefined ? { description: value.description } : {}),
        ...(value.snapshot ? { contents: toPresetContents(value.snapshot) } : {}),
      })
    return requireRecord(collection, id)
  },
  async remove(id) { await apiClient.deleteConnectorConfigPreset(id) },
  async preview(id, draft, mode) {
    const result = await apiClient.previewConnectorConfigPreset({ preset_id: id, target: toPresetContents(draft), mode })
    return { snapshot: fromPresetContents(result.contents), exclusions: result.exclusions.map(x => `${x.path} (${x.code})`), warnings: result.warnings.map(x => `${x.path} (${x.code})`) }
  },
}
