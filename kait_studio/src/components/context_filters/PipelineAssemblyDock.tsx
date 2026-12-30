import { memo, useCallback, useMemo, useState, type DragEvent, type MouseEvent } from 'react'
import { ChevronRight, GripVertical, Plus, Settings2, X, Layers, type LucideIcon } from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import { OUTPUT_TYPE_CONFIG, type ContextFilter } from '../../stores/filterBrowserStore'
import { resolveFilterIcon } from './FilterGrid'
import {
  FILTER_DND_DOCK_MIME,
  FILTER_DND_MIME,
  dragCarriesPart,
  dragIsDockReorder,
  filterDndPartMime,
} from './filterDnd'
import { useTranslation, type UseTranslationReturn } from '../../locales'

/**
 * PipelineAssemblyDock — 필터 선택 모달 하단의 파이프라인 조립 도크.
 *
 * 선택된 필터를 컨텍스트 빌드 순서(SYSTEM → HISTORY → USER PROMPT → LATE CONTEXT) 레인으로
 * 보여주고, 라이브러리 카드 드롭/레인 내 재정렬/싱글톤 교체/모듈 포커스(우측
 * 상세 패널 설정)를 이 자리에서 처리한다. 순서의 진실은
 * pendingFilterSelection 배열이며 레인은 그 투영이다.
 */

interface DockPart {
  key: string
  singleton: boolean
}

export const DOCK_PARTS: DockPart[] = [
  { key: 'system_prompt_parts', singleton: false },
  { key: 'history_parts', singleton: true },
  { key: 'pre_input_context_parts', singleton: false },
  { key: 'user_prompt_parts', singleton: true },
  { key: 'late_context_parts', singleton: false },
]

interface StoreState {
  pendingFilterSelection: string[]
  allFilters: ContextFilter[]
  filtersLoading: boolean
  focusedFilterId: string | null
  setFocusedFilter: (id: string | null) => void
  toggleFilterSelection: (filterId: string) => void
  addFilterToSelection: (filterId: string, options?: { beforeFilterId?: string | null }) => void
  moveFilterInSelection: (sourceFilterId: string, targetFilterId: string, position?: 'before' | 'after') => void
}

interface DockEntry {
  filterId: string
  filter: ContextFilter | null
}

type DropPos = 'before' | 'after'

