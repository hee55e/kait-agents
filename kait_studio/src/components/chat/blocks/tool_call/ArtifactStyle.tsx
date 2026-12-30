/**
 * ToolCall ArtifactStyle - AI Create 아티팩트 렌더링
 *
 * create_artifact 도구의 결과를 렌더링합니다.
 * 클릭하면 Viewport에서 전체 아티팩트를 엽니다.
 *
 * Design:
 * - Success: Compact thumbnail preview (image-like)
 * - Error: Minimal, muted display
 * - Streaming: Code preview with animation
 */
import { memo, useCallback, useMemo, useState, useRef, useEffect, type MouseEvent } from 'react'
import { Sparkles, Code, FileCode, Image, GitBranch, ExternalLink, Loader2, AlertCircle, Eye, Code2, type LucideIcon } from 'lucide-react'
import { shallow } from 'zustand/shallow'
import useStore from '../../../../stores/useStore'
import { useChatViewportScope, useResolveChatViewportScopeForOpen } from '../../ChatRuntimeScopeContext'
import { applyViewportScopeState, isStateInViewportScope } from '../../core/viewportScope'
import { formatDraftMeter, projectLiveArguments, type LiveArgumentSpec } from '../../utils/liveToolArguments'
import { LiveDraftStrip } from './LiveDraftStrip'
import {
  analyzeReactArtifactRuntime,
  buildHtmlPreviewHtml,
  buildUnstyledHtmlPreviewHtml,
  buildSimpleReactPreviewHtml,
  buildMermaidPreviewHtml,
  buildSvgPreviewHtml,
  type ReactArtifactRuntimeAnalysis,
} from '../../../../utils/preview'

/** Artifact type */
export type ArtifactType = 'html' | 'react' | 'svg' | 'mermaid' | 'code' | 'app'

/** Diff stats for updates */
export interface DiffStats {
  added: number
  removed: number
}

/** Artifact data from result */
export interface ArtifactData {
  viewport_id?: string
  app_id?: string  // Logical app identifier for version switching
  artifact_type?: ArtifactType
  title?: string
  content?: string
  styles?: string
  language?: string
  error?: string
  diff_stats?: DiffStats
  preserve_author_style?: boolean
}

/** Viewport state */
interface ViewportState {
  viewport_id?: string
  app_id?: string  // Logical app identifier for version switching
  content: string
  artifactType: string
  title: string
  styles: string
  language: string
  isStreaming: boolean
  preserveAuthorStyle?: boolean
}

/** Viewport instance */
interface ViewportInstance {
  id: string
  type: string
  state?: {
    viewport_id?: string
    [key: string]: unknown
  }
}

/** Store type subset */
interface StoreState {
  createViewportInstance: (type: string, state: ViewportState, title: string) => void
  activateViewport: (id: string) => void
  viewportInstances: ViewportInstance[]
}

/** Artifact block data */
export interface ArtifactBlock {
  artifactData?: ArtifactData & {
    success?: boolean
    validation_errors?: unknown[]
    diff_stats?: DiffStats
  }
  arguments?: {
    content?: string
    artifact_type?: ArtifactType
    title?: string
    styles?: string
    language?: string
  }
  isStreaming?: boolean
  status?: 'generating' | 'completed' | 'error' | string
  partialArguments?: string
  error?: string
  [key: string]: unknown
}

/** Component props */
export interface ArtifactStyleProps {
  block: ArtifactBlock
}

// 아티팩트 타입별 아이콘
const ARTIFACT_ICONS: Record<string, LucideIcon> = {
  html: FileCode,
  react: Code,
  app: Sparkles,
  svg: Image,
  mermaid: GitBranch,
  code: Code,
}

// 아티팩트 타입별 라벨
const ARTIFACT_LABELS: Record<string, string> = {
  html: 'HTML',
  react: 'React',
  app: 'App',
  svg: 'SVG',
  mermaid: 'Mermaid',
  code: 'Code',
}

/**
 * What an artifact's streaming arguments mean: title/type are identity, the
 * artifact body is `content`. Decoding is shared (liveToolArguments.ts).
 */
export const ARTIFACT_LIVE_ARGUMENT_SPEC: LiveArgumentSpec = {
  headerKeys: ['title', 'artifact_type', 'type'],
  // `content` is the artifact tools' body; `code` is what the UI app tools use.
  // ArtifactStyle renders both routes, so it decodes both.
  bodyKeys: ['content', 'code'],
}

