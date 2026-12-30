import { memo, useCallback, useDeferredValue, useEffect, useMemo, useState, type Dispatch, type MouseEvent as ReactMouseEvent, type SetStateAction } from 'react'
import {
  File,
  FileText,
  Folder,
  Loader2,
  Search,
  Wrench,
  type LucideIcon,
} from 'lucide-react'
import clsx from 'clsx'
import { useTranslation, type TranslationKey } from '../../../../locales'
import useStore from '../../../../stores/useStore'
import { resolveFilesystemPresentationMeta } from '../../../../utils/filesystemToolPresentation'
import { isToolResultFailurePayload, isToolResultInterruptedPayload, resolveToolResultErrorText } from '../../utils/toolResultFailure'
import { useChatViewportScope, useResolveChatViewportScopeForOpen } from '../../ChatRuntimeScopeContext'
import { applyViewportScopeState } from '../../core/viewportScope'
import MarkdownRenderer from '../../../common/MarkdownRenderer'
import { resolveFilePathViewportOpenTarget } from '../../../viewport/filePathViewportOpenTarget'
import { areChatBlocksRenderEquivalent } from '../../../../utils/chatBlockIdentity'
import {
  buildToolResultJsonDisplay,
  buildToolResultMarkdown,
  summarizeToolResultMessageText,
} from './resultRender'
import {
  buildToolCallErrorRowClassName,
  useToolCallSegmentChrome,
} from './segmentChrome'
import {
  buildToolCallFamilyRootClassName,
  buildToolCallFamilyPanelClassName,
  buildToolCallFamilySubtlePanelClassName,
  buildToolCallFamilyChipClassName,
  buildToolCallFamilyInteractiveChipClassName,
} from './toolCallVisualGrammar'
import type { ToolCallSegmentFamily } from './segmentModes'
import { ToolCallSegmentHeader } from './ToolCallSegmentHeader'
import { LiveWriteDraftPreview } from './LiveWriteDraftPreview'
import { LiveEditDraftPreview } from './LiveEditDraftPreview'
import { extractLiveWriteDraft } from '../../utils/liveWriteDraft'
import { extractLiveEditDraft } from '../../utils/liveEditDraft'
import FilesystemPathContextMenu from './FilesystemPathContextMenu'
import { isPhysicalFileSystemPath } from './filesystemExternalPath'

type ToolKind = 'read' | 'list' | 'search' | 'inspect' | 'manage'
type ToolStatus = 'running' | 'done' | 'error' | 'interrupted'

type PreviewKind = 'file' | 'directory' | 'meta'

interface FilesystemBlock {
  toolName?: string
  status?: 'running' | 'completed' | 'error' | string
  hideToolCall?: boolean
  completed?: boolean
  result?: unknown
  error?: string
  arguments?: Record<string, unknown>
  toolArgs?: Record<string, unknown>
  [key: string]: unknown
}

interface FilesystemStyleProps {
  block: FilesystemBlock
  expanded?: boolean
  setExpanded?: Dispatch<SetStateAction<boolean>>
}

interface ToolProfile {
  label?: string
  labelKey?: TranslationKey
  icon: LucideIcon
  kind: ToolKind
}

type FilesystemTranslator = (key: TranslationKey, params?: Record<string, string | number>) => string
const fsKey = (suffix: string): TranslationKey => `toolSegments.filesystem.${suffix}` as TranslationKey

interface PreviewEntry {
  id: string
  label: string
  path?: string
  kind: PreviewKind
  issue?: boolean
}

interface FilesystemContextMenuState {
  path: string
  isDirectory: boolean
  canOpenInKait: boolean
  x: number
  y: number
}

const TOOL_PROFILES: Record<string, ToolProfile> = {
  read_file: { labelKey: fsKey('actions.readFile'), icon: FileText, kind: 'read' },
  read_multiple_files: { labelKey: fsKey('actions.readFiles'), icon: FileText, kind: 'read' },
  read_media_file: { labelKey: fsKey('actions.readMedia'), icon: FileText, kind: 'read' },
  view_file_outline: { labelKey: fsKey('actions.viewOutline'), icon: FileText, kind: 'inspect' },
  view_code_item: { labelKey: fsKey('actions.viewCodeItem'), icon: FileText, kind: 'inspect' },
  get_file_info: { labelKey: fsKey('actions.fileInfo'), icon: FileText, kind: 'inspect' },
  list_directory: { labelKey: fsKey('actions.listDirectory'), icon: Folder, kind: 'list' },
  list_dir: { labelKey: fsKey('actions.listDirectory'), icon: Folder, kind: 'list' },
  list_allowed_directories: { labelKey: fsKey('actions.allowedDirectories'), icon: Folder, kind: 'list' },
  directory_tree: { labelKey: fsKey('actions.directoryTree'), icon: Folder, kind: 'list' },
  glob: { labelKey: fsKey('actions.glob'), icon: Search, kind: 'search' },
  glob_files: { labelKey: fsKey('actions.glob'), icon: Search, kind: 'search' },
  grep: { labelKey: fsKey('actions.grep'), icon: Search, kind: 'search' },
  grep_search: { labelKey: fsKey('actions.grep'), icon: Search, kind: 'search' },
  search_files: { labelKey: fsKey('actions.searchFiles'), icon: Search, kind: 'search' },
  find_by_name: { labelKey: fsKey('actions.find'), icon: Search, kind: 'search' },
  list_directory_with_sizes: { labelKey: fsKey('actions.listDirectory'), icon: Folder, kind: 'list' },
  create_directory: { labelKey: fsKey('actions.createDirectory'), icon: Folder, kind: 'manage' },
  move_file: { labelKey: fsKey('actions.move'), icon: Wrench, kind: 'manage' },
  copy_file: { labelKey: fsKey('actions.copy'), icon: Wrench, kind: 'manage' },
  delete_file: { labelKey: fsKey('actions.delete'), icon: Wrench, kind: 'manage' },
  generate_repo_map: { labelKey: fsKey('actions.repoMap'), icon: Folder, kind: 'inspect' },
  workspace_snapshot: { labelKey: fsKey('actions.workspaceSnapshot'), icon: Folder, kind: 'inspect' },
  validate_syntax: { labelKey: fsKey('actions.validateSyntax'), icon: FileText, kind: 'inspect' },
}

