import { useState, type ElementType, type ReactNode } from 'react'
import {
  ChevronDown,
  ChevronUp,
  Download,
  Eraser,
  Highlighter,
  Pause,
  Pencil,
  Play,
  Redo2,
  RefreshCw,
  RotateCw,
  Undo2,
  SlidersHorizontal,
  Volume2,
  VolumeX,
  ZoomIn,
  ZoomOut,
} from 'lucide-react'

import {
  formatPreviewCropPresetLabel,
  formatPreviewDisplayModeLabel,
  formatSize,
} from './utils'
import type {
  MediaType,
  PreviewCropPreset,
  PreviewDisplayMode,
  PreviewLiveLayout,
} from './types'
import type { PreviewAnnotationTool } from './usePreviewAnnotations'

interface PreviewToolbarProps {
  MediaIcon: ElementType
  boundAiName?: string
  canResumeLive: boolean
  compactByDefault?: boolean
  cropPreset: PreviewCropPreset
  displayMode: PreviewDisplayMode
  fileName: string
  fileSize?: number
  flipX: boolean
  flipY: boolean
  hasTextContent: boolean
  isEdited: boolean
  layoutPreference: PreviewLiveLayout
  liveEnabled: boolean
  liveItemCount: number
  mediaSrc: string | null
  mediaType: MediaType
  muted: boolean
  annotationColor: string
  annotationMode: boolean
  annotationSize: number
  annotationTool: PreviewAnnotationTool
  hasAnnotations: boolean
  canRedo: boolean
  canUndo: boolean
  playing: boolean
  showPresentationControls: boolean
  zoom: number
  onDownload: () => void
  onAnnotationColorChange: (color: string) => void
  onAnnotationSizeChange: (size: number) => void
  onAnnotationToolChange: (tool: PreviewAnnotationTool) => void
  onClearAnnotations: () => void
  onFlipHorizontal: () => void
  onFlipVertical: () => void
  onRefresh: () => void
  onResetView: () => void
  onRotate: () => void
  onSetCropPreset: (preset: PreviewCropPreset) => void
  onSetDisplayMode: (mode: PreviewDisplayMode) => void
  onSetLiveLayout: (layout: PreviewLiveLayout) => void
  onToggleLive: () => void
  onToggleAnnotationMode: () => void
  onRedo: () => void
  onUndo: () => void
  onToggleMute: () => void
  onTogglePlay: () => void
  onZoomIn: () => void
  onZoomOut: () => void
  onZoomReset: () => void
}

const ANNOTATION_COLORS = ['#f97316', '#ef4444', '#eab308', '#22c55e', '#38bdf8', '#a855f7', '#f8fafc']

const ANNOTATION_TOOLS: Array<{ tool: PreviewAnnotationTool; label: string; icon: ElementType }> = [
  { tool: 'pen', label: 'Pen', icon: Pencil },
  { tool: 'highlighter', label: 'Highlighter', icon: Highlighter },
  { tool: 'eraser', label: 'Eraser', icon: Eraser },
]

interface SegmentButtonProps {
  active: boolean
  compact?: boolean
  label: string
  onClick: () => void
}

function SegmentButton({ active, compact = false, label, onClick }: SegmentButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="shrink-0 rounded px-2 py-0.5 text-xs transition-colors hover:bg-ide-hover"
      style={{
        backgroundColor: active ? 'var(--viewport-accent-muted)' : 'transparent',
        color: active ? 'var(--viewport-accent-text)' : 'var(--viewport-foreground-muted)',
        fontSize: compact ? '11px' : undefined,
      }}
    >
      {label}
    </button>
  )
}

function IconButton({
  children,
  disabled,
  label,
  onClick,
}: {
  children: ReactNode
  disabled?: boolean
  label: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="shrink-0 rounded p-1.5 text-ide-text transition-colors hover:bg-ide-hover disabled:opacity-30"
      title={label}
      aria-label={label}
    >
      {children}
    </button>
  )
}

