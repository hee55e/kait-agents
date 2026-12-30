import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
  type PointerEvent,
  type ReactNode,
  type SyntheticEvent,
  type WheelEvent,
} from 'react'
import { FileAudio, Upload } from 'lucide-react'

import OfficeDocumentPreview from './OfficeDocumentPreview'
import type { MediaType, PreviewCropPreset, PreviewDisplayMode } from './types'
import type { PreviewMediaOffset } from './usePreviewViewportEdits'
import { formatTime } from './utils'
import { isOfficePreviewFile, isOfficePreviewMimeType } from './officePreview'
import { diagnoseMediaFailure, type MediaFailureDiagnosis } from '../../../../services/mediaFailureDiagnosis'
import { useTranslation } from '../../../../locales'

interface PreviewCanvasProps {
  cropPreset: PreviewCropPreset
  displayMode: PreviewDisplayMode
  flipX: boolean
  flipY: boolean
  mediaType: MediaType
  mediaSrc: string | null
  fileName: string
  filePath: string | null
  mimeType: string | null
  mediaOffset: PreviewMediaOffset
  zoom: number
  rotation: number
  muted: boolean
  currentTime: number
  resolvedDuration?: number
  reloadVersion: number
  mediaRef: MutableRefObject<HTMLVideoElement | HTMLAudioElement | null>
  textBody: ReactNode
  textLoading: boolean
  mediaLoading: boolean
  hasTextContent: boolean
  onChooseFileClick: () => void
  onMediaOffsetCommit: (offset: PreviewMediaOffset) => void
  onMediaWheel: (event: WheelEvent<HTMLDivElement>) => void
}

type DragMode = 'media' | null
type Size = { width: number; height: number }

function resolveCropAspectRatio(cropPreset: PreviewCropPreset): number | null {
  switch (cropPreset) {
    case 'square':
      return 1
    case 'portrait':
      return 4 / 5
    case 'landscape':
      return 16 / 9
    default:
      return null
  }
}

function fitWithin(container: Size, natural: Size): Size {
  if (container.width <= 0 || container.height <= 0 || natural.width <= 0 || natural.height <= 0) {
    return natural
  }
  const scale = Math.min(container.width / natural.width, container.height / natural.height)
  return {
    width: Math.max(1, natural.width * scale),
    height: Math.max(1, natural.height * scale),
  }
}

function fillWithin(container: Size, natural: Size): Size {
  if (container.width <= 0 || container.height <= 0 || natural.width <= 0 || natural.height <= 0) {
    return natural
  }
  const scale = Math.max(container.width / natural.width, container.height / natural.height)
  return {
    width: Math.max(1, natural.width * scale),
    height: Math.max(1, natural.height * scale),
  }
}

