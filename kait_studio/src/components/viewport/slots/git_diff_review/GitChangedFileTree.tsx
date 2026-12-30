import { useTranslation, type TranslationKey } from '../../../../locales'
import clsx from 'clsx'
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileWarning,
  Folder,
  Minus,
  Plus,
  Search,
} from 'lucide-react'
import { memo, useCallback, useMemo, useRef, useState, type ChangeEvent } from 'react'

import VirtualizedList from '../../../common/VirtualizedList'
import { FILE_REFERENCE_ICON_CLASSNAME, resolveFileIconSourceFromPath } from '../../../common/markdown/fileReferenceIcons'
import { flattenChangedFileTree, summarizeChangedFiles, type GitFileTreeNode } from './pathTree'
import { basenameFromPathLike } from './pathLabels'
import type { GitChangedFile, GitOperationState } from './types'

interface GitChangedFileTreeProps {
  files: GitChangedFile[]
  selectedPath: string | null
  operationByPath: Record<string, GitOperationState>
  onSelectFile: (file: GitChangedFile) => void
  onStageFile: (file: GitChangedFile) => void
  onUnstageFile: (file: GitChangedFile) => void
}

interface FileGroup {
  key: string
  label: TranslationKey
  files: GitChangedFile[]
}

interface FileTreeSection extends FileGroup {
  summary: ReturnType<typeof summarizeChangedFiles>
  nodes: GitFileTreeNode[]
}

interface ChangeDeltaProps {
  additions?: number | null
  deletions?: number | null
  muted?: boolean
}

type DirectoryToggleHandler = (groupKey: string, path: string) => void

interface SectionHeaderRowProps {
  sectionKey: string
  label: string
  count: number
  summary: ReturnType<typeof summarizeChangedFiles>
  collapsed: boolean
  divided: boolean
  onToggle: (groupKey: string) => void
}

interface TreeDirectoryRowProps {
  node: GitFileTreeNode
  groupKey: string
  collapsed: boolean
  onToggle: DirectoryToggleHandler
}

interface TreeFileRowProps {
  node: GitFileTreeNode
  selected: boolean
  operation?: GitOperationState
  onSelectFile: (file: GitChangedFile) => void
  onStageFile: (file: GitChangedFile) => void
  onUnstageFile: (file: GitChangedFile) => void
}

type FlatRow =
  | { rowType: 'section'; id: string; section: FileTreeSection; collapsed: boolean; divided: boolean }
  | { rowType: 'node'; id: string; sectionKey: string; node: GitFileTreeNode }

const FILE_ROW_HEIGHT = 30
const VIRTUALIZE_THRESHOLD = 64

function statusLabel(file: GitChangedFile): string {
  if (file.conflict_status) return 'U'
  if (file.is_untracked) return '?'
  return file.staged_status?.slice(0, 1).toUpperCase() || file.unstaged_status?.slice(0, 1).toUpperCase() || 'M'
}

function buildGroups(files: GitChangedFile[]): FileGroup[] {
  const conflicts = files.filter((file) => Boolean(file.conflict_status))
  const staged = files.filter((file) => !file.conflict_status && Boolean(file.staged_status))
  const unstaged = files.filter((file) => !file.conflict_status && !file.is_untracked && Boolean(file.unstaged_status))
  const untracked = files.filter((file) => !file.conflict_status && file.is_untracked)
  const groups: FileGroup[] = [
    { key: 'conflicts', label: 'viewport.gitReview.conflicts', files: conflicts },
    { key: 'staged', label: 'viewport.gitReview.stagedChanges', files: staged },
    { key: 'changes', label: 'viewport.gitReview.changes', files: unstaged },
    { key: 'untracked', label: 'viewport.gitReview.untrackedFiles', files: untracked },
  ]
  return groups.filter((group) => group.files.length > 0)
}

function canStage(file: GitChangedFile): boolean {
  return Boolean(file.unstaged_status || file.is_untracked)
}

function canUnstage(file: GitChangedFile): boolean {
  return Boolean(file.staged_status)
}

function fileMatchesQuery(file: GitChangedFile, query: string): boolean {
  if (!query) return true
  const normalized = query.toLowerCase()
  return Boolean(
    file.path.toLowerCase().includes(normalized)
    || file.display_path.toLowerCase().includes(normalized)
    || file.old_path?.toLowerCase().includes(normalized)
  )
}

