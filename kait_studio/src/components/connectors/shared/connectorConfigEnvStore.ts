/**
 * I/O half of the connector policy partial save (pure half: connectorConfigEnvPatch.ts).
 * Reuses the user-env owner (userEnvStore) for every read and write.
 */
import {
  ConfigEnvUnreadableError,
  applyConfigLeafPatches,
  readConfigEnvSnapshot,
  type ApplyConfigLeafPatchOptions,
  type ConfigEnvSnapshotOptions,
  type ConfigLeafPatch,
  type ConfigRecord,
} from './connectorConfigEnvPatch'
import {
  findConnectorEnvVariable,
  listConnectorEnvVariables,
  upsertConnectorEnvVariables,
} from './userEnvStore'

export interface SaveConfigEnvLeafPatchesArgs {
  envKey: string
  patches: readonly ConfigLeafPatch[]
  snapshotOptions?: ConfigEnvSnapshotOptions
  applyOptions?: ApplyConfigLeafPatchOptions
}

export interface SaveConfigEnvLeafPatchesResult {
  raw: ConfigRecord
  written: boolean
}

/**
 * Re-read the stored value, apply the patches, write once. Refuses (and writes
 * nothing) when the stored value is invalid or unreadable.
 */
export async function saveConfigEnvLeafPatches({
  envKey,
  patches,
  snapshotOptions,
  applyOptions,
}: SaveConfigEnvLeafPatchesArgs): Promise<SaveConfigEnvLeafPatchesResult> {
  const variables = await listConnectorEnvVariables()
  const snapshot = readConfigEnvSnapshot(findConnectorEnvVariable(variables, envKey), snapshotOptions)
  if (snapshot.status === 'invalid' || snapshot.status === 'unreadable') {
    throw new ConfigEnvUnreadableError(envKey, snapshot.status)
  }
  const stored = snapshot.raw || {}
  if (patches.length === 0) return { raw: stored, written: false }
  const next = applyConfigLeafPatches(stored, patches, applyOptions)
  await upsertConnectorEnvVariables([{ key: envKey, value: JSON.stringify(next) }])
  return { raw: next, written: true }
}

/**
 * Explicit, person-confirmed replacement of a broken or unreadable stored
 * value. `{}` means "every field at its runtime default" to the backend.
 */
export async function replaceConfigEnvValue(envKey: string, value: ConfigRecord = {}): Promise<ConfigRecord> {
  await upsertConnectorEnvVariables([{ key: envKey, value: JSON.stringify(value) }])
  return JSON.parse(JSON.stringify(value)) as ConfigRecord
}
