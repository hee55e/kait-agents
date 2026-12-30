import apiClient from '../api/client'
import type { AIInstance } from '../api/aiCore.contract'
import useStore from '../stores/useStore'

export const AI_INSTANCE_FAVORITES_UPDATED_EVENT = 'kait:ai-instance-favorites-updated'
export const AI_INSTANCE_FAVORITES_STORAGE_KEY = 'kait-ai-instance-favorites-v1'

const GALLERY_AI_FAVORITES_STORAGE_KEY = 'gallery-ai-favorites'
const SIDEBAR_FAVORITES_STORAGE_KEY = 'kait_sidebar_favorites'
const FAVORITE_AI_INSTANCE_IDS_PROFILE_KEY = 'favorite_ai_instance_ids'
const LEGACY_AI_FAVORITES_STORAGE_KEYS = [
  AI_INSTANCE_FAVORITES_STORAGE_KEY,
  GALLERY_AI_FAVORITES_STORAGE_KEY,
  SIDEBAR_FAVORITES_STORAGE_KEY,
] as const

let favoriteHydrationPromise: Promise<Set<string>> | null = null

function normalizeIds(ids: Iterable<string>): string[] {
  const next = new Set<string>()

  for (const value of ids) {
    const normalized = typeof value === 'string' ? value.trim() : ''
    if (!normalized) continue
    next.add(normalized)
  }

  return Array.from(next)
}

function extractFavoriteAIInstanceIdsFromProfileData(profileData: unknown): Set<string> {
  if (!profileData || typeof profileData !== 'object') return new Set()
  const raw = (profileData as Record<string, unknown>)[FAVORITE_AI_INSTANCE_IDS_PROFILE_KEY]
  if (!Array.isArray(raw)) return new Set()
  return new Set(normalizeIds(raw.filter((value): value is string => typeof value === 'string')))
}

function extractFavoriteAIInstanceIdsFromAIInstances(
  aiInstances: readonly Pick<AIInstance, 'ai_instance_id' | 'is_favorite'>[] | null | undefined
): Set<string> {
  if (!Array.isArray(aiInstances)) return new Set()
  return new Set(
    aiInstances
      .filter((ai) => ai?.is_favorite === true)
      .map((ai) => (typeof ai?.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''))
      .filter(Boolean)
  )
}

function collectKnownAIInstanceIds(
  aiInstances?: readonly Pick<AIInstance, 'ai_instance_id'>[] | null
): Set<string> {
  const knownIds = new Set<string>()

  const source = Array.isArray(aiInstances) && aiInstances.length > 0
    ? aiInstances
    : useStore.getState().aiInstances

  for (const ai of source) {
    const aiId = typeof ai?.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''
    if (aiId) knownIds.add(aiId)
  }

  const currentAI = useStore.getState().currentAI
  const currentAIId = typeof currentAI?.ai_instance_id === 'string'
    ? currentAI.ai_instance_id.trim()
    : ''
  if (currentAIId) knownIds.add(currentAIId)

  return knownIds
}

function readRuntimeFavoriteAIInstanceIds(): Set<string> {
  const state = useStore.getState()
  const aiInstanceFavorites = extractFavoriteAIInstanceIdsFromAIInstances(state.aiInstances)
  if (aiInstanceFavorites.size > 0) return aiInstanceFavorites

  const currentAI = state.currentAI
  const currentAIId = typeof currentAI?.ai_instance_id === 'string'
    ? currentAI.ai_instance_id.trim()
    : ''
  if (currentAIId && state.currentAI?.is_favorite === true) {
    return new Set([currentAIId])
  }

  const authUser = state.auth?.user
  return extractFavoriteAIInstanceIdsFromProfileData(authUser?.profile_data)
}

function sameIdSet(left: Iterable<string>, right: Iterable<string>): boolean {
  const leftNormalized = normalizeIds(left)
  const rightNormalized = normalizeIds(right)
  if (leftNormalized.length !== rightNormalized.length) return false
  const rightSet = new Set(rightNormalized)
  return leftNormalized.every((value) => rightSet.has(value))
}

