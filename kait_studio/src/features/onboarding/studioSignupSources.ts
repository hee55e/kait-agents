import apiClient from '../../api/client'
import type { ProviderCredentialProjection } from '../../api/providerCredentials.contract'

export type ModelSource = 'chatgpt' | 'other' | 'custom' | 'local'
export interface SignupConnection {
  provider: string
  name: string
  authMode: string
  authLabel: string
  kind: string
  ready: boolean
}

function isCompatibleApi(provider: ProviderCredentialProjection) {
  return ['custom', 'openai-compatible', 'openai_compatible'].includes(provider.provider) || provider.base_provider === 'custom'
}

export async function loadSignupConnections(): Promise<SignupConnection[]> {
  const { providers } = await apiClient.listProviderCredentials()
  return providers.filter(provider => provider.family === 'llm').flatMap(provider => {
    const custom = isCompatibleApi(provider)
    return provider.auth_methods.flatMap(method => {
      const oauth = method.kind === 'oauth' || method.kind === 'device_code'
      const chatgpt = ['openai', 'openai-codex'].includes(provider.provider) && oauth
      const isKey = method.kind === 'api_key'
      if ((!oauth && !isKey) || (chatgpt || custom || provider.provider === 'openai-siwc')) return []
      const ready = oauth
        ? provider.oauth_accounts.some(account => account.id === method.id && (account.available_profile_count ?? 0) > 0)
        : provider.api_keys.some(key => key.id === method.id && key.present === true)
      return [{ provider: provider.provider, name: provider.display_name, authMode: method.id, authLabel: method.label, kind: method.kind, ready }]
    })
  })
}


function record(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
}

function list(value: unknown): unknown[] { return Array.isArray(value) ? value : [] }

async function signupSchema(connection: SignupConnection, model: string | null) {
  const schema = await apiClient.getProviderSchema(connection.provider, model, connection.authMode)
  if (schema.provider !== connection.provider || schema.auth_mode !== connection.authMode) throw new Error('Provider schema scope mismatch')
  return schema
}

export async function loadSignupModels(connection: SignupConnection) {
  const schema = await signupSchema(connection, null)
  const models = new Map<string, { id: string; name: string }>()
  for (const item of schema.supported_models ?? []) {
    const row = record(item)
    if (typeof row?.id !== 'string' || !row.id.trim() || row.deprecated === true) continue
    const capabilities = list(row.supports)
    if (capabilities.length && (!capabilities.includes('text') || capabilities.includes('computer_use'))) continue
    models.set(row.id, { id: row.id, name: typeof row.display_name === 'string' ? row.display_name : row.id })
  }
  const rows = [...models.values()]
  const recommended = (schema.default_model && models.get(schema.default_model)) || rows[0]
  return { rows, recommended: recommended?.id ?? '' }
}

export async function loadSignupEffort(connection: SignupConnection, model: string) {
  const schema = await signupSchema(connection, model)
  const verified = (item: Record<string, unknown> | undefined) => record(item?.compatibility)?.status === 'verified'
  const reasoning = list(schema.config_options).map(record).find(row => row?.key === 'reasoning' && verified(row))
  const effort = list(reasoning?.nested_options).map(record).find(row => row?.key === 'effort' && verified(row))
  return [...new Set(list(effort?.options).flatMap(option => {
    const value = record(option)?.value ?? option
    return typeof value === 'string' && value.trim() ? [value] : []
  }))]
}
