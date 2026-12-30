interface ScrollObservationTargets {
  container: HTMLElement | null
  contentRoot: HTMLElement | null
}

interface ScrollStabilityObserverOptions {
  getContainer: () => HTMLDivElement | null
  getAnchor: () => HTMLDivElement | null
  shouldAutoScroll: () => boolean
  isScrollLocked: () => boolean
  isResizeContextActive: (container?: HTMLDivElement | null) => boolean
  scheduleAutoScrollToBottom: () => void
  ResizeObserverImpl?: typeof ResizeObserver | null
}

export function resolveScrollObservationTargets(
  container: HTMLElement | null,
  anchor: HTMLElement | null
): ScrollObservationTargets {
  const contentRoot = anchor?.parentElement instanceof HTMLElement
    ? anchor.parentElement
    : null
  return {
    container,
    contentRoot: contentRoot && contentRoot !== container ? contentRoot : null,
  }
}

export interface PrependScrollRestorationInput {
  nextScrollHeight: number
  previousScrollHeight: number
  previousScrollTop: number
}

export interface PrependScrollRestoration {
  restoredScrollTop: number | null
  scrollHeightDelta: number
}

export function resolvePrependScrollRestoration({
  nextScrollHeight,
  previousScrollHeight,
  previousScrollTop,
}: PrependScrollRestorationInput): PrependScrollRestoration {
  const scrollHeightDelta = nextScrollHeight - previousScrollHeight
  if (scrollHeightDelta <= 0) {
    return {
      restoredScrollTop: null,
      scrollHeightDelta,
    }
  }

  return {
    restoredScrollTop: Math.max(0, previousScrollTop + scrollHeightDelta),
    scrollHeightDelta,
  }
}

function readScrollContentHeight(element: HTMLElement): number {
  return element.scrollHeight
}

function extractResizeObserverBlockSize(entry: ResizeObserverEntry | undefined): number | null {
  if (!entry) return null
  const borderBoxSize = entry.borderBoxSize
  const firstBorderBoxSize = Array.isArray(borderBoxSize) ? borderBoxSize[0] : borderBoxSize
  if (firstBorderBoxSize && Number.isFinite(firstBorderBoxSize.blockSize)) {
    return firstBorderBoxSize.blockSize
  }
  if (entry.contentRect && Number.isFinite(entry.contentRect.height)) {
    return entry.contentRect.height
  }
  return null
}

function resolveObservedContentHeight(
  entries: ResizeObserverEntry[],
  contentRoot: HTMLElement | null,
  container: HTMLElement,
): number {
  const preferredTarget = contentRoot || container
  const preferredEntry = entries.find((entry) => entry.target === preferredTarget)
  const preferredHeight = extractResizeObserverBlockSize(preferredEntry)
  if (preferredHeight !== null) return preferredHeight

  const containerEntry = entries.find((entry) => entry.target === container)
  const containerHeight = extractResizeObserverBlockSize(containerEntry)
  if (containerHeight !== null) return containerHeight

  return readScrollContentHeight(preferredTarget)
}

export function attachScrollStabilityObserver({
  getContainer,
  getAnchor,
  shouldAutoScroll,
  isScrollLocked,
  isResizeContextActive,
  scheduleAutoScrollToBottom,
  ResizeObserverImpl = typeof ResizeObserver === 'undefined' ? null : ResizeObserver,
}: ScrollStabilityObserverOptions): () => void {
  if (!ResizeObserverImpl) return () => {}

  const { container, contentRoot } = resolveScrollObservationTargets(
    getContainer(),
    getAnchor()
  )

  if (!container) return () => {}

  let lastObservedContentHeight = readScrollContentHeight(contentRoot || container)

  const observer = new ResizeObserverImpl((entries) => {
    const currentContainer = getContainer()
    if (!currentContainer) return
    if (isScrollLocked()) return
    if (isResizeContextActive(currentContainer)) return
    if (!shouldAutoScroll()) return

    const nextContentHeight = resolveObservedContentHeight(entries, contentRoot, currentContainer)
    const contentHeightChanged = Math.abs(nextContentHeight - lastObservedContentHeight) > 1
    lastObservedContentHeight = nextContentHeight

    if (!contentHeightChanged) return
    scheduleAutoScrollToBottom()
  })

  observer.observe(container)
  if (contentRoot) {
    observer.observe(contentRoot)
  }

  return () => {
    observer.disconnect()
  }
}
