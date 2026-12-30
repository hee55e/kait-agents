interface LiveMarkdownBoundaryRect {
  bottom: number
  left: number
  right: number
  top: number
}

interface LiveMarkdownDomBoundaryPosition {
  column: number
  rect: LiveMarkdownBoundaryRect
}

interface LiveMarkdownRenderedDomHitTestCacheEntry {
  lineText: string
  nextColumn: number
  positions: LiveMarkdownDomBoundaryPosition[]
  sourceTextMatches: boolean
}

export type LiveMarkdownRenderedDomHitTestCache = WeakMap<Element, LiveMarkdownRenderedDomHitTestCacheEntry>

interface LiveMarkdownRenderedDomColumnRequest {
  cache?: LiveMarkdownRenderedDomHitTestCache
  clientX: number
  clientY: number
  element?: HTMLElement
  lineText: string
  viewportOffset?: { x: number; y: number }
}

function isElementNode(node: Node): node is Element {
  return node.nodeType === Node.ELEMENT_NODE
}

function isTextNode(node: Node): node is Text {
  return node.nodeType === Node.TEXT_NODE
}

function shouldIgnoreHitTestElement(element: Element): boolean {
  if (element.hasAttribute('data-live-hit-test-ignore') || element.hasAttribute('data-live-caret')) {
    return true
  }

  return element.getAttribute('aria-hidden') === 'true'
    && !element.hasAttribute('data-live-selection')
    && !element.hasAttribute('data-live-syntax-ghost')
}

function parsePositiveIntegerAttribute(element: Element, attributeName: string): number | null {
  const rawValue = element.getAttribute(attributeName)
  if (!rawValue) return null
  const parsed = Number.parseInt(rawValue, 10)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null
}

function getSyntaxGhostSourceLength(element: Element): number | null {
  if (!element.hasAttribute('data-live-syntax-ghost')) return null
  return parsePositiveIntegerAttribute(element, 'data-live-syntax-source-length')
    ?? parsePositiveIntegerAttribute(element, 'data-live-syntax-columns')
}

function isUsableRect(rect: LiveMarkdownBoundaryRect | DOMRect): boolean {
  if (![rect.left, rect.top, rect.right, rect.bottom].every(Number.isFinite)) return false
  return !(rect.left === 0 && rect.top === 0 && rect.right === 0 && rect.bottom === 0)
}

function createCollapsedRectAtX(rect: DOMRect, x: number): LiveMarkdownBoundaryRect {
  const top = rect.top
  const bottom = rect.bottom > rect.top ? rect.bottom : rect.top + 1
  return {
    bottom,
    left: x,
    right: x,
    top,
  }
}

function getCollapsedRangeRect(node: Text, offset: number): LiveMarkdownBoundaryRect | null {
  if (typeof document === 'undefined') return null
  const range = document.createRange()
  range.setStart(node, offset)
  range.setEnd(node, offset)
  const rectList = typeof range.getClientRects === 'function' ? range.getClientRects() : null
  const rect = rectList?.[0]
    ?? (typeof range.getBoundingClientRect === 'function' ? range.getBoundingClientRect() : null)
  range.detach?.()

  if (!rect || !isUsableRect(rect)) return null
  return rect
}

function getCodePointBoundaryOffsets(text: string): number[] {
  const boundaries = [0]
  let offset = 0
  for (const codePoint of Array.from(text)) {
    offset += codePoint.length
    boundaries.push(offset)
  }
  return boundaries
}

function addSyntaxGhostBoundaryPositions(
  element: Element,
  startColumn: number,
  sourceLength: number,
  positions: LiveMarkdownDomBoundaryPosition[],
): number {
  const rect = element.getBoundingClientRect()
  if (isUsableRect(rect)) {
    positions.push({ column: startColumn, rect: createCollapsedRectAtX(rect, rect.left) })
    positions.push({ column: startColumn + sourceLength, rect: createCollapsedRectAtX(rect, rect.right) })
  }
  return startColumn + sourceLength
}

function collectBoundaryPositionsFromDom(
  node: Node,
  lineText: string,
  positions: LiveMarkdownDomBoundaryPosition[],
  startColumn: number,
): { nextColumn: number; sourceTextMatches: boolean } {
  if (isElementNode(node)) {
    const syntaxGhostSourceLength = getSyntaxGhostSourceLength(node)
    if (syntaxGhostSourceLength !== null) {
      return {
        nextColumn: addSyntaxGhostBoundaryPositions(node, startColumn, syntaxGhostSourceLength, positions),
        sourceTextMatches: true,
      }
    }

    if (shouldIgnoreHitTestElement(node)) {
      return { nextColumn: startColumn, sourceTextMatches: true }
    }
  }

  if (isTextNode(node)) {
    const text = node.textContent ?? ''
    if (!text) return { nextColumn: startColumn, sourceTextMatches: true }

    for (const offset of getCodePointBoundaryOffsets(text)) {
      const rect = getCollapsedRangeRect(node, offset)
      if (!rect) continue
      positions.push({ column: startColumn + offset, rect })
    }

    return {
      nextColumn: startColumn + text.length,
      sourceTextMatches: lineText.slice(startColumn, startColumn + text.length) === text,
    }
  }

  let nextColumn = startColumn
  let sourceTextMatches = true
  node.childNodes.forEach((child) => {
    const childResult = collectBoundaryPositionsFromDom(child, lineText, positions, nextColumn)
    nextColumn = childResult.nextColumn
    sourceTextMatches = sourceTextMatches && childResult.sourceTextMatches
  })
  return { nextColumn, sourceTextMatches }
}

