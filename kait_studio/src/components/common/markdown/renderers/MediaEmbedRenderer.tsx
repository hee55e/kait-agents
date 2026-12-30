import clsx from 'clsx'
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Download,
  Eye,
  ExternalLink,
  Globe,
  FileText,
  Image as ImageIcon,
  ImageOff,
} from 'lucide-react'
import { type AnchorHTMLAttributes, type MouseEvent, type ReactNode, useCallback, useEffect, useRef, useState } from 'react'

import LinkPreview, { LinkPreviewCard } from '../../LinkPreview'
import { routeExternalLinkToBrowserViewport } from '../../browser/viewportBridge'
import useStore from '../../../../stores/useStore'
import { resolveMediaUrlForRender } from '../../../../utils/mediaUrl'
import { useTranslation } from '../../../../locales'
import {
  diagnoseMediaFailure,
  diagnoseMediaFailureFromError,
  type MediaFailureDiagnosis,
} from '../../../../services/mediaFailureDiagnosis'
import { useResolveChatViewportScopeForOpen } from '../../../chat/ChatRuntimeScopeContext'
import { applyViewportScopeState, type NormalizedViewportScope } from '../../../chat/core/viewportScope'
import { getFileNameFromPath, fileUrlToLocalPath, inferMediaType, isLocalFilesystemPath, shouldOpenInPreviewViewport } from '../../../viewport/slots/preview/utils'

import { readPreviewBinaryBlob } from '../../../viewport/services/fileBrowserRawApi'

interface YouTubeEmbedProps {
  videoId: string
  className?: string
}

type MediaSurfaceAction = 'external' | 'preview'

interface ImageCardProps {
  url: string
  className?: string
  fileName?: string
  mimeType?: string
  mediaClassName?: string
  surfaceClassName?: string
  alt?: string
  surfaceAction?: MediaSurfaceAction
  appearance?: 'default' | 'plain'
  onImageLoad?: (dimensions: { width: number; height: number }) => void

  filePath?: string
}

interface VideoCardProps {
  url: string
  className?: string
  fileName?: string
  mimeType?: string
  mediaClassName?: string
  surfaceClassName?: string
  /**
   * Still frame shown before playback.
   *
   * Mobile Chromium does not paint a first frame from `preload="metadata"`; it shows an empty
   * black box with the native controls until the user presses play. Desktop paints one, which is
   * why the same card looked fine there. The poster is what makes the card readable on a phone.
   */
  poster?: string
}

interface AudioCardProps {
  url: string
  className?: string
  fileName?: string
  mimeType?: string
}

interface DocumentCardProps {
  url: string
  className?: string
  fileName?: string
  mimeType?: string
}

interface ImageUrlCarouselProps {
  urls: string[]
  className?: string
}

interface MediaSourceLinkCardProps {
  url: string
  type: EmbeddedMediaPreviewType
  label?: string | null
  className?: string
  compact?: boolean
}

interface SourcesCarouselProps {
  urls: string[]
  className?: string
}

interface CitationStripProps {
  urls: string[]
  className?: string
}

interface ExternalViewportLinkProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> {
  href: string
  children: ReactNode
}

type EmbeddedMediaPreviewType = 'image' | 'video' | 'audio' | 'pdf' | 'document'

interface EmbeddedMediaPreviewDescriptor {
  mediaType: EmbeddedMediaPreviewType
  title: string
  initialState: Record<string, unknown>
}

interface MediaActionOverlayProps {
  onPreview?: () => void
  onDownload?: () => void
  originalUrl?: string
  className?: string
}

const MEDIA_SURFACE_FRAME_CLASS = 'block overflow-hidden rounded-[1.05rem] border border-ide-border/55 bg-ide-elevated/45 ring-1 ring-black/5'
const MEDIA_INLINE_SURFACE_CLASS = 'inline-block max-w-full align-top'
const MEDIA_CARD_SHADOW_CLASS = 'transition-shadow duration-200 shadow-[0_14px_28px_-18px_rgba(15,23,42,0.24),0_6px_14px_-12px_rgba(15,23,42,0.16)] hover:shadow-[0_20px_36px_-18px_rgba(15,23,42,0.3),0_10px_20px_-12px_rgba(15,23,42,0.18)]'
const MEDIA_VISUAL_FRAME_CLASS = 'transition-[border-color] duration-200 hover:border-ide-border/70'
const MEDIA_VISUAL_AMBIENT_CLASS = 'pointer-events-none absolute inset-x-[5%] inset-y-[7%] rounded-[1.3rem] bg-black/12 opacity-30 blur-[20px] transition-all duration-200 group-hover/media:opacity-42 group-hover/media:blur-[24px]'
const MEDIA_VISUAL_HALO_CLASS = 'pointer-events-none absolute inset-x-[11%] -bottom-3 h-6 rounded-full bg-[radial-gradient(ellipse_at_center,rgba(15,23,42,0.22)_0%,rgba(15,23,42,0.11)_40%,rgba(15,23,42,0.025)_72%,transparent_100%)] opacity-58 blur-[14px] transition-all duration-200 group-hover/media:inset-x-[8%] group-hover/media:-bottom-3.5 group-hover/media:opacity-78 group-hover/media:blur-[18px]'
const MEDIA_ACTION_BUTTON_CLASS = 'media-action-button pointer-events-auto inline-flex h-7 w-7 items-center justify-center rounded-full bg-black/35 text-white/90 shadow-[0_4px_12px_-4px_rgba(0,0,0,0.5)] backdrop-blur-sm transition-all duration-150 hover:bg-black/75 hover:text-white hover:scale-105 active:scale-95 focus-visible:bg-black/75 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent-primary)]'

