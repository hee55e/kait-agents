import { Layers, MessageSquare, User, HelpCircle, Sparkles, Check, Star, FileText, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import { useMemo } from 'react'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import {
  OUTPUT_TYPE_CONFIG,
  FILTER_SOURCE_CATEGORY_CONFIG,
  matchesAnyFilterSource,
  isRecommendedFilter,
  type OutputTypeConfig,
  type ContextFilter,
  type FilterSourceCategory,
} from '../../stores/filterBrowserStore'

interface OutputCategoryStat {
  key: string
  label: string
  shortLabel: string
  count: number
  selectedCount: number
  priority: number
  config: OutputTypeConfig
  Icon: LucideIcon
}

interface SourceCategoryStat {
  key: FilterSourceCategory
  label: string
  shortLabel: string
  count: number
  selected: boolean
  config: OutputTypeConfig
  Icon: LucideIcon
}

interface ShortcutCategoryStat {
  key: 'favorites' | 'recommended'
  label: string
  shortLabel: string
  count: number
  selectedCount: number
  Icon: LucideIcon
}

const OUTPUT_CATEGORY_ICONS: Record<string, LucideIcon> = {
  system_prompt_parts: Layers,
  history_parts: MessageSquare,
  pre_input_context_parts: FileText,
  user_prompt_parts: User,
  late_context_parts: Sparkles,
  other: HelpCircle,
}

const SOURCE_CATEGORY_ICONS: Record<FilterSourceCategory, LucideIcon> = {
  'variant:base': Layers,
  'variant:custom': Sparkles,
  'scope:user': User,
}

interface StoreState {
  selectedFilterCategory: string
  setFilterCategory: (category: string) => void
  selectedFilterSources: FilterSourceCategory[]
  toggleFilterSource: (source: FilterSourceCategory) => void
  favoriteFilterTypes: string[]
  pendingFilterSelection: string[]
  allFilters: ContextFilter[]
}

const SOURCE_KEYS = Object.keys(FILTER_SOURCE_CATEGORY_CONFIG) as FilterSourceCategory[]

function FilterCategoryNav() {
  const { t } = useTranslation()
  const {
    selectedFilterCategory,
    setFilterCategory,
    selectedFilterSources,
    toggleFilterSource,
    favoriteFilterTypes,
    pendingFilterSelection,
    allFilters,
  } = useStore((state) => ({
    selectedFilterCategory: (state as any).selectedFilterCategory,
    setFilterCategory: (state as any).setFilterCategory,
    selectedFilterSources: (state as any).selectedFilterSources,
    toggleFilterSource: (state as any).toggleFilterSource,
    favoriteFilterTypes: (state as any).favoriteFilterTypes,
    pendingFilterSelection: (state as any).pendingFilterSelection,
    allFilters: (state as any).allFilters,
  }), shallow) as StoreState

  const selectedSet = useMemo(() => new Set(pendingFilterSelection as string[]), [pendingFilterSelection])
  const favoriteTypeSet = useMemo(
    () => new Set((favoriteFilterTypes as string[]).map((item) => String(item || '').toLowerCase())),
    [favoriteFilterTypes]
  )

  const {
    outputCategoryStats,
    sourceCategoryStats,
    favoriteFiltersCount,
    favoriteSelectedCount,
    recommendedFiltersCount,
    recommendedSelectedCount,
    totalVisibleFilters,
  } = useMemo(() => {
    const outputStatsMap: Record<string, { count: number; selectedCount: number }> = {}
    const sourceCounts: Record<string, number> = {}

    for (const key of Object.keys(OUTPUT_TYPE_CONFIG)) {
      outputStatsMap[key] = { count: 0, selectedCount: 0 }
    }
    for (const sourceKey of SOURCE_KEYS) {
      sourceCounts[sourceKey] = 0
    }

    let favoriteFiltersCount = 0
    let favoriteSelectedCount = 0
    let recommendedFiltersCount = 0
    let recommendedSelectedCount = 0
    let totalVisibleFilters = 0

    for (const filter of (allFilters || []) as ContextFilter[]) {
      for (const sourceKey of SOURCE_KEYS) {
        if (matchesAnyFilterSource(filter, [sourceKey])) {
          sourceCounts[sourceKey] = (sourceCounts[sourceKey] || 0) + 1
        }
      }

      if (!matchesAnyFilterSource(filter, selectedFilterSources)) continue

      totalVisibleFilters += 1

      const outputType = String(filter.output_type || 'other')
      const isSelected = selectedSet.has(filter.filter_id)
      const bucket = outputStatsMap[outputType] || outputStatsMap.other
      if (bucket) {
        bucket.count += 1
        if (isSelected) bucket.selectedCount += 1
      }

      const isFavorite = favoriteTypeSet.has(String(filter.filter_type || '').trim().toLowerCase())
      if (isFavorite) {
        favoriteFiltersCount += 1
        if (isSelected) favoriteSelectedCount += 1
      }

      if (isRecommendedFilter(filter)) {
        recommendedFiltersCount += 1
        if (isSelected) recommendedSelectedCount += 1
      }
    }

    const outputCategoryStats: OutputCategoryStat[] = Object.entries(OUTPUT_TYPE_CONFIG)
      .map(([key, config]) => {
        const bucket = outputStatsMap[key] || { count: 0, selectedCount: 0 }
        return {
          key,
          label: config.label,
          shortLabel: config.shortLabel,
          count: bucket.count,
          selectedCount: bucket.selectedCount,
          priority: config.priority,
          config,
          Icon: OUTPUT_CATEGORY_ICONS[key] || HelpCircle,
        }
      })
      .sort((a, b) => a.priority - b.priority)

    const sourceCategoryStats: SourceCategoryStat[] = (Object.entries(FILTER_SOURCE_CATEGORY_CONFIG) as [
      FilterSourceCategory,
      OutputTypeConfig,
    ][]).map(([key, config]) => ({
      key,
      label: config.label,
      shortLabel: config.shortLabel,
      count: sourceCounts[key] || 0,
      selected: (selectedFilterSources as FilterSourceCategory[]).includes(key),
      config,
      Icon: SOURCE_CATEGORY_ICONS[key],
    }))

    return {
      outputCategoryStats,
      sourceCategoryStats,
      favoriteFiltersCount,
      favoriteSelectedCount,
      recommendedFiltersCount,
      recommendedSelectedCount,
      totalVisibleFilters,
    }
  }, [allFilters, selectedFilterSources, selectedSet, favoriteTypeSet])

  const shortcutCategoryStats: ShortcutCategoryStat[] = useMemo(() => [
    {
      key: 'favorites',
      label: t('contextFiltersNav.shortcuts.favorites.label'),
      shortLabel: t('contextFiltersNav.shortcuts.favorites.shortLabel'),
      count: favoriteFiltersCount,
      selectedCount: favoriteSelectedCount,
      Icon: Star,
    },
    {
      key: 'recommended',
      label: t('contextFiltersNav.shortcuts.recommended.label'),
      shortLabel: t('contextFiltersNav.shortcuts.recommended.shortLabel'),
      count: recommendedFiltersCount,
      selectedCount: recommendedSelectedCount,
      Icon: Sparkles,
    },
  ], [favoriteFiltersCount, favoriteSelectedCount, recommendedFiltersCount, recommendedSelectedCount, t])

  const totalSelectedFilters = selectedSet.size

  const renderOutputCategoryButton = ({
    key,
    label,
    shortLabel,
    count,
    selectedCount,
    Icon,
  }: OutputCategoryStat) => (
    <button
      key={key}
      onClick={() => setFilterCategory(key)}
      data-fb-part={key}
      className={clsx(
        'fb-nav-item w-full flex items-center gap-3 px-3 py-2.5 text-left group text-ide-text',
        selectedFilterCategory === key && 'is-active'
      )}
    >
      <div className="fb-nav-tile w-8 h-8">
        <Icon size={16} />
      </div>

      <div className="flex-1 min-w-0">
        <div className="fb-nav-title text-xs font-semibold truncate">{shortLabel}</div>
        <div className="text-2xs text-ide-muted truncate">{label}</div>
      </div>

      <div className="flex flex-col items-end gap-0.5">
        <span className="fb-count">{count}</span>
        {selectedCount > 0 && (
          <span className="fb-chip fb-chip--hue">{selectedCount}</span>
        )}
      </div>
    </button>
  )

  const renderSourceToggleButton = ({ key, label, shortLabel, count, selected, Icon }: SourceCategoryStat) => (
    <button
      key={key}
      onClick={() => toggleFilterSource(key)}
      className={clsx(
        'fb-nav-item w-full flex items-center gap-3 px-3 py-2.5 text-left group text-ide-text',
        selected && 'is-active'
      )}
      title={label}
    >
      <div className="fb-nav-tile w-8 h-8">
        <Icon size={16} />
      </div>

      <div className="flex-1 min-w-0">
        <div className="fb-nav-title text-xs font-semibold truncate">{shortLabel}</div>
        <div className="text-2xs text-ide-muted truncate">{label}</div>
      </div>

      <div className="flex items-center gap-1.5">
        {selected && (
          <div className="flex h-4 w-4 items-center justify-center rounded-full bg-[color:var(--accent-primary)] text-[color:var(--bg-primary)]">
            <Check size={10} strokeWidth={3} />
          </div>
        )}
        <span className="fb-count">{count}</span>
      </div>
    </button>
  )

  const renderShortcutButton = ({ key, label, shortLabel, count, selectedCount, Icon }: ShortcutCategoryStat) => (
    <button
      key={key}
      onClick={() => setFilterCategory(key)}
      className={clsx(
        'fb-nav-item w-full flex items-center gap-3 px-3 py-2.5 text-left group text-ide-text',
        selectedFilterCategory === key && 'is-active'
      )}
      title={label}
    >
      <div className="fb-nav-tile w-8 h-8">
        <Icon size={16} />
      </div>

      <div className="flex-1 min-w-0">
        <div className="fb-nav-title text-xs font-semibold truncate">{shortLabel}</div>
        <div className="text-2xs text-ide-muted truncate">{label}</div>
      </div>

      <div className="flex flex-col items-end gap-0.5">
        <span className="fb-count">{count}</span>
        {selectedCount > 0 && (
          <span className="fb-chip fb-chip--hue fb-chip--accent">{selectedCount}</span>
        )}
      </div>
    </button>
  )

  return (
    <div className="filter-browser-modal__nav flex max-h-[38vh] w-full shrink-0 flex-col overflow-hidden border-b border-ide-border/50 xl:max-h-none xl:w-56 xl:border-b-0 xl:border-r">
      <div className="p-2 border-b border-ide-border/50">
        <button
          onClick={() => setFilterCategory('all')}
          className={clsx(
            'fb-nav-item w-full flex items-center gap-3 px-3 py-2.5 text-left text-ide-text',
            selectedFilterCategory === 'all' && 'is-active'
          )}
        >
          <div className="fb-nav-tile w-8 h-8">
            <Layers size={16} />
          </div>
          <div className="flex-1 min-w-0">
            <div className="fb-nav-title text-sm font-medium">{t('contextFiltersNav.allFilters')}</div>
            <div className="text-xs text-ide-muted">
              {t('contextFiltersNav.filterCount', { count: totalVisibleFilters })}
            </div>
          </div>
          {totalSelectedFilters > 0 && (
            <span className="fb-chip fb-chip--hue fb-chip--accent">
              {totalSelectedFilters}
            </span>
          )}
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-2 space-y-1">
        <div className="fb-label px-2 pt-1 pb-1">
          {t('contextFiltersNav.quickAccess')}
        </div>
        {shortcutCategoryStats.map(renderShortcutButton)}

        <div className="fb-label mt-3 px-2 pt-1 pb-1">
          {t('contextFiltersNav.source')}
        </div>
        {sourceCategoryStats.map(renderSourceToggleButton)}

        <div className="fb-label mt-3 px-2 pt-1 pb-1">
          {t('contextFiltersNav.outputType')}
        </div>
        {outputCategoryStats.map(renderOutputCategoryButton)}
      </div>

      <div className="p-3 border-t border-ide-border/50 text-2xs text-ide-muted">
        <div className="fb-label mb-1.5">{t('contextFiltersNav.sourceLogic.title')}</div>
        <div className="space-y-1">
          <div>{t('contextFiltersNav.sourceLogic.multiSelect')}</div>
          <div>{t('contextFiltersNav.sourceLogic.singleOutputType')}</div>
          <div>{t('contextFiltersNav.sourceLogic.defaultBase')}</div>
        </div>
      </div>
    </div>
  )
}

export default FilterCategoryNav
