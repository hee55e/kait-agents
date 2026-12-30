import { memo } from 'react'
import { useTranslation } from '../../../locales'

import { resolveMediaUrlForRender } from '../../../utils/mediaUrl'
import type { CanvasMediaKind, CanvasMediaStatus } from './mediaDescriptor'

export interface MediaNodeContentProps {
  kind: CanvasMediaKind | undefined
  /** Durable persisted reference (assets:// URI or /api path). */
  mediaRef?: string
  /** Transient blob: preview shown instantly before the durable upload resolves. */
  objectUrl?: string
  status?: CanvasMediaStatus
  alt?: string
}

/**
 * Renders a media object's body inside its FloatingPalette node.
 *
 * Prefers the transient `objectUrl` (instant local preview) and falls back to the durable
 * `mediaRef` resolved through `resolveMediaUrlForRender`. The element fills the node box with
 * `object-fit: contain`, so resizing the node reframes the media without distortion.
 */
function MediaNodeContentComponent({ kind, mediaRef, objectUrl, status, alt }: MediaNodeContentProps) {
  const { t } = useTranslation()
  const src = objectUrl || (mediaRef ? resolveMediaUrlForRender(mediaRef) || undefined : undefined)
  const label = alt || t('workspaceCanvas.media.canvasMedia')

  return (
    <div className="canvas-media-node" data-media-status={status || 'ready'} data-media-kind={kind || 'image'}>
      {src && kind === 'video' ? (
        <video className="canvas-media-node-el" src={src} controls loop playsInline preload="metadata" />
      ) : src ? (
        <img className="canvas-media-node-el" src={src} alt={label} draggable={false} />
      ) : (
        <div className="canvas-media-node-fallback">{status === 'error' ? t('workspaceCanvas.media.unavailable') : t('workspaceCanvas.media.loading')}</div>
      )}
      {status === 'pending' ? <div className="canvas-media-node-badge">{t('workspaceCanvas.media.saving')}</div> : null}
    </div>
  )
}

export const MediaNodeContent = memo(MediaNodeContentComponent)
