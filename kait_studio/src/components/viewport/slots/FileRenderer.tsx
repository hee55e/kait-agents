import { useTranslation, type TranslationKey } from '../../../locales'
/**
 * FileRenderer - Monaco-based file editor for viewport
 *
 * Features:
 * - Full Monaco Editor with syntax highlighting
 * - File editing with save functionality (Ctrl+S)
 * - VSCode-style diff decorations (green added, red gutter for removed)
 * - Diff toggle and clear controls
 * - Diff state persistence and recovery
 */
import { Suspense, lazy, useState, useEffect, useMemo, useCallback, useRef, useDeferredValue, useId, memo } from 'react'
import UnifiedDiffTable from '../../common/UnifiedDiffTable'
import MarkdownRenderer from '../../common/MarkdownRenderer'
import { resolveMarkdownDocumentLink } from '../../common/markdown/markdownLinkSyntax'
import type { MouseEvent } from 'react'
import type { editor } from 'monaco-editor'
import type { Monaco, OnMount, DiffOnMount } from '@monaco-editor/react'
import { shallow } from 'zustand/shallow'
import {
  FileCode,
  RefreshCw,
  AlertCircle,
  Save,
  Copy,
  Check,
  GitBranch,
  Circle,
  RotateCcw,
  Eye,
  EyeOff,
  Info,
  Play,
  FolderSearch,
  Sparkles,
} from 'lucide-react'
import apiClient from '../../../api/client'
import {
  openMonacoTextFile,
  shouldUseMonacoVscodeTextModels,
  type MonacoTextFileReference,
} from '../../../services/monacoTextFiles'
import { persistEditorMode, readEditorMode, subscribeEditorMode, VSCODE_EDITOR_MODE_ENABLED, type EditorMode } from '../../../services/editorMode'
import useStore from '../../../stores/useStore'
import {
  buildDiffAppearancePreviewVars,
  resolveDiffAppearanceSettings,
} from '../../../theme/diffAppearanceContract'
import { buildMonacoDiffThemeDescriptor, ensureMonacoDiffTheme } from '../../../theme/monacoThemeBridge'
import { getMonacoLanguage } from '../../../utils/languageMapping'
import { toMonacoFileUri } from '../../../utils/monacoFileUri'
import { resolveFileBrowserParentPath } from '../../../utils/fileBrowserPath'
import { openOrFocusCommandRunnerViewport } from '../../common/terminal/viewportBridge'
import { summarizeUnifiedDiff, type UnifiedDiffStats } from '../../../utils/diff'
import { resolveViewportScope, applyViewportScopeState } from '../../chat/core/viewportScope'
import { schedulePostPaintIdle } from '../../../utils/postPaintIdle'
import { useViewportLocalBinding } from '../ViewportLocalProvider'
import { resolveFileViewportPrimaryAction } from './fileViewportPrimaryAction'
import { FileBindingBar } from './FileBindingBar'
import {
  buildFileEditorRuntimeSnapshot,
  buildFileAttachmentRows,
  buildFileViewportContextEnvelope,
  buildTextContentSignature,
  countTextLines,
  EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT,
  type FileEditorRuntimeSnapshot,
} from './fileContextAuthoring'

const FileRendererMonacoSurface = lazy(() => import('./FileRendererMonacoSurface'))

let fileViewportMonacoConfigured = false
const FILE_VIEWPORT_MONACO_OPEN_TIMEOUT_MS = 4000
const FILE_DIFF_MAX_COMPUTATION_TIME_MS = 5000
const FILE_DIFF_MAX_FILE_SIZE_MB = 20
const FILE_DIFF_ACCESSIBLE_VIEWER_ONLY = false
const FILE_SNAPSHOT_DIFF_VIRTUALIZE_THRESHOLD = 2048

// =============================================================================
// Types
// =============================================================================

/** Viewport instance type */
export interface ViewportInstance {
  id: string
  type: string
  title: string
  state?: {
    filePath?: string
    diff?: string
    [key: string]: unknown
  }
}

/** Diff statistics */
export interface DiffStats extends Pick<UnifiedDiffStats, 'added' | 'removed'> {
  hunks?: number
  diffChars?: number
}

type FileRendererError = string | { key: TranslationKey }

type DirectFileContentResult = {
  content?: string
  encoding?: string
}

type DirectFileContentReadOptions = {
  noCache?: boolean
}

type FileViewportOpenDeps = {
  openMonacoTextFileImpl?: (filePath: string, initialContent?: string) => Promise<MonacoTextFileReference>
  readFileContentImpl?: (filePath: string, options?: DirectFileContentReadOptions) => Promise<DirectFileContentResult>
  timeoutMs?: number
  noCache?: boolean
  syncVscodeModelToDisk?: boolean
}

type FileViewportOpenResult =
  | {
      mode: 'vscode'
      content: string
      encoding: string
      reference: MonacoTextFileReference
    }
  | {
      mode: 'direct'
      content: string
      encoding: string
    }

function asString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

export async function openFileViewportContent(
  filePath: string,
  deps: FileViewportOpenDeps = {}
): Promise<FileViewportOpenResult> {
  const openMonacoTextFileImpl = deps.openMonacoTextFileImpl ?? openMonacoTextFile
  const readFileContentImpl = deps.readFileContentImpl
    ?? ((path: string, options?: DirectFileContentReadOptions) => apiClient.readFileContent(path, options))
  const timeoutMs = deps.timeoutMs ?? FILE_VIEWPORT_MONACO_OPEN_TIMEOUT_MS
  const response = await readFileContentImpl(filePath, { noCache: deps.noCache })
  const fetchedContent = response.content ?? ''
  const fetchedEncoding = response.encoding ?? 'utf-8'

  if (!shouldUseMonacoVscodeTextModels()) {
    return {
      mode: 'direct',
      content: fetchedContent,
      encoding: fetchedEncoding,
    }
  }

  const tryOpenMonacoReference = async (initialContent?: string): Promise<MonacoTextFileReference> => {
    let didTimeout = false
    let resolvedReference: MonacoTextFileReference | null = null
    let timeoutHandle: ReturnType<typeof setTimeout> | null = null

    const referencePromise = openMonacoTextFileImpl(filePath, initialContent).then(async (reference) => {
      if (didTimeout) {
        reference.dispose()
        throw new Error('Monaco text model resolved after timeout')
      }

      resolvedReference = reference

      if (!reference.object.isResolved()) {
        await reference.object.resolve()
      }
      if (!reference.object.isResolved()) {
        throw new Error('Failed to resolve Monaco text model')
      }

      return reference
    })
    void referencePromise.catch(() => {})

    try {
      const modelReference = await Promise.race([
        referencePromise,
        new Promise<never>((_, reject) => {
          timeoutHandle = setTimeout(() => {
            didTimeout = true
            reject(new Error(`Timed out while opening Monaco text model after ${timeoutMs}ms`))
          }, timeoutMs)
        }),
      ])

      if (timeoutHandle) {
        clearTimeout(timeoutHandle)
      }

      return modelReference
    } catch (error) {
      if (timeoutHandle) {
        clearTimeout(timeoutHandle)
      }
      const reference = resolvedReference as MonacoTextFileReference | null
      if (reference) {
        reference.dispose()
      }
      throw error
    }
  }

  const isMissingModelError = (error: unknown): boolean => {
    const message = error instanceof Error ? error.message : String(error)
    return message.toLowerCase().includes('model not found')
  }

  try {
    const modelReference = await tryOpenMonacoReference()

    const resolvedModel = modelReference.object
    if (!resolvedModel.isResolved()) {
      throw new Error('Monaco text model is not resolved after open')
    }

    if (deps.syncVscodeModelToDisk && resolvedModel.textEditorModel.getValue() !== fetchedContent) {
      resolvedModel.textEditorModel.setValue(fetchedContent)
    }

    return {
      mode: 'vscode',
      content: resolvedModel.textEditorModel.getValue(),
      encoding: fetchedEncoding,
      reference: modelReference,
    }
  } catch (error) {
    try {
      if (isMissingModelError(error)) {
        const modelReference = await tryOpenMonacoReference(fetchedContent)
        const resolvedModel = modelReference.object
        if (!resolvedModel.isResolved()) {
          throw new Error('Monaco text model is not resolved after seeded open')
        }
        if (deps.syncVscodeModelToDisk && resolvedModel.textEditorModel.getValue() !== fetchedContent) {
          resolvedModel.textEditorModel.setValue(fetchedContent)
        }

        return {
          mode: 'vscode',
          content: resolvedModel.textEditorModel.getValue(),
          encoding: fetchedEncoding,
          reference: modelReference,
        }
      }
    } catch (retryError) {
      console.warn('[FileRenderer] Monaco seeded reopen failed, falling back to direct file read', retryError)
    }

    console.warn('[FileRenderer] Falling back to direct file read', error)

    return {
      mode: 'direct',
      content: fetchedContent,
      encoding: fetchedEncoding,
    }
  }
}

