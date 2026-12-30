import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { ComponentType, ReactNode, RefObject } from 'react'
import type { AICategoryTreeNode } from '../aiCategoryTree'
import type { AIExplorerAI, AIListViewProps } from './types'

interface AIListViewComponentProps extends AIListViewProps {
  TreeCategoryIcon: ComponentType<{ size?: number; className?: string }>
}

type AIExplorerListRow =
  | { kind: 'category'; key: string; node: AICategoryTreeNode<AIExplorerAI> }
  | { kind: 'ai'; key: string; ai: AIExplorerAI; depth: number }
  | { kind: 'uncategorized-header'; key: string; count: number }
  | { kind: 'empty'; key: string }

const AI_LIST_ITEM_ROW_HEIGHT = 32
const AI_LIST_CATEGORY_ROW_HEIGHT = 24
const AI_LIST_EMPTY_ROW_HEIGHT = 32
const AI_LIST_OVERSCAN_ROWS = 8
const AI_LIST_VIRTUALIZATION_THRESHOLD = 24
const AI_LIST_INITIAL_ROWS = AI_LIST_VIRTUALIZATION_THRESHOLD
const AI_LIST_RANGE_GUARD_ROWS = Math.max(1, Math.floor(AI_LIST_OVERSCAN_ROWS / 2))

function resolveOffsetTopWithinScrollHost(container: HTMLElement, list: HTMLElement): number | null {
  let top = 0
  let current: HTMLElement | null = list

  while (current && current !== container) {
    top += current.offsetTop
    current = current.offsetParent as HTMLElement | null
  }

  if (current === container) {
    return Math.max(0, top)
  }

  if (list.offsetParent === container.offsetParent) {
    return Math.max(0, list.offsetTop - container.offsetTop)
  }

  return null
}

function findRowIndexAtOffset(offsets: number[], offset: number): number {
  const rowCount = offsets.length - 1
  if (rowCount <= 0) return 0

  let low = 0
  let high = rowCount - 1
  const target = Math.max(0, offset)

  while (low <= high) {
    const mid = Math.floor((low + high) / 2)
    if (offsets[mid + 1] <= target) {
      low = mid + 1
    } else if (offsets[mid] > target) {
      high = mid - 1
    } else {
      return mid
    }
  }

  return Math.min(rowCount - 1, Math.max(0, low))
}

function findFirstRowStartingAtOrAfterOffset(offsets: number[], offset: number): number {
  const rowCount = offsets.length - 1
  if (rowCount <= 0) return 0

  let low = 0
  let high = rowCount
  const target = Math.max(0, offset)

  while (low < high) {
    const mid = Math.floor((low + high) / 2)
    if (offsets[mid] < target) {
      low = mid + 1
    } else {
      high = mid
    }
  }

  return Math.min(rowCount, low)
}

function buildRowMetrics(
  rows: AIExplorerListRow[],
  getRowHeight: (row: AIExplorerListRow) => number
) {
  const offsets = new Array<number>(rows.length + 1)
  offsets[0] = 0

  for (let index = 0; index < rows.length; index += 1) {
    offsets[index + 1] = offsets[index] + getRowHeight(rows[index])
  }

  return {
    offsets,
    totalHeight: offsets[rows.length] ?? 0,
  }
}

interface VirtualizedAIExplorerRowsProps {
  rows: AIExplorerListRow[]
  scrollContainerRef: RefObject<HTMLDivElement | null>
  getRowHeight: (row: AIExplorerListRow) => number
  renderRow: (row: AIExplorerListRow) => ReactNode
  layoutRevision?: string | number
}

interface AIExplorerLayoutMetrics {
  container: HTMLElement
  list: HTMLElement
  listTop: number
  viewportHeight: number
}

interface AIExplorerVisibleRange {
  start: number
  end: number
}

interface AIExplorerVirtualRowProps {
  row: AIExplorerListRow
  getRowHeight: (row: AIExplorerListRow) => number
  renderRow: (row: AIExplorerListRow) => ReactNode
}

const AIExplorerVirtualRow = memo(function AIExplorerVirtualRow({
  row,
  getRowHeight,
  renderRow,
}: AIExplorerVirtualRowProps) {
  return (
    <div style={{ height: getRowHeight(row), overflow: 'visible' }}>
      {renderRow(row)}
    </div>
  )
})