const ChangeDelta = memo(function ChangeDelta({ additions, deletions, muted = false }: ChangeDeltaProps) {
  const hasAdditions = typeof additions === 'number' && additions > 0
  const hasDeletions = typeof deletions === 'number' && deletions > 0
  if (!hasAdditions && !hasDeletions) return null
  return (
    <span className={clsx('inline-flex shrink-0 items-center gap-1 tabular-nums', muted ? 'text-[10px]' : 'text-[11px]')}>
      {hasAdditions ? <span className="git-diff-review__stat-add">+{additions.toLocaleString()}</span> : null}
      {hasDeletions ? <span className="git-diff-review__stat-remove">−{deletions.toLocaleString()}</span> : null}
    </span>
  )
})

const SectionHeaderRow = memo(function SectionHeaderRow({
  sectionKey,
  label,
  count,
  summary,
  collapsed,
  divided,
  onToggle,
}: SectionHeaderRowProps) {
  return (
    <button
      type="button"
      className={clsx(
        'git-diff-review__row git-diff-review__group-header flex w-full items-center justify-between gap-2 px-1.5 text-[11px] uppercase',
        divided && 'git-diff-review__group-header--divided'
      )}
      aria-expanded={!collapsed}
      onClick={() => onToggle(sectionKey)}
    >
      <span className="flex min-w-0 items-center gap-1.5">
        {collapsed ? <ChevronRight size={12} className="shrink-0" /> : <ChevronDown size={12} className="shrink-0" />}
        <Folder size={12} className="shrink-0" />
        <span className="truncate">{label}</span>
      </span>
      <span className="inline-flex shrink-0 items-center gap-2">
        {summary.known ? <ChangeDelta additions={summary.additions} deletions={summary.deletions} muted /> : null}
        <span className="git-diff-review__group-count">{count}</span>
      </span>
    </button>
  )
})

const TreeDirectoryRow = memo(function TreeDirectoryRow({
  node,
  groupKey,
  collapsed,
  onToggle,
}: TreeDirectoryRowProps) {
  const { t } = useTranslation()
  return (
    <button
      type="button"
      className="git-diff-review__row git-diff-review__row--dir flex w-full min-w-0 items-center gap-1.5 pr-2 text-left text-[11px]"
      style={{ paddingLeft: `${10 + node.depth * 12}px` }}
      aria-expanded={!collapsed}
      onClick={() => onToggle(groupKey, node.path)}
      title={t(node.fileCount === 1 ? 'viewport.gitReview.directoryFile' : 'viewport.gitReview.directoryFiles', { path: node.path, count: node.fileCount })}
    >
      {collapsed ? <ChevronRight size={12} className="shrink-0" /> : <ChevronDown size={12} className="shrink-0" />}
      <Folder size={12} className="shrink-0" />
      <span className="min-w-0 flex-1 truncate font-medium">{node.name}</span>
      <span className="shrink-0 text-[10px] tabular-nums">{node.fileCount}</span>
      <ChangeDelta additions={node.additions} deletions={node.deletions} muted />
    </button>
  )
})

