import { useRef, type MouseEvent, type PointerEvent, type ReactNode } from 'react'
import clsx from 'clsx'

import {
  AudioCard,
  DocumentCard,
  ImageCard,
  VideoCard,
} from '../../../common/markdown/renderers/MediaEmbedRenderer'
import type { ToolResultMediaPreview } from './resultRender'
import { VideoWindowReceipt } from './VideoWindowReceipt'

export interface ToolResultMediaCarouselProps<Preview extends ToolResultMediaPreview = ToolResultMediaPreview> {
  previews: Preview[]
  className?: string
  itemClassName?: string
  singleItemClassName?: string
  labelClassName?: string
  ariaLabel?: string
  renderLabel?: (preview: Preview, index: number) => ReactNode
  singleItemPresentation?: 'compact' | 'featured'
}

const CAROUSEL_DRAG_THRESHOLD_PX = 6

interface CarouselDragState {
  pointerId: number | null
  startX: number
  startY: number
  scrollLeft: number
  dragging: boolean
  suppressClick: boolean
}

function previewSourceLabel(preview: ToolResultMediaPreview): string | null {
  if (isWindowedVideoPreview(preview) && preview.fileName) return preview.fileName
  return preview.sourceText || preview.fileName || preview.label || null
}

function isWindowedVideoPreview(preview: ToolResultMediaPreview): boolean {
  return preview.kind === 'video' && Boolean(preview.videoWindow)
}

function isVisualPreview(preview: ToolResultMediaPreview): boolean {
  if (isWindowedVideoPreview(preview)) return false
  return preview.kind === 'image' || preview.kind === 'video'
}

function renderPreviewCard(preview: ToolResultMediaPreview, index: number) {
  const fallbackLabel = preview.label || preview.fileName || `Media preview ${index + 1}`

  if (preview.kind === 'image') {
    return (
      <ImageCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        alt={fallbackLabel}
        surfaceAction="preview"
        className="my-0 block w-full"
        surfaceClassName="block w-full overflow-hidden rounded-xl bg-transparent shadow-none ring-0"
        mediaClassName="block h-auto w-full max-w-full object-contain"
      />
    )
  }

  if (preview.kind === 'video' && preview.videoWindow) {
    return (
      <VideoWindowReceipt
        url={preview.url}
        videoWindow={preview.videoWindow}
        fileName={preview.fileName}
        className="w-full"
      />
    )
  }

  if (preview.kind === 'video') {
    return (
      <VideoCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        className="my-0 block w-full"
        surfaceClassName="block w-full overflow-hidden rounded-xl bg-transparent shadow-none ring-0"
        mediaClassName="block h-auto w-full max-w-full object-contain"
      />
    )
  }

  if (preview.kind === 'audio') {
    return (
      <div className="flex h-full w-full items-center justify-center rounded-xl bg-[var(--surface-control)] p-2 ring-1 ring-inset ring-[var(--edge-hairline)]">
        <AudioCard
          url={preview.url}
          fileName={preview.fileName || undefined}
          mimeType={preview.mimeType || undefined}
          className="my-0 w-full"
        />
      </div>
    )
  }

  return (
    <div className="flex h-full w-full items-center justify-center rounded-xl bg-[var(--surface-control)] p-2 ring-1 ring-inset ring-[var(--edge-hairline)]">
      <DocumentCard
        url={preview.url}
        fileName={preview.fileName || undefined}
        mimeType={preview.mimeType || undefined}
        className="my-0 w-full"
      />
    </div>
  )
}

