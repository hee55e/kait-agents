import clsx from 'clsx'
import { useMemo, type CSSProperties } from 'react'
import {
  getLiveEditorOverlayPaddingStyle,
  getPreviewLineClassName,
  getPreviewLineStyle,
  LIVE_EDITOR_SHARED_TEXT_STYLE,
  LIVE_MARKDOWN_OVERLAY_TRAILING_SPACER_HEIGHT_PX,
} from './liveMarkdownOverlayPresentation'
import type { MarkdownLivePreviewLine } from './liveMarkdownTypes'

interface LiveMarkdownOverlayProps {
  hidden: boolean
  innerRef: React.RefObject<HTMLDivElement | null>
  minHeight: number
  scrollEndPaddingPx: number
  placeholder?: string
  previewLines: MarkdownLivePreviewLine[]
  showPlaceholder: boolean
  viewportInsets: { right: number; bottom: number }
}

interface LiveMarkdownPreviewLineProps {
  className: string
  line: MarkdownLivePreviewLine
  style: CSSProperties
}

interface LiveMarkdownInnerHtmlPayload {
  __html: string
}

const LIVE_MARKDOWN_HTML_PAYLOAD_CACHE_LIMIT = 2048

const liveMarkdownHtmlPayloadCache = new Map<string, LiveMarkdownInnerHtmlPayload>()

function getLiveMarkdownHtmlPayload(html: string): LiveMarkdownInnerHtmlPayload {
  const cached = liveMarkdownHtmlPayloadCache.get(html)
  if (cached) return cached

  const payload = { __html: html }
  if (liveMarkdownHtmlPayloadCache.size >= LIVE_MARKDOWN_HTML_PAYLOAD_CACHE_LIMIT) {
    const oldestKey = liveMarkdownHtmlPayloadCache.keys().next().value
    if (oldestKey !== undefined) liveMarkdownHtmlPayloadCache.delete(oldestKey)
  }
  liveMarkdownHtmlPayloadCache.set(html, payload)
  return payload
}

function LiveMarkdownPreviewLine({
  className,
  line,
  style,
}: LiveMarkdownPreviewLineProps) {
  return (
    <div
      data-line-active={line.active ? 'true' : 'false'}
      data-line-kind={line.kind}
      data-line-selection={line.selectionRange ? 'true' : 'false'}
      data-line-selection-full={line.selectionRange?.fullLine ? 'true' : 'false'}
      data-live-preview-line="true"
      className={className}
      style={style}
      dangerouslySetInnerHTML={getLiveMarkdownHtmlPayload(line.html)}
    />
  )
}

function LiveMarkdownOverlay({
  hidden,
  innerRef,
  minHeight,
  placeholder,
  scrollEndPaddingPx,
  previewLines,
  showPlaceholder,
  viewportInsets,
}: LiveMarkdownOverlayProps) {
  const overlayPaddingStyle = getLiveEditorOverlayPaddingStyle(scrollEndPaddingPx)
  const renderedPreviewLines = useMemo(() => (
    previewLines.map((line, index) => ({
      className: getPreviewLineClassName(line),
      index,
      line,
      style: getPreviewLineStyle(line),
    }))
  ), [previewLines])

  return (
    <div
      aria-hidden="true"
      data-live-preview-overlay="true"
      data-live-viewport-inset-right={String(viewportInsets.right)}
      data-live-viewport-inset-bottom={String(viewportInsets.bottom)}
      className={clsx(
        'pointer-events-none absolute inset-0 overflow-hidden rounded-[18px]',
        hidden && 'opacity-0'
      )}
      style={{
        visibility: hidden ? 'hidden' : 'visible',
        right: viewportInsets.right,
        bottom: viewportInsets.bottom,
      }}
    >
      <div className="h-full min-h-full overflow-hidden" style={overlayPaddingStyle}>
        <div
          ref={innerRef}
          className="h-full min-h-full"
          style={{ minHeight, transform: 'translate(0px, 0px)' }}
        >
          {showPlaceholder && placeholder ? (
            <div className="" style={LIVE_EDITOR_SHARED_TEXT_STYLE}>
              {placeholder}
            </div>
          ) : (
            <>
              {renderedPreviewLines.map(({ className, index, line, style }) => (
                <LiveMarkdownPreviewLine
                  key={`live-line-${index}`}
                  className={className}
                  line={line}
                  style={style}
                />
              ))}
              <div data-live-overlay-trailing-spacer="true" style={{ height: `${LIVE_MARKDOWN_OVERLAY_TRAILING_SPACER_HEIGHT_PX}px` }} />
            </>
          )}
        </div>
      </div>
    </div>
  )
}

export default LiveMarkdownOverlay
export { buildPreviewLineStyle, getPreviewLineClassName, getPreviewLineStyle } from './liveMarkdownOverlayPresentation'