function PipelineAssemblyDock() {
  const { t } = useTranslation()
  const {
    pendingFilterSelection,
    allFilters,
    filtersLoading,
    focusedFilterId,
    setFocusedFilter,
    toggleFilterSelection,
    addFilterToSelection,
    moveFilterInSelection,
  } = useStore((state) => ({
    pendingFilterSelection: (state as any).pendingFilterSelection,
    allFilters: (state as any).allFilters,
    filtersLoading: (state as any).filtersLoading,
    focusedFilterId: (state as any).focusedFilterId,
    setFocusedFilter: (state as any).setFocusedFilter,
    toggleFilterSelection: (state as any).toggleFilterSelection,
    addFilterToSelection: (state as any).addFilterToSelection,
    moveFilterInSelection: (state as any).moveFilterInSelection,
  }), shallow) as StoreState

  const filterById = useMemo(() => {
    const map = new Map<string, ContextFilter>()
    allFilters.forEach((filter) => map.set(filter.filter_id, filter))
    return map
  }, [allFilters])

  const lanes = useMemo(() => {
    const byPart = new Map<string, DockEntry[]>()
    DOCK_PARTS.forEach((part) => byPart.set(part.key, []))
    pendingFilterSelection.forEach((filterId) => {
      const filter = filterById.get(filterId) || null
      const part = filter?.output_type && byPart.has(filter.output_type) ? filter.output_type : 'other'
      if (!byPart.has(part)) byPart.set(part, [])
      byPart.get(part)!.push({ filterId, filter })
    })
    const parts: Array<DockPart & { entries: DockEntry[] }> = DOCK_PARTS.map((part) => ({
      ...part,
      entries: byPart.get(part.key) || [],
    }))
    const other = byPart.get('other')
    if (other && other.length > 0) {
      parts.push({ key: 'other', singleton: false, entries: other })
    }
    return parts
  }, [pendingFilterSelection, filterById])

  const handleRemove = useCallback((filterId: string, e: MouseEvent) => {
    e.stopPropagation()
    toggleFilterSelection(filterId)
    if (focusedFilterId === filterId) setFocusedFilter(null)
  }, [toggleFilterSelection, focusedFilterId, setFocusedFilter])

  const handleFocus = useCallback((filterId: string) => {
    setFocusedFilter(filterId)
  }, [setFocusedFilter])

  /** 드롭 처리 — target 기준 삽입/이동. targetId가 없으면 레인 끝에 추가. */
  const handleDropOnLane = useCallback((
    e: DragEvent,
    part: string,
    targetId: string | null,
    pos: DropPos,
    laneEntries: DockEntry[],
  ) => {
    const droppedId = e.dataTransfer.getData(FILTER_DND_MIME)
    if (!droppedId) return
    const isReorder = dragIsDockReorder(Array.from(e.dataTransfer.types))

    if (isReorder) {
      const target = targetId ?? laneEntries[laneEntries.length - 1]?.filterId ?? null
      if (target && target !== droppedId) {
        moveFilterInSelection(droppedId, target, targetId ? pos : 'after')
      }
    } else if (targetId) {
      // 라이브러리 카드 → 특정 위치 삽입: 'after'는 전역 배열에서 target 다음 원소 앞 삽입과 동치
      const globalIdx = pendingFilterSelection.indexOf(targetId)
      const beforeFilterId = pos === 'before'
        ? targetId
        : (globalIdx >= 0 ? pendingFilterSelection[globalIdx + 1] ?? null : null)
      addFilterToSelection(droppedId, { beforeFilterId })
    } else {
      addFilterToSelection(droppedId)
    }
    setFocusedFilter(droppedId)
  }, [addFilterToSelection, moveFilterInSelection, pendingFilterSelection, setFocusedFilter])

  const totalCount = pendingFilterSelection.length
  const showLoading = filtersLoading && allFilters.length === 0

  return (
    <div className="filter-dock shrink-0" data-testid="pipeline-assembly-dock">
      <div className="filter-dock__head">
        <span className="filter-dock__pulse" aria-hidden />
        <span className="filter-dock__label">{t('filterBrowser.dock.title')}</span>
        <span className="filter-dock__count">{t('filterBrowser.selected', { count: totalCount })}</span>
        <span className="filter-dock__hint">{t('filterBrowser.dock.hint')}</span>
      </div>
      {showLoading ? (
        <div className="filter-dock__loading">{t('filterBrowser.state.loading')}</div>
      ) : (
        <div className="filter-dock__lanes">
          {lanes.map((lane, index) => (
            <DockLaneWithLink
              key={lane.key}
              lane={lane}
              index={index}
              focusedFilterId={focusedFilterId}
              onDrop={handleDropOnLane}
              onFocus={handleFocus}
              onRemove={handleRemove}
              t={t}
            />
          ))}
        </div>
      )}
    </div>
  )
}

interface DockLaneProps {
  lane: DockPart & { entries: DockEntry[] }
  index: number
  focusedFilterId: string | null
  onDrop: (e: DragEvent, part: string, targetId: string | null, pos: DropPos, laneEntries: DockEntry[]) => void
  onFocus: (filterId: string) => void
  onRemove: (filterId: string, e: MouseEvent) => void
  t: UseTranslationReturn['t']
}

function DockLaneWithLink(props: DockLaneProps) {
  return (
    <>
      {props.index > 0 && (
        <div className="filter-dock__link" aria-hidden>
          <ChevronRight size={13} />
        </div>
      )}
      <DockLane {...props} />
    </>
  )
}

