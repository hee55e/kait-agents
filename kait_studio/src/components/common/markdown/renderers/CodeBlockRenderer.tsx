import clsx from 'clsx'
import { Check, Code2, Copy, Eye, Play, Power, RefreshCw } from 'lucide-react'
import { memo, useCallback, useContext, useEffect, useMemo, useRef, useState, type ComponentType, type CSSProperties } from 'react'
import { Prism as SyntaxHighlighter } from 'react-syntax-highlighter'
import { oneDark } from 'react-syntax-highlighter/dist/esm/styles/prism'

import { useResolveChatViewportScopeForOpen } from '../../../chat/ChatRuntimeScopeContext'
import { ResponseChoiceSubmitContext } from '../../../chat/contracts/responseChoiceSubmit'
import { ResponseLoginMediaContext } from '../../../chat/contracts/responseLoginMedia'
import { applyViewportScopeState, isStateInViewportScope, type NormalizedViewportScope } from '../../../chat/core/viewportScope'
import apiClient from '../../../../api/client'
import useStore from '../../../../stores/useStore'
import { resolveSurface, resolveSurfaceDisposition } from '../surfaces/surfaceCatalog'
import SurfaceUnavailableNotice from '../surfaces/SurfaceUnavailableNotice'
import { openOrFocusCommandRunnerViewport } from '../../terminal/viewportBridge'
import {
  getMarkdownLanguageHook,
  MARKDOWN_CLASS_HOOKS,
} from '../markdownClassHooks'

export interface CodeBlockRendererProps {
  code: string
  language: string
  deferHighlighting?: boolean
  manualHighlighting?: boolean
  responseLoginDeclaration?: boolean
}

type MarkdownArtifactPreviewType = 'html' | 'svg' | 'mermaid' | 'react'

export interface MarkdownArtifactPreviewDescriptor {
  artifactType: MarkdownArtifactPreviewType
  language: string
  title: string
  actionLabel: string
}

export interface MarkdownCodeRunDescriptor {
  language: string
  runtimeLabel: string
  title: string
  actionLabel: string
  command: string
}

export function normalizeMarkdownCodeLanguage(lang: string | null | undefined): string {
  if (!lang) return 'text'
  const normalized = lang.toLowerCase().trim()
  const aliases: Record<string, string> = {
    'js': 'javascript',
    'ts': 'typescript',
    'py': 'python',
    'rb': 'ruby',
    'sh': 'bash',
    'shell': 'bash',
    'zsh': 'bash',
    'yml': 'yaml',
    'md': 'markdown',
    'jsx': 'jsx',
    'tsx': 'tsx',
    'cs': 'csharp',
    'c++': 'cpp',
    'objective-c': 'objectivec',
  }
  return aliases[normalized] || normalized
}

function hashMarkdownArtifactSource(value: string): string {
  let hash = 2166136261
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index)
    hash = Math.imul(hash, 16777619)
  }
  return (hash >>> 0).toString(36)
}

function countMarkdownCodeLines(code: string): number {
  if (!code) return 1

  let lineCount = 1
  for (let index = 0; index < code.length; index += 1) {
    if (code.charCodeAt(index) === 10) {
      lineCount += 1
    }
  }
  return lineCount
}

function supportsCodeBlockIntersectionObserver(): boolean {
  return typeof window !== 'undefined' && typeof window.IntersectionObserver === 'function'
}

function looksLikeSvgMarkup(code: string): boolean {
  return code.trimStart().toLowerCase().startsWith('<svg')
}

export function resolveMarkdownArtifactPreview(
  language: string,
  code: string
): MarkdownArtifactPreviewDescriptor | null {
  const normalized = normalizeMarkdownCodeLanguage(language)
  switch (normalized) {
    case 'html':
    case 'htm':
      return {
        artifactType: 'html',
        language: 'html',
        title: 'HTML Preview',
        actionLabel: 'Open Preview',
      }
    case 'svg':
      return {
        artifactType: 'svg',
        language: 'svg',
        title: 'SVG Preview',
        actionLabel: 'Open Preview',
      }
    case 'xml':
      if (looksLikeSvgMarkup(code)) {
        return {
          artifactType: 'svg',
          language: 'svg',
          title: 'SVG Preview',
          actionLabel: 'Open Preview',
        }
      }
      return null
    case 'mermaid':
    case 'mmd':
      return {
        artifactType: 'mermaid',
        language: 'mermaid',
        title: 'Mermaid Preview',
        actionLabel: 'Open Preview',
      }
    case 'react':
    case 'jsx':
    case 'tsx':
      return {
        artifactType: 'react',
        language: normalized,
        title: 'React Preview',
        actionLabel: 'Open Preview',
      }
    default:
      return null
  }
}