export function relayoutFileViewportEditors(
  primaryEditor: Pick<editor.IStandaloneCodeEditor, 'layout'> | null | undefined,
  diffEditor: Pick<editor.IStandaloneDiffEditor, 'layout' | 'getOriginalEditor' | 'getModifiedEditor'> | null | undefined
): void {
  diffEditor?.layout()
  diffEditor?.getOriginalEditor().layout()
  diffEditor?.getModifiedEditor().layout()
  primaryEditor?.layout()
}

export function buildFileEditorOptions(): editor.IStandaloneEditorConstructionOptions {
  return {
    fontSize: 13,
    lineHeight: 20,
    fontFamily: "var(--font-mono)",
    minimap: { enabled: true },
    fontLigatures: false,
    renderWhitespace: 'selection',
    occurrencesHighlight: 'singleFile',
    selectionHighlight: true,
    scrollBeyondLastLine: false,
    automaticLayout: true,
    tabSize: 2,
    lineNumbers: 'on',
    glyphMargin: true,
    folding: true,
    lineDecorationsWidth: 10,
    renderLineHighlight: 'all',
    cursorBlinking: 'phase',
    cursorSmoothCaretAnimation: 'on',
    smoothScrolling: true,
    mouseWheelZoom: true,
    stickyScroll: { enabled: false },
    bracketPairColorization: { enabled: true },
    guides: { bracketPairs: true, indentation: true },
    padding: { top: 12, bottom: 12 },
  }
}

export function buildFileDiffEditorOptions(): editor.IDiffEditorConstructionOptions {
  return {
    ...buildFileEditorOptions(),
    originalEditable: false,
    readOnly: false,
    renderSideBySide: true,
    useInlineViewWhenSpaceIsLimited: true,
    renderSideBySideInlineBreakpoint: 960,
    hideUnchangedRegions: {
      enabled: true,
      contextLineCount: 4,
      minimumLineCount: 3,
      revealLineCount: 12,
    },
    glyphMargin: true,
    folding: false,
    lineDecorationsWidth: 8,
    // Keep Monaco's IDE-standard gutter width so inline diff dual line numbers do not visually collide.
    lineNumbersMinChars: 5,
    renderIndicators: true,
    renderOverviewRuler: true,
    diffAlgorithm: 'advanced',
    maxComputationTime: FILE_DIFF_MAX_COMPUTATION_TIME_MS,
    maxFileSize: FILE_DIFF_MAX_FILE_SIZE_MB,
    onlyShowAccessibleDiffViewer: FILE_DIFF_ACCESSIBLE_VIEWER_ONLY,
    renderMarginRevertIcon: false,
    minimap: { enabled: false },
    stickyScroll: { enabled: false },
  }
}

export function buildFileViewportTypeScriptDiagnosticsOptions() {
  return {
    // VSCode TS project service becomes the single diagnostic source after bootstrap.
    noSemanticValidation: true,
    noSyntaxValidation: true,
  }
}

export function buildFileViewportTypeScriptCompilerOptions(monaco: Monaco) {
  return {
    allowJs: true,
    checkJs: false,
    allowSyntheticDefaultImports: true,
    esModuleInterop: true,
    jsx: monaco.languages.typescript.JsxEmit.ReactJSX,
    module: monaco.languages.typescript.ModuleKind.ESNext,
    moduleResolution: monaco.languages.typescript.ModuleResolutionKind.NodeJs,
    resolveJsonModule: true,
    target: monaco.languages.typescript.ScriptTarget.ESNext,
    noEmit: true,
  }
}

export function configureFileViewportMonaco(monaco: Monaco): void {
  if (fileViewportMonacoConfigured) return

  const compilerOptions = buildFileViewportTypeScriptCompilerOptions(monaco)
  const diagnosticsOptions = buildFileViewportTypeScriptDiagnosticsOptions()

  monaco.languages.typescript.typescriptDefaults.setEagerModelSync(true)
  monaco.languages.typescript.javascriptDefaults.setEagerModelSync(true)
  monaco.languages.typescript.typescriptDefaults.setCompilerOptions(compilerOptions)
  monaco.languages.typescript.javascriptDefaults.setCompilerOptions(compilerOptions)
  monaco.languages.typescript.typescriptDefaults.setDiagnosticsOptions(diagnosticsOptions)
  monaco.languages.typescript.javascriptDefaults.setDiagnosticsOptions(diagnosticsOptions)

  fileViewportMonacoConfigured = true
}

export function toMonacoModelPath(filePath: string, variant: 'editor' | 'original' | 'modified' = 'editor'): string {
  return toMonacoFileUri(filePath, variant === 'editor' ? undefined : variant)
}

/** FileRenderer props */
export interface FileRendererProps {
  /** Viewport instance from parent (Keep-Alive pattern) */
  instance?: ViewportInstance
  /** Whether the current viewport tab is active */
  isActive?: boolean
}

// =============================================================================
// Helper Functions
// =============================================================================

/**
 * Reconstruct original content from current content and unified diff.
 * Applies the inverse of the diff to get the "before" state.
 */
function reconstructOriginal(currentContent: string, diffStr: string | undefined): string {
  if (!diffStr || !currentContent) return currentContent

  try {
    const currentLines = currentContent.split(/\r\n|\r|\n/)
    const resultLines = [...currentLines]
    const hunks: { newStart: number; lines: string[] }[] = []

    const diffLines = diffStr.split(/\r\n|\r|\n/)
    let currentHunk: { newStart: number; lines: string[] } | null = null

    for (const line of diffLines) {
      if (line.startsWith('@@')) {
        const match = line.match(/^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/)
        if (match) {
          if (currentHunk) hunks.push(currentHunk)
          currentHunk = {
            newStart: parseInt(match[2], 10),
            lines: []
          }
        }
      } else if (currentHunk) {
        currentHunk.lines.push(line)
      }
    }
    if (currentHunk) hunks.push(currentHunk)

    // Sort hunks by newStart descending to safely splice from end
    hunks.sort((a, b) => b.newStart - a.newStart)

    for (const hunk of hunks) {
      const hunkNewStart0 = hunk.newStart - 1
      if (hunkNewStart0 < 0) continue

      let countInCurrent = 0
      const originalSegmentLines: string[] = []

      for (const diffLine of hunk.lines) {
        if (diffLine.startsWith('+')) {
          countInCurrent++
        } else if (diffLine.startsWith('-')) {
          originalSegmentLines.push(diffLine.substring(1))
        } else if (diffLine.startsWith(' ')) {
          originalSegmentLines.push(diffLine.substring(1))
          countInCurrent++
        }
      }

      // Safety check
      if (hunkNewStart0 + countInCurrent <= resultLines.length + 1) { // +1 for strict bounds?
        resultLines.splice(hunkNewStart0, countInCurrent, ...originalSegmentLines)
      }
    }

    return resultLines.join('\n')
  } catch (e) {
    console.error('Failed to reconstruct original content:', e)
    return currentContent
  }
}

