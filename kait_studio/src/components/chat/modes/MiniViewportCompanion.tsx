import { AppWindow, FileText, GitBranch, Globe, Image as ImageIcon, PlaySquare } from 'lucide-react'
import { memo, useCallback, type ReactNode } from 'react'

import { useTranslation } from '../../../locales'
import {
  requestMiniChatViewportActivation,
} from '../../../services/miniChatWindowBridge'
import type { MiniViewportProjection } from '../../../services/miniViewportProjection'
import useStore from '../../../stores/useStore'
import ViewportInstanceComponent from '../../viewport/ViewportInstance'
import useMiniViewportTransport from './useMiniViewportTransport'
import {
  MINI_VIEWPORT_COMPANION_CARD_CLASS,
  MINI_VIEWPORT_FALLBACK_PREVIEW_CLASS,
  MINI_VIEWPORT_META_PREVIEW_CLASS,
  MINI_VIEWPORT_PREVIEW_FRAME_CLASS,
  MINI_VIEWPORT_SECTION_BADGE_CLASS,
  MINI_VIEWPORT_TEXT_PREVIEW_CLASS,
  getMiniViewportToneBadgeClass,
  getMiniViewportToneIconClass,
} from './miniViewportSurface'

function resolveProjectionIcon(projection: MiniViewportProjection) {
  if (projection.viewportType === 'graph') return GitBranch
  if (projection.viewportType === 'browser') return Globe
  if (projection.viewportType === 'app') return AppWindow
  if (projection.previewKind === 'video') return PlaySquare
  if (projection.previewKind === 'text') return FileText
  if (projection.previewKind === 'image') return ImageIcon
  return FileText
}

function resolveProjectionTone(projection: MiniViewportProjection): 'default' | 'graph' | 'browser' | 'app' {
  if (projection.viewportType === 'graph') return 'graph'
  if (projection.viewportType === 'browser') return 'browser'
  if (projection.viewportType === 'app') return 'app'
  return 'default'
}

function CompanionShell({
  badges,
  icon,
  onOpen,
  preview,
  subtitle,
  title,
}: {
  badges?: ReactNode
  icon: ReactNode
  onOpen?: () => void
  preview?: ReactNode
  subtitle: string | null
  title: string
}) {
  const subtitleBlock = subtitle ? (
    <p className="mt-1 text-xs leading-5 text-ide-muted break-words">
      {subtitle}
    </p>
  ) : null

  return (
    <div className="px-3 pt-2 pb-1 shrink-0" data-testid="mini-viewport-companion">
      <section className={MINI_VIEWPORT_COMPANION_CARD_CLASS}>
        {onOpen ? (
          <button
            type="button"
            onClick={onOpen}
            className="absolute inset-0 z-[1] cursor-pointer"
            aria-label="Open viewport"
          />
        ) : null}
        {preview ? (
          <div className={`aspect-[16/9] ${MINI_VIEWPORT_PREVIEW_FRAME_CLASS}`}>
            {preview}
          </div>
        ) : null}
        <div className="flex items-start gap-3 px-3.5 py-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-2xl text-ide-accent">
            {icon}
          </div>
          <div className="min-w-0 flex-1">
            {badges ? (
              <div className="mb-1 flex flex-wrap items-center gap-1.5 text-[11px]">
                {badges}
              </div>
            ) : null}
            <div className="truncate text-sm font-semibold text-ide-text">{title}</div>
            {subtitleBlock}
          </div>
        </div>
      </section>
    </div>
  )
}

