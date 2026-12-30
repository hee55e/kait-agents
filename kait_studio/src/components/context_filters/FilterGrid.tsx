import {
  Check, Clock, MessageSquare, User, Layers, Tag,
  Brain, Cpu, Target, Database, Code, Terminal, Zap, Globe,
  AlertCircle, Sparkles, FileText, Image as ImageIcon, Lock, Star,
  type LucideIcon
} from 'lucide-react'
import clsx from 'clsx'
import { memo, useCallback, useMemo, type DragEvent, type MouseEvent } from 'react'
import useMediaQuery from '../../hooks/useMediaQuery'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { OUTPUT_TYPE_CONFIG, getFilterSelectionLockInfo, isRecommendedFilter } from '../../stores/filterBrowserStore'
import { FILTER_DND_MIME, filterDndPartMime } from './filterDnd'
import { useTranslation } from '../../locales'

/** Filter manifest */
interface FilterManifest {
  description?: string
  tags?: string[]
  version?: string
  icon?: string
  icon_url?: string
  filter_variant?: string
  recommended?: boolean
  [key: string]: unknown
}

/** Filter type */
interface ContextFilter {
  filter_id: string
  name: string
  filter_type: string
  output_type: string
  description?: string
  filter_variant?: 'base' | 'custom' | 'sandbox' | 'plugin' | 'unknown' | string
  filter_scope?: 'system' | 'user' | string
  manifest?: FilterManifest
  [key: string]: unknown
}

/** View mode */
type ViewMode = 'grid' | 'list'

/** Component props */
interface FilterGridProps {
  filters: ContextFilter[]
  viewMode: ViewMode
  isSelectMode: boolean
}

/** Filter item props */
interface FilterItemProps {
  filterId: string
  filter: ContextFilter
  isSelected: boolean
  isFocused: boolean
  isSelectMode: boolean
  isFavorite: boolean
  isRecommended: boolean
  selectionLocked: boolean
  lockReason?: string
  compactMobile?: boolean
  onClick: (filterId: string) => void
  onSelect: (filterId: string, e: MouseEvent) => void
  onToggleFavorite: (filterType: string, e: MouseEvent) => void
}

/** Store state slice */
interface StoreState {
  pendingFilterSelection: string[]
  toggleFilterSelection: (filterId: string) => void
  favoriteFilterTypes: string[]
  toggleFavoriteFilterType: (filterType: string) => void
  focusedFilterId: string | null
  setFocusedFilter: (filterId: string) => void
}

interface SelectionLockMapEntry {
  locked: boolean
  reason?: string
}

// 아이콘 이름 매핑 (manifest.icon -> Component)
const ICON_MAP: Record<string, LucideIcon> = {
  brain: Brain,
  cpu: Cpu,
  target: Target,
  clock: Clock,
  database: Database,
  code: Code,
  terminal: Terminal,
  zap: Zap,
  globe: Globe,
  user: User,
  layers: Layers,
  message: MessageSquare,
  chat: MessageSquare,
  tag: Tag,
  alert: AlertCircle,
  sparkles: Sparkles,
  file: FileText,
  image: ImageIcon,
}

// 필터 타입별 기본 아이콘 매핑 (Fallback)
const TYPE_ICONS: Record<string, LucideIcon> = {
  time: Clock,
  chat_history: MessageSquare,
  user_prompt: User,
  ai_profile: Layers,
  corpus: Tag,
  project: Tag,
  workspace: Tag,
}

const FILTER_VARIANT_LABEL: Record<string, string> = {
  base: 'BASE',
  custom: 'CUSTOM',
  sandbox: 'SANDBOX',
  plugin: 'PLUGIN',
  unknown: 'UNKNOWN',
}

function resolveFilterVariant(filter: ContextFilter): string {
  const raw = String(filter.filter_variant || filter.manifest?.filter_variant || 'unknown').trim().toLowerCase()
  if (raw === 'base' || raw === 'custom' || raw === 'sandbox' || raw === 'plugin') {
    return raw
  }
  return 'unknown'
}

