/**
 * ToolCall MediaStyle - Specialized rendering for image/video/audio outputs
 */
import { memo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { AudioCard } from '../../../common/markdown/renderers/MediaEmbedRenderer'
import MediaPreviewSkeleton from '../MediaPreviewSkeleton'
import { resolveToolSkeletonState } from './skeletonState'
import { ToolCallFamilyCanvas, ToolCallFamilySignals } from './toolCallVisualGrammar'
import { ToolResultMediaCarousel } from './ToolResultMediaCarousel'
import type { ToolResultMediaPreview } from './resultRender'

/** Saved image data */
interface SavedImage {
  image_id?: string
  [key: string]: unknown
}

/** Saved video data */
interface SavedVideo {
  video_id?: string
  [key: string]: unknown
}

/** Saved audio data */
interface SavedAudio {
  audio_id?: string
  [key: string]: unknown
}

/** Media block data */
export interface MediaBlock {
  status?: 'running' | 'completed' | 'error' | string
  outputType?: 'image' | 'video' | 'audio' | string
  renderSlot?: 'tool_call' | 'skeleton' | 'tool_output' | string
  completed?: boolean
  preview?: string
  progress?: number
  statusMessage?: string
  estimatedTime?: number
  startTime?: number
  savedImages?: SavedImage[]
  savedVideos?: SavedVideo[]
  savedAudios?: SavedAudio[]
  [key: string]: unknown
}

/** Component props */
export interface MediaStyleProps {
  block: MediaBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

function renderMediaShell(
  title: string,
  signals: string[],
  status: 'running' | 'done' | 'error' | 'interrupted',
  content: ReactNode,
  {
    expanded = true,
    canExpand = false,
    onToggle,
  }: {
    expanded?: boolean
    canExpand?: boolean
    onToggle?: () => void
  } = {}
) {
  const readySignal = signals[0] || 'media ready'

  return (
    <div className="rounded-lg bg-ide-bg/[0.16] px-2.5 py-2">
      <div className="flex items-start gap-2">
        <ToolCallFamilyCanvas family="execution" status={status} className="mt-0.5" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-[11px] font-medium text-ide-text">{title}</span>
            <span className="text-[10px]">·</span>
            <span className="text-[11px] text-ide-muted">{readySignal}</span>
          </div>
          {canExpand && !expanded ? (
            <button
              type="button"
              onClick={onToggle}
              aria-label={`${title}: ${readySignal}. Expand for preview and download`}
              title="Expand for preview and download"
              className="mt-1 inline-flex max-w-full items-center gap-2 rounded-full bg-[var(--accent-palette-surface-soft)] px-2.5 py-1 text-left text-[11px] transition-colors hover:bg-[var(--accent-palette-tag-bg)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--status-success-text)]" />
              <span className="shrink-0 font-medium">Ready</span>
              <span className="min-w-0 truncate text-ide-muted">Expand for preview and download</span>
            </button>
          ) : (
            <ToolCallFamilySignals family="execution" items={signals.slice(1)} />
          )}
        </div>
        {canExpand && (
          <button
            type="button"
            onClick={onToggle}
            aria-label={expanded ? `Hide ${title}` : `View ${title}`}
            title={expanded ? 'Hide media result' : 'View media result'}
            className="mt-0.5 rounded-md p-1 text-ide-muted transition-colors hover:text-ide-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/35"
          >
            {expanded ? <span aria-hidden="true">⌄</span> : <span aria-hidden="true">›</span>}
          </button>
        )}
      </div>
      {expanded ? <div className="mt-2">{content}</div> : null}
    </div>
  )
}

function MediaStyle({ block, expanded: propExpanded, setExpanded: propSetExpanded }: MediaStyleProps) {
  const [localExpanded, setLocalExpanded] = useState(false)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const skeletonState = resolveToolSkeletonState(block)
  const resolvedSkeletonOutputType = skeletonState.skeletonKind === 'default' ? undefined : skeletonState.skeletonKind
  const status = skeletonState.status
  const mediaTypeLabel = typeof block.outputType === 'string' && block.outputType.trim() ? block.outputType : 'media'

  // Show media skeleton when execution is still active (status-based fallback)
  if (skeletonState.showSkeleton) {
    return (
      <div className="py-2">
        {renderMediaShell('Media output', [mediaTypeLabel, skeletonState.skeletonKind || 'pending'], status, (
          <MediaPreviewSkeleton
            outputType={resolvedSkeletonOutputType}
            preview={block.preview}
            progress={block.progress}
            status={block.status}
            statusMessage={block.statusMessage}
            estimatedTime={block.estimatedTime}
            startTime={block.startTime}
          />
        ))}
      </div>
    )
  }

  // Render saved images
  if (block.outputType === 'image' && block.savedImages?.length) {
    return (
      <div className="py-2">
        {renderMediaShell(
          'Image output',
          [`${block.savedImages.length} image${block.savedImages.length > 1 ? 's' : ''}`],
          status,
          <ToolResultMediaCarousel
            previews={block.savedImages
              .filter((img) => typeof img.image_id === 'string' && img.image_id.trim().length > 0)
              .map((img, idx): ToolResultMediaPreview => ({
                kind: 'image',
                url: `/api/v1/image-search/assets/${img.image_id}`,
                fileName: `generated-image-${idx + 1}.png`,
                mimeType: 'image/png',
                label: `generated-image-${idx + 1}.png`,
                sourceText: null,
              }))}
            ariaLabel="Generated image previews"
          />,
          {
            expanded,
            canExpand: true,
            onToggle: () => setExpanded?.(!expanded),
          }
        )}
      </div>
    )
  }

  // Render saved videos
  if (block.outputType === 'video' && block.savedVideos?.length) {
    return (
      <div className="py-2">
        {renderMediaShell(
          'Video output',
          [`${block.savedVideos.length} video${block.savedVideos.length > 1 ? 's' : ''}`],
          status,
          <ToolResultMediaCarousel
            previews={block.savedVideos
              .filter((vid) => typeof vid.video_id === 'string' && vid.video_id.trim().length > 0)
              .map((vid, idx): ToolResultMediaPreview => ({
                kind: 'video',
                url: `/api/v1/video-search/assets/${vid.video_id}`,
                fileName: `generated-video-${idx + 1}.mp4`,
                mimeType: 'video/mp4',
                label: `generated-video-${idx + 1}.mp4`,
                sourceText: null,
              }))}
            ariaLabel="Generated video previews"
          />,
          {
            expanded,
            canExpand: true,
            onToggle: () => setExpanded?.(!expanded),
          }
        )}
      </div>
    )
  }

  if (block.outputType === 'audio' && block.savedAudios?.length) {
    return (
      <div className="py-2">
        {renderMediaShell(
          'Audio output',
          [`${block.savedAudios.length} audio${block.savedAudios.length > 1 ? 's' : ''}`],
          status,
          <div className="grid gap-2">
            {block.savedAudios.map((audio, idx) => (
              <AudioCard
                key={audio.audio_id || idx}
                url={`/api/v1/audio-search/assets/${audio.audio_id}`}
                fileName={`generated-audio-${idx + 1}.mp3`}
                mimeType="audio/mpeg"
                className="my-0"
              />
            ))}
          </div>,
          {
            expanded,
            canExpand: true,
            onToggle: () => setExpanded?.(!expanded),
          }
        )}
      </div>
    )
  }

  // Fallback: return null if no media to show
  return null
}

export default memo(MediaStyle)