function renderProjectionPreview(projection: MiniViewportProjection, t: (key: any, params?: Record<string, string | number>) => string): ReactNode {
  if (projection.previewKind === 'image' && projection.previewSrc) {
    return (
      <img
        src={projection.previewSrc}
        alt={projection.title}
        className="h-full w-full object-cover"
        loading="lazy"
      />
    )
  }

  if (projection.previewKind === 'video' && projection.previewSrc) {
    return (
      <video
        src={projection.previewSrc}
        className="h-full w-full object-cover"
        muted
        playsInline
        preload="metadata"
      />
    )
  }

  if (projection.previewKind === 'text' && projection.previewText) {
    return (
      <div className={`${MINI_VIEWPORT_TEXT_PREVIEW_CLASS} px-4 py-3`}>
        <p className="text-sm leading-6 whitespace-pre-wrap break-words">
          {projection.previewText}
        </p>
      </div>
    )
  }

  if (projection.previewKind === 'browser') {
    return (
      <div className={`${MINI_VIEWPORT_META_PREVIEW_CLASS} px-4 py-4`}>
        <div className="min-w-0">
          <div className="text-xs uppercase tracking-[0.14em] text-ide-muted">{t('chatMini.viewport.typeBrowser')}</div>
          <div className="mt-2 truncate text-sm font-medium text-ide-text">{projection.previewLabel || projection.title}</div>
        </div>
        <Globe className={`h-10 w-10 shrink-0 ${getMiniViewportToneIconClass('browser')}`} />
      </div>
    )
  }

  if (projection.previewKind === 'app') {
    return (
      <div className={`${MINI_VIEWPORT_META_PREVIEW_CLASS} px-4 py-4`}>
        <div className="min-w-0">
          <div className="text-xs uppercase tracking-[0.14em] text-ide-muted">{projection.previewLabel || 'APP'}</div>
          <div className="mt-2 truncate text-sm font-medium text-ide-text">{projection.title}</div>
        </div>
        <AppWindow className={`h-10 w-10 shrink-0 ${getMiniViewportToneIconClass('app')}`} />
      </div>
    )
  }

  const Icon = resolveProjectionIcon(projection)
  return (
    <div className={MINI_VIEWPORT_FALLBACK_PREVIEW_CLASS}>
      <Icon className="h-12 w-12 text-ide-accent" />
    </div>
  )
}

function MiniViewportProjectionCard({
  projection,
  onOpen,
}: {
  projection: MiniViewportProjection
  onOpen?: () => void
}) {
  const { t } = useTranslation()
  const Icon = resolveProjectionIcon(projection)

  const tone = resolveProjectionTone(projection)
  const badges = (
    <>
      <span className={MINI_VIEWPORT_SECTION_BADGE_CLASS}>
        {t('chatMini.viewport.label')}
      </span>
      <span className={getMiniViewportToneBadgeClass(tone)}>
        {projection.viewportType === 'graph'
          ? t('chatMini.viewport.typeGraph')
          : projection.viewportType === 'browser'
            ? t('chatMini.viewport.typeBrowser')
            : projection.viewportType === 'app'
              ? t('chatMini.viewport.typeApp')
              : t('chatMini.viewport.typePreview')}
      </span>
    </>
  )

  return (
    <CompanionShell
      badges={badges}
      icon={<Icon size={18} />}
      onOpen={onOpen}
      preview={renderProjectionPreview(projection, t)}
      subtitle={projection.subtitle}
      title={projection.title}
    />
  )
}

function MiniViewportCompanion() {
  const { hasRemoteOpener, projection, viewportState } = useMiniViewportTransport()
  const activeViewport = viewportState?.viewportInstances.find((instance) => instance.id === viewportState.activeViewportId)
    || viewportState?.viewportInstances[0]
  const { activateViewport, openViewportPanel } = useStore((state) => ({
    activateViewport: state.activateViewport,
    openViewportPanel: (state as any).openViewportPanel as (() => void) | undefined,
  }))

  const handleOpenViewport = useCallback(() => {
    const targetViewportId = activeViewport?.id || projection?.viewportId || ''
    if (!targetViewportId) return
    if (hasRemoteOpener) {
      requestMiniChatViewportActivation(targetViewportId)
      return
    }
    activateViewport(targetViewportId)
    openViewportPanel?.()
  }, [activateViewport, activeViewport?.id, hasRemoteOpener, openViewportPanel, projection?.viewportId])

  if (!hasRemoteOpener && activeViewport && projection) {
    const Icon = resolveProjectionIcon(projection)

    const tone = resolveProjectionTone(projection)
    const badges = (
      <>
        <span className={MINI_VIEWPORT_SECTION_BADGE_CLASS}>
          LIVE
        </span>
        <span className={getMiniViewportToneBadgeClass(tone)}>
          {projection.viewportType === 'graph'
            ? 'Graph'
            : projection.viewportType === 'browser'
              ? 'Browser'
              : projection.viewportType === 'app'
                ? 'App'
                : 'Preview'}
        </span>
      </>
    )

    return (
      <CompanionShell
        badges={badges}
        icon={<Icon size={18} />}
        onOpen={handleOpenViewport}
        preview={(
          <div className="pointer-events-none relative h-full w-full bg-ide-bg">
            <ViewportInstanceComponent instance={activeViewport} isActive />
          </div>
        )}
        subtitle={projection.subtitle}
        title={projection.title}
      />
    )
  }

  if (!projection) return null

  return <MiniViewportProjectionCard projection={projection} onOpen={handleOpenViewport} />
}

export default memo(MiniViewportCompanion)