function encodeSnippetToBase64(code: string): string {
  const bytes = new TextEncoder().encode(code)
  let binary = ''
  for (const byte of bytes) {
    binary += String.fromCharCode(byte)
  }
  return btoa(binary)
}

export function resolveMarkdownCodeRunAction(
  language: string,
  code: string
): MarkdownCodeRunDescriptor | null {
  const normalized = normalizeMarkdownCodeLanguage(language)
  const encodedSnippet = encodeSnippetToBase64(code)

  switch (normalized) {
    case 'python':
      return {
        language: 'python',
        runtimeLabel: 'Python',
        title: 'Run Python snippet',
        actionLabel: 'Run code',
        command: `python -c "import base64; exec(compile(base64.b64decode('${encodedSnippet}').decode('utf-8'), '<kait-markdown>', 'exec'), {'__name__': '__main__'})"`,
      }
    case 'javascript':
      return {
        language: 'javascript',
        runtimeLabel: 'Node.js',
        title: 'Run JavaScript snippet',
        actionLabel: 'Run code',
        command: `node -e "eval(Buffer.from('${encodedSnippet}','base64').toString('utf8'))"`,
      }
    default:
      return null
  }
}

export function buildMarkdownArtifactAppId(
  preview: MarkdownArtifactPreviewDescriptor,
  code: string
): string {
  return `markdown-artifact:${preview.artifactType}:${hashMarkdownArtifactSource(`${preview.language}:${code}`)}`
}

function findScopedMarkdownArtifactViewport(
  appId: string,
  scope: NormalizedViewportScope | null
) {
  const { viewportInstances } = useStore.getState()
  return viewportInstances.find((instance) => (
    instance.type === 'app' &&
    (instance.state?.app_id === appId || instance.state?.viewport_id === appId) &&
    isStateInViewportScope(instance.state, scope)
  )) || null
}

const CODE_BLOCK_THEME_STYLE = {
  ...oneDark,
  'pre[class*="language-"]': {
    ...(oneDark['pre[class*="language-"]'] as Record<string, unknown>),
    margin: 0,
    padding: '0.72rem 0.9rem',
    background: 'var(--bg-primary)',
    fontSize: '0.8125rem',
    lineHeight: '1.52',
    whiteSpace: 'pre',
    wordBreak: 'normal',
    overflowWrap: 'normal',
  },
  'code[class*="language-"]': {
    ...(oneDark['code[class*="language-"]'] as Record<string, unknown>),
    background: 'transparent',
    fontFamily: 'var(--font-mono)',
    tabSize: 4,
    MozTabSize: 4,
  },
}

const CODE_BLOCK_LINE_NUMBER_BASE_STYLE: CSSProperties = {
  paddingRight: '1em',
  color: 'var(--text-muted)',
  opacity: 0.4,
  userSelect: 'none',
  textAlign: 'right',
}

const CODE_BLOCK_CUSTOM_STYLE: CSSProperties = {
  margin: 0,
  borderRadius: 0,
  minWidth: 'max-content',
}

const CODE_BLOCK_HIGHLIGHT_CHAR_THRESHOLD = 12000
const CODE_BLOCK_HIGHLIGHT_LINE_THRESHOLD = 240
const CODE_BLOCK_LINE_NUMBER_LINE_THRESHOLD = 160
const CODE_BLOCK_AUTO_HIGHLIGHT_ROOT_MARGIN = '900px 0px'
export const MARKDOWN_CODE_BLOCK_SCROLL_CLASS = 'markdown-code-block-scroll overflow-x-auto scrollbar-thin scrollbar-thumb-ide-border scrollbar-track-transparent'
const CODE_BLOCK_FALLBACK_PRE_STYLE: CSSProperties = {
  margin: 0,
  padding: '0.72rem 0.9rem',
  minWidth: 'max-content',
  background: 'var(--bg-primary)',
  fontSize: '0.8125rem',
  lineHeight: '1.52',
  whiteSpace: 'pre',
  wordBreak: 'normal',
  overflowWrap: 'normal',
  fontFamily: 'var(--font-mono)',
  tabSize: 4,
  MozTabSize: 4,
}

