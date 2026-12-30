import clsx from 'clsx'
import { AudioLines, Clapperboard, ExternalLink } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../../../locales'
import { ExternalViewportLink } from '../../../common/markdown/renderers/MediaEmbedRenderer'
import type { VideoWindowSelection } from './resultRender'

/**
 * Format a video selection bound as `m:ss`.
 *
 * The backend keeps fractional seconds, so a non-integer bound keeps one
 * decimal instead of being silently rounded to a whole second.
 */
export function formatVideoWindowTime(seconds: number): string {
  const safe = Number.isFinite(seconds) ? Math.max(0, seconds) : 0
  const rounded = Math.round(safe * 10) / 10
  const minutes = Math.floor(rounded / 60)
  const remainder = Math.round((rounded - minutes * 60) * 10) / 10
  const remainderText = Number.isInteger(remainder)
    ? String(remainder).padStart(2, '0')
    : remainder.toFixed(1).padStart(4, '0')
  return `${minutes}:${remainderText}`
}

export function formatVideoWindowRange(videoWindow: VideoWindowSelection): string | null {
  const { startSeconds, endSeconds } = videoWindow
  if (startSeconds !== null && endSeconds !== null) {
    return `${formatVideoWindowTime(startSeconds)}\u2013${formatVideoWindowTime(endSeconds)}`
  }
  if (startSeconds !== null) return `${formatVideoWindowTime(startSeconds)}\u2013`
  if (endSeconds !== null) return `\u2013${formatVideoWindowTime(endSeconds)}`
  return null
}

export function resolveVideoWindowModalityKey(modalities: string[]): TranslationKey {
  const hasAudio = modalities.includes('audio')
  const hasFrames = modalities.includes('frames')
  if (hasAudio && hasFrames) return 'chat.videoWindow.modality.both'
  if (hasFrames) return 'chat.videoWindow.modality.frames'
  if (hasAudio) return 'chat.videoWindow.modality.audio'
  return 'chat.videoWindow.modality.video'
}

export function videoWindowLabel(videoWindow: VideoWindowSelection, t: (key: TranslationKey) => string): string {
  const modality = t(resolveVideoWindowModalityKey(videoWindow.modalities))
  const range = formatVideoWindowRange(videoWindow)
  return range ? `${modality} \u00b7 ${range}` : modality
}

export function VideoMetadataSummary({ asset }: { asset: Record<string, unknown> }) {
  const { t } = useTranslation()
  const name = typeof asset.filename === 'string' ? asset.filename : null
  return (
    <div className="text-[11.5px] leading-4 text-ide-muted [overflow-wrap:anywhere]">
      {t('toolSegments.filesystem.actions.fileInfo')}{name && ` \u00b7 ${name}`}
    </div>
  )
}
export interface VideoWindowReceiptProps {
  url: string
  videoWindow: VideoWindowSelection
  fileName?: string | null
  className?: string
}

/**
 * Compact receipt for a perceived slice of a video file.
 *
 * The selection is a window into the original file, not the file itself, so the
 * receipt names the selected modality and range and opens the original through
 * the existing safe link surface instead of mounting a full-file player.
 */
export function VideoWindowReceipt({ url, videoWindow, fileName, className }: VideoWindowReceiptProps) {
  const { t } = useTranslation()
  const selectionLabel = videoWindowLabel(videoWindow, t)
  const openLabel = t('chat.videoWindow.openOriginal')
  const isAudioOnly = videoWindow.modalities.length > 0 && videoWindow.modalities.every((entry) => entry === 'audio')

  return (
    <span
      data-video-window="true"
      data-video-window-modalities={videoWindow.modalities.join(',')}
      className={clsx(
        'inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 px-0.5 py-0.5 text-[11.5px] leading-4 text-ide-text',
        className
      )}
      title={fileName || url}
    >
      <span aria-hidden="true" className="shrink-0 text-ide-muted">
        {isAudioOnly ? <AudioLines size={13} /> : <Clapperboard size={13} />}
      </span>
      <span className="min-w-0 font-medium tabular-nums [overflow-wrap:anywhere]">{selectionLabel}</span>
      <ExternalViewportLink
        href={url}
        className="ml-auto inline-flex shrink-0 items-center gap-1 rounded px-0.5 py-0.5 text-[11px] font-medium text-ide-muted transition-colors hover:text-ide-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]"
        aria-label={`${openLabel}: ${selectionLabel}`}
        title={url}
      >
        {openLabel}
        <ExternalLink size={11} />
      </ExternalViewportLink>
    </span>
  )
}