function PreviewToolbar({
  MediaIcon,
  boundAiName,
  canResumeLive,
  compactByDefault = false,
  cropPreset,
  displayMode,
  fileName,
  fileSize,
  flipX,
  flipY,
  hasTextContent,
  isEdited,
  layoutPreference,
  liveEnabled,
  liveItemCount,
  mediaSrc,
  mediaType,
  muted,
  annotationColor,
  annotationMode,
  annotationSize,
  annotationTool,
  hasAnnotations,
  canRedo,
  canUndo,
  playing,
  showPresentationControls,
  zoom,
  onDownload,
  onAnnotationColorChange,
  onAnnotationSizeChange,
  onAnnotationToolChange,
  onClearAnnotations,
  onFlipHorizontal,
  onFlipVertical,
  onRefresh,
  onResetView,
  onRotate,
  onSetCropPreset,
  onSetDisplayMode,
  onSetLiveLayout,
  onToggleLive,
  onToggleAnnotationMode,
  onRedo,
  onUndo,
  onToggleMute,
  onTogglePlay,
  onZoomIn,
  onZoomOut,
  onZoomReset,
}: PreviewToolbarProps) {
  const [controlsOpen, setControlsOpen] = useState(() => !compactByDefault)
  const canEditViewport = showPresentationControls && (mediaType === 'image' || mediaType === 'video')
  const fileSizeLabel = formatSize(fileSize)
  const statusChips = [
    fileSizeLabel || null,
    isEdited ? 'edited' : null,
    hasAnnotations ? 'marked' : null,
    liveEnabled ? (liveItemCount > 0 ? `live ${liveItemCount}` : 'live wait') : null,
    boundAiName || null,
  ].filter((chip): chip is string => Boolean(chip))

  const handleAnnotationToggle = () => {
    if (!annotationMode) setControlsOpen(true)
    onToggleAnnotationMode()
  }

  return (
    <div
      className="shrink-0 border-b"
      style={{
        backgroundColor: 'var(--viewport-chrome)',
        borderColor: 'var(--viewport-divider)',
      }}
    >
      <div className="flex min-h-9 items-center gap-2 px-2 py-1">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <MediaIcon size={14} className="shrink-0 text-ide-accent" />
          <span className="min-w-0 truncate text-xs font-medium text-ide-text" title={fileName}>{fileName}</span>
          <div className="hidden min-w-0 items-center gap-1 overflow-hidden md:flex">
            {statusChips.slice(0, 3).map((chip) => (
              <span
                key={String(chip)}
                className="shrink-0 rounded px-1.5 py-0.5 text-[10px]"
                style={{ backgroundColor: 'var(--viewport-muted-surface)', color: 'var(--viewport-foreground-muted)' }}
              >
                {chip}
              </span>
            ))}
          </div>
        </div>

        {canResumeLive && (
          <button
            type="button"
            onClick={onToggleLive}
            className="shrink-0 rounded px-2 py-1 text-[11px] transition-colors hover:bg-ide-hover"
            title={liveEnabled ? 'Pause live media subscription' : 'Resume live media subscription'}
          >
            {liveEnabled ? 'Pause' : 'Resume'}
          </button>
        )}

        {canEditViewport && (
          <>
            <SegmentButton active={displayMode === 'fit'} compact label={formatPreviewDisplayModeLabel('fit')} onClick={() => onSetDisplayMode('fit')} />
            <button type="button" onClick={onZoomReset} className="shrink-0 rounded px-2 py-0.5 text-xs text-ide-text hover:bg-ide-hover" title="Reset zoom">
              {zoom}%
            </button>
          </>
        )}

        <IconButton label="Refresh preview" onClick={onRefresh}>
          <RefreshCw size={14} />
        </IconButton>
        <IconButton label="Download" onClick={onDownload} disabled={!mediaSrc && !hasTextContent}>
          <Download size={14} />
        </IconButton>
        <IconButton label="Undo preview edit (Ctrl+Z)" onClick={onUndo} disabled={!canUndo}>
          <Undo2 size={14} />
        </IconButton>
        <IconButton label="Redo preview edit (Ctrl+Shift+Z)" onClick={onRedo} disabled={!canRedo}>
          <Redo2 size={14} />
        </IconButton>
        <button
          type="button"
          onClick={handleAnnotationToggle}
          className="shrink-0 rounded p-1.5 text-ide-text transition-colors hover:bg-ide-hover"
          title={annotationMode ? 'Turn off markup layer' : 'Turn on markup layer'}
          aria-label={annotationMode ? 'Turn off markup layer' : 'Turn on markup layer'}
          aria-pressed={annotationMode}
          style={{
            backgroundColor: annotationMode ? 'var(--viewport-accent-muted)' : undefined,
            color: annotationMode ? 'var(--viewport-accent-text)' : undefined,
          }}
        >
          <Pencil size={14} />
        </button>
        <button
          type="button"
          onClick={() => setControlsOpen((value) => !value)}
          className="shrink-0 rounded p-1.5 text-ide-text transition-colors hover:bg-ide-hover"
          title={controlsOpen ? 'Hide preview controls' : 'Show preview controls'}
          aria-label={controlsOpen ? 'Hide preview controls' : 'Show preview controls'}
          aria-expanded={controlsOpen}
        >
          {controlsOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </button>
      </div>

      {controlsOpen && (
        <div className="flex flex-wrap items-center gap-1 px-2 pb-2 text-xs">
          {liveItemCount > 1 && (
            <div className="flex min-w-0 items-center gap-1 rounded px-1 py-0.5">
              <SlidersHorizontal size={12} className="text-ide-muted" />
              <SegmentButton active={layoutPreference === 'auto'} label="Auto" onClick={() => onSetLiveLayout('auto')} />
              <SegmentButton active={layoutPreference === 'single'} label="Single" onClick={() => onSetLiveLayout('single')} />
              <SegmentButton active={layoutPreference === 'grid'} label="Grid" onClick={() => onSetLiveLayout('grid')} />
            </div>
          )}

          {(annotationMode || hasAnnotations) && (
            <div className="flex min-w-0 items-center gap-1 rounded px-1 py-0.5">
              <span className="px-1 text-[11px] text-ide-muted">Markup</span>
              {ANNOTATION_TOOLS.map(({ tool, label, icon: ToolIcon }) => (
                <button
                  key={tool}
                  type="button"
                  onClick={() => onAnnotationToolChange(tool)}
                  className="shrink-0 rounded p-1.5 transition-colors hover:bg-ide-hover"
                  title={label}
                  aria-label={label}
                  aria-pressed={annotationTool === tool}
                  style={{
                    backgroundColor: annotationTool === tool ? 'var(--viewport-accent-muted)' : 'transparent',
                    color: annotationTool === tool ? 'var(--viewport-accent-text)' : 'var(--viewport-foreground-muted)',
                  }}
                >
                  <ToolIcon size={14} />
                </button>
              ))}
              <div className="mx-1 h-4 w-px bg-ide-border" />
              {ANNOTATION_COLORS.map((swatch) => (
                <button
                  key={swatch}
                  type="button"
                  onClick={() => onAnnotationColorChange(swatch)}
                  className="h-4 w-4 shrink-0 rounded-full border transition-transform hover:scale-110"
                  title={`Markup color ${swatch}`}
                  aria-label={`Markup color ${swatch}`}
                  aria-pressed={annotationColor === swatch}
                  style={{
                    backgroundColor: swatch,
                    borderColor: annotationColor === swatch ? 'var(--viewport-accent-text)' : 'var(--viewport-divider)',
                    boxShadow: annotationColor === swatch ? '0 0 0 2px var(--viewport-accent-muted)' : undefined,
                  }}
                />
              ))}
              <label className="flex items-center gap-1 px-1 text-[11px] text-ide-muted">
                {annotationSize}px
                <input
                  type="range"
                  min={2}
                  max={48}
                  value={annotationSize}
                  onChange={(event) => onAnnotationSizeChange(Number(event.currentTarget.value))}
                  className="h-1 w-16"
                  style={{ accentColor: 'var(--accent-primary)' }}
                  aria-label="Markup brush size"
                />
              </label>
              <IconButton label="Clear markup layer" onClick={onClearAnnotations} disabled={!hasAnnotations}>
                <Eraser size={14} />
              </IconButton>
            </div>
          )}

          {canEditViewport && (
            <>
              <div className="flex min-w-0 items-center gap-1 rounded px-1 py-0.5">
                <SegmentButton active={displayMode === 'fit'} compact label={formatPreviewDisplayModeLabel('fit')} onClick={() => onSetDisplayMode('fit')} />
                <SegmentButton active={displayMode === 'fill'} compact label={formatPreviewDisplayModeLabel('fill')} onClick={() => onSetDisplayMode('fill')} />
                <SegmentButton active={displayMode === 'pixel'} compact label={formatPreviewDisplayModeLabel('pixel')} onClick={() => onSetDisplayMode('pixel')} />
              </div>
              <div className="flex min-w-0 items-center gap-1 rounded px-1 py-0.5">
                <SegmentButton active={cropPreset === 'none'} compact label={formatPreviewCropPresetLabel('none')} onClick={() => onSetCropPreset('none')} />
                <SegmentButton active={cropPreset === 'square'} compact label={formatPreviewCropPresetLabel('square')} onClick={() => onSetCropPreset('square')} />
                <SegmentButton active={cropPreset === 'portrait'} compact label={formatPreviewCropPresetLabel('portrait')} onClick={() => onSetCropPreset('portrait')} />
                <SegmentButton active={cropPreset === 'landscape'} compact label={formatPreviewCropPresetLabel('landscape')} onClick={() => onSetCropPreset('landscape')} />
              </div>
              <div className="flex items-center gap-0.5 rounded px-1 py-0.5">
                <IconButton label="Zoom out" onClick={onZoomOut} disabled={zoom <= 25}>
                  <ZoomOut size={14} />
                </IconButton>
                <IconButton label="Zoom in" onClick={onZoomIn} disabled={zoom >= 400}>
                  <ZoomIn size={14} />
                </IconButton>
                <IconButton label="Rotate" onClick={onRotate}>
                  <RotateCw size={14} />
                </IconButton>
                <SegmentButton active={flipX} compact label="Flip H" onClick={onFlipHorizontal} />
                <SegmentButton active={flipY} compact label="Flip V" onClick={onFlipVertical} />
                <SegmentButton active={isEdited} compact label="Reset" onClick={onResetView} />
              </div>
            </>
          )}

          {showPresentationControls && (mediaType === 'video' || mediaType === 'audio') && (
            <div className="flex items-center gap-0.5 rounded px-1 py-0.5">
              <IconButton label={playing ? 'Pause' : 'Play'} onClick={onTogglePlay}>
                {playing ? <Pause size={14} /> : <Play size={14} />}
              </IconButton>
              <IconButton label={muted ? 'Unmute' : 'Mute'} onClick={onToggleMute}>
                {muted ? <VolumeX size={14} /> : <Volume2 size={14} />}
              </IconButton>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default PreviewToolbar
