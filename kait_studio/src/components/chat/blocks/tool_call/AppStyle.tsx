import { memo, useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertCircle,
  CheckCircle2,
  Download,
  ExternalLink,
  FileCode2,
  History,
  Image,
  List,
  Loader2,
  RotateCcw,
  Search,
} from 'lucide-react'
import type { BlockTemplateProps } from '../../BlockRenderer'
import { useTranslation, type TranslationKey } from '../../../../locales'
import ArtifactStyle, { type ArtifactBlock, type ArtifactType } from './ArtifactStyle'
import { ToolCallFamilyCanvas, ToolCallFamilySignals } from './toolCallVisualGrammar'
import { projectLiveArguments } from '../../utils/liveToolArguments'
import {
  APP_LIVE_ARGUMENT_SPEC,
  asRecord,
  getRenderableAppSource,
  isLiveAppStreaming,
  parseResult,
  resolveAppAction,
  type AppAction,
  type AppResult,
} from '../../utils/appArtifactPresentation'

const MAX_SAFE_FILES_URL_LENGTH = 8_192
const MAX_SAFE_FILES_URL_DECODE_DEPTH = 16

const uiAppKey = (suffix: string): TranslationKey => `toolSegments.uiApp.${suffix}` as TranslationKey

// Re-exported so existing importers keep one canonical path for this rule.
export { getRenderableAppSource }

function toText(value: unknown): string | undefined {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return undefined
}


