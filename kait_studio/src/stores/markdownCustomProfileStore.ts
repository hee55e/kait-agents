import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import {
  createMarkdownCustomProfile,
  MARKDOWN_CUSTOM_PROFILE_STORAGE_KEY,
  normalizeMarkdownCustomProfile,
  type MarkdownCustomProfile,
} from '../components/common/markdown/markdownCustomProfiles'

interface MarkdownCustomProfileStoreState {
  activeProfileId: string | null
  deleteProfile: (profileId: string) => void
  duplicateProfile: (profileId: string) => MarkdownCustomProfile | null
  profiles: MarkdownCustomProfile[]
  resetProfiles: () => void
  setActiveProfileId: (profileId: string | null) => void
  upsertProfile: (profile: MarkdownCustomProfile) => MarkdownCustomProfile
}

const EMPTY_PERSISTED_STATE = {
  activeProfileId: null,
  profiles: [] as MarkdownCustomProfile[],
}

export const useMarkdownCustomProfileStore = create<MarkdownCustomProfileStoreState>()(
  persist(
    (set, get) => ({
      ...EMPTY_PERSISTED_STATE,

      deleteProfile: (profileId) => set((state) => {
        const profiles = state.profiles.filter((profile) => profile.id !== profileId)
        const activeProfileId = state.activeProfileId === profileId ? null : state.activeProfileId
        return { activeProfileId, profiles }
      }),

      duplicateProfile: (profileId) => {
        const source = get().profiles.find((profile) => profile.id === profileId)
        if (!source) return null

        const duplicate = createMarkdownCustomProfile({
          customCss: source.customCss,
          description: source.description,
          name: `${source.name} Copy`,
          selectorRules: source.selectorRules.map((rule) => ({
            ...rule,
            id: `${rule.id}-copy-${Math.random().toString(36).slice(2, 8)}`,
          })),
          variables: { ...source.variables },
        })

        set((state) => ({
          activeProfileId: duplicate.id,
          profiles: [...state.profiles, duplicate],
        }))

        return duplicate
      },

      resetProfiles: () => set(EMPTY_PERSISTED_STATE),

      setActiveProfileId: (profileId) => set((state) => ({
        activeProfileId: profileId && state.profiles.some((profile) => profile.id === profileId)
          ? profileId
          : null,
      })),

      upsertProfile: (profile) => {
        const normalized = normalizeMarkdownCustomProfile({
          ...profile,
          updatedAt: new Date().toISOString(),
        })

        set((state) => {
          const existingIndex = state.profiles.findIndex((candidate) => candidate.id === normalized.id)
          if (existingIndex === -1) {
            return {
              activeProfileId: state.activeProfileId ?? normalized.id,
              profiles: [...state.profiles, normalized],
            }
          }

          const profiles = [...state.profiles]
          profiles[existingIndex] = normalized
          return { profiles }
        })

        return normalized
      },
    }),
    {
      name: MARKDOWN_CUSTOM_PROFILE_STORAGE_KEY,
      partialize: (state) => ({
        activeProfileId: state.activeProfileId,
        profiles: state.profiles,
      }),
      merge: (persistedState, currentState) => {
        const persisted = persistedState as Partial<MarkdownCustomProfileStoreState> | undefined
        const profiles = Array.isArray(persisted?.profiles)
          ? persisted.profiles.map((profile) => normalizeMarkdownCustomProfile(profile))
          : []
        const activeProfileId = persisted?.activeProfileId && profiles.some((profile) => profile.id === persisted.activeProfileId)
          ? persisted.activeProfileId
          : null
        return {
          ...currentState,
          activeProfileId,
          profiles,
        }
      },
    }
  )
)
