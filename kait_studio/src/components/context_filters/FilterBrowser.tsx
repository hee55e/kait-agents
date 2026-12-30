import { useCallback, useEffect, useMemo, type MouseEvent } from 'react'
import useMediaQuery from '../../hooks/useMediaQuery'
import { createPortal } from 'react-dom'
import { shallow } from 'zustand/shallow'
import { X, Check, Grid, List, Search, SlidersHorizontal } from 'lucide-react'
import clsx from 'clsx'
import useStore from '../../stores/useStore'
import { getFilterSelectionLockInfo } from '../../stores/filterBrowserStore'
import FilterBrowserHeader from './FilterBrowserHeader'
import FilterCategoryNav from './FilterCategoryNav'
import FilterGrid from './FilterGrid'
import FilterDetailPanel from './FilterDetailPanel'
import PipelineAssemblyDock from './PipelineAssemblyDock'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import { useTranslation } from '../../locales'

/** Filter type */
interface ContextFilter {
  filter_id: string
  name: string
  filter_type: string
  output_type: string
  [key: string]: unknown
}

/** View mode */
type ViewMode = 'grid' | 'list'

/** Browser mode */
type BrowserMode = 'browse' | 'select'

/** Store state slice */
interface StoreState {
  // UI 상태 (uiStore)
  filterBrowserOpen: boolean
  filterBrowserMode: BrowserMode
  filterBrowserProcessorId: string | null
  closeFilterBrowser: () => void
  completeFilterBrowserSelection: (
    filterIds: string[],
    configs: Record<string, Record<string, unknown>>,
    selectedTools?: string[]
  ) => void

  // 데이터 상태 (filterBrowserStore)
  allFilters: ContextFilter[]
  filtersLoading: boolean
  filtersError: string | null
  getFilteredFilters: () => ContextFilter[]
  loadAllFilters: () => void

  // 필터 상태
  filterViewMode: ViewMode
  setFilterViewMode: (mode: ViewMode) => void
  focusedFilterId: string | null
  filterSearchQuery: string
  selectedFilterCategory: string
  selectedFilterSources: string[]

  // Select 상태
  pendingFilterSelection: string[]
  pendingFilterConfigs: Record<string, Record<string, unknown>>
  pendingFilterToolSelection: string[]
  clearFilterSelection: () => void
}

/**
 * Filter Browser - 컨텍스트 필터 탐색/Select 모달
 *
 * 두 가지 모드:
 * - browse: 필터 탐색만 (상세 Info)
 * - select: 필터 Select + Settings 후 Apply (ProcessorEditor 연동)
 */