const DISCOVERY_ACTION_PROFILES: Record<string, ToolProfile> = {
  list: { labelKey: fsKey('actions.discoveryList'), icon: Folder, kind: 'list' },
  names: { labelKey: fsKey('actions.discoveryNames'), icon: Search, kind: 'search' },
  content: { labelKey: fsKey('actions.discoveryContent'), icon: Search, kind: 'search' },
  hybrid: { labelKey: fsKey('actions.discoveryHybrid'), icon: Search, kind: 'search' },
  tree: { labelKey: fsKey('actions.discoveryTree'), icon: Folder, kind: 'list' },
}

const DIRECTORY_TARGET_TOOLS = new Set([
  'list_directory',
  'list_dir',
  'list_allowed_directories',
  'directory_tree',
  'list_directory_with_sizes',
  'create_directory',
])

const PLAIN_TEXT_RESULT_TOOLS = new Set([
  'read_file',
  'read_multiple_files',
  'view_code_item',
  'view_file_outline',
  'grep',
  'grep_search',
  'search_files',
  'find_by_name',
  'glob',
  'glob_files',
])

const LARGE_RESULT_TEXT_THRESHOLD = 4000
const LARGE_RESULT_LINE_THRESHOLD = 120

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed.length > 0 ? trimmed : null
  }
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return null
}

function toNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string') {
    const parsed = Number(value)
    return Number.isFinite(parsed) ? parsed : null
  }
  return null
}

function toStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value
    .map((item) => toText(item))
    .filter((item): item is string => Boolean(item))
}