function resolveFilterScope(filter: ContextFilter): 'system' | 'user' {
  const raw = String(filter.filter_scope || '').trim().toLowerCase()
  return raw === 'user' ? 'user' : 'system'
}

/**
 * 아이콘/이미지 결정 헬퍼 (PipelineAssemblyDock에서도 사용)
 */
export function resolveFilterIcon(filter: Pick<ContextFilter, 'filter_type' | 'manifest'>) {
  const manifest = filter.manifest || {}

  // 1. Manifest Icon URL (Custom Image)
  if (manifest.icon_url) {
    return { type: 'image', value: manifest.icon_url }
  }

  // 2. Manifest Icon Name
  if (manifest.icon && ICON_MAP[manifest.icon.toLowerCase()]) {
    return { type: 'icon', value: ICON_MAP[manifest.icon.toLowerCase()] }
  }

  // 3. Filter Type Mapping
  if (TYPE_ICONS[filter.filter_type]) {
    return { type: 'icon', value: TYPE_ICONS[filter.filter_type] }
  }

  // 4. Default
  return { type: 'icon', value: Layers }
}

/** 라이브러리 카드 → 조립 도크 드래그 시작 (output_type은 MIME 토큰으로 전달) */
function beginLibraryFilterDrag(e: DragEvent<HTMLDivElement>, filter: ContextFilter) {
  e.dataTransfer.setData(FILTER_DND_MIME, filter.filter_id)
  e.dataTransfer.setData(filterDndPartMime(filter.output_type), '1')
  e.dataTransfer.effectAllowed = 'copy'
}

function FilterGrid({ filters, viewMode, isSelectMode }: FilterGridProps) {
  const isCompactMobile = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })
  const {
    pendingFilterSelection,
    toggleFilterSelection,
    favoriteFilterTypes,
    toggleFavoriteFilterType,
    focusedFilterId,
    setFocusedFilter,
  } = useStore((state) => ({
    pendingFilterSelection: (state as any).pendingFilterSelection,
    toggleFilterSelection: (state as any).toggleFilterSelection,
    favoriteFilterTypes: (state as any).favoriteFilterTypes,
    toggleFavoriteFilterType: (state as any).toggleFavoriteFilterType,
    focusedFilterId: (state as any).focusedFilterId,
    setFocusedFilter: (state as any).setFocusedFilter,
  }), shallow) as StoreState

  const pendingFilterSelectionSet = useMemo(
    () => new Set(pendingFilterSelection.map((value) => String(value || '').trim())),
    [pendingFilterSelection]
  )

  const favoriteTypeSet = useMemo(
    () => new Set((favoriteFilterTypes as string[]).map((value) => String(value || '').toLowerCase())),
    [favoriteFilterTypes]
  )

  const selectionLockById = useMemo(() => {
    const next = new Map<string, SelectionLockMapEntry>()
    for (const filter of filters) {
      const lockInfo = getFilterSelectionLockInfo(filter)
      next.set(filter.filter_id, { locked: lockInfo.locked, reason: lockInfo.reason })
    }
    return next
  }, [filters])

  const handleFilterClick = useCallback((filterId: string) => {
    setFocusedFilter(filterId)
  }, [setFocusedFilter])

  const isFavoriteFilter = useCallback((filter: ContextFilter) => {
    return favoriteTypeSet.has(String(filter.filter_type || '').trim().toLowerCase())
  }, [favoriteTypeSet])

  const handleFilterSelect = useCallback((filterId: string, e: MouseEvent) => {
    e.stopPropagation()
    const lockInfo = selectionLockById.get(filterId)
    // 잠금 필터는 신규 선택을 막고, 기존 선택 해제는 허용
    if (lockInfo?.locked && !pendingFilterSelectionSet.has(filterId)) return
    toggleFilterSelection(filterId)
  }, [selectionLockById, pendingFilterSelectionSet, toggleFilterSelection])

  const handleToggleFavorite = useCallback((filterType: string, e: MouseEvent) => {
    e.stopPropagation()
    toggleFavoriteFilterType(filterType)
  }, [toggleFavoriteFilterType])

  if (viewMode === 'list') {
    return (
      <div className="flex-1 overflow-y-auto p-3 sm:p-4 custom-scrollbar">
        <div className="space-y-2">
          {filters.map((filter) => {
            const lockInfo = selectionLockById.get(filter.filter_id)
            return (
            <FilterListItem
              key={filter.filter_id}
              filterId={filter.filter_id}
              filter={filter}
              isSelected={pendingFilterSelectionSet.has(filter.filter_id)}
              isFocused={focusedFilterId === filter.filter_id}
              isSelectMode={isSelectMode}
              isFavorite={isFavoriteFilter(filter)}
              isRecommended={isRecommendedFilter(filter)}
              selectionLocked={Boolean(lockInfo?.locked)}
              lockReason={lockInfo?.reason}
              compactMobile={isCompactMobile}
              onClick={handleFilterClick}
              onSelect={handleFilterSelect}
              onToggleFavorite={handleToggleFavorite}
            />
            )
          })}
        </div>
      </div>
    )
  }

  return (
    <div className="flex-1 overflow-y-auto p-3 sm:p-4 custom-scrollbar">
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-2 2xl:grid-cols-3 gap-4">
        {filters.map(filter => {
          const lockInfo = selectionLockById.get(filter.filter_id)
          return (
          <FilterCard
            key={filter.filter_id}
            filterId={filter.filter_id}
            filter={filter}
            isSelected={pendingFilterSelectionSet.has(filter.filter_id)}
            isFocused={focusedFilterId === filter.filter_id}
            isSelectMode={isSelectMode}
            isFavorite={isFavoriteFilter(filter)}
            isRecommended={isRecommendedFilter(filter)}
            selectionLocked={Boolean(lockInfo?.locked)}
            lockReason={lockInfo?.reason}
            compactMobile={false}
            onClick={handleFilterClick}
            onSelect={handleFilterSelect}
            onToggleFavorite={handleToggleFavorite}
          />
          )}
        )}
      </div>
    </div>
  )
}

