export interface ConnectorEnvVariable {
  key: string
  value?: string
  value_masked?: string
  /** Secret values come back masked in value_masked and cannot be read or edited as data. */
  is_secret?: boolean
  category?: string
  base_url?: string | null
}

export interface ConnectorEnvListResponse {
  variables?: ConnectorEnvVariable[]
}

export type ConnectorEnvListApiResponse = ConnectorEnvListResponse | ConnectorEnvVariable[]

export const extractEnvVariables = (response: ConnectorEnvListApiResponse): ConnectorEnvVariable[] => {
  if (Array.isArray(response)) {
    return response
  }
  return response?.variables || []
}

const REDACTED_ENV_MASK_PATTERN = /(?:\[\s*redacted\s*\]|<\s*redacted\s*>|\*{2,}\s*redacted\s*\*{2,})/i

export function isRedactedEnvPlaceholder(value: string | null | undefined): boolean {
  if (typeof value !== 'string') return false
  const normalized = value.trim()
  if (!normalized) return false
  const compact = normalized.replace(/\s+/g, '')
  if (/^[*_'"`<>{}()[\]\-:]*redacted[*_'"`<>{}()[\]\-:]*$/i.test(compact)) return true
  return /redacted/i.test(normalized) && REDACTED_ENV_MASK_PATTERN.test(normalized)
}
