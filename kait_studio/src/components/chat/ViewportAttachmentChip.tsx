import clsx from 'clsx'
import { Eye, EyeOff, FileCode, FileImage, FileText, Globe, Terminal } from 'lucide-react'
import { memo } from 'react'

import type { Attachment } from './core/types'

export const VIEWPORT_ATTACHMENT_ENABLE_TITLE = 'Enable viewport context subscription'
export const VIEWPORT_ATTACHMENT_DISABLE_TITLE = 'Disable viewport context subscription'

export function isAttachmentEnabled(attachment: Attachment | null | undefined): boolean {
  if (!attachment) return false
  return attachment.enabled !== false
}

export function isViewportContextAttachment(attachment: Attachment | null | undefined): boolean {
  if (!attachment) return false
  return attachment.type === 'viewport_context'
    || attachment.source_kind === 'viewport_context'
    || attachment.is_live_context_candidate === true
}

const normalizeText = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

function resolveViewportType(attachment: Attachment | null | undefined): string {
  return normalizeText(attachment?.viewport_type)
}

function resolveViewportLabel(attachment: Attachment): string {
  return normalizeText(attachment.label)
    || normalizeText(attachment.filename)
    || 'Viewport context'
}

function resolveViewportTypeIcon(attachment: Attachment | null | undefined) {
  switch (resolveViewportType(attachment)) {
    case 'browser':
      return Globe
    case 'terminal':
      return Terminal
    case 'file':
      return FileCode
    case 'preview':
      return FileImage
    default:
      return FileText
  }
}

function resolveViewportPreview(attachment: Attachment | null | undefined): {
  previewUrl: string | null
  isImage: boolean
} {
  const previewUrl = normalizeText((attachment as { preview_url?: unknown } | null | undefined)?.preview_url)
  const previewMime = normalizeText((attachment as { preview_mime?: unknown } | null | undefined)?.preview_mime)
  return {
    previewUrl: previewUrl || null,
    isImage: Boolean(previewUrl && (previewMime.startsWith('image/') || previewUrl.startsWith('data:image/'))),
  }
}

export interface ViewportAttachmentChipProps {
  attachment: Attachment
  onToggle?: () => void
  size?: 'default' | 'compact'
  fullWidth?: boolean
  className?: string
}

function ViewportAttachmentChip({
  attachment,
  onToggle,
  size = 'default',
  fullWidth = false,
  className,
}: ViewportAttachmentChipProps) {
  const enabled = isAttachmentEnabled(attachment)
  const ViewportTypeIcon = resolveViewportTypeIcon(attachment)
  const title = enabled ? VIEWPORT_ATTACHMENT_DISABLE_TITLE : VIEWPORT_ATTACHMENT_ENABLE_TITLE
  const { previewUrl, isImage } = resolveViewportPreview(attachment)

  return (
    <button
      type="button"
      onClick={onToggle}
      disabled={!onToggle}
      aria-pressed={enabled}
      title={title}
      className={clsx(
        'viewport-attachment-chip group min-w-0 items-center rounded-full border transition-colors focus:outline-none focus-visible:ring-2 disabled:cursor-default disabled:opacity-80',
        size === 'compact'
          ? 'inline-flex h-8 gap-1.5 px-2.5 text-[11px]'
          : 'inline-flex h-7 gap-1.5 px-2.5 text-[11px]',
        fullWidth && 'flex-1',
        enabled
          ? 'viewport-attachment-chip--enabled border-ide-accent/20 text-ide-text hover:border-ide-accent/35'
          : 'viewport-attachment-chip--disabled border-ide-border/70 text-ide-muted hover:border-ide-border',
        className,
      )}
    >
      <span
        className={clsx(
          'flex shrink-0 items-center justify-center overflow-hidden rounded-full border',
          size === 'compact' ? 'h-5 w-5' : 'h-[18px] w-[18px]',
          enabled
            ? 'viewport-attachment-chip__icon viewport-attachment-chip__icon--enabled text-ide-accent'
            : 'viewport-attachment-chip__icon viewport-attachment-chip__icon--disabled border-ide-border/70 text-ide-muted'
        )}
        aria-hidden="true"
      >
        {isImage && previewUrl ? (
          <img src={previewUrl} alt="" className="h-full w-full object-cover" />
        ) : (
          <ViewportTypeIcon size={11} />
        )}
      </span>
      <span className={clsx('truncate text-left font-medium', size === 'compact' ? 'max-w-[108px]' : 'max-w-[148px]')}>
        {resolveViewportLabel(attachment)}
      </span>
      <span
        className={clsx(
          'flex shrink-0 items-center justify-center text-[0px]',
          enabled ? '' : ''
        )}
        aria-hidden="true"
      >
        {enabled ? <Eye size={12} /> : <EyeOff size={12} />}
      </span>
    </button>
  )
}

export default memo(ViewportAttachmentChip)
