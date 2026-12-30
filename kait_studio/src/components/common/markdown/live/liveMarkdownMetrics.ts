export const LIVE_EDITOR_FONT_SIZE_PX = 15
export const LIVE_EDITOR_LINE_HEIGHT_PX = 24
export const LIVE_EDITOR_EMPTY_LINE_HEIGHT_PX = LIVE_EDITOR_LINE_HEIGHT_PX
export const LIVE_EDITOR_ACTIVE_EMPTY_LINE_HEIGHT_PX = LIVE_EDITOR_LINE_HEIGHT_PX
export const LIVE_EDITOR_HORIZONTAL_PADDING_PX = 24
export const LIVE_EDITOR_VERTICAL_PADDING_PX = 22
export const LIVE_EDITOR_SCROLL_END_PADDING_PX = 220
export const LIVE_EDITOR_MAX_SCROLL_END_PADDING_PX = 360
export const LIVE_EDITOR_TAB_SIZE = 2
export const LIVE_EDITOR_FONT_FAMILY = 'var(--font-sans)'

export const LIVE_HEADING_DEPTH_1_FONT_SIZE_PX = 27
export const LIVE_HEADING_DEPTH_1_LINE_HEIGHT_PX = 31
export const LIVE_HEADING_DEPTH_2_FONT_SIZE_PX = 22
export const LIVE_HEADING_DEPTH_2_LINE_HEIGHT_PX = 27
export const LIVE_HEADING_REST_FONT_SIZE_PX = 17
export const LIVE_HEADING_REST_LINE_HEIGHT_PX = 23

export function getLiveMarkdownCaretHeightPx(fontSizePx: number): number {
  return Math.max(1, Math.round(fontSizePx * 1.08))
}

export function buildLiveEditorSharedStyle(): React.CSSProperties {
  return {
    fontFamily: LIVE_EDITOR_FONT_FAMILY,
    fontSize: `${LIVE_EDITOR_FONT_SIZE_PX}px`,
    lineHeight: `${LIVE_EDITOR_LINE_HEIGHT_PX}px`,
    tabSize: LIVE_EDITOR_TAB_SIZE,
  }
}

export function getLiveEditorVisualScrollEndPaddingPx(viewportHeight: number): number {
  return Math.max(
    LIVE_EDITOR_SCROLL_END_PADDING_PX,
    Math.min(LIVE_EDITOR_MAX_SCROLL_END_PADDING_PX, Math.round(viewportHeight * 0.42))
  )
}

export function buildLiveEditorPaddingStyle(scrollEndPaddingPx: number = LIVE_EDITOR_SCROLL_END_PADDING_PX): React.CSSProperties {
  return {
    paddingTop: `${LIVE_EDITOR_VERTICAL_PADDING_PX}px`,
    paddingRight: `${LIVE_EDITOR_HORIZONTAL_PADDING_PX}px`,
    paddingBottom: `${LIVE_EDITOR_VERTICAL_PADDING_PX + scrollEndPaddingPx}px`,
    paddingLeft: `${LIVE_EDITOR_HORIZONTAL_PADDING_PX}px`,
    scrollPaddingBottom: `${scrollEndPaddingPx}px`,
  }
}
