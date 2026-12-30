import {
  AI_NETWORK_CONFIG_ENV_KEY,
  AI_NETWORK_SNAPSHOT_OPTIONS,
  aiNetworkConfigSnapshotFromEnv,
  aiNetworkEditableLeafPaths,
  mergeAINetworkEnumList,
  normalizeAINetworkConfig,
  sameAINetworkLeafValue,
  type AINetworkConfigContract,
  type AINetworkConfigSnapshot,
  type AINetworkFieldSpec,
} from './aiNetworkConfigContract'
import {
  ConfigEnvUnreadableError,
  diffConfigLeaves,
  readConfigEnvSnapshot,
  type ConfigLeafPatch,
} from './connectorConfigEnvPatch'
import { replaceConfigEnvValue, saveConfigEnvLeafPatches } from './connectorConfigEnvStore'
import { findConnectorEnvVariable, listConnectorEnvVariables } from './userEnvStore'

export { ConfigEnvUnreadableError as AINetworkConfigUnreadableError }

export async function loadAINetworkConfigSnapshot(): Promise<AINetworkConfigSnapshot> {
  const variables = await listConnectorEnvVariables()
  return aiNetworkConfigSnapshotFromEnv(
    readConfigEnvSnapshot(findConnectorEnvVariable(variables, AI_NETWORK_CONFIG_ENV_KEY), AI_NETWORK_SNAPSHOT_OPTIONS),
  )
}

export interface SaveAINetworkConfigChangesArgs {
  /** What the panel loaded (normalized). */
  baseline: AINetworkConfigContract
  /**
   * The person's edits applied to `baseline`, NOT re-normalized. The panel
   * shows normalizeAINetworkConfig(edited); passing an already-normalized view
   * here would also save fields that only changed because normalization
   * derived them from another field.
   */
  edited: AINetworkConfigContract
  /** Deprecated leaves the person chose to clear. */
  clearDeprecated?: readonly AINetworkFieldSpec[]
}

export interface SaveAINetworkConfigChangesResult {
  snapshot: AINetworkConfigSnapshot
  changedLeafCount: number
}

/**
 * Leaf patches for exactly what the person changed: a leaf is written only
 * when its edit differs from the baseline, with the value the panel shows.
 * Dependent leaves the runtime re-derives (default/force mode outside a
 * narrowed allow-list, inline cap clipped by the total cap) are left as stored.
 */
export function buildAINetworkConfigPatches({
  baseline,
  edited,
  clearDeprecated = [],
}: SaveAINetworkConfigChangesArgs): ConfigLeafPatch[] {
  const displayed = normalizeAINetworkConfig(edited)
  const paths = aiNetworkEditableLeafPaths(displayed)
  return [
    ...diffConfigLeaves(baseline, edited, paths, { displayed, isSame: sameAINetworkLeafValue }),
    ...clearDeprecated.map((spec) => ({ path: spec.path, remove: true as const })),
  ]
}

/**
 * Save only the changed leaves on top of the value stored right now. Keys this
 * Studio does not know (a newer backend field, an API-authored value) and
 * untouched fields are kept as stored; defaults are never written for fields
 * the person did not change. Refuses to write when the stored value is invalid
 * or unreadable (ConfigEnvUnreadableError).
 */
export async function saveAINetworkConfigChanges(args: SaveAINetworkConfigChangesArgs): Promise<SaveAINetworkConfigChangesResult> {
  const patches = buildAINetworkConfigPatches(args)
  const { raw } = await saveConfigEnvLeafPatches({
    envKey: AI_NETWORK_CONFIG_ENV_KEY,
    patches,
    snapshotOptions: AI_NETWORK_SNAPSHOT_OPTIONS,
    applyOptions: { mergeList: mergeAINetworkEnumList },
  })
  return {
    snapshot: { status: 'ok', raw, config: normalizeAINetworkConfig(raw) },
    changedLeafCount: patches.length,
  }
}

/** Person-confirmed replacement of a broken or unreadable value with runtime defaults (`{}`). */
export async function resetAINetworkConfigToDefaults(): Promise<AINetworkConfigSnapshot> {
  const raw = await replaceConfigEnvValue(AI_NETWORK_CONFIG_ENV_KEY, {})
  return { status: 'ok', raw, config: normalizeAINetworkConfig(raw) }
}