export function ExternalViewportLink({ href, children, onClick, ...props }: ExternalViewportLinkProps) {
  const handleClick = useCallback((event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event)
    if (event.defaultPrevented) return
    routeExternalLinkToBrowserViewport(href, event)
  }, [href, onClick])

  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={handleClick}
      {...props}
    >
      {children}
    </a>
  )
}

export function resolveEmbeddedMediaPreview(
  url: string,
  {
    fileName,
    mimeType,
    explicitType,
    filePath,
  }: {
    fileName?: string
    mimeType?: string
    explicitType?: EmbeddedMediaPreviewType
    filePath?: string
  } = {}
): EmbeddedMediaPreviewDescriptor | null {
  const normalizedUrl = resolveMediaUrlForRender(url) || url
  const normalizedFilePath = typeof filePath === 'string' ? filePath.trim() : ''
  const shouldDeriveFileNameFromUrl = !/^data:|^blob:/i.test(normalizedUrl)
  const resolvedFileName = fileName || (normalizedFilePath ? getFileNameFromPath(normalizedFilePath) : null) || (shouldDeriveFileNameFromUrl ? getFileNameFromPath(normalizedUrl) : null) || 'Preview'
  const inferredType = inferMediaType({
    explicitType: explicitType || null,
    mimeType: mimeType || null,
    fileName: resolvedFileName,
  })

  if (
    !shouldOpenInPreviewViewport(inferredType)
    || (
      inferredType !== 'image'
      && inferredType !== 'video'
      && inferredType !== 'audio'
      && inferredType !== 'pdf'
      && inferredType !== 'document'
    )
  ) {
    return null
  }

  return {
    mediaType: inferredType,
    title: resolvedFileName,
    initialState: {
      filePath: normalizedFilePath || normalizedUrl,
      file_path: normalizedFilePath || normalizedUrl,
      url: normalizedUrl,
      mime_type: mimeType || undefined,
      media_type: inferredType,
    },
  }
}

export function openEmbeddedMediaPreview(
  descriptor: EmbeddedMediaPreviewDescriptor | null,
  viewportScope?: NormalizedViewportScope | null
): string | null {
  if (!descriptor) return null
  const store = useStore.getState() as {
    createViewportInstance?: (type: string, initialState?: Record<string, unknown>, title?: string | null) => string | null
    activateViewport?: (instanceId: string) => void
    viewportPanelOpen?: boolean
    toggleViewportPanel?: () => void
  }
  const scopedInitialState = applyViewportScopeState(descriptor.initialState, viewportScope ?? null)
  const instanceId = store.createViewportInstance?.('preview', scopedInitialState, descriptor.title) || null
  if (instanceId && typeof store.activateViewport === 'function') {
    store.activateViewport(instanceId)
  }
  if (!viewportScope && store.viewportPanelOpen === false && typeof store.toggleViewportPanel === 'function') {
    store.toggleViewportPanel()
  }
  return instanceId
}

export function useEmbeddedMediaPreviewOpener(): (descriptor: EmbeddedMediaPreviewDescriptor | null) => string | null {
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  return useCallback((descriptor) => {
    return openEmbeddedMediaPreview(descriptor, resolveViewportScopeForOpen())
  }, [resolveViewportScopeForOpen])
}

function inferDownloadExtensionFromUrl(url: string): string | null {
  const lowered = url.toLowerCase()
  if (lowered.startsWith('data:image/jpeg') || lowered.startsWith('data:image/jpg')) return 'jpg'
  if (lowered.startsWith('data:image/')) return 'png'
  if (lowered.startsWith('data:video/')) return 'mp4'
  if (lowered.startsWith('data:audio/')) return 'mp3'
  if (lowered.includes('/image-search/assets/')) return 'png'
  if (lowered.includes('/video-search/assets/')) return 'mp4'
  if (lowered.includes('/audio-search/assets/')) return 'mp3'
  return null
}

function hasDownloadExtension(fileName: string): boolean {
  return /\.[a-z0-9]{2,8}$/i.test(fileName.split('?')[0].split('#')[0])
}