function formatBytes(value: unknown): string | null {
  const bytes = toNumber(value)
  if (bytes === null || bytes < 0) return null
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`
}

function shortenPath(path: string, maxLen = 72): string {
  if (path.length <= maxLen) return path
  const head = path.slice(0, Math.floor(maxLen * 0.35))
  const tail = path.slice(-Math.floor(maxLen * 0.45))
  return `${head}...${tail}`
}

function normalizeToolName(value: unknown): string {
  const text = toText(value)
  return text ? text.toLowerCase() : ''
}

function hasExpandableResult(value: unknown): boolean {
  if (typeof value === 'string') return value.trim().length > 0
  if (typeof value === 'number' || typeof value === 'boolean') return true
  if (Array.isArray(value)) return value.length > 0
  if (isRecord(value)) return Object.keys(value).length > 0
  return value !== null && value !== undefined
}

function hasVerboseDiscoveryRawDetail(value: unknown): boolean {
  if (typeof value !== 'string') return false
  const text = value.trim()
  if (!text.includes('\n')) return false
  return /(?:line_number=|refs:\s*raw=json|context_before|context_after|file=|content=)/i.test(text)
}

function titleCase(raw: string): string {
  if (!raw) return 'Filesystem'
  return raw
    .replace(/[_-]+/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
    .map((token) => token.charAt(0).toUpperCase() + token.slice(1))
    .join(' ')
}

function parseJsonSafely(raw: string): unknown {
  const trimmed = raw.trim()
  if (!trimmed) return {}
  try {
    return JSON.parse(trimmed) as unknown
  } catch {
    try {
      const fixed = trimmed.replace(/\\(?![\\/"bfnrt])/g, '\\\\')
      return JSON.parse(fixed) as unknown
    } catch {
      return raw
    }
  }
}

function parsePayload(result: unknown): {
  envelope: Record<string, unknown>
  payload: Record<string, unknown>
  errorText: string | null
} {
  let parsed: unknown = result
  if (typeof result === 'string') {
    parsed = parseJsonSafely(result)
  }

  if (!isRecord(parsed)) {
    if (Array.isArray(parsed)) {
      return {
        envelope: { data: { items: parsed } },
        payload: { items: parsed },
        errorText: null,
      }
    }
    if (typeof parsed === 'string') {
      const firstLine = parsed.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n', 1)[0] || parsed
      return { envelope: {}, payload: { message: firstLine }, errorText: null }
    }
    return { envelope: {}, payload: {}, errorText: null }
  }

  // A successful tool envelope may carry a human-readable `message` (for
  // example, the background-task acknowledgement). `resolveToolResultErrorText`
  // also knows how to extract ordinary messages, so only consult it when the
  // envelope is actually marked as a failure. Otherwise a normal success
  // message is painted with the error treatment.
  const envelopeError = isToolResultFailurePayload(parsed)
    ? resolveToolResultErrorText(parsed)
    : null
  const data = parsed.data
  if (isRecord(data)) {
    return { envelope: parsed, payload: data, errorText: envelopeError }
  }

  return { envelope: parsed, payload: parsed, errorText: envelopeError }
}

function resolveTargetPath(
  toolName: string,
  payload: Record<string, unknown>,
  args?: Record<string, unknown>,
  toolArgs?: Record<string, unknown>
): string | null {
  const moveCopyCandidates = [
    payload.destination,
    payload.destination_path,
    args?.destination,
    args?.destination_path,
    toolArgs?.destination,
    toolArgs?.destination_path,
    payload.path,
    args?.path,
    toolArgs?.path,
    payload.source,
    payload.source_path,
    args?.source,
    args?.source_path,
  ]

  const defaultCandidates = [
    payload.path,
    payload.base_path,
    payload.source,
    payload.source_path,
    payload.destination,
    payload.destination_path,
    args?.path,
    args?.source,
    args?.source_path,
    args?.destination,
    args?.destination_path,
    toolArgs?.path,
  ]

  const candidates = toolName === 'move_file' || toolName === 'copy_file'
    ? moveCopyCandidates
    : defaultCandidates

  for (const candidate of candidates) {
    const text = toText(candidate)
    if (text) return text
  }

  return null
}

function joinPath(basePath: string, childName: string): string {
  if (!basePath) return childName
  const separator = basePath.includes('\\') ? '\\' : '/'
  if (basePath.endsWith('/') || basePath.endsWith('\\')) {
    return `${basePath}${childName}`
  }
  return `${basePath}${separator}${childName}`
}

function pickToolProfile(
  toolName: string,
  options?: { isDiscovery?: boolean; action?: string | null }
): ToolProfile {
  if (options?.isDiscovery) {
    return DISCOVERY_ACTION_PROFILES[options.action || ''] || {
      labelKey: fsKey('actions.discovery'),
      icon: Search,
      kind: 'search',
    }
  }
  return TOOL_PROFILES[toolName] || { label: titleCase(toolName || 'filesystem'), icon: Wrench, kind: 'inspect' }
}

function collectPreviewEntries(toolName: string, payload: Record<string, unknown>, targetPath: string | null): PreviewEntry[] {
  const entries: PreviewEntry[] = []

  if (toolName === 'list_directory' || toolName === 'list_dir') {
    const items = payload.items
    if (Array.isArray(items)) {
      items.slice(0, 4).forEach((item, index) => {
        if (!isRecord(item)) return
        const name = toText(item.name)
        if (!name) return
        const type = toText(item.type)?.toLowerCase()
        const itemPath = toText(item.path) || (targetPath ? joinPath(targetPath, name) : undefined)
        entries.push({
          id: `list-${index}`,
          label: name,
          path: itemPath,
          kind: type === 'directory' ? 'directory' : 'file',
        })
      })
    }
  }

  if (toolName === 'search_files' || toolName === 'glob' || toolName === 'glob_files' || toolName === 'grep' || toolName === 'grep_search' || toolName === 'find_by_name') {
    const rows = Array.isArray(payload.matches)
      ? payload.matches
      : Array.isArray(payload.results)
        ? payload.results
        : []

    rows.slice(0, 4).forEach((row, index) => {
      if (typeof row === 'string') {
        entries.push({
          id: `search-${index}`,
          label: shortenPath(row, 68),
          path: row,
          kind: 'file',
        })
        return
      }
      if (!isRecord(row)) return
      const rowPath = toText(row.path) || toText(row.file)
      if (!rowPath) return
      const line = toNumber(row.line_number)
      entries.push({
        id: `search-${index}`,
        label: line !== null ? `${shortenPath(rowPath, 62)}:${line}` : shortenPath(rowPath, 62),
        path: rowPath,
        kind: 'file',
      })
    })
  }

  if (toolName === 'read_multiple_files') {
    const files = payload.files
    if (Array.isArray(files)) {
      files.slice(0, 4).forEach((fileRow, index) => {
        if (!isRecord(fileRow)) return
        const filePath = toText(fileRow.path)
        if (!filePath) return
        const hasError = Boolean(toText(fileRow.error))
        entries.push({
          id: `multi-${index}`,
          label: shortenPath(filePath, 68),
          path: filePath,
          kind: 'file',
          issue: hasError,
        })
      })
    }
  }

  if (toolName === 'directory_tree') {
    const tree = payload.tree
    const treeChildren = isRecord(tree) && Array.isArray(tree.children)
      ? tree.children
      : (
        toText(payload.preview_items_field) === 'tree.children' && Array.isArray(payload.preview_items)
          ? payload.preview_items
          : []
      )
    if (treeChildren.length > 0) {
      treeChildren.slice(0, 4).forEach((child, index) => {
        if (!isRecord(child)) return
        const name = toText(child.name)
        if (!name) return
        const childPath = toText(child.path)
        const type = toText(child.type)?.toLowerCase()
        entries.push({
          id: `tree-${index}`,
          label: name,
          path: childPath || undefined,
          kind: type === 'directory' ? 'directory' : 'file',
        })
      })
    }
  }

  if (toolName === 'create_directory' && targetPath) {
    entries.push({
      id: 'mkdir-target',
      label: shortenPath(targetPath, 68),
      path: targetPath,
      kind: 'directory',
    })
  }

  if ((toolName === 'move_file' || toolName === 'copy_file') && targetPath) {
    const payloadType = toText(payload.type)?.toLowerCase()
    entries.push({
      id: `${toolName}-target`,
      label: shortenPath(targetPath, 68),
      path: targetPath,
      kind: payloadType === 'directory' ? 'directory' : 'file',
    })
  }

  return entries
}

function buildSummary(
  toolName: string,
  payload: Record<string, unknown>,
  args: Record<string, unknown> | undefined,
  toolArgs: Record<string, unknown> | undefined,
  t: FilesystemTranslator
): string {
  const messageSummary = summarizeToolResultMessageText(payload.message)
  const payloadKeys = Object.keys(payload)
  const hasOnlyPlainMessagePayload = payloadKeys.length === 1 && payloadKeys[0] === 'message'
  const shouldPreferStructuredReadSummary = (
    toolName === 'read_file' ||
    toolName === 'read_multiple_files' ||
    toolName === 'view_code_item' ||
    toolName === 'view_file_outline' ||
    toolName === 'get_file_info'
  )
  if (messageSummary && (hasOnlyPlainMessagePayload || !shouldPreferStructuredReadSummary)) return messageSummary

  if (toolName === 'list_directory' || toolName === 'list_dir') {
    const returned = toNumber(payload.returned_count)
    const total = toNumber(payload.total_count)
    const files = toNumber(payload.file_count)
    const dirs = toNumber(payload.directory_count)
    const parts: string[] = []
    if (returned !== null && total !== null) parts.push(t(fsKey('summary.itemsReturned'), { returned, total }))
    if (files !== null) parts.push(t(fsKey('summary.files'), { count: files }))
    if (dirs !== null) parts.push(t(fsKey('summary.directories'), { count: dirs }))
    return parts.join(' · ') || t(fsKey('summary.directoryListed'))
  }

  if (toolName === 'search_files' || toolName === 'glob' || toolName === 'glob_files' || toolName === 'grep' || toolName === 'grep_search' || toolName === 'find_by_name') {
    const count =
      toNumber(payload.total_found) ??
      toNumber(payload.match_count) ??
      toNumber(payload.count) ??
      (Array.isArray(payload.matches) ? payload.matches.length : null) ??
      (Array.isArray(payload.results) ? payload.results.length : null)

    return count !== null ? t(fsKey('summary.matches'), { count }) : t(fsKey('summary.searchCompleted'))
  }

  if (toolName === 'read_file' || toolName === 'view_code_item' || toolName === 'view_file_outline') {
    const filePath = toText(payload.path) || toText(args?.path) || toText(toolArgs?.path)
    const size = formatBytes(payload.size)
    const lines = toNumber(payload.total_lines)
    const returned = toNumber(payload.returned_lines)
    const mode = toText(payload.mode)
    const parts: string[] = []
    if (filePath) parts.push(shortenPath(filePath, 58))
    if (size) parts.push(size)
    if (returned !== null && lines !== null) parts.push(t(fsKey('summary.lines'), { count: returned }) + `/${lines}`)
    else if (lines !== null) parts.push(t(fsKey('summary.lines'), { count: lines }))
    if (mode) parts.push(mode)
    if (payload.truncated === true) parts.push(t(fsKey('summary.truncated')))
    return parts.join(' · ') || messageSummary || t(fsKey('summary.fileLoaded'))
  }

  if (toolName === 'read_multiple_files') {
    const ok = toNumber(payload.successful_count)
    const fail = toNumber(payload.failed_count)
    if (ok !== null || fail !== null) return t(fsKey('summary.okFail'), { ok: ok || 0, fail: fail || 0 })
    return t(fsKey('summary.multipleFilesLoaded'))
  }

  if (toolName === 'get_file_info') {
    const type = toText(payload.type)
    const size = formatBytes(payload.size)
    return [type, size].filter(Boolean).join(' · ') || t(fsKey('summary.fileInfoLoaded'))
  }

  if (toolName === 'directory_tree' && isRecord(payload.stats)) {
    const files = toNumber(payload.stats.total_files)
    const dirs = toNumber(payload.stats.total_directories)
    return [
      files !== null ? t(fsKey('summary.files'), { count: files }) : null,
      dirs !== null ? t(fsKey('summary.directories'), { count: dirs }) : null,
      payload.truncated === true ? t(fsKey('summary.truncated')) : null,
    ].filter((part): part is string => Boolean(part)).join(' · ') || t(fsKey('summary.treeLoaded'))
  }
  if (toolName === 'directory_tree' && isRecord(payload.original_summary)) {
    const files = toNumber(payload.original_summary.total_files)
    const dirs = toNumber(payload.original_summary.total_directories)
    const shown = toNumber(payload.preview_items_count)
    const omitted = toNumber(payload.omitted_items)
    return [
      files !== null ? t(fsKey('summary.files'), { count: files }) : null,
      dirs !== null ? t(fsKey('summary.directories'), { count: dirs }) : null,
      shown !== null ? t(fsKey('summary.itemsReturned'), { returned: shown, total: shown + (omitted || 0) }) : null,
      payload.truncated === true ? t(fsKey('summary.truncated')) : null,
    ].filter((part): part is string => Boolean(part)).join(' · ') || t(fsKey('summary.treeLoaded'))
  }

  if (toolName === 'create_directory') {
    const path = toText(payload.path) || toText(args?.path) || toText(toolArgs?.path)
    const pathLabel = path ? shortenPath(path, 44) : null
    if (payload.created === true) return pathLabel ? t(fsKey('summary.createdPath'), { path: pathLabel }) : t(fsKey('summary.directoryCreated'))
    return pathLabel ? t(fsKey('summary.alreadyExistsPath'), { path: pathLabel }) : t(fsKey('summary.directoryAlreadyExists'))
  }

  if (toolName === 'move_file' || toolName === 'copy_file') {
    const source =
      toText(payload.source) ||
      toText(payload.source_path) ||
      toText(args?.source) ||
      toText(args?.source_path) ||
      toText(toolArgs?.source) ||
      toText(toolArgs?.source_path)
    const destination =
      toText(payload.destination) ||
      toText(payload.destination_path) ||
      toText(args?.destination) ||
      toText(args?.destination_path) ||
      toText(toolArgs?.destination) ||
      toText(toolArgs?.destination_path)

    if (source && destination) {
      return `${shortenPath(source, 28)} -> ${shortenPath(destination, 28)}`
    }

    return toolName === 'copy_file' ? t(fsKey('summary.copyCompleted')) : t(fsKey('summary.moveCompleted'))
  }

  if (toolName === 'delete_file') {
    if (payload.deleted === false) return t(fsKey('summary.pathAlreadyMissing'))
    const recursive =
      payload.recursive === true ||
      args?.recursive === true ||
      toolArgs?.recursive === true
    return recursive ? t(fsKey('summary.deletedRecursively')) : t(fsKey('summary.deleted'))
  }

  if (payload.truncated === true) return t(fsKey('summary.partialResult'))

  return t(fsKey('summary.completed'))
}

function computeStatus(block: FilesystemBlock, hasError: boolean, interrupted: boolean): ToolStatus {
  if (hasError) return 'error'
  if (interrupted) return 'interrupted'
  if (block.status === 'running' || (!block.completed && block.status !== 'completed')) return 'running'
  return 'done'
}

function countLines(value: string): number {
  let lines = 1
  for (let index = 0; index < value.length; index += 1) {
    if (value.charCodeAt(index) === 10) lines += 1
  }
  return lines
}

function hasRichMarkdown(value: string): boolean {
  return /(^|\n)(#{1,6}\s|```|>\s|[-*+]\s|\d+\.\s|\|.+\||!\[[^\]]*\]\([^)]+\)|\[[^\]]+\]\([^)]+\))/m.test(value)
}

