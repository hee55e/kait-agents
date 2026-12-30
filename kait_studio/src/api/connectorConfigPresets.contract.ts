import type { PortableToolExposurePolicy } from '../components/connectors/shared/toolExposurePolicy'
import type { ConnectorProfileEntries } from './connectorProfiles.contract'

/** User snapshot assets, distinct from live AI ConnectorProfile assignments. */
export interface ConnectorPresetContents {
  allowed_tools: string[]
  connector_configs: ConnectorProfileEntries
  tool_exposure_policy?: PortableToolExposurePolicy
}
export interface ConnectorPresetIssue { path: string; code: string }
export interface ConnectorPresetResult {
  contents: ConnectorPresetContents
  exclusions: ConnectorPresetIssue[]
  warnings: ConnectorPresetIssue[]
}
export interface ConnectorConfigPreset extends ConnectorPresetResult {
  preset_id: string
  name: string
  description: string | null
  created_at: string
  updated_at: string
}
export interface ConnectorConfigPresetCollection {
  presets: ConnectorConfigPreset[]
  default_preset_id: string | null
}
export interface ConnectorConfigPresetWrite {
  name: string
  description?: string | null
  contents: ConnectorPresetContents
  source_processor_id?: string | null
}