/**
 * Parse unified diff format to extract line changes (for stats)
 */
export function parseDiffForDecorations(diffText: string | undefined): DiffStats {
  if (!diffText) return { added: 0, removed: 0, hunks: 0, diffChars: 0 }

  const stats = summarizeUnifiedDiff(diffText)
  return {
    added: stats.added,
    removed: stats.removed,
    hunks: stats.hunks,
    diffChars: stats.diffChars,
  }
}

// =============================================================================
// FileRenderer Component
// =============================================================================

/**
 * FileRenderer Component
 */
function FileRenderer({ instance, isActive = true }: FileRendererProps) {
  const { t } = useTranslation()
  const localBinding = useViewportLocalBinding()
  const {
    activateViewport,
    colorStyle,
    createViewportInstance,
    diffAppearance,
    theme,
    texture,
    activeSidebarView,
    setActiveSidebarView,
    sidebarOpen,
    toggleViewportPanel,
    updateViewportSession,
    updateViewportState,
    viewportInstances,
    viewportPanelOpen,
  } = useStore((state) => ({
    activateViewport: state.activateViewport,
    activeSidebarView: state.activeSidebarView,
    colorStyle: state.colorStyle,
    createViewportInstance: state.createViewportInstance,
    diffAppearance: state.diffAppearance,
    theme: state.theme,
    texture: state.texture,
    setActiveSidebarView: state.setActiveSidebarView,
    sidebarOpen: state.sidebarOpen,
    toggleViewportPanel: state.toggleViewportPanel,
    updateViewportSession: state.updateViewportSession,
    updateViewportState: state.updateViewportState,
    viewportInstances: state.viewportInstances,
    viewportPanelOpen: state.viewportPanelOpen,
  }), shallow)
  const markdownPreviewRef = useRef<HTMLDivElement | null>(null)
  const editorRef = useRef<editor.IStandaloneCodeEditor | null>(null)
  const diffEditorRef = useRef<editor.IStandaloneDiffEditor | null>(null)
  const monacoRef = useRef<Monaco | null>(null)
  const editorDisposablesRef = useRef<Array<{ dispose: () => void }>>([])
  const diffEditorDisposablesRef = useRef<Array<{ dispose: () => void }>>([])
  const layoutFrameRef = useRef<number | null>(null)
  const modelReferenceRef = useRef<MonacoTextFileReference | null>(null)
  const hasChangesRef = useRef(false)
  const loadedFilePathRef = useRef<string | null>(null)
  const forceDirtyReloadRef = useRef(false)

  const [content, setContent] = useState('')
  const [originalContent, setOriginalContent] = useState('')
  const [loading, setLoading] = useState(false)
  const [loadedFilePath, setLoadedFilePath] = useState<string | null>(null)
  const [manualReloadNonce, setManualReloadNonce] = useState(0)
  const [editorMode, setEditorMode] = useState<EditorMode>(() => readEditorMode())
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<FileRendererError | null>(null)
  const [copied, setCopied] = useState(false)
  const [showDiff, setShowDiff] = useState(true)
  const [loadMode, setLoadMode] = useState<'vscode' | 'direct'>('vscode')
  const [fileEncoding, setFileEncoding] = useState<string>('utf-8')
  const [primaryActionPending, setPrimaryActionPending] = useState(false)
  const [primaryActionError, setPrimaryActionError] = useState<FileRendererError | null>(null)
  const [runtimeSnapshot, setRuntimeSnapshot] = useState<FileEditorRuntimeSnapshot>(EMPTY_FILE_EDITOR_RUNTIME_SNAPSHOT)
  const [fileMetadataExpanded, setFileMetadataExpanded] = useState(false)
  const [fileAiExpanded, setFileAiExpanded] = useState(false)
  const [fileAiStatus, setFileAiStatus] = useState<'idle' | 'loading' | 'error' | 'ready'>('idle')
  const errorText = typeof error === 'string' ? error : error ? t(error.key) : null
  const primaryActionErrorText = typeof primaryActionError === 'string'
    ? primaryActionError
    : primaryActionError ? t(primaryActionError.key) : null
  const [isFileAiContextPending, setIsFileAiContextPending] = useState(false)
  const lastPublishedFileAiContextKeyRef = useRef<string | null>(null)

  const generatedOwnerId = useId().replace(/:/g, '')

  const filePath = instance?.state?.filePath
  const reloadNonce = asNumber(instance?.state?.reload_nonce) ?? 0
  const stableModelPath = filePath ? toMonacoModelPath(filePath, 'editor') : undefined
  const fileName = filePath?.split(/[\\/]/).pop() || 'Untitled'
  const language = getMonacoLanguage(fileName)
  const viewportId = instance?.id

  const fileViewportOwnerKey = viewportId || `file-viewport-${generatedOwnerId}`
  const metadataPanelId = `file-renderer-metadata-${fileViewportOwnerKey}`
  const resolvedDiffAppearance = useMemo(
    () => resolveDiffAppearanceSettings({
      settings: diffAppearance,
      theme,
      colorStyle,
      root: typeof document !== 'undefined' ? document.documentElement : null,
    }),
    [colorStyle, diffAppearance, texture, theme]
  )
  const monacoThemeDescriptor = useMemo(
    () => buildMonacoDiffThemeDescriptor(resolvedDiffAppearance),
    [resolvedDiffAppearance]
  )
  const monacoTheme = monacoThemeDescriptor.id
  const diffPreviewVars = useMemo(
    () => buildDiffAppearancePreviewVars(resolvedDiffAppearance),
    [resolvedDiffAppearance]
  )
  const previewViewportScope = useMemo(() => resolveViewportScope({
    canvasNodeId: localBinding.canvasNodeId,
    bindMode: localBinding.bindMode,
    targetAiId: localBinding.aiId,
    targetAiName: localBinding.aiName,
  }), [localBinding.aiId, localBinding.aiName, localBinding.bindMode, localBinding.canvasNodeId])

  const hasChanges = content !== originalContent
  const isVscodeEditorMode = editorMode === 'vscode'
  const isParsedContent = fileEncoding === 'parsed'
  const isEditableContent = !isParsedContent
  const deferredFileAiContent = useDeferredValue(content)
  const deferredFileAiRuntimeSnapshot = useDeferredValue(runtimeSnapshot)
  const deferredFileAiOriginalContent = useDeferredValue(originalContent)
  const deferredFileAiDirty = useDeferredValue(hasChanges)

  const syncRuntimeSnapshot = useCallback((targetEditor?: editor.IStandaloneCodeEditor | null) => {
    setRuntimeSnapshot((prev) => {
      const next = buildFileEditorRuntimeSnapshot({
        content,
        editor: targetEditor || editorRef.current,
        previous: prev,
      })
      return (
        prev.cursorLine === next.cursorLine
        && prev.cursorColumn === next.cursorColumn
        && prev.lineCount === next.lineCount
        && prev.selectionStartLine === next.selectionStartLine
        && prev.selectionStartColumn === next.selectionStartColumn
        && prev.selectionEndLine === next.selectionEndLine
        && prev.selectionEndColumn === next.selectionEndColumn
        && prev.selectedText === next.selectedText
      ) ? prev : next
    })
  }, [content])

  useEffect(() => {
    hasChangesRef.current = hasChanges
  }, [hasChanges])

  useEffect(() => {
    loadedFilePathRef.current = loadedFilePath
  }, [loadedFilePath])

  // Get diff data from viewport state
  const diffText = instance?.state?.diff
  const diffViewMode = asString(instance?.state?.diff_view_mode)
  const diffStats = useMemo(
    () => parseDiffForDecorations(diffText),
    [diffText]
  )
  const hasDiff = !!diffText
  const isSnapshotDiff = hasDiff && diffViewMode === 'snapshot'
  const isEmbeddedDiffPreview = isSnapshotDiff && (
    instance?.state?.embedded_diff_preview === true
    || instance?.state?.turn_receipt_diff_preview === true
  )
  const isEmbeddedDiffOnly = isEmbeddedDiffPreview && instance?.state?.embedded_diff_only === true
  const shouldBypassFileLoadForEmbeddedDiff = isEmbeddedDiffPreview && (showDiff || isEmbeddedDiffOnly)
  const lineCount = Math.max(runtimeSnapshot.lineCount, countTextLines(content))
  const editorModelPath = loadMode === 'direct' ? undefined : stableModelPath
  const diffOriginalModelPath = loadMode === 'direct' || !filePath ? undefined : toMonacoModelPath(filePath, 'original')
  const diffModifiedModelPath = loadMode === 'direct' || !filePath ? undefined : toMonacoModelPath(filePath, 'modified')
  const primaryAction = useMemo(
    () => (
      filePath
        ? resolveFileViewportPrimaryAction({
            filePath,
            fileName,
            content,
          })
        : null
    ),
    [content, fileName, filePath]
  )
  const primaryActionTitle = !primaryAction
    ? undefined
    : primaryAction.kind === 'preview'
      ? t(`viewport.file.actions.preview.${primaryAction.target === 'app' ? primaryAction.artifactType : primaryAction.mediaType}`)
      : primaryAction.runtimeLabel === 'Command Prompt'
        ? t('viewport.file.actions.runInCommandPrompt')
        : t('viewport.file.actions.runWith', { runtime: primaryAction.runtimeLabel })
  const supportsInlineMarkdownPreview = primaryAction?.kind === 'preview'
    && primaryAction.target === 'preview'
    && primaryAction.mediaType === 'markdown'
  const fileViewMode = asString(instance?.state?.file_view_mode)
  const effectiveMarkdownViewMode = fileViewMode || 'rendered'
  const showMarkdownPreview = supportsInlineMarkdownPreview
    && effectiveMarkdownViewMode === 'rendered'
    && (!hasDiff || !showDiff)

  const markdownFragment = asString(instance?.state?.markdown_fragment)
  useEffect(() => {
    if (!isActive || !showMarkdownPreview || loadedFilePath !== filePath || !markdownFragment) return
    const target = Array.from(markdownPreviewRef.current?.querySelectorAll<HTMLElement>('[id], a[name]') || []).find(
      (element) => element.id === markdownFragment || element.id === `kait-user-content-${markdownFragment}` || element.getAttribute('name') === markdownFragment
    )
    target?.scrollIntoView({ block: 'start' })
  }, [isActive, showMarkdownPreview, loadedFilePath, filePath, markdownFragment, content])

  const handleDocumentLink = (event: MouseEvent<HTMLDivElement>): void => {
    if (!filePath || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    const anchor = event.target instanceof Element ? event.target.closest('a[href]') : null
    const target = resolveMarkdownDocumentLink(anchor?.getAttribute('href') || '', filePath)
    if (!target) return
    event.preventDefault()
    event.stopPropagation()
    const id = createViewportInstance('file', applyViewportScopeState({
      filePath: target.path, file_view_mode: 'rendered', markdown_fragment: target.fragment,
    }, previewViewportScope), target.name)
    if (id) activateViewport(id)
  }

  // Reconstruct "Before" content for the DiffEditor
  // We base this on the *initial* loaded content (originalContent) assuming it corresponds 
  // to the state AFTER the diff was applied (since we read from disk).
  const reconstructedOriginal = useMemo(() => {
    if (!hasDiff) return ''
    return reconstructOriginal(originalContent, diffText)
  }, [hasDiff, originalContent, diffText])

  // Fetch file content
  useEffect(() => {
    if (!filePath) {
      modelReferenceRef.current?.dispose()
      modelReferenceRef.current = null
      setContent('')
      setOriginalContent('')
      setError(null)
      setPrimaryActionError(null)
      setLoadedFilePath(null)
      setLoadMode('vscode')
      setFileEncoding('utf-8')
      forceDirtyReloadRef.current = false
      return
    }

    if (shouldBypassFileLoadForEmbeddedDiff) {
      modelReferenceRef.current?.dispose()
      modelReferenceRef.current = null
      setContent('')
      setOriginalContent('')
      setError(null)
      setPrimaryActionError(null)
      setLoadedFilePath(filePath)
      setLoadMode('direct')
      setFileEncoding('parsed')
      forceDirtyReloadRef.current = false
      setLoading(false)
      return
    }

    const hasUnsavedChangesForCurrentFile = (
      hasChangesRef.current
      && loadedFilePathRef.current === filePath
      && !forceDirtyReloadRef.current
    )
    if (hasUnsavedChangesForCurrentFile) {
      return
    }

    let isDisposed = false
    modelReferenceRef.current?.dispose()
    modelReferenceRef.current = null

    const fetchFile = async () => {
      const shouldSyncVscodeModelToDisk = forceDirtyReloadRef.current || !hasChangesRef.current

      setLoading(true)
      setError(null)
      setPrimaryActionError(null)

      try {
        const result = await openFileViewportContent(filePath, {
          noCache: true,
          syncVscodeModelToDisk: shouldSyncVscodeModelToDisk,
        })
        if (isDisposed) {
          if (result.mode === 'vscode') {
            result.reference.dispose()
          }
          return
        }

        if (result.mode === 'vscode') {
          modelReferenceRef.current = result.reference
        }

        setLoadMode(result.mode)
        setFileEncoding(result.encoding)
        setContent(result.content)
        setOriginalContent(result.content)
        setLoadedFilePath(filePath)
      } catch (err: unknown) {
        console.error('Failed to read file:', err)
        const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
        setError(errorObj.response?.data?.detail || errorObj.message || { key: 'viewport.file.errors.readFailed' })
        setLoadedFilePath(null)
      } finally {
        forceDirtyReloadRef.current = false
        if (!isDisposed) {
          setLoading(false)
        }
      }
    }

    void fetchFile()

    return () => {
      isDisposed = true
      modelReferenceRef.current?.dispose()
      modelReferenceRef.current = null
    }
  }, [filePath, shouldBypassFileLoadForEmbeddedDiff, manualReloadNonce, reloadNonce])

  useEffect(() => {
    return subscribeEditorMode(setEditorMode)
  }, [])

  useEffect(() => {
    setShowDiff(true)
    setFileMetadataExpanded(false)
    setFileAiExpanded(false)
    setFileAiStatus('idle')
  }, [filePath])

  useEffect(() => {
    if (!viewportId || supportsInlineMarkdownPreview || asString(instance?.state?.file_view_mode) !== 'rendered') return
    updateViewportState(viewportId, { file_view_mode: 'source' })
  }, [instance?.state?.file_view_mode, supportsInlineMarkdownPreview, updateViewportState, viewportId])


  useEffect(() => {
    if (!viewportId || !supportsInlineMarkdownPreview || !hasDiff || !showDiff) return
    if (asString(instance?.state?.file_view_mode) !== 'rendered') return
    updateViewportState(viewportId, { file_view_mode: 'source' })
  }, [hasDiff, instance?.state?.file_view_mode, showDiff, supportsInlineMarkdownPreview, updateViewportState, viewportId])

  const ensureViewportPanelOpen = useCallback(() => {
    if (!viewportPanelOpen) {
      toggleViewportPanel()
    }
  }, [toggleViewportPanel, viewportPanelOpen])

  const suppressStandardEditorModelSyncRef = useRef(false)

  const disposeStandardEditorListeners = useCallback(() => {
    editorDisposablesRef.current.forEach((disposable) => {
      try {
        disposable.dispose()
      } catch {
        // Monaco may already have disposed the listener owner during panel teardown.
      }
    })
    editorDisposablesRef.current = []
  }, [])

  const disposeDiffEditorListeners = useCallback(() => {
    diffEditorDisposablesRef.current.forEach((disposable) => {
      try {
        disposable.dispose()
      } catch {
        // Monaco may already have disposed the listener owner during panel teardown.
      }
    })
    diffEditorDisposablesRef.current = []
  }, [])

  // Handle standard editor mount
  const handleEditorMount: OnMount = useCallback((editor, monaco) => {
    disposeStandardEditorListeners()
    editorRef.current = editor
    monacoRef.current = monaco
    syncRuntimeSnapshot(editor)
    editorDisposablesRef.current = [
      editor.onDidChangeCursorPosition(() => syncRuntimeSnapshot(editor)),
      editor.onDidChangeCursorSelection(() => syncRuntimeSnapshot(editor)),
      editor.onDidChangeModelContent(() => {
        if (suppressStandardEditorModelSyncRef.current) return
        setContent(editor.getValue())
      }),
    ]

    // Keyboard shortcut for save
    const saveCommandDisposable = editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      document.getElementById('file-renderer-save-btn')?.click()
    }) as unknown as { dispose?: () => void } | null
    if (saveCommandDisposable && typeof saveCommandDisposable.dispose === 'function') {
      editorDisposablesRef.current.push(saveCommandDisposable as { dispose: () => void })
    }
  }, [disposeStandardEditorListeners, syncRuntimeSnapshot])

  const [diffEditor, setDiffEditor] = useState<editor.IStandaloneDiffEditor | null>(null)

  // Handle diff editor mount
  const handleDiffEditorMount: DiffOnMount = useCallback((editor, monaco) => {
    disposeDiffEditorListeners()
    setDiffEditor(editor) // Trigger useEffect
    diffEditorRef.current = editor
    const modifiedEditor = editor.getModifiedEditor()
    editorRef.current = modifiedEditor
    monacoRef.current = monaco
    syncRuntimeSnapshot(modifiedEditor)
    diffEditorDisposablesRef.current = [
      modifiedEditor.onDidChangeCursorPosition(() => syncRuntimeSnapshot(modifiedEditor)),
      modifiedEditor.onDidChangeCursorSelection(() => syncRuntimeSnapshot(modifiedEditor)),
    ]

    // Keyboard shortcut for save on the modified editor
    const saveCommandDisposable = modifiedEditor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => {
      document.getElementById('file-renderer-save-btn')?.click()
    }) as unknown as { dispose?: () => void } | null
    if (saveCommandDisposable && typeof saveCommandDisposable.dispose === 'function') {
      diffEditorDisposablesRef.current.push(saveCommandDisposable as { dispose: () => void })
    }
  }, [disposeDiffEditorListeners, syncRuntimeSnapshot])

  const handleEditorBeforeMount = useCallback((monaco: Monaco) => {
    configureFileViewportMonaco(monaco)
    ensureMonacoDiffTheme(monaco, resolvedDiffAppearance)
  }, [resolvedDiffAppearance])

  // Listen for changes in the modified editor (Reliable useEffect approach)
  useEffect(() => {
    if (!diffEditor) return

    const modifiedEditor = diffEditor.getModifiedEditor()
    const model = modifiedEditor.getModel()
    if (!model) return

    const disposable = model.onDidChangeContent(() => {
      setContent(modifiedEditor.getValue())
    })

    return () => {
      disposable.dispose()
    }
  }, [diffEditor])

  useEffect(() => {
    const monaco = monacoRef.current
    if (!monaco || !editorRef.current) return
    const descriptor = ensureMonacoDiffTheme(monaco, resolvedDiffAppearance)
    monaco.editor.setTheme(descriptor.id)
  }, [resolvedDiffAppearance])

  useEffect(() => {
    return () => {
      disposeStandardEditorListeners()
      disposeDiffEditorListeners()
      editorRef.current = null
      diffEditorRef.current = null
      monacoRef.current = null
    }
  }, [disposeDiffEditorListeners, disposeStandardEditorListeners])

  useEffect(() => {
    if (!isActive) return

    const layoutEditors = () => {
      relayoutFileViewportEditors(editorRef.current, diffEditorRef.current)
    }

    layoutFrameRef.current = requestAnimationFrame(() => {
      layoutFrameRef.current = requestAnimationFrame(layoutEditors)
    })

    return () => {
      if (layoutFrameRef.current !== null) {
        cancelAnimationFrame(layoutFrameRef.current)
        layoutFrameRef.current = null
      }
    }
  }, [fileAiExpanded, filePath, isActive, showDiff, showMarkdownPreview])

  const persistCurrentFileIfNeeded = useCallback(async (): Promise<boolean> => {
    if (!filePath || !hasChanges) return true

    setSaving(true)
    try {
      const safeContent = editorRef.current?.getValue() || content
      const modelReference = modelReferenceRef.current
      if (modelReference) {
        const model = modelReference.object
        if (!model.isResolved()) {
          await model.resolve()
        }
        if (!model.isResolved()) {
          throw new Error('Monaco text model is not resolved')
        }

        const textModel = model.textEditorModel
        if (textModel.getValue() !== safeContent) {
          textModel.setValue(safeContent)
        }
      }

      await apiClient.writeFileContent(filePath, safeContent)

      setOriginalContent(safeContent)
      if (viewportId) {
        updateViewportState(viewportId, { diff: null, diff_view_mode: null })
      }
      return true
    } catch (err: unknown) {
      console.error('Failed to save file:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      setError(errorObj.response?.data?.detail || errorObj.message || { key: 'viewport.file.errors.saveFailed' })
      return false
    } finally {
      setSaving(false)
    }
  }, [content, filePath, hasChanges, updateViewportState, viewportId])

  // Save file
  const handleSave = useCallback(async () => {
    if (!filePath || !hasChanges || saving) return
    await persistCurrentFileIfNeeded()
  }, [filePath, hasChanges, persistCurrentFileIfNeeded, saving])

  // Clear diff
  const handleClearDiff = useCallback(() => {
    if (viewportId) {
      updateViewportState(viewportId, { diff: null, diff_view_mode: null })
    }
  }, [viewportId, updateViewportState])

  // Copy to clipboard
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.error('Failed to copy:', err)
    }
  }

  const handlePrimaryAction = useCallback(async () => {
    if (!primaryAction || !filePath) return

    setPrimaryActionError(null)

    if (primaryAction.kind === 'preview') {
      if (primaryAction.target === 'app') {
        const previewState = applyViewportScopeState({
          viewport_id: primaryAction.viewportId,
          app_id: primaryAction.appId,
          artifactType: primaryAction.artifactType,
          title: fileName,
          content,
          language: primaryAction.language,
          isStreaming: false,
        }, previewViewportScope)
        const previewViewportId = createViewportInstance('app', previewState, t('viewport.file.actions.previewTitle', { name: fileName }))
        if (previewViewportId) {
          updateViewportState(previewViewportId, previewState)
          activateViewport(previewViewportId)
        }
        return
      }

      const previewState = applyViewportScopeState({
        filePath,
        file_path: filePath,
        media_type: primaryAction.mediaType,
        markdown_content: primaryAction.mediaType === 'markdown' ? content : undefined,
        text_content: primaryAction.mediaType !== 'markdown' ? content : undefined,
      }, previewViewportScope)
      const previewViewportId = createViewportInstance('preview', previewState, t('viewport.file.actions.previewTitle', { name: fileName }))
      if (previewViewportId) {
        updateViewportState(previewViewportId, previewState)
        activateViewport(previewViewportId)
      }
      return
    }

    setPrimaryActionPending(true)
    try {
      const didPersist = await persistCurrentFileIfNeeded()
      if (!didPersist) return

      const response = await apiClient.executeUtcpTool('shell', {
        action: 'run',
        background: true,
        command: primaryAction.command,
        cwd: primaryAction.cwd,
        validation_mode: 'strict',
        view: 'full',
      })

      const payload = asRecord(response.output) || asRecord(response)
      const success = response.success !== false && payload?.success !== false
      if (!success) {
        const message = asString(payload?.error) || response.error
        setPrimaryActionError(message || { key: 'viewport.file.errors.executionFailed' })
        return
      }

      const commandId = asString(payload?.command_id)
      if (!commandId) {
        setPrimaryActionError({ key: 'viewport.file.errors.commandIdMissing' })
        return
      }

      openOrFocusCommandRunnerViewport(
        {
          commandId,
          command: primaryAction.command,
          status: asString(payload?.status) || 'running',
          exitCode: asNumber(payload?.exit_code),
          error: asString(payload?.error),
          toolName: 'shell',
        },
        {
          viewportInstances,
          createViewportInstance,
          updateViewportSession,
          updateViewportState,
          activateViewport,
          ensureViewportPanelOpen,
        }
      )
    } catch (err) {
      setPrimaryActionError((err as Error).message || { key: 'viewport.file.errors.executionFailed' })
    } finally {
      setPrimaryActionPending(false)
    }
  }, [
    activateViewport,
    content,
    createViewportInstance,
    ensureViewportPanelOpen,
    fileName,
    filePath,
    persistCurrentFileIfNeeded,
    previewViewportScope,
    primaryAction,
    t,
    updateViewportSession,
    updateViewportState,
    viewportInstances,
  ])

  useEffect(() => {
    syncRuntimeSnapshot()
  }, [content, syncRuntimeSnapshot])

  useEffect(() => {
    if (hasDiff && showDiff) return

    const editor = editorRef.current
    const model = editor?.getModel()
    if (!editor || !model) return

    const currentModelValue = editor.getValue()
    if (currentModelValue === content) return

    suppressStandardEditorModelSyncRef.current = true
    try {
      model.setValue(content)
    } finally {
      suppressStandardEditorModelSyncRef.current = false
    }
  }, [content, hasDiff, showDiff])

  const handleApplyGeneratedText = useCallback((nextContent: string) => {
    if (!isEditableContent) return
    setContent(nextContent)
  }, [isEditableContent])

  const handleRefreshFromDisk = useCallback(() => {
    if (!filePath) return
    if (hasChangesRef.current) {
      const shouldDiscard = window.confirm('Reload latest file contents from disk and discard unsaved changes?')
      if (!shouldDiscard) {
        return
      }
      forceDirtyReloadRef.current = true
    }
    setManualReloadNonce((prev) => prev + 1)
  }, [filePath])

  const handleRevealInFileExplorer = useCallback(() => {
    if (!filePath || typeof window === 'undefined') return

    const needsExplorerOpen = activeSidebarView !== 'files' || !sidebarOpen
    if (needsExplorerOpen) {
      setActiveSidebarView('files')
    }

    const parentPath = resolveFileBrowserParentPath(filePath)
    const explorerPath = parentPath || filePath
    const dispatchReveal = () => {
      window.dispatchEvent(new CustomEvent('kait:file-explorer:navigate', {
        detail: {
          path: explorerPath,
          selectPath: filePath,
        },
      }))
    }

    window.setTimeout(dispatchReveal, needsExplorerOpen ? 80 : 0)
    if (needsExplorerOpen) {
      window.setTimeout(dispatchReveal, 220)
    }
  }, [activeSidebarView, filePath, setActiveSidebarView, sidebarOpen])

  useEffect(() => {
    if (!viewportId || !filePath) return

    const runtime = deferredFileAiRuntimeSnapshot
    const hasSelection = runtime.selectedText.trim().length > 0
    const contextKey = [
      viewportId,
      filePath,
      fileName,
      deferredFileAiDirty ? 'dirty' : 'saved',
      buildTextContentSignature(deferredFileAiContent),
      countTextLines(deferredFileAiContent),
      runtime.cursorLine,
      runtime.cursorColumn,
      runtime.selectionStartLine,
      runtime.selectionStartColumn,
      runtime.selectionEndLine,
      runtime.selectionEndColumn,
      hasSelection ? runtime.selectedText : '',
    ].join('\u001f')

    if (lastPublishedFileAiContextKeyRef.current === contextKey) {
      return
    }

    setIsFileAiContextPending(true)
    const cancelIdle = schedulePostPaintIdle(() => {
      const attachmentRows = buildFileAttachmentRows({
        selectedFile: { name: fileName, path: filePath },
        content: deferredFileAiContent,
        savedContent: deferredFileAiOriginalContent,
        runtime,
        isDirty: deferredFileAiDirty,
        disabledAttachmentIds: [],
      })
      const { viewportContext } = buildFileViewportContextEnvelope({
        ownerKey: viewportId,
        selectedFile: { name: fileName, path: filePath },
        content: deferredFileAiContent,
        savedContent: deferredFileAiOriginalContent,
        runtime,
        isDirty: deferredFileAiDirty,
        mode: 'ask',
        attachmentRows,
      })
      lastPublishedFileAiContextKeyRef.current = contextKey
      updateViewportState(viewportId, { chat_context_candidate: viewportContext })
      setIsFileAiContextPending(false)
    }, { timeout: 700 })

    return () => {
      cancelIdle()
    }
  }, [
    deferredFileAiContent,
    deferredFileAiDirty,
    deferredFileAiOriginalContent,
    deferredFileAiRuntimeSnapshot,
    fileName,
    filePath,
    updateViewportState,
    viewportId,
  ])

  const handleToggleEditorMode = useCallback(() => {
    if (!isVscodeEditorMode && !VSCODE_EDITOR_MODE_ENABLED) return
    const nextMode: EditorMode = isVscodeEditorMode ? 'stable' : 'vscode'
    persistEditorMode(nextMode)
    window.location.reload()
  }, [isVscodeEditorMode])

  // Keep hook order stable even when the renderer returns early for empty/loading/error states.
  const editorOptions = useMemo(
    () => ({
      ...buildFileEditorOptions(),
      readOnly: !isEditableContent,
      domReadOnly: !isEditableContent,
    }),
    [isEditableContent]
  )
  const diffEditorOptions = useMemo(
    () => ({
      ...buildFileDiffEditorOptions(),
      readOnly: !isEditableContent,
      originalEditable: false,
    }),
    [isEditableContent]
  )
  const awaitingCurrentFile = !!filePath && loadedFilePath !== filePath

  // No file selected
  if (!filePath) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center bg-ide-bg text-ide-muted p-8">
        <FileCode size={48} className="mb-4 opacity-30" />
        <div className="text-lg mb-2">{t('viewport.file.emptyTitle')}</div>
        <div className="text-sm">{t('viewport.file.emptyHint')}</div>
      </div>
    )
  }

  // Loading
  if (!error && (loading || awaitingCurrentFile)) {
    return (
      <div className="flex-1 flex items-center justify-center bg-ide-bg">
        <RefreshCw size={24} className="loading-spinner text-ide-muted" />
      </div>
    )
  }

  // Error
  if (error) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center bg-ide-bg text-ide-muted p-8">
        <AlertCircle size={32} className="text-red-400 mb-4" />
        <div className="text-lg mb-2">{t('viewport.file.loadFailed')}</div>
        <div className="text-sm text-red-400 mb-4">{errorText}</div>
        <div className="text-xs font-mono">{filePath}</div>
      </div>
    )
  }

  return (
    <div className="flex-1 flex flex-col bg-ide-bg overflow-hidden">
      {/* Header */}
      <div className="relative flex items-center justify-between gap-2 border-b border-ide-border px-4 py-2">
        <div className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden text-sm">
          <FileCode size={16} className="flex-shrink-0 text-ide-accent" />
          <span className="flex min-w-0 items-center gap-1.5 font-medium text-ide-text" title={fileName}>
            <span className="truncate">{fileName}</span>
            {hasChanges && (
              <span className="flex-shrink-0" title={t('viewport.file.unsaved')}>
                <Circle size={8} className="fill-current text-yellow-400" />
              </span>
            )}
          </span>
          <span className="flex-shrink-0 text-xs text-ide-muted">({language})</span>
          {!isEditableContent ? (
            <span className="flex-shrink-0 rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
              {t('viewport.file.readOnly')}
            </span>
          ) : null}

          {/* Diff stats */}
          {hasDiff && (
            <div className="flex items-center gap-2 ml-2 pl-2 border-l border-ide-border">
              <GitBranch size={12} style={{ color: diffPreviewVars['--diff-appearance-moved-border'] }} />
              <span
                className="text-[10px] font-medium uppercase"
                style={{ color: diffPreviewVars['--diff-appearance-moved-border'] }}
              >
                {isSnapshotDiff ? t('viewport.file.snapshot') : t('viewport.file.modified')}
              </span>
              {diffStats.added > 0 && (
                <span
                  className="rounded px-1.5 text-xs font-mono"
                  style={{
                    color: diffPreviewVars['--diff-appearance-inserted-base-color'],
                    backgroundColor: diffPreviewVars['--diff-appearance-inserted-line-background'],
                    boxShadow: `inset 0 0 0 1px ${diffPreviewVars['--diff-appearance-inserted-text-border']}`,
                  }}
                >
                  +{diffStats.added}
                </span>
              )}
              {diffStats.removed > 0 && (
                <span
                  className="rounded px-1.5 text-xs font-mono"
                  style={{
                    color: diffPreviewVars['--diff-appearance-removed-base-color'],
                    backgroundColor: diffPreviewVars['--diff-appearance-removed-line-background'],
                    boxShadow: `inset 0 0 0 1px ${diffPreviewVars['--diff-appearance-removed-text-border']}`,
                  }}
                >
                  -{diffStats.removed}
                </span>
              )}
            </div>
          )}
        </div>

        <div className="flex min-w-0 max-w-[72%] items-center gap-1 overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden [&>*]:shrink-0">
          {supportsInlineMarkdownPreview && (
            <button
              type="button"
              onClick={() => {
                if (!viewportId) return
                setShowDiff(false)
                updateViewportState(viewportId, { file_view_mode: showMarkdownPreview ? 'source' : 'rendered' })
              }}
              className={`btn-icon-sm ${showMarkdownPreview ? 'text-ide-accent' : ''}`}
              title={showMarkdownPreview ? t('viewport.file.showMarkdownSource') : t('viewport.file.showMarkdownPreview')}
              aria-label={showMarkdownPreview ? t('viewport.file.showMarkdownSource') : t('viewport.file.showMarkdownPreview')}
              aria-pressed={showMarkdownPreview}
            >
              {showMarkdownPreview ? <Eye size={14} /> : <EyeOff size={14} />}
            </button>
          )}
          {supportsInlineMarkdownPreview && hasDiff ? <div className="mx-1 h-3 w-px bg-ide-border" /> : null}

          {/* Toggle diff */}
          {hasDiff && (
            <button
              onClick={() => {
                if (isEmbeddedDiffOnly) return
                const nextShowDiff = !showDiff
                if (nextShowDiff && supportsInlineMarkdownPreview && viewportId) {
                  updateViewportState(viewportId, { file_view_mode: 'source' })
                }
                setShowDiff(nextShowDiff)
              }}
              disabled={isEmbeddedDiffOnly}
              className="btn-icon-sm"
              style={showDiff ? { color: diffPreviewVars['--diff-appearance-moved-border'] } : undefined}
              title={isEmbeddedDiffOnly ? t('viewport.file.embeddedDiff') : showDiff ? t('viewport.file.hideDiff') : t('viewport.file.showDiff')}
              aria-label={isEmbeddedDiffOnly ? t('viewport.file.embeddedDiff') : showDiff ? t('viewport.file.hideDiff') : t('viewport.file.showDiff')}
              aria-pressed={showDiff}
            >
              {showDiff ? <Eye size={14} /> : <EyeOff size={14} />}
            </button>
          )}

          {/* Clear diff */}
          {hasDiff && (
            <button
              onClick={handleClearDiff}
              className="btn-icon-sm text-ide-muted hover:text-red-400"
              title={t('viewport.file.clearDiff')}
            >
              <RotateCcw size={14} />
            </button>
          )}

          {/* Reveal in File Explorer */}
          <button
            onClick={handleRevealInFileExplorer}
            className="btn-icon-sm"
            title={t('viewport.file.reveal')}
            aria-label={t('viewport.file.reveal')}
          >
            <FolderSearch size={14} />
          </button>

          {/* Refresh from disk */}
          <button
            onClick={handleRefreshFromDisk}
            disabled={loading || saving}
            className="btn-icon-sm"
            title={hasChanges ? t('viewport.file.reloadDiscard') : t('viewport.file.reload')}
          >
            <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          </button>

          {/* Save */}
          <button
            id="file-renderer-save-btn"
            onClick={handleSave}
            disabled={!isEditableContent || !hasChanges || saving}
            className={`btn-icon-sm ${isEditableContent && hasChanges ? 'text-yellow-400 hover:text-yellow-300' : ''}`}
            title={!isEditableContent ? t('viewport.file.readOnlyExtract') : hasChanges ? t('viewport.file.save') : t('viewport.file.noChanges')}
          >
            {saving ? <RefreshCw size={14} className="animate-spin" /> : <Save size={14} />}
          </button>

          {/* Copy */}
          <button onClick={handleCopy} className="btn-icon-sm" title={t('viewport.file.copy')}>
            {copied ? <Check size={14} className="text-green-400" /> : <Copy size={14} />}
          </button>

          <button
            type="button"
            onClick={() => setFileAiExpanded((prev) => !prev)}
            className={`btn-icon-sm ${
              fileAiStatus === 'error'
                ? 'text-red-300'
                : fileAiStatus === 'ready'
                  ? 'text-emerald-300'
                  : fileAiStatus === 'loading' || fileAiExpanded
                    ? 'text-ide-accent'
                    : ''
            }`}
            title={fileAiExpanded ? t('viewport.file.hideAI') : t('viewport.file.openAI')}
            aria-label={fileAiExpanded ? t('viewport.file.hideAI') : t('viewport.file.openAI')}
            aria-expanded={fileAiExpanded}
            aria-controls={`file-binding-panel-${fileViewportOwnerKey}`}
          >
            <Sparkles size={14} className={fileAiStatus === 'loading' ? 'animate-pulse' : ''} />
          </button>

          <button
            type="button"
            onClick={() => setFileMetadataExpanded((prev) => !prev)}
            className={`btn-icon-sm ${fileMetadataExpanded ? 'text-ide-accent' : ''}`}
            title={fileMetadataExpanded ? t('viewport.file.hideDetails') : t('viewport.file.showDetails')}
            aria-label={fileMetadataExpanded ? t('viewport.file.hideDetails') : t('viewport.file.showDetails')}
            aria-expanded={fileMetadataExpanded}
            aria-controls={metadataPanelId}
          >
            <Info size={14} />
          </button>

          <div className="w-px h-3 bg-ide-border mx-1" />
          <button
            onClick={handleToggleEditorMode}
            disabled={!isVscodeEditorMode && !VSCODE_EDITOR_MODE_ENABLED}
            className={`px-2 py-1 text-[10px] rounded border transition-colors ${
              isVscodeEditorMode
                ? 'border-emerald-500/40 text-emerald-300 bg-emerald-500/10'
                : VSCODE_EDITOR_MODE_ENABLED
                  ? 'border-ide-border text-ide-muted hover:text-ide-text hover:bg-ide-hover'
                  : 'cursor-not-allowed border-ide-border/70 text-ide-muted/60 opacity-70'
            }`}
            title={
              isVscodeEditorMode
                ? t('viewport.file.switchStable')
                : VSCODE_EDITOR_MODE_ENABLED
                  ? t('viewport.file.switchVscode')
                  : t('viewport.file.vscodeDisabled')
            }
          >
            {isVscodeEditorMode ? t('viewport.file.vscodeMode') : t('viewport.file.stableMode')}
          </button>
          {primaryAction && !supportsInlineMarkdownPreview && (
            <button
              onClick={() => void handlePrimaryAction()}
              disabled={primaryActionPending}
              className="inline-flex items-center gap-1.5 rounded-md border border-ide-border px-2.5 py-1 text-[11px] font-medium text-ide-accent transition-colors hover:border-ide-accent/40 hover:bg-ide-hover disabled:cursor-not-allowed disabled:opacity-60"
              title={primaryActionTitle}
            >
              {primaryActionPending ? (
                <RefreshCw size={13} className="animate-spin" />
              ) : primaryAction.kind === 'run' ? (
                <Play size={13} className="fill-current" />
              ) : (
                <Eye size={13} />
              )}
              <span>{t(primaryAction.kind === 'run' ? 'viewport.file.actions.run' : 'viewport.file.actions.previewLabel')}</span>
            </button>
          )}
        </div>

        {fileMetadataExpanded && (
          <div
            id={metadataPanelId}
            className="absolute right-3 top-[calc(100%+6px)] z-30 rounded-lg border border-ide-border bg-ide-bg p-3 text-[11px] text-ide-muted"
            style={{ width: 'min(360px, calc(100% - 24px))' }}
          >
            <div className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5">
              <span>{t('viewport.file.metadata.state')}</span><span className="text-ide-text">{hasChanges ? t('viewport.file.unsavedChanges') : t('viewport.file.saved')}</span>
              <span>{t('viewport.file.metadata.lines')}</span><span className="text-ide-text">{lineCount}</span>
              <span>{t('viewport.file.metadata.language')}</span><span className="text-ide-text">{language}</span>
              <span>{t('viewport.file.metadata.encoding')}</span><span className="text-ide-text">{fileEncoding}</span>
              <span>{t('viewport.file.metadata.editor')}</span><span className="text-ide-text">{loadMode === 'direct' ? t('viewport.file.directMode') : t('viewport.file.vscodeFileMode')}</span>
              <span>{t('viewport.file.metadata.cursor')}</span><span className="text-ide-text">{runtimeSnapshot.cursorLine}:{runtimeSnapshot.cursorColumn}</span>
              {runtimeSnapshot.selectedText.trim().length > 0 ? <><span>{t('viewport.file.metadata.selection')}</span><span className="text-ide-text">{t('viewport.file.metadata.active')}</span></> : null}
              {isFileAiContextPending ? <><span>{t('viewport.file.fileAI')}</span><span className="text-ide-text">{t('viewport.file.contextSyncing')}</span></> : null}
              {hasDiff ? <><span>{t('viewport.file.diff')}</span><span className="text-ide-text">{diffStats.added > 0 ? `+${diffStats.added}` : '0'} {diffStats.removed > 0 ? `-${diffStats.removed}` : '0'}</span></> : null}
            </div>
          </div>
        )}
      </div>

      {primaryActionError ? (
        <div className="flex items-center gap-2 border-b border-red-500/20 bg-red-500/10 px-4 py-2 text-xs text-red-300" role="alert">
          <AlertCircle size={13} className="flex-shrink-0" />
          <span className="truncate" title={primaryActionErrorText || undefined}>{t('viewport.file.runFailed', { error: primaryActionErrorText || '' })}</span>
        </div>
      ) : null}

      <FileBindingBar
        ownerKey={fileViewportOwnerKey}
        selectedFile={{ name: fileName, path: filePath }}
        content={deferredFileAiContent}
        savedContent={deferredFileAiOriginalContent}
        isDirty={deferredFileAiDirty}
        runtime={deferredFileAiRuntimeSnapshot}
        editable={isEditableContent}
        presentation="external"
        expanded={fileAiExpanded}
        onExpandedChange={setFileAiExpanded}
        onStatusChange={setFileAiStatus}
        onApplyGeneratedText={handleApplyGeneratedText}
      />

      {/* Editor Area */}
      <div className="relative flex-1 min-h-0">
        <div
          className={`absolute inset-0 ${showMarkdownPreview ? 'invisible pointer-events-none' : ''}`}
          aria-hidden={showMarkdownPreview}
        >
        {hasDiff && showDiff ? (
          isSnapshotDiff ? (
            <UnifiedDiffTable
              diff={diffText}
              className="h-full"
              rowClassName="text-[11px] leading-6"
              appearanceVars={diffPreviewVars}
              filePath={filePath}
              language={language}
              virtualized
              virtualRowHeight={28}
              virtualizeThreshold={FILE_SNAPSHOT_DIFF_VIRTUALIZE_THRESHOLD}
              virtualOverscan={20}
            />
          ) : (
            <Suspense fallback={<div className="h-full w-full bg-ide-bg" aria-label={t('viewport.file.loadingMonacoDiff')} />}>
              <FileRendererMonacoSurface
                kind="diff"
                height="100%"
                language={language}
                original={loadMode === 'direct' ? reconstructedOriginal : undefined}
                modified={loadMode === 'direct' ? content : undefined}
                originalModelPath={diffOriginalModelPath}
                modifiedModelPath={diffModifiedModelPath}
                keepCurrentOriginalModel
                keepCurrentModifiedModel
                beforeMount={handleEditorBeforeMount}
                onMount={handleDiffEditorMount}
                theme={monacoTheme}
                options={diffEditorOptions}
              />
            </Suspense>
          )
        ) : (
          <Suspense fallback={<div className="h-full w-full bg-ide-bg" aria-label={t('viewport.file.loadingMonaco')} />}>
            <FileRendererMonacoSurface
              kind="editor"
              height="100%"
              language={language}
              defaultValue={loadMode === 'direct' ? content : undefined}
              value={loadMode === 'direct' ? content : undefined}
              path={editorModelPath}
              keepCurrentModel={loadMode !== 'direct'}
              beforeMount={handleEditorBeforeMount}
              onMount={handleEditorMount}
              theme={monacoTheme}
              options={editorOptions}
            />
          </Suspense>
        )}
        </div>

        {showMarkdownPreview && (
          <div ref={markdownPreviewRef} onClickCapture={handleDocumentLink} className="absolute inset-0 overflow-auto bg-ide-bg" role="region" aria-label={t('viewport.file.renderedMarkdown')}>
            <article className="mx-auto w-full max-w-5xl px-8 py-10 text-[15px] leading-7 text-ide-text">
              <MarkdownRenderer content={content} showLinkCards={false} />
            </article>
          </div>
        )}
      </div>
    </div>
  )
}

export default memo(FileRenderer)
