export interface PaginationParams {
  skip?: number
  limit?: number
}

export interface LoginResponse {
  access_token: string
  token_type: string
}

export interface SocialAuthProviderInfo {
  provider: string
  display_name: string
}

export interface SocialAuthProvidersResponse {
  providers: SocialAuthProviderInfo[]
}

export interface SocialAuthStartResponse {
  provider: string
  authorization_url: string
  state: string
  expires_at: number
}

export interface SocialAuthCallbackMessage {
  type: string
  provider: string
  status: string
  message: string
  linked?: boolean
  email?: string | null
  access_token?: string | null
  token_type?: string | null
}

export interface User {
  user_id: string
  email: string
  username: string | null
  full_name?: string | null
  description?: string | null
  profile_image_url?: string | null
  profile_image_urls?: string[]
  profile_data?: Record<string, unknown>
  is_active: boolean
  is_admin: boolean
  created_at: string
}

export interface RegisterData {
  email: string
  password: string
  username?: string
  full_name?: string | null
}

export interface UpdateUserData {
  email?: string
  username?: string
  full_name?: string | null
  description?: string | null
  profile_image_url?: string | null
  profile_image_urls?: string[]
  password?: string
}

export interface UserAPIKey {
  key_id: string
  key_prefix: string
  name: string
  description?: string | null
  scopes?: string[] | null
  created_at: string
  last_used_at?: string | null
  usage_count: number
  is_active: boolean
}

export interface APIKeyListData {
  keys: UserAPIKey[]
}

export interface CreateAPIKeyData {
  name: string
  description?: string
  scopes?: string[]
}

export interface CreateAPIKeyResponse extends UserAPIKey {
  key: string
}

export interface UpdateAPIKeyData {
  name?: string
  description?: string
  scopes?: string[]
  is_active?: boolean
}