/**
 * FilterCard - 그리드 뷰 카드 컴포넌트 (Enhanced Design)
 */
const FilterCard = memo(function FilterCard({
  filterId,
  filter,
  isSelected,
  isFocused,
  isSelectMode,
  isFavorite,
  isRecommended,
  selectionLocked,
  lockReason,
  onClick,
  onSelect,
  onToggleFavorite,
}: FilterItemProps) {
  const { t } = useTranslation()
  const outputTypeConfig = OUTPUT_TYPE_CONFIG[filter.output_type] || OUTPUT_TYPE_CONFIG.other
  const manifest = filter.manifest || {}
  const iconInfo = resolveFilterIcon(filter)
  const Icon = iconInfo.type === 'icon' ? (iconInfo.value as LucideIcon) : Layers
  const variant = resolveFilterVariant(filter)
  const scope = resolveFilterScope(filter)
  const selectLocked = isSelectMode && selectionLocked && !isSelected
  const canDragToDock = isSelectMode && !isSelected && !selectionLocked

  return (
    <div
      onClick={() => onClick(filterId)}
      title={selectLocked ? lockReason : undefined}
      draggable={canDragToDock}
      onDragStart={canDragToDock ? (e) => beginLibraryFilterDrag(e, filter) : undefined}
      data-fb-part={filter.output_type || 'other'}
      className={clsx(
        'fb-card relative p-4 cursor-pointer group flex flex-col overflow-hidden',
        'hover:-translate-y-0.5',
        selectLocked && 'opacity-65',
        isSelected && 'is-selected',
        isFocused && 'is-focused'
      )}
    >
      {selectLocked && (
        <div className="absolute right-2 top-2 flex items-center gap-1 rounded-full border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-2 py-0.5 text-[10px] font-semibold text-[color:var(--status-warning-text)]">
          <Lock size={10} />
          {t('contextFiltersGrid.comingSoon')}
        </div>
      )}

      <div className="flex justify-between items-start mb-3">
        {/* Icon / Image */}
        <div className="fb-tile w-12 h-12 transition-transform group-hover:scale-105">
          {iconInfo.type === 'image' ? (
            <img
              src={iconInfo.value as string}
              alt={filter.name}
              className="w-full h-full object-cover"
            />
          ) : (
            <Icon size={24} />
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={(e) => onToggleFavorite(filter.filter_type, e)}
            title={isFavorite
              ? t('contextFiltersGrid.favorite.remove')
              : t('contextFiltersGrid.favorite.add')}
            className={clsx(
              'w-6 h-6 rounded-full border flex items-center justify-center transition-all',
              isFavorite
                ? 'border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] text-[color:var(--status-warning-text)]'
                : 'border-ide-border text-ide-muted hover:border-[color:var(--status-warning-border)] hover:text-[color:var(--status-warning-text)]'
            )}
          >
            <Star size={13} fill={isFavorite ? 'currentColor' : 'none'} />
          </button>

          {/* Checkbox (Select Mode) */}
          {isSelectMode && (
            <button
              onClick={(e) => onSelect(filterId, e)}
              disabled={selectLocked}
              title={isSelected
                ? t('contextFiltersGrid.select.deselect')
                : t('contextFiltersGrid.select.select')}
              className={clsx(
                'w-6 h-6 rounded-full border flex items-center justify-center transition-all',
                isSelected
                  ? 'border-ide-border/60 bg-ide-active text-ide-accent'
                  : 'border-ide-border hover:border-ide-border hover:text-ide-muted',
                selectLocked && 'opacity-45 cursor-not-allowed'
              )}
            >
              {isSelected && <Check size={14} strokeWidth={3} />}
            </button>
          )}
        </div>
      </div>

      {/* Content */}
      <div className="flex-1 min-w-0 flex flex-col">
        <div className="flex flex-wrap min-w-0 items-start gap-1.5 mb-1">
          <h3 className="text-sm font-bold text-ide-text truncate flex-1 min-w-0" title={filter.name}>
            {filter.name}
          </h3>
          {isSelectMode && isSelected && (
            <span className="fb-chip fb-chip--hue">
              {t('contextFiltersGrid.badges.selected')}
            </span>
          )}
          {/* Version Badge */}
          {manifest.version && (
            <span
              className="fb-chip fb-chip--neutral font-mono max-w-[90px] truncate"
              title={`v${manifest.version}`}
            >
              v{manifest.version}
            </span>
          )}
        </div>

        <p className="text-xs text-ide-muted line-clamp-2 mb-3 h-8 leading-relaxed">
          {filter.description || manifest.description || t('contextFiltersGrid.noDescription')}
        </p>

        <div className="flex flex-wrap min-w-0 items-start gap-1 mb-3">
          {isRecommended && (
            <span className="fb-chip fb-chip--hue fb-chip--accent max-w-[120px] truncate">
              {t('contextFiltersGrid.badges.recommended')}
            </span>
          )}
          {isFavorite && (
            <span className="fb-chip fb-chip--hue fb-chip--warm max-w-[120px] truncate">
              {t('contextFiltersGrid.badges.favorite')}
            </span>
          )}
          <span className="fb-chip fb-chip--neutral max-w-[120px] truncate">
            {FILTER_VARIANT_LABEL[variant] || FILTER_VARIANT_LABEL.unknown}
          </span>
          <span className="fb-chip fb-chip--neutral max-w-[120px] truncate">
            {scope.toUpperCase()}
          </span>
        </div>

        {/* Footer: Tags & Type */}
        <div className="mt-auto flex min-w-0 flex-wrap items-start gap-2 pt-3 border-t border-dashed">
          <div className="flex min-w-0 flex-1 flex-wrap gap-1 overflow-hidden">
            {manifest.tags && manifest.tags.length > 0 ? (
              manifest.tags.slice(0, 2).map((tag: string) => (
                <span
                  key={tag}
                  title={`#${tag}`}
                  className="fb-chip fb-chip--neutral max-w-[72px] truncate"
                >
                  #{tag}
                </span>
              ))
            ) : (
              <span className="text-[10px] italic">{t('contextFiltersGrid.noTags')}</span>
            )}
          </div>

          <span className="fb-chip fb-chip--hue max-w-[160px] truncate">
            {outputTypeConfig.shortLabel}
          </span>
        </div>
      </div>
    </div>
  )
})

/**
 * FilterListItem - 리스트 뷰 아이템 컴포넌트
 */
const FilterListItem = memo(function FilterListItem({
  filterId,
  filter,
  isSelected,
  isFocused,
  isSelectMode,
  isFavorite,
  isRecommended,
  selectionLocked,
  lockReason,
  compactMobile = false,
  onClick,
  onSelect,
  onToggleFavorite,
}: FilterItemProps) {
  const { t } = useTranslation()
  const outputTypeConfig = OUTPUT_TYPE_CONFIG[filter.output_type] || OUTPUT_TYPE_CONFIG.other
  const manifest = filter.manifest || {}
  const iconInfo = resolveFilterIcon(filter)
  const Icon = iconInfo.type === 'icon' ? (iconInfo.value as LucideIcon) : Layers
  const variant = resolveFilterVariant(filter)
  const scope = resolveFilterScope(filter)
  const selectLocked = isSelectMode && selectionLocked && !isSelected

  if (compactMobile) {
    return (
      <div
        onClick={() => onClick(filterId)}
        title={selectLocked ? lockReason : undefined}
        data-fb-part={filter.output_type || 'other'}
        className={clsx(
          'fb-card group relative flex w-full items-start gap-3 px-3 py-3',
          selectLocked && 'opacity-60',
          isSelected && 'is-selected',
          isFocused && 'is-focused'
        )}
      >
        {isSelectMode && (
          <button
            onClick={(e) => onSelect(filterId, e)}
            disabled={selectLocked}
            title={isSelected
              ? t('contextFiltersGrid.select.deselect')
              : t('contextFiltersGrid.select.select')}
            className={clsx(
              'mt-0.5 h-5 w-5 shrink-0 rounded border flex items-center justify-center transition-colors',
              isSelected
                ? 'border-ide-border/60 bg-ide-active text-ide-accent'
                : 'border-ide-border hover:border-ide-border',
              selectLocked && 'opacity-45 cursor-not-allowed'
            )}
          >
            {isSelected && <Check size={12} strokeWidth={3} />}
          </button>
        )}

        <div className="min-w-0 flex-1">
          <div className={clsx('mb-1 text-[10px] font-semibold uppercase tracking-[0.14em]', outputTypeConfig.color)}>
            {outputTypeConfig.shortLabel}
          </div>
          <div className="flex items-start gap-2">
            <h3 className="min-w-0 flex-1 truncate text-sm font-semibold text-ide-text">
              {filter.name}
            </h3>
            {isSelectMode && isSelected && (
              <span className="shrink-0 rounded-full border border-ide-border/60 bg-ide-active px-2 py-0.5 text-[10px] font-semibold text-ide-accent">
                {t('contextFiltersGrid.badges.selected')}
              </span>
            )}
          </div>
          <p className="mt-1 line-clamp-2 text-xs leading-relaxed">
            {filter.description || manifest.description || t('contextFiltersGrid.noDescription')}
          </p>
        </div>
      </div>
    )
  }

  const canDragToDock = isSelectMode && !isSelected && !selectionLocked

  return (
    <div
      onClick={() => onClick(filterId)}
      title={selectLocked ? lockReason : undefined}
      draggable={canDragToDock}
      onDragStart={canDragToDock ? (e) => beginLibraryFilterDrag(e, filter) : undefined}
      data-fb-part={filter.output_type || 'other'}
      className={clsx(
        'fb-card group relative flex items-center gap-4 p-3 cursor-pointer w-full overflow-hidden',
        selectLocked && 'opacity-65',
        isSelected && 'is-selected',
        isFocused && 'is-focused'
      )}
    >
      {selectLocked && (
        <div className="absolute right-2 top-2 flex items-center gap-1 rounded-full border border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] px-2 py-0.5 text-[10px] font-semibold text-[color:var(--status-warning-text)]">
          <Lock size={10} />
          {t('contextFiltersGrid.comingSoon')}
        </div>
      )}

      {/* Checkbox */}
      {isSelectMode && (
        <button
          onClick={(e) => onSelect(filterId, e)}
          disabled={selectLocked}
          title={isSelected
            ? t('contextFiltersGrid.select.deselect')
            : t('contextFiltersGrid.select.select')}
          className={clsx(
            'w-5 h-5 rounded border flex items-center justify-center transition-colors shrink-0',
            isSelected
              ? 'border-ide-border/60 bg-ide-active text-ide-accent'
              : 'border-ide-border hover:border-ide-border',
            selectLocked && 'opacity-45 cursor-not-allowed'
          )}
        >
          {isSelected && <Check size={12} strokeWidth={3} />}
        </button>
      )}

      <button
        onClick={(e) => onToggleFavorite(filter.filter_type, e)}
        title={isFavorite
          ? t('contextFiltersGrid.favorite.remove')
          : t('contextFiltersGrid.favorite.add')}
        className={clsx(
          'w-5 h-5 rounded border flex items-center justify-center transition-colors shrink-0',
          isFavorite
            ? 'border-[color:var(--status-warning-border)] bg-[color:var(--status-warning-surface)] text-[color:var(--status-warning-text)]'
            : 'border-ide-border text-ide-muted hover:border-[color:var(--status-warning-border)] hover:text-[color:var(--status-warning-text)]'
        )}
      >
        <Star size={11} fill={isFavorite ? 'currentColor' : 'none'} />
      </button>

      {/* Icon */}
      <div className="fb-tile w-10 h-10 rounded-[10px]">
        {iconInfo.type === 'image' ? (
          <img
            src={iconInfo.value as string}
            alt={filter.name}
            className="w-full h-full object-cover"
          />
        ) : (
          <Icon size={20} />
        )}
      </div>

      {/* Content */}
      <div className="flex-1 min-w-0 flex flex-col justify-center">
        <div className="flex flex-wrap min-w-0 items-start gap-1.5">
          <h3 className="text-sm font-semibold text-ide-text truncate flex-1 min-w-0">
            {filter.name}
          </h3>
          {isSelectMode && isSelected && (
            <span className="fb-chip fb-chip--hue">
              {t('contextFiltersGrid.badges.selected')}
            </span>
          )}
          {isRecommended && (
            <span className="fb-chip fb-chip--hue fb-chip--accent max-w-[120px] truncate">
              {t('contextFiltersGrid.badges.recommended')}
            </span>
          )}
          {isFavorite && (
            <span className="fb-chip fb-chip--hue fb-chip--warm max-w-[120px] truncate">
              {t('contextFiltersGrid.badges.favorite')}
            </span>
          )}
          <span className="fb-chip fb-chip--hue max-w-[130px] truncate">
            {outputTypeConfig.shortLabel}
          </span>
          <span className="fb-chip fb-chip--neutral max-w-[120px] truncate">
            {FILTER_VARIANT_LABEL[variant] || FILTER_VARIANT_LABEL.unknown}
          </span>
          <span className="fb-chip fb-chip--neutral max-w-[120px] truncate">
            {scope.toUpperCase()}
          </span>
          {manifest.version && (
            <span
              className="fb-chip fb-chip--neutral font-mono max-w-[90px] truncate"
              title={`v${manifest.version}`}
            >
              v{manifest.version}
            </span>
          )}
        </div>
        <p className="text-xs text-ide-muted truncate opacity-80">
          {filter.description || manifest.description || t('contextFiltersGrid.noDescription')}
        </p>
      </div>

      {/* Tags (Desktop only) */}
      {manifest.tags && manifest.tags.length > 0 && (
        <div className="hidden md:flex min-w-0 flex-wrap items-center gap-1 shrink-0 max-w-[220px]">
          {manifest.tags.slice(0, 3).map((tag: string) => (
            <span
              key={tag}
              title={`#${tag}`}
              className="fb-chip fb-chip--neutral max-w-[120px] truncate"
            >
              #{tag}
            </span>
          ))}
        </div>
      )}
    </div>
  )
})

export default FilterGrid
