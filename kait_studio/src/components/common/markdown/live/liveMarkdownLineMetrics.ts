import type { LiveMarkdownLineMetric, MarkdownLivePreviewLine } from './liveMarkdownTypes'
import {
  LIVE_EDITOR_ACTIVE_EMPTY_LINE_HEIGHT_PX,
  LIVE_EDITOR_EMPTY_LINE_HEIGHT_PX,
  LIVE_EDITOR_FONT_SIZE_PX,
  LIVE_EDITOR_LINE_HEIGHT_PX,
  LIVE_HEADING_DEPTH_1_FONT_SIZE_PX,
  LIVE_HEADING_DEPTH_1_LINE_HEIGHT_PX,
  LIVE_HEADING_DEPTH_2_FONT_SIZE_PX,
  LIVE_HEADING_DEPTH_2_LINE_HEIGHT_PX,
  LIVE_HEADING_REST_FONT_SIZE_PX,
  LIVE_HEADING_REST_LINE_HEIGHT_PX,
  getLiveMarkdownCaretHeightPx,
} from './liveMarkdownMetrics'

function buildLiveMarkdownTextMetric(
  fontSizePx: number,
  lineHeightPx: number,
  cssClassName?: string,
): LiveMarkdownLineMetric {
  return {
    caretHeightPx: getLiveMarkdownCaretHeightPx(fontSizePx),
    cssClassName,
    fontSizePx,
    lineHeightPx,
    minHeightPx: lineHeightPx,
  }
}

export function getLiveMarkdownLineMetric(line: Pick<MarkdownLivePreviewLine, 'active' | 'depth' | 'kind'>): LiveMarkdownLineMetric {
  if (line.kind === 'empty') {
    return buildLiveMarkdownTextMetric(
      LIVE_EDITOR_FONT_SIZE_PX,
      line.active ? LIVE_EDITOR_ACTIVE_EMPTY_LINE_HEIGHT_PX : LIVE_EDITOR_EMPTY_LINE_HEIGHT_PX,
      line.active ? 'md-live-empty-line-active' : undefined,
    )
  }

  if (line.kind !== 'heading') {
    return buildLiveMarkdownTextMetric(LIVE_EDITOR_FONT_SIZE_PX, LIVE_EDITOR_LINE_HEIGHT_PX)
  }

  if (line.depth === 1) {
    return buildLiveMarkdownTextMetric(
      LIVE_HEADING_DEPTH_1_FONT_SIZE_PX,
      LIVE_HEADING_DEPTH_1_LINE_HEIGHT_PX,
      'md-live-heading-line-depth-1',
    )
  }

  if (line.depth === 2) {
    return buildLiveMarkdownTextMetric(
      LIVE_HEADING_DEPTH_2_FONT_SIZE_PX,
      LIVE_HEADING_DEPTH_2_LINE_HEIGHT_PX,
      'md-live-heading-line-depth-2',
    )
  }

  return buildLiveMarkdownTextMetric(
    LIVE_HEADING_REST_FONT_SIZE_PX,
    LIVE_HEADING_REST_LINE_HEIGHT_PX,
    'md-live-heading-line-depth-rest',
  )
}