function getBoundaryDistance(
  rect: LiveMarkdownBoundaryRect,
  clientX: number,
  clientY: number,
  viewportOffset: { x: number; y: number },
): number {
  const top = rect.top - viewportOffset.y
  const bottom = (rect.bottom > rect.top ? rect.bottom : rect.top + 1) - viewportOffset.y
  const left = rect.left - viewportOffset.x
  const verticalDistance = clientY < top
    ? top - clientY
    : clientY > bottom
      ? clientY - bottom
      : 0
  return verticalDistance * 1000 + Math.abs(clientX - left)
}

function collectCachedBoundaryPositions(
  element: HTMLElement,
  lineText: string,
  cache: LiveMarkdownRenderedDomHitTestCache | undefined,
): LiveMarkdownRenderedDomHitTestCacheEntry {
  const cached = cache?.get(element)
  if (cached?.lineText === lineText) return cached

  const positions: LiveMarkdownDomBoundaryPosition[] = []
  const { nextColumn, sourceTextMatches } = collectBoundaryPositionsFromDom(element, lineText, positions, 0)
  const entry = { lineText, nextColumn, positions, sourceTextMatches }
  cache?.set(element, entry)
  return entry
}

function pickNearestBoundaryPosition(
  positions: LiveMarkdownDomBoundaryPosition[],
  clientX: number,
  clientY: number,
  viewportOffset: { x: number; y: number },
): LiveMarkdownDomBoundaryPosition {
  let best = positions[0]
  let bestDistance = getBoundaryDistance(best.rect, clientX, clientY, viewportOffset)
  for (const position of positions.slice(1)) {
    const distance = getBoundaryDistance(position.rect, clientX, clientY, viewportOffset)
    if (distance < bestDistance) {
      best = position
      bestDistance = distance
      continue
    }
    // Folded syntax renders as a zero-width ghost, so the source columns on
    // either side of it share one X and always tie. Breaking the tie by which
    // side of that X the pointer is on is what puts the caret after a link or
    // bold run when its right edge is clicked, instead of inside the hidden
    // syntax — and it stops a `---` rule from collapsing every click to
    // column 0.
    if (
      distance === bestDistance
      && position.column > best.column
      && clientX >= position.rect.left - viewportOffset.x
    ) {
      best = position
    }
  }
  return best
}

export function resolveLiveMarkdownSourceColumnFromRenderedDomPoint({
  cache,
  clientX,
  clientY,
  element,
  lineText,
  viewportOffset = { x: 0, y: 0 },
}: LiveMarkdownRenderedDomColumnRequest): number | null {
  if (!element || !lineText.length) return null

  const { nextColumn, positions, sourceTextMatches } = collectCachedBoundaryPositions(element, lineText, cache)
  if (!sourceTextMatches || nextColumn !== lineText.length || !positions.length) return null

  const best = pickNearestBoundaryPosition(positions, clientX, clientY, viewportOffset)
  return Math.max(0, Math.min(lineText.length, best.column))
}

// Scoped variant for rendered blocks whose DOM covers only a slice of a source
// line (a table cell). The whole-line validation above cannot apply there: the
// element deliberately holds a fragment, so `nextColumn === lineText.length`
// never holds. The caller supplies the slice's source column range instead.
export function resolveLiveMarkdownSourceColumnWithinElement({
  clientX,
  clientY,
  element,
  lineText,
  maxColumn,
  minColumn,
  viewportOffset = { x: 0, y: 0 },
}: {
  clientX: number
  clientY: number
  element?: HTMLElement | null
  lineText: string
  maxColumn: number
  minColumn: number
  viewportOffset?: { x: number; y: number }
}): number | null {
  if (!element) return null

  const positions: LiveMarkdownDomBoundaryPosition[] = []
  collectBoundaryPositionsFromDom(element, lineText, positions, minColumn)
  if (!positions.length) return null

  const best = pickNearestBoundaryPosition(positions, clientX, clientY, viewportOffset)
  return Math.max(minColumn, Math.min(maxColumn, best.column))
}
