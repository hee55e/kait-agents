import type { ReactNode } from 'react'

import type { AIInstance } from '../../../api/aiCore.contract'

export type ChatMiniAISortMode = 'active' | 'name' | 'category'
export type ChatMiniAIStatusTone = 'active' | 'standby'
export type ChatMiniAIUtilityTone = 'accent' | 'warning' | 'muted' | 'supportA' | 'supportB'

export interface ChatMiniAITaxonomyOption {
  id: string
  label: string
  count: number
}

export interface ChatMiniAIItemViewModel {
  ai: AIInstance
  aiId: string
  /** Display name with any trailing "(role)" parenthetical removed. */
  name: string
  /** Role taken from the name's parenthetical, or null when the name has none. */
  role: string | null
  initials: string
  /** Chat-facing family id (see ChatMiniAICategory). */
  familyId: string
  familyLabel: string
  /** Subcategory id inside a grouped family, or null. */
  groupId: string | null
  groupLabel: string | null
  categoryPath: string
  isCurrent: boolean
  isFavorite: boolean
  statusLabel: string
  statusTone: ChatMiniAIStatusTone
}

export interface ChatMiniAISectionViewModel {
  id: string
  label: string
  count: number
  items: ChatMiniAIItemViewModel[]
  /** Favorites is pinned above the family sections and reads differently. */
  kind?: 'favorites' | 'family'
}

export interface ChatMiniAIUtilityItem {
  id: string
  icon: ReactNode
  label: string
  subtitle: string
  statusLabel?: string | null
  tone?: ChatMiniAIUtilityTone
  disabled?: boolean
  onClick?: () => void
}
