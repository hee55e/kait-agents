import { getLiveMarkdownLineMetric } from './liveMarkdownLineMetrics'
import {
  LIVE_EDITOR_FONT_SIZE_PX,
  LIVE_EDITOR_TAB_SIZE,
} from './liveMarkdownMetrics'
import { resolveLiveMarkdownSourceColumnForRenderedPoint } from './liveMarkdownSoftWrapHitTest'
import {
  resolveLiveMarkdownSourceColumnFromRenderedDomPoint,
  type LiveMarkdownRenderedDomHitTestCache,
} from './liveMarkdownRenderedDomHitTest'
import { normalizeMarkdown } from './liveMarkdownSourceTransforms'
import { resolveLiveMarkdownTableCellHit } from './liveMarkdownTableCellHitTest'
import type { LiveMarkdownLineMetric, MarkdownLivePreviewLine } from './liveMarkdownTypes'
export { resolveLiveMarkdownSourceColumnForRenderedX } from './liveMarkdownSoftWrapHitTest'

export interface LiveMarkdownHitLineBox {
  bottom: number
  element?: HTMLElement
  height: number
  index: number
  left: number
  right: number
  top: number
  width: number
}

export interface LiveMarkdownPointerOffsetRequest {
  clientX: number
  clientY: number
  domHitTestCache?: LiveMarkdownRenderedDomHitTestCache
  lineBoxes: LiveMarkdownHitLineBox[]
  measureTextWidth?: LiveMarkdownTextMeasurer
  previewLines: MarkdownLivePreviewLine[]
  value: string
  viewportOffset?: { x: number; y: number }
}

export type LiveMarkdownTextMeasurer = (
  text: string,
  context: {
    element?: HTMLElement
    line: MarkdownLivePreviewLine
    metric: LiveMarkdownLineMetric
  }
) => number

let sharedMeasureCanvas: HTMLCanvasElement | null = null

function getLineStartOffsets(value: string): number[] {
  const starts = [0]
  for (let index = 0; index < value.length; index += 1) {
    if (value[index] === '\n') starts.push(index + 1)
  }
  return starts
}