function resolveEmbeddedDownloadName(url: string, fileName?: string): string {
  const fallbackName = /^data:/i.test(url) ? 'embedded-media' : (getFileNameFromPath(url) || 'download')
  const candidate = (fileName || fallbackName).trim() || fallbackName
  if (hasDownloadExtension(candidate)) return candidate
  const extension = inferDownloadExtensionFromUrl(url)
  return extension ? `${candidate}.${extension}` : candidate
}

export function downloadEmbeddedMedia(url: string, fileName?: string): void {
  if (typeof document === 'undefined') return
  const link = document.createElement('a')
  link.href = resolveMediaUrlForRender(url) || url
  link.download = resolveEmbeddedDownloadName(url, fileName)
  link.rel = 'noopener noreferrer'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
}

function isInternalMediaAssetUrl(value: string): boolean {
  try {
    const parsed = new URL(value, typeof window !== 'undefined' ? window.location.origin : 'http://kait.local')
    return parsed.pathname.startsWith('/api/') || parsed.pathname.startsWith('/files/')
  } catch {
    return value.startsWith('/api/') || value.startsWith('/files/')
  }
}

function resolveOriginalMediaLink(url: string): string | null {
  const resolved = resolveMediaUrlForRender(url) || url
  if (!/^https?:\/\//i.test(resolved)) return null
  if (isInternalMediaAssetUrl(resolved)) return null
  return resolved
}

function MediaActionOverlay({ onPreview, onDownload, originalUrl, className }: MediaActionOverlayProps) {
  if (!onPreview && !onDownload && !originalUrl) return null

  return (
    <span
      className={clsx(
        'media-action-overlay pointer-events-none absolute right-2 top-2 z-[2] flex max-w-[calc(100%-1rem)] flex-wrap items-center justify-end gap-1.5 opacity-0 group-hover/media:opacity-100 group-focus-within/media:opacity-100 transition-opacity duration-200',
        className
      )}
    >
      {onPreview && (
        <button
          type="button"
          aria-label="Open preview"
          title="Open preview"
          onClick={(event) => {
            event.preventDefault()
            event.stopPropagation()
            onPreview()
          }}
          className={MEDIA_ACTION_BUTTON_CLASS}
        >
          <Eye size={13} />
        </button>
      )}
      {onDownload && (
        <button
          type="button"
          aria-label="Download file"
          title="Download file"
          onClick={(event) => {
            event.preventDefault()
            event.stopPropagation()
            onDownload()
          }}
          className={MEDIA_ACTION_BUTTON_CLASS}
        >
          <Download size={13} />
        </button>
      )}
      {originalUrl && (
        <ExternalViewportLink
          href={originalUrl}
          aria-label="Open original"
          title="Open original"
          className={MEDIA_ACTION_BUTTON_CLASS}
          onClick={(event) => {
            event.stopPropagation()
          }}
        >
          <ExternalLink size={13} />
        </ExternalViewportLink>
      )}
    </span>
  )
}

export function YouTubeEmbed({ videoId, className }: YouTubeEmbedProps) {
  return (
    <span className={clsx('my-3 rounded-xl overflow-hidden block', className)}>
      <span className="relative block w-full" style={{ paddingBottom: '56.25%' }}>
        <iframe
          src={`https://www.youtube.com/embed/${videoId}`}
          title="YouTube video"
          allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
          allowFullScreen
          className="absolute inset-0 w-full h-full"
          loading="lazy"
        />
      </span>
    </span>
  )
}

export function ImageCard({
  url,
  className,
  fileName,
  mimeType,
  mediaClassName,
  surfaceClassName,
  alt,
  surfaceAction = 'preview',
  appearance = 'default',
  onImageLoad,
  filePath,
}: ImageCardProps) {
  const [error, setError] = useState(false)
  const [failure, setFailure] = useState<MediaFailureDiagnosis | null>(null)
  const [localObjectUrl, setLocalObjectUrl] = useState<string | null>(null)
  const objectUrlRef = useRef<string | null>(null)
  const { t } = useTranslation()
  const openPreview = useEmbeddedMediaPreviewOpener()
  const preview = resolveEmbeddedMediaPreview(url, {
    fileName,
    mimeType,
    explicitType: 'image',
    filePath,
  })

  const imageAlt = alt || fileName || 'Embedded image'
  const plain = appearance === 'plain'
  const outerClassName = clsx(plain ? 'block' : 'my-3 block', className)
  const originalUrl = resolveOriginalMediaLink(url)
  const handlePreviewOpen = preview ? () => openPreview(preview) : undefined
  const renderedImageUrl = filePath ? localObjectUrl : url

  useEffect(() => {
    let cancelled = false

    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = null
    }
    setLocalObjectUrl(null)
    setError(false)

    if (!filePath) return undefined

    void readPreviewBinaryBlob({ filePath, mediaSrc: null, noCache: true })
      .then((blob) => {
        if (cancelled) return
        const objectUrl = URL.createObjectURL(blob)
        objectUrlRef.current = objectUrl
        setLocalObjectUrl(objectUrl)
      })
      .catch((readError) => {
        if (cancelled) return
        setFailure(diagnoseMediaFailureFromError(readError))
        setError(true)
      })

    return () => {
      cancelled = true
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current)
        objectUrlRef.current = null
      }
    }
  }, [filePath, url])

  // A failed render says nothing about why, so ask once per URL and explain the
  // observed cause instead of leaving an unexplained broken icon.
  useEffect(() => {
    if (!error) {
      setFailure(null)
      return undefined
    }
    if (filePath) return undefined

    let cancelled = false
    void diagnoseMediaFailure(url).then((next) => {
      if (!cancelled) setFailure(next)
    })
    return () => {
      cancelled = true
    }
  }, [error, filePath, url])

  const failureReasonText = failure
    ? t(`mediaFailure.${failure.reason}`, failure.status ? { status: failure.status } : undefined)
    : t('mediaFailure.checking')

  if (filePath && !renderedImageUrl && !error) {
    return (
      <span className={outerClassName} data-markdown-image-card="true" data-markdown-image-loading="true">
        <span className={clsx('block h-36 w-full max-w-[320px] animate-pulse', MEDIA_SURFACE_FRAME_CLASS)} />
      </span>
    )
  }

  if (error && plain) {
    return (
      <span className={outerClassName} data-markdown-image-card="true" data-markdown-image-unavailable="true">
        <button
          type="button"
          onClick={handlePreviewOpen}
          aria-label={`Open preview for ${imageAlt}`}
          title={`Image unavailable — ${imageAlt}`}
          className={clsx('relative block w-full rounded-xl bg-ide-elevated/40 text-ide-muted', mediaClassName)}
          style={{ minHeight: '5rem', minWidth: '5rem' }}
        >
          <span aria-hidden="true" className="absolute inset-0 grid place-items-center"><ImageOff size={24} /></span>
          <span className="sr-only">Image unavailable</span>
          <span
            className="absolute inset-x-0 bottom-1 px-2 text-center text-[10px] leading-tight text-ide-muted"
            data-markdown-image-failure-reason={failure?.reason || 'pending'}
          >
            {failureReasonText}
          </span>
        </button>
      </span>
    )
  }

  if (error) {
    return (
      <span className={outerClassName} data-markdown-image-card="true">
        <span className={clsx('group/media relative block max-w-[320px] p-3', MEDIA_SURFACE_FRAME_CLASS, MEDIA_CARD_SHADOW_CLASS)}>
          <span className="flex items-start gap-2 pr-16 text-sm text-ide-text">
            <ExternalLink size={16} className="mt-0.5 shrink-0 text-ide-muted" />
            <span className="min-w-0">
              <span className="block font-medium">Image unavailable</span>
              <span className="mt-0.5 block truncate text-[11px] text-ide-muted">
                {fileName || imageAlt || 'Attachment reference could not be loaded'}
              </span>
              <span
                className="mt-0.5 block text-[11px] text-ide-warning"
                data-markdown-image-failure-reason={failure?.reason || 'pending'}
                title={failure?.detail || undefined}
              >
                {t('mediaFailure.reasonLabel')}: {failureReasonText}
              </span>
            </span>
          </span>
          <MediaActionOverlay
            onPreview={handlePreviewOpen}
            onDownload={() => downloadEmbeddedMedia(url, preview?.title || fileName)}
            originalUrl={originalUrl || undefined}
            className="right-3 top-3"
          />
        </span>
      </span>
    )
  }

  return (
    <span className={outerClassName} data-markdown-image-card="true">
      <span className={clsx('group/media relative', plain ? 'block max-w-full' : MEDIA_INLINE_SURFACE_CLASS, surfaceClassName)}>
        {!plain && <span aria-hidden="true" className={MEDIA_VISUAL_AMBIENT_CLASS} />}
        {!plain && <span aria-hidden="true" className={MEDIA_VISUAL_HALO_CLASS} />}
        <span className={plain ? 'relative block overflow-hidden' : clsx('relative z-[1]', MEDIA_SURFACE_FRAME_CLASS, MEDIA_VISUAL_FRAME_CLASS)}>
          {surfaceAction === 'preview' && handlePreviewOpen ? (
            <button
              type="button"
              onClick={handlePreviewOpen}
              className="block w-full cursor-zoom-in bg-transparent text-left"
              aria-label={`Open preview for ${imageAlt}`}
              title={preview?.title || imageAlt}
            >
              <img
                src={renderedImageUrl || url}
                alt={imageAlt}
                className={clsx('block h-auto max-w-full bg-transparent', mediaClassName)}
                loading="lazy"
                decoding="async"
                referrerPolicy="no-referrer"
                onLoad={(event) => onImageLoad?.({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
                onError={() => setError(true)}
              />
            </button>
          ) : (
            <ExternalViewportLink href={url} className="block bg-transparent">
              <img
                src={renderedImageUrl || url}
                alt={imageAlt}
                className={clsx('block h-auto max-w-full bg-transparent', mediaClassName)}
                loading="lazy"
                decoding="async"
                referrerPolicy="no-referrer"
                onLoad={(event) => onImageLoad?.({ width: event.currentTarget.naturalWidth, height: event.currentTarget.naturalHeight })}
                onError={() => setError(true)}
              />
            </ExternalViewportLink>
          )}
        </span>
        <MediaActionOverlay
          onPreview={handlePreviewOpen}
          onDownload={() => downloadEmbeddedMedia(renderedImageUrl || url, preview?.title || fileName)}
          originalUrl={originalUrl || undefined}
        />
      </span>
    </span>
  )
}

/**
 * Read a local media file through the authenticated file API.
 *
 * A `file://` subresource is rejected by any http(s) document, so inline
 * video/audio from a local path must be rendered from a blob URL instead.
 */
function useLocalMediaObjectUrl(localPath: string | null): string | null {
  const [objectUrl, setObjectUrl] = useState<string | null>(null)
  const objectUrlRef = useRef<string | null>(null)

  useEffect(() => {
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current)
      objectUrlRef.current = null
    }
    setObjectUrl(null)
    if (!localPath) return undefined

    let cancelled = false
    void readPreviewBinaryBlob({ filePath: localPath, mediaSrc: null, noCache: true })
      .then((blob) => {
        if (cancelled) return
        const nextUrl = URL.createObjectURL(blob)
        objectUrlRef.current = nextUrl
        setObjectUrl(nextUrl)
      })
      .catch(() => {
        if (!cancelled) setObjectUrl(null)
      })

    return () => {
      cancelled = true
      if (objectUrlRef.current) {
        URL.revokeObjectURL(objectUrlRef.current)
        objectUrlRef.current = null
      }
    }
  }, [localPath])

  return objectUrl
}