function isViewportBufferedByRange(
  range: AIExplorerVisibleRange,
  visibleStart: number,
  visibleEnd: number,
  rowCount: number
): boolean {
  if (
    range.start < 0 ||
    range.end > rowCount ||
    range.start > visibleStart ||
    range.end < visibleEnd
  ) {
    return false
  }

  const leadingRows = visibleStart - range.start
  const trailingRows = range.end - visibleEnd
  const leadingBuffered = range.start === 0 || leadingRows >= AI_LIST_RANGE_GUARD_ROWS
  const trailingBuffered = range.end === rowCount || trailingRows >= AI_LIST_RANGE_GUARD_ROWS
  return leadingBuffered && trailingBuffered
}

function measureAIExplorerLayout(
  container: HTMLElement,
  list: HTMLElement
): AIExplorerLayoutMetrics {
  const resolvedListTop = resolveOffsetTopWithinScrollHost(container, list)
  const clientHeight = container.clientHeight

  if (resolvedListTop !== null && clientHeight > 0) {
    return {
      container,
      list,
      listTop: resolvedListTop,
      viewportHeight: clientHeight,
    }
  }

  const containerRect = container.getBoundingClientRect()
  const listRect = list.getBoundingClientRect()
  return {
    container,
    list,
    listTop: resolvedListTop ?? (listRect.top - containerRect.top + container.scrollTop),
    viewportHeight: clientHeight || containerRect.height,
  }
}

function SimpleAIExplorerRows({
  rows,
  getRowHeight,
  renderRow,
}: Omit<VirtualizedAIExplorerRowsProps, 'scrollContainerRef'>) {
  if (rows.length === 0) return null

  return (
    <>
      {rows.map((row) => (
        <div key={row.key} style={{ height: getRowHeight(row), overflow: 'visible' }}>
          {renderRow(row)}
        </div>
      ))}
    </>
  )
}