function emitFavoriteAIInstanceIdsUpdated(ids: Set<string>): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent(AI_INSTANCE_FAVORITES_UPDATED_EVENT, {
      detail: { ids: Array.from(ids) },
    })
  )
}

function clearLegacyFavoriteAIInstanceIds(candidateIds?: Iterable<string>): void {
  if (typeof window === 'undefined') return

  const normalizedCandidates = new Set(normalizeIds(candidateIds ?? []))
  if (normalizedCandidates.size === 0) return

  for (const storageKey of LEGACY_AI_FAVORITES_STORAGE_KEYS) {
    try {
      const raw = window.localStorage.getItem(storageKey)
      if (!raw) continue

      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed)) {
        window.localStorage.removeItem(storageKey)
        continue
      }

      const next = normalizeIds(parsed.filter((value): value is string => typeof value === 'string'))
        .filter((id) => !normalizedCandidates.has(id))

      if (next.length === 0) {
        window.localStorage.removeItem(storageKey)
      } else {
        window.localStorage.setItem(storageKey, JSON.stringify(next))
      }
    } catch {
      // legacy localStorage is best-effort cleanup only
    }
  }
}

function applyFavoriteAIInstanceIdsToStore(
  ids: Iterable<string>,
  aiInstances?: readonly AIInstance[] | null
): Set<string> {
  const normalizedIdList = normalizeIds(ids)
  const normalizedIds = new Set(normalizedIdList)
  let changed = false

  useStore.setState((state) => {
    const authUser = state.auth?.user && typeof state.auth.user === 'object'
      ? (state.auth.user as Record<string, unknown>)
      : null
    const currentProfileIds = extractFavoriteAIInstanceIdsFromProfileData(authUser?.profile_data)
    const profileChanged = authUser ? !sameIdSet(currentProfileIds, normalizedIdList) : false

    const shouldSeedAIInstances = state.aiInstances.length === 0 && Array.isArray(aiInstances) && aiInstances.length > 0
    const baseAIInstances = shouldSeedAIInstances ? [...aiInstances] : state.aiInstances
    let aiInstancesChanged = shouldSeedAIInstances

    const nextAIInstances = baseAIInstances.map((ai) => {
      const aiId = typeof ai?.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''
      const isFavorite = Boolean(aiId && normalizedIds.has(aiId))
      if (ai.is_favorite === isFavorite) return ai
      aiInstancesChanged = true
      return { ...ai, is_favorite: isFavorite }
    })

    const currentAI = state.currentAI
    const currentAIId = typeof currentAI?.ai_instance_id === 'string' ? currentAI.ai_instance_id.trim() : ''
    const nextCurrentAI = currentAI && currentAIId && currentAI.is_favorite !== normalizedIds.has(currentAIId)
      ? {
          ...currentAI,
          is_favorite: normalizedIds.has(currentAIId),
        }
      : currentAI
    const currentAIChanged = nextCurrentAI !== currentAI

    if (!profileChanged && !aiInstancesChanged && !currentAIChanged) {
      return state
    }

    changed = true

    if (!authUser) {
      return {
        aiInstances: nextAIInstances,
        currentAI: nextCurrentAI,
      }
    }

    const existingProfileData = authUser.profile_data && typeof authUser.profile_data === 'object'
      ? { ...(authUser.profile_data as Record<string, unknown>) }
      : {}

    if (normalizedIdList.length > 0) {
      existingProfileData[FAVORITE_AI_INSTANCE_IDS_PROFILE_KEY] = normalizedIdList
    } else {
      delete existingProfileData[FAVORITE_AI_INSTANCE_IDS_PROFILE_KEY]
    }

    return {
      auth: {
        ...state.auth,
        user: {
          ...authUser,
          profile_data: existingProfileData,
        },
      },
      aiInstances: nextAIInstances,
      currentAI: nextCurrentAI,
    }
  })

  if (changed) {
    emitFavoriteAIInstanceIdsUpdated(normalizedIds)
  }
  return normalizedIds
}

