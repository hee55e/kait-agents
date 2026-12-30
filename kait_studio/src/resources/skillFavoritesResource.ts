import { create } from 'zustand'
import { apiClient } from '../api/client'

interface FavoritesState {
  names: ReadonlySet<string>
  loading: boolean
  ready: boolean
  pendingName: string | null
  error: 'load' | 'save' | null
}
const initial: FavoritesState = { names: new Set(), loading: false, ready: false, pendingName: null, error: null }
export const useSkillFavorites = create<FavoritesState>(() => initial)
let accountToken: string | null | undefined
let generation = 0
let read: Promise<void> | null = null

function syncAccount() {
  const token = localStorage.getItem('kait_token')
  if (accountToken !== token) {
    accountToken = token
    generation++
    read = null
    useSkillFavorites.setState(initial)
  }
  return generation
}

/** Account-wide server truth, never part of processor binding or catalog caches. */
export function loadSkillFavorites(): Promise<void> {
  const epoch = syncAccount()
  if (read) return read
  // A full-list response must not overtake a pending full-list write response.
  if (useSkillFavorites.getState().pendingName) return Promise.resolve()
  useSkillFavorites.setState({ loading: true, error: null })
  const request = apiClient.getSkillFavorites().then(({ skill_names }) => {
    if (epoch === syncAccount()) useSkillFavorites.setState({ names: new Set(skill_names), ready: true })
  }).catch(() => {
    if (epoch === syncAccount()) useSkillFavorites.setState({ error: 'load' })
  }).finally(() => {
    if (epoch === generation) {
      useSkillFavorites.setState({ loading: false })
      read = null
    }
  })
  read = request
  return request
}

export async function setSkillFavorite(name: string, favorite: boolean, projectRoot?: string | null, processorId?: string) {
  const epoch = syncAccount()
  const state = useSkillFavorites.getState()
  // Serialize account-wide full-list writes, including duplicate clicks across surfaces.
  if (!state.ready || state.loading || state.pendingName) return
  useSkillFavorites.setState({ pendingName: name, error: null })
  try {
    const { skill_names } = await apiClient.setSkillFavorite(name, favorite, projectRoot, { processorId })
    if (epoch === syncAccount()) useSkillFavorites.setState({ names: new Set(skill_names) })
  } catch {
    if (epoch === syncAccount()) useSkillFavorites.setState({ error: 'save' })
  } finally {
    if (epoch === generation) useSkillFavorites.setState({ pendingName: null })
  }
}