function shouldRenderAsPlainText(toolName: string, markdown: string | null): boolean {
  if (!markdown || !PLAIN_TEXT_RESULT_TOOLS.has(toolName)) return false
  const lineCount = countLines(markdown)
  if (markdown.length >= LARGE_RESULT_TEXT_THRESHOLD || lineCount >= LARGE_RESULT_LINE_THRESHOLD) return true
  return !hasRichMarkdown(markdown)
}

function FilesystemStyle({
  block,
  expanded: propExpanded,
  setExpanded: propSetExpanded,
}: FilesystemStyleProps) {
  const { t } = useTranslation()
  const [localExpanded, setLocalExpanded] = useState(false)
  const [hasPreparedResult, setHasPreparedResult] = useState(false)
  const [contextMenu, setContextMenu] = useState<FilesystemContextMenuState | null>(null)
  const expanded = propExpanded ?? localExpanded
  const setExpanded = propSetExpanded ?? setLocalExpanded
  const deferredExpanded = useDeferredValue(expanded)
  const viewportScope = useChatViewportScope()
  const resolveViewportScopeForOpen = useResolveChatViewportScopeForOpen()

  const presentation = useMemo(
    () => resolveFilesystemPresentationMeta({
      toolName: block.toolName,
      arguments: block.arguments,
      toolArgs: block.toolArgs,
      result: block.result,
    }),
    [block.toolName, block.arguments, block.toolArgs, block.result]
  )
  const toolName = presentation.effectiveToolName || normalizeToolName(block.toolName)
  const profile = pickToolProfile(toolName, {
    isDiscovery: presentation.isDiscovery,
    action: presentation.normalizedAction,
  })
  const ToolIcon = profile.icon

  const { envelope, payload, errorText } = useMemo(() => parsePayload(block.result), [block.result])

  const hasError = Boolean(
    block.status === 'error' ||
    block.error ||
    errorText ||
    isToolResultFailurePayload(envelope) ||
    isToolResultFailurePayload(payload)
  )
  const interrupted = !hasError && Boolean(
    block.status === 'interrupted' ||
    isToolResultInterruptedPayload(envelope) ||
    isToolResultInterruptedPayload(payload)
  )
  const status = computeStatus(block, hasError, interrupted)
  // Live draft from streaming tool arguments (provider token streaming): show
  // the mutation taking shape instead of a blind skeleton. Preview only —
  // never parsed into a diff (canonical-result-owned).
  //
  // write streams one text body; edit/batch_edit stream arrays of edits, so
  // they get their own face. The edit projection is tried first because those
  // actions also carry a per-edit `content` field that the write projection
  // would otherwise pick up as if it were a whole-file body.
  const liveEditDraft = useMemo(
    () => (
      status === 'running'
        ? extractLiveEditDraft(
          (block as Record<string, unknown>).partialArguments,
          block.arguments ?? block.toolArgs
        )
        : null
    ),
    [block, status]
  )
  const liveDraft = useMemo(
    () => (
      status === 'running' && !liveEditDraft
        ? extractLiveWriteDraft(
          (block as Record<string, unknown>).partialArguments,
          block.arguments ?? block.toolArgs
        )
        : null
    ),
    [block, liveEditDraft, status]
  )
  const errorMessage = toText(block.error) || errorText || resolveToolResultErrorText(payload) || 'unknown error'
  const hintText = useMemo(
    () => toText(envelope.hint) || toText(payload.hint),
    [envelope, payload]
  )
  const strategyLabel = useMemo(
    () => toText(envelope.strategy) || toText(payload.strategy),
    [envelope, payload]
  )
  const executedTools = useMemo(
    () => toStringArray(envelope.executed_tools ?? payload.executed_tools),
    [envelope, payload]
  )
  const discoveryMetaText = useMemo(() => {
    if (!presentation.isDiscovery) return null
    const uniqueTools = Array.from(new Set(executedTools))
    if (strategyLabel && uniqueTools.length > 0) {
      return t(fsKey('discovery.viaStrategyUsingTools'), { strategy: strategyLabel, tools: uniqueTools.join(' + ') })
    }
    if (strategyLabel) return t(fsKey('discovery.viaStrategy'), { strategy: strategyLabel })
    if (uniqueTools.length > 0) return t(fsKey('discovery.usingTools'), { tools: uniqueTools.join(' + ') })
    return null
  }, [presentation.isDiscovery, strategyLabel, executedTools, t])

  const profileLabel = profile.labelKey ? t(profile.labelKey) : (profile.label || t(fsKey('identity')))

  const targetPath = useMemo(
    () => resolveTargetPath(toolName, payload, block.arguments, block.toolArgs),
    [toolName, payload, block.arguments, block.toolArgs]
  )
  const summary = useMemo(
    () => toText(envelope.summary) || buildSummary(toolName, payload, block.arguments, block.toolArgs, t),
    [envelope, toolName, payload, block.arguments, block.toolArgs, t]
  )
  const previewEntries = useMemo(() => collectPreviewEntries(toolName, payload, targetPath), [toolName, payload, targetPath])
  const collapsedPreviewEntries = useMemo(() => previewEntries.slice(0, 1), [previewEntries])
  const hiddenPreviewCount = Math.max(0, previewEntries.length - collapsedPreviewEntries.length)
  const visiblePreviewEntries = expanded ? previewEntries : collapsedPreviewEntries
  const shouldRenderResultContent = deferredExpanded || hasPreparedResult
  const resultMarkdown = useMemo(
    () => (shouldRenderResultContent ? buildToolResultMarkdown(block.result) : null),
    [block.result, shouldRenderResultContent]
  )
  const resultJson = useMemo(
    () => (shouldRenderResultContent ? buildToolResultJsonDisplay(block.result) : null),
    [block.result, shouldRenderResultContent]
  )
  const renderPlainTextResult = useMemo(
    () => shouldRenderAsPlainText(toolName, resultMarkdown),
    [toolName, resultMarkdown]
  )
  const canExpand = status !== 'running' && hasExpandableResult(block.result)

  const payloadType = toText(payload.type)?.toLowerCase()
  const isDirectoryTarget = Boolean(
    targetPath && (
      payloadType === 'directory' ||
      DIRECTORY_TARGET_TOOLS.has(toolName)
    )
  )
  const canNavigateTarget = Boolean(targetPath) && toolName !== 'delete_file'
  const canRevealPathInOS = useCallback(
    (path: string) => (
      isPhysicalFileSystemPath(path) &&
      typeof window !== 'undefined' &&
      typeof window.kaitDesktop?.shellPath?.revealPath === 'function'
    ),
    []
  )

  const openContextMenu = useCallback(
    (event: ReactMouseEvent, path: string, isDirectory: boolean, canOpenInKait: boolean) => {
      event.preventDefault()
      event.stopPropagation()
      if (!path || hasError || status === 'running') return
      setContextMenu({
        path,
        isDirectory,
        canOpenInKait,
        x: event.clientX,
        y: event.clientY,
      })
    },
    [hasError, status]
  )

  const handleRevealInOS = useCallback(
    (path: string) => {
      if (!canRevealPathInOS(path)) return
      const revealPath = window.kaitDesktop?.shellPath?.revealPath
      if (typeof revealPath !== 'function') return
      void revealPath(path).catch(() => undefined)
    },
    [canRevealPathInOS]
  )

  // These handlers only need store actions at click time.
  // Avoid subscribing every filesystem block to unrelated global store updates.
  const openFile = useCallback((path: string) => {
    const effectiveViewportScope = viewportScope || resolveViewportScopeForOpen()
    const target = resolveFilePathViewportOpenTarget({ path })
    const initialState = target.slotType === 'file'
      ? { ...target.initialState, diff: null, diff_view_mode: null }
      : target.initialState
    useStore.getState().createViewportInstance(
      target.slotType,
      applyViewportScopeState(initialState, effectiveViewportScope),
      target.title
    )
  }, [resolveViewportScopeForOpen, viewportScope])

  const openFolder = useCallback((path: string) => {
    useStore.getState().setActiveSidebarView?.('files')
    if (typeof window !== 'undefined') {
      window.setTimeout(() => {
        window.dispatchEvent(new CustomEvent('kait:file-explorer:navigate', { detail: { path } }))
      }, 40)
    }
  }, [])

  const handleTargetClick = useCallback(() => {
    if (!targetPath || !canNavigateTarget || hasError || status === 'running') return
    if (isDirectoryTarget) {
      openFolder(targetPath)
      return
    }
    openFile(targetPath)
  }, [targetPath, canNavigateTarget, hasError, status, isDirectoryTarget, openFolder, openFile])

  const targetName = targetPath ? targetPath.split(/[\\/]/).pop() || targetPath : null
  const showExpandControl = canExpand && (!presentation.isDiscovery || hasVerboseDiscoveryRawDetail(block.result))
  const handleToggleExpanded = useCallback(() => {
    setExpanded((value) => !value)
  }, [setExpanded])
  const segmentFamily: ToolCallSegmentFamily = profile.kind === 'manage' ? 'mutator' : 'inspector'
  const { mode, chrome } = useToolCallSegmentChrome(segmentFamily)
  const visualStatus = status === 'error' ? 'error' : status === 'interrupted' ? 'interrupted' : status === 'running' ? 'running' : 'done'
  const discoveryHintClassName = presentation.isDiscovery
    ? 'text-[10px] text-ide-muted/90'
    : 'text-[10px] text-ide-muted'
  const badgeClassName = presentation.isDiscovery
    ? 'border-[var(--edge-control-inset)] bg-[var(--surface-control-inset)] text-[var(--on-surface-control)]'
    : 'border-ide-border/70 bg-ide-hover/20 text-ide-muted'

  useEffect(() => {
    if (deferredExpanded) {
      setHasPreparedResult(true)
    }
  }, [deferredExpanded])

  useEffect(() => {
    setHasPreparedResult(false)
  }, [block.result])

  return (
    <div
      className={buildToolCallFamilyRootClassName(chrome, segmentFamily, visualStatus)}
      data-segment-family={presentation.isDiscovery ? 'discovery' : segmentFamily}
      data-segment-mode={mode}
    >
      <ToolCallSegmentHeader
        chrome={chrome}
        status={visualStatus}
        icon={ToolIcon}
        label={profileLabel}
        title={profileLabel}
        canExpand={showExpandControl}
        expanded={expanded}
        onToggleExpanded={handleToggleExpanded}
        expandLabel={t(fsKey('aria.showResult'))}
        collapseLabel={t(fsKey('aria.hideResult'))}
        expandIconSize={11}
      >
        {presentation.badgeLabel && (
          <span className={clsx(chrome.badgeBaseClassName, badgeClassName)}>
            {presentation.badgeLabel}
          </span>
        )}
        {targetPath && targetName && (
          <button
            onClick={handleTargetClick}
            disabled={!canNavigateTarget || hasError || status === 'running'}
            className={clsx(
              'inline-flex min-w-0 max-w-full items-center gap-1 text-[11px] transition-colors',
              !canNavigateTarget || hasError || status === 'running'
                ? 'cursor-default'
                : 'text-ide-muted hover:text-ide-text'
            )}
            title={targetPath}
            onContextMenu={(event) => openContextMenu(
              event,
              targetPath,
              isDirectoryTarget,
              canNavigateTarget && !hasError && status !== 'running'
            )}
          >
            {isDirectoryTarget ? <Folder size={11} className="text-cyan-300" /> : <File size={11} className="text-blue-300" />}
            <span className="truncate max-w-[220px]">{targetName}</span>
          </button>
        )}
      </ToolCallSegmentHeader>

      {status === 'error' ? (
        <div className={clsx(buildToolCallErrorRowClassName(chrome), 'mt-1.5 space-y-1')}>
          <div className="text-[11px] font-medium leading-4">{errorMessage}</div>
          {hintText && (
            <div className="text-[10.5px] leading-4 text-amber-100/80">{hintText}</div>
          )}
        </div>
      ) : (
        <>
          <div className={chrome.summaryClassName}>{summary}</div>

          {status === 'running' ? (
            liveEditDraft ? (
              <LiveEditDraftPreview draft={liveEditDraft} />
            ) : liveDraft?.text ? (
              <LiveWriteDraftPreview draft={liveDraft} />
            ) : (
              <div className="mt-1.5 space-y-1 animate-pulse">
                <div className="h-2 rounded w-1/2" />
                <div className="h-2 rounded w-2/3" />
              </div>
            )
          ) : (
            <>
              {presentation.isDiscovery && (discoveryMetaText || hintText) && (
                <div className="mt-1.5 space-y-1">
                  {discoveryMetaText && (
                    <div className="text-[10px]">
                      {discoveryMetaText}
                    </div>
                  )}
                  {hintText && (
                    <div className={discoveryHintClassName}>{hintText}</div>
                  )}
                </div>
              )}

              {previewEntries.length > 0 && (
                <div className="mt-2 flex min-w-0 flex-wrap items-center gap-1.5">
                  {visiblePreviewEntries.map((entry) => {
                    const canClick = Boolean(entry.path) && !entry.issue
                    const isDirectory = entry.kind === 'directory'
                    const EntryIcon = isDirectory ? Folder : File
                    const handleEntryClick = () => {
                      if (!entry.path || entry.issue) return
                      if (isDirectory) {
                        openFolder(entry.path)
                      } else {
                        openFile(entry.path)
                      }
                    }

                    return canClick ? (
                      <button
                        key={entry.id}
                        onClick={handleEntryClick}
                        onContextMenu={(event) => openContextMenu(event, entry.path!, isDirectory, canClick)}
                        className={buildToolCallFamilyInteractiveChipClassName(chrome, segmentFamily)}
                        title={entry.path}
                      >
                        <EntryIcon size={11} className={isDirectory ? 'text-cyan-300' : 'text-blue-300'} />
                        <span className="truncate max-w-[360px]">{entry.label}</span>
                      </button>
                    ) : (
                      <span
                        key={entry.id}
                        className={buildToolCallFamilyChipClassName(chrome, segmentFamily)}
                        onContextMenu={(event) => {
                          if (entry.path) openContextMenu(event, entry.path, isDirectory, canClick)
                        }}
                      >
                        <EntryIcon size={11} className={isDirectory ? 'text-cyan-300/80' : 'text-blue-300/80'} />
                        <span className="truncate max-w-[360px]">{entry.label}</span>
                      </span>
                    )
                  })}
                  {!expanded && hiddenPreviewCount > 0 && (
                    <span className={clsx(chrome.badgeBaseClassName, 'border-ide-border/70 text-ide-muted')}>
                      {t(fsKey('labels.more'), { count: hiddenPreviewCount })}
                    </span>
                  )}
                </div>
              )}

              {canExpand && expanded && (
                <div className={chrome.detailStackClassName}>
                  {!deferredExpanded && (
                    <div
                      className={clsx(
                        buildToolCallFamilyPanelClassName(chrome, segmentFamily),
                        'text-[11px] text-ide-muted'
                      )}
                    >
                      {t(fsKey('states.preparingResult'))}
                    </div>
                  )}

                  {deferredExpanded && (
                    <div
                      className={clsx(
                        buildToolCallFamilySubtlePanelClassName(chrome, segmentFamily),
                        'space-y-2'
                      )}
                    >
                      {resultMarkdown && (
                        renderPlainTextResult ? (
                          <>
                            <pre className="overflow-x-auto whitespace-pre-wrap break-words text-[11px] leading-5 text-ide-text">
                              {resultMarkdown}
                            </pre>
                          </>
                        ) : (
                          <>
                            <MarkdownRenderer
                              content={resultMarkdown}
                              className="text-[11px]"
                              showLinkCards
                              deferCodeHighlighting
                            />
                          </>
                        )
                      )}

                      {resultJson && (
                        <div
                          className="rounded border border-ide-border/70 p-2"
                          style={{ backgroundColor: 'var(--bg-elevated)' }}
                        >
                          <div className="text-[10px] uppercase tracking-wide text-ide-muted">
                            {t(fsKey('sections.rawPayload'))}
                          </div>
                          <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-words text-[10px] leading-5 text-ide-text">
                            {resultJson.text}
                          </pre>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </>
      )}

      {contextMenu && (
        <FilesystemPathContextMenu
          x={contextMenu.x}
          y={contextMenu.y}
          path={contextMenu.path}
          isDirectory={contextMenu.isDirectory}
          canOpenInKait={contextMenu.canOpenInKait}
          canRevealInOS={canRevealPathInOS(contextMenu.path)}
          onOpenInKait={() => {
            if (contextMenu.isDirectory) {
              openFolder(contextMenu.path)
            } else {
              openFile(contextMenu.path)
            }
          }}
          onRevealInOS={() => handleRevealInOS(contextMenu.path)}
          onClose={() => setContextMenu(null)}
          t={t}
        />
      )}
    </div>
  )
}

function areFilesystemStylePropsEqual(prevProps: FilesystemStyleProps, nextProps: FilesystemStyleProps): boolean {
  if (prevProps.expanded !== nextProps.expanded) return false
  if (Boolean(prevProps.setExpanded) !== Boolean(nextProps.setExpanded)) return false
  if (prevProps.block === nextProps.block) return true
  return areChatBlocksRenderEquivalent(prevProps.block, nextProps.block)
}

export default memo(FilesystemStyle, areFilesystemStylePropsEqual)