const DockLane = memo(function DockLane({ lane, focusedFilterId, onDrop, onFocus, onRemove, t }: DockLaneProps) {
  const [dragDepth, setDragDepth] = useState(0)
  const [chipDropHint, setChipDropHint] = useState<{ id: string; pos: DropPos } | null>(null)
  const config = OUTPUT_TYPE_CONFIG[lane.key] || OUTPUT_TYPE_CONFIG.other
  const laneOrder = lane.key === 'other' ? '+' : String(DOCK_PARTS.findIndex((p) => p.key === lane.key) + 1)

  const acceptsDrag = useCallback((e: DragEvent) => {
    return dragCarriesPart(Array.from(e.dataTransfer.types), lane.key)
  }, [lane.key])

  const clearDragState = useCallback(() => {
    setDragDepth(0)
    setChipDropHint(null)
  }, [])

  return (
    <div
      className={clsx('filter-dock__lane', dragDepth > 0 && 'is-droppable')}
      data-fb-part={lane.key}
      onDragEnter={(e) => { if (acceptsDrag(e)) { e.preventDefault(); setDragDepth((d) => d + 1) } }}
      onDragLeave={() => setDragDepth((d) => Math.max(0, d - 1))}
      onDragOver={(e) => { if (acceptsDrag(e)) { e.preventDefault(); e.dataTransfer.dropEffect = dragIsDockReorder(Array.from(e.dataTransfer.types)) ? 'move' : 'copy' } }}
      onDrop={(e) => {
        if (!acceptsDrag(e)) return
        e.preventDefault()
        onDrop(e, lane.key, null, 'after', lane.entries)
        clearDragState()
      }}
    >
      <div className="filter-dock__lane-head">
        <span className="filter-dock__coin">{laneOrder}</span>
        <span className="filter-dock__lane-title">{config.shortLabel}</span>
        {lane.singleton ? (
          <span className="filter-dock__badge">{t('filterBrowser.dock.singleton')}</span>
        ) : (
          <span className="filter-dock__lane-n">{lane.entries.length}</span>
        )}
      </div>
      <div className="filter-dock__lane-body">
        {lane.entries.length === 0 ? (
          <div className="filter-dock__socket">
            <Plus size={12} />
            <span>{t('filterBrowser.dock.socketHint')}</span>
          </div>
        ) : (
          lane.entries.map((entry) => (
            <DockChip
              key={entry.filterId}
              entry={entry}
              part={lane.key}
              focused={focusedFilterId === entry.filterId}
              dropHint={chipDropHint?.id === entry.filterId ? chipDropHint.pos : null}
              onHint={(pos) => setChipDropHint(pos ? { id: entry.filterId, pos } : null)}
              onDrop={(e, pos) => { onDrop(e, lane.key, entry.filterId, pos, lane.entries); clearDragState() }}
              onFocus={onFocus}
              onRemove={onRemove}
              t={t}
            />
          ))
        )}
      </div>
    </div>
  )
})

interface DockChipProps {
  entry: DockEntry
  part: string
  focused: boolean
  dropHint: DropPos | null
  onHint: (pos: DropPos | null) => void
  onDrop: (e: DragEvent, pos: DropPos) => void
  onFocus: (filterId: string) => void
  onRemove: (filterId: string, e: MouseEvent) => void
  t: UseTranslationReturn['t']
}

const DockChip = memo(function DockChip({ entry, part, focused, dropHint, onHint, onDrop, onFocus, onRemove, t }: DockChipProps) {
  const { filterId, filter } = entry
  const name = filter?.name || t('filterBrowser.dock.unknown')
  const iconInfo = filter ? resolveFilterIcon(filter) : { type: 'icon' as const, value: Layers }
  const Icon = iconInfo.type === 'icon' ? (iconInfo.value as LucideIcon) : Layers
  const hasConfig = Boolean(filter?.manifest?.config_schema)

  const resolvePos = (e: DragEvent): DropPos => {
    const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
    return e.clientX - rect.left < rect.width / 2 ? 'before' : 'after'
  }

  return (
    <div
      className={clsx(
        'filter-dock__chip',
        focused && 'is-focused',
        dropHint === 'before' && 'drop-before',
        dropHint === 'after' && 'drop-after',
      )}
      draggable
      title={filter?.description || name}
      onClick={() => onFocus(filterId)}
      onDragStart={(e) => {
        e.stopPropagation()
        e.dataTransfer.setData(FILTER_DND_MIME, filterId)
        e.dataTransfer.setData(FILTER_DND_DOCK_MIME, '1')
        e.dataTransfer.setData(filterDndPartMime(part), '1')
        e.dataTransfer.effectAllowed = 'move'
      }}
      onDragOver={(e) => {
        if (!dragCarriesPart(Array.from(e.dataTransfer.types), part)) return
        e.preventDefault()
        e.stopPropagation()
        onHint(resolvePos(e))
      }}
      onDragLeave={() => onHint(null)}
      onDrop={(e) => {
        if (!dragCarriesPart(Array.from(e.dataTransfer.types), part)) return
        e.preventDefault()
        e.stopPropagation()
        onDrop(e, resolvePos(e))
        onHint(null)
      }}
    >
      <GripVertical size={12} className="filter-dock__grip" aria-hidden />
      {iconInfo.type === 'image' ? (
        <img src={iconInfo.value as string} alt="" className="filter-dock__chip-img" />
      ) : (
        <Icon size={13} className="filter-dock__chip-icon" />
      )}
      <span className="filter-dock__chip-name">{name}</span>
      {hasConfig && (
        <button
          type="button"
          className="filter-dock__chip-gear"
          title={t('filterBrowser.dock.configure')}
          onClick={(e) => { e.stopPropagation(); onFocus(filterId) }}
        >
          <Settings2 size={11} />
        </button>
      )}
      <button
        type="button"
        className="filter-dock__chip-x"
        title={t('filterBrowser.actions.removeSelection')}
        onClick={(e) => onRemove(filterId, e)}
      >
        <X size={11} />
      </button>
    </div>
  )
})

export default PipelineAssemblyDock
