import type { ExecutorConfig, LongInputExternalizationSchema } from '../../../api/client'

export type LongInputExternalizationEditableField = 'enabled' | 'threshold_bytes'

export interface LongInputExternalizationSettings {
  enabled: boolean
  thresholdBytes: number
  thresholdOverridden: boolean
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function finiteInteger(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null
  return Math.trunc(value)
}

export function readLongInputExternalizationSettings(
  config: ExecutorConfig,
  schema: LongInputExternalizationSchema,
): LongInputExternalizationSettings {
  const customSettings = isRecord(config.custom_settings) ? config.custom_settings : {}
  const rawNamespace = customSettings.long_input_externalization
  const namespace = isRecord(rawNamespace) ? rawNamespace : {}
  const rawThreshold = finiteInteger(namespace.threshold_bytes)
  const minThreshold = finiteInteger(schema.threshold_bytes.min) ?? schema.threshold_bytes.default
  const maxThreshold = finiteInteger(schema.threshold_bytes.max) ?? schema.hard_cap_bytes.default
  const thresholdOverridden = rawThreshold !== null && rawThreshold >= minThreshold && rawThreshold <= maxThreshold

  return {
    enabled: typeof namespace.enabled === 'boolean'
      ? namespace.enabled
      : schema.enabled.default,
    thresholdBytes: thresholdOverridden
      ? rawThreshold
      : schema.threshold_bytes.default,
    thresholdOverridden,
  }
}

export function updateLongInputExternalizationSetting(
  config: ExecutorConfig,
  schema: LongInputExternalizationSchema,
  field: LongInputExternalizationEditableField,
  value: boolean | number | null,
): ExecutorConfig {
  const previousCustomSettings = isRecord(config.custom_settings) ? config.custom_settings : {}
  const rawNamespace = previousCustomSettings.long_input_externalization
  const previousNamespace = isRecord(rawNamespace) ? rawNamespace : {}
  const nextNamespace: Record<string, unknown> = { ...previousNamespace }

  if (field === 'enabled') {
    if (typeof value === 'boolean') {
      nextNamespace.enabled = value
    } else {
      delete nextNamespace.enabled
    }
  } else {
    const threshold = finiteInteger(value)
    const minThreshold = finiteInteger(schema.threshold_bytes.min) ?? schema.threshold_bytes.default
    const maxThreshold = finiteInteger(schema.threshold_bytes.max) ?? schema.hard_cap_bytes.default
    if (threshold !== null && threshold >= minThreshold && threshold <= maxThreshold) {
      nextNamespace.threshold_bytes = threshold
    } else {
      // Config PUT deep-merges namespaces; explicit null resets the override.
      nextNamespace.threshold_bytes = null
    }
  }

  const nextCustomSettings: Record<string, unknown> = { ...previousCustomSettings }
  if (Object.keys(nextNamespace).length > 0) {
    nextCustomSettings.long_input_externalization = nextNamespace
  } else {
    delete nextCustomSettings.long_input_externalization
  }

  return {
    ...config,
    custom_settings: nextCustomSettings,
  }
}