/**
 * Build preview HTML for an artifact based on its type
 */
function buildArtifactPreviewHtml(
  content: string,
  artifactType: string,
  styles: string = '',
  theme: 'light' | 'dark' = 'dark',
  baseUrl: string = '',
  preserveAuthorStyle: boolean = false
): string {
  switch (artifactType) {
    case 'html':
      return preserveAuthorStyle
        ? buildUnstyledHtmlPreviewHtml(content, baseUrl)
        : buildHtmlPreviewHtml(content, styles, baseUrl)
    case 'svg':
      return buildSvgPreviewHtml(content)
    case 'mermaid':
      return buildMermaidPreviewHtml(content, {
        theme,
        background: 'transparent',
      })
    default:
      // For code type, just show syntax highlighted
      return buildHtmlPreviewHtml(`<pre style="padding:12px;background:#1e1e1e;color:#d4d4d4;border-radius:6px;overflow:auto;margin:0;font-family:monospace;font-size:11px;">${escapeHtml(content)}</pre>`, '')
  }
}

function escapeHtml(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function resolvePreviewBaseUrl(): string {
  if (typeof window === 'undefined') return ''
  const devBackend =
    import.meta.env.VITE_BACKEND_URL || `http://${window.location.hostname}:17801`
  return import.meta.env.DEV ? devBackend : window.location.origin
}

// 미리보기 지원하는 타입
const PREVIEWABLE_TYPES = ['html', 'svg', 'mermaid', 'react', 'app']
const OMITTED_PAYLOAD_PATTERN = /^\[omitted\s+.+\(\d+\s+chars\)\]$/i

/**
 * Types whose parsers tolerate a half-written document, so the preview can run
 * while the model is still typing. React/app need a complete compile and
 * mermaid throws on a partial graph, so they stay preview-on-completion.
 */
const LIVE_PREVIEW_TYPES = new Set(['html', 'svg'])
/**
 * Swapping `srcDoc` reparses the whole document, so the live preview is
 * throttled instead of following every token. One repaint per interval reads as
 * the app building itself; one per token would be a reload storm.
 */
const LIVE_PREVIEW_THROTTLE_MS = 350
/** Below this the draft is still `<!doct…` — nothing worth painting. */
const LIVE_PREVIEW_MIN_CHARS = 40
/** Above this, repeated full reparses cost more than the effect is worth. */
const LIVE_PREVIEW_MAX_CHARS = 200_000

/** Emits `value` at most once per `intervalMs`, always ending on the latest. */
function useThrottledValue<T>(value: T, intervalMs: number): T {
  const [throttled, setThrottled] = useState(value)
  const latestRef = useRef(value)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  useEffect(() => {
    latestRef.current = value
    if (timerRef.current !== null) return
    timerRef.current = setTimeout(() => {
      timerRef.current = null
      setThrottled(latestRef.current)
    }, intervalMs)
  }, [value, intervalMs])

  useEffect(() => () => {
    if (timerRef.current !== null) clearTimeout(timerRef.current)
  }, [])

  return throttled
}

function getRenderableText(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined
  const trimmed = value.trim()
  if (!trimmed || OMITTED_PAYLOAD_PATTERN.test(trimmed)) return undefined
  return value
}

function ArtifactStyle({ block }: ArtifactStyleProps) {
  const [viewMode, setViewMode] = useState<'preview' | 'code'>('preview')
  const [hasError, setHasError] = useState(false)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [reactRuntimeAnalysis, setReactRuntimeAnalysis] = useState<ReactArtifactRuntimeAnalysis | null>(null)
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const viewportScope = useChatViewportScope()
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()

  const { createViewportInstance, activateViewport, viewportInstances, theme } = useStore((state) => ({
    createViewportInstance: (state as any).createViewportInstance,
    activateViewport: (state as any).activateViewport,
    viewportInstances: (state as any).viewportInstances,
    theme: (state as any).theme,
  }), shallow)

  // Extract artifact data (may be null during loading)
  const artifactData = block.artifactData
  const args = block.arguments || {}

  // Streaming support: extract from partial arguments during generation
  const isStreaming = block.isStreaming || block.status === 'generating'
  // Check for various error patterns including validation errors
  const hasValidationError = artifactData?.success === false || (artifactData?.validation_errors && (artifactData.validation_errors as unknown[]).length > 0)
  const isError = block.status === 'error' || !!block.error || !!artifactData?.error || hasValidationError
  const partialArgs = block.partialArguments

  // Live projection of the streaming argument stream (no fallback to complete
  // arguments: those already flow through `args` below, and folding them in
  // here would make a non-streaming block look like it has streaming content).
  const liveArguments = useMemo(
    () => (isStreaming ? projectLiveArguments(partialArgs, ARTIFACT_LIVE_ARGUMENT_SPEC) : null),
    [isStreaming, partialArgs]
  )
  const streamingContent = liveArguments?.body?.text || null
  const streamingType = liveArguments?.header.artifact_type || liveArguments?.header.type || null
  const streamingTitle = liveArguments?.header.title || null

  const appId =
    artifactData?.app_id ||
    ((block as { result?: { app_id?: string } }).result?.app_id as string | undefined)
  const rawViewportId = artifactData?.viewport_id
  const artifactType = artifactData?.artifact_type || args.artifact_type || streamingType
  const title = artifactData?.title || args.title || streamingTitle
  const blockErrorMessage = block.error || artifactData?.error
  const diffStats = artifactData?.diff_stats  // For update operations
  const preserveAuthorStyle = artifactData?.preserve_author_style === true

  // Find existing viewport instance (viewport_id 우선, app_id 폴백)
  const existingViewport = useMemo(() => {
    const scopedInstances = viewportInstances.filter((instance: any) =>
      isStateInViewportScope((instance.state || {}) as Record<string, unknown>, viewportScope)
    )
    if (rawViewportId) {
      const byViewportId = scopedInstances.find(
        (v: ViewportInstance) => v.type === 'app' && v.state?.viewport_id === rawViewportId
      )
      if (byViewportId) return byViewportId
    }

    if (!appId) return null
    return scopedInstances.find((v: ViewportInstance) => {
      if (v.type !== 'app') return false
      const stateViewportId = v.state?.viewport_id
      const stateAppId = v.state?.app_id
      return (
        stateAppId === appId ||
        stateViewportId === appId ||
        (typeof stateViewportId === 'string' && stateViewportId.includes(appId))
      )
    }) || null
  }, [viewportInstances, rawViewportId, appId, viewportScope])

  const viewportId =
    rawViewportId || (typeof existingViewport?.state?.viewport_id === 'string'
      ? existingViewport.state.viewport_id
      : undefined)

  // Content comes from explicit payload first, then args, then existing viewport state
  const content =
    getRenderableText(artifactData?.content) ||
    getRenderableText(args.content) ||
    getRenderableText(existingViewport?.state?.content) ||
    streamingContent
  const styles =
    getRenderableText(artifactData?.styles) ||
    getRenderableText(args.styles) ||
    getRenderableText(existingViewport?.state?.styles) ||
    ''
  const language =
    artifactData?.language ||
    args.language ||
    (typeof existingViewport?.state?.language === 'string' ? existingViewport.state.language : undefined) ||
    'javascript'

  // Check if this type supports inline preview
  const canPreview = PREVIEWABLE_TYPES.includes(artifactType || '')
  const previewBaseUrl = resolvePreviewBaseUrl()
  const isReactArtifact = artifactType === 'react' || artifactType === 'app'

  useEffect(() => {
    if (!isReactArtifact || !content || isStreaming || isError) {
      setReactRuntimeAnalysis(null)
      return
    }

    let isCancelled = false
    setReactRuntimeAnalysis(null)

    analyzeReactArtifactRuntime(content)
      .then((analysis) => {
        if (isCancelled) return
        setReactRuntimeAnalysis(analysis)
      })
      .catch((error) => {
        if (isCancelled) return
        console.error('[ArtifactStyle] Failed to analyze React artifact:', error)
        setReactRuntimeAnalysis(null)
      })

    return () => {
      isCancelled = true
    }
  }, [content, isError, isReactArtifact, isStreaming])

  const inlineReactPreviewKind = isReactArtifact ? reactRuntimeAnalysis?.kind ?? null : null
  const canInlinePreview = canPreview && (!isReactArtifact || inlineReactPreviewKind === 'simple-preview')
  const invalidReactDiagnostics = isReactArtifact && inlineReactPreviewKind === 'invalid-code'
    ? reactRuntimeAnalysis?.diagnostics || []
    : []
  const invalidReactMessage = invalidReactDiagnostics[0]?.message || 'Code has errors'
  const isSandpackArtifact = isReactArtifact && inlineReactPreviewKind === 'sandpack-app'
  const canOpenArtifact = Boolean(existingViewport || content)

  // Build preview HTML for iframe
  const previewHtml = useMemo(() => {
    if (!content || !canInlinePreview || isStreaming || isError) return null
    try {
      if (isReactArtifact && reactRuntimeAnalysis?.kind === 'simple-preview' && reactRuntimeAnalysis.runtimeCode) {
        return buildSimpleReactPreviewHtml({
          runtimeCode: reactRuntimeAnalysis.runtimeCode,
          componentNames: reactRuntimeAnalysis.componentNames,
          autoRender: !reactRuntimeAnalysis.hasExplicitMount,
          styles,
          baseUrl: previewBaseUrl,
          title: 'Preview',
        })
      }

      return buildArtifactPreviewHtml(
        content,
        artifactType || 'html',
        styles,
        theme === 'light' ? 'light' : 'dark',
        previewBaseUrl,
        preserveAuthorStyle
      )
    } catch (e) {
      console.error('[ArtifactStyle] Preview build error:', e)
      return null
    }
  }, [content, artifactType, styles, canInlinePreview, isStreaming, isError, theme, previewBaseUrl, preserveAuthorStyle, isReactArtifact, reactRuntimeAnalysis])

  // ===== Live preview: paint the draft while the model is still writing =====
  const liveDraftText = isStreaming ? streamingContent : null
  const normalizedType = (artifactType || '').toLowerCase()
  const liveDraftIsPaintable = Boolean(
    liveDraftText &&
    !isError &&
    LIVE_PREVIEW_TYPES.has(normalizedType) &&
    liveDraftText.length >= LIVE_PREVIEW_MIN_CHARS &&
    liveDraftText.length <= LIVE_PREVIEW_MAX_CHARS
  )
  const throttledDraft = useThrottledValue(
    liveDraftIsPaintable ? liveDraftText : null,
    LIVE_PREVIEW_THROTTLE_MS
  )
  const livePreviewHtml = useMemo(() => {
    if (!throttledDraft) return null
    try {
      if (normalizedType === 'svg') return buildSvgPreviewHtml(throttledDraft)
      return preserveAuthorStyle
        ? buildUnstyledHtmlPreviewHtml(throttledDraft, previewBaseUrl)
        : buildHtmlPreviewHtml(throttledDraft, styles, previewBaseUrl)
    } catch (e) {
      // A half-written document must never take the card down with it.
      console.warn('[ArtifactStyle] Live preview build skipped:', e)
      return null
    }
  }, [throttledDraft, normalizedType, preserveAuthorStyle, previewBaseUrl, styles])

  // Click handler - open or focus viewport (MUST be before any returns)
  const handleClick = useCallback(() => {
    if (!artifactData || !canOpenArtifact) return

    // 1. Existing viewport: update content/state and activate
    if (existingViewport) {
      const existingAppId =
        typeof existingViewport.state?.app_id === 'string'
          ? existingViewport.state.app_id
          : undefined
      const { updateViewportState } = useStore.getState() as any
      updateViewportState(existingViewport.id, {
        content: content || '',
        title: title || 'Artifact',
        styles: styles || '',
        viewport_id: viewportId || existingViewport.state?.viewport_id,
        app_id: appId || existingAppId,
        artifactType: artifactType || 'html',
        language: language || 'javascript',
        isStreaming: false,
        preserveAuthorStyle,
      })
      activateViewport(existingViewport.id)
      return
    }

    // 2. No existing viewport - create new one
    const viewportState: ViewportState = {
      viewport_id: viewportId,
      app_id: appId,
      content: content || '',
      artifactType: artifactType || 'html',
      title: title || 'Artifact',
      styles: styles || '',
      language: language || 'javascript',
      isStreaming: false,
      preserveAuthorStyle,
    }
    createViewportInstance(
      'app',
      applyViewportScopeState({ ...viewportState }, viewportScope || resolveViewportScopeForOpen()),
      title || 'Artifact'
    )
  }, [artifactData, canOpenArtifact, existingViewport, viewportId, appId, content, artifactType, title, styles, language, preserveAuthorStyle, activateViewport, createViewportInstance, resolveViewportScopeForOpen, viewportScope])

  // Show streaming UI when we have partial content
  const hasStreamingContent = isStreaming && streamingContent

  // Detect iframe errors via postMessage
  const handleIframeError = useCallback(() => {
    setHasError(true)
  }, [])

  // Listen for error messages from iframe
  useEffect(() => {
    const handleMessage = (event: MessageEvent) => {
      if (event.data?.type === 'ARTIFACT_ERROR') {
        setHasError(true)
        setErrorMessage(event.data.message || 'Render error')
      }
    }
    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [])

  useEffect(() => {
    setHasError(false)
    setErrorMessage(null)
  }, [content, previewHtml])

  // Not completed yet or no artifact data - but show streaming if available
  if (!artifactData && !hasStreamingContent && !isError) {
    return null
  }

  const Icon = ARTIFACT_ICONS[artifactType || ''] || Sparkles
  const typeLabel = isSandpackArtifact
    ? 'App'
    : (ARTIFACT_LABELS[artifactType || ''] || artifactType || 'Artifact')
  const showPreview = !isStreaming && previewHtml && viewMode === 'preview' && !hasError

  // ========== ERROR STATE: Theme-aware error card ==========
  if (isError || hasError) {
    return (
      <div className="py-2 block">
        <div
          className="artifact-card artifact-card--error w-full max-w-[300px] rounded-2xl overflow-hidden cursor-pointer transition-all shadow-none"
          onClick={handleClick}
        >
          {/* Error preview */}
          <div className="artifact-preview artifact-preview--error h-[80px] flex items-center justify-center">
            <div className="text-center px-4">
              <AlertCircle size={20} className="text-[var(--accent-error)] opacity-50 mx-auto mb-1.5" />
              <p className="text-[9px] text-[var(--accent-error)] opacity-60 truncate max-w-[180px]">
                {errorMessage || blockErrorMessage || 'Code has errors'}
              </p>
            </div>
          </div>
          {/* Footer */}
          <div className="artifact-footer px-3 py-2">
            <div className="flex items-center gap-2">
              <Icon size={12} className="text-[var(--accent-error)] opacity-60 flex-shrink-0" />
              <span className="text-[11px] text-ide-muted truncate flex-1">{title || 'Artifact'}</span>
              <span className="artifact-badge artifact-badge--error text-[9px] px-1 py-0.5 rounded">Error</span>
            </div>
          </div>
        </div>
      </div>
    )
  }

  // ========== STREAMING STATE: live preview + growing draft ==========
  if (isStreaming) {
    return (
      <div className="py-2 block">
        <div className="artifact-card w-full max-w-[300px] rounded-2xl overflow-hidden">
          {/* Same frame as the finished card, so the app appears to build in place. */}
          {livePreviewHtml && (
            <div
              className="artifact-preview h-[160px] overflow-hidden relative"
              data-testid="artifact-live-preview"
            >
              <div className="absolute inset-0 origin-top-left" style={{ transform: 'scale(0.32)', width: '312%', height: '312%' }}>
                <iframe
                  srcDoc={livePreviewHtml}
                  className="w-full h-full border-0"
                  sandbox="allow-scripts"
                  title={title ? `${title} (live)` : 'Live preview'}
                />
              </div>
            </div>
          )}
          <div className="artifact-footer flex items-center gap-2 px-3 py-2">
            <Loader2 size={12} className="text-[var(--accent-primary)] opacity-80 animate-spin" />
            <span className="text-[11px] font-medium truncate">{title || 'Generating...'}</span>
            <span className="artifact-badge text-[9px] px-1 py-0.5 rounded">{typeLabel}</span>
          </div>
          {streamingContent && (
            <div className="px-2 pb-2">
              <LiveDraftStrip
                text={streamingContent}
                meter={formatDraftMeter(streamingContent)}
                maxHeightClassName="max-h-32"
                testId="artifact-live-draft"
              />
            </div>
          )}
        </div>
      </div>
    )
  }

  // ========== SUCCESS STATE: Theme-aware card ==========
  return (
    <div className="py-2 block">
      <div
        className={`artifact-card group w-full max-w-[300px] rounded-2xl overflow-hidden transition-all ${canOpenArtifact ? 'cursor-pointer' : 'cursor-default'}`}
        onClick={handleClick}
      >
        {/* Preview area */}
        {showPreview ? (
          <div className="artifact-preview h-[160px] overflow-hidden relative">
            <div className="absolute inset-0 origin-top-left" style={{ transform: 'scale(0.32)', width: '312%', height: '312%' }}>
              <iframe
                ref={iframeRef}
                srcDoc={previewHtml}
                className="w-full h-full border-0"
                sandbox="allow-scripts"
                title={title || 'Preview'}
                onError={handleIframeError}
              />
            </div>
          </div>
        ) : invalidReactDiagnostics.length > 0 ? (
          <div className="artifact-preview artifact-preview--error h-[160px] flex items-center justify-center">
            <div className="text-center px-4">
              <AlertCircle size={22} className="text-[var(--accent-error)] opacity-60 mx-auto mb-2" />
              <p className="text-[10px] text-[var(--accent-error)] opacity-70 mb-1">Invalid React code</p>
              <p className="text-[9px] text-[var(--accent-error)] opacity-55 line-clamp-3">
                {invalidReactMessage}
              </p>
            </div>
          </div>
        ) : isSandpackArtifact ? (
          <div className="artifact-code h-[160px] flex items-center justify-center">
            <div className="text-center px-4">
              <ExternalLink size={24} className="text-[var(--accent-primary)] opacity-60 mx-auto mb-2" />
              <p className="text-[10px] mb-1">App runtime</p>
              <p className="text-[9px] text-ide-muted line-clamp-2">
                Opens in the full viewport with Sandpack.
              </p>
            </div>
          </div>
        ) : !canOpenArtifact ? (
          <div className="artifact-code h-[160px] flex items-center justify-center">
            <div className="text-center px-4">
              <AlertCircle size={22} className="mx-auto mb-2" />
              <p className="text-[10px] mb-1">Preview source unavailable</p>
              <p className="text-[9px] text-ide-muted line-clamp-2">
                Regenerate this app to restore the visual payload.
              </p>
            </div>
          </div>
        ) : (viewMode === 'code' || !canPreview) && content ? (
          <div className="artifact-code h-[160px] p-3 overflow-hidden">
            <pre className="text-[9px] text-ide-muted font-mono whitespace-pre-wrap break-all leading-relaxed h-full overflow-hidden">
              {content.slice(0, 300)}...
            </pre>
          </div>
        ) : (
          <div className="artifact-code h-[160px] flex items-center justify-center">
            <Icon size={28} className="" />
          </div>
        )}

        {/* Footer - ultra minimal */}
        <div className="artifact-footer px-3 py-2">
          <div className="flex items-center gap-2">
            <Icon size={12} className="text-[var(--accent-primary)] opacity-80 flex-shrink-0" />
            <span className="text-[11px] font-medium truncate flex-1">{title || 'Artifact'}</span>
            {/* Diff stats for updates */}
            {diffStats && (diffStats.added > 0 || diffStats.removed > 0) && (
              <span className="flex items-center gap-1.5 text-[10px] font-mono">
                {diffStats.added > 0 && <span className="text-green-400">+{diffStats.added}</span>}
                {diffStats.removed > 0 && <span className="text-red-400">-{diffStats.removed}</span>}
              </span>
            )}
            <span className="artifact-badge text-[9px] px-1 py-0.5 rounded">{typeLabel}</span>
          </div>

          {/* Toggle - inline icons only */}
          {canInlinePreview && previewHtml && (
            <div className="flex items-center gap-0.5 mt-1.5">
              <button
                onClick={(e: MouseEvent) => { e.stopPropagation(); setViewMode('preview') }}
                className={`p-1 rounded transition-all ${viewMode === 'preview' ? 'text-[var(--accent-primary)]' : 'text-ide-muted/40 hover:text-ide-muted/60'}`}
                title="Preview"
              >
                <Eye size={12} />
              </button>
              <button
                onClick={(e: MouseEvent) => { e.stopPropagation(); setViewMode('code') }}
                className={`p-1 rounded transition-all ${viewMode === 'code' ? 'text-[var(--accent-primary)]' : 'text-ide-muted/40 hover:text-ide-muted/60'}`}
                title="Code"
              >
                <Code2 size={12} />
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

export default memo(ArtifactStyle)
