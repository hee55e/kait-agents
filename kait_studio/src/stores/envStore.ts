import { createWithEqualityFn } from 'zustand/traditional'

import apiClient, { UserEnvVariable } from '../api/client'
import { DEFAULT_USER_ENV_CATEGORY, normalizeUserEnvCategory } from '../api/userEnv.contract'

export const USER_ENV_CHANGED_EVENT = 'kait:user-env-changed'

export function notifyUserEnvChanged(): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new Event(USER_ENV_CHANGED_EVENT))
}

export function subscribeUserEnvChanged(listener: () => void): () => void {
  if (typeof window === 'undefined') return () => undefined
  window.addEventListener(USER_ENV_CHANGED_EVENT, listener)
  return () => window.removeEventListener(USER_ENV_CHANGED_EVENT, listener)
}

interface EnvState {
  envVars: UserEnvVariable[]
  isLoading: boolean
  error: string | null

  // Actions
  loadEnvVars: (force?: boolean) => Promise<void>
  addEnvVar: (key: string, value: string, category?: string, label?: string, isSecret?: boolean, baseUrl?: string) => Promise<void>
  updateEnvVar: (key: string, value?: string, label?: string, baseUrl?: string, category?: string, isSecret?: boolean) => Promise<void>
  deleteEnvVar: (key: string) => Promise<void>
  checkEnvVarExists: (key: string) => boolean
}

const useEnvStore = createWithEqualityFn<EnvState>((set, get) => ({
  envVars: [],
  isLoading: false,
  error: null,

  loadEnvVars: async (force = false) => {
    if (!force && get().envVars.length > 0) return

    set({ isLoading: true, error: null })
    try {
      const variables = await apiClient.listUserEnv()
      const normalizedVariables = variables
        .map((variable) => ({
          ...variable,
          category: normalizeUserEnvCategory(variable.category),
        }))
        .sort((a, b) => a.key.localeCompare(b.key))

      set({
        envVars: normalizedVariables,
        isLoading: false,
      })
    } catch (error) {
      console.error('[EnvStore] Failed to load env vars:', error)
      set({
        error: error instanceof Error ? error.message : 'Unknown error',
        isLoading: false,
      })
    }
  },

  addEnvVar: async (key, value, category = DEFAULT_USER_ENV_CATEGORY, label, isSecret = true, baseUrl) => {
    try {
      await apiClient.createUserEnv({
        key,
        value,
        category: normalizeUserEnvCategory(category),
        label,
        is_secret: isSecret,
        ...(baseUrl !== undefined ? { base_url: baseUrl } : {}),
      })

      // Reload list to get masked value and metadata
      await get().loadEnvVars(true)
      notifyUserEnvChanged()
    } catch (error) {
      console.error('[EnvStore] Failed to add env var:', error)
      throw error
    }
  },

  updateEnvVar: async (key, value, label, baseUrl, category, isSecret) => {
    try {
      await apiClient.updateUserEnv(key, {
        ...(value !== undefined ? { value } : {}),
        ...(label !== undefined ? { label } : {}),
        ...(baseUrl !== undefined ? { base_url: baseUrl } : {}),
        ...(category !== undefined ? { category: normalizeUserEnvCategory(category) } : {}),
        ...(isSecret !== undefined ? { is_secret: isSecret } : {}),
      })
      await get().loadEnvVars(true)
      notifyUserEnvChanged()
    } catch (error) {
      console.error('[EnvStore] Failed to update env var:', error)
      throw error
    }
  },

  deleteEnvVar: async (key) => {
    try {
      await apiClient.deleteUserEnv(key)
      set((state) => ({
        envVars: state.envVars.filter((envVar) => envVar.key !== key),
      }))
      notifyUserEnvChanged()
    } catch (error) {
      console.error('[EnvStore] Failed to delete env var:', error)
      throw error
    }
  },

  checkEnvVarExists: (key) => {
    const normalizedKey = key.trim()
    return get().envVars.some((v) => v.key.trim() === normalizedKey)
  },
}))

export default useEnvStore
