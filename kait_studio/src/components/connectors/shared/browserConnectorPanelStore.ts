/**
 * Reads and writes behind the browser connector panel. No new store and no new write API:
 *
 * - runtime rows      → BROWSER_CONFIG.allowed_runtimes through the user-env API. The write is
 *                       read-modify-write of that one field, so it never overwrites a field the
 *                       policy panel (NativePolicyConfigPanel) saved in the meantime.
 * - isolated binary   → the owner's user env KAIT_BROWSER_ISOLATED_EXECUTABLE (the key name comes
 *                       from the backend read-model, which also says whether this backend honors it).
 * - machine status    → GET /viewport/browser/runtimes (read-only probes, Cache-Control: no-store).
 *
 * The owner's browser pairings ([연결] / [연결 해제] / [기본으로] / [다시 연결]) live in
 * browserConnectorTrustApi.ts. Nothing here opens a viewport session: pairing is the whole consent.
 */
import apiClient from '../../../api/client'
import {
  NATIVE_POLICY_CONFIG_SPECS,
  serializeNativePolicyConfig,
} from './nativePolicyConfigContract'
import { loadNativePolicyConfigFromConnectorEnv } from './nativePolicyConfigStore'
import {
  canonicalAllowedRuntimes,
  type BrowserRuntimeAvailabilityResponse,
  type BrowserRuntimeId,
} from './browserRuntimeRows'
import { deleteConnectorEnvVariable, upsertConnectorEnvVariables } from './userEnvStore'

const BROWSER_POLICY_SPEC = NATIVE_POLICY_CONFIG_SPECS.browser

export async function fetchBrowserRuntimeAvailability(): Promise<BrowserRuntimeAvailabilityResponse> {
  const response = await apiClient.get<BrowserRuntimeAvailabilityResponse>('/viewport/browser/runtimes')
  return response.data
}

export async function loadAllowedBrowserRuntimes(): Promise<BrowserRuntimeId[]> {
  const config = await loadNativePolicyConfigFromConnectorEnv(BROWSER_POLICY_SPEC)
  return canonicalAllowedRuntimes(config.allowed_runtimes)
}

/** Saves allowed_runtimes only; every other BROWSER_CONFIG field is re-read and kept as stored. */
export async function saveAllowedBrowserRuntimes(next: readonly BrowserRuntimeId[]): Promise<BrowserRuntimeId[]> {
  const latest = await loadNativePolicyConfigFromConnectorEnv(BROWSER_POLICY_SPEC)
  const serialized = serializeNativePolicyConfig({ ...latest, allowed_runtimes: [...next] }, BROWSER_POLICY_SPEC)
  await upsertConnectorEnvVariables([{ key: BROWSER_POLICY_SPEC.envKey, value: serialized, isSecret: false }])
  const saved = JSON.parse(serialized) as { allowed_runtimes?: unknown }
  return canonicalAllowedRuntimes(saved.allowed_runtimes)
}

/** null = automatic (removes the owner's value; an operator's process env still applies). */
export async function saveIsolatedExecutable(envKey: string, value: string | null, hasSavedValue: boolean): Promise<void> {
  const normalized = value?.trim() || ''
  if (normalized) {
    await upsertConnectorEnvVariables([{ key: envKey, value: normalized, isSecret: false }])
    return
  }
  if (hasSavedValue) await deleteConnectorEnvVariable(envKey)
}
