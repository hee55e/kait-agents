export interface UserEnvVariable {
  key: string
  value_masked: string
  category: string
  label?: string | null
  is_secret: boolean
  created_at?: string | null
  updated_at?: string | null
  base_url?: string | null
}

export const USER_ENV_CATEGORY = {
  LLM_PROVIDERS: 'llm_providers',
  TOOLS: 'tools',
  CONNECTORS: 'connectors',
  CUSTOM: 'custom',
  UNCATEGORIZED: 'uncategorized',
} as const

export type UserEnvCategory = (typeof USER_ENV_CATEGORY)[keyof typeof USER_ENV_CATEGORY]

export const USER_ENV_BASE_CATEGORY_ORDER: ReadonlyArray<UserEnvCategory> = [
  USER_ENV_CATEGORY.LLM_PROVIDERS,
  USER_ENV_CATEGORY.TOOLS,
  USER_ENV_CATEGORY.CONNECTORS,
  USER_ENV_CATEGORY.CUSTOM,
  USER_ENV_CATEGORY.UNCATEGORIZED,
]

export const DEFAULT_USER_ENV_CATEGORY: UserEnvCategory = USER_ENV_CATEGORY.CUSTOM
export const DEFAULT_CONNECTOR_ENV_CATEGORY: UserEnvCategory = USER_ENV_CATEGORY.CONNECTORS

export function normalizeUserEnvCategory(category?: string | null): string {
  if (typeof category !== 'string') return USER_ENV_CATEGORY.UNCATEGORIZED
  const trimmed = category.trim()
  return trimmed || USER_ENV_CATEGORY.UNCATEGORIZED
}

export interface CreateUserEnvData {
  key: string
  value: string
  is_secret?: boolean
  label?: string
  category?: string
  base_url?: string
  [key: string]: unknown
}

export interface UpdateUserEnvData {
  value?: string
  is_secret?: boolean
  label?: string
  category?: string
  base_url?: string
  [key: string]: unknown
}
