import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'

interface VirtualizedListProps<T> {
  items: T[]
  itemHeight: number
  overscan?: number
  threshold?: number
  scrollContainerRef: React.RefObject<HTMLDivElement | null>
  renderItem: (item: T, index: number) => ReactNode
}

function SimpleList<T>({
  items,
  renderItem,
}: Pick<VirtualizedListProps<T>, 'items' | 'renderItem'>) {
  if (items.length === 0) return null
  return <>{items.map((item, index) => renderItem(item, index))}</>
}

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

function VirtualizedListInner<T>({
  items,
  itemHeight,
  overscan = 4,
  threshold = 24,
  scrollContainerRef,
  renderItem,
}: VirtualizedListProps<T>) {
  const listRef = useRef<HTMLDivElement>(null)
  const [range, setRange] = useState(() => ({
    start: 0,
    end: Math.min(items.length, threshold),
    totalHeight: items.length * itemHeight,
  }))
  const rafRef = useRef<number | null>(null)

  const updateRange = useCallback(() => {
    const container = scrollContainerRef.current
    const list = listRef.current
    if (!container || !list) return

    const containerRect = container.getBoundingClientRect()
    const listRect = list.getBoundingClientRect()
    const measuredListTop = listRect.top - containerRect.top + container.scrollTop
    const listTop = resolveOffsetTopWithinScrollHost(container, list) ?? measuredListTop
    const viewportHeight = container.clientHeight || containerRect.height

    const viewTop = container.scrollTop - listTop
    const viewBottom = viewTop + Math.max(0, viewportHeight)

    const start = Math.max(0, Math.floor(viewTop / itemHeight) - overscan)
    const measuredEnd = Math.min(items.length, Math.ceil(viewBottom / itemHeight) + overscan)
    const minimumMountedRows = Math.max(threshold, overscan * 2 + 1)
    const end = Math.max(
      measuredEnd,
      Math.min(items.length, start + minimumMountedRows)
    )
    const totalHeight = items.length * itemHeight

    setRange((prev) => (
      prev.start === start && prev.end === end && prev.totalHeight === totalHeight
        ? prev
        : { start, end, totalHeight }
    ))
  }, [itemHeight, items.length, overscan, scrollContainerRef, threshold])

  const scheduleUpdate = useCallback(() => {
    if (rafRef.current !== null) return
    rafRef.current = requestAnimationFrame(() => {
      rafRef.current = null
      updateRange()
    })
  }, [updateRange])

  useLayoutEffect(() => {
    updateRange()
  }, [updateRange, items.length])

  useLayoutEffect(() => {
    const container = scrollContainerRef.current
    if (!container) return

    const onScroll = () => scheduleUpdate()
    container.addEventListener('scroll', onScroll, { passive: true })
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', scheduleUpdate)
      return () => {
        container.removeEventListener('scroll', onScroll)
        window.removeEventListener('resize', scheduleUpdate)
        if (rafRef.current !== null) {
          cancelAnimationFrame(rafRef.current)
          rafRef.current = null
        }
      }
    }

    const resizeObserver = new ResizeObserver(() => scheduleUpdate())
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

  if (items.length === 0) return null

  const visibleItems = items.slice(range.start, range.end)
  const offsetY = range.start * itemHeight

  return (
    <div ref={listRef} style={{ position: 'relative', height: range.totalHeight }}>
      <div style={{ position: 'absolute', top: offsetY, left: 0, right: 0 }}>
        {visibleItems.map((item, idx) => renderItem(item, range.start + idx))}
      </div>
    </div>
  )
}

export default function VirtualizedList<T>(props: VirtualizedListProps<T>) {
  const { items, threshold = 24 } = props
  if (items.length < threshold) {
    return <SimpleList items={items} renderItem={props.renderItem} />
  }
  return <VirtualizedListInner {...props} threshold={threshold} />
}
