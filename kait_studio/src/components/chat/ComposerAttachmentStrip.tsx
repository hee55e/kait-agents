import clsx from 'clsx'
import { FileText, Loader2, X } from 'lucide-react'
import { memo, useEffect, useRef, useState } from 'react'

import { useTranslation } from '../../locales'
import type { Attachment } from './core/types'
import {
  getReferenceFirstImageUploadState,
  resolveAttachmentPreviewSrc as resolveLocalAttachmentPreviewSrc,
} from './core/helpers/localAttachments'
import { isAttachmentEnabled } from './ViewportAttachmentChip'

export interface ComposerAttachmentStripItem {
  attachment: Attachment
  index: number
}

export interface ComposerAttachmentStripProps {
  items: ComposerAttachmentStripItem[]
  liveViewportAttachment?: Attachment | null
  onRemoveAttachment?: (index: number) => void
  className?: string
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

const resolveAttachmentMime = (attachment: Attachment): string => {
  const mime = normalizeText(attachment.mime)
  if (mime) return mime
  const type = normalizeText(attachment.type)
  if (type.includes('/')) return type
  return ''
}

const resolveAttachmentName = (attachment: Attachment, index: number): string => {
  const filename = normalizeText(attachment.filename)
  return filename || `attachment-${index + 1}`
}

const resolveAttachmentKey = (attachment: Attachment, index: number): string => {
  const localId = normalizeText(attachment.local_id)
  if (localId) return localId
  const filename = resolveAttachmentName(attachment, index)
  const previewSrc = resolveLocalAttachmentPreviewSrc(attachment)
  return `${filename}-${previewSrc || index}`
}

const resolveLiveViewportPreviewSrc = (attachment: Attachment | null | undefined): string | null => {
  if (!attachment) return null
  const previewUrl = normalizeText((attachment as { preview_url?: unknown } | null | undefined)?.preview_url)
  if (previewUrl) return previewUrl
  return resolveLocalAttachmentPreviewSrc(attachment)
}

const resolveLiveViewportPreviewMime = (attachment: Attachment | null | undefined): string => {
  if (!attachment) return ''
  return normalizeText((attachment as { preview_mime?: unknown } | null | undefined)?.preview_mime) || resolveAttachmentMime(attachment)
}

const isRenderableViewportPreview = (attachment: Attachment | null | undefined): boolean => {
  const previewSrc = resolveLiveViewportPreviewSrc(attachment)
  if (!previewSrc) return false
  const previewMime = resolveLiveViewportPreviewMime(attachment)
  return previewMime.startsWith('image/') || previewSrc.startsWith('data:image/')
}

type AttachmentImageRenderState = 'loading' | 'ready' | 'error'

interface AttachmentImageTileProps {
  previewSrc: string
  filename: string
  enabled: boolean
  loadingLabel: string
  errorLabel: string
  removeLabel?: string
  forceLoading?: boolean
  forceError?: boolean
  liveBadgeLabel?: string | null
  onRemove?: () => void
  /**
   * The original `File` behind this preview. When present the tile becomes a *file* drag source,
   * so dropping it on a viewport produces a real `Files` payload that the viewport opens. Without
   * it the tile stays a plain native image drag, whose `blob:` URL payload is only ever
   * cancelled by `bootstrap/globalDropGuard.ts`.
   */
  dragFile?: File | null
}

function AttachmentImageTile({
  previewSrc,
  filename,
  enabled,
  loadingLabel,
  errorLabel,
  removeLabel = 'Remove attachment',
  forceLoading = false,
  forceError = false,
  liveBadgeLabel = null,
  onRemove,
  dragFile = null,
}: AttachmentImageTileProps) {
  const imageRef = useRef<HTMLImageElement | null>(null)
  const [renderState, setRenderState] = useState<AttachmentImageRenderState>(() => (
    previewSrc ? 'loading' : 'ready'
  ))

  useEffect(() => {
    const image = imageRef.current
    if (!previewSrc) {
      setRenderState('ready')
      return
    }
    if (image?.complete) {
      setRenderState(image.naturalWidth > 0 ? 'ready' : 'error')
      return
    }
    setRenderState('loading')
  }, [previewSrc])

  const effectiveState: AttachmentImageRenderState = forceError
    ? 'error'
    : forceLoading
      ? 'loading'
      : renderState

  const statusLabel = effectiveState === 'loading'
    ? loadingLabel
    : effectiveState === 'error'
      ? errorLabel
      : ''

  return (
    <div
      className={clsx('chat-input-attachment-thumb relative animate-scale-in', !enabled && 'opacity-60')}
      title={filename}
    >
      <img
        ref={imageRef}
        src={previewSrc}
        alt={filename}
        className="chat-input-attachment-thumb-image"
        // Dragging this thumbnail into a viewport is a real workflow: the viewport accepts the
        // image as a dropped file and opens it. The image must therefore stay a native drag
        // source. The unowned-drop navigation hazard is handled once, globally, in
        // `bootstrap/globalDropGuard.ts` — not by disabling the gesture at its origin.
        onDragStart={(event) => {
          if (!dragFile) return
          const transfer = event.dataTransfer
          if (!transfer) return
          transfer.effectAllowed = 'copy'
          try {
            transfer.items.add(dragFile)
          } catch {
            // A rejected `items.add` leaves the native image payload in place; the global guard
            // still cancels that payload on any drop target that does not own the gesture.
          }
          transfer.setData('text/plain', filename)
        }}
        onLoad={() => setRenderState('ready')}
        onError={() => setRenderState('error')}
      />
      {liveBadgeLabel ? <div className="chat-input-attachment-live-badge">{liveBadgeLabel}</div> : null}
      {statusLabel ? (
        effectiveState === 'loading' ? (
          <span
            role="status"
            aria-label={`${statusLabel}: ${filename}`}
            className="chat-input-attachment-loader"
          >
            <Loader2 size={18} className="animate-spin" />
          </span>
        ) : (
          <span
            role="status"
            aria-label={`${statusLabel}: ${filename}`}
            className="chat-input-attachment-error-badge"
          >
            !
          </span>
        )
      ) : null}
      {onRemove ? (
        <button
          type="button"
          onClick={onRemove}
          className="chat-input-attachment-remove"
          title={removeLabel}
          aria-label={`${removeLabel}: ${filename}`}
        >
          <X size={12} />
        </button>
      ) : null}
    </div>
  )
}

const MemoizedAttachmentImageTile = memo(AttachmentImageTile)

function ComposerAttachmentStrip({
  items,
  liveViewportAttachment = null,
  onRemoveAttachment,
  className,
}: ComposerAttachmentStripProps) {
  const { t } = useTranslation()

  const showLiveViewportPreviewTile = Boolean(
    liveViewportAttachment
    && isAttachmentEnabled(liveViewportAttachment)
    && isRenderableViewportPreview(liveViewportAttachment)
    && resolveLiveViewportPreviewSrc(liveViewportAttachment)
  )

  if (!showLiveViewportPreviewTile && items.length === 0) return null

  const totalTileCount = items.length + (showLiveViewportPreviewTile ? 1 : 0)
  const liveViewportPreviewSrc = resolveLiveViewportPreviewSrc(liveViewportAttachment)
  const liveViewportPreviewLabel = liveViewportAttachment
    ? normalizeText(liveViewportAttachment.label) || resolveAttachmentName(liveViewportAttachment, 0)
    : 'Viewport preview'

  return (
    <div className={clsx(
      'chat-input-attachment-strip',
      totalTileCount === 1 && 'chat-input-attachment-strip--single',
      className
    )}>
      {showLiveViewportPreviewTile && liveViewportPreviewSrc ? (
        <MemoizedAttachmentImageTile
          previewSrc={liveViewportPreviewSrc}
          filename={liveViewportPreviewLabel}
          enabled
          loadingLabel={t('common.loading')}
          errorLabel={t('common.error')}
          removeLabel={t('chatInput.removeAttachment')}
          liveBadgeLabel="live"
        />
      ) : null}

      {items.map(({ attachment, index }) => {
        const mime = resolveAttachmentMime(attachment)
        const filename = normalizeText(attachment.label) || resolveAttachmentName(attachment, index)
        const imageSrc = mime.startsWith('image/') ? resolveLocalAttachmentPreviewSrc(attachment) : null
        const isPdf = mime.includes('pdf')
        const isSpreadsheet = mime.includes('spreadsheet') || mime.includes('excel') || mime.includes('csv')
        const isAudio = mime.startsWith('audio/')
        const isVideo = mime.startsWith('video/')
        const enabled = isAttachmentEnabled(attachment)
        const referenceUploadState = getReferenceFirstImageUploadState(attachment)
        const isReferenceUploading = referenceUploadState === 'pending' || referenceUploadState === 'uploading'
        const hasReferenceUploadError = referenceUploadState === 'error'
        const attachmentStatusLabel = isReferenceUploading
          ? t('common.loading')
          : hasReferenceUploadError
            ? t('common.error')
            : ''

        if (imageSrc) {
          return (
            <MemoizedAttachmentImageTile
              key={resolveAttachmentKey(attachment, index)}
              previewSrc={imageSrc}
              filename={filename}
              enabled={enabled}
              loadingLabel={t('common.loading')}
              errorLabel={t('common.error')}
              removeLabel={t('chatInput.removeAttachment')}
              forceLoading={isReferenceUploading}
              forceError={hasReferenceUploadError}
              dragFile={attachment.local_file instanceof File ? attachment.local_file : null}
              onRemove={onRemoveAttachment ? () => onRemoveAttachment(index) : undefined}
            />
          )
        }

        return (
          <div
            key={resolveAttachmentKey(attachment, index)}
            className={clsx('chat-input-attachment-file relative animate-scale-in', !enabled && 'opacity-60')}
            title={filename}
          >
            {attachmentStatusLabel ? (
              <span className="absolute right-8 top-2 inline-flex items-center gap-1 rounded-full bg-ide-bg px-1.5 py-0.5 text-[10px] font-medium text-ide-muted border border-ide-border/60">
                {isReferenceUploading ? <Loader2 size={10} className="animate-spin" /> : null}
                <span>{attachmentStatusLabel}</span>
              </span>
            ) : null}
            <span
              className={clsx(
                'chat-input-attachment-file-icon',
                isPdf && 'chat-input-attachment-file-icon--pdf',
                isSpreadsheet && 'chat-input-attachment-file-icon--sheet',
                isAudio && 'chat-input-attachment-file-icon--audio',
                isVideo && 'chat-input-attachment-file-icon--video'
              )}
              aria-hidden="true"
            >
              <FileText size={13} />
            </span>
            <div className="chat-input-attachment-file-meta">
              <span className="chat-input-attachment-file-name">{filename}</span>
              {mime && <span className="chat-input-attachment-file-mime">{mime}</span>}
            </div>
            {onRemoveAttachment ? (
              <button
                type="button"
                onClick={() => onRemoveAttachment(index)}
                className="chat-input-attachment-file-remove"
                title={t('chatInput.removeAttachment')}
                aria-label={`${t('chatInput.removeAttachment')}: ${filename}`}
              >
                <X size={12} />
              </button>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}

export default memo(ComposerAttachmentStrip)
