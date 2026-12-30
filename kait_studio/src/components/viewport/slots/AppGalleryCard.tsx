import { memo, type CSSProperties, useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Loader2, MoreHorizontal, Trash2 } from 'lucide-react'

import type { ViewportAppDetail, ViewportAppSummary } from '../../../api/uiRuntime.contract'
import { useTranslation } from '../../../locales'
import {
  getViewportAppSavedAtDescriptor,
  resolveViewportAppLabel,
} from './appHubModel'
import AppLivePreview from './AppLivePreview'

import type { AppPreviewStartRequester } from './appPreviewStartScheduler'

interface AppGalleryCardProps {
  app: ViewportAppSummary
  featured?: boolean
  isOpen: boolean
  isPending: boolean
  loadDetail: (app: ViewportAppSummary) => Promise<ViewportAppDetail>

  requestPreviewStart: AppPreviewStartRequester
  onOpen: (app: ViewportAppSummary) => void
  onDelete: (app: ViewportAppSummary) => void
}

const APP_GALLERY_CARD_VISIBILITY_STYLE: CSSProperties = {
  contentVisibility: 'auto',
  containIntrinsicSize: '240px',
}

function formatViewportAppSavedAt(
  app: ViewportAppSummary,
  locale: string,
  t: ReturnType<typeof useTranslation>['t'],
): string {
  const descriptor = getViewportAppSavedAtDescriptor(app)
  if (descriptor.kind === 'unknown') return t('viewport.appHub.card.savedUnknown')
  if (descriptor.kind === 'just-now') return t('viewport.appHub.card.savedJustNow')
  if (descriptor.kind === 'relative') {
    if (descriptor.unit === 'minute') {
      return t('viewport.appHub.card.savedMinutesAgo', { count: descriptor.count })
    }
    if (descriptor.unit === 'hour') {
      return t('viewport.appHub.card.savedHoursAgo', { count: descriptor.count })
    }
    return t('viewport.appHub.card.savedDaysAgo', { count: descriptor.count })
  }

  return new Intl.DateTimeFormat(locale, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  }).format(new Date(descriptor.timestamp))
}

