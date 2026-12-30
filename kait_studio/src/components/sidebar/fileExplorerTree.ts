import type { DirectoryListing, FileEntry } from '../../api/uiRuntime.contract'
import {
  isSameOrDescendantFileBrowserPath,
  normalizeFileBrowserPath,
} from '../../utils/fileBrowserPath'

export interface FileItem {
  name: string
  path: string
  is_directory: boolean
  size?: number
  children?: FileItem[]
}

export interface DriveInfo {
  name?: string
  path: string
}

export interface PaginationState {
  offset: number
  limit: number
  total_items: number
  has_more: boolean
  page?: number
  total_pages?: number
}

export interface FileTreeItemRow {
  kind: 'item'
  key: string
  item: FileItem
  depth: number
  normalizedPath: string
}

export interface FileTreeLoadMoreRow {
  kind: 'load_more'
  key: string
  parentPath: string
  depth: number
  normalizedPath: string
  childCount: number
  totalItems: number
  isLoading: boolean
}

export interface FileTreeCreateRow {
  kind: 'create'
  key: string
  parentPath: string
  depth: number
  normalizedPath: string
  itemType: 'file' | 'folder'
}

export type FileTreeRow = FileTreeItemRow | FileTreeLoadMoreRow | FileTreeCreateRow

function hasSameItemMetadata(left: FileItem, right: FileItem): boolean {
  return (
    left.name === right.name &&
    left.path === right.path &&
    left.is_directory === right.is_directory &&
    left.size === right.size
  )
}

function mergeItemWithExistingChildren(previous: FileItem | undefined, incoming: FileItem): FileItem {
  if (!previous) {
    return incoming
  }

  if (!incoming.is_directory) {
    return hasSameItemMetadata(previous, incoming) && previous.children === undefined
      ? previous
      : incoming
  }

  const previousChildren = previous.children
  if (!previousChildren?.length) {
    return hasSameItemMetadata(previous, incoming) ? previous : incoming
  }

  if (hasSameItemMetadata(previous, incoming) && previous.children === previousChildren) {
    return previous
  }

  return {
    ...incoming,
    children: previousChildren,
  }
}

function appendUniqueItems(existingItems: FileItem[], incomingItems: FileItem[]): FileItem[] {
  const indexByPath = new Map(existingItems.map((item, index) => [normalizePath(item.path), index]))
  const nextItems = existingItems.slice()
  let changed = false

  for (const item of incomingItems) {
    const normalizedPath = normalizePath(item.path)
    const existingIndex = indexByPath.get(normalizedPath)
    if (existingIndex === undefined) {
      nextItems.push(item)
      changed = true
      continue
    }

    if (nextItems[existingIndex] !== item) {
      nextItems[existingIndex] = item
      changed = true
    }
  }

  return changed ? nextItems : existingItems
}

/**
 * Normalize path separators for comparison.
 * Preserves root markers while making directory keys stable across platforms.
 */
export function normalizePath(path: string): string {
  return normalizeFileBrowserPath(path)
}

export function isSameOrDescendantPath(candidatePath: string, basePath: string): boolean {
  return isSameOrDescendantFileBrowserPath(candidatePath, basePath)
}

export function findItemByPath(items: FileItem[], targetPath: string): FileItem | null {
  const normalizedTargetPath = normalizePath(targetPath)

  for (const item of items) {
    if (normalizePath(item.path) === normalizedTargetPath) {
      return item
    }
    if (item.children?.length) {
      const found = findItemByPath(item.children, targetPath)
      if (found) return found
    }
  }

  return null
}

export function toFileItem(entry: FileEntry): FileItem {
  return {
    name: entry.name,
    path: entry.path,
    is_directory: Boolean(entry.is_dir),
    size: entry.size,
  }
}

export function buildFileItemsFromListing(data: DirectoryListing): FileItem[] {
  const rawItems = Array.isArray(data.items)
    ? data.items
    : [
      ...(data.directories || []),
      ...(data.files || []),
    ]

  return rawItems.map(toFileItem)
}

export function toPaginationState(data: DirectoryListing, fallbackCount: number): PaginationState {
  if (data.pagination) {
    return {
      offset: data.pagination.offset,
      limit: data.pagination.limit,
      total_items: typeof data.total_items === 'number' ? data.total_items : fallbackCount,
      has_more: data.pagination.has_more,
      page: data.pagination.page,
      total_pages: data.pagination.total_pages,
    }
  }

  return {
    offset: 0,
    limit: fallbackCount,
    total_items: typeof data.total_items === 'number' ? data.total_items : fallbackCount,
    has_more: false,
    page: 1,
    total_pages: 1,
  }
}

export function mergeItemsPreservingChildren(previousItems: FileItem[], incomingItems: FileItem[]): FileItem[] {
  if (!incomingItems.length) {
    return previousItems.length === 0 ? previousItems : incomingItems
  }

  if (!previousItems.length) {
    return incomingItems
  }

  const previousByPath = new Map(previousItems.map((item) => [normalizePath(item.path), item]))

  return incomingItems.map((item) => mergeItemWithExistingChildren(previousByPath.get(normalizePath(item.path)), item))
}