const TreeFileRow = memo(function TreeFileRow({
  node,
  selected,
  operation,
  onSelectFile,
  onStageFile,
  onUnstageFile,
}: TreeFileRowProps) {
  const { t } = useTranslation()
  const file = node.file
  const displayPath = file?.display_path || file?.path || node.path
  const iconSource = useMemo(() => resolveFileIconSourceFromPath(displayPath), [displayPath])
  const iconMarkup = useMemo(() => ({ __html: iconSource.svg }), [iconSource.svg])

  if (!file) return null

  const disabled = operation?.status === 'running'
  const fileName = node.name || basenameFromPathLike(displayPath)
  const oldFileName = file.old_path ? basenameFromPathLike(file.old_path) : null
  const status = statusLabel(file)
  return (
    <div
      className="git-diff-review__row git-diff-review__row--file group flex w-full min-w-0 items-center gap-2 pr-2 text-left text-xs"
      style={{ paddingLeft: `${10 + node.depth * 12}px` }}
      data-selected={selected || undefined}
    >
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-2 text-left"
        title={displayPath}
        onClick={() => onSelectFile(file)}
      >
        <span
          className="git-changed-file-icon inline-flex h-4 w-4 shrink-0 items-center justify-center"
          title={`${status} · ${iconSource.iconId}`}
          data-file-reference-icon={iconSource.iconId}
        >
          <span
            aria-hidden="true"
            className={`${FILE_REFERENCE_ICON_CLASSNAME} git-changed-file-icon__svg inline-block h-4 w-4 [&>svg]:block [&>svg]:h-full [&>svg]:w-full`}
            dangerouslySetInnerHTML={iconMarkup}
          />
          <span className="sr-only">{status}</span>
        </span>
        <span className="min-w-0 flex-1 truncate font-medium">{fileName}</span>
        {oldFileName ? (
          <span className="shrink-0 truncate text-[10px]" title={file.old_path || undefined}>← {oldFileName}</span>
        ) : null}
      </button>
      <ChangeDelta additions={file.additions} deletions={file.deletions} />
      {file.is_binary || file.conflict_status ? (
        <span className="shrink-0" title={file.conflict_status ? t('viewport.gitReview.conflict') : t('viewport.gitReview.binary')}>
          {file.conflict_status ? <AlertTriangle size={13} className="text-red-300" /> : <FileWarning size={13} />}
        </span>
      ) : null}
      <span className="hidden shrink-0 items-center gap-1 group-hover:flex group-focus-within:flex">
        {canStage(file) ? (
          <button
            type="button"
            aria-label={t('viewport.gitReview.stageNamed', { path: file.display_path || file.path })}
            title={t('viewport.gitReview.stageFile')}
            className="git-diff-review__row-action h-5 w-5"
            disabled={disabled}
            onClick={() => onStageFile(file)}
          >
            <Plus size={12} />
          </button>
        ) : null}
        {canUnstage(file) ? (
          <button
            type="button"
            aria-label={t('viewport.gitReview.unstageNamed', { path: file.display_path || file.path })}
            title={t('viewport.gitReview.unstageFile')}
            className="git-diff-review__row-action h-5 w-5"
            disabled={disabled}
            onClick={() => onUnstageFile(file)}
          >
            <Minus size={12} />
          </button>
        ) : null}
      </span>
    </div>
  )
})

function isHiddenByCollapsedDirectory(node: GitFileTreeNode, groupKey: string, collapsedDirectories: Record<string, boolean>): boolean {
  if (node.kind === 'directory') {
    return node.path.split('/').slice(0, -1).some((_, index, parts) => {
      const parent = parts.slice(0, index + 1).join('/')
      return Boolean(collapsedDirectories[`${groupKey}:${parent}`])
    })
  }
  const parts = node.path.split('/').slice(0, -1)
  return parts.some((_, index) => {
    const parent = parts.slice(0, index + 1).join('/')
    return Boolean(collapsedDirectories[`${groupKey}:${parent}`])
  })
}

