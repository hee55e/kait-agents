import { create } from 'zustand'
import { apiClient } from '../api/client'
import type { SkillRatingSummaryItem } from '../api/skills.contract'

/**
 * Account-scoped like/dislike accumulation for Skill names.
 *
 * A rating is evaluation evidence only: it never grants, binds, activates or
 * trashes a Skill. This store never touches processor binding or catalog caches.
 */
interface RatingsState {
  summary: Readonly<Record<string, SkillRatingSummaryItem>>
  loading: boolean
  ready: boolean
  pendingName: string | null
  error: 'load' | 'save' | null
}

const initial: RatingsState = {
  summary: {},
  loading: false,
  ready: false,
  pendingName: null,
  error: null,
}

export const useSkillRatings = create<RatingsState>(() => initial)

let accountToken: string | null | undefined
let generation = 0
let read: Promise<void> | null = null

function syncAccount() {
  const token = localStorage.getItem('kait_token')
  if (accountToken !== token) {
    accountToken = token
    generation++
    read = null
    useSkillRatings.setState(initial)
  }
  return generation
}

function toMap(items: SkillRatingSummaryItem[]): Record<string, SkillRatingSummaryItem> {
  const next: Record<string, SkillRatingSummaryItem> = {}
  for (const item of items) next[item.name] = item
  return next
}

/** Account-wide server truth, never part of processor binding or catalog caches. */
export function loadSkillRatings(): Promise<void> {
  const epoch = syncAccount()
  if (read) return read
  // A full-list response must not overtake a pending write response.
  if (useSkillRatings.getState().pendingName) return Promise.resolve()
  useSkillRatings.setState({ loading: true, error: null })
  const request = apiClient.getSkillRatingSummary().then(({ items }) => {
    if (epoch === syncAccount()) useSkillRatings.setState({ summary: toMap(items), ready: true })
  }).catch(() => {
    if (epoch === syncAccount()) useSkillRatings.setState({ error: 'load' })
  }).finally(() => {
    if (epoch === generation) {
      useSkillRatings.setState({ loading: false })
      read = null
    }
  })
  read = request
  return request
}

/** Apply one verdict: same verdict again clears it, the other verdict replaces it. */
export async function setSkillRating(name: string, verdict: 'like' | 'dislike') {
  const epoch = syncAccount()
  const state = useSkillRatings.getState()
  if (!state.ready || state.loading || state.pendingName) return
  const current = state.summary[name]
  const clearing = current?.owner_verdict === verdict
  useSkillRatings.setState({ pendingName: name, error: null })
  try {
    if (clearing) await apiClient.clearSkillRating(name)
    else await apiClient.setSkillRating({ name, verdict })
    const { items } = await apiClient.getSkillRatingSummary()
    if (epoch === syncAccount()) useSkillRatings.setState({ summary: toMap(items) })
  } catch {
    if (epoch === syncAccount()) useSkillRatings.setState({ error: 'save' })
  } finally {
    if (epoch === generation) useSkillRatings.setState({ pendingName: null })
  }
}
