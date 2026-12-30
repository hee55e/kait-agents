/**
 * ArtifactRenderer - AI-generated artifact viewport slot renderer
 *
 * Renders AI-generated content (HTML, React, SVG, Mermaid) in a sandboxed iframe.
 * Works like Claude's Artifacts feature - content is streamed and rendered in real-time.
 *
 * Features:
 * - Sandboxed iframe for security
 * - Support for HTML, React, SVG, Mermaid
 * - Real-time streaming content updates
 * - Console log capture from iframe
 * - Fullscreen and refresh controls
 *
 * State from viewportStore:
 * - content: Raw source code (HTML/JSX/etc)
 * - artifactType: 'html' | 'react' | 'svg' | 'mermaid' | 'code'
 * - title: Display title
 * - isStreaming: Whether content is being streamed
 */
import { Suspense, useState, useEffect, useCallback, useRef, memo, useMemo, type ElementType, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import {
  Sparkles,
  RefreshCw,
  Maximize2,
  Minimize2,
  Copy,
  Check,
  Download,
  AlertTriangle,
  Code2,
  Eye,
  Terminal,
  Loader2,
  ExternalLink,
  ImageDown,
  Play,
} from 'lucide-react'
import useStore from '../../../stores/useStore'
import ArtifactSkeleton from './ArtifactSkeleton'
import type { ArtifactType } from './ArtifactSkeleton'
import {
  analyzeReactArtifactRuntime,
  buildHtmlPreviewHtml,
  buildUnstyledHtmlPreviewHtml,
  buildSimpleReactPreviewHtml,
  buildMermaidPreviewHtml,
  buildSvgPreviewHtml,
  buildPreviewNavigationGuardScript,
  CONSOLE_CAPTURE_SCRIPT as SHARED_CONSOLE_SCRIPT,
  type ReactArtifactRuntimeAnalysis,
} from '../../../utils/preview'
import { useThemeVariables } from '../../../hooks/useThemeVariables'
import { useTranslation } from '../../../locales'
import ArtifactSandpackPreview from './ArtifactSandpackPreview.lazy'
import { createArtifactDownloadPayload } from './artifactDownload'
import type { ArtifactCaptureControls, ArtifactCaptureResult } from './artifactCapture.contract'

import {
  ARTIFACT_CAPTURE_MESSAGE_VERSION,
  ARTIFACT_CAPTURE_REQUEST_MESSAGE,
  ARTIFACT_CAPTURE_RESULT_MESSAGE,
  buildArtifactCaptureBridgeScript,
  createArtifactCaptureAttemptId,
  type ArtifactCaptureResultMessage,
} from './artifactCaptureBridge'

export type { ArtifactCaptureResult } from './artifactCapture.contract'

// =============================================================================
// Types
// =============================================================================

/** View mode for artifact display */
export type ViewMode = 'preview' | 'code'

/** Console log level */
export type ConsoleLevel = 'log' | 'warn' | 'error' | 'info'

/** Console log entry */
export interface ConsoleLogEntry {
  level: ConsoleLevel
  message: string
  timestamp: number
}

/** Artifact type configuration */
export interface ArtifactTypeConfig {
  label: string
  icon: ElementType
  color: string
  wrapper?: (content: string, param?: string) => string
}

/** Artifact state from viewport */
export interface ArtifactState {
  content?: string
  artifactType?: ArtifactType
  title?: string
  styles?: string
  language?: string
  isStreaming?: boolean
  preserveAuthorStyle?: boolean
  [key: string]: unknown
}

/** Viewport instance type */
export interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: ArtifactState
}

/** ArtifactRenderer props */
export interface ArtifactRendererProps extends ArtifactCaptureControls {
  /** Viewport instance from parent (Keep-Alive pattern) */
  instance?: ViewportInstance
  /** Whether the current viewport tab is active */
  isActive?: boolean
  /** Optional owner-provided controls rendered beside artifact identity. */
  headerAccessory?: ReactNode
  /** Prevents historical snapshots from mutating the live viewport state. */
  readOnly?: boolean
  /**
   * Renders the artifact as a standalone application: no Studio header, toolbar, or
   * console, and the surface fills its container. This is a presentation contract for
   * surfaces that must look like a real OS app, NOT a capture contract — `captureMode`
   * additionally injects the capture bridge and waits for a readiness handshake.
   */
  chromeLess?: boolean
  /** Reports unapplied editor changes to the parent orchestration owner. */
  onDirtyStateChange?: (dirty: boolean) => void
}

/** Console message event data */
interface ConsoleMessageData {
  type: 'artifact-console'
  level: ConsoleLevel
  message: string
  timestamp: number
}

interface NavigationMessageData {
  type: 'artifact-navigation'
  url: string
  previewId?: string
}


type ArtifactIframeMessageData = ConsoleMessageData | NavigationMessageData | ArtifactCaptureResultMessage

// =============================================================================
// Constants
// =============================================================================

const ARTIFACT_TYPES: Record<string, ArtifactTypeConfig> = {
  html: {
    label: 'HTML',
    icon: Code2,
    color: 'text-orange-400',
    wrapper: (content: string, styles = '') => buildHtmlPreviewHtml(content, styles),
  },
  react: {
    label: 'React',
    icon: Sparkles,
    color: 'text-cyan-400',
  },
  svg: {
    label: 'SVG',
    icon: Eye,
    color: 'text-green-400',
    wrapper: (content: string) => buildSvgPreviewHtml(content),
  },
  mermaid: {
    label: 'Mermaid',
    icon: Eye,
    color: 'text-purple-400',
    wrapper: (content: string) => buildMermaidPreviewHtml(content),
  },
  code: {
    label: 'Code',
    icon: Code2,
    color: 'text-yellow-400',
    wrapper: (content, language = 'javascript') => `<!DOCTYPE html>
<html>
<head>
  <meta charset="UTF-8">
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/prism/1.29.0/themes/prism-tomorrow.min.css">
  <script src="https://cdnjs.cloudflare.com/ajax/libs/prism/1.29.0/prism.min.js"></script>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/prism/1.29.0/components/prism-${language}.min.js"></script>
  <style>
    body { margin: 0; padding: 16px; background: #1e1e1e; }
    pre { margin: 0; border-radius: 8px; font-size: 14px; }
    code { font-family: 'JetBrains Mono', 'Fira Code', monospace; }
  </style>
</head>
<body>
  <pre><code class="language-${language}">${content.replace(/</g, '&lt;').replace(/>/g, '&gt;')}</code></pre>
  <script>Prism.highlightAll();</script>
</body>
</html>`,
  },
}