function FilterBrowser() {
  const { t } = useTranslation()
  const {
    // UI 상태 (uiStore)
    filterBrowserOpen,
    filterBrowserMode,
    filterBrowserProcessorId,
    closeFilterBrowser,
    completeFilterBrowserSelection,

    // 데이터 상태 (filterBrowserStore)
    allFilters,
    filtersLoading,
    filtersError,
    getFilteredFilters,
    loadAllFilters,

    // 필터 상태
    filterViewMode,
    setFilterViewMode,
    focusedFilterId,
    filterSearchQuery,
    selectedFilterCategory,
    selectedFilterSources,

    // Select 상태
    pendingFilterSelection,
    pendingFilterConfigs,
    pendingFilterToolSelection,
    clearFilterSelection,
  } = useStore((state) => ({
    filterBrowserOpen: (state as any).filterBrowserOpen,
    filterBrowserMode: (state as any).filterBrowserMode,
    filterBrowserProcessorId: (state as any).filterBrowserProcessorId,
    closeFilterBrowser: (state as any).closeFilterBrowser,
    completeFilterBrowserSelection: (state as any).completeFilterBrowserSelection,
    allFilters: (state as any).allFilters,
    filtersLoading: (state as any).filtersLoading,
    filtersError: (state as any).filtersError,
    getFilteredFilters: (state as any).getFilteredFilters,
    loadAllFilters: (state as any).loadAllFilters,
    filterViewMode: (state as any).filterViewMode,
    setFilterViewMode: (state as any).setFilterViewMode,
    focusedFilterId: (state as any).focusedFilterId,
    filterSearchQuery: (state as any).filterSearchQuery,
    selectedFilterCategory: (state as any).selectedFilterCategory,
    selectedFilterSources: (state as any).selectedFilterSources,
    pendingFilterSelection: (state as any).pendingFilterSelection,
    pendingFilterConfigs: (state as any).pendingFilterConfigs,
    pendingFilterToolSelection: (state as any).pendingFilterToolSelection,
    clearFilterSelection: (state as any).clearFilterSelection,
  }), shallow) as StoreState

  // 모달 열릴 때 필터 로드
  useEffect(() => {
    if (filterBrowserOpen) {
      loadAllFilters()
    }
  }, [filterBrowserOpen, loadAllFilters])

  // 필터링된 필터 목록
  const isMobileLayout = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })

  const filteredFilters = useMemo(() => {
    return getFilteredFilters()
  }, [allFilters, filterSearchQuery, selectedFilterCategory, selectedFilterSources, getFilteredFilters])

  const filterById = useMemo(() => {
    const next = new Map<string, ContextFilter>()
    for (const filter of allFilters) {
      next.set(filter.filter_id, filter)
    }
    return next
  }, [allFilters])

  // 포커스된 필터 상세 Info
  const focusedFilter = useMemo((): ContextFilter | null => {
    if (!focusedFilterId) return null
    return filterById.get(focusedFilterId) || null
  }, [focusedFilterId, filterById])

  // Select Done 핸들러
  const handleApplySelection = useCallback(() => {
    const selectedFilters = pendingFilterSelection
      .map((filterId) => filterById.get(filterId))
      .filter((filter): filter is ContextFilter => Boolean(filter))
    const allowedFilters = selectedFilters.filter((filter) => !getFilterSelectionLockInfo(filter).locked)
    const allowedFilterIds = allowedFilters.map((filter) => filter.filter_id)
    const allowedFilterTypes = new Set(allowedFilters.map((filter) => filter.filter_type))
    const allowedConfigs = Object.fromEntries(
      Object.entries(pendingFilterConfigs).filter(([filterType]) => allowedFilterTypes.has(filterType))
    )

    completeFilterBrowserSelection(allowedFilterIds, allowedConfigs, pendingFilterToolSelection)
    clearFilterSelection()
  }, [pendingFilterSelection, filterById, pendingFilterConfigs, pendingFilterToolSelection, completeFilterBrowserSelection, clearFilterSelection])

  // 모달 Close 핸들러
  const handleClose = useCallback(() => {
    closeFilterBrowser()
    clearFilterSelection()
  }, [closeFilterBrowser, clearFilterSelection])
  const overlayDismiss = useOverlayDismissGuard(handleClose)

  const handleContentClick = useCallback((e: MouseEvent<HTMLDivElement>) => {
    e.stopPropagation()
  }, [])

  const selectableSelectionCount = useMemo(() => {
    return pendingFilterSelection.filter((filterId) => {
      const filter = filterById.get(filterId)
      if (!filter) return false
      return !getFilterSelectionLockInfo(filter).locked
    }).length
  }, [pendingFilterSelection, filterById])

  if (!filterBrowserOpen) return null

  const isSelectMode = filterBrowserMode === 'select'
  const effectiveViewMode: ViewMode = isMobileLayout ? 'list' : filterViewMode

  return createPortal(
    <div
      className="fixed inset-0 z-[9999] flex items-center justify-center p-2 sm:p-4 font-sans text-ide-text"
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* Backdrop */}
      <div
        className="modal-backdrop-heavy"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* Modal Content */}
      <div
        className="modal-surface-solid filter-browser-modal relative z-10 flex h-[90vh] w-[94vw] max-w-[1800px] flex-col overflow-hidden rounded-2xl"
        onClick={handleContentClick}
      >
        {/* Header */}
        <div className="filter-browser-modal__topbar flex shrink-0 flex-wrap items-start justify-between gap-3 border-b border-ide-border/55 px-4 py-3 sm:items-center">
          <div className="flex min-w-0 items-center gap-3">
            <div className="fb-tile h-10 w-10">
              <SlidersHorizontal size={18} strokeWidth={1.8} />
            </div>
            <div className="min-w-0">
              <h2 className="flex min-w-0 items-center gap-2 text-sm font-semibold text-ide-text">
                <span className="truncate">{isSelectMode ? t('filterBrowser.title.select') : t('filterBrowser.title.browse')}</span>
                <span className="fb-chip fb-chip--neutral !text-xs !font-normal">
                  {t('filterBrowser.items', { count: allFilters.length })}
                </span>
              </h2>
            </div>
          </div>
          <div className="flex w-full items-center justify-end gap-2 sm:w-auto">
            {/* 뷰 모드 토글 */}
            {!isMobileLayout && (
              <div className="filter-browser-view-toggle flex items-center overflow-hidden rounded-xl border border-ide-border/70 p-0.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.035)]">
                <button
                  onClick={() => setFilterViewMode('grid')}
                  className={clsx(
                    'rounded-lg p-1.5 transition-colors',
                    filterViewMode === 'grid'
                      ? 'bg-ide-active text-ide-accent ring-1'
                      : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
                  )}
                  title={t('filterBrowser.view.grid')}
                >
                  <Grid size={14} />
                </button>
                <button
                  onClick={() => setFilterViewMode('list')}
                  className={clsx(
                    'rounded-lg p-1.5 transition-colors',
                    filterViewMode === 'list'
                      ? 'bg-ide-active text-ide-accent ring-1'
                      : 'text-ide-muted hover:bg-ide-hover hover:text-ide-text'
                  )}
                  title={t('filterBrowser.view.list')}
                >
                  <List size={14} />
                </button>
              </div>
            )}

            {/* Select 모드: Apply 버튼 */}
            {isSelectMode && (
              <button
                onClick={handleApplySelection}
                className="btn-primary text-xs flex items-center gap-1 px-3 py-1.5"
                disabled={selectableSelectionCount === 0}
              >
                <Check size={14} />
                {t('filterBrowser.actions.apply', { count: selectableSelectionCount })}
              </button>
            )}

            {/* Close 버튼 */}
            <button
              onClick={handleClose}
              className="rounded-lg p-1.5 text-ide-muted transition-colors hover:bg-[color:var(--status-danger-surface)] hover:text-[color:var(--status-danger-text)]"
            >
              <X size={18} />
            </button>
          </div>
        </div>

        {/* Search & Filters */}
        <FilterBrowserHeader />

        {/* Main Content */}
        <div className="filter-browser-modal__content flex min-h-0 flex-1 flex-col overflow-hidden xl:flex-row">
          {/* Left: Category Navigation */}
          {!isMobileLayout && <FilterCategoryNav />}

          {/* Center: Filter Grid/List */}
          <div className="filter-browser-modal__main relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
            {filtersLoading ? (
              <div className="flex-1 flex items-center justify-center">
                <div className="text-ide-muted text-sm flex flex-col items-center gap-2">
                  <div className="w-6 h-6 border-2 border-ide-muted border-t-ide-accent rounded-full animate-spin"></div>
                  {t('filterBrowser.state.loading')}
                </div>
              </div>
            ) : filtersError ? (
              <div className="flex-1 flex items-center justify-center">
                <div className="rounded-lg border border-[color:var(--status-danger-border)] bg-[color:var(--status-danger-surface)] px-4 py-2 text-sm text-[color:var(--status-danger-text)]">
                  {filtersError}
                </div>
              </div>
            ) : filteredFilters.length === 0 ? (
              <div className="flex-1 flex items-center justify-center">
                <div className="text-ide-muted text-sm flex flex-col items-center gap-2">
                  <Search size={24} className="opacity-20" />
                  {t('filterBrowser.state.empty')}
                </div>
              </div>
            ) : (
              <FilterGrid
                filters={filteredFilters}
                viewMode={effectiveViewMode}
                isSelectMode={isSelectMode}
              />
            )}

            {/* 하단 그라데이션 오버레이 (스크롤 힌트) */}
            <div className="pointer-events-none absolute bottom-0 left-0 right-0 h-5 bg-gradient-to-t from-[color:var(--bg-primary)] to-transparent opacity-45" />
          </div>

          {/* Right: Detail Panel */}
          {focusedFilter && (
            <FilterDetailPanel
              filter={focusedFilter}
              isSelectMode={isSelectMode}
              processorId={filterBrowserProcessorId || undefined}
            />
          )}
        </div>

        {/* Pipeline Assembly Dock (Select 모드) */}
        {!isMobileLayout && isSelectMode && <PipelineAssemblyDock />}
      </div>
    </div>,
    document.body
  )
}

export default FilterBrowser
