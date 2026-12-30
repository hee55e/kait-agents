import type { LiveMarkdownLineMetric, MarkdownLivePreviewLine } from './liveMarkdownTypes'

export type LiveMarkdownSoftWrapTextMeasurer = (
  text: string,
  context: {
    element?: HTMLElement
    line: MarkdownLivePreviewLine
    metric: LiveMarkdownLineMetric
  }
) => number

interface CodePointSpan {
  end: number
  start: number
  text: string
}

interface WrappedBoundaryPosition {
  boundary: number
  row: number
  x: number
}

function getCodePointSpans(value: string): CodePointSpan[] {
  const spans: CodePointSpan[] = []
  let offset = 0
  for (const text of Array.from(value)) {
    const start = offset
    offset += text.length
    spans.push({ end: offset, start, text })
  }
  return spans
}

function clampNumber(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function isSoftWrapBreakToken(text: string): boolean {
  return /\s/.test(text)
}

function measureSourceSliceWidth({
  element,
  line,
  lineText,
  measureTextWidth,
  metric,
  start,
  end,
}: {
  element?: HTMLElement
  line: MarkdownLivePreviewLine
  lineText: string
  measureTextWidth: LiveMarkdownSoftWrapTextMeasurer
  metric: LiveMarkdownLineMetric
  start: number
  end: number
}): number {
  if (end <= start) return 0
  return measureTextWidth(lineText.slice(start, end), { element, line, metric })
}

function buildSoftWrappedBoundaryPositions({
  element,
  line,
  lineText,
  measureTextWidth,
  metric,
  wrapWidth,
}: {
  element?: HTMLElement
  line: MarkdownLivePreviewLine
  lineText: string
  measureTextWidth: LiveMarkdownSoftWrapTextMeasurer
  metric: LiveMarkdownLineMetric
  wrapWidth: number
}): WrappedBoundaryPosition[] {
  const safeWrapWidth = Math.max(1, wrapWidth)
  const spans = getCodePointSpans(lineText)
  const positions: WrappedBoundaryPosition[] = [{ boundary: 0, row: 0, x: 0 }]
  let row = 0
  let x = 0
  let index = 0
  const pushPosition = (boundary: number) => {
    positions.push({ boundary, row, x })
  }

  while (index < spans.length) {
    const tokenStart = index
    const breakToken = isSoftWrapBreakToken(spans[index].text)
    index += 1
    while (index < spans.length && isSoftWrapBreakToken(spans[index].text) === breakToken) {
      index += 1
    }

    const tokenFirst = spans[tokenStart]
    const tokenLast = spans[index - 1]
    const tokenWidth = measureSourceSliceWidth({
      element,
      line,
      lineText,
      measureTextWidth,
      metric,
      start: tokenFirst.start,
      end: tokenLast.end,
    })
    if (!breakToken && x > 0 && tokenWidth <= safeWrapWidth && x + tokenWidth > safeWrapWidth) {
      row += 1
      x = 0
      pushPosition(tokenFirst.start)
    }

    for (let spanIndex = tokenStart; spanIndex < index; spanIndex += 1) {
      const span = spans[spanIndex]
      const charWidth = measureSourceSliceWidth({
        element,
        line,
        lineText,
        measureTextWidth,
        metric,
        start: span.start,
        end: span.end,
      })
      if (x > 0 && x + charWidth > safeWrapWidth) {
        row += 1
        x = 0
        pushPosition(span.start)
      }
      x += charWidth
      pushPosition(span.end)
    }
  }

  return positions
}

export function resolveLiveMarkdownSourceColumnForRenderedX({
  element,
  line,
  lineText,
  measureTextWidth,
  metric,
  renderedX,
}: {
  element?: HTMLElement
  line: MarkdownLivePreviewLine
  lineText: string
  measureTextWidth: LiveMarkdownSoftWrapTextMeasurer
  metric: LiveMarkdownLineMetric
  renderedX: number
}): number {
  if (!lineText.length || renderedX <= 0) return 0

  let bestColumn = 0
  let bestDistance = Number.POSITIVE_INFINITY
  for (const span of getCodePointSpans(lineText)) {
    const width = measureTextWidth(lineText.slice(0, span.end), { element, line, metric })
    const distance = Math.abs(width - renderedX)
    if (distance < bestDistance) {
      bestColumn = span.end
      bestDistance = distance
    }
  }

  return bestColumn
}

export function resolveLiveMarkdownSourceColumnForRenderedPoint({
  element,
  line,
  lineText,
  measureTextWidth,
  metric,
  renderedX,
  renderedY,
  visualHeight,
  wrapWidth,
}: {
  element?: HTMLElement
  line: MarkdownLivePreviewLine
  lineText: string
  measureTextWidth: LiveMarkdownSoftWrapTextMeasurer
  metric: LiveMarkdownLineMetric
  renderedX: number
  renderedY: number
  visualHeight: number
  wrapWidth: number
}): number {
  if (!lineText.length || (renderedX <= 0 && renderedY <= 0)) return 0

  const safeWrapWidth = Math.max(1, wrapWidth)
  const lineHeight = Math.max(1, metric.lineHeightPx)
  const visualRowCount = Math.max(1, Math.ceil(Math.max(lineHeight, visualHeight) / lineHeight))
  if (visualRowCount <= 1) {
    return resolveLiveMarkdownSourceColumnForRenderedX({ element, line, lineText, measureTextWidth, metric, renderedX })
  }

  const targetRow = clampNumber(Math.floor(Math.max(0, renderedY) / lineHeight), 0, visualRowCount - 1)
  let bestColumn = 0
  let bestDistance = Number.POSITIVE_INFINITY

  for (const position of buildSoftWrappedBoundaryPositions({ element, line, lineText, measureTextWidth, metric, wrapWidth: safeWrapWidth })) {
    const distance = Math.abs(position.row - targetRow) * safeWrapWidth * 2 + Math.abs(position.x - renderedX)
    if (distance < bestDistance) {
      bestColumn = position.boundary
      bestDistance = distance
    }
  }

  return bestColumn
}