export function readLegacyFavoriteAIInstanceIds(candidateIds?: Iterable<string>): Set<string> {
  if (typeof window === 'undefined') return new Set()

  const normalizedCandidates = candidateIds ? new Set(normalizeIds(candidateIds)) : null
  const next = new Set<string>()

  for (const storageKey of LEGACY_AI_FAVORITES_STORAGE_KEYS) {
    try {
      const raw = window.localStorage.getItem(storageKey)
      if (!raw) continue

      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed)) continue

      for (const value of parsed) {
        const normalized = typeof value === 'string' ? value.trim() : ''
        if (!normalized) continue
        if (normalizedCandidates && !normalizedCandidates.has(normalized)) continue
        next.add(normalized)
      }
    } catch {
      // ignore malformed legacy storage values
    }
  }

  return next
}

export function readFavoriteAIInstanceIds(options?: { allowLegacyFallback?: boolean }): Set<string> {
  const runtimeIds = readRuntimeFavoriteAIInstanceIds()
  if (runtimeIds.size > 0 || options?.allowLegacyFallback !== true) {
    return runtimeIds
  }

  return readLegacyFavoriteAIInstanceIds(collectKnownAIInstanceIds())
}

export async function replaceFavoriteAIInstanceIds(ids: Iterable<string>): Promise<Set<string>> {
  const normalizedIds = normalizeIds(ids)
  const updatedInstances = await apiClient.replaceFavoriteAIInstances(normalizedIds)
  const nextIds = extractFavoriteAIInstanceIdsFromAIInstances(updatedInstances)
  applyFavoriteAIInstanceIdsToStore(nextIds, updatedInstances)
  clearLegacyFavoriteAIInstanceIds(new Set([...collectKnownAIInstanceIds(updatedInstances), ...normalizedIds]))
  return nextIds
}

export async function toggleFavoriteAIInstanceId(aiInstanceId: string): Promise<boolean> {
  const normalizedAiInstanceId = typeof aiInstanceId === 'string' ? aiInstanceId.trim() : ''
  if (!normalizedAiInstanceId) return false

  const currentIds = readFavoriteAIInstanceIds({ allowLegacyFallback: true })
  const nextIsFavorite = !currentIds.has(normalizedAiInstanceId)

  const updatedInstance = nextIsFavorite
    ? await apiClient.favoriteAIInstance(normalizedAiInstanceId)
    : await apiClient.unfavoriteAIInstance(normalizedAiInstanceId)

  const latestIds = readFavoriteAIInstanceIds({ allowLegacyFallback: true })
  const nextIds = new Set(latestIds)
  if (updatedInstance.is_favorite === true) {
    nextIds.add(normalizedAiInstanceId)
  } else {
    nextIds.delete(normalizedAiInstanceId)
  }

  const currentAIInstances = useStore.getState().aiInstances
  const nextAIInstances = currentAIInstances.map((ai) => (
    ai.ai_instance_id === normalizedAiInstanceId
      ? { ...ai, is_favorite: updatedInstance.is_favorite === true }
      : ai
  ))

  applyFavoriteAIInstanceIdsToStore(nextIds, nextAIInstances)
  clearLegacyFavoriteAIInstanceIds([normalizedAiInstanceId])
  return updatedInstance.is_favorite === true
}

export async function hydrateFavoriteAIInstanceIdsFromRuntime(
  aiInstances?: readonly AIInstance[] | null
): Promise<Set<string>> {
  if (favoriteHydrationPromise) return favoriteHydrationPromise

  favoriteHydrationPromise = (async () => {
    const knownAIInstanceIds = collectKnownAIInstanceIds(aiInstances)
    const runtimeIds = readRuntimeFavoriteAIInstanceIds()

    if (runtimeIds.size > 0) {
      const nextIds = applyFavoriteAIInstanceIdsToStore(runtimeIds, aiInstances ?? undefined)
      clearLegacyFavoriteAIInstanceIds(knownAIInstanceIds)
      return nextIds
    }

    if (knownAIInstanceIds.size === 0) {
      return runtimeIds
    }

    const legacyIds = readLegacyFavoriteAIInstanceIds(knownAIInstanceIds)
    if (legacyIds.size === 0) {
      return applyFavoriteAIInstanceIdsToStore([], aiInstances ?? undefined)
    }

    return replaceFavoriteAIInstanceIds(legacyIds)
  })().finally(() => {
    favoriteHydrationPromise = null
  })

  return favoriteHydrationPromise
}