function VirtualizedAIExplorerRows({
  rows,
  scrollContainerRef,
  getRowHeight,
  renderRow,
  layoutRevision,
}: VirtualizedAIExplorerRowsProps) {
  const listRef = useRef<HTMLDivElement>(null)
  const rowMetrics = useMemo(() => buildRowMetrics(rows, getRowHeight), [getRowHeight, rows])
  const [range, setRange] = useState(() => ({
    start: 0,
    end: Math.min(rows.length, AI_LIST_INITIAL_ROWS),
  }))
  const rangeRef = useRef(range)
  const rafRef = useRef<number | null>(null)
  const layoutMetricsRef = useRef<AIExplorerLayoutMetrics | null>(null)
  const rowMetricsRef = useRef({
    offsets: rowMetrics.offsets,
    totalHeight: rowMetrics.totalHeight,
    rowsLength: rows.length,
  })
  rowMetricsRef.current = {
    offsets: rowMetrics.offsets,
    totalHeight: rowMetrics.totalHeight,
    rowsLength: rows.length,
  }

  const commitRange = useCallback((start: number, end: number) => {
    const previous = rangeRef.current
    if (previous.start === start && previous.end === end) return

    const next = { start, end }
    rangeRef.current = next
    setRange(next)
  }, [])

  const updateRange = useCallback((force = false) => {
    const container = scrollContainerRef.current
    const list = listRef.current
    const currentRowMetrics = rowMetricsRef.current
    if (currentRowMetrics.rowsLength === 0) {
      commitRange(0, 0)
      return
    }

    if (!container || !list) {
      commitRange(0, Math.min(currentRowMetrics.rowsLength, AI_LIST_INITIAL_ROWS))
      return
    }

    let layoutMetrics = layoutMetricsRef.current
    if (
      !layoutMetrics ||
      layoutMetrics.container !== container ||
      layoutMetrics.list !== list
    ) {
      layoutMetrics = measureAIExplorerLayout(container, list)
    }

    // A visited sidebar view is kept mounted under a hidden ancestor. Preserve
    // its last useful range while hidden instead of tearing down every row and
    // remounting them when the view becomes visible again.
    if (layoutMetrics.viewportHeight <= 0) {
      layoutMetricsRef.current = null
      return
    }
    layoutMetricsRef.current = layoutMetrics

    const viewTop = container.scrollTop - layoutMetrics.listTop
    const viewBottom = viewTop + Math.max(0, layoutMetrics.viewportHeight)

    if (viewBottom <= 0) {
      if (force && rangeRef.current.end > currentRowMetrics.rowsLength) {
        commitRange(0, Math.min(currentRowMetrics.rowsLength, AI_LIST_INITIAL_ROWS))
      }
      return
    }

    if (viewTop >= currentRowMetrics.totalHeight) {
      if (force && rangeRef.current.end > currentRowMetrics.rowsLength) {
        const end = currentRowMetrics.rowsLength
        commitRange(Math.max(0, end - AI_LIST_INITIAL_ROWS), end)
      }
      return
    }

    const startBase = findRowIndexAtOffset(currentRowMetrics.offsets, viewTop)
    const endBase = Math.max(
      startBase + 1,
      findFirstRowStartingAtOrAfterOffset(currentRowMetrics.offsets, viewBottom)
    )
    if (
      !force &&
      isViewportBufferedByRange(
        rangeRef.current,
        startBase,
        endBase,
        currentRowMetrics.rowsLength
      )
    ) {
      return
    }

    const start = Math.max(0, startBase - AI_LIST_OVERSCAN_ROWS)
    const measuredEnd = Math.min(currentRowMetrics.rowsLength, endBase + AI_LIST_OVERSCAN_ROWS)
    const end = Math.max(
      measuredEnd,
      Math.min(currentRowMetrics.rowsLength, start + AI_LIST_INITIAL_ROWS)
    )

    commitRange(start, end)
  }, [commitRange, scrollContainerRef])

  const scheduleUpdate = useCallback(() => {
    if (rafRef.current !== null) return
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null
      updateRange()
    })
  }, [updateRange])

  useLayoutEffect(() => {
    layoutMetricsRef.current = null
    updateRange(true)
  }, [layoutRevision, rowMetrics.offsets, rowMetrics.totalHeight, rows.length, updateRange])

  useEffect(() => {
    const container = scrollContainerRef.current
    if (!container) return undefined

    const onScroll = () => scheduleUpdate()
    container.addEventListener('scroll', onScroll, { passive: true })

    const invalidateLayoutAndSchedule = () => {
      layoutMetricsRef.current = null
      scheduleUpdate()
    }

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', invalidateLayoutAndSchedule)
      return () => {
        container.removeEventListener('scroll', onScroll)
        window.removeEventListener('resize', invalidateLayoutAndSchedule)
        if (rafRef.current !== null) {
          cancelAnimationFrame(rafRef.current)
          rafRef.current = null
        }
      }
    }

    const resizeObserver = new ResizeObserver((entries) => {
      const containerEntry = entries.find((entry) => entry.target === container)
      const nextViewportHeight = containerEntry?.contentRect.height
      if (typeof nextViewportHeight === 'number' && nextViewportHeight <= 0) {
        layoutMetricsRef.current = null
        return
      }

      // Width changes can reflow the favorites board above this list and move
      // listTop without changing the viewport height. Resize is infrequent, so
      // invalidate the cached geometry and measure once on the next frame.
      layoutMetricsRef.current = null
      scheduleUpdate()
    })
    resizeObserver.observe(container)

    return () => {
      container.removeEventListener('scroll', onScroll)
      resizeObserver.disconnect()
      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current)
        rafRef.current = null
      }
    }
  }, [scheduleUpdate, scrollContainerRef])

  if (rows.length === 0) return null

  const visibleRows = range.end > range.start ? rows.slice(range.start, range.end) : []
  const offsetY = rowMetrics.offsets[range.start] ?? 0

  return (
    <div
      ref={listRef}
      style={{ position: 'relative', height: rowMetrics.totalHeight, contain: 'layout style paint' }}
    >
      <div style={{ position: 'absolute', transform: `translateY(${offsetY}px)`, left: 0, right: 0 }}>
        {visibleRows.map((row) => (
          <AIExplorerVirtualRow
            key={row.key}
            row={row}
            getRowHeight={getRowHeight}
            renderRow={renderRow}
          />
        ))}
      </div>
    </div>
  )
}

