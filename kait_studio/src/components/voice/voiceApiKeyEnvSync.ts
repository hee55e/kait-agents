import apiClient from '../../api/client'

interface SyncVoiceApiKeyToEnvParams {
  apiKeyEnv?: string | null
  apiKey?: string | null
  labelPrefix?: string
}

interface SyncVoiceApiKeyToEnvResult {
  synced: boolean
}

export const syncVoiceApiKeyToUserEnv = async (
  params: SyncVoiceApiKeyToEnvParams
): Promise<SyncVoiceApiKeyToEnvResult> => {
  const envName = String(params.apiKeyEnv || '').trim()
  const apiKeyValue = String(params.apiKey || '').trim()

  if (!envName || !apiKeyValue) {
    return { synced: false }
  }

  await apiClient.updateUserEnv(envName, {
    value: apiKeyValue,
    is_secret: true,
    category: 'voice',
    label: `${params.labelPrefix || 'Voice'} ${envName}`,
  })

  return { synced: true }
}