const CodeBlockSyntaxHighlighter = memo(SyntaxHighlighter as ComponentType<any>)
CodeBlockSyntaxHighlighter.displayName = 'CodeBlockSyntaxHighlighter'

const CODE_BLOCK_PRE_TAG_BY_LANGUAGE = new Map<string, ComponentType<any>>()

function getCodeBlockPreTag(normalizedLang: string): ComponentType<any> {
  const cached = CODE_BLOCK_PRE_TAG_BY_LANGUAGE.get(normalizedLang)
  if (cached) return cached

  const CodeBlockPreTag = ({ className, ...props }: any) => (
    <pre
      {...props}
      className={clsx(MARKDOWN_CLASS_HOOKS.codeBlockPre, className)}
      data-language={normalizedLang}
    />
  )
  CodeBlockPreTag.displayName = `CodeBlockPreTag(${normalizedLang})`
  CODE_BLOCK_PRE_TAG_BY_LANGUAGE.set(normalizedLang, CodeBlockPreTag)
  return CodeBlockPreTag
}

const StandardCodeBlockRenderer = memo(function StandardCodeBlockRenderer({
  language,
  code,
  deferHighlighting = false,
  manualHighlighting = false,
}: CodeBlockRendererProps) {
  const [copied, setCopied] = useState(false)
  const [actionPending, setActionPending] = useState<'copy' | 'run' | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const containerRef = useRef<HTMLDivElement | null>(null)
  const normalizedLang = normalizeMarkdownCodeLanguage(language)
  const codeBlockLabel = language.trim() || 'text'
  const lineCount = useMemo(() => countMarkdownCodeLines(code), [code])
  const isLargeCodeBlock = lineCount >= CODE_BLOCK_HIGHLIGHT_LINE_THRESHOLD || code.length >= CODE_BLOCK_HIGHLIGHT_CHAR_THRESHOLD
  const [highlightLargeBlock, setHighlightLargeBlock] = useState(false)
  const wasDeferredHighlightingRef = useRef(deferHighlighting || manualHighlighting)
  const [isPostStreamHighlightReady, setPostStreamHighlightReady] = useState(
    () => !deferHighlighting && !manualHighlighting
  )
  const [isAutoHighlightCandidateVisible, setAutoHighlightCandidateVisible] = useState(
    () => !supportsCodeBlockIntersectionObserver()
  )
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()
  const preview = useMemo(
    () => resolveMarkdownArtifactPreview(normalizedLang, code),
    [normalizedLang, code]
  )
  const runAction = useMemo(
    () => resolveMarkdownCodeRunAction(normalizedLang, code),
    [normalizedLang, code]
  )
  const previewAppId = useMemo(
    () => (preview ? buildMarkdownArtifactAppId(preview, code) : null),
    [preview, code]
  )

  const lastCodeIdentityRef = useRef({ code, language })

  useEffect(() => {
    const previousIdentity = lastCodeIdentityRef.current
    const codeIdentityChanged = previousIdentity.code !== code || previousIdentity.language !== language
    lastCodeIdentityRef.current = { code, language }

    if (!codeIdentityChanged) return

    setHighlightLargeBlock(false)
    if (deferHighlighting || manualHighlighting) {
      wasDeferredHighlightingRef.current = true
      setPostStreamHighlightReady(false)
      return
    }

    wasDeferredHighlightingRef.current = false
    setPostStreamHighlightReady(true)
  }, [code, deferHighlighting, language, manualHighlighting])

  useEffect(() => {
    setAutoHighlightCandidateVisible((current) => {
      const nextVisible = !supportsCodeBlockIntersectionObserver()
      return current === nextVisible ? current : nextVisible
    })
  }, [code, normalizedLang])

  useEffect(() => {
    if (deferHighlighting || manualHighlighting) {
      wasDeferredHighlightingRef.current = true
      setPostStreamHighlightReady(false)
      return
    }

    if (!wasDeferredHighlightingRef.current) {
      setPostStreamHighlightReady(true)
    }
  }, [deferHighlighting, manualHighlighting])

  useEffect(() => {
    if (!supportsCodeBlockIntersectionObserver()) return undefined
    if (deferHighlighting || manualHighlighting || !isLargeCodeBlock) return undefined

    const target = containerRef.current
    if (!target) return undefined

    const observer = new IntersectionObserver((entries) => {
      const isVisible = entries.some((entry) => entry.isIntersecting || entry.intersectionRatio > 0)
      if (!isVisible) return

      setAutoHighlightCandidateVisible(true)
      observer.disconnect()
    }, {
      root: null,
      rootMargin: CODE_BLOCK_AUTO_HIGHLIGHT_ROOT_MARGIN,
      threshold: 0,
    })

    observer.observe(target)
    return () => observer.disconnect()
  }, [code, deferHighlighting, isLargeCodeBlock, manualHighlighting, normalizedLang])

  const isManualHighlightPending = manualHighlighting && !highlightLargeBlock
  const isPostStreamHighlightPending = !deferHighlighting && !manualHighlighting && !isPostStreamHighlightReady
  const shouldUseFallbackRenderer = deferHighlighting || isManualHighlightPending || isPostStreamHighlightPending || (isLargeCodeBlock && !highlightLargeBlock && !isAutoHighlightCandidateVisible)
  const showLineNumbers = lineCount > 3 && lineCount <= CODE_BLOCK_LINE_NUMBER_LINE_THRESHOLD
  const lineNumberStyle = useMemo<CSSProperties>(() => ({
    ...CODE_BLOCK_LINE_NUMBER_BASE_STYLE,
    minWidth: lineCount > 99 ? '3.5em' : '2.5em',
  }), [lineCount])
  const codeClassName = useMemo(
    () => clsx(
      MARKDOWN_CLASS_HOOKS.codeBlockCode,
      getMarkdownLanguageHook(normalizedLang)
    ),
    [normalizedLang]
  )
  const codeTagProps = useMemo(
    () => ({ className: codeClassName }),
    [codeClassName]
  )
  const PreTag = useMemo(() => getCodeBlockPreTag(normalizedLang), [normalizedLang])
  const showManualHighlightButton = !deferHighlighting && (isManualHighlightPending || isPostStreamHighlightPending || (isLargeCodeBlock && !highlightLargeBlock))

  const handleEnableHighlighting = useCallback(() => {
    wasDeferredHighlightingRef.current = false
    setPostStreamHighlightReady(true)
    setHighlightLargeBlock(true)
  }, [])

  const handleCopy = async () => {
    try {
      setActionPending('copy')
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    } finally {
      setActionPending((current) => (current === 'copy' ? null : current))
    }
  }

  const handleOpenPreview = useCallback(() => {
    if (!preview || !previewAppId) return

    const viewportScope = resolveViewportScopeForOpen()
    const viewportState = applyViewportScopeState({
      viewport_id: previewAppId,
      app_id: previewAppId,
      artifactType: preview.artifactType,
      title: preview.title,
      content: code,
      language: preview.language,
      isStreaming: false,
    }, viewportScope)

    const store = useStore.getState()
    const existingViewport = findScopedMarkdownArtifactViewport(previewAppId, viewportScope)
    if (existingViewport) {
      store.updateViewportState(existingViewport.id, viewportState)
      store.activateViewport(existingViewport.id)
      return
    }

    store.createViewportInstance('app', viewportState, preview.title)
  }, [code, preview, previewAppId, resolveViewportScopeForOpen])

  const handleRun = useCallback(async () => {
    if (!runAction) return

    setActionPending('run')
    setActionError(null)
    try {
      const response = await apiClient.executeUtcpTool('shell', {
        action: 'run',
        background: true,
        command: runAction.command,
        validation_mode: 'strict',
        view: 'full',
      })

      const payload = (response.output && typeof response.output === 'object' && !Array.isArray(response.output))
        ? response.output as Record<string, unknown>
        : (response as unknown as Record<string, unknown>)
      const success = response.success !== false && payload.success !== false
      if (!success) {
        const message = typeof payload.error === 'string'
          ? payload.error
          : response.error || 'Failed to start code execution'
        setActionError(message)
        return
      }

      const commandId = typeof payload.command_id === 'string' ? payload.command_id : null
      if (!commandId) {
        setActionError('Shell execution started without a command ID')
        return
      }

      const store = useStore.getState()
      openOrFocusCommandRunnerViewport(
        {
          commandId,
          command: runAction.command,
          status: typeof payload.status === 'string' ? payload.status : 'running',
          exitCode: typeof payload.exit_code === 'number' ? payload.exit_code : null,
          error: typeof payload.error === 'string' ? payload.error : null,
          toolName: 'shell',
        },
        {
          viewportInstances: store.viewportInstances,
          createViewportInstance: store.createViewportInstance,
          updateViewportSession: store.updateViewportSession,
          updateViewportState: store.updateViewportState,
          activateViewport: store.activateViewport,
          ensureViewportPanelOpen: () => {
            if (!store.viewportPanelOpen) {
              store.toggleViewportPanel()
            }
          },
        }
      )
    } catch (err) {
      setActionError((err as Error).message || 'Failed to start code execution')
    } finally {
      setActionPending((current) => (current === 'run' ? null : current))
    }
  }, [runAction])

  return (
    <div
      ref={containerRef}
      className={clsx(
        MARKDOWN_CLASS_HOOKS.codeBlockContainer,
        getMarkdownLanguageHook(normalizedLang),
        'my-2 overflow-hidden rounded-lg border border-ide-border/50 bg-ide-bg shadow-[inset_0_1px_0_rgba(255,255,255,0.018)]'
      )}
      data-language={normalizedLang}
    >
      <div className={clsx(MARKDOWN_CLASS_HOOKS.codeBlockHeader, 'flex min-h-7 items-center justify-between gap-2 border-b px-3 py-1')}>
        <div className="flex min-w-0 items-center gap-1.5">
          <Code2 size={13} className="shrink-0" />
          <span className={clsx(MARKDOWN_CLASS_HOOKS.codeBlockLanguage, 'truncate text-[11px] font-medium tracking-[-0.01em]')}>
            Code · {codeBlockLabel}
          </span>
          {lineCount > 1 && (
            <span className="text-[10.5px]">{lineCount} lines</span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {runAction && (
            <button
              onClick={() => void handleRun()}
              className={clsx(
                MARKDOWN_CLASS_HOOKS.codeBlockRunButton,
                'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10.5px] font-medium transition-all duration-200 hover:border-ide-border hover:text-ide-text'
              )}
              title={runAction.title}
              aria-label={runAction.actionLabel}
              disabled={actionPending === 'run'}
            >
              {actionPending === 'run' ? <RefreshCw size={13} className="animate-spin" /> : <Play size={13} className="fill-current" />}
              <span>Run</span>
            </button>
          )}
          {preview && (
            <button
              onClick={handleOpenPreview}
              className={clsx(
                MARKDOWN_CLASS_HOOKS.codeBlockPreviewButton,
                'inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[10.5px] font-medium transition-all duration-200 hover:border-ide-border hover:text-ide-text'
              )}
              title={preview.actionLabel}
              aria-label={preview.actionLabel}
            >
              <Eye size={13} />
              <span>Preview</span>
            </button>
          )}
          {showManualHighlightButton && (
            <button
              onClick={handleEnableHighlighting}
              className={clsx(
                MARKDOWN_CLASS_HOOKS.codeBlockPreviewButton,
                'rounded-md p-1 text-amber-300/70 transition-all duration-200 hover:bg-amber-500/10 hover:text-amber-200'
              )}
              title="Enable syntax highlighting"
              aria-label="Render syntax highlighting"
            >
              <Power size={13} />
            </button>
          )}
          <button
            onClick={handleCopy}
            className={clsx(
              MARKDOWN_CLASS_HOOKS.codeBlockCopyButton,
              'rounded-md p-1 transition-all duration-200',
              copied
                ? 'text-ide-success'
                : 'hover:text-ide-text'
            )}
            title={copied ? 'Copied!' : 'Copy code'}
            aria-label={copied ? 'Copied!' : 'Copy code'}
            disabled={actionPending === 'run'}
          >
            {copied ? <Check size={14} /> : <Copy size={14} />}
          </button>
        </div>
      </div>
      {actionError && (
        <div className="border-b border-red-500/15 bg-red-500/8 px-3.5 py-1.5 text-[11px] text-red-300">
          {actionError}
        </div>
      )}
      {isLargeCodeBlock && !highlightLargeBlock && !deferHighlighting && (
        <div className="border-b border-amber-500/15 bg-amber-500/8 px-3.5 py-1.5 text-[11px] text-amber-100/90">
          Syntax highlighting is paused for this large code block to keep chat rendering responsive.
        </div>
      )}
      <div
        className={MARKDOWN_CODE_BLOCK_SCROLL_CLASS}
        role="region"
        aria-label={`Scrollable ${normalizedLang} code block`}
        tabIndex={0}
      >
        {shouldUseFallbackRenderer ? (
          <pre
            className={clsx(MARKDOWN_CLASS_HOOKS.codeBlockPre, 'overflow-x-auto')}
            data-language={normalizedLang}
            data-highlight-deferred={deferHighlighting || isManualHighlightPending || isPostStreamHighlightPending || (isLargeCodeBlock && !highlightLargeBlock) ? 'true' : undefined}
            style={CODE_BLOCK_FALLBACK_PRE_STYLE}
          >
            <code className={codeClassName}>{code}</code>
          </pre>
        ) : (
          <CodeBlockSyntaxHighlighter
            language={normalizedLang}
            style={CODE_BLOCK_THEME_STYLE as any}
            showLineNumbers={showLineNumbers}
            lineNumberStyle={lineNumberStyle}
            wrapLines={showLineNumbers}
            wrapLongLines={false}
            customStyle={CODE_BLOCK_CUSTOM_STYLE}
            PreTag={PreTag}
            codeTagProps={codeTagProps}
          >
            {code}
          </CodeBlockSyntaxHighlighter>
        )}
      </div>
    </div>
  )
}, (prevProps, nextProps) => (
  prevProps.language === nextProps.language &&
  prevProps.code === nextProps.code &&
  prevProps.deferHighlighting === nextProps.deferHighlighting &&
  prevProps.manualHighlighting === nextProps.manualHighlighting
))

// The stored text stays provider-neutral. Only a catalogued fence language selects a native
// surface; ordinary code fences and image markdown retain their meaning. Adding a card is one
// entry in `surfaces/surfaceCatalog.ts` plus one component — not another branch here.
const CodeBlockRenderer = memo(function CodeBlockRenderer(props: CodeBlockRendererProps) {
  const loginScope = useContext(ResponseLoginMediaContext)
  const submit = useContext(ResponseChoiceSubmitContext)
  const language = normalizeMarkdownCodeLanguage(props.language)
  const surface = resolveSurface(language)
  if (surface) {
    const disposition = resolveSurfaceDisposition(surface, {
      loginScope,
      submit,
      declaration: props.responseLoginDeclaration === true,
    })
    if (disposition === 'render') {
      const Surface = surface.Component
      return <Surface code={props.code} ctx={{
        loginScope,
        submit,
        declaration: props.responseLoginDeclaration === true,
        deferHighlighting: props.deferHighlighting,
      }} />
    }
    // 'suppress': a duplicate declaration already claimed this turn.
    if (disposition === 'suppress') return null
    // 'fallback': the language *is* a surface, but this view cannot honour its precondition (no
    // send channel, or no execution identity). Handing the payload to the code-block renderer was
    // the old answer, and it was a design failure rather than a safe degradation: the Owner was
    // shown `{"version":1,"options":[...]}` — the wire format — where the reply's actual choices
    // should have been, and there was nothing left to answer. A surface exists to prevent exactly
    // that. Keep the meaning readable and the raw payload one disclosure away for debugging.
    return <SurfaceUnavailableNotice language={language} code={props.code} />
  }
  return <StandardCodeBlockRenderer {...props} />
})

export default CodeBlockRenderer
