/** PreviewRenderer - multi-modal preview viewport slot facade */
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type WheelEvent,
} from 'react'

import useStore from '../../../stores/useStore'
import PreviewAnnotationOverlay from './preview/PreviewAnnotationOverlay'
import PreviewCanvas from './preview/PreviewCanvas'
import { buildPreviewViewportContextEnvelope } from './preview/contextAuthoring'
import { preparePreviewSelectionState } from './preview/fileSelection'
import PreviewLiveSurface from './preview/PreviewLiveSurface'
import PreviewToolbar from './preview/PreviewToolbar'
import TextPreviewBody from './preview/TextPreviewBody'
import { MEDIA_ICONS } from './preview/constants'
import { toPreviewStateFromLiveItem } from './preview/live'
import type { PreviewRendererProps, PreviewState } from './preview/types'
import { usePreviewLiveMediaSubscription } from './preview/usePreviewLiveMediaSubscription'
import { usePreviewEditingController } from './preview/usePreviewEditingController'
import { useIngressMediaSource } from './preview/useIngressMediaSource'
import { usePreviewTextContent } from './preview/usePreviewTextContent'
import {
  asNumber,
  asString,
  getFileNameFromPath,
  inferMediaType,
  resolvePreviewIngressPath,
  resolvePreviewMediaSource,
} from './preview/utils'