// Console capture script - use shared module
const CONSOLE_CAPTURE_SCRIPT = SHARED_CONSOLE_SCRIPT
const ALLOWED_NAVIGATION_PROTOCOLS = new Set(['http:', 'https:', 'mailto:', 'tel:'])

function resolveArtifactNavigationUrl(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed) return null

  try {
    const parsed = new URL(trimmed, window.location.href)
    if (!ALLOWED_NAVIGATION_PROTOCOLS.has(parsed.protocol)) {
      return null
    }
    return parsed.toString()
  } catch {
    return null
  }
}


function injectArtifactHeadContent(document: string, injection: string): string {
  if (!injection) return document

  const headOpenMatch = document.match(/<head(?:\s[^>]*)?>/i)
  if (headOpenMatch?.index !== undefined) {
    const insertAt = headOpenMatch.index + headOpenMatch[0].length
    return `${document.slice(0, insertAt)}\n${injection}${document.slice(insertAt)}`
  }

  const htmlOpenMatch = document.match(/<html(?:\s[^>]*)?>/i)
  if (htmlOpenMatch?.index !== undefined) {
    const insertAt = htmlOpenMatch.index + htmlOpenMatch[0].length
    return `${document.slice(0, insertAt)}<head>${injection}</head>${document.slice(insertAt)}`
  }

  return `<!DOCTYPE html><html><head>${injection}</head><body>${document}</body></html>`
}


function waitForParentPaint(): Promise<void> {
  const waitForFrame = () => new Promise<void>((resolve) => {
    let settled = false
    const finish = () => {
      if (settled) return
      settled = true
      window.clearTimeout(fallback)
      resolve()
    }
    const fallback = window.setTimeout(finish, 100)
    window.requestAnimationFrame(finish)
  })

  return waitForFrame().then(waitForFrame)
}

/**
 * ArtifactRenderer Component
 */
