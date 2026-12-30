import { Search, X, Filter } from 'lucide-react'
import useMediaQuery from '../../hooks/useMediaQuery'
import clsx from 'clsx'
import { useMemo, type ChangeEvent } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import {
  OUTPUT_TYPE_CONFIG,
  FILTER_SOURCE_CATEGORY_CONFIG,
  matchesAnyFilterSource,
  isRecommendedFilter,
  type ContextFilter,
  type FilterSourceCategory,
} from '../../stores/filterBrowserStore'

interface StoreState {
  filterSearchQuery: string
  setFilterSearchQuery: (query: string) => void
  selectedFilterCategory: string
  setFilterCategory: (category: string) => void
  selectedFilterSources: FilterSourceCategory[]
  toggleFilterSource: (source: FilterSourceCategory) => void
  favoriteFilterTypes: string[]
  allFilters: ContextFilter[]
  resetFilterFilters: () => void
}

function FilterBrowserHeader() {
  const { t } = useTranslation()
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })
  const {
    filterSearchQuery,
    setFilterSearchQuery,
    selectedFilterCategory,
    setFilterCategory,
    selectedFilterSources,
    toggleFilterSource,
    favoriteFilterTypes,
    allFilters,
    resetFilterFilters,
  } = useStore((state) => ({
    filterSearchQuery: (state as any).filterSearchQuery,
    setFilterSearchQuery: (state as any).setFilterSearchQuery,
    selectedFilterCategory: (state as any).selectedFilterCategory,
    setFilterCategory: (state as any).setFilterCategory,
    selectedFilterSources: (state as any).selectedFilterSources,
    toggleFilterSource: (state as any).toggleFilterSource,
    favoriteFilterTypes: (state as any).favoriteFilterTypes,
    allFilters: (state as any).allFilters,
    resetFilterFilters: (state as any).resetFilterFilters,
  }), shallow) as StoreState

  const favoriteTypeSet = useMemo(() =>
    new Set((favoriteFilterTypes || []).map((value) => String(value || '').toLowerCase())),
    [favoriteFilterTypes]
  )

  const { sourceFilteredFilters, outputCategoryStats, favoritesCount, recommendedCount } = useMemo(() => {
    const next: Record<string, number> = {}
    let favoritesCount = 0
    let recommendedCount = 0
    const filtered: ContextFilter[] = []

    for (const key of Object.keys(OUTPUT_TYPE_CONFIG)) {
      next[key] = 0
    }

    for (const filter of allFilters || []) {
      if (!matchesAnyFilterSource(filter, selectedFilterSources)) continue

      filtered.push(filter)

      const key = (filter.output_type || 'other')
      next[key] = (next[key] || 0) + 1

      if (favoriteTypeSet.has(String(filter.filter_type || '').trim().toLowerCase())) {
        favoritesCount += 1
      }
      if (isRecommendedFilter(filter)) {
        recommendedCount += 1
      }
    }

    return {
      sourceFilteredFilters: filtered,
      outputCategoryStats: next,
      favoritesCount,
      recommendedCount,
    }
  }, [allFilters, selectedFilterSources, favoriteTypeSet])

  const totalFilters = sourceFilteredFilters.length
  const hasDefaultSourceOnly = selectedFilterSources.length === 1 && selectedFilterSources[0] === 'variant:base'
  const selectedOutputCategoryConfig = OUTPUT_TYPE_CONFIG[selectedFilterCategory]
  const selectedCategoryLabel =
    selectedFilterCategory === 'favorites'
      ? t('filterBrowser.header.categories.favorites')
      : selectedFilterCategory === 'recommended'
        ? t('filterBrowser.header.categories.recommended')
        : (selectedOutputCategoryConfig?.shortLabel || selectedFilterCategory)

  return (
    <div className="filter-browser-modal__searchbar border-b border-ide-border/50 px-4 py-3">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <div className="focus-owner-shell fb-inset relative w-full flex-1">
          <Search
            size={16}
            className="absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted pointer-events-none"
          />
          <input
            type="text"
            value={filterSearchQuery}
            onChange={(e: ChangeEvent<HTMLInputElement>) => setFilterSearchQuery(e.target.value)}
            placeholder={t('filterBrowser.header.searchPlaceholder')}
            className="focus-owner-input w-full pl-10 pr-10 py-2 text-sm text-ide-text placeholder:text-ide-muted/50"
          />
          {filterSearchQuery && (
            <button
              onClick={() => setFilterSearchQuery('')}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-ide-muted hover:text-ide-text"
            >
              <X size={16} />
            </button>
          )}
        </div>

        <div className="flex w-full items-center gap-2 sm:w-auto sm:flex-none">
          <Filter size={16} className="text-ide-muted" />
          <select
            value={selectedFilterCategory}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => setFilterCategory(e.target.value)}
            className="calm-focus-field fb-inset min-w-0 flex-1 border-0 px-3 py-2 text-sm text-ide-text sm:min-w-[220px] sm:flex-none"
          >
            <option value="all">{t('filterBrowser.header.options.all', { count: totalFilters })}</option>
            <option value="favorites">{t('filterBrowser.header.options.favorites', { count: favoritesCount })}</option>
            <option value="recommended">{t('filterBrowser.header.options.recommended', { count: recommendedCount })}</option>
            {Object.entries(OUTPUT_TYPE_CONFIG)
              .sort((a, b) => a[1].priority - b[1].priority)
              .map(([key, config]) => (
                <option key={key} value={key}>
                  {config.shortLabel} ({outputCategoryStats[key] || 0})
                </option>
              ))}
          </select>
        </div>

        {(filterSearchQuery || selectedFilterCategory !== 'all' || !hasDefaultSourceOnly) && (
          <button
            onClick={resetFilterFilters}
            className="text-xs text-ide-muted hover:text-ide-accent transition-colors"
          >
            {t('filterBrowser.header.reset')}
          </button>
        )}
      </div>

      {isMobileLayout && (
        <div className="mt-3 flex items-center gap-2 overflow-x-auto pb-1 scrollbar-hide">
          {(Object.entries(FILTER_SOURCE_CATEGORY_CONFIG) as [FilterSourceCategory, typeof FILTER_SOURCE_CATEGORY_CONFIG[FilterSourceCategory]][]).map(([source, config]) => {
            const selected = selectedFilterSources.includes(source)
            return (
              <button
                key={source}
                type="button"
                onClick={() => toggleFilterSource(source)}
                className={clsx(
                  'fb-chip shrink-0 !px-3 !py-1.5 !text-xs transition-colors',
                  selected ? 'fb-chip--hue fb-chip--accent' : 'fb-chip--neutral hover:text-ide-text'
                )}
              >
                {config.shortLabel}
              </button>
            )
          })}
        </div>
      )}

      {!isMobileLayout && (filterSearchQuery || selectedFilterCategory !== 'all' || selectedFilterSources.length > 0) && (
        <div className="flex flex-wrap items-center gap-2 mt-2">
          {filterSearchQuery && (
            <span className="fb-chip fb-chip--hue fb-chip--accent gap-1 !text-xs !py-1">
              {t('filterBrowser.header.chips.search', { value: filterSearchQuery })}
              <button
                onClick={() => setFilterSearchQuery('')}
                className="rounded-full p-0.5 hover:opacity-70"
              >
                <X size={10} />
              </button>
            </span>
          )}

          {selectedFilterCategory !== 'all' && (
            <span
              data-fb-part={selectedOutputCategoryConfig ? selectedFilterCategory : undefined}
              className={clsx(
                'fb-chip fb-chip--hue gap-1 !text-xs !py-1',
                !selectedOutputCategoryConfig && 'fb-chip--accent'
              )}
            >
              {t('filterBrowser.header.chips.category', { value: selectedCategoryLabel })}
              <button
                onClick={() => setFilterCategory('all')}
                className="hover:opacity-70 rounded-full p-0.5"
              >
                <X size={10} />
              </button>
            </span>
          )}

          {selectedFilterSources.map((source: FilterSourceCategory) => {
            const config = FILTER_SOURCE_CATEGORY_CONFIG[source]
            return (
              <span key={source} className="fb-chip fb-chip--neutral gap-1 !text-xs !py-1">
                {t('filterBrowser.header.chips.source', { value: config?.shortLabel || source })}
                <button
                  onClick={() => toggleFilterSource(source)}
                  className="rounded-full p-0.5 hover:bg-ide-hover hover:text-ide-text"
                >
                  <X size={10} />
                </button>
              </span>
            )
          })}
        </div>
      )}
    </div>
  )
}

export default FilterBrowserHeader