function parseCssPx(value: string | null | undefined, fallback: number): number {
  if (!value) return fallback
  const parsed = Number.parseFloat(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function getCanvasContext(): CanvasRenderingContext2D | null {
  if (typeof document === 'undefined') return null
  sharedMeasureCanvas ??= document.createElement('canvas')
  return sharedMeasureCanvas.getContext?.('2d') ?? null
}

function getElementFont(element: HTMLElement | undefined, metric: LiveMarkdownLineMetric): string {
  if (typeof window === 'undefined' || !element) {
    return `400 ${metric.fontSizePx}px sans-serif`
  }
  const style = window.getComputedStyle(element)
  const fontStyle = style.fontStyle || 'normal'
  const fontVariant = style.fontVariant || 'normal'
  const fontWeight = style.fontWeight || '400'
  const fontSize = style.fontSize || `${metric.fontSizePx}px`
  const fontFamily = style.fontFamily || 'sans-serif'
  return `${fontStyle} ${fontVariant} ${fontWeight} ${fontSize} ${fontFamily}`
}

function getElementInsets(element: HTMLElement | undefined): { bottom: number; left: number; right: number; top: number } {
  if (typeof window === 'undefined' || !element) return { bottom: 0, left: 0, right: 0, top: 0 }
  const style = window.getComputedStyle(element)
  return {
    bottom: parseCssPx(style.paddingBottom, 0),
    left: parseCssPx(style.paddingLeft, 0),
    right: parseCssPx(style.paddingRight, 0),
    top: parseCssPx(style.paddingTop, 0),
  }
}

function normalizeMeasureText(text: string): string {
  if (!text.includes('\t')) return text
  return text.replace(/\t/g, ' '.repeat(LIVE_EDITOR_TAB_SIZE))
}

export function measureLiveMarkdownTextWidth(
  text: string,
  context: {
    element?: HTMLElement
    line: MarkdownLivePreviewLine
    metric: LiveMarkdownLineMetric
  }
): number {
  if (!text) return 0
  const normalizedText = normalizeMeasureText(text)
  const canvasContext = getCanvasContext()
  if (canvasContext) {
    canvasContext.font = getElementFont(context.element, context.metric)
    return canvasContext.measureText(normalizedText).width
  }

  const fontSize = context.element && typeof window !== 'undefined'
    ? parseCssPx(window.getComputedStyle(context.element).fontSize, context.metric.fontSizePx)
    : context.metric.fontSizePx || LIVE_EDITOR_FONT_SIZE_PX
  return Array.from(normalizedText).reduce((width, char) => {
    if (char === ' ') return width + fontSize * 0.34
    if (/^[\w\d.,;:!?()[\]{}'"`~@#$%^&*+=/\\|-]$/.test(char)) return width + fontSize * 0.56
    return width + fontSize
  }, 0)
}

export function collectLiveMarkdownHitLineBoxes(overlayInner: HTMLElement | null): LiveMarkdownHitLineBox[] {
  if (!overlayInner) return []
  return Array.from(overlayInner.querySelectorAll<HTMLElement>('[data-live-preview-line="true"]')).map((element, index) => {
    const rect = element.getBoundingClientRect()
    return {
      bottom: rect.bottom,
      element,
      height: rect.height,
      index,
      left: rect.left,
      right: rect.right,
      top: rect.top,
      width: rect.width,
    }
  })
}

function getOffsetBoxTop(box: LiveMarkdownHitLineBox, viewportOffsetY: number): number {
  return box.top - viewportOffsetY
}

function getOffsetBoxBottom(box: LiveMarkdownHitLineBox, viewportOffsetY: number): number {
  return box.bottom - viewportOffsetY
}

function chooseLineBox(
  lineBoxes: LiveMarkdownHitLineBox[],
  clientY: number,
  viewportOffset: { x: number; y: number },
): LiveMarkdownHitLineBox | 'end' | 'start' | null {
  if (!lineBoxes.length) return null

  let firstTop = Number.POSITIVE_INFINITY
  let lastBottom = Number.NEGATIVE_INFINITY
  let nearest = lineBoxes[0]
  let nearestDistance = Number.POSITIVE_INFINITY

  for (const box of lineBoxes) {
    const top = getOffsetBoxTop(box, viewportOffset.y)
    const bottom = getOffsetBoxBottom(box, viewportOffset.y)
    if (clientY >= top && clientY <= bottom) return box
    if (top < firstTop) firstTop = top
    if (bottom > lastBottom) lastBottom = bottom
    const distance = Math.abs(clientY - ((top + bottom) / 2))
    if (distance < nearestDistance) {
      nearestDistance = distance
      nearest = box
    }
  }

  // Outside the rendered text entirely. The scroll-end padding below the last
  // line is a large click target, and nearest-line plus X-only column
  // resolution drops the caret at column 0 of that line, so typing prepends to
  // it. Obsidian, Notion and Slack all take the document edge instead.
  if (clientY < firstTop) return 'start'
  if (clientY > lastBottom) return 'end'
  return nearest
}

export function resolveLiveMarkdownPointerSourceOffset({
  clientX,
  clientY,
  domHitTestCache,
  lineBoxes,
  measureTextWidth,
  previewLines,
  value,
  viewportOffset = { x: 0, y: 0 },
}: LiveMarkdownPointerOffsetRequest): number | null {
  const normalized = normalizeMarkdown(value)
  const sourceLines = normalized.length > 0 ? normalized.split('\n') : ['']
  const lineStarts = getLineStartOffsets(normalized)

  const lineBox = chooseLineBox(lineBoxes, clientY, viewportOffset)
  if (!lineBox) return null
  if (lineBox === 'start') return 0
  if (lineBox === 'end') return normalized.length

  const tableCellHit = resolveLiveMarkdownTableCellHit({ clientX, clientY, element: lineBox.element, sourceLines, viewportOffset })
  if (tableCellHit) {
    const tableLineStart = lineStarts[tableCellHit.sourceLineIndex] ?? 0
    return Math.max(0, Math.min(normalized.length, tableLineStart + tableCellHit.column))
  }

  const lineIndex = Math.max(0, Math.min(lineBox.index, sourceLines.length - 1))
  const previewLine = previewLines[lineIndex] ?? { active: false, html: '', kind: 'paragraph' as const }
  const metric = previewLine.lineMetric ?? getLiveMarkdownLineMetric(previewLine)
  const insets = getElementInsets(lineBox.element)
  const renderedX = Math.max(0, clientX - (lineBox.left - viewportOffset.x) - insets.left)
  const renderedY = Math.max(0, clientY - (lineBox.top - viewportOffset.y) - insets.top)
  const lineText = sourceLines[lineIndex] ?? ''
  const domColumn = resolveLiveMarkdownSourceColumnFromRenderedDomPoint({
    cache: domHitTestCache,
    clientX,
    clientY,
    element: lineBox.element,
    lineText,
    viewportOffset,
  })
  const column = domColumn ?? resolveLiveMarkdownSourceColumnForRenderedPoint({
    element: lineBox.element,
    line: previewLine,
    lineText,
    measureTextWidth: measureTextWidth ?? measureLiveMarkdownTextWidth,
    metric,
    renderedX,
    renderedY,
    visualHeight: Math.max(1, lineBox.height - insets.top - insets.bottom),
    wrapWidth: Math.max(1, lineBox.width - insets.left - insets.right),
  })

  return Math.max(0, Math.min(normalized.length, (lineStarts[lineIndex] ?? 0) + column))
}
