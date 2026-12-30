import type { ProcessorUnit } from './aiCore.contract'

export interface ProcessorConfigPreset {
  preset_id: string
  name: string
  config: Record<string, unknown>
  created_at: string
  updated_at: string
}

export interface ProcessorConfigPresetCollection {
  presets: ProcessorConfigPreset[]
  active_preset_id: string | null
}

export interface ProcessorConfigPresetActivationResult {
  processor: ProcessorUnit
  presets: ProcessorConfigPresetCollection
}