function AIExplorerRows(props: VirtualizedAIExplorerRowsProps) {
  if (props.rows.length < AI_LIST_VIRTUALIZATION_THRESHOLD) {
    return (
      <SimpleAIExplorerRows
        rows={props.rows}
        getRowHeight={props.getRowHeight}
        renderRow={props.renderRow}
      />
    )
  }

  return <VirtualizedAIExplorerRows {...props} />
}

const AIListView = memo(function AIListView({
  aiCategoryTree,
  filteredAIs,
  uncategorizedLabel,
  uncategorizedDropActive = false,
  noAIText,
  scrollContainerRef,
  layoutRevision,
  renderAIItem,
  renderAICategoryRow,
  isAICategoryExpanded,
  getAICategoryRowHeight,
  onUncategorizedDragOver,
  onUncategorizedDragLeave,
  onUncategorizedDrop,
  TreeCategoryIcon,
}: AIListViewComponentProps) {
  const { roots, uncategorized } = aiCategoryTree
  const rows = useMemo(() => {
    const nextRows: AIExplorerListRow[] = []

    const appendCategory = (node: AICategoryTreeNode<AIExplorerAI>) => {
      nextRows.push({ kind: 'category', key: `category:${node.path}`, node })
      if (!isAICategoryExpanded(node)) return

      for (const ai of node.items) {
        nextRows.push({
          kind: 'ai',
          key: `ai:${node.path}:${ai.ai_instance_id}`,
          ai,
          depth: node.depth,
        })
      }

      for (const child of node.children) {
        appendCategory(child)
      }
    }

    for (const root of roots) {
      appendCategory(root)
    }

    nextRows.push({
      kind: 'uncategorized-header',
      key: 'uncategorized-header',
      count: uncategorized.length,
    })

    for (const ai of uncategorized) {
      nextRows.push({
        kind: 'ai',
        key: `uncategorized:${ai.ai_instance_id}`,
        ai,
        depth: 0,
      })
    }

    if (filteredAIs.length === 0) {
      nextRows.push({ kind: 'empty', key: 'empty' })
    }

    return nextRows
  }, [filteredAIs.length, isAICategoryExpanded, roots, uncategorized])

  const getRowHeight = useCallback((row: AIExplorerListRow) => {
    if (row.kind === 'category') return getAICategoryRowHeight(row.node)
    if (row.kind === 'ai') return AI_LIST_ITEM_ROW_HEIGHT
    if (row.kind === 'empty') return AI_LIST_EMPTY_ROW_HEIGHT
    return AI_LIST_CATEGORY_ROW_HEIGHT
  }, [getAICategoryRowHeight])

  const renderRow = useCallback((row: AIExplorerListRow) => {
    if (row.kind === 'category') {
      return renderAICategoryRow(row.node)
    }

    if (row.kind === 'ai') {
      return (
        <div className="h-8" style={{ paddingLeft: `${6 + row.depth * 8}px` }}>
          {renderAIItem(row.ai)}
        </div>
      )
    }

    if (row.kind === 'empty') {
      return (
        <div className="px-3 py-2 text-2xs text-ide-muted">
          {noAIText}
        </div>
      )
    }

    return (
      <div
        className={`w-full flex items-center gap-1.5 py-1 px-2 rounded-md text-2xs transition-colors ${
          uncategorizedDropActive
            ? 'bg-ide-accent/12 text-ide-text ring-1 ring-ide-accent/45'
            : 'text-ide-muted'
        }`}
        onDragOver={onUncategorizedDragOver}
        onDragLeave={onUncategorizedDragLeave}
        onDrop={onUncategorizedDrop}
      >
        <TreeCategoryIcon size={11} className="" />
        <span className="truncate flex-1 text-left">{uncategorizedLabel}</span>
        <span className="tabular-nums">{row.count}</span>
      </div>
    )
  }, [
    TreeCategoryIcon,
    noAIText,
    onUncategorizedDragLeave,
    onUncategorizedDragOver,
    onUncategorizedDrop,
    renderAICategoryRow,
    renderAIItem,
    uncategorizedDropActive,
    uncategorizedLabel,
  ])

  return (
    <div className="px-1">
      <AIExplorerRows
        rows={rows}
        scrollContainerRef={scrollContainerRef}
        getRowHeight={getRowHeight}
        renderRow={renderRow}
        layoutRevision={layoutRevision}
      />
    </div>
  )
})

export default AIListView
