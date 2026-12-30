import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import clsx from 'clsx'
import { AudioLines, Image as ImageIcon, Loader2, Video } from 'lucide-react'
import { resolveMediaUrlForRender } from '../../utils/mediaUrl'
import { GALLERY_RESPONSIVE_PREVIEW_WIDTHS, GALLERY_CARD_PREVIEW_SIZES, buildGalleryPreviewSrcSet } from './galleryPreview'

// Thumbnail request/retry timers and visible-video playback live with the media,
// not with the modal's listing, scope, or asset mutation lifecycle.
const GALLERY_THUMB_STALL_MS = 8000

const GALLERY_THUMB_PROBE_WINDOW_KEY = '__kait_gallery_thumb_probe__'

const GALLERY_THUMB_PROBE_DEBUG_STORAGE_KEY = 'kait_gallery_thumb_probe_debug'

function withGalleryThumbRetryNonce(src: string, retryNonce: number): string {
  if (!src || retryNonce <= 0) return src
  if (src.startsWith('data:') || src.startsWith('blob:')) return src

  try {
    const base = typeof window !== 'undefined' ? window.location.origin : 'http://localhost'
    const url = new URL(src, base)
    url.searchParams.set('__kait_thumb_retry', String(retryNonce))
    if (/^https?:\/\//i.test(src)) {
      return url.toString()
    }
    return `${url.pathname}${url.search}${url.hash}`
  } catch {
    return `${src}${src.includes('?') ? '&' : '?'}__kait_thumb_retry=${retryNonce}`
  }
}

type GalleryThumbProbePhase = 'request_start' | 'load_success' | 'load_error' | 'load_stall'

type GalleryThumbProbeEvent = {
  phase: GalleryThumbProbePhase
  itemId: string
  mediaType: string
  src: string
  ts: string
  elapsedMs?: number
  priority: boolean
  isFeatured: boolean
}

function isGalleryThumbProbeVerboseEnabled(): boolean {
  if (typeof window === 'undefined') return false

  try {
    return window.localStorage.getItem(GALLERY_THUMB_PROBE_DEBUG_STORAGE_KEY) === '1'
  } catch {
    return false
  }
}

function pushGalleryThumbProbe(event: GalleryThumbProbeEvent): void {
  if (typeof window === 'undefined') return

  const verboseProbe = isGalleryThumbProbeVerboseEnabled()
  const shouldPersistProbe = verboseProbe || event.phase === 'load_error' || event.phase === 'load_stall'

  if (shouldPersistProbe) {
    const probeHost = window as Window & typeof globalThis & {
      [key: string]: {
        events: GalleryThumbProbeEvent[]
        latestById: Record<string, GalleryThumbProbeEvent>
      } | undefined
    }

    const store = probeHost[GALLERY_THUMB_PROBE_WINDOW_KEY] || {
      events: [],
      latestById: {},
    }
    store.events.push(event)
    if (store.events.length > 500) {
      store.events.splice(0, store.events.length - 500)
    }
    store.latestById[event.itemId] = event
    probeHost[GALLERY_THUMB_PROBE_WINDOW_KEY] = store
  }

  if (event.phase === 'load_error' || event.phase === 'load_stall') {
    console.warn('[GalleryThumbProbe]', event.phase, event)
    return
  }

  if (verboseProbe) {
    console.debug('[GalleryThumbProbe]', event.phase, event)
  }
}

