import { normalizeMarkdown } from './liveMarkdownSourceTransforms'
import type { LiveMarkdownLineSelectionRange, LiveMarkdownSelectionRange } from './liveMarkdownTypes'

export const LIVE_SELECTION_START_MARKER = '@@KAIT_LIVE_SELECTION_START@@'
export const LIVE_SELECTION_END_MARKER = '@@KAIT_LIVE_SELECTION_END@@'
export const LIVE_SELECTION_START_PLACEHOLDER = '__KAIT_LIVE_SELECTION_START__'
export const LIVE_SELECTION_END_PLACEHOLDER = '__KAIT_LIVE_SELECTION_END__'

function normalizeSelectionRange(selectionRange: LiveMarkdownSelectionRange | null | undefined): LiveMarkdownSelectionRange | null {
  if (!selectionRange || selectionRange.from === selectionRange.to) return null
  return {
    from: Math.min(selectionRange.from, selectionRange.to),
    to: Math.max(selectionRange.from, selectionRange.to),
  }
}

function getLineStartOffsets(value: string): number[] {
  const starts = [0]
  for (let index = 0; index < value.length; index += 1) {
    if (value[index] === '\n') starts.push(index + 1)
  }
  return starts
}

export function buildLiveMarkdownLineSelectionRanges(
  markdown: string,
  selectionRange: LiveMarkdownSelectionRange | null | undefined,
): Array<LiveMarkdownLineSelectionRange | undefined> {
  const normalized = normalizeMarkdown(markdown)
  const lines = normalized.length > 0 ? normalized.split('\n') : ['']
  const lineStarts = getLineStartOffsets(normalized)
  const range = normalizeSelectionRange(selectionRange)
  if (!range) return lines.map(() => undefined)

  const clampedFrom = Math.max(0, Math.min(normalized.length, range.from))
  const clampedTo = Math.max(0, Math.min(normalized.length, range.to))
  if (clampedFrom === clampedTo) return lines.map(() => undefined)

  return lines.map((line, index) => {
    const lineStart = lineStarts[index] ?? 0
    const lineEnd = lineStart + line.length
    const nextLineStart = index + 1 < lineStarts.length ? lineEnd + 1 : lineEnd
    const intersectsLineBody = clampedFrom < lineEnd && clampedTo > lineStart
    const selectsLineBreak = clampedFrom < nextLineStart && clampedTo > lineEnd && index + 1 < lineStarts.length

    if (!intersectsLineBody && !selectsLineBreak) return undefined

    const startColumn = intersectsLineBody ? Math.max(0, clampedFrom - lineStart) : line.length
    const endColumn = intersectsLineBody ? Math.min(line.length, clampedTo - lineStart) : line.length
    const normalizedStart = Math.max(0, Math.min(line.length, startColumn))
    const normalizedEnd = Math.max(normalizedStart, Math.min(line.length, endColumn))

    return {
      startColumn: normalizedStart,
      endColumn: normalizedEnd,
      fullLine: selectsLineBreak || (normalizedStart === 0 && normalizedEnd >= line.length),
    }
  })
}

export function insertLiveSelectionMarkers(text: string, selectionRange?: LiveMarkdownLineSelectionRange): string {
  if (!selectionRange) return text
  const startColumn = Math.max(0, Math.min(text.length, selectionRange.startColumn))
  const endColumn = Math.max(startColumn, Math.min(text.length, selectionRange.endColumn))
  if (startColumn === endColumn) return text
  return `${text.slice(0, startColumn)}${LIVE_SELECTION_START_MARKER}${text.slice(startColumn, endColumn)}${LIVE_SELECTION_END_MARKER}${text.slice(endColumn)}`
}

export function injectLiveSelectionMarkerHtml(input: string): string {
  return input
    .replaceAll(
      LIVE_SELECTION_START_PLACEHOLDER,
      '<span data-live-selection="true" aria-hidden="true" class="md-live-selection-highlight rounded-[3px] bg-ide-accent/25 decoration-transparent [-webkit-box-decoration-break:clone] [box-decoration-break:clone]">'
    )
    .replaceAll(LIVE_SELECTION_END_PLACEHOLDER, '</span>')
}

export function replaceLiveSelectionMarkersWithPlaceholders(input: string): string {
  return input
    .replaceAll(LIVE_SELECTION_START_MARKER, LIVE_SELECTION_START_PLACEHOLDER)
    .replaceAll(LIVE_SELECTION_END_MARKER, LIVE_SELECTION_END_PLACEHOLDER)
}