export function VideoCard({
  url,
  className,
  fileName,
  mimeType,
  mediaClassName,
  surfaceClassName,
  poster,
}: VideoCardProps) {
  const [error, setError] = useState(false)
  const openPreview = useEmbeddedMediaPreviewOpener()
  const preview = resolveEmbeddedMediaPreview(url, {
    fileName,
    mimeType,
    explicitType: 'video',
  })
  const localPath = isLocalFilesystemPath(url) ? fileUrlToLocalPath(url) || url : null
  const localObjectUrl = useLocalMediaObjectUrl(localPath)
  const videoSrc = localPath ? localObjectUrl : url

  if (error) {
    return (
      <ExternalViewportLink
        href={url}
        className="text-ide-accent hover:underline inline-flex items-center gap-1"
      >
        <ExternalLink size={12} />
        {url}
      </ExternalViewportLink>
    )
  }

  if (localPath && !videoSrc) {
    return (
      <span className={clsx('my-3 block', className)}>
        <span className={clsx('block h-36 w-full max-w-[320px] animate-pulse', MEDIA_SURFACE_FRAME_CLASS)} />
      </span>
    )
  }

  return (
    <span className={clsx('my-3 block', className)}>
      <span className={clsx('group/media relative', MEDIA_INLINE_SURFACE_CLASS, surfaceClassName)}>
        <span aria-hidden="true" className={MEDIA_VISUAL_AMBIENT_CLASS} />
        <span aria-hidden="true" className={MEDIA_VISUAL_HALO_CLASS} />
        <span className={clsx('relative z-[1]', MEDIA_SURFACE_FRAME_CLASS, MEDIA_VISUAL_FRAME_CLASS)}>
          <video
            src={videoSrc || undefined}
            poster={poster || undefined}
            controls
            preload="metadata"
            className={clsx('block max-w-full bg-black/[0.02]', mediaClassName)}
            onError={() => setError(true)}
          />
        </span>
        <MediaActionOverlay
          onPreview={preview ? () => openPreview(preview) : undefined}
          onDownload={() => downloadEmbeddedMedia(url, preview?.title || fileName)}
        />
      </span>
    </span>
  )
}

