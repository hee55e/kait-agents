import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Code2, Loader2 } from 'lucide-react'

import type { ViewportAppDetail, ViewportAppSummary } from '../../../api/uiRuntime.contract'
import { useTranslation } from '../../../locales'
import type { ViewportInstance } from './ArtifactRenderer'
import type { ArtifactCaptureResult } from './artifactCapture.contract'
import { resolveViewportAppLabel } from './appHubModel'
import { resolveViewportAppArtifactType } from './appRegistryProjection'

import type {
  AppPreviewStartLease,
  AppPreviewStartRequester,
} from './appPreviewStartScheduler'

const ArtifactRenderer = lazy(() => import('./ArtifactRenderer'))

const PREVIEW_VIEWPORT_WIDTH = 1200
const PREVIEW_VIEWPORT_HEIGHT = 720
const PREVIEW_ROOT_MARGIN = '640px 0px'

const requestImmediatePreviewStart: AppPreviewStartRequester = () => ({
  promise: Promise.resolve({ release: () => undefined }),
  cancel: () => undefined,
})

type PreviewState = 'loading' | 'rendering' | 'ready' | 'error'

function releasePreviewStartLease(leaseRef: { current: AppPreviewStartLease | null }): void {
  leaseRef.current?.release()
  leaseRef.current = null
}

interface AppLivePreviewProps {
  app: ViewportAppSummary
  featured?: boolean
  loadDetail: (app: ViewportAppSummary) => Promise<ViewportAppDetail>

  requestPreviewStart?: AppPreviewStartRequester
}

function AppLivePreviewLifecycle({
  app,
  featured = false,
  loadDetail,
  requestPreviewStart = requestImmediatePreviewStart,
}: AppLivePreviewProps) {
  const { t } = useTranslation()
  const containerRef = useRef<HTMLDivElement>(null)

  const startLeaseRef = useRef<AppPreviewStartLease | null>(null)
  const [hasEnteredPreviewWindow, setHasEnteredPreviewWindow] = useState(
    () => featured || typeof IntersectionObserver === 'undefined',
  )
  const [detail, setDetail] = useState<ViewportAppDetail | null>(null)
  const [previewState, setPreviewState] = useState<PreviewState>('loading')
  const [scale, setScale] = useState(0.25)
  const shouldStartPreview = featured || hasEnteredPreviewWindow

  useEffect(() => {
    if (shouldStartPreview) return undefined

    const target = containerRef.current
    if (!target) return undefined
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry?.isIntersecting) return
        setHasEnteredPreviewWindow(true)
        observer.disconnect()
      },
      { root: null, rootMargin: PREVIEW_ROOT_MARGIN, threshold: 0.01 },
    )
    observer.observe(target)
    return () => observer.disconnect()
  }, [shouldStartPreview])

  useEffect(() => {
    const target = containerRef.current
    if (!target) return undefined

    const updateScale = () => {
      const rect = target.getBoundingClientRect()
      if (rect.width <= 0 || rect.height <= 0) return
      setScale(Math.max(rect.width / PREVIEW_VIEWPORT_WIDTH, rect.height / PREVIEW_VIEWPORT_HEIGHT))
    }

    updateScale()
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateScale)
      return () => window.removeEventListener('resize', updateScale)
    }

    const observer = new ResizeObserver(updateScale)
    observer.observe(target)
    return () => observer.disconnect()
  }, [featured])

  useEffect(() => {
    if (!shouldStartPreview) return undefined

    let cancelled = false
    const ticket = requestPreviewStart(featured ? 1 : 0)
    void ticket.promise.then(async (lease) => {
      if (cancelled) {
        lease.release()
        return
      }
      startLeaseRef.current = lease

      try {
        const value = await loadDetail(app)
        if (cancelled) return
        setDetail(value)
        setPreviewState('rendering')
      } catch {
        if (cancelled) return
        setPreviewState('error')
        releasePreviewStartLease(startLeaseRef)
      }
    })

    return () => {
      cancelled = true
      ticket.cancel()
      releasePreviewStartLease(startLeaseRef)
    }
  }, [app.app_id, app.version, featured, loadDetail, requestPreviewStart, shouldStartPreview])

  const instance = useMemo<ViewportInstance | undefined>(() => {
    if (!detail) return undefined
    return {
      id: `app-gallery-preview:${detail.app_id}:${detail.version}`,
      type: 'app',
      title: detail.title,
      state: {
        content: detail.code,
        artifactType: resolveViewportAppArtifactType(detail.type),
        title: detail.title,
        styles: detail.styles,
        language: detail.language,
        isStreaming: false,

        preserveAuthorStyle: true,
      },
    }
  }, [detail])

  const handleCaptureState = useCallback((result: ArtifactCaptureResult) => {
    setPreviewState(result.state === 'ready' ? 'ready' : 'error')
    releasePreviewStartLease(startLeaseRef)
  }, [])

  const previewAvailable = shouldStartPreview && instance && previewState !== 'error'
  const previewReady = previewState === 'ready'
  const typeLabel = resolveViewportAppLabel(app.type)

  return (
    <div
      ref={containerRef}
      className={`relative overflow-hidden bg-ide-bg ${featured ? 'h-40 md:h-48' : 'aspect-[16/10]'}`}
      aria-hidden="true"
      data-testid={`app-live-preview-${app.app_id}`}
      data-preview-source={previewReady ? 'live' : previewState === 'error' ? 'unavailable' : 'loading'}
    >
      <div className="absolute inset-0 flex items-center justify-center px-5 text-center">
        <div className="max-w-[15rem]">
          <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-xl border border-ide-border bg-ide-panel text-ide-muted">
            {previewState === 'loading' || previewState === 'rendering'
              ? <Loader2 size={16} className="animate-spin" />
              : <Code2 size={16} />}
          </div>
          <p className="mt-3 line-clamp-2 text-xs font-medium text-ide-text">{app.title}</p>
          <p className="mt-1 text-[10px] text-ide-muted">
            {previewState === 'error'
              ? t('viewport.appHub.card.previewUnavailable')
              : t('viewport.appHub.card.previewLoading')}
          </p>
          <span className="mt-2 inline-flex rounded-md border border-ide-border px-2 py-1 text-[9px] font-medium text-ide-muted">
            {typeLabel} · V{app.version}
          </span>
        </div>
      </div>

      {previewAvailable && (
        <div
          className={`pointer-events-none absolute left-1/2 top-1/2 overflow-hidden transition-opacity duration-200 ${previewReady ? 'opacity-100' : 'opacity-0'}`}
          style={{
            width: PREVIEW_VIEWPORT_WIDTH,
            height: PREVIEW_VIEWPORT_HEIGHT,
            transform: `translate(-50%, -50%) scale(${scale})`,
            transformOrigin: 'center center',
          }}
        >
          <Suspense fallback={null}>
            <ArtifactRenderer
              instance={instance}
              isActive
              readOnly
              captureMode
              captureTimeoutMs={15_000}
              onCaptureStateChange={handleCaptureState}
            />
          </Suspense>
        </div>
      )}
    </div>
  )
}

function AppLivePreview(props: AppLivePreviewProps) {
  const { app } = props
  return (
    <AppLivePreviewLifecycle
      key={`${app.app_id}:${app.version}`}
      {...props}
    />
  )
}

export default AppLivePreview
