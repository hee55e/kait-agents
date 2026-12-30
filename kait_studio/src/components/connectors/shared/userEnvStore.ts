import apiClient from '../../../api/client'
import { DEFAULT_CONNECTOR_ENV_CATEGORY, normalizeUserEnvCategory, type UpdateUserEnvData, type CreateUserEnvData } from '../../../api/userEnv.contract'
import { type ConnectorEnvListApiResponse, type ConnectorEnvVariable, extractEnvVariables, isRedactedEnvPlaceholder } from './envVariables'
import { notifyUserEnvChanged } from '../../../stores/envStore'

export interface ConnectorEnvUpsertEntry {
  key: string
  value?: string
  category?: string
  isSecret?: boolean
  baseUrl?: string | null
}

const DEFAULT_ENV_SECRET = false

export async function listConnectorEnvVariables(): Promise<ConnectorEnvVariable[]> {
  const response = (await apiClient.listUserEnv()) as ConnectorEnvListApiResponse
  return extractEnvVariables(response)
}

export function findConnectorEnvVariable(
  variables: ConnectorEnvVariable[],
  key: string
): ConnectorEnvVariable | undefined {
  return variables.find((item) => item.key === key)
}

function normalizeUpsertEntries(entries: ConnectorEnvUpsertEntry[]): ConnectorEnvUpsertEntry[] {
  const byKey = new Map<string, ConnectorEnvUpsertEntry>()
  entries.forEach((entry) => {
    byKey.set(entry.key, entry)
  })
  return Array.from(byKey.values())
}

export async function upsertConnectorEnvVariables(entries: ConnectorEnvUpsertEntry[]): Promise<void> {
  if (entries.length === 0) return

  const normalizedEntries = normalizeUpsertEntries(entries)
  const variables = await listConnectorEnvVariables()
  const existingKeys = new Set(variables.map((item) => item.key))

  let changed = false
  for (const entry of normalizedEntries) {
    const value = typeof entry.value === 'string' ? entry.value : undefined
    const isSecret = entry.isSecret ?? DEFAULT_ENV_SECRET
    if (isSecret && isRedactedEnvPlaceholder(value)) {
      throw new Error(`Refusing to save a redacted placeholder value for ${entry.key}. Paste the real secret or leave the field blank to keep the saved value.`)
    }
    const payload: UpdateUserEnvData = {
      ...(value !== undefined ? { value } : {}),
      category: normalizeUserEnvCategory(entry.category || DEFAULT_CONNECTOR_ENV_CATEGORY),
      is_secret: isSecret,
      ...(entry.baseUrl !== undefined ? { base_url: entry.baseUrl || '' } : {}),
    }

    if (existingKeys.has(entry.key)) {
      await apiClient.updateUserEnv(entry.key, payload)
      changed = true
      continue
    }

    if (value === undefined || !value.trim()) {
      continue
    }
    await apiClient.createUserEnv({
      key: entry.key,
      value,
      ...payload,
    } as CreateUserEnvData)
    changed = true
  }
  if (changed) notifyUserEnvChanged()
}

export async function deleteConnectorEnvVariable(key: string): Promise<void> {
  const normalizedKey = String(key || '').trim()
  if (!normalizedKey) return
  await apiClient.deleteUserEnv(normalizedKey)
  notifyUserEnvChanged()
}