export function ToolResultMediaCarousel<Preview extends ToolResultMediaPreview = ToolResultMediaPreview>({
  previews,
  className,
  itemClassName,
  singleItemClassName,
  labelClassName,
  ariaLabel = 'Media previews',
  renderLabel,
  singleItemPresentation = 'compact',
}: ToolResultMediaCarouselProps<Preview>) {
  const isSingle = previews.length === 1
  const isFeaturedSingle = isSingle && singleItemPresentation === 'featured'
  const railClassName = clsx(
    'flex gap-2 pr-1',
    isFeaturedSingle ? 'min-w-full' : isSingle ? 'w-full max-w-[18rem] min-w-0' : 'w-max min-w-full'
  )
  const itemSizeClassName = isFeaturedSingle
    ? 'w-full max-w-[26rem]'
    : isSingle
      ? 'w-full max-w-full'
      : 'w-[8.5rem] sm:w-[9.25rem]'
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<CarouselDragState>({
    pointerId: null,
    startX: 0,
    startY: 0,
    scrollLeft: 0,
    dragging: false,
    suppressClick: false,
  })

  if (previews.length === 0) return null

  const handlePointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (previews.length <= 1) return
    if (event.pointerType === 'mouse' && event.button !== 0) return

    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      scrollLeft: scrollRef.current?.scrollLeft ?? 0,
      dragging: false,
      suppressClick: false,
    }
  }

  const handlePointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const container = scrollRef.current
    const drag = dragRef.current
    if (!container || drag.pointerId !== event.pointerId) return

    const deltaX = event.clientX - drag.startX
    const deltaY = event.clientY - drag.startY
    const absX = Math.abs(deltaX)
    const absY = Math.abs(deltaY)

    if (!drag.dragging) {
      if (absY > absX && absY > CAROUSEL_DRAG_THRESHOLD_PX) {
        drag.pointerId = null
        return
      }
      if (absX <= CAROUSEL_DRAG_THRESHOLD_PX || absX <= absY) return
      drag.dragging = true
      drag.suppressClick = true
      container.setPointerCapture?.(event.pointerId)
    }

    event.preventDefault()
    event.stopPropagation()
    container.scrollLeft = drag.scrollLeft - deltaX
  }

  const finishPointerDrag = (event: PointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current
    if (drag.pointerId !== event.pointerId) return

    const container = scrollRef.current
    if (drag.dragging) {
      event.preventDefault()
      event.stopPropagation()
      container?.releasePointerCapture?.(event.pointerId)
      window.setTimeout(() => {
        dragRef.current.suppressClick = false
      }, 0)
    }

    drag.pointerId = null
    drag.dragging = false
  }

  const handleClickCapture = (event: MouseEvent<HTMLDivElement>) => {
    if (!dragRef.current.suppressClick) return
    event.preventDefault()
    event.stopPropagation()
  }

  return (
    <div className={clsx('w-full max-w-full', className)}>
      <div
        ref={scrollRef}
        className={clsx(
          'tool-result-media-carousel w-full max-w-full overflow-x-auto overflow-y-hidden pb-1 pt-1',
          '[-webkit-overflow-scrolling:touch] [overscroll-behavior-inline:contain] [scrollbar-color:var(--edge-control-inset)_var(--surface-control-inset)] [scrollbar-width:thin] [touch-action:pan-y]'
        )}
        aria-label={ariaLabel}
        onClickCapture={handleClickCapture}
        onPointerCancel={finishPointerDrag}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={finishPointerDrag}
      >
        <div className={railClassName}>
          {previews.map((preview, index) => {
            const label = renderLabel ? renderLabel(preview, index) : previewSourceLabel(preview)
            const visualPreview = isVisualPreview(preview)
            const windowedVideo = isWindowedVideoPreview(preview)

            return (
              <div
                key={`${preview.kind}:${preview.url}:${index}`}
                className={clsx(
                  'min-w-0 shrink-0',
                  windowedVideo && !isSingle ? 'w-[13rem] sm:w-[14rem]' : itemSizeClassName,
                  itemClassName,
                  isSingle && singleItemClassName
                )}
              >
                <div className={clsx(
                  'relative w-full overflow-hidden rounded-xl',
                  visualPreview
                    ? 'bg-transparent ring-0'
                    : windowedVideo
                      ? 'bg-transparent ring-0'
                      : 'bg-[var(--surface-control)] ring-1 ring-inset ring-[var(--edge-hairline)]',
                  !visualPreview && !windowedVideo && 'aspect-square',
                  isFeaturedSingle && !visualPreview && !windowedVideo && 'max-h-[26rem]'
                )}>
                  {renderPreviewCard(preview, index)}
                </div>
                {label ? (
                  <div
                    className={clsx(
                      windowedVideo
                        ? 'px-0.5 text-[10.5px] leading-4 text-ide-muted [overflow-wrap:anywhere]'
                        : 'mt-1 truncate px-0.5 text-center text-[9.5px] font-medium leading-3 text-[var(--on-surface-control-muted)]/78',
                      labelClassName
                    )}
                    title={windowedVideo ? preview.url : typeof label === 'string' ? label : undefined}
                  >
                    {label}
                  </div>
                ) : null}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