export function AudioCard({ url, className, fileName, mimeType }: AudioCardProps) {
  const [error, setError] = useState(false)
  const openPreview = useEmbeddedMediaPreviewOpener()
  const preview = resolveEmbeddedMediaPreview(url, {
    fileName,
    mimeType,
    explicitType: 'audio',
  })
  const localPath = isLocalFilesystemPath(url) ? fileUrlToLocalPath(url) || url : null
  const localObjectUrl = useLocalMediaObjectUrl(localPath)
  const audioSrc = localPath ? localObjectUrl : url

  if (error) {
    return (
      <ExternalViewportLink
        href={url}
        className="text-ide-accent hover:underline inline-flex items-center gap-1"
      >
        <ExternalLink size={12} />
        {url}
      </ExternalViewportLink>
    )
  }

  if (localPath && !audioSrc) {
    return (
      <span className={clsx('my-3 block', className)}>
        <span className={clsx('block h-12 w-full max-w-xl animate-pulse', MEDIA_SURFACE_FRAME_CLASS)} />
      </span>
    )
  }

  return (
    <span className={clsx('my-3 block', className)}>
      <span className={clsx('group/media relative block max-w-xl p-3', MEDIA_SURFACE_FRAME_CLASS, MEDIA_CARD_SHADOW_CLASS)}>
        <audio
          src={audioSrc || undefined}
          controls
          preload="metadata"
          className="w-full"
          onError={() => setError(true)}
        />
        <MediaActionOverlay
          onPreview={preview ? () => openPreview(preview) : undefined}
          onDownload={() => downloadEmbeddedMedia(url, preview?.title || fileName)}
          className="right-3 top-3"
        />
      </span>
    </span>
  )
}

