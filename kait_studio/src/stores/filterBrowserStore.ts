/**
 * Filter Browser Store - Context filter browser 데이터 및 상태 관리
 *
 * 역할:
 * - 그룹화된 필터 목록 관리 (output_type별)
 * - 필터/Search 상태
 * - Select 모드 상태
 * - 필터별 Settings 관리
 *
 * UI 열림/닫힘 상태는 uiStore에서 관리
 */
import type { StateCreator } from 'zustand'
import { apiClient } from '../api/client'
import { loadGroupedFiltersCached } from '../resources/groupedFilterResource'
import { DEFAULT_LOCALE, resolveLocale, translate, useLocaleStore, type Locale, type TranslationKey } from '../locales'

// ============================================
// Types
// ============================================

export interface OutputTypeConfig {
  label: string
  shortLabel: string
  color: string
  bgColor: string
  borderColor: string
  priority: number
}

export interface FilterManifest {
  tags?: string[]
  config?: Record<string, unknown>
  recommended?: boolean

  selection_policy?: 'selectable' | 'derived' | string
  [key: string]: unknown
}

export interface ContextFilter {
  filter_id: string
  filter_type: string
  name: string
  description?: string
  user_id?: string | null
  filter_variant?: 'base' | 'custom' | 'sandbox' | 'plugin' | 'unknown' | string
  filter_scope?: 'system' | 'user' | string
  is_system_filter?: boolean
  is_custom_filter?: boolean
  output_type?: string
  manifest?: FilterManifest
  config?: OutputTypeConfig
  [key: string]: unknown
}

export interface FilterSelectionLockInfo {
  locked: boolean
  reason?: string
}

export type FilterCategory =
  | 'all'
  | 'favorites'
  | 'recommended'
  | 'system_prompt_parts'
  | 'history_parts'
  | 'pre_input_context_parts'
  | 'user_prompt_parts'
  | 'late_context_parts'
  | 'other'

export type FilterSourceCategory = 'variant:base' | 'variant:custom' | 'scope:user'

export const DEFAULT_FILTER_SOURCE_CATEGORIES: FilterSourceCategory[] = ['variant:base']

const FILTER_BROWSER_FAVORITES_STORAGE_KEY = 'kait-filter-browser-favorites-v1'

export const RECOMMENDED_FILTER_TYPES = [
  'corpus',
  'time',
  'ai_profile',
  'filesystem',
  'chat_history',
  'user_prompt',
] as const

/** ContextBuilder lanes whose assembly slot accepts only one filter. */
export const SINGLETON_OUTPUT_TYPES = new Set<string>(['history_parts', 'user_prompt_parts'])

const _RECOMMENDED_FILTER_TYPE_SET = new Set<string>(RECOMMENDED_FILTER_TYPES)

export type FilterViewMode = 'grid' | 'list'

const _normalizeFilterType = (value: unknown): string => String(value || '').trim().toLowerCase()

