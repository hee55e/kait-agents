import { memo, useCallback, type PointerEvent as ReactPointerEvent } from 'react'
import { Copy, Download, Trash2 } from 'lucide-react'

import { downloadCanvasMedia } from './mediaActions'
import { useTranslation } from '../../../locales'
import type { CanvasMediaKind } from './mediaDescriptor'

export interface MediaObjectToolbarProps {
  kind: CanvasMediaKind | undefined
  mediaRef?: string
  objectUrl?: string
  mediaMime?: string
  title?: string
  onCopy?: () => void
  onDelete: () => void
}

/**
 * Floating action bar shown under a selected media object (headerless tiles carry their own
 * controls). `stopPropagation` on pointer-down keeps a toolbar click from starting a node drag.
 */
function MediaObjectToolbarComponent({ kind, mediaRef, objectUrl, mediaMime, title, onCopy, onDelete }: MediaObjectToolbarProps) {
  const { t } = useTranslation()
  const handleDownload = useCallback(() => {
    const source = mediaRef || objectUrl
    if (!source) return
    void downloadCanvasMedia(source, kind === 'video' ? 'video' : 'image', title, mediaMime)
  }, [mediaRef, objectUrl, kind, title, mediaMime])

  const stopPointer = useCallback((event: ReactPointerEvent) => event.stopPropagation(), [])

  return (
    <div className="canvas-media-toolbar" data-layout-interactive onPointerDown={stopPointer}>
      <button
        type="button"
        className="canvas-media-toolbar-btn"
        onClick={handleDownload}
        title={t('workspaceCanvas.media.download')}
        aria-label={t('workspaceCanvas.media.downloadMedia')}
      >
        <Download size={15} />
      </button>
      {kind === 'image' && onCopy ? (
        <button
          type="button"
          className="canvas-media-toolbar-btn"
          onClick={onCopy}
          title={t('workspaceCanvas.media.copyImageShortcut')}
          aria-label={t('workspaceCanvas.copyImage')}
        >
          <Copy size={15} />
        </button>
      ) : null}
      <button
        type="button"
        className="canvas-media-toolbar-btn canvas-media-toolbar-btn--danger"
        onClick={onDelete}
        title={t('common.delete')}
        aria-label={t('workspaceCanvas.media.deleteMedia')}
      >
        <Trash2 size={15} />
      </button>
    </div>
  )
}

export const MediaObjectToolbar = memo(MediaObjectToolbarComponent)