export function DocumentCard({ url, className, fileName, mimeType }: DocumentCardProps) {
  const openPreview = useEmbeddedMediaPreviewOpener()
  const preview = resolveEmbeddedMediaPreview(url, {
    fileName,
    mimeType,
  })
  const label = preview?.title || fileName || getFileNameFromPath(url) || 'Document'
  const mediaLabel = preview?.mediaType === 'pdf' ? 'PDF' : 'Document'

  return (
    <span className={clsx('my-3 block', className)}>
      <span className={clsx('group/media relative block p-3', MEDIA_SURFACE_FRAME_CLASS, MEDIA_CARD_SHADOW_CLASS)}>
        <button
          type="button"
          onClick={() => openPreview(preview)}
          className="flex w-full items-center gap-3 pr-16 text-left"
        >
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl text-ide-accent">
            <FileText size={18} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm font-medium text-ide-text">{label}</span>
            <span className="mt-0.5 block text-[11px] uppercase tracking-[0.08em] text-ide-muted">{mediaLabel}</span>
          </span>
        </button>
        <MediaActionOverlay
          onPreview={preview ? () => openPreview(preview) : undefined}
          onDownload={() => downloadEmbeddedMedia(url, label)}
          className="right-3 top-3"
        />
      </span>
    </span>
  )
}

export function ImageUrlCarousel({ urls, className }: ImageUrlCarouselProps) {
  const [currentIndex, setCurrentIndex] = useState(0)
  const [loadErrors, setLoadErrors] = useState<Set<number>>(new Set())
  const openPreview = useEmbeddedMediaPreviewOpener()

  if (!urls || urls.length === 0) return null

  const total = urls.length
  const safeIndex = Math.min(currentIndex, total - 1)
  const currentUrl = urls[safeIndex]

  const goPrev = () => {
    setCurrentIndex((prev) => (prev === 0 ? total - 1 : prev - 1))
  }

  const goNext = () => {
    setCurrentIndex((prev) => (prev === total - 1 ? 0 : prev + 1))
  }

  const handleImageError = (index: number) => {
    setLoadErrors((prev) => {
      if (prev.has(index)) return prev
      const next = new Set(prev)
      next.add(index)
      return next
    })
  }

  return (
    <div className={clsx('my-3 rounded-2xl border border-ide-border/70 p-2', className)}>
      <div className={clsx('group/media relative bg-ide-bg', MEDIA_SURFACE_FRAME_CLASS, MEDIA_CARD_SHADOW_CLASS)}>
        {loadErrors.has(safeIndex) ? (
          <div className="flex min-h-[220px] items-center justify-center p-4">
            <ExternalViewportLink
              href={currentUrl}
              className="inline-flex items-center gap-1 text-sm text-ide-accent hover:underline"
            >
              <ExternalLink size={14} />
              Open image
            </ExternalViewportLink>
          </div>
        ) : (
          <ExternalViewportLink href={currentUrl} className="block">
            <img
              src={currentUrl}
              alt=""
              className="max-h-[440px] w-full object-contain bg-black/[0.03]"
              loading="lazy"
              onError={() => handleImageError(safeIndex)}
            />
          </ExternalViewportLink>
        )}

        <MediaActionOverlay
          onPreview={() => openPreview(resolveEmbeddedMediaPreview(currentUrl, { explicitType: 'image' }))}
          onDownload={() => downloadEmbeddedMedia(currentUrl)}
        />

        {total > 1 && (
          <>
            <button
              onClick={goPrev}
              className="absolute left-2 top-1/2 -translate-y-1/2 rounded-full border border-white/20 bg-black/45 p-1.5 text-white opacity-0 transition-opacity hover:bg-black/65 group-hover/media:opacity-100"
              aria-label="Previous image"
            >
              <ChevronLeft size={16} />
            </button>
            <button
              onClick={goNext}
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded-full border border-white/20 bg-black/45 p-1.5 text-white opacity-0 transition-opacity hover:bg-black/65 group-hover/media:opacity-100"
              aria-label="Next image"
            >
              <ChevronRight size={16} />
            </button>
            <div className="absolute bottom-2 right-2 rounded-full bg-black/55 px-2 py-0.5 text-[11px] text-white">
              {safeIndex + 1} / {total}
            </div>
          </>
        )}
      </div>

      {total > 1 && (
        <div className="mt-2 flex items-center justify-center gap-1.5">
          {urls.map((url, idx) => (
            <button
              key={`img-dot-${idx}-${url}`}
              onClick={() => setCurrentIndex(idx)}
              className={clsx(
                'h-2 rounded-full transition-all',
                idx === safeIndex
                  ? 'w-5 bg-ide-accent'
                  : 'w-2 bg-ide-border'
              )}
              aria-label={`Go to image ${idx + 1}`}
            />
          ))}
        </div>
      )}
    </div>
  )
}