const GalleryMediaThumb = React.memo(function GalleryMediaThumb({
  item,
  isFeatured = false,
  priority = false,
  forceCover = false,
  autoPlayVideoPreview = false,
  eagerLoad = false,
  previewSizes,
  previewWidths = GALLERY_RESPONSIVE_PREVIEW_WIDTHS,
  fallbackAlt = 'Gallery item',
  waveformLabel = 'Waveform',
}: {
  item: any
  isFeatured?: boolean
  priority?: boolean
  forceCover?: boolean
  autoPlayVideoPreview?: boolean
  eagerLoad?: boolean
  previewSizes?: string
  previewWidths?: readonly number[]
  fallbackAlt?: string
  waveformLabel?: string
}) {
  const thumbnailSrc = useMemo(
    () => resolveMediaUrlForRender(item.thumbnail_url || item.url),
    [item.thumbnail_url, item.url]
  )
  const fullSrc = useMemo(() => resolveMediaUrlForRender(item.url), [item.url])
  const imageSrc = thumbnailSrc || fullSrc
  const isVideo = item.media_type === 'video'
  const isAudio = item.media_type === 'audio'
  const shouldCoverMedia = isFeatured || forceCover
  const shouldEagerLoad = priority || eagerLoad
  const probeItemId = String(item.id || imageSrc || 'unknown')
  const imageRef = useRef<HTMLImageElement | null>(null)
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const thumbProbeStartedAtRef = useRef<number | null>(null)
  const thumbProbeTimerRef = useRef<number | null>(null)
  const thumbRetryAttemptRef = useRef(0)
  const [thumbRetryNonce, setThumbRetryNonce] = useState(0)
  const requestImageSrc = useMemo(() => (
    imageSrc ? withGalleryThumbRetryNonce(imageSrc, thumbRetryNonce) : undefined
  ), [imageSrc, thumbRetryNonce])
  const responsivePreviewSrcSet = useMemo(
    () => buildGalleryPreviewSrcSet(requestImageSrc, previewWidths),
    [previewWidths, requestImageSrc]
  )
  const responsivePreviewSizes = previewSizes || GALLERY_CARD_PREVIEW_SIZES
  const [imageReady, setImageReady] = useState(() => isVideo)
  const [thumbProbeState, setThumbProbeState] = useState<GalleryThumbProbePhase | 'idle'>(() => (isVideo ? 'load_success' : 'idle'))
  const thumbProbeStateRef = useRef<GalleryThumbProbePhase | 'idle'>(isVideo ? 'load_success' : 'idle')
  const resolvedRequestImageSrcRef = useRef<string | null>(null)
  const verboseThumbProbe = useMemo(() => isGalleryThumbProbeVerboseEnabled(), [])

  const clearThumbProbeTimer = useCallback(() => {
    if (thumbProbeTimerRef.current === null || typeof window === 'undefined') return
    window.clearTimeout(thumbProbeTimerRef.current)
    thumbProbeTimerRef.current = null
  }, [])

  const commitThumbProbeState = useCallback((phase: GalleryThumbProbePhase | 'idle', force = false) => {
    const shouldCommit = force || phase === 'idle' || phase === 'load_error' || phase === 'load_stall' || verboseThumbProbe
    if (!shouldCommit || thumbProbeStateRef.current === phase) return
    thumbProbeStateRef.current = phase
    setThumbProbeState(phase)
  }, [verboseThumbProbe])

  const emitThumbProbe = useCallback((phase: GalleryThumbProbePhase) => {
    if (!requestImageSrc) return
    const startedAt = thumbProbeStartedAtRef.current
    const elapsedMs = typeof startedAt === 'number' ? Math.max(0, Math.round(performance.now() - startedAt)) : undefined
    commitThumbProbeState(phase)
    pushGalleryThumbProbe({
      phase,
      itemId: probeItemId,
      mediaType: String(item.media_type || 'unknown'),
      src: requestImageSrc,
      ts: new Date().toISOString(),
      elapsedMs,
      priority,
      isFeatured,
    })
  }, [commitThumbProbeState, isFeatured, item.media_type, priority, probeItemId, requestImageSrc])

  const settleImage = useCallback((phase: GalleryThumbProbePhase) => {
    if (!requestImageSrc) return
    if (resolvedRequestImageSrcRef.current === requestImageSrc) return
    resolvedRequestImageSrcRef.current = requestImageSrc
    clearThumbProbeTimer()
    setImageReady((prev) => (prev ? prev : true))
    emitThumbProbe(phase)
  }, [clearThumbProbeTimer, emitThumbProbe, requestImageSrc])

  const syncCompletedImage = useCallback(() => {
    const image = imageRef.current
    if (!requestImageSrc || !image || !image.complete) return false
    settleImage(image.naturalWidth > 0 ? 'load_success' : 'load_error')
    return true
  }, [requestImageSrc, settleImage])

  useEffect(() => {
    thumbRetryAttemptRef.current = 0
    setThumbRetryNonce(0)
  }, [imageSrc])

  useLayoutEffect(() => {
    resolvedRequestImageSrcRef.current = null
    if (isVideo) {
      setImageReady(true)
      return
    }
    if (!requestImageSrc) {
      setImageReady(false)
      return
    }
    setImageReady(false)
  }, [isVideo, requestImageSrc])

  useEffect(() => {
    if (isVideo) {
      clearThumbProbeTimer()
      thumbProbeStartedAtRef.current = null
      commitThumbProbeState('load_success', true)
      return
    }
    if (!requestImageSrc || typeof window === 'undefined') {
      clearThumbProbeTimer()
      thumbProbeStartedAtRef.current = null
      commitThumbProbeState('idle', true)
      return
    }

    clearThumbProbeTimer()
    thumbProbeStartedAtRef.current = performance.now()
    commitThumbProbeState(verboseThumbProbe ? 'request_start' : 'idle', true)
    pushGalleryThumbProbe({
      phase: 'request_start',
      itemId: probeItemId,
      mediaType: String(item.media_type || 'unknown'),
      src: requestImageSrc,
      ts: new Date().toISOString(),
      priority,
      isFeatured,
    })

    if (syncCompletedImage()) {
      return
    }

    thumbProbeTimerRef.current = window.setTimeout(() => {
      emitThumbProbe('load_stall')
      if (thumbRetryAttemptRef.current >= 1) return
      thumbRetryAttemptRef.current += 1
      setImageReady(false)
      setThumbRetryNonce(thumbRetryAttemptRef.current)
    }, GALLERY_THUMB_STALL_MS)

    return () => {
      clearThumbProbeTimer()
    }
  }, [clearThumbProbeTimer, commitThumbProbeState, emitThumbProbe, isFeatured, isVideo, item.media_type, priority, probeItemId, requestImageSrc, syncCompletedImage, verboseThumbProbe])

  useEffect(() => {
    if (!isVideo || !autoPlayVideoPreview) return
    const video = videoRef.current
    if (!video) return

    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0]
        if (!entry) return
        if (entry.isIntersecting && entry.intersectionRatio >= 0.35) {
          video.play().catch(() => {})
          return
        }
        video.pause()
        video.currentTime = 0
      },
      {
        threshold: [0, 0.35, 0.75],
      }
    )

    observer.observe(video)
    return () => {
      observer.disconnect()
      video.pause()
      video.currentTime = 0
    }
  }, [isVideo, autoPlayVideoPreview, fullSrc, thumbnailSrc])

  if (isVideo) {
    const videoSrc = fullSrc || thumbnailSrc
    if (!videoSrc) {
      return (
        <div className={clsx('gallery-media-shell flex items-center justify-center', shouldCoverMedia && 'h-full')}>
          <Video size={24} className="" />
        </div>
      )
    }

    return (
      <div className={clsx('gallery-media-shell', shouldCoverMedia && 'h-full')}>
        <video
          ref={videoRef}
          src={videoSrc}
          poster={thumbnailSrc || fullSrc || undefined}
          className={clsx(
            'gallery-media-video',
            shouldCoverMedia ? 'w-full h-full object-cover' : 'w-full h-auto block'
          )}
          preload={priority || autoPlayVideoPreview ? 'metadata' : 'none'}
          muted
          loop={autoPlayVideoPreview}
          autoPlay={autoPlayVideoPreview}
          playsInline
          onMouseEnter={(e) => {
            if (autoPlayVideoPreview) return
            ;(e.target as HTMLVideoElement).play().catch(() => {})
          }}
          onMouseLeave={(e) => {
            if (autoPlayVideoPreview) return
            ;(e.target as HTMLVideoElement).pause()
            ;(e.target as HTMLVideoElement).currentTime = 0
          }}
        />
      </div>
    )
  }

  if (!imageSrc) {
    return (
      <div className={clsx('gallery-media-shell flex items-center justify-center', shouldCoverMedia && 'h-full')}>
        {isAudio ? <AudioLines size={24} className="" /> : <ImageIcon size={24} className="" />}
      </div>
    )
  }

  return (
    <div className={clsx('gallery-media-shell relative overflow-hidden', shouldCoverMedia && 'h-full')}>
      {!imageReady && (
        <div className="gallery-media-placeholder" aria-hidden="true">
          <Loader2 size={18} className="animate-spin opacity-60" />
        </div>
      )}
      <img
        ref={imageRef}
        src={requestImageSrc}
        alt={item.title || fallbackAlt}
        data-gallery-thumb-id={probeItemId}
        data-gallery-thumb-state={thumbProbeState}
        className={clsx(
          'gallery-media-image transition-transform duration-500 ease-out',
          shouldCoverMedia ? 'w-full h-full object-cover' : 'w-full h-auto block',
          imageReady ? 'opacity-100' : 'opacity-0'
        )}
        srcSet={responsivePreviewSrcSet}
        sizes={responsivePreviewSrcSet ? responsivePreviewSizes : undefined}
        loading={shouldEagerLoad ? 'eager' : 'lazy'}
        fetchPriority={priority ? 'high' : 'auto'}
        decoding="async"
        onLoad={() => {
          settleImage('load_success')
        }}
        onError={() => {
          settleImage('load_error')
        }}
      />
      {isAudio && (
        <>
          <div className="absolute inset-0 bg-gradient-to-t from-black/70 via-black/20 to-transparent pointer-events-none" />
          <div className="absolute inset-x-3 bottom-3 flex items-center justify-between pointer-events-none">
            <div className="inline-flex items-center gap-2 rounded-full bg-black/55 px-3 py-1.5 text-white backdrop-blur-md">
              <AudioLines size={14} className="text-cyan-200" />
              <span className="text-[11px] font-medium tracking-[0.12em] uppercase">{waveformLabel}</span>
            </div>
          </div>
        </>
      )}
    </div>
  )
})

export default GalleryMediaThumb