function PreviewCanvas({
  cropPreset,
  displayMode,
  flipX,
  flipY,
  mediaType,
  mediaSrc,
  fileName,
  filePath,
  mimeType,
  mediaOffset,
  zoom,
  rotation,
  muted,
  currentTime,
  resolvedDuration,
  reloadVersion,
  mediaRef,
  textBody,
  textLoading,
  mediaLoading,
  hasTextContent,
  onChooseFileClick,
  onMediaOffsetCommit,
  onMediaWheel,
}: PreviewCanvasProps) {
  const { t } = useTranslation()
  const isOfficeDocument =
    mediaType === 'document' &&
    (isOfficePreviewMimeType(mimeType) || isOfficePreviewFile(fileName) || isOfficePreviewFile(filePath) || isOfficePreviewFile(mediaSrc))
  const shouldRenderText =
    (mediaType === 'markdown' || mediaType === 'text' || mediaType === 'document') &&
    !isOfficeDocument &&
    (!mediaSrc || hasTextContent || textLoading)

  const [naturalSize, setNaturalSize] = useState<Size | null>(null)
  const [viewportSize, setViewportSize] = useState<Size>({ width: 0, height: 0 })
  const [dragOffset, setDragOffset] = useState<PreviewMediaOffset | null>(null)
  const [imageFailure, setImageFailure] = useState<MediaFailureDiagnosis | null>(null)
  const dragOffsetRef = useRef<PreviewMediaOffset | null>(null)
  const scrollContainerRef = useRef<HTMLDivElement | null>(null)
  const dragModeRef = useRef<DragMode>(null)
  const dragOriginRef = useRef({
    x: 0,
    y: 0,
    offsetX: 0,
    offsetY: 0,
  })

  useEffect(() => {
    const target = scrollContainerRef.current
    if (!target || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      if (!entry) return
      const { width, height } = entry.contentRect
      setViewportSize({ width, height })
    })
    observer.observe(target)
    return () => observer.disconnect()
  }, [mediaSrc, cropPreset, displayMode])

  const cropAspectRatio = resolveCropAspectRatio(cropPreset)
  const cropActive = Boolean(cropAspectRatio && (mediaType === 'image' || mediaType === 'video'))
  const natural = naturalSize || { width: 1200, height: 800 }
  const fitSize = fitWithin(viewportSize, natural)
  const fillSize = fillWithin(viewportSize, natural)

  const renderedSize = useMemo(() => {
    const zoomFactor = zoom / 100
    if (displayMode === 'pixel') {
      return {
        width: Math.max(1, natural.width * zoomFactor),
        height: Math.max(1, natural.height * zoomFactor),
      }
    }
    if (displayMode === 'fill') {
      return {
        width: Math.max(1, fillSize.width * zoomFactor),
        height: Math.max(1, fillSize.height * zoomFactor),
      }
    }
    return {
      width: Math.max(1, fitSize.width * zoomFactor),
      height: Math.max(1, fitSize.height * zoomFactor),
    }
  }, [displayMode, fillSize.height, fillSize.width, fitSize.height, fitSize.width, natural.height, natural.width, zoom])

  const activeMediaOffset = dragOffset || mediaOffset
  const canDragMedia = mediaType === 'image'

  const baseTransform = useMemo(() => {
    const scaleX = flipX ? -1 : 1
    const scaleY = flipY ? -1 : 1
    return `rotate(${rotation}deg) scaleX(${scaleX}) scaleY(${scaleY})`
  }, [flipX, flipY, rotation])

  const cropFrameStyle = useMemo(() => {
    if (!cropActive) return null
    const availableWidth = viewportSize.width > 0 ? viewportSize.width : 920
    const width = Math.min(availableWidth * 0.74, 920)
    return {
      width: `${Math.max(280, Math.round(width))}px`,
      aspectRatio: String(cropAspectRatio || 1),
    }
  }, [cropActive, cropAspectRatio, viewportSize.width])

  const cropMediaStyle = useMemo(() => ({
    transform: `${baseTransform} scale(${zoom / 100})`,
    transformOrigin: 'center center',
    transition: 'transform 0.18s ease, object-position 0.12s ease',
    width: '100%',
    height: '100%',
    maxWidth: 'none',
    objectFit: 'cover' as const,
    objectPosition: `calc(50% + ${activeMediaOffset.x}px) calc(50% + ${activeMediaOffset.y}px)`,
  }), [activeMediaOffset.x, activeMediaOffset.y, baseTransform, zoom])

  const mediaStyle = useMemo(() => ({
    transform: `translate(${activeMediaOffset.x}px, ${activeMediaOffset.y}px) ${baseTransform}`,
    transformOrigin: 'center center',
    transition: dragOffset ? 'none' : 'transform 0.18s ease',
    width: `${Math.round(renderedSize.width)}px`,
    height: `${Math.round(renderedSize.height)}px`,
    maxWidth: 'none',
    objectFit: displayMode === 'fill' ? 'cover' as const : 'contain' as const,
    imageRendering: mediaType === 'image' && displayMode === 'pixel' ? 'pixelated' as const : 'auto' as const,
  }), [activeMediaOffset.x, activeMediaOffset.y, baseTransform, displayMode, dragOffset, mediaType, renderedSize.height, renderedSize.width])

  const beginMediaDrag = useCallback((event: PointerEvent<HTMLDivElement>) => {
    if (!canDragMedia || event.button !== 0) return
    event.preventDefault()
    event.stopPropagation()
    dragModeRef.current = 'media'
    dragOriginRef.current = {
      x: event.clientX,
      y: event.clientY,
      offsetX: mediaOffset.x,
      offsetY: mediaOffset.y,
    }
    dragOffsetRef.current = mediaOffset
    setDragOffset(mediaOffset)
    event.currentTarget.setPointerCapture(event.pointerId)
  }, [canDragMedia, mediaOffset])

  const moveMediaDrag = useCallback((event: PointerEvent<HTMLDivElement>) => {
    if (dragModeRef.current !== 'media') return
    event.preventDefault()
    event.stopPropagation()
    const nextOffset = {
      x: dragOriginRef.current.offsetX + (event.clientX - dragOriginRef.current.x),
      y: dragOriginRef.current.offsetY + (event.clientY - dragOriginRef.current.y),
    }
    dragOffsetRef.current = nextOffset
    setDragOffset(nextOffset)
  }, [])

  const finishPointerDrag = useCallback((event?: PointerEvent<HTMLDivElement>) => {
    if (dragModeRef.current !== 'media') return
    if (event) {
      event.preventDefault()
      event.stopPropagation()
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId)
      }
    }
    const committedOffset = dragOffsetRef.current
    dragModeRef.current = null
    dragOffsetRef.current = null
    setDragOffset(null)
    if (committedOffset) onMediaOffsetCommit(committedOffset)
  }, [onMediaOffsetCommit])

  const handleImageLoad = useCallback((event: SyntheticEvent<HTMLImageElement>) => {
    const target = event.currentTarget
    if (target.naturalWidth > 0 && target.naturalHeight > 0) {
      setNaturalSize({ width: target.naturalWidth, height: target.naturalHeight })
    }
  }, [])

  // A new source or an explicit reload is a fresh attempt, so a previous
  // failure must not keep masking the media that may now load fine.
  useEffect(() => {
    setImageFailure(null)
  }, [mediaSrc, reloadVersion])

  const handleImageError = useCallback(() => {
    if (!mediaSrc) return
    void diagnoseMediaFailure(mediaSrc).then(setImageFailure)
  }, [mediaSrc])

  const imageFailureReasonText = imageFailure
    ? t(`mediaFailure.${imageFailure.reason}`, imageFailure.status ? { status: imageFailure.status } : undefined)
    : ''

  const handleVideoMetadata = useCallback((event: SyntheticEvent<HTMLVideoElement>) => {
    const target = event.currentTarget
    if (target.videoWidth > 0 && target.videoHeight > 0) {
      setNaturalSize({ width: target.videoWidth, height: target.videoHeight })
    }
  }, [])

  if (shouldRenderText) return <>{textBody}</>

  if (isOfficeDocument) {
    return (
      <OfficeDocumentPreview
        fileName={fileName}
        filePath={filePath}
        mediaSrc={mediaSrc}
        reloadVersion={reloadVersion}
      />
    )
  }

  if (!mediaSrc && mediaLoading) {
    return (
      <div className="w-full max-w-2xl px-4" data-preview-media-loading="true">
        <span className="block h-48 w-full animate-pulse rounded-[22px] border" />
      </div>
    )
  }

  if (!mediaSrc) {
    return (
      <div className="w-full max-w-2xl px-4">
        <button
          type="button"
          onClick={onChooseFileClick}
          className="preview-empty-dropzone w-full rounded-[22px] border px-6 py-10 text-center transition-colors"
        >
          <span className="preview-empty-dropzone__icon mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-2xl">
            <Upload className="h-7 w-7 text-ide-accent" />
          </span>
          <h3 className="mb-1 text-base font-semibold text-ide-text">{t('viewport.previewCanvas.emptyTitle')}</h3>
          <p className="text-sm text-ide-muted">{t('viewport.previewCanvas.emptyDescription')}</p>
          <p className="mt-2 text-xs">{t('viewport.previewCanvas.supportedFormats')}</p>
        </button>
      </div>
    )
  }

  if (mediaType === 'image' && imageFailure) {
    return (
      <div className="flex h-full w-full items-center justify-center p-6">
        <div
          className="w-full max-w-md rounded-[22px] border px-6 py-8 text-center"
          data-preview-media-unavailable="true"
          data-preview-media-failure-reason={imageFailure.reason}
          style={{
            borderColor: 'var(--viewport-divider)',
            backgroundColor: 'var(--viewport-surface)',
          }}
        >
          <p className="text-sm font-semibold text-ide-text">{t('mediaFailure.heading')}</p>
          <p className="mt-2 text-xs text-ide-muted">
            {t('mediaFailure.reasonLabel')}: {imageFailureReasonText}
          </p>
          <p className="mt-1 break-all text-[11px] text-ide-muted">{fileName}</p>
        </div>
      </div>
    )
  }

  if (mediaType === 'image' || mediaType === 'video') {
    return (
      <div
        ref={scrollContainerRef}
        className="flex h-full min-h-0 w-full overflow-auto"
        onWheel={onMediaWheel}
      >
        <div className="flex min-h-full min-w-full items-center justify-center p-2">
          <div
            className={cropActive ? 'overflow-hidden rounded-2xl border' : undefined}
            onPointerDown={beginMediaDrag}
            onPointerMove={moveMediaDrag}
            onPointerUp={finishPointerDrag}
            onPointerCancel={finishPointerDrag}
            style={{
              ...(cropActive ? (cropFrameStyle || {}) : {}),
              borderColor: cropActive ? 'var(--viewport-divider)' : undefined,
              backgroundColor: cropActive ? 'var(--viewport-surface)' : undefined,
              cursor: canDragMedia ? (dragOffset ? 'grabbing' : 'grab') : 'default',
              touchAction: canDragMedia ? 'none' : undefined,
            }}
          >
            {mediaType === 'image' ? (
              <img
                key={`${mediaSrc}:${reloadVersion}:${displayMode}:${cropPreset}`}
                src={mediaSrc}
                alt={fileName}
                style={cropActive ? cropMediaStyle : mediaStyle}
                className={cropActive || displayMode === 'fill' ? 'block h-full' : 'block'}
                // A preview viewport shows exactly one media item, so lazy loading buys nothing.
                // It actively breaks the common case: the image mounts while the viewport is still
                // hidden (newly created / not yet activated), Chromium defers the fetch, and the
                // deferral is never re-evaluated once the viewport becomes visible. The result is a
                // permanently blank preview with no error and `naturalWidth === 0`.
                loading="eager"
                draggable={false}
                onLoad={handleImageLoad}
                onError={handleImageError}
              />
            ) : (
              <video
                key={`${mediaSrc}:${reloadVersion}:${displayMode}:${cropPreset}`}
                ref={(node) => { mediaRef.current = node }}
                src={mediaSrc}
                style={cropActive ? cropMediaStyle : mediaStyle}
                className={cropActive || displayMode === 'fill' ? 'block h-full' : 'block'}
                controls
                muted={muted}
                preload="metadata"
                onLoadedMetadata={handleVideoMetadata}
              />
            )}
          </div>
        </div>
      </div>
    )
  }

  if (mediaType === 'audio') {
    return (
      <div className="text-center">
        <div className="mb-4 flex h-32 w-32 items-center justify-center rounded-full bg-gradient-to-br from-blue-500 to-purple-600">
          <FileAudio className="h-16 w-16 text-white" />
        </div>
        <audio
          key={`${mediaSrc}:${reloadVersion}`}
          ref={(node) => { mediaRef.current = node }}
          src={mediaSrc}
          muted={muted}
          controls
          preload="metadata"
        />
        <div className="mt-2 text-ide-text">{fileName}</div>
        {resolvedDuration && <div className="mt-1 text-sm text-ide-muted">{formatTime(currentTime)} / {formatTime(resolvedDuration)}</div>}
      </div>
    )
  }

  return (
    <iframe
      key={`${mediaSrc}:${reloadVersion}`}
      src={mediaSrc}
      title={fileName}
      className="h-full w-full"
      style={{ backgroundColor: 'var(--viewport-surface)', borderColor: 'var(--viewport-divider)' }}
      loading="lazy"
    />
  )
}

export default PreviewCanvas