function getCitationHost(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./i, '')
  } catch {
    return 'source'
  }
}

function getSourceFileName(url: string): string {
  if (/^data:/i.test(url)) return 'embedded media'
  try {
    const parsed = new URL(url, typeof window !== 'undefined' ? window.location.origin : 'http://kait.local')
    const name = decodeURIComponent(parsed.pathname.split('/').filter(Boolean).pop() || '')
    return name || getCitationHost(url)
  } catch {
    return getFileNameFromPath(url) || url
  }
}

function getMediaSourceLabel(type: EmbeddedMediaPreviewType): string {
  if (type === 'image') return 'Image source'
  if (type === 'video') return 'Video source'
  if (type === 'audio') return 'Audio source'
  if (type === 'pdf') return 'PDF source'
  return 'Document source'
}

function getMediaSourceIcon(type: EmbeddedMediaPreviewType): ReactNode {
  if (type === 'image') return <ImageIcon size={15} />
  return <FileText size={15} />
}

export function MediaSourceLinkCard({ url, type, label, className, compact = false }: MediaSourceLinkCardProps) {
  const openPreview = useEmbeddedMediaPreviewOpener()
  const [failedThumbnailUrl, setFailedThumbnailUrl] = useState<string | null>(null)
  const preview = resolveEmbeddedMediaPreview(url, { explicitType: type })
  const host = getCitationHost(url)
  const rawLabel = String(label || '').trim()
  const normalizedLabel = rawLabel.replace(/[:：]$/, '')
  const title = rawLabel
    && rawLabel !== url
    && !/^(?:url|uri|source|image\s*url|image\s*source|pdf|document|doc|file)$/i.test(normalizedLabel)
    ? rawLabel
    : getSourceFileName(url)
  const sourceLabel = getMediaSourceLabel(type)
  const canPreview = Boolean(preview)
  const handlePreview = canPreview ? () => openPreview(preview) : undefined
  const isDocumentLike = type === 'pdf' || type === 'document'

  // A reference inside prose must not become a multi-line card that strands
  // surrounding punctuation. Explicit ![alt](url) still owns the full image.
  if (type === 'image') {
    const thumbnailUrl = resolveMediaUrlForRender(url) || url
    const showThumbnail = failedThumbnailUrl !== thumbnailUrl

    return (
      <button
        type="button"
        onClick={handlePreview}
        className={clsx(
          'group/source inline-flex max-w-[min(100%,18rem)] items-center gap-1.5 rounded-md py-0.5 pl-0.5 pr-1.5 align-middle',
          'bg-[color-mix(in_srgb,var(--text-primary)_7%,transparent)] text-[0.85em] font-medium leading-tight text-ide-text',
          'cursor-zoom-in transition-colors hover:bg-[color-mix(in_srgb,var(--text-primary)_12%,transparent)]',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent-primary)]',
          className,
        )}
        data-markdown-media-source="true"
        data-media-type="image"
        data-media-presentation="inline-image"
        aria-label={`Open preview for ${title}`}
        title={`${title} · ${host} — Preview image`}
      >
        <span
          aria-hidden="true"
          className="inline-flex h-5 w-5 shrink-0 items-center justify-center overflow-hidden rounded-[3px] bg-ide-tertiary text-ide-muted"
        >
          {showThumbnail ? (
            <img
              src={thumbnailUrl}
              alt=""
              loading="lazy"
              decoding="async"
              referrerPolicy="no-referrer"
              className="block h-full w-full object-cover"
              onError={() => setFailedThumbnailUrl(thumbnailUrl)}
            />
          ) : <ImageIcon size={14} />}
        </span>
        <span className="min-w-0 truncate">{title}</span>
      </button>
    )
  }

  return (
    <span
      className={clsx(
        'group/source relative my-2 inline-flex max-w-full overflow-hidden rounded-[1rem] align-top text-xs text-ide-text',
        'bg-[linear-gradient(145deg,color-mix(in_oklab,var(--bg-elevated)_70%,transparent),color-mix(in_oklab,var(--bg-tertiary)_34%,transparent))]',
        'shadow-[inset_0_1px_0_rgba(255,255,255,0.055),0_18px_34px_-30px_rgba(0,0,0,0.62)]',
        'transition-[background,box-shadow,transform] duration-180 hover:-translate-y-px hover:shadow-[inset_0_1px_0_rgba(255,255,255,0.075),0_22px_40px_-30px_rgba(0,0,0,0.72)]',
        compact ? 'min-w-[13.5rem]' : 'min-w-[16rem]',
        className
      )}
      data-markdown-media-source="true"
      data-media-type={type}
    >
      <span
        aria-hidden="true"
        className={clsx(
          'absolute inset-y-2 left-0 w-[3px] rounded-r-full',
          isDocumentLike ? '' : ''
        )}
      />
      <span aria-hidden="true" className="pointer-events-none absolute inset-x-3 top-0 h-px bg-white/[0.055]" />
      <ExternalViewportLink
        href={url}
        className={clsx(
          'flex min-w-0 flex-1 items-center gap-2.5 text-left text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent-primary)]',
          compact ? 'py-2 pl-3.5 pr-2' : 'py-2.5 pl-4 pr-2.5'
        )}
        aria-label={`Open source ${title}`}
        title={url}
      >
        <span className={clsx(
          'relative flex shrink-0 items-center justify-center overflow-hidden rounded-[0.72rem] text-ide-accent',
          'bg-[linear-gradient(160deg,color-mix(in_oklab,var(--bg-primary)_18%,transparent),color-mix(in_oklab,var(--accent-primary)_10%,transparent))] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]',
          compact ? 'h-7 w-7' : 'h-8 w-8'
        )}>
          {getMediaSourceIcon(type)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-medium leading-tight tracking-[-0.01em] text-ide-text group-hover/source:text-ide-accent">{title}</span>
          <span className="mt-1 flex min-w-0 items-center gap-1.5 text-[10px] leading-tight text-ide-muted">
            <span className="shrink-0 font-medium uppercase tracking-[0.11em]">{sourceLabel}</span>
            <span aria-hidden="true" className="h-1 w-1 shrink-0 rounded-full" />
            <span className="truncate">{host}</span>
          </span>
        </span>
      </ExternalViewportLink>
      <span className={clsx('flex shrink-0 items-center gap-1.5', compact ? 'py-2 pr-2' : 'py-2.5 pr-2.5')}>
        {canPreview && (
          <button
            type="button"
            onClick={handlePreview}
            className="inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-medium text-ide-muted transition-colors hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent-primary)]"
            aria-label={`Open preview for ${title}`}
            title="Preview"
          >
            <Eye size={12} />
            <span className="hidden sm:inline">Preview</span>
          </button>
        )}
        <ExternalViewportLink
          href={url}
          className="inline-flex h-7 items-center gap-1 rounded-full px-2 text-[11px] font-medium transition-colors hover:text-ide-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color:var(--accent-primary)]"
          aria-label={`Open source ${title}`}
          title="Open source"
        >
          <span className="hidden sm:inline">Open</span>
          <ExternalLink size={12} />
        </ExternalViewportLink>
      </span>
    </span>
  )
}