function AppMenu({ app, isPending, onDelete }: Pick<AppGalleryCardProps, 'app' | 'isPending' | 'onDelete'>) {
  const { t } = useTranslation()
  const detailsRef = useRef<HTMLDetailsElement>(null)
  const summaryRef = useRef<HTMLElement>(null)
  const [isOpen, setIsOpen] = useState(false)

  const closeMenu = useCallback((restoreFocus = false) => {
    if (detailsRef.current) detailsRef.current.open = false
    setIsOpen(false)
    if (restoreFocus) summaryRef.current?.focus()
  }, [])

  useEffect(() => {
    if (!isOpen) return undefined

    const handlePointerDown = (event: PointerEvent) => {
      if (detailsRef.current?.contains(event.target as Node)) return
      closeMenu()
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      closeMenu(true)
    }

    document.addEventListener('pointerdown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [closeMenu, isOpen])

  const handleDelete = () => {
    onDelete(app)
    closeMenu(true)
  }

  return (
    <details
      ref={detailsRef}
      className={`group/menu absolute right-2.5 top-2.5 z-20 ${isPending ? 'pointer-events-none opacity-50' : ''}`}
      onToggle={(event) => setIsOpen(event.currentTarget.open)}
    >
      <summary
        ref={summaryRef}
        className="flex h-8 w-8 cursor-pointer list-none items-center justify-center rounded-md text-ide-muted transition-colors hover:bg-ide-panel hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 motion-reduce:transition-none [&::-webkit-details-marker]:hidden"
        aria-label={t('viewport.appHub.card.menuLabel', { title: app.title })}
        title={t('viewport.appHub.card.menuLabel', { title: app.title })}
      >
        <MoreHorizontal size={15} />
      </summary>
      <div className="absolute right-0 mt-2 w-48 rounded-xl border border-ide-border bg-ide-elevated p-1.5 text-xs">
        <button
          type="button"
          className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-ide-error transition-colors focus-visible:outline-none focus-visible:ring-2 disabled:opacity-40 motion-reduce:transition-none"
          onClick={handleDelete}
          disabled={isPending}
          aria-label={t('viewport.appHub.card.deleteAria', { title: app.title })}
        >
          <Trash2 size={13} />
          {t('viewport.appHub.card.deleteAllVersions')}
        </button>
      </div>
    </details>
  )
}

function AppGalleryCard({
  app,
  featured = false,
  isOpen,
  isPending,
  loadDetail,

  requestPreviewStart,
  onOpen,
  onDelete,
}: AppGalleryCardProps) {
  const { t, locale } = useTranslation()
  const typeLabel = resolveViewportAppLabel(app.type)
  const savedAt = formatViewportAppSavedAt(app, locale, t)

  if (featured) {
    return (
      <article
        className="group/card relative overflow-hidden rounded-xl bg-ide-panel ring-1 ring-inset transition-shadow hover:ring-ide-border motion-reduce:transition-none"
        data-testid="featured-app-card"
      >
        <button
          type="button"
          className="grid w-full text-left outline-none md:grid-cols-[minmax(0,1.35fr)_minmax(220px,.65fr)] disabled:cursor-wait"
          onClick={() => onOpen(app)}
          disabled={isPending}
          aria-label={t('viewport.appHub.card.openAria', { title: app.title })}
          aria-busy={isPending}
        >
          <AppLivePreview
            app={app}
            featured
            loadDetail={loadDetail}
            requestPreviewStart={requestPreviewStart}
          />
          <div className="flex min-w-0 flex-col justify-center p-4 pr-12 md:p-5 md:pr-12">
            <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ide-accent">
              {t('viewport.appHub.card.mostRecent')}
            </span>
            <h3 className="mt-2 line-clamp-2 text-lg font-semibold tracking-tight text-ide-text">{app.title}</h3>
            <div className="mt-2 flex min-w-0 items-center gap-2 text-[11px] text-ide-muted">
              <span className="shrink-0">{typeLabel} · V{app.version}</span>
              <span aria-hidden="true">·</span>
              <span className="truncate">{savedAt}</span>
            </div>
            <span className="mt-4 inline-flex w-fit items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium text-ide-accent transition-colors motion-reduce:transition-none">
              {isPending ? <Loader2 size={13} className="animate-spin" /> : <ArrowUpRight size={13} />}
              {isOpen ? t('viewport.appHub.card.openExisting') : t('viewport.appHub.card.openSaved')}
            </span>
          </div>
        </button>
        <AppMenu app={app} isPending={isPending} onDelete={onDelete} />
      </article>
    )
  }

  return (
    <article
      className="group/card relative min-w-0"
      style={APP_GALLERY_CARD_VISIBILITY_STYLE}
    >
      <button
        type="button"
        className="w-full rounded-xl text-left outline-none transition-opacity focus-visible:ring-2 disabled:cursor-wait disabled:opacity-70 motion-reduce:transition-none"
        onClick={() => onOpen(app)}
        disabled={isPending}
        aria-label={t('viewport.appHub.card.openAria', { title: app.title })}
        aria-busy={isPending}
      >
        <div className="overflow-hidden rounded-xl bg-ide-sidebar ring-1 ring-inset transition-shadow group-hover/card:ring-ide-border motion-reduce:transition-none">
          <AppLivePreview
            app={app}
            loadDetail={loadDetail}
            requestPreviewStart={requestPreviewStart}
          />
        </div>
        <div className="px-1 pt-2.5">
          <div className="flex min-w-0 items-start gap-2">
            <h3 className="line-clamp-2 min-h-10 min-w-0 flex-1 text-sm font-semibold leading-5 text-ide-text">{app.title}</h3>
            <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center text-ide-accent">
              {isPending ? <Loader2 size={12} className="animate-spin" /> : <ArrowUpRight size={12} />}
            </span>
          </div>
          <div className="mt-1 flex min-w-0 items-center gap-1.5 text-[11px] text-ide-muted">
            <span className="shrink-0">{typeLabel} · V{app.version}</span>
            <span aria-hidden="true">·</span>
            <span className="truncate">{savedAt}</span>
            {isOpen && (
              <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-ide-accent">
                <span className="h-1.5 w-1.5 rounded-full bg-current" />
                {t('viewport.appHub.card.openShort')}
              </span>
            )}
          </div>
        </div>
      </button>
      <AppMenu app={app} isPending={isPending} onDelete={onDelete} />
    </article>
  )
}

export default memo(AppGalleryCard)