export const GitChangedFileTree = memo(function GitChangedFileTree({
  files,
  selectedPath,
  operationByPath,
  onSelectFile,
  onStageFile,
  onUnstageFile,
}: GitChangedFileTreeProps) {
  const { t } = useTranslation()
  const [query, setQuery] = useState('')
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({})
  const [collapsedDirectories, setCollapsedDirectories] = useState<Record<string, boolean>>({})
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const trimmedQuery = query.trim()
  const filteredFiles = useMemo(
    () => files.filter((file) => fileMatchesQuery(file, trimmedQuery)),
    [files, trimmedQuery]
  )
  const groups = useMemo(() => buildGroups(filteredFiles), [filteredFiles])
  const sections = useMemo<FileTreeSection[]>(
    () => groups.map((group) => ({
      ...group,
      summary: summarizeChangedFiles(group.files),
      nodes: flattenChangedFileTree(group.files),
    })),
    [groups]
  )
  const visibleSections = useMemo(
    () => sections.map((section) => ({
      ...section,
      nodes: section.nodes.filter((node) => !isHiddenByCollapsedDirectory(node, section.key, collapsedDirectories)),
    })),
    [collapsedDirectories, sections]
  )
  const flatRows = useMemo<FlatRow[]>(() => {
    const rows: FlatRow[] = []
    visibleSections.forEach((section) => {
      const collapsed = Boolean(collapsedGroups[section.key])
      rows.push({ rowType: 'section', id: `section:${section.key}`, section, collapsed, divided: rows.length > 0 })
      if (collapsed) return
      section.nodes.forEach((node) => {
        rows.push({
          rowType: 'node',
          id: node.kind === 'directory' ? `dir:${section.key}:${node.path}` : node.id,
          sectionKey: section.key,
          node,
        })
      })
    })
    return rows
  }, [collapsedGroups, visibleSections])
  const summary = useMemo(() => summarizeChangedFiles(files), [files])

  const handleQueryChange = useCallback((event: ChangeEvent<HTMLInputElement>) => {
    setQuery(event.target.value)
  }, [])

  const toggleGroup = useCallback((groupKey: string) => {
    setCollapsedGroups((prev) => ({ ...prev, [groupKey]: !prev[groupKey] }))
  }, [])

  const toggleDirectory = useCallback<DirectoryToggleHandler>((groupKey, path) => {
    const directoryKey = `${groupKey}:${path}`
    setCollapsedDirectories((prev) => ({ ...prev, [directoryKey]: !prev[directoryKey] }))
  }, [])

  const renderRow = useCallback((row: FlatRow) => {
    if (row.rowType === 'section') {
      const { section } = row
      return (
        <SectionHeaderRow
          key={row.id}
          sectionKey={section.key}
          label={t(section.label)}
          count={section.files.length}
          summary={section.summary}
          collapsed={row.collapsed}
          divided={row.divided}
          onToggle={toggleGroup}
        />
      )
    }
    const { node, sectionKey } = row
    if (node.kind === 'directory') {
      const directoryKey = `${sectionKey}:${node.path}`
      return (
        <TreeDirectoryRow
          key={row.id}
          node={node}
          groupKey={sectionKey}
          collapsed={Boolean(collapsedDirectories[directoryKey])}
          onToggle={toggleDirectory}
        />
      )
    }
    return (
      <TreeFileRow
        key={row.id}
        node={node}
        selected={Boolean(node.file && selectedPath === node.file.path)}
        operation={node.file ? operationByPath[node.file.path] : undefined}
        onSelectFile={onSelectFile}
        onStageFile={onStageFile}
        onUnstageFile={onUnstageFile}
      />
    )
  }, [collapsedDirectories, onSelectFile, onStageFile, onUnstageFile, operationByPath, selectedPath, toggleDirectory, toggleGroup, t])

  if (files.length === 0) {
    return (
      <div className="flex h-full items-center justify-center p-4 text-center text-sm text-ide-muted">
        {t('viewport.gitReview.emptyFiles')}
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="git-diff-review__list-head p-2">
        <div className="mb-2 flex items-center justify-between gap-2 px-1 text-[11px] text-ide-muted">
          <span className="truncate font-medium">{t('viewport.gitReview.changedFiles')}</span>
          {summary.known ? <ChangeDelta additions={summary.additions} deletions={summary.deletions} /> : null}
        </div>
        <div className="git-diff-review__search px-2 py-1.5 text-xs text-ide-muted">
          <Search size={13} className="shrink-0" />
          <input
            value={query}
            onChange={handleQueryChange}
            placeholder={t('viewport.gitReview.filterFiles')}
            aria-label={t('viewport.gitReview.filterChangedFiles')}
            className="min-w-0 flex-1 bg-transparent text-ide-text placeholder:text-ide-muted focus:outline-none"
          />
        </div>
      </div>
      <div ref={scrollRef} className="git-diff-review__scroll min-h-0 flex-1 overflow-auto px-2 py-2">
        {flatRows.length === 0 ? (
          <div className="flex h-full items-center justify-center p-4 text-center text-xs text-ide-muted">
            {t('viewport.gitReview.noMatchingFiles', { query })}
          </div>
        ) : (
          <VirtualizedList
            items={flatRows}
            itemHeight={FILE_ROW_HEIGHT}
            overscan={10}
            threshold={VIRTUALIZE_THRESHOLD}
            scrollContainerRef={scrollRef}
            renderItem={renderRow}
          />
        )}
      </div>
    </div>
  )
})

export default GitChangedFileTree