const _loadFavoriteFilterTypes = (): string[] => {
  if (typeof window === 'undefined') return []
  try {
    const raw = window.localStorage.getItem(FILTER_BROWSER_FAVORITES_STORAGE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return Array.from(
      new Set(
        parsed
          .map((item) => _normalizeFilterType(item))
          .filter(Boolean)
      )
    )
  } catch {
    return []
  }
}

const _saveFavoriteFilterTypes = (filterTypes: string[]) => {
  if (typeof window === 'undefined') return
  try {
    window.localStorage.setItem(FILTER_BROWSER_FAVORITES_STORAGE_KEY, JSON.stringify(filterTypes))
  } catch {
    // no-op: localStorage 접근 불가 환경(privacy mode 등)
  }
}

const _getActiveLocale = (): Locale => {
  try {
    return resolveLocale(useLocaleStore.getState().locale, DEFAULT_LOCALE)
  } catch {
    return DEFAULT_LOCALE
  }
}

const _t = (key: TranslationKey): string => translate(key, _getActiveLocale())

export interface FilterBrowserState {
  allFilters: ContextFilter[]
  groupedFilters: Record<string, ContextFilter[]>
  filtersLoading: boolean
  filtersError: string | null
  filtersLastLoaded: number | null
  filterSearchQuery: string
  selectedFilterCategory: FilterCategory | string
  selectedFilterSources: FilterSourceCategory[]
  favoriteFilterTypes: string[]
  filterViewMode: FilterViewMode
  focusedFilterId: string | null
  pendingFilterSelection: string[]
  pendingFilterConfigs: Record<string, Record<string, unknown>>
  pendingFilterToolSelection: string[]
}

export interface FilterBrowserActions {
  loadAllFilters: (force?: boolean) => Promise<Record<string, ContextFilter[]>>
  getFilteredFilters: () => ContextFilter[]
  getFilteredGroupedFilters: () => Record<string, ContextFilter[]>
  getFilterById: (filterId: string) => ContextFilter | null
  getFilterByType: (filterType: string) => ContextFilter | null
  setFilterSearchQuery: (q: string) => void
  setFilterCategory: (cat: string) => void
  setFilterSources: (sources: FilterSourceCategory[]) => void
  toggleFilterSource: (source: FilterSourceCategory) => void
  toggleFavoriteFilterType: (filterType: string) => void
  isFavoriteFilterType: (filterType: string) => boolean
  setFilterViewMode: (mode: FilterViewMode) => void
  setFocusedFilter: (id: string | null) => void
  resetFilterFilters: () => void
  initFilterSelection: (
    initialFilters?: string[],
    initialConfigs?: Record<string, Record<string, unknown>>,
    initialTools?: string[]
  ) => void
  toggleFilterSelection: (filterId: string) => void
  addFilterToSelection: (filterId: string, options?: { beforeFilterId?: string | null }) => void
  moveFilterInSelection: (
    sourceFilterId: string,
    targetFilterId: string,
    position?: 'before' | 'after'
  ) => void
  updateFilterConfig: (filterType: string, config: Record<string, unknown>) => void
  updateFilterConfigField: (filterType: string, field: string, value: unknown) => void
  getFilterConfig: (filterType: string) => Record<string, unknown>
  setPendingFilterToolSelection: (toolNames: string[]) => void
  togglePendingFilterToolSelection: (toolName: string) => void
  selectMultipleFilters: (filterIds: string[]) => void
  deselectMultipleFilters: (filterIds: string[]) => void
  clearFilterSelection: () => void
  invalidateFilterCache: () => void
}

export type FilterBrowserStore = FilterBrowserState & FilterBrowserActions

// ============================================
// Constants
// ============================================

// Output Type Settings (ContextBuilder output lanes)
export const OUTPUT_TYPE_CONFIG: Record<string, OutputTypeConfig> = {
  system_prompt_parts: {
    label: 'System Prompt Parts',
    shortLabel: 'SYSTEM',
    color: 'text-purple-400',
    bgColor: 'bg-purple-500/10',
    borderColor: 'border-purple-500/30',
    priority: 1,
  },
  history_parts: {
    label: 'History Parts',
    shortLabel: 'HISTORY',
    color: 'text-cyan-400',
    bgColor: 'bg-cyan-500/10',
    borderColor: 'border-cyan-500/30',
    priority: 2,
  },
  user_prompt_parts: {
    label: 'User Prompt Parts',
    shortLabel: 'USER PROMPT',
    color: 'text-amber-400',
    bgColor: 'bg-amber-500/10',
    borderColor: 'border-amber-500/30',
    priority: 4,
  },
  pre_input_context_parts: {
    label: 'Pre-Input Context Parts',
    shortLabel: 'PRE-INPUT',
    color: 'text-sky-400',
    bgColor: 'bg-sky-500/10',
    borderColor: 'border-sky-500/30',
    priority: 3,
  },
  late_context_parts: {
    label: 'Late Context Parts',
    shortLabel: 'LATE CONTEXT',
    color: 'text-emerald-400',
    bgColor: 'bg-emerald-500/10',
    borderColor: 'border-emerald-500/30',
    priority: 5,
  },
  other: {
    label: 'Other',
    shortLabel: 'OTHER',
    color: 'text-gray-400',
    bgColor: 'bg-gray-500/10',
    borderColor: 'border-gray-500/30',
    priority: 99,
  },
}

export const FILTER_SOURCE_CATEGORY_CONFIG: Record<string, OutputTypeConfig> = {
  'variant:base': {
    label: 'Base Filters',
    shortLabel: 'BASE',
    color: 'text-blue-400',
    bgColor: 'bg-blue-500/10',
    borderColor: 'border-blue-500/30',
    priority: 10,
  },
  'variant:custom': {
    label: 'Custom Filters',
    shortLabel: 'CUSTOM',
    color: 'text-emerald-400',
    bgColor: 'bg-emerald-500/10',
    borderColor: 'border-emerald-500/30',
    priority: 11,
  },
  'scope:user': {
    label: 'User Filters',
    shortLabel: 'USER',
    color: 'text-indigo-400',
    bgColor: 'bg-indigo-500/10',
    borderColor: 'border-indigo-500/30',
    priority: 12,
  },
}

const _normalizeFilterVariant = (filter: ContextFilter): string => {
  const rawVariant = String(filter.filter_variant || filter.manifest?.filter_variant || 'unknown')
    .trim()
    .toLowerCase()
  if (rawVariant === 'base' || rawVariant === 'custom' || rawVariant === 'sandbox' || rawVariant === 'plugin') {
    return rawVariant
  }
  return 'unknown'
}

const _isUserScopeFilter = (filter: ContextFilter): boolean => {
  if (String(filter.filter_scope || '').trim().toLowerCase() === 'user') return true
  if (typeof filter.is_system_filter === 'boolean') return !filter.is_system_filter
  return typeof filter.user_id === 'string' && filter.user_id.trim().length > 0
}

const _isCustomVariantFilter = (filter: ContextFilter): boolean => {
  if (filter.is_custom_filter === true) return true
  const variant = _normalizeFilterVariant(filter)
  return variant === 'custom' || variant === 'sandbox' || variant === 'plugin'
}

export const matchesFilterSourceCategory = (filter: ContextFilter, category: FilterSourceCategory): boolean => {
  if (category === 'variant:base') {
    return _normalizeFilterVariant(filter) === 'base'
  }
  if (category === 'variant:custom') {
    return _isCustomVariantFilter(filter)
  }
  if (category === 'scope:user') {
    return _isUserScopeFilter(filter)
  }
  return false
}

export const matchesAnyFilterSource = (
  filter: ContextFilter,
  selectedSources: FilterSourceCategory[]
): boolean => {
  if (!selectedSources.length) return true
  return selectedSources.some((category) => matchesFilterSourceCategory(filter, category))
}

export const isRecommendedFilter = (filter: ContextFilter | null | undefined): boolean => {
  if (!filter) return false
  if (filter.manifest?.recommended === true) return true
  return _RECOMMENDED_FILTER_TYPE_SET.has(_normalizeFilterType(filter.filter_type))
}

export const getFilterSelectionLockInfo = (
  filter: ContextFilter | null | undefined
): FilterSelectionLockInfo => {
  if (!filter) return { locked: false }

  const filterType = String(filter.filter_type || '').trim().toLowerCase()

  const selectionPolicy = String(filter.manifest?.selection_policy || 'selectable').trim().toLowerCase()
  if (selectionPolicy === 'derived') {
    return {
      locked: true,
      reason: _t('filterBrowserLocks.derivedFilterAutomatic'),
    }
  }
  if (filterType === 'world_session' || filterType === 'world_session_filter') {
    return {
      locked: true,
      reason: _t('filterBrowserLocks.worldSessionComingSoon'),
    }
  }

  if (matchesFilterSourceCategory(filter, 'variant:custom') || matchesFilterSourceCategory(filter, 'scope:user')) {
    return {
      locked: true,
      reason: _t('filterBrowserLocks.customUserComingSoon'),
    }
  }

  return { locked: false }
}

// ============================================
// Slice Creator
// ============================================

export const createFilterBrowserSlice: StateCreator<FilterBrowserStore, [], [], FilterBrowserStore> = (set, get) => ({
  // === 데이터 ===
  allFilters: [],
  groupedFilters: {},

  // === 로딩 상태 ===
  filtersLoading: false,
  filtersError: null,
  filtersLastLoaded: null,

  // === 필터/Search 상태 ===
  filterSearchQuery: '',
  selectedFilterCategory: 'all',
  selectedFilterSources: [...DEFAULT_FILTER_SOURCE_CATEGORIES],
  favoriteFilterTypes: _loadFavoriteFilterTypes(),
  filterViewMode: 'grid',

  // === 상세 패널 상태 ===
  focusedFilterId: null,

  // === Select 모드 상태 ===
  pendingFilterSelection: [],
  pendingFilterConfigs: {},
  pendingFilterToolSelection: [],

  // === 액션 ===

  /**
   * 모든 필터 로드 (그룹화된 형태)
   */
  loadAllFilters: async (force = false) => {
    // 5분 이내 로드된 경우 캐시 사용
    const lastLoaded = get().filtersLastLoaded
    if (!force && lastLoaded && Date.now() - lastLoaded < 5 * 60 * 1000) {
      return get().groupedFilters
    }

    set({ filtersLoading: true, filtersError: null })
    try {
      const grouped = await loadGroupedFiltersCached({ force })

      // flat 배열로도 변환
      const allFilters: ContextFilter[] = []
      Object.entries(grouped).forEach(([outputType, filters]) => {
        (filters as unknown as ContextFilter[]).forEach(filter => {
          allFilters.push({
            ...filter,
            output_type: outputType,
            config: OUTPUT_TYPE_CONFIG[outputType] || OUTPUT_TYPE_CONFIG.other,
          })
        })
      })

      set({
        groupedFilters: grouped as unknown as Record<string, ContextFilter[]>,
        allFilters,
        filtersLoading: false,
        filtersLastLoaded: Date.now(),
      })

      return grouped as unknown as Record<string, ContextFilter[]>
    } catch (error) {
      console.error('[FilterBrowser] Failed to load filters:', error)
      const errorMessage = error instanceof Error ? error.message : 'Unknown error'
      set({ filtersError: errorMessage, filtersLoading: false })
      throw error
    }
  },

  /**
   * 필터링된 필터 목록 반환 (계산된 값)
   */
  getFilteredFilters: () => {
    const {
      allFilters,
      filterSearchQuery,
      selectedFilterCategory,
      selectedFilterSources,
      favoriteFilterTypes,
    } = get()
    const favoriteTypeSet = new Set(favoriteFilterTypes.map((item) => _normalizeFilterType(item)))

    return allFilters.filter(filter => {
      // Search 필터
      if (filterSearchQuery) {
        const q = filterSearchQuery.toLowerCase()
        const nameMatch = filter.name.toLowerCase().includes(q)
        const typeMatch = (filter.filter_type || '').toLowerCase().includes(q)
        const descMatch = (filter.description || '').toLowerCase().includes(q)
        const tagsMatch = (filter.manifest?.tags || []).some(tag =>
          tag.toLowerCase().includes(q)
        )
        if (!nameMatch && !typeMatch && !descMatch && !tagsMatch) return false
      }

      // 소스 필터 (다중 선택)
      if (selectedFilterSources.length > 0) {
        if (!matchesAnyFilterSource(filter, selectedFilterSources)) return false
      }

      // 카테고리 필터
      if (selectedFilterCategory !== 'all') {
        if (selectedFilterCategory === 'favorites') {
          if (!favoriteTypeSet.has(_normalizeFilterType(filter.filter_type))) return false
        } else if (selectedFilterCategory === 'recommended') {
          if (!isRecommendedFilter(filter)) return false
        } else if ((filter.output_type || 'other') !== selectedFilterCategory) {
          return false
        }
      }

      return true
    })
  },

  /**
   * 그룹화된 형태로 필터링된 필터 반환
   */
  getFilteredGroupedFilters: () => {
    const filtered = get().getFilteredFilters()
    const grouped: Record<string, ContextFilter[]> = {}

    filtered.forEach(filter => {
      const outputType = filter.output_type || 'other'
      if (!grouped[outputType]) {
        grouped[outputType] = []
      }
      grouped[outputType].push(filter)
    })

    return grouped as unknown as Record<string, ContextFilter[]>
  },

  /**
   * 특정 필터 찾기
   */
  getFilterById: (filterId) => {
    return get().allFilters.find(f => f.filter_id === filterId) || null
  },

  /**
   * filter_type으로 필터 찾기
   */
  getFilterByType: (filterType) => {
    return get().allFilters.find(f => f.filter_type === filterType) || null
  },

  // 필터/Search Settings
  setFilterSearchQuery: (q) => set({ filterSearchQuery: q }),
  setFilterCategory: (cat) => set({ selectedFilterCategory: cat }),
  setFilterSources: (sources) => {
    const normalized = Array.from(
      new Set(
        sources.filter((source): source is FilterSourceCategory => source in FILTER_SOURCE_CATEGORY_CONFIG)
      )
    )
    set({
      selectedFilterSources: normalized.length ? normalized : [...DEFAULT_FILTER_SOURCE_CATEGORIES],
    })
  },
  toggleFilterSource: (source) => {
    if (!(source in FILTER_SOURCE_CATEGORY_CONFIG)) return
    const current = get().selectedFilterSources
    if (current.includes(source)) {
      // 최소 1개 소스는 항상 유지 (기본 UX: 빈 결과 방지)
      if (current.length === 1) return
      set({ selectedFilterSources: current.filter((item) => item !== source) })
      return
    }
    set({ selectedFilterSources: [...current, source] })
  },
  toggleFavoriteFilterType: (filterType) => {
    const normalized = _normalizeFilterType(filterType)
    if (!normalized) return
    const current = get().favoriteFilterTypes
    if (current.includes(normalized)) {
      const next = current.filter((item) => item !== normalized)
      _saveFavoriteFilterTypes(next)
      set({ favoriteFilterTypes: next })
      return
    }
    const next = [...current, normalized]
    _saveFavoriteFilterTypes(next)
    set({ favoriteFilterTypes: next })
  },
  isFavoriteFilterType: (filterType) => {
    const normalized = _normalizeFilterType(filterType)
    if (!normalized) return false
    return get().favoriteFilterTypes.includes(normalized)
  },
  setFilterViewMode: (mode) => set({ filterViewMode: mode }),
  setFocusedFilter: (id) => set({ focusedFilterId: id }),

  // 필터 Reset
  resetFilterFilters: () => set({
    filterSearchQuery: '',
    selectedFilterCategory: 'all',
    selectedFilterSources: [...DEFAULT_FILTER_SOURCE_CATEGORIES],
  }),

  // === Select 모드 액션 ===

  /**
   * Select 모드 Reset
   */
  initFilterSelection: (initialFilters = [], initialConfigs = {}, initialTools = []) => {
    set({
      pendingFilterSelection: [...initialFilters],
      pendingFilterConfigs: { ...initialConfigs },
      pendingFilterToolSelection: [...new Set(initialTools)],
    })
  },

  /**
   * 필터 Select 토글
   * 선택 경로는 addFilterToSelection과 동일한 싱글톤 규칙을 탄다.
   */
  toggleFilterSelection: (filterId) => {
    const current = get().pendingFilterSelection
    const filter = get().getFilterById(filterId)

    if (current.includes(filterId)) {
      // Clear selection 시 해당 필터 Settings도 제거
      const newConfigs = { ...get().pendingFilterConfigs }
      if (filter?.filter_type) {
        delete newConfigs[filter.filter_type]
      }
      set({
        pendingFilterSelection: current.filter(id => id !== filterId),
        pendingFilterConfigs: newConfigs,
      })
    } else {
      get().addFilterToSelection(filterId)
    }
  },

  /**
   * 파이프라인에 필터 추가 (순서 지정 + 싱글톤 슬롯 교체)
   * - beforeFilterId가 주어지면 그 앞에 삽입, 아니면 맨 뒤에 추가
   * - 싱글톤 output_type(history/user prompt)은 기존 선택을 교체
   */
  addFilterToSelection: (filterId, options = {}) => {
    const filter = get().getFilterById(filterId)
    if (!filter) return
    // 준비중 필터는 신규 선택 잠금
    if (getFilterSelectionLockInfo(filter).locked) return

    let selection = [...get().pendingFilterSelection]
    if (selection.includes(filterId)) return
    const newConfigs = { ...get().pendingFilterConfigs }

    // 싱글톤 슬롯: 같은 output_type의 기존 선택 제거 (교체)
    const outputType = String(filter.output_type || '').trim()
    if (SINGLETON_OUTPUT_TYPES.has(outputType)) {
      const displaced = selection.filter((id) => {
        const other = get().getFilterById(id)
        return other ? String(other.output_type || '').trim() === outputType : false
      })
      displaced.forEach((id) => {
        const other = get().getFilterById(id)
        if (other?.filter_type) delete newConfigs[other.filter_type]
      })
      selection = selection.filter((id) => !displaced.includes(id))
    }

    const beforeId = options.beforeFilterId
    const insertAt = beforeId ? selection.indexOf(beforeId) : -1
    if (insertAt >= 0) selection.splice(insertAt, 0, filterId)
    else selection.push(filterId)

    // Select 시 기본 Settings Add
    if (filter.filter_type && filter.manifest?.config) {
      newConfigs[filter.filter_type] = { ...filter.manifest.config }
    }

    set({ pendingFilterSelection: selection, pendingFilterConfigs: newConfigs })
  },

  /**
   * 선택 내 순서 이동: source를 target 앞/뒤로 옮긴다 (같은 파트 레인 내 재정렬용)
   */
  moveFilterInSelection: (sourceFilterId, targetFilterId, position = 'before') => {
    if (sourceFilterId === targetFilterId) return
    const current = get().pendingFilterSelection
    const sourceIdx = current.indexOf(sourceFilterId)
    if (sourceIdx === -1 || !current.includes(targetFilterId)) return
    const next = current.filter((id) => id !== sourceFilterId)
    const targetIdx = next.indexOf(targetFilterId)
    next.splice(position === 'after' ? targetIdx + 1 : targetIdx, 0, sourceFilterId)
    set({ pendingFilterSelection: next })
  },

  /**
   * 필터 Settings 업데이트
   */
  updateFilterConfig: (filterType, config) => {
    set({
      pendingFilterConfigs: {
        ...get().pendingFilterConfigs,
        [filterType]: config,
      },
    })
  },

  /**
   * 필터 Settings의 특정 필드 업데이트
   */
  updateFilterConfigField: (filterType, field, value) => {
    const currentConfig = get().pendingFilterConfigs[filterType] || {}
    set({
      pendingFilterConfigs: {
        ...get().pendingFilterConfigs,
        [filterType]: {
          ...currentConfig,
          [field]: value,
        },
      },
    })
  },

  /**
   * 특정 필터의 현재 Settings 가져오기
   */
  getFilterConfig: (filterType) => {
    return get().pendingFilterConfigs[filterType] || {}
  },

  /**
   * 필터 브라우저 내 도구 Select 상태 Settings
   */
  setPendingFilterToolSelection: (toolNames) => {
    set({ pendingFilterToolSelection: [...new Set(toolNames)] })
  },

  /**
   * 필터 브라우저 내 도구 Select 토글
   */
  togglePendingFilterToolSelection: (toolName) => {
    const current = get().pendingFilterToolSelection
    if (current.includes(toolName)) {
      set({ pendingFilterToolSelection: current.filter((name) => name !== toolName) })
    } else {
      set({ pendingFilterToolSelection: [...current, toolName] })
    }
  },

  /**
   * 여러 필터 일괄 Select
   */
  selectMultipleFilters: (filterIds) => {
    const current = get().pendingFilterSelection
    const newFilters = filterIds.filter(id => {
      if (current.includes(id)) return false
      const filter = get().getFilterById(id)
      return !getFilterSelectionLockInfo(filter).locked
    })
    const newConfigs = { ...get().pendingFilterConfigs }

    // 새로 Select된 필터들의 기본 Settings Add
    newFilters.forEach(filterId => {
      const filter = get().getFilterById(filterId)
      if (filter?.filter_type && filter?.manifest?.config) {
        newConfigs[filter.filter_type] = { ...filter.manifest.config }
      }
    })

    set({
      pendingFilterSelection: [...current, ...newFilters],
      pendingFilterConfigs: newConfigs,
    })
  },

  /**
   * 여러 필터 일괄 Clear
   */
  deselectMultipleFilters: (filterIds) => {
    const current = get().pendingFilterSelection
    const newConfigs = { ...get().pendingFilterConfigs }

    // Clear된 필터들의 Settings 제거
    filterIds.forEach(filterId => {
      const filter = get().getFilterById(filterId)
      if (filter?.filter_type) {
        delete newConfigs[filter.filter_type]
      }
    })

    set({
      pendingFilterSelection: current.filter(id => !filterIds.includes(id)),
      pendingFilterConfigs: newConfigs,
    })
  },

  /**
   * Select Reset
   */
  clearFilterSelection: () => set({
    pendingFilterSelection: [],
    pendingFilterConfigs: {},
    pendingFilterToolSelection: [],
  }),

  /**
   * 캐시 무효화 (필터 Create/Edit/Delete 후 호출)
   */
  invalidateFilterCache: () => set({ filtersLastLoaded: null }),
})
