import { useCallback, useMemo, useState, type Dispatch, type MouseEvent, type SetStateAction } from 'react'
import {
  ClipboardPaste,
  Copy,
  FilePlus,
  FolderPlus,
  Pencil,
  Trash2,
} from 'lucide-react'

import type {
  ClipboardState,
  ContextMenuItem,
  ContextMenuState,
} from './fileExplorerContracts'
import type { FileItem } from './fileExplorerTree'

interface UseFileExplorerContextMenuParams {
  clipboard: ClipboardState | null
  setSelectedPath: Dispatch<SetStateAction<string | null>>
  resolveDirectoryActionTargetPath: (requestedPath?: string | null) => string
  handleNewFile: (parentPath?: string | null) => void
  handleNewFolder: (parentPath?: string | null) => void
  handleCopy: (path: string) => void
  handleCut: (path: string) => void
  handlePaste: (destPath?: string | null) => Promise<void>
  handleDelete: (path: string) => Promise<void>
  setRenamingPath: Dispatch<SetStateAction<string | null>>
}

interface UseFileExplorerContextMenuResult {
  contextMenu: ContextMenuState | null
  contextMenuItems: ContextMenuItem[]
  handleContextMenu: (event: MouseEvent, item?: FileItem | null) => void
  handleBackgroundContextMenu: (event: MouseEvent<HTMLDivElement>) => void
  closeContextMenu: () => void
}

export default function useFileExplorerContextMenu({
  clipboard,
  setSelectedPath,
  resolveDirectoryActionTargetPath,
  handleNewFile,
  handleNewFolder,
  handleCopy,
  handleCut,
  handlePaste,
  handleDelete,
  setRenamingPath,
}: UseFileExplorerContextMenuParams): UseFileExplorerContextMenuResult {
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null)

  const handleContextMenu = useCallback((event: MouseEvent, item: FileItem | null = null) => {
    event.preventDefault()
    setContextMenu({
      x: event.clientX,
      y: event.clientY,
      item,
    })
  }, [])

  const handleBackgroundContextMenu = useCallback((event: MouseEvent<HTMLDivElement>) => {
    event.preventDefault()
    setSelectedPath(null)
    setContextMenu({
      x: event.clientX,
      y: event.clientY,
      item: null,
    })
  }, [setSelectedPath])

  const closeContextMenu = useCallback(() => {
    setContextMenu(null)
  }, [])

  const contextMenuItems = useMemo((): ContextMenuItem[] => {
    const item = contextMenu?.item
    const targetPath = resolveDirectoryActionTargetPath(item?.path ?? null)

    const items: ContextMenuItem[] = [
      {
        icon: FilePlus,
        label: 'New File',
        shortcut: '',
        onClick: () => handleNewFile(targetPath),
      },
      {
        icon: FolderPlus,
        label: 'New Folder',
        shortcut: '',
        onClick: () => handleNewFolder(targetPath),
      },
    ]

    if (item) {
      items.push(
        { separator: true },
        {
          icon: Copy,
          label: 'Copy',
          shortcut: 'Ctrl+C',
          onClick: () => handleCopy(item.path),
        },
        {
          icon: Copy,
          label: 'Cut',
          shortcut: 'Ctrl+X',
          onClick: () => handleCut(item.path),
        },
      )
    }

    if (clipboard) {
      items.push({
        icon: ClipboardPaste,
        label: 'Paste',
        shortcut: 'Ctrl+V',
        onClick: () => { void handlePaste(targetPath) },
      })
    }

    if (item) {
      items.push(
        { separator: true },
        {
          icon: Pencil,
          label: 'Rename',
          shortcut: 'F2',
          onClick: () => setRenamingPath(item.path),
        },
        {
          icon: Trash2,
          label: 'Delete',
          shortcut: 'Del',
          danger: true,
          onClick: () => { void handleDelete(item.path) },
        },
      )
    }

    return items
  }, [
    clipboard,
    contextMenu,
    handleCopy,
    handleCut,
    handleDelete,
    handleNewFile,
    handleNewFolder,
    handlePaste,
    resolveDirectoryActionTargetPath,
    setRenamingPath,
  ])

  return {
    contextMenu,
    contextMenuItems,
    handleContextMenu,
    handleBackgroundContextMenu,
    closeContextMenu,
  }
}