function toSafeFilesUrl(value: unknown): string | undefined {
  if (typeof value === 'string' && value.length > MAX_SAFE_FILES_URL_LENGTH) return undefined
  const candidate = toText(value)
  if (
    !candidate
    || candidate.length > MAX_SAFE_FILES_URL_LENGTH
    || !candidate.startsWith('/files/')
    || candidate.startsWith('//')
    || candidate.includes('?')
    || candidate.includes('#')
    || candidate.includes('\\')
  ) {
    return undefined
  }
  try {
    const base = 'https://kait.local'
    const parsed = new URL(candidate, base)
    const rawPath = candidate.split(/[?#]/, 1)[0]
    if (
      parsed.origin !== base
      || !parsed.pathname.startsWith('/files/')
      || !rawPath.startsWith('/files/')
      || /%(?![0-9a-f]{2})/i.test(rawPath)
    ) {
      return undefined
    }

    let securityPath = rawPath
    for (let layer = 0; layer <= MAX_SAFE_FILES_URL_DECODE_DEPTH; layer += 1) {
      const pathSegments = securityPath.split('/')
      if (
        !securityPath.startsWith('/files/')
        || securityPath.includes('\\')
        || pathSegments.some(segment => segment === '.' || segment === '..')
        || (layer > 0 && /%(?![0-9a-f]{2})(?=[\p{L}\p{N}]|$)/iu.test(securityPath))
      ) {
        return undefined
      }

      if (!/%[0-9a-f]{2}/i.test(securityPath)) return candidate
      if (layer === MAX_SAFE_FILES_URL_DECODE_DEPTH || /%(?:2f|5c)/i.test(securityPath)) return undefined
      securityPath = securityPath.replace(/(?:%[0-9a-f]{2})+/gi, encodedBytes => decodeURIComponent(encodedBytes))
    }
    return undefined
  } catch {
    return undefined
  }
}

function toCount(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0
}


function formatFileSize(value: unknown): string | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return undefined
  const bytes = value
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function actionLabel(action: AppAction, t: (key: TranslationKey, params?: Record<string, string | number>) => string): string {
  if (action === 'unknown') return t(uiAppKey('identity'))
  return t(uiAppKey(`actions.${action}`))
}

function AppActionReceipt({
  action,
  result,
  args,
  block,
}: {
  action: AppAction
  result: AppResult
  args: Record<string, unknown>
  block: BlockTemplateProps['block']
}) {
  const { t } = useTranslation()
  const isError = block.status === 'error' || result.success === false || String(result.status || '').toLowerCase() === 'error'
  const isRunning = !isError && isLiveAppStreaming(block)
  const visualStatus = isError ? 'error' : isRunning ? 'running' : 'done'
  const appId = toText(result.app_id) || toText(args.app_id)
  const artifacts = Array.isArray(result.artifacts) ? result.artifacts.filter(asRecord) as AppResult[] : []
  const versions = Array.isArray(result.versions) ? result.versions.filter(asRecord) as AppResult[] : []

  const exportedFile = asRecord(result.file)
  const capturedImage = asRecord(result.captured_image)
  const exportedFileName = toText(exportedFile?.name)
  const exportedFileUrl = toSafeFilesUrl(exportedFile?.url)
  const exportedFileSize = formatFileSize(exportedFile?.size_bytes)
  const screenshotUrl = toSafeFilesUrl(result.files_url)
  const screenshotWidth = toCount(capturedImage?.width)
  const screenshotHeight = toCount(capturedImage?.height)
  const screenshotDimensions = screenshotWidth > 0 && screenshotHeight > 0
    ? `${screenshotWidth}×${screenshotHeight}`
    : undefined
  const currentVersion = toCount(result.current_version)
  const restoredFromVersion = toCount(result.restored_from_version)
  const createdVersion = toCount(result.version)
  const errorMessage = toText(block.error) || toText(result.error_message) || toText(asRecord(result.error)?.message) || toText(result.message)
  const summary = isError
    ? errorMessage || t(uiAppKey('summaries.failed'))
    : isRunning
      ? t(uiAppKey('summaries.running'))
      : action === 'list'
        ? t(uiAppKey('summaries.appsListed'), { count: toCount(result.total_count || result.count || artifacts.length) })
        : action === 'list_versions'
          ? t(uiAppKey('summaries.versionsListed'), { count: versions.length || currentVersion })
          : action === 'get_version'
            ? t(uiAppKey('summaries.versionInspected'), { version: createdVersion || currentVersion || 0 })
            : action === 'restore_version'
              ? t(uiAppKey('summaries.versionRestored'), { from: restoredFromVersion || 0, version: createdVersion || currentVersion || 0 })
              : action === 'export'
                ? t(uiAppKey('summaries.exportCompleted'))
                : action === 'screenshot'
                  ? t(uiAppKey('summaries.screenshotCompleted'), { dimensions: screenshotDimensions || '—' })
                  : toText(result.message) || (String(result.status || '').toLowerCase() === 'activated'
                    ? t(uiAppKey('summaries.activated'))
                    : t(uiAppKey('summaries.manageCompleted')))

  const signals = [
    appId,
    action === 'list' ? toText(result.next_page_token) : undefined,
    action === 'list_versions' && currentVersion > 0 ? `v${currentVersion}` : undefined,
    action === 'export' ? exportedFileSize : undefined,
    action === 'screenshot' ? screenshotDimensions : undefined,
  ]

  return (
    <div className="ui-app-action-receipt py-1.5 text-[var(--on-surface-control)]" data-ui-app-action={action}>
      <div className="flex min-w-0 items-start gap-2">
        <ToolCallFamilyCanvas family="execution" status={visualStatus} className="mt-0.5" />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 items-center gap-1.5">
            {isError ? (
              <AlertCircle size={12} className="shrink-0 text-[var(--status-danger-text)]" />
            ) : isRunning ? (
              <Loader2 size={12} className="shrink-0 animate-spin text-[var(--status-info-text)]" />
            ) : (
              <CheckCircle2 size={12} className="shrink-0 text-[var(--status-success-text)]" />
            )}
            <span className="truncate text-[11px] font-medium text-[var(--on-surface-control)]">{actionLabel(action, t)}</span>
          </div>
          <ToolCallFamilySignals family="execution" items={signals} />
          <div className="mt-1 text-[10.5px] leading-4 text-[var(--on-surface-control-muted)]">{summary}</div>
        </div>
      </div>

      {!isError && action === 'list' && artifacts.length > 0 && (
        <div className="mt-2 space-y-0.5 pl-6">
          {artifacts.slice(0, 5).map((artifact, index) => (
            <div key={`${toText(artifact.app_id) || 'app'}:${index}`} className="ui-app-action-row flex min-w-0 items-center gap-2 rounded-md px-1.5 py-1 hover:bg-ide-hover/[0.08]">
              <List size={11} className="shrink-0 text-[var(--status-info-text)]" />
              <span className="min-w-0 flex-1 truncate text-[10.5px] text-[var(--on-surface-control)]">{toText(artifact.title) || toText(artifact.app_id) || t(uiAppKey('labels.untitled'))}</span>
              <span className="shrink-0 text-[9.5px] text-[var(--on-surface-control-muted)]">{toText(artifact.type) || 'html'} · v{toCount(artifact.version) || 1}</span>
            </div>
          ))}
          {artifacts.length > 5 && <div className="pl-5 text-[9.5px] text-[var(--on-surface-control-muted)]">{t(uiAppKey('labels.more'), { count: artifacts.length - 5 })}</div>}
        </div>
      )}

      {!isError && action === 'list_versions' && versions.length > 0 && (
        <div className="mt-2 space-y-0.5 pl-6">
          {versions.slice(0, 6).map((version, index) => {
            const versionNumber = toCount(version.version) || index + 1
            const isCurrent = versionNumber === currentVersion
            return (
              <div key={`version:${versionNumber}`} className="ui-app-action-row flex min-w-0 items-center gap-2 rounded-md px-1.5 py-1 hover:bg-ide-hover/[0.08]">
                <History size={11} className="shrink-0 text-[var(--on-surface-control-muted)]" />
                <span className="shrink-0 text-[10.5px] font-medium text-[var(--on-surface-control)]">v{versionNumber}</span>
                <span className="min-w-0 flex-1 truncate text-[9.5px] text-[var(--on-surface-control-muted)]">{toText(version.persisted_at) || toText(version.title) || t(uiAppKey('labels.versionSnapshot'))}</span>
                {isCurrent && <span className="shrink-0 text-[9px] text-[var(--status-success-text)]">{t(uiAppKey('labels.current'))}</span>}
              </div>
            )
          })}
        </div>
      )}

      {!isError && action === 'get_version' && (
        <div className="mt-1.5 flex items-center gap-2 pl-6 text-[9.5px] text-[var(--on-surface-control-muted)]">
          <Search size={11} />
          <span>{toText(result.type) || 'html'}</span>
          {asRecord(result.summary) && <span>· {toCount(asRecord(result.summary)?.lines)} lines</span>}
        </div>
      )}

      {!isError && action === 'restore_version' && (
        <div className="mt-1.5 flex items-center gap-2 pl-6 text-[9.5px] text-[var(--on-surface-control-muted)]">
          <RotateCcw size={11} />
          <span>{t(uiAppKey('labels.restoreCreatesVersion'))}</span>
        </div>
      )}

      {!isError && action === 'export' && exportedFileName && (
        <div className="mt-1.5 pl-6">
          {exportedFileUrl ? (
            <a
              href={exportedFileUrl}
              target="_blank"
              rel="noopener noreferrer"
              download={exportedFileName}
              className="inline-flex max-w-full items-center gap-1.5 text-[10.5px] font-medium text-[var(--status-info-text)] hover:text-ide-accent"
            >
              <Download size={11} className="shrink-0" />
              <span className="truncate">{exportedFileName}</span>
              <ExternalLink size={10} className="shrink-0" />
            </a>
          ) : (
            <span className="inline-flex max-w-full items-center gap-1.5 text-[10.5px] text-[var(--on-surface-control-muted)]">
              <FileCode2 size={11} className="shrink-0" />
              <span className="truncate">{exportedFileName}</span>
            </span>
          )}
        </div>
      )}

      {!isError && action === 'screenshot' && screenshotUrl && (
        <div className="mt-1.5 pl-6">
          <a
            href={screenshotUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex max-w-full items-center gap-1.5 text-[10.5px] font-medium text-[var(--status-info-text)] hover:text-ide-accent"
          >
            <Image size={11} className="shrink-0" />
            <span>{screenshotDimensions || t(uiAppKey('labels.screenshot'))}</span>
            <ExternalLink size={10} className="shrink-0" />
          </a>
        </div>
      )}

      {!isError && !isRunning && action === 'manage' && !result.__visual_block__ && (
        <div className="mt-1.5 flex items-center gap-2 pl-6 text-[9.5px] text-[var(--on-surface-control-muted)]">
          <FileCode2 size={11} />
          <span>{t(uiAppKey('summaries.sourceUnavailable'))}</span>
        </div>
      )}

      {!isError && !isRunning && action === 'manage' && appId ? (
        <div className="pl-6">
          <InstallAppAction appId={appId} title={toText(result.title) || appId} />
        </div>
      ) : null}
    </div>
  )
}

/**
 * Installing a UI app is an OS-level action, so this control exists only when the
 * desktop bridge is present. The engine registry stays the version SSOT; the
 * desktop process owns the shortcut and the installed record.
 */
function InstallAppAction({ appId, title }: { appId: string; title: string }) {
  const { t } = useTranslation()
  const bridge = typeof window !== 'undefined' ? window.kaitDesktop?.installedApps : undefined
  const [installed, setInstalled] = useState(false)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')

  useEffect(() => {
    let cancelled = false
    if (!bridge?.isInstalled) return undefined
    bridge.isInstalled(appId)
      .then((value) => {
        if (!cancelled && value?.success) setInstalled(Boolean(value.installed))
      })
      .catch(() => undefined)
    return () => {
      cancelled = true
    }
  }, [appId, bridge])

  const handleInstall = useCallback(async () => {
    if (!bridge?.install) return
    setBusy(true)
    setNote('')
    try {
      const result = await bridge.install({ appId, title })
      if (result?.success) {
        setInstalled(true)
        setNote(
          result.shortcutsSupported === false
            ? t(uiAppKey('install.noShortcut'))
            : t(uiAppKey('install.installed'))
        )
      } else {
        setNote(t(uiAppKey('install.failed')))
      }
    } catch {
      setNote(t(uiAppKey('install.failed')))
    } finally {
      setBusy(false)
    }
  }, [appId, bridge, t, title])

  if (!bridge?.install) return null

  return (
    <div
      className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1"
      data-ui-app-install={installed ? 'installed' : 'available'}
    >
      {installed ? (
        <>
          <span className="inline-flex items-center gap-1 text-[10.5px] text-[var(--status-success-text)]">
            <CheckCircle2 size={11} className="shrink-0" />
            {t(uiAppKey('labels.installedAsApp'))}
          </span>
          <button
            type="button"
            className="inline-flex items-center gap-1 text-[10.5px] text-[var(--on-surface-control-muted)] hover:text-[var(--on-surface-control)]"
            onClick={() => {
              void bridge.open?.(appId)
            }}
          >
            <ExternalLink size={11} className="shrink-0" />
            {t(uiAppKey('labels.openInstalledApp'))}
          </button>
        </>
      ) : (
        <button
          type="button"
          disabled={busy}
          className="inline-flex items-center gap-1 text-[10.5px] font-medium text-[var(--on-surface-control)] hover:opacity-80 disabled:opacity-50"
          onClick={() => {
            void handleInstall()
          }}
        >
          {busy ? (
            <Loader2 size={11} className="shrink-0 animate-spin" />
          ) : (
            <Download size={11} className="shrink-0" />
          )}
          {busy ? t(uiAppKey('labels.installingApp')) : t(uiAppKey('labels.installAsApp'))}
        </button>
      )}
      {note ? (
        <span className="text-[10px] text-[var(--on-surface-control-muted)]">{note}</span>
      ) : null}
    </div>
  )
}

function AppStyle({ block }: BlockTemplateProps) {
  const normalizedResult = parseResult(block.result)
  const args = (block.arguments as Record<string, unknown>) || {}
  const blockArtifactData = (asRecord((block as { artifactData?: unknown }).artifactData) || {}) as Record<string, unknown>
  const blockError = typeof block.error === 'string' ? block.error : undefined
  const isVisualize = String(block.toolName || '').trim().toLowerCase() === 'visualize'

  // Live argument stream: lets the app card show its real identity and the code
  // being written while the provider is still emitting arguments, instead of a
  // receipt that claims completion. Preview only — the draft never becomes the
  // canonical `content` (that stays result-owned).
  const isLiveStreaming = isLiveAppStreaming(block)
  const liveArguments = useMemo(
    () => (isLiveStreaming ? projectLiveArguments(block.partialArguments, APP_LIVE_ARGUMENT_SPEC) : null),
    [isLiveStreaming, block.partialArguments]
  )
  const livePartialArguments =
    isLiveStreaming && typeof block.partialArguments === 'string' ? block.partialArguments : undefined
  const liveHeader = liveArguments?.header
  const liveBodyText = liveArguments?.body?.text || undefined

  const data = useMemo(() => ({
    app_id:
      toText(blockArtifactData.app_id) ||
      toText(normalizedResult.app_id) ||
      toText(normalizedResult.identifier) ||
      toText(args.app_id) ||
      toText(args.identifier),
    viewport_id:
      toText(blockArtifactData.viewport_id) ||
      toText(normalizedResult.viewport_id) ||
      toText(normalizedResult.app_id) ||
      toText(normalizedResult.identifier) ||
      toText(args.app_id) ||
      toText(args.identifier),
    code:
      getRenderableAppSource(blockArtifactData.content) ||
      getRenderableAppSource(normalizedResult.code) ||
      getRenderableAppSource(args.code) ||
      getRenderableAppSource(args.content),
    type:
      toText(blockArtifactData.artifact_type) ||
      toText(normalizedResult.type) ||
      toText(args.type) ||
      toText(args.artifact_type) ||
      toText(liveHeader?.artifact_type) ||
      toText(liveHeader?.type) ||
      'html',
    title:
      toText(blockArtifactData.title) ||
      toText(normalizedResult.title) ||
      toText(args.title) ||
      toText(liveHeader?.title) ||
      (isVisualize ? 'Visualize' : undefined),
    styles:
      toText(blockArtifactData.styles) ||
      toText(args.styles) ||
      '',
    language:
      toText(blockArtifactData.language) ||
      toText(args.language) ||
      'javascript',
  }), [args, blockArtifactData, isVisualize, liveHeader, normalizedResult])

  // `hasSource` for action inference stays renderable-source-only: an omitted
  // payload marker must not promote an unknown action to `manage`.
  const action = resolveAppAction(block, args, normalizedResult, Boolean(data.code || liveBodyText), liveHeader?.action)
  const hasVisualSource = Boolean(data.code || blockArtifactData.content || liveBodyText)
  const isManageAction = action === 'manage'

  const artifactBlock = useMemo<ArtifactBlock>(() => {
    const rawType = data.type || 'html'
    const artifactType = (rawType === 'app' ? 'react' : rawType) as ArtifactType

    const isErrored = block.status === 'error' || normalizedResult.status === 'error'
    const isStreaming = !isErrored && (isLiveStreaming || normalizedResult.status === 'generating')

    return {
      status: isErrored ? 'error' : isStreaming ? 'generating' : 'completed',
      error: blockError || toText(asRecord(normalizedResult.validation)?.error_message),
      isStreaming,
      // The growing argument stream itself — ArtifactStyle decodes it into the
      // live code strip. Without this the app route could never stream.
      partialArguments: livePartialArguments,
      artifactData: {
        viewport_id: data.viewport_id || data.app_id,
        app_id: data.app_id,
        artifact_type: artifactType,
        title: data.title || data.app_id || 'App',
        content: data.code,
        styles: data.styles,
        language: data.language,
        error: toText(asRecord(normalizedResult.validation)?.error_message),
        diff_stats: asRecord(blockArtifactData.diff_stats) as { added: number; removed: number } | undefined,
        preserve_author_style: isVisualize,
      },
      arguments: {
        content: data.code,
        title: data.title || data.app_id,
        artifact_type: artifactType,
        language: data.language,
        styles: data.styles,
      },
      result: normalizedResult,
    }
  }, [block.status, blockArtifactData, blockError, data, isLiveStreaming, isVisualize, livePartialArguments, normalizedResult])

  if (!isManageAction || !hasVisualSource) {
    return <AppActionReceipt action={action} result={normalizedResult} args={args} block={block} />
  }

  return (
    <div
      className="ui-app-artifact-preview"
      data-ui-app-action="manage"
      data-ui-app-presentation={isVisualize ? 'visualize' : 'app'}
    >
      <ArtifactStyle block={artifactBlock} />
      {!isVisualize && data.app_id ? (
        <InstallAppAction appId={data.app_id} title={data.title || data.app_id} />
      ) : null}
    </div>
  )
}

export default memo(AppStyle)
