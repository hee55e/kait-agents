import apiClient from '../../api/client'

export interface SampleProvider {
  id: string
  name: string
  authMode?: string
  authLabel?: string
  connected: boolean
}

interface SampleModel { id: string; name: string }

export async function loadSampleProviders(): Promise<SampleProvider[]> {
  const { providers } = await apiClient.listProviderCredentials()
  return providers.map((provider) => {
    const method = provider.auth_methods.find(({ id }) => id === provider.auth_default)
    // A positive signal for the exact mode only, not a runtime or model guarantee.
    // Do not infer readiness from aggregate connected status (it can describe another mode).
    const connected = method?.kind === 'api_key'
      ? method.id === 'api_key' && provider.api_keys.some((key) => key.id === method.id && key.present === true)
      : (method?.kind === 'oauth' || method?.kind === 'device_code')
        && provider.oauth_accounts.some((account) => account.id === method.id && (account.available_profile_count ?? 0) > 0)
    return { id: provider.provider, name: provider.display_name, authMode: method?.id, authLabel: method?.label, connected }
  })
}

export async function loadSampleModels(provider: SampleProvider): Promise<SampleModel[]> {
  const schema = await apiClient.getProviderSchema(provider.id, null, provider.authMode)
  if (schema.provider !== provider.id) throw new Error('The model list did not match the selected provider.')
  const models = new Map<string, SampleModel>()
  for (const row of schema.supported_models ?? []) {
    if (!row || typeof row !== 'object' || !('id' in row) || typeof row.id !== 'string' || !row.id.trim()) continue
    const name = 'display_name' in row && typeof row.display_name === 'string' ? row.display_name : row.id
    models.set(row.id, { id: row.id, name })
  }
  return [...models.values()]
}