function ArtifactRenderer({
  instance,
  isActive = true,
  headerAccessory,
  readOnly = false,
  chromeLess = false,
  onDirtyStateChange,
  captureMode = false,
  captureTimeoutMs = 15_000,
  onCaptureStateChange,
}: ArtifactRendererProps) {
  const { t } = useTranslation()
  const updateViewportState = useStore((state) => (
    (state as {
      updateViewportState: (id: string, viewportState: Record<string, unknown>) => void
    }).updateViewportState
  ))
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const { theme } = useThemeVariables()
  const isDark = theme !== 'light'

  // Theme-aware code editor colors
  const codeEditorColors = useMemo(() => ({
    bg: isDark ? '#1e1e1e' : '#fafafa',
    headerBg: isDark ? '#252526' : '#f0f0f0',
    border: isDark ? '#3c3c3c' : '#e0e0e0',
    lineNumber: isDark ? '#6e7681' : '#999999',
    text: isDark ? '#d4d4d4' : '#1f1f1f',
    placeholder: isDark ? '#6e7681' : '#999999',
    kbd: isDark ? '#3c3c3c' : '#e0e0e0',
    kbdText: isDark ? '#9d9d9d' : '#666666',
    changedBadgeBg: isDark ? 'rgba(234, 179, 8, 0.2)' : 'rgba(234, 179, 8, 0.3)',
    changedBadgeText: isDark ? '#fcd34d' : '#b45309',
    labelText: isDark ? '#9d9d9d' : '#666666',
  }), [isDark])

  // Extract state from viewport instance (passed from parent for Keep-Alive)
  const state = instance?.state || {}
  const {
    content = '',
    artifactType = 'html',
    title = t('artifactRenderer.defaultTitle'),
    styles = '',
    language = 'javascript',
    isStreaming = false,
    preserveAuthorStyle = false,
  } = state

  const [isFullscreen, setIsFullscreen] = useState(false)
  const [copied, setCopied] = useState(false)
  const [showConsole, setShowConsole] = useState(false)
  const [consoleLogs, setConsoleLogs] = useState<ConsoleLogEntry[]>([])
  const [renderError, setRenderError] = useState<string | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [renderKey, setRenderKey] = useState(0)
  const [viewMode, setViewMode] = useState<ViewMode>('preview')
  const [editedCode, setEditedCode] = useState<string>(() => content)
  const [hasCodeChanges, setHasCodeChanges] = useState(false)
  const [isExportingImage, setIsExportingImage] = useState(false)
  const [reactRuntimeAnalysis, setReactRuntimeAnalysis] = useState<ReactArtifactRuntimeAnalysis | null>(null)
  const [isReactRuntimeLoading, setIsReactRuntimeLoading] = useState(false)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const lineNumbersRef = useRef<HTMLDivElement>(null)
  const previousBodyOverflowRef = useRef<string | null>(null)
  const captureTerminalStateRef = useRef<ArtifactCaptureResult | null>(null)

  const viewportId = instance?.id
  const previewId = viewportId ?? title

  const captureAttemptId = useMemo(() => createArtifactCaptureAttemptId([
    previewId,
    artifactType,
    content,
    styles,
    language,
    preserveAuthorStyle,
    isDark,
    renderKey,
  ]), [previewId, artifactType, content, styles, language, preserveAuthorStyle, isDark, renderKey])
  const isReactArtifact = artifactType === 'react' || artifactType === 'app'
  const previewBaseUrl = typeof window === 'undefined'
    ? ''
    : (import.meta.env.DEV
      ? (import.meta.env.VITE_BACKEND_URL || `http://${window.location.hostname}:17801`)
      : window.location.origin)
  const typeConfig = artifactType === 'app'
    ? { ...ARTIFACT_TYPES.react, label: 'App', icon: Sparkles, color: 'text-purple-400' }
    : (ARTIFACT_TYPES[artifactType] || ARTIFACT_TYPES.html)
  const TypeIcon = typeConfig.icon

  const reportCaptureState = useCallback((result: ArtifactCaptureResult) => {
    if (!captureMode || captureTerminalStateRef.current) return
    captureTerminalStateRef.current = result
    onCaptureStateChange?.(result)
  }, [captureMode, onCaptureStateChange])

  useEffect(() => {
    captureTerminalStateRef.current = null
  }, [captureMode, captureAttemptId])

  useEffect(() => {
    if (!captureMode || captureTerminalStateRef.current) return
    const timeout = window.setTimeout(() => {
      reportCaptureState({ state: 'timeout', error: 'Timed out waiting for artifact preview readiness.' })
    }, Math.max(1, captureTimeoutMs))
    return () => window.clearTimeout(timeout)
  }, [captureMode, captureTimeoutMs, reportCaptureState, captureAttemptId])

  useEffect(() => {
    if (!isReactArtifact || !content) {
      setReactRuntimeAnalysis(null)
      setIsReactRuntimeLoading(false)
      return
    }

    let isCancelled = false
    setIsReactRuntimeLoading(true)
    setReactRuntimeAnalysis(null)
    setRenderError(null)

    analyzeReactArtifactRuntime(content)
      .then((analysis) => {
        if (isCancelled) return
        setReactRuntimeAnalysis(analysis)
        setIsReactRuntimeLoading(false)
      })
      .catch((error) => {
        if (isCancelled) return
        console.error('[ArtifactRenderer] Failed to analyze React artifact:', error)
        setReactRuntimeAnalysis(null)
        setIsReactRuntimeLoading(false)
        setRenderError((error as Error).message || 'Failed to analyze React artifact')
      })

    return () => {
      isCancelled = true
    }
  }, [content, isReactArtifact])

  // Build rendered HTML
  const { renderedHtml, renderBuildError } = useMemo(() => {
    if (!content) {
      return { renderedHtml: null, renderBuildError: null }
    }

    try {
      let html: string | null = null

      if (isReactArtifact) {
        if (!reactRuntimeAnalysis || reactRuntimeAnalysis.kind !== 'simple-preview' || !reactRuntimeAnalysis.runtimeCode) {
          return { renderedHtml: null, renderBuildError: null }
        }

        html = buildSimpleReactPreviewHtml({
          runtimeCode: reactRuntimeAnalysis.runtimeCode,
          componentNames: reactRuntimeAnalysis.componentNames,
          autoRender: !reactRuntimeAnalysis.hasExplicitMount,
          styles,
          baseUrl: previewBaseUrl,
          title,
        })
      } else if (artifactType === 'html') {
        html = preserveAuthorStyle
          ? buildUnstyledHtmlPreviewHtml(content, previewBaseUrl)
          : buildHtmlPreviewHtml(content, styles, previewBaseUrl)
      } else if (artifactType === 'mermaid') {
        html = buildMermaidPreviewHtml(content, {
          theme: isDark ? 'dark' : 'light',
          background: 'transparent',
        })
      } else if (artifactType === 'code') {
        html = typeConfig.wrapper?.(content, language) || null
      } else {
        html = typeConfig.wrapper?.(content, styles) || null
      }

      if (!html) {
        return { renderedHtml: null, renderBuildError: null }
      }

      const headInjections: string[] = []
      if (previewBaseUrl && !html.includes('<base ')) {
        headInjections.push(`<base href="${previewBaseUrl}">`)
      }
      if (!preserveAuthorStyle && !html.includes('artifact-console')) {
        headInjections.push(CONSOLE_CAPTURE_SCRIPT)
      }
      if (!html.includes('artifact-navigation')) {
        headInjections.push(buildPreviewNavigationGuardScript(previewId))
      }

      if (headInjections.length > 0) {
        if (html.includes('</head>')) {
          html = html.replace('</head>', `${headInjections.join('')}</head>`)
        } else {
          html = `${headInjections.join('')}${html}`
        }
      }

      if (captureMode) {
        html = injectArtifactHeadContent(
          html,
          buildArtifactCaptureBridgeScript(previewId, captureAttemptId),
        )
      }

      return { renderedHtml: html, renderBuildError: null }
    } catch (e) {
      console.error('[ArtifactRenderer] Error building HTML:', e)
      return {
        renderedHtml: null,
        renderBuildError: (e as Error).message || 'Failed to build artifact preview',
      }
    }
  }, [content, artifactType, styles, language, typeConfig, isDark, isReactArtifact, previewBaseUrl, preserveAuthorStyle, reactRuntimeAnalysis, title, previewId, captureMode, captureAttemptId])


  useEffect(() => {
    if (!captureMode || !renderedHtml) return undefined

    const requestReadiness = () => {
      if (captureTerminalStateRef.current) return
      iframeRef.current?.contentWindow?.postMessage({
        type: ARTIFACT_CAPTURE_REQUEST_MESSAGE,
        version: ARTIFACT_CAPTURE_MESSAGE_VERSION,
        previewId,
        attemptId: captureAttemptId,
      }, '*')
    }

    requestReadiness()
    const retries = [100, 500, 1_500].map((delay) => window.setTimeout(requestReadiness, delay))
    return () => retries.forEach((timer) => window.clearTimeout(timer))
  }, [captureAttemptId, captureMode, previewId, renderedHtml])

  const isSandpackArtifact = isReactArtifact && reactRuntimeAnalysis?.kind === 'sandpack-app'
  const invalidReactDiagnostics = isReactArtifact && reactRuntimeAnalysis?.kind === 'invalid-code'
    ? reactRuntimeAnalysis.diagnostics
    : []
  const supportsIframePreview = Boolean(renderedHtml)
  const supportsConsoleCapture = supportsIframePreview && !preserveAuthorStyle
  const supportsOpenInNewTab = supportsIframePreview
  const supportsImageExport = supportsIframePreview && viewMode === 'preview'

  useEffect(() => {
    if (supportsConsoleCapture) return
    setShowConsole(false)
  }, [supportsConsoleCapture])

  useEffect(() => {
    if (!renderBuildError) return
    setIsLoading(false)
    setRenderError(renderBuildError)
  }, [renderBuildError])

  useEffect(() => {
    if (!captureMode || !renderBuildError) return
    reportCaptureState({ state: 'error', error: renderBuildError })
  }, [captureMode, renderBuildError, reportCaptureState])

  useEffect(() => {
    if (!captureMode || invalidReactDiagnostics.length === 0) return
    reportCaptureState({ state: 'error', error: invalidReactDiagnostics[0]?.message || 'Invalid React artifact.' })
  }, [captureMode, invalidReactDiagnostics, reportCaptureState])

  useEffect(() => {
    setRenderError(null)
  }, [content, artifactType])

  // Use srcdoc directly instead of blob URL (avoids CORS issues)
  // renderedHtml is already the complete HTML document
  // No blob URL cleanup needed with srcdoc approach

  // Listen for console messages from iframe
  useEffect(() => {
    let active = true

    const handleMessage = (event: MessageEvent) => {
      const iframeWindow = iframeRef.current?.contentWindow
      if (iframeWindow && event.source !== iframeWindow) {
        return
      }

      const rawData: unknown = event.data
      if (!rawData || typeof rawData !== 'object') return
      const data = rawData as ArtifactIframeMessageData
      const scopedPreviewId = (
        'previewId' in data && typeof data.previewId === 'string'
          ? data.previewId.trim()
          : ''
      )
      if (scopedPreviewId && scopedPreviewId !== previewId) {
        return
      }

      if (data?.type === ARTIFACT_CAPTURE_RESULT_MESSAGE) {

        if (!iframeWindow || event.source !== iframeWindow) return
        if (!captureMode || event.origin !== 'null') return
        if (data.version !== ARTIFACT_CAPTURE_MESSAGE_VERSION) return
        if (data.previewId !== previewId || data.attemptId !== captureAttemptId) return
        if (data.state !== 'ready' && data.state !== 'error') return
        if (data.state === 'ready') {
          void waitForParentPaint().then(() => {
            if (!active) return
            reportCaptureState({ state: 'ready' })
          })
          return
        }
        reportCaptureState({
          state: 'error',
          error: typeof data.error === 'string' && data.error.trim()
            ? data.error.slice(0, 500)
            : 'Failed to observe iframe readiness.',
        })
        return
      }

      if (data?.type === 'artifact-console') {
        if (preserveAuthorStyle) return
        setConsoleLogs(prev => [...prev.slice(-99), {
          level: data.level,
          message: data.message,
          timestamp: data.timestamp,
        }])
        return
      }

      if (data?.type === 'artifact-navigation') {
        const navigationUrl = resolveArtifactNavigationUrl(data.url)
        if (!navigationUrl) return
        window.open(navigationUrl, '_blank', 'noopener,noreferrer')
      }
    }

    window.addEventListener('message', handleMessage)
    return () => {
      active = false
      window.removeEventListener('message', handleMessage)
    }
  }, [captureAttemptId, captureMode, preserveAuthorStyle, previewId, reportCaptureState])

  // Handle iframe load. Capture readiness is observed inside the opaque sandbox;
  // the parent must not inspect contentDocument without allow-same-origin.
  const handleIframeLoad = useCallback(() => {
    setIsLoading(false)
    setRenderError(null)
    if (!captureMode) return
    iframeRef.current?.contentWindow?.postMessage({
      type: ARTIFACT_CAPTURE_REQUEST_MESSAGE,
      version: ARTIFACT_CAPTURE_MESSAGE_VERSION,
      previewId,
      attemptId: captureAttemptId,
    }, '*')
  }, [captureAttemptId, captureMode, previewId])

  // Handle iframe error
  const handleIframeError = useCallback(() => {
    const message = 'Failed to render artifact'
    setIsLoading(false)
    setRenderError(message)
    reportCaptureState({ state: 'error', error: message })
  }, [reportCaptureState])

  useEffect(() => {
    const iframe = iframeRef.current
    if (!iframe || !renderedHtml) return
    iframe.addEventListener('error', handleIframeError)
    return () => iframe.removeEventListener('error', handleIframeError)
  }, [handleIframeError, renderedHtml, renderKey])

  // Refresh artifact
  const handleRefresh = useCallback(() => {
    setIsLoading(supportsIframePreview)
    setConsoleLogs([])
    setRenderError(null)
    setRenderKey(k => k + 1)
  }, [supportsIframePreview])

  // Toggle fullscreen
  const toggleFullscreen = useCallback(() => {
    setIsFullscreen(prev => !prev)
  }, [])

  // Keep fullscreen state aligned with tab activity and viewport identity.
  useEffect(() => {
    if (isActive) return
    setIsFullscreen(false)
  }, [isActive])

  useEffect(() => {
    setIsFullscreen(false)
  }, [viewportId])

  // Allow Escape to exit fullscreen.
  useEffect(() => {
    if (!isFullscreen) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setIsFullscreen(false)
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [isFullscreen])

  useEffect(() => {
    if (!isFullscreen || typeof document === 'undefined') return
    previousBodyOverflowRef.current = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = previousBodyOverflowRef.current ?? ''
      previousBodyOverflowRef.current = null
    }
  }, [isFullscreen])

  // Copy content to clipboard
  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }, [content])

  // Open in new tab
  const handleOpenInNewTab = useCallback(() => {
    if (!renderedHtml) return
    const blob = new Blob([renderedHtml], { type: 'text/html' })
    const url = URL.createObjectURL(blob)
    window.open(url, '_blank')
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }, [renderedHtml])

  // Clear console
  const handleClearConsole = useCallback(() => {
    setConsoleLogs([])
  }, [])

  const handleDownloadOriginal = useCallback(() => {
    const { blob, fileName } = createArtifactDownloadPayload({
      artifactType,
      content,
      language,
      title,
    })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = fileName
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  }, [artifactType, content, language, title])

  // Sync editedCode with content when content changes
  useEffect(() => {
    setEditedCode((previous) => (previous === content ? previous : content))
    setHasCodeChanges(false)
  }, [content])

  useEffect(() => {
    onDirtyStateChange?.(hasCodeChanges)
  }, [hasCodeChanges, onDirtyStateChange])

  useEffect(() => () => {
    onDirtyStateChange?.(false)
  }, [onDirtyStateChange])

  // Sync scroll between textarea and line numbers
  const handleCodeScroll = useCallback((e: React.UIEvent<HTMLTextAreaElement>) => {
    if (lineNumbersRef.current) {
      lineNumbersRef.current.scrollTop = e.currentTarget.scrollTop
    }
  }, [])

  // Handle code editing
  const handleCodeChange = useCallback((e: React.ChangeEvent<HTMLTextAreaElement>) => {
    if (readOnly) return
    const newCode = e.target.value
    setEditedCode(newCode)
    setHasCodeChanges(newCode !== content)
  }, [content, readOnly])

  // Apply edited code (run changes)
  const handleRunCode = useCallback(() => {
    if (readOnly || !viewportId || !hasCodeChanges) return

    // Update viewport state with new content
    updateViewportState(viewportId, { content: editedCode })
    setHasCodeChanges(false)
    setViewMode('preview')
    handleRefresh()
  }, [readOnly, viewportId, editedCode, hasCodeChanges, updateViewportState, handleRefresh])

  // Convert image URL to Base64
  const convertImageToBase64 = useCallback(async (url: string): Promise<string> => {
    try {
      const { convertViewportAssetToDataUrl } = await import('../services/viewportAssetApi')
      return await convertViewportAssetToDataUrl(url)
    } catch (err) {
      console.warn('Failed to convert image to base64:', url, err)
      return url // Return original URL if conversion fails
    }
  }, [])

  // Convert all images in HTML content to Base64
  const convertHtmlImagesToBase64 = useCallback(async (html: string): Promise<string> => {
    // Find all img src and CSS url() references
    const imgSrcRegex = /src=["']([^"']+)["']/g
    const cssUrlRegex = /url\(["']?([^"')]+)["']?\)/g

    const urls: string[] = []
    let match: RegExpExecArray | null

    // Collect all URLs
    while ((match = imgSrcRegex.exec(html)) !== null) {
      const url = match[1]
      if (url.startsWith('/files/') || url.startsWith('/api/')) {
        urls.push(url)
      }
    }
    while ((match = cssUrlRegex.exec(html)) !== null) {
      const url = match[1]
      if (url.startsWith('/files/') || url.startsWith('/api/')) {
        urls.push(url)
      }
    }

    // Remove duplicates
    const uniqueUrls = [...new Set(urls)]

    // Convert all URLs to Base64 in parallel
    const base64Map = new Map<string, string>()
    await Promise.all(
      uniqueUrls.map(async (url) => {
        const base64 = await convertImageToBase64(url)
        base64Map.set(url, base64)
      })
    )

    // Replace URLs with Base64
    let result = html
    base64Map.forEach((base64, url) => {
      result = result.split(url).join(base64)
    })

    return result
  }, [convertImageToBase64])

  // Export artifact as image
  const handleExportImage = useCallback(async () => {
    if (!renderedHtml) return

    setIsExportingImage(true)

    try {
      // Dynamic import html2canvas
      const html2canvas = (await import('html2canvas')).default

      // Step 1: Convert all images in HTML to Base64
      console.log('[Export] Converting images to Base64...')
      const htmlWithBase64 = await convertHtmlImagesToBase64(renderedHtml)

      // Step 2: Create a hidden iframe in the main document (not sandboxed)
      // This avoids cross-origin issues with the sandboxed iframe
      const tempIframe = document.createElement('iframe')
      tempIframe.style.cssText = 'position: fixed; left: -9999px; top: 0; width: 1200px; height: 800px; border: none; visibility: hidden;'
      document.body.appendChild(tempIframe)

      // Step 3: Write HTML content to the temp iframe
      const iframeDoc = tempIframe.contentDocument || tempIframe.contentWindow?.document
      if (!iframeDoc) {
        throw new Error('Cannot access temp iframe')
      }

      // Remove <base> tag from HTML as we already have Base64 images
      const htmlWithoutBase = htmlWithBase64.replace(/<base[^>]*>/gi, '')
      iframeDoc.open()
      iframeDoc.write(htmlWithoutBase)
      iframeDoc.close()

      // Step 4: Wait for content to render and images to load
      await new Promise<void>((resolve) => {
        const checkReady = () => {
          const images = iframeDoc.querySelectorAll('img')
          const allLoaded = Array.from(images).every(img => img.complete)
          if (allLoaded) {
            resolve()
          } else {
            setTimeout(checkReady, 100)
          }
        }
        // Initial delay for DOM rendering
        setTimeout(checkReady, 200)
      })

      // Additional wait for any async rendering
      await new Promise(resolve => setTimeout(resolve, 300))

      // Step 5: Get actual content height and resize iframe
      const bodyHeight = iframeDoc.body.scrollHeight
      const bodyWidth = iframeDoc.body.scrollWidth
      tempIframe.style.width = `${Math.max(bodyWidth, 800)}px`
      tempIframe.style.height = `${bodyHeight + 50}px`

      // Wait for resize to take effect
      await new Promise(resolve => setTimeout(resolve, 100))

      // Step 6: Capture with html2canvas
      console.log('[Export] Capturing with html2canvas...')
      const canvas = await html2canvas(iframeDoc.body, {
        backgroundColor: '#ffffff',
        scale: 2, // Higher resolution
        useCORS: true,
        allowTaint: true,
        logging: false,
        width: Math.max(bodyWidth, 800),
        height: bodyHeight,
      })

      // Step 7: Clean up temp iframe
      document.body.removeChild(tempIframe)

      // Step 8: Convert to blob and download
      canvas.toBlob((blob) => {
        if (blob) {
          const url = URL.createObjectURL(blob)
          const a = document.createElement('a')
          a.href = url
          a.download = `${title.replace(/[^a-zA-Z0-9가-힣]/g, '_')}_${Date.now()}.png`
          document.body.appendChild(a)
          a.click()
          document.body.removeChild(a)
          URL.revokeObjectURL(url)
          console.log('[Export] Image exported successfully')
        }
      }, 'image/png')
    } catch (err) {
      console.error('Failed to export image:', err)
      // Fallback: open HTML with Base64 images in new tab for manual screenshot
      try {
        const htmlWithBase64 = await convertHtmlImagesToBase64(renderedHtml)
        const blob = new Blob([htmlWithBase64], { type: 'text/html' })
        const url = URL.createObjectURL(blob)
        window.open(url, '_blank')
        setTimeout(() => URL.revokeObjectURL(url), 5000)
        alert(t('artifactRenderer.alerts.exportFallback'))
      } catch {
        alert(t('artifactRenderer.alerts.exportFailed'))
      }
    } finally {
      setIsExportingImage(false)
    }
  }, [renderedHtml, title, convertHtmlImagesToBase64])

  // Handle Tab key in textarea (insert tab instead of focus change)
  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (readOnly) return
    if (e.key === 'Tab') {
      e.preventDefault()
      const textarea = e.currentTarget
      const start = textarea.selectionStart
      const end = textarea.selectionEnd

      // Insert 2 spaces for tab
      const newValue = editedCode.substring(0, start) + '  ' + editedCode.substring(end)
      setEditedCode(newValue)
      setHasCodeChanges(newValue !== content)

      // Move cursor after the inserted spaces
      requestAnimationFrame(() => {
        textarea.selectionStart = textarea.selectionEnd = start + 2
      })
    } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      // Ctrl/Cmd + Enter to run
      e.preventDefault()
      handleRunCode()
    }
  }, [editedCode, content, handleRunCode, readOnly])

  // No content - show placeholder
  if (!content) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center bg-ide-bg text-ide-muted p-8">
        <Sparkles size={48} className="mb-4 opacity-30 text-purple-400" />
        <div className="text-lg mb-2">{t('artifactRenderer.empty.title')}</div>
        <div className="text-sm text-center max-w-md">
          {t('artifactRenderer.empty.description')}
        </div>
      </div>
    )
  }

  const shell = (
    <div
      className={`flex flex-col bg-ide-bg overflow-hidden ${isFullscreen ? 'fixed inset-0' : 'flex-1'}`}
      style={
        isFullscreen
          ? { zIndex: 'calc(var(--z-modal) + 1)' }
          : captureMode || chromeLess
            ? {
                display: 'flex',
                flexDirection: 'column',
                width: '100%',
                height: '100%',
              }
            : undefined
      }
      data-artifact-fullscreen={isFullscreen ? 'true' : 'false'}
      data-artifact-capture-mode={captureMode ? 'true' : 'false'}
      data-artifact-chrome={chromeLess ? 'none' : 'full'}
    >
      {/* Header */}
      {!captureMode && !chromeLess && <div className="flex items-center justify-between px-4 py-2 border-b border-ide-border shrink-0">
        <div className="flex items-center gap-2 text-sm min-w-0">
          <TypeIcon size={16} className={typeConfig.color} />
          <span className="font-medium text-ide-text truncate">{title}</span>
          <span className={`text-xs px-1.5 py-0.5 rounded ${typeConfig.color} bg-current/10`}>
            {typeConfig.label}
          </span>

          {/* Streaming indicator */}
          {isStreaming && (
            <div className="flex items-center gap-1 text-yellow-400">
              <Loader2 size={12} className="animate-spin" />
              <span className="text-xs">{t('artifactRenderer.streaming')}</span>
            </div>
          )}

          {headerAccessory}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {/* View mode toggle: Preview / Code */}
          <div className="flex items-center bg-ide-bg rounded p-0.5 mr-1">
            <button
              onClick={() => setViewMode('preview')}
              className={`p-1.5 rounded transition-colors ${viewMode === 'preview' ? 'bg-purple-500/20 text-purple-400' : 'text-ide-muted hover:text-ide-text'}`}
              title={t('artifactRenderer.view.previewTitle')}
            >
              <Eye size={14} />
            </button>
            <button
              onClick={() => setViewMode('code')}
              className={`p-1.5 rounded transition-colors ${viewMode === 'code' ? 'bg-purple-500/20 text-purple-400' : 'text-ide-muted hover:text-ide-text'}`}
              title={t('artifactRenderer.view.codeTitle')}
            >
              <Code2 size={14} />
            </button>
          </div>

          {/* Console toggle */}
          <button
            onClick={() => supportsConsoleCapture && setShowConsole(!showConsole)}
            disabled={!supportsConsoleCapture}
            className={`p-1.5 rounded ${supportsConsoleCapture ? 'hover:bg-ide-hover' : 'cursor-not-allowed'} ${showConsole ? 'text-purple-400' : 'text-ide-muted'} relative ${!supportsConsoleCapture ? 'opacity-40' : ''}`}
            title={supportsConsoleCapture ? t('artifactRenderer.actions.toggleConsole') : 'Console capture is unavailable for app runtime previews'}
          >
            <Terminal size={14} />
            {supportsConsoleCapture && consoleLogs.some(l => l.level === 'error') && (
              <span className="absolute -top-0.5 -right-0.5 w-2 h-2 bg-red-500 rounded-full" />
            )}
          </button>

          {/* Refresh */}
          <button
            onClick={handleRefresh}
            className="p-1.5 rounded hover:bg-ide-hover text-ide-muted"
            title={t('artifactRenderer.actions.refresh')}
          >
            <RefreshCw size={14} />
          </button>

          {/* Run edited code (only visible in code mode with changes) */}
          {viewMode === 'code' && hasCodeChanges && !readOnly && (
            <button
              onClick={handleRunCode}
              className="flex items-center gap-1 px-2 py-1 rounded bg-green-600 hover:bg-green-500 text-white text-xs font-medium"
              title={t('artifactRenderer.actions.runCode')}
            >
              <Play size={12} />
              <span>{t('artifactRenderer.actions.run')}</span>
            </button>
          )}

          <button
            onClick={handleDownloadOriginal}
            className="p-1.5 rounded hover:bg-ide-hover text-ide-muted"
            title={t('artifactRenderer.actions.downloadOriginal')}
          >
            <Download size={14} />
          </button>

          {/* Export as image */}
          <button
            onClick={handleExportImage}
            disabled={isExportingImage || !supportsImageExport}
            className={`p-1.5 rounded hover:bg-ide-hover ${supportsImageExport ? 'text-ide-muted' : 'text-ide-muted/40 cursor-not-allowed'}`}
            title={t('artifactRenderer.actions.exportImage')}
          >
            {isExportingImage ? <Loader2 size={14} className="animate-spin" /> : <ImageDown size={14} />}
          </button>

          {/* Open in new tab */}
          <button
            onClick={handleOpenInNewTab}
            disabled={!supportsOpenInNewTab}
            className={`p-1.5 rounded hover:bg-ide-hover ${supportsOpenInNewTab ? 'text-ide-muted' : 'text-ide-muted/40 cursor-not-allowed'}`}
            title={t('artifactRenderer.actions.openInNewTab')}
          >
            <ExternalLink size={14} />
          </button>

          {/* Copy */}
          <button
            onClick={handleCopy}
            className="p-1.5 rounded hover:bg-ide-hover text-ide-muted"
            title={t('artifactRenderer.actions.copySource')}
          >
            {copied ? <Check size={14} className="text-green-400" /> : <Copy size={14} />}
          </button>

          {/* Fullscreen */}
          <button
            onClick={toggleFullscreen}
            className="p-1.5 rounded hover:bg-ide-hover text-ide-muted"
            title={isFullscreen ? t('artifactRenderer.actions.exitFullscreen') : t('artifactRenderer.actions.fullscreen')}
          >
            {isFullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>

        </div>
      </div>}

      {/* Error display */}
      {renderError && (
        <div className="flex items-center gap-2 px-4 py-2 bg-red-500/20 text-red-400 text-sm shrink-0">
          <AlertTriangle size={14} />
          <span>{renderError}</span>
        </div>
      )}

      {/* Main content area */}
      <div
        className="flex-1 flex flex-col min-h-0"
        style={captureMode || chromeLess ? { display: 'flex', flexDirection: 'column', flex: '1 1 0%', minHeight: 0 } : undefined}
      >
        {/* Content container - switches between Preview and Code view */}
        <div
          className="flex-1 relative min-h-0"
          style={captureMode || chromeLess ? { position: 'relative', flex: '1 1 0%', minHeight: 0, overflow: 'hidden' } : undefined}
        >
          {viewMode === 'preview' ? (
            <>
              {/* Skeleton: Show when no content yet or loading */}
              {(!content && isStreaming) || (!renderedHtml && !content) || isReactRuntimeLoading ? (
                <ArtifactSkeleton
                  artifactType={artifactType}
                  isStreaming={isStreaming || isReactRuntimeLoading}
                  message={
                    isStreaming
                      ? t('artifactRenderer.skeleton.creating')
                      : isReactRuntimeLoading
                        ? 'Analyzing React runtime...'
                        : t('artifactRenderer.skeleton.waiting')
                  }
                />
              ) : (
                <>
                  {/* Loading overlay - show skeleton overlay during refresh */}
                  {isLoading && (
                    <div className="absolute inset-0 z-10">
                      <ArtifactSkeleton
                        artifactType={artifactType}
                        isStreaming={false}
                        message={t('artifactRenderer.skeleton.rendering')}
                      />
                    </div>
                  )}

                  {invalidReactDiagnostics.length > 0 && (
                    <div className="h-full overflow-auto bg-ide-bg p-6">
                      <div className="mx-auto max-w-3xl rounded-xl border border-red-500/30 bg-red-500/10 p-5">
                        <div className="mb-4 flex items-center gap-2 text-red-300">
                          <AlertTriangle size={18} />
                          <h3 className="text-sm font-semibold">Invalid React artifact</h3>
                        </div>
                        <p className="mb-4 text-sm text-red-100/80">
                          This artifact cannot run as a self-contained preview. Fix the source in the code tab and run it again.
                        </p>
                        <div className="space-y-3">
                          {invalidReactDiagnostics.map((diagnostic, index) => (
                            <div key={`${diagnostic.source}:${diagnostic.line ?? 'na'}:${diagnostic.column ?? 'na'}:${index}`} className="rounded-lg bg-black/20 p-3 font-mono text-xs text-red-100">
                              <div className="mb-1 text-red-200/80">
                                {diagnostic.line != null
                                  ? `Line ${diagnostic.line}${diagnostic.column != null ? `:${diagnostic.column}` : ''}`
                                  : diagnostic.source === 'artifact'
                                    ? 'Artifact validation'
                                    : 'TypeScript'}
                              </div>
                              <div className="whitespace-pre-wrap break-words">{diagnostic.message}</div>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  )}

                  {isSandpackArtifact && reactRuntimeAnalysis?.sandpack && (
                    <Suspense fallback={<ArtifactSkeleton artifactType={artifactType} isStreaming={false} message={t('artifactRenderer.skeleton.rendering')} />}>
                      <ArtifactSandpackPreview
                        key={`${renderKey}:${title}`}
                        config={reactRuntimeAnalysis.sandpack}
                        title={title}
                        previewId={previewId}
                        captureMode={captureMode}
                        captureTimeoutMs={captureTimeoutMs}
                        onCaptureStateChange={reportCaptureState}
                      />
                    </Suspense>
                  )}

                  {/* Sandboxed iframe using srcdoc */}
                  {renderedHtml && (
                    <iframe
                      key={renderKey}
                      ref={iframeRef}
                      srcDoc={renderedHtml}
                      sandbox="allow-scripts"
                      onLoad={handleIframeLoad}
                      className="w-full h-full border-0 bg-ide-bg"
                      style={captureMode || chromeLess ? { position: 'absolute', inset: 0, display: 'block', width: '100%', height: '100%' } : undefined}
                      title={title}
                    />
                  )}
                </>
              )}
            </>
          ) : (
            /* Code view - editable source code (theme-aware) */
            <div
              className="w-full h-full flex flex-col"
              style={{ backgroundColor: codeEditorColors.bg }}
            >
              {/* Editor header with hints */}
              <div
                className="flex items-center justify-between px-4 py-2 shrink-0"
                style={{
                  backgroundColor: codeEditorColors.headerBg,
                  borderBottom: `1px solid ${codeEditorColors.border}`
                }}
              >
                <div className="flex items-center gap-2 text-xs" style={{ color: codeEditorColors.labelText }}>
                  <Code2 size={12} />
                  <span>{t('artifactRenderer.editor.title')}</span>
                  {hasCodeChanges && (
                    <span
                      className="px-1.5 py-0.5 rounded text-[10px]"
                      style={{
                        backgroundColor: codeEditorColors.changedBadgeBg,
                        color: codeEditorColors.changedBadgeText
                      }}
                    >
                      {t('artifactRenderer.editor.edited')}
                    </span>
                  )}
                </div>
                {!readOnly && (
                  <div className="text-xs" style={{ color: codeEditorColors.kbdText }}>
                    <kbd
                      className="px-1 py-0.5 rounded text-[10px]"
                      style={{ backgroundColor: codeEditorColors.kbd }}
                    >Ctrl</kbd>
                    {' + '}
                    <kbd
                      className="px-1 py-0.5 rounded text-[10px]"
                      style={{ backgroundColor: codeEditorColors.kbd }}
                    >Enter</kbd>
                    {` ${t('artifactRenderer.editor.runHint')}`}
                  </div>
                )}
              </div>

              {/* Editable code area with line numbers */}
              <div className="flex-1 flex overflow-hidden">
                {/* Line numbers */}
                <div
                  ref={lineNumbersRef}
                  className="py-4 pr-2 select-none overflow-hidden"
                  style={{
                    backgroundColor: codeEditorColors.bg,
                    borderRight: `1px solid ${codeEditorColors.border}`
                  }}
                >
                  <div
                    className="flex flex-col text-right text-xs font-mono leading-relaxed"
                    style={{ color: codeEditorColors.lineNumber }}
                  >
                    {editedCode.split('\n').map((_, i) => (
                      <div key={i} className="px-3 h-[1.625rem]">{i + 1}</div>
                    ))}
                  </div>
                </div>

                {/* Textarea for editing */}
                <textarea
                  ref={textareaRef}
                  value={editedCode}
                  onChange={handleCodeChange}
                  onKeyDown={handleKeyDown}
                  onScroll={handleCodeScroll}
                  readOnly={readOnly}
                  aria-readonly={readOnly}
                  spellCheck={false}
                  className={`flex-1 p-4 text-sm font-mono leading-relaxed resize-none outline-none border-none focus:ring-0 overflow-auto whitespace-pre ${readOnly ? 'cursor-default opacity-90' : ''}`}
                  style={{
                    tabSize: 2,
                    lineHeight: '1.625rem',
                    backgroundColor: codeEditorColors.bg,
                    color: codeEditorColors.text,
                  }}
                  placeholder={t('artifactRenderer.editor.placeholder')}
                />
              </div>
            </div>
          )}
        </div>

        {/* Console panel */}
        {!captureMode && !chromeLess && showConsole && (
          <div className="h-32 bg-[#1a1a1a] border-t border-ide-border flex flex-col shrink-0">
            <div className="flex items-center justify-between px-3 py-1 bg-[#252526] border-b border-[#3c3c3c]">
              <div className="flex items-center gap-2 text-xs text-gray-400">
                <Terminal size={12} />
                <span>{t('artifactRenderer.console.title')}</span>
                {consoleLogs.length > 0 && (
                  <span className="text-gray-500">({consoleLogs.length})</span>
                )}
              </div>
              <button
                onClick={handleClearConsole}
                className="text-xs text-gray-500 hover:text-gray-300"
              >
                {t('artifactRenderer.console.clear')}
              </button>
            </div>

            <div className="flex-1 overflow-auto p-2 font-mono text-xs">
              {consoleLogs.length === 0 ? (
                <div className="text-gray-500 text-center py-2">{t('artifactRenderer.console.noOutput')}</div>
              ) : (
                consoleLogs.map((log, i) => (
                  <div
                    key={i}
                    className={`py-0.5 ${log.level === 'error' ? 'text-red-400' :
                        log.level === 'warn' ? 'text-yellow-400' :
                          log.level === 'info' ? 'text-blue-400' :
                            'text-gray-300'
                      }`}
                  >
                    <span className="text-gray-600 mr-2 select-none">
                      [{log.level}]
                    </span>
                    {log.message}
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )

  if (isFullscreen && typeof document !== 'undefined') {
    return createPortal(shell, document.body)
  }

  return shell
}

export default memo(ArtifactRenderer)
