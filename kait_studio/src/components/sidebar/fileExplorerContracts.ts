import type { ElementType } from 'react'

import { resolveFileBrowserParentPath } from '../../utils/fileBrowserPath'
import {
  findItemByPath,
  type FileItem,
} from './fileExplorerTree'

export type FileExplorerScopeMode = 'filesystem' | 'allowed'

export interface ContextMenuState {
  x: number
  y: number
  item: FileItem | null
}

export interface ContextMenuItem {
  icon?: ElementType
  label?: string
  shortcut?: string
  onClick?: () => void
  disabled?: boolean
  danger?: boolean
  separator?: boolean
}

export interface ClipboardState {
  path: string
  isCut: boolean
}

export interface CreatingItemState {
  type: 'file' | 'folder'
  parentPath: string
}

export interface ResolveDirectoryActionTargetParams {
  files: FileItem[]
  rootPath: string
  selectedPath?: string | null
  requestedPath?: string | null
}

export interface DirectoryActionTarget {
  directoryPath: string
  source: 'requested-directory' | 'requested-file-parent' | 'selected-directory' | 'selected-file-parent' | 'root'
}

export function resolveDirectoryActionTarget({
  files,
  rootPath,
  selectedPath,
  requestedPath,
}: ResolveDirectoryActionTargetParams): DirectoryActionTarget {
  const candidatePath = requestedPath ?? selectedPath ?? null

  if (!candidatePath) {
    return {
      directoryPath: rootPath,
      source: 'root',
    }
  }

  const candidateItem = findItemByPath(files, candidatePath)
  if (candidateItem?.is_directory) {
    return {
      directoryPath: candidateItem.path,
      source: requestedPath != null ? 'requested-directory' : 'selected-directory',
    }
  }

  const parentPath = resolveFileBrowserParentPath(candidateItem?.path ?? candidatePath)
  if (parentPath) {
    return {
      directoryPath: parentPath,
      source: requestedPath != null ? 'requested-file-parent' : 'selected-file-parent',
    }
  }

  return {
    directoryPath: rootPath,
    source: 'root',
  }
}