export function appendItemsPreservingChildren(previousItems: FileItem[], incomingItems: FileItem[]): FileItem[] {
  if (!incomingItems.length) {
    return previousItems
  }

  const mergedIncomingItems = mergeItemsPreservingChildren(previousItems, incomingItems)
  return appendUniqueItems(previousItems, mergedIncomingItems)
}

export function replaceChildrenAtPath(
  items: FileItem[],
  targetPath: string,
  incomingChildren: FileItem[],
  options: { append?: boolean } = {}
): FileItem[] {
  const normalizedTargetPath = normalizePath(targetPath)
  let changed = false

  const nextItems = items.map((item) => {
    if (normalizePath(item.path) === normalizedTargetPath) {
      const previousChildren = item.children || []
      const mergedChildren = mergeItemsPreservingChildren(previousChildren, incomingChildren)
      const nextChildren = options.append
        ? appendUniqueItems(previousChildren, mergedChildren)
        : mergedChildren

      if (previousChildren === nextChildren) {
        return item
      }

      changed = true
      return { ...item, children: nextChildren }
    }

    if (!item.children?.length) {
      return item
    }

    const nextChildren = replaceChildrenAtPath(item.children, targetPath, incomingChildren, options)
    if (nextChildren === item.children) {
      return item
    }

    changed = true
    return { ...item, children: nextChildren }
  })

  return changed ? nextItems : items
}

export function removeItemByPath(items: FileItem[], targetPath: string): FileItem[] {
  const normalizedTargetPath = normalizePath(targetPath)
  let changed = false

  const nextItems: FileItem[] = []
  for (const item of items) {
    if (normalizePath(item.path) === normalizedTargetPath) {
      changed = true
      continue
    }

    if (item.children?.length) {
      const nextChildren = removeItemByPath(item.children, targetPath)
      if (nextChildren !== item.children) {
        changed = true
        nextItems.push({ ...item, children: nextChildren })
        continue
      }
    }

    nextItems.push(item)
  }

  return changed ? nextItems : items
}

export function pruneExpandedFolders(
  expandedFolders: ReadonlySet<string>,
  targetPath: string
): Set<string> {
  const next = new Set<string>()
  let changed = false

  for (const folderPath of expandedFolders) {
    if (isSameOrDescendantPath(folderPath, targetPath)) {
      changed = true
      continue
    }
    next.add(folderPath)
  }

  return changed ? next : new Set(expandedFolders)
}

export function buildVisibleRows(
  items: FileItem[],
  expandedFolders: ReadonlySet<string>,
  paginationByPath: Record<string, PaginationState>,
  loadingMorePaths: ReadonlySet<string>,
  depth = 0
): FileTreeRow[] {
  const rows: FileTreeRow[] = []

  for (const item of items) {
    const normalizedPath = normalizePath(item.path)
    rows.push({
      kind: 'item',
      key: item.path,
      item,
      depth,
      normalizedPath,
    })

    if (!item.is_directory || !expandedFolders.has(normalizedPath)) {
      continue
    }

    if (item.children?.length) {
      rows.push(...buildVisibleRows(item.children, expandedFolders, paginationByPath, loadingMorePaths, depth + 1))
    }

    const pagination = paginationByPath[normalizedPath]
    if (pagination?.has_more) {
      rows.push({
        kind: 'load_more',
        key: `${item.path}::load-more`,
        parentPath: item.path,
        depth: depth + 1,
        normalizedPath,
        childCount: item.children?.length || 0,
        totalItems: pagination.total_items,
        isLoading: loadingMorePaths.has(normalizedPath),
      })
    }
  }

  return rows
}

export function insertCreateRow(
  visibleRows: FileTreeRow[],
  creatingItem: { parentPath: string; type: 'file' | 'folder' } | null,
  rootPath: string,
): FileTreeRow[] {
  if (!creatingItem) {
    return visibleRows
  }

  const normalizedParentPath = normalizePath(creatingItem.parentPath)
  const createRow: FileTreeCreateRow = {
    kind: 'create',
    key: `__create__:${creatingItem.type}:${normalizedParentPath}`,
    parentPath: creatingItem.parentPath,
    depth: 0,
    normalizedPath: normalizedParentPath,
    itemType: creatingItem.type,
  }

  if (normalizedParentPath === normalizePath(rootPath)) {
    return [createRow, ...visibleRows]
  }

  const parentRowIndex = visibleRows.findIndex((row) => (
    row.kind === 'item' && row.normalizedPath === normalizedParentPath
  ))

  if (parentRowIndex < 0) {
    return visibleRows
  }

  const parentRow = visibleRows[parentRowIndex]
  if (!parentRow || parentRow.kind !== 'item') {
    return visibleRows
  }

  createRow.depth = parentRow.depth + 1
  return [
    ...visibleRows.slice(0, parentRowIndex + 1),
    createRow,
    ...visibleRows.slice(parentRowIndex + 1),
  ]
}
