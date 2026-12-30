import type { ListDirectoryOptions } from '../api/uiRuntime.contract'
import type { ExportArchiveEntry } from './exportArchive'
import {
  ensureArchiveDirectoryPath,
  sanitizeArchiveSegment,
} from './exportArchive'

interface FileBrowserExportListResult {
  current_path?: string
  directories?: Array<{ name: string; path: string; is_dir?: boolean }>
  files?: Array<{ name: string; path: string; is_dir?: boolean }>
  items?: Array<{ name: string; path: string; is_dir?: boolean }>
}

interface FileBrowserReadResult {
  content?: string
}

export interface CollectFileBrowserExportEntriesOptions {
  selectedPaths: string[]
  listDirectory: (path: string | null, options?: ListDirectoryOptions) => Promise<FileBrowserExportListResult>
  readFileContent: (path: string) => Promise<FileBrowserReadResult>
}

function normalizeBrowserPath(value: string): string {
  return value.replace(/\\/g, '/').replace(/\/+/g, '/').replace(/\/$/, '')
}

function getPathSegments(value: string): string[] {
  const normalized = normalizeBrowserPath(value)
  return normalized.split('/').filter(Boolean)
}

function getPathBaseName(value: string): string {
  const segments = getPathSegments(value)
  return segments[segments.length - 1] || 'item'
}

function getRelativePath(sourcePath: string, rootPath: string): string {
  const normalizedSource = normalizeBrowserPath(sourcePath)
  const normalizedRoot = normalizeBrowserPath(rootPath)
  if (normalizedSource === normalizedRoot) {
    return sanitizeArchiveSegment(getPathBaseName(sourcePath))
  }

  const sourceSegments = getPathSegments(normalizedSource)
  const rootSegments = getPathSegments(normalizedRoot)
  const relativeSegments = sourceSegments.slice(rootSegments.length)

  if (relativeSegments.length === 0) {
    return sanitizeArchiveSegment(getPathBaseName(sourcePath))
  }

  return relativeSegments.map((segment) => sanitizeArchiveSegment(segment)).join('/')
}

function toDirectoryItems(listing: FileBrowserExportListResult): Array<{ name: string; path: string; is_dir: boolean }> {
  if (Array.isArray(listing.items) && listing.items.length > 0) {
    return listing.items.map((item) => ({
      name: item.name,
      path: item.path,
      is_dir: Boolean(item.is_dir),
    }))
  }

  return [
    ...(Array.isArray(listing.directories) ? listing.directories : []).map((item) => ({
      name: item.name,
      path: item.path,
      is_dir: true,
    })),
    ...(Array.isArray(listing.files) ? listing.files : []).map((item) => ({
      name: item.name,
      path: item.path,
      is_dir: Boolean(item.is_dir),
    })),
  ]
}

async function collectDirectoryEntries(
  rootPath: string,
  archiveRoot: string,
  listDirectory: CollectFileBrowserExportEntriesOptions['listDirectory'],
  readFileContent: CollectFileBrowserExportEntriesOptions['readFileContent'],
  accumulator: ExportArchiveEntry[],
): Promise<void> {
  const listing = await listDirectory(rootPath, {
    limit: 1000,
    offset: 0,
    sort_by: 'name',
    sort_order: 'asc',
    group_directories: true,
    include_size: true,
  })

  const archiveDirectory = ensureArchiveDirectoryPath(archiveRoot)
  if (archiveDirectory) {
    accumulator.push({ path: archiveDirectory, directory: true })
  }

  const items = toDirectoryItems(listing)
  for (const item of items) {
    const relativePath = getRelativePath(item.path, rootPath)
    const archivePath = relativePath ? `${archiveRoot}/${relativePath}` : archiveRoot
    if (item.is_dir) {
      await collectDirectoryEntries(item.path, archivePath, listDirectory, readFileContent, accumulator)
      continue
    }

    const file = await readFileContent(item.path)
    accumulator.push({
      path: archivePath,
      content: file.content ?? '',
    })
  }
}

export async function collectFileBrowserExportEntries({
  selectedPaths,
  listDirectory,
  readFileContent,
}: CollectFileBrowserExportEntriesOptions): Promise<ExportArchiveEntry[]> {
  const trimmedPaths = Array.from(new Set(
    selectedPaths
      .map((path) => (typeof path === 'string' ? path.trim() : ''))
      .filter(Boolean)
  ))

  const entries: ExportArchiveEntry[] = []

  for (const selectedPath of trimmedPaths) {
    const archiveRoot = sanitizeArchiveSegment(getPathBaseName(selectedPath))

    try {
      await collectDirectoryEntries(selectedPath, archiveRoot, listDirectory, readFileContent, entries)
      continue
    } catch {
      const file = await readFileContent(selectedPath)
      entries.push({
        path: archiveRoot,
        content: file.content ?? '',
      })
    }
  }

  return entries
}