export function CitationStrip({ urls, className }: CitationStripProps) {
  const uniqueUrls = Array.from(new Set((urls || []).filter(Boolean)))
  if (uniqueUrls.length === 0) return null

  return (
    <span
      role="group"
      aria-label="Referenced sources"
      className={clsx(
        'my-2 flex max-w-full items-center gap-1.5 overflow-x-auto py-1',
        'scrollbar-thin scrollbar-thumb-ide-border scrollbar-track-transparent',
        className
      )}
    >
      <span className="mr-0.5 inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-1 text-[11px] font-medium text-ide-muted ring-1">
        <Globe size={12} />
        Sources
      </span>
      {uniqueUrls.map((url, index) => (
        <LinkPreview
          key={`citation-${index}-${url}`}
          url={url}
          className="shrink-0 max-w-[12rem] truncate whitespace-nowrap text-[12px] leading-[1.35]"
          aria-label={`Source ${index + 1}: ${getCitationHost(url)}`}
        >
          {getCitationHost(url)}
        </LinkPreview>
      ))}
    </span>
  )
}

export function SourcesCarousel({ urls, className }: SourcesCarouselProps) {
  const [expanded, setExpanded] = useState(false)

  if (!urls || urls.length === 0) return null

  return (
    <div className={clsx('mt-4 pt-3 border-t border-ide-border/50', className)}>
      <button
        onClick={() => setExpanded(!expanded)}
        className="flex items-center gap-2 text-xs text-ide-muted hover:text-ide-text transition-colors"
      >
        <ExternalLink size={12} />
        <span>{urls.length} sources</span>
        {expanded ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
      </button>

      {expanded && (
        <div className="mt-3 flex gap-3 overflow-x-auto pb-2 scrollbar-thin scrollbar-thumb-ide-border scrollbar-track-transparent">
          {urls.map((url, idx) => (
            <LinkPreviewCard
              key={`source-${idx}`}
              url={url}
              compact={true}
              className="flex-shrink-0 w-64"
            />
          ))}
        </div>
      )}
    </div>
  )
}