function PreviewRenderer({ instance }: PreviewRendererProps) {
  const updateViewportState = useStore((state) => state.updateViewportState)
  const [playing, setPlaying] = useState(false)
  const [muted, setMuted] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [mediaDuration, setMediaDuration] = useState<number | null>(null)
  const [reloadVersion, setReloadVersion] = useState(0)
  const [isDragOver, setIsDragOver] = useState(false)
  const [annotationMode, setAnnotationMode] = useState(false)
  const mediaRef = useRef<HTMLVideoElement | HTMLAudioElement | null>(null)
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const dragCounterRef = useRef(0)
  const objectUrlRef = useRef<string | null>(null)
  const editing = usePreviewEditingController()

  const baseState = (instance.state || {}) as PreviewState
  const isCanvasScopedPreview = Boolean(
    asString((baseState as Record<string, unknown>).canvas_node_id)
    || asString((baseState as Record<string, unknown>).canvas_scope_key)
  )
  const {
    activeItem,
    activeItemId,
    boundAiName,
    canResumeLive,
    effectiveLayout,
    layoutPreference,
    liveEnabled,
    liveItems,
    pauseLive,
    resumeLive,
    selectLiveItem,
    setLiveLayout,
  } = usePreviewLiveMediaSubscription({ instanceId: instance.id, state: baseState, updateViewportState })

  const state = useMemo<PreviewState>(() => {
    if (!liveEnabled || !activeItem) return baseState
    return {
      ...baseState,
      ...toPreviewStateFromLiveItem(activeItem),
    }
  }, [activeItem, baseState, liveEnabled])

  const filePath = asString(state.file_path) || asString(state.filePath)
  const sourceUrl = asString(state.url)
  const dataUrl = asString(state.data_url)
  const mimeType = asString(state.mime_type) || asString(state.mimeType)
  const base64 = asString(state.base64)
  const inlineMarkdown = asString(state.markdown_content)
  const inlineText = asString(state.text_content)
  const fileSize = asNumber(state.file_size) ?? asNumber(state.fileSize) ?? undefined
  const dimensions = (state.dimensions && typeof state.dimensions === 'object')
    ? state.dimensions
    : null
  const width = asNumber(state.width) ?? asNumber(dimensions?.width) ?? undefined
  const height = asNumber(state.height) ?? asNumber(dimensions?.height) ?? undefined
  const durationFromState = asNumber(state.duration)

  const fileName = useMemo(() => {
    if (activeItem?.title) return activeItem.title
    const viewportTitle = typeof instance.title === 'string' && instance.title.trim().length > 0
      ? instance.title.trim()
      : null
    return viewportTitle || getFileNameFromPath(filePath) || getFileNameFromPath(sourceUrl) || 'Preview'
  }, [activeItem?.title, filePath, instance.title, sourceUrl])

  const mediaType = useMemo(() => inferMediaType({
    explicitType: asString(state.media_type) || asString(state.mediaType),
    mimeType,
    fileName,
  }), [fileName, mimeType, state.mediaType, state.media_type])

  const resolvedMediaSrc = useMemo(() => resolvePreviewMediaSource({
    dataUrl,
    base64,
    mimeType,
    sourceUrl,
    filePath,
  }), [base64, dataUrl, filePath, mimeType, sourceUrl])

  // A local path cannot be rendered as file:// from an http(s) document, so every
  // local source that renders through mediaSrc is read via the authenticated
  // file-browser API. Text/markdown/office previews keep their own readers.
  const ingressPath = useMemo(() => resolvePreviewIngressPath({
    mediaType,
    sourceUrl,
    filePath,
    hasInlineMedia: Boolean(dataUrl || base64),
    fileOpenIngress: Boolean((state as Record<string, unknown>).file_open_ingress),
  }), [base64, dataUrl, filePath, mediaType, sourceUrl, state])
  const ingressMedia = useIngressMediaSource(ingressPath, Boolean(ingressPath), reloadVersion)
  const mediaSrc = ingressMedia.loading || ingressMedia.error || ingressMedia.url
    ? ingressMedia.url : resolvedMediaSrc

  const {
    textLoading,
    textError,
    hasTextContent,
    canRenderMarkdown,
    textPreview,
    clearCachedText,
  } = usePreviewTextContent({ filePath, mediaType, inlineMarkdown, inlineText, reloadVersion })

  const resolvedDuration = durationFromState ?? mediaDuration ?? undefined
  const MediaIcon = MEDIA_ICONS[mediaType]
  const isGridPresentation = effectiveLayout === 'grid' && liveItems.length > 1
  const showLiveWaitingState = liveEnabled && liveItems.length === 0 && !mediaSrc && !hasTextContent
  const hasPreviewContext = Boolean(mediaSrc || hasTextContent || base64 || dataUrl || sourceUrl || filePath)

  const resetPlaybackUIState = useCallback(() => {
    setMuted(false)
    setPlaying(false)
    setCurrentTime(0)
    setMediaDuration(null)
    editing.resetEditingHistory()
  }, [editing.resetEditingHistory])

  const revokeObjectUrl = useCallback(() => {
    if (!objectUrlRef.current) return
    URL.revokeObjectURL(objectUrlRef.current)
    objectUrlRef.current = null
  }, [])

  useEffect(() => () => { revokeObjectUrl() }, [revokeObjectUrl])
  const openSelectedFile = useCallback(async (selectedFile: File | null) => {
    if (!selectedFile) return
    revokeObjectUrl()
    const { nextState, objectUrl } = await preparePreviewSelectionState(selectedFile as File & { path?: string })
    objectUrlRef.current = objectUrl
    updateViewportState(instance.id, nextState)
    resetPlaybackUIState()
    setReloadVersion((prev) => prev + 1)
  }, [instance.id, resetPlaybackUIState, revokeObjectUrl, updateViewportState])
  useEffect(() => {
    const media = mediaRef.current
    if (!media) return

    const handleTimeUpdate = () => setCurrentTime(media.currentTime)
    const handleEnded = () => setPlaying(false)
    const handlePlay = () => setPlaying(true)
    const handlePause = () => setPlaying(false)
    const handleLoadedMetadata = () => {
      if (Number.isFinite(media.duration)) {
        setMediaDuration(media.duration)
      }
    }

    media.addEventListener('timeupdate', handleTimeUpdate)
    media.addEventListener('ended', handleEnded)
    media.addEventListener('play', handlePlay)
    media.addEventListener('pause', handlePause)
    media.addEventListener('loadedmetadata', handleLoadedMetadata)

    return () => {
      media.removeEventListener('timeupdate', handleTimeUpdate)
      media.removeEventListener('ended', handleEnded)
      media.removeEventListener('play', handlePlay)
      media.removeEventListener('pause', handlePause)
      media.removeEventListener('loadedmetadata', handleLoadedMetadata)
    }
  }, [mediaSrc, mediaType, reloadVersion])
  useEffect(() => {
    if (!hasPreviewContext) {
      updateViewportState(instance.id, { chat_context_candidate: null })
      return
    }

    const { viewportContext } = buildPreviewViewportContextEnvelope({ instanceId: instance.id, fileName, filePath, sourceUrl, mediaSrc, dataUrl, base64, mimeType, mediaType, width, height, fileSize, liveEnabled, liveItemCount: liveItems.length })

    updateViewportState(instance.id, { chat_context_candidate: viewportContext })
  }, [base64, dataUrl, fileName, filePath, fileSize, hasPreviewContext, height, instance.id, liveEnabled, liveItems.length, mediaSrc, mediaType, mimeType, sourceUrl, updateViewportState, width])
  const handleRefresh = useCallback(() => {
    clearCachedText(filePath)
    setReloadVersion((prev) => prev + 1)
    setPlaying(false)
    setCurrentTime(0)
    setMediaDuration(null)
  }, [clearCachedText, filePath])

  const onCanvasWheel = useCallback((event: WheelEvent<HTMLDivElement>) => {
    editing.handleMediaWheel(event, mediaType)
  }, [editing.handleMediaWheel, mediaType])
  const togglePlay = useCallback(() => {
    const media = mediaRef.current
    if (!media) return
    if (media.paused) {
      void media.play().catch(() => setPlaying(false))
      return
    }
    media.pause()
  }, [])

  const toggleMute = useCallback(() => {
    const media = mediaRef.current
    if (!media) return
    media.muted = !media.muted
    setMuted(media.muted)
  }, [])

  const handleDownload = useCallback(() => {
    if (textPreview.preview && !mediaSrc) {
      const blob = new Blob([textPreview.preview], { type: mimeType || 'text/plain;charset=utf-8' })
      const objectUrl = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = objectUrl
      link.download = fileName
      document.body.appendChild(link)
      link.click()
      document.body.removeChild(link)
      URL.revokeObjectURL(objectUrl)
      return
    }

    if (!mediaSrc) return

    const link = document.createElement('a')
    link.href = mediaSrc
    link.download = fileName
    link.rel = 'noopener noreferrer'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  }, [fileName, mediaSrc, mimeType, textPreview.preview])

  const handleDragEnter = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    if (!event.dataTransfer.types.includes('Files')) return
    dragCounterRef.current += 1
    setIsDragOver(true)
  }, [])

  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    if (event.dataTransfer.types.includes('Files')) {
      event.dataTransfer.dropEffect = 'copy'
    }
  }, [])

  const handleDragLeave = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1)
    if (dragCounterRef.current === 0) {
      setIsDragOver(false)
    }
  }, [])

  const handleDrop = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    dragCounterRef.current = 0
    setIsDragOver(false)

    const droppedFile = event.dataTransfer.files?.[0]
    if (!droppedFile) return
    void openSelectedFile(droppedFile)
  }, [openSelectedFile])

  const handleChooseFileClick = useCallback(() => fileInputRef.current?.click(), [])

  const handleFileInputChange = useCallback((event: ChangeEvent<HTMLInputElement>) => {
    const selectedFile = event.target.files?.[0] || null
    event.currentTarget.value = ''
    void openSelectedFile(selectedFile)
  }, [openSelectedFile])

  const toggleLive = useCallback(() => {
    if (liveEnabled) {
      pauseLive()
      return
    }
    resumeLive()
  }, [liveEnabled, pauseLive, resumeLive])

  const toggleAnnotationMode = useCallback(() => {
    setAnnotationMode((value) => !value)
  }, [])

  return (
    <div
      ref={editing.shellRef}
      className="preview-viewport-shell flex h-full min-h-0 flex-col outline-none"
      tabIndex={0}
      onKeyDown={editing.handlePreviewKeyDown}
      onPointerDownCapture={editing.focusPreviewShell}
    >
      <PreviewToolbar
        MediaIcon={MediaIcon}
        boundAiName={boundAiName}
        canResumeLive={canResumeLive}
        compactByDefault={isCanvasScopedPreview}
        cropPreset={editing.cropPreset}
        displayMode={editing.displayMode}
        fileName={fileName}
        fileSize={fileSize}
        flipX={editing.flipX}
        flipY={editing.flipY}
        hasTextContent={hasTextContent}
        isEdited={editing.isEdited}
        layoutPreference={layoutPreference}
        liveEnabled={liveEnabled}
        liveItemCount={liveItems.length}
        mediaSrc={mediaSrc}
        mediaType={mediaType}
        muted={muted}
        annotationColor={editing.annotationColor}
        annotationMode={annotationMode}
        annotationSize={editing.annotationSize}
        annotationTool={editing.annotationTool}
        hasAnnotations={editing.hasAnnotations}
        canRedo={editing.canRedo}
        canUndo={editing.canUndo}
        playing={playing}
        showPresentationControls={!isGridPresentation}
        zoom={editing.zoom}
        onDownload={handleDownload}
        onAnnotationColorChange={editing.setAnnotationColor}
        onAnnotationSizeChange={editing.setAnnotationSize}
        onAnnotationToolChange={editing.setAnnotationTool}
        onClearAnnotations={editing.clearAnnotations}
        onFlipHorizontal={editing.flipHorizontal}
        onFlipVertical={editing.flipVertical}
        onRefresh={handleRefresh}
        onResetView={editing.resetView}
        onRotate={editing.rotate}
        onSetCropPreset={editing.setCropPreset}
        onSetDisplayMode={editing.setDisplayMode}
        onSetLiveLayout={setLiveLayout}
        onToggleLive={toggleLive}
        onToggleAnnotationMode={toggleAnnotationMode}
        onRedo={editing.redo}
        onUndo={editing.undo}
        onToggleMute={toggleMute}
        onTogglePlay={togglePlay}
        onZoomIn={editing.zoomIn}
        onZoomOut={editing.zoomOut}
        onZoomReset={editing.zoomReset}
      />

      <div
        className="preview-viewport-body relative min-h-0 flex-1 overflow-hidden"
        onDragEnter={handleDragEnter}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        {ingressMedia.loading || ingressMedia.error ? (
          <div className="flex h-full items-center justify-center p-4 text-sm text-ide-muted" role={ingressMedia.error ? 'alert' : 'status'}>
            {ingressMedia.error || 'Loading local file…'}
          </div>
        ) : showLiveWaitingState ? (
          <div className="flex h-full items-center justify-center p-4">
            <div
              className="w-full max-w-xl rounded-2xl border px-6 py-10 text-center"
              style={{
                borderColor: 'var(--viewport-divider)',
                backgroundColor: 'var(--viewport-surface)',
              }}
            >
              <div className="mb-2 text-base font-medium text-ide-text">Bound AI media will appear here</div>
              <div className="text-sm text-ide-muted">
                생성 이벤트는 갤러리와 같이 구독되고, 여러 결과가 오면 자동으로 grid로 전환됩니다.
              </div>
              <button
                type="button"
                onClick={handleChooseFileClick}
                className="mt-4 rounded px-3 py-1.5 text-sm hover:bg-ide-hover"
              >
                파일로 수동 미리보기
              </button>
            </div>
          </div>
        ) : (
          <PreviewLiveSurface
            activeItemId={activeItemId}
            items={liveItems}
            layout={effectiveLayout}
            onSelectItem={selectLiveItem}
          >
            <div className="flex h-full w-full min-h-0 items-center justify-center">
              <PreviewCanvas
                cropPreset={editing.cropPreset}
                displayMode={editing.displayMode}
                flipX={editing.flipX}
                flipY={editing.flipY}
                mediaType={mediaType}
                mediaSrc={mediaSrc}
                fileName={fileName}
                filePath={filePath}
                mimeType={mimeType}
                mediaOffset={editing.mediaOffset}
                zoom={editing.zoom}
                rotation={editing.rotation}
                muted={muted}
                currentTime={currentTime}
                resolvedDuration={resolvedDuration}
                reloadVersion={reloadVersion}
                mediaRef={mediaRef}
                textLoading={textLoading}
                mediaLoading={ingressMedia.loading}
                hasTextContent={hasTextContent}
                onChooseFileClick={handleChooseFileClick}
                onMediaOffsetCommit={editing.handleMediaOffsetCommit}
                onMediaWheel={onCanvasWheel}
                textBody={(
                  <TextPreviewBody
                    textLoading={textLoading}
                    textError={textError}
                    hasTextContent={hasTextContent}
                    canRenderMarkdown={canRenderMarkdown}
                    textPreview={textPreview}
                  />
                )}
              />
            </div>
          </PreviewLiveSurface>
        )}

        <PreviewAnnotationOverlay
          active={annotationMode}
          color={editing.annotationColor}
          size={editing.annotationSize}
          strokes={editing.annotationStrokes}
          tool={editing.annotationTool}
          onCommitStroke={editing.commitAnnotationStroke}
        />

        {annotationMode && (
          <div
            className="pointer-events-none absolute bottom-3 left-1/2 z-30 -translate-x-1/2 rounded-full border px-3 py-1 text-xs backdrop-blur"
            style={{
              backgroundColor: 'var(--viewport-chrome)',
              borderColor: 'var(--viewport-divider)',
              color: 'var(--viewport-foreground-muted)',
            }}
          >
            Markup layer active · preview interaction is paused
          </div>
        )}

        {isDragOver && (
          <div
            className="pointer-events-none absolute inset-0 flex items-center justify-center border-2 border-dashed"
            style={{ backgroundColor: 'var(--viewport-drop-overlay)' }}
          >
            <div className="label-surface rounded px-3 py-2 text-sm text-ide-text">
              파일을 놓으면 Preview가 교체됩니다
            </div>
          </div>
        )}
      </div>

      <input ref={fileInputRef} type="file" className="hidden" onChange={handleFileInputChange} />

    </div>
  )
}

export default memo(PreviewRenderer)
