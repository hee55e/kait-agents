import {
  useCallback,
  useEffect,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from 'react'

import apiClient from '../../api/client'
import type { CopyMoveResult } from '../../api/uiRuntime.contract'
import type { ClipboardState, CreatingItemState } from './fileExplorerContracts'
import { findItemByPath, type FileItem } from './fileExplorerTree'

interface UseFileExplorerCrudParams {
  containerRef: RefObject<HTMLDivElement | null>
  files: FileItem[]
  selectedPath: string | null
  setSelectedPath: Dispatch<SetStateAction<string | null>>
  resolveDirectoryActionTargetPath: (requestedPath?: string | null) => string
  revealDirectoryTarget: (directoryPath: string) => Promise<void>
}

interface UseFileExplorerCrudResult {
  clipboard: ClipboardState | null
  creatingItem: CreatingItemState | null
  renamingPath: string | null
  setRenamingPath: Dispatch<SetStateAction<string | null>>
  setCreatingItem: Dispatch<SetStateAction<CreatingItemState | null>>
  handleDelete: (path: string) => Promise<void>
  handlePaste: (destPath?: string | null) => Promise<void>
  handleMoveItem: (sourcePath: string, targetDirectoryPath: string) => Promise<CopyMoveResult | null>
  handleNewFile: (parentPath?: string | null) => void
  handleNewFolder: (parentPath?: string | null) => void
  handleCreateSubmit: (name: string) => Promise<void>
  handleRenameSubmit: (path: string, newName: string) => Promise<void>
  handleRenameCancel: () => void
  handleCopy: (path: string) => void
  handleCut: (path: string) => void
}

export default function useFileExplorerCrud({
  containerRef,
  files,
  selectedPath,
  setSelectedPath,
  resolveDirectoryActionTargetPath,
  revealDirectoryTarget,
}: UseFileExplorerCrudParams): UseFileExplorerCrudResult {
  const [clipboard, setClipboard] = useState<ClipboardState | null>(null)
  const [creatingItem, setCreatingItem] = useState<CreatingItemState | null>(null)
  const [renamingPath, setRenamingPath] = useState<string | null>(null)

  const handleDelete = useCallback(async (path: string) => {
    const item = findItemByPath(files, path)
    const itemName = item?.name || path.split(/[/\\]/).pop()
    const isFolder = item?.is_directory

    if (!confirm(`Delete ${isFolder ? 'folder' : 'file'} "${itemName}"?`)) return

    try {
      await apiClient.deleteItem(path)
      setSelectedPath(null)
    } catch (err: unknown) {
      console.error('Failed to delete:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      alert(errorObj.response?.data?.detail || errorObj.message || 'Failed to delete')
    }
  }, [files, setSelectedPath])

  const handlePaste = useCallback(async (destPath?: string | null) => {
    if (!clipboard) return

    const targetDirectoryPath = resolveDirectoryActionTargetPath(destPath)

    try {
      await apiClient.copyOrMoveItem(clipboard.path, targetDirectoryPath, clipboard.isCut)
      await revealDirectoryTarget(targetDirectoryPath)
      if (clipboard.isCut) {
        setClipboard(null)
      }
    } catch (err: unknown) {
      console.error('Failed to paste:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      alert(errorObj.response?.data?.detail || errorObj.message || 'Failed to paste')
    }
  }, [clipboard, resolveDirectoryActionTargetPath, revealDirectoryTarget])

  const handleMoveItem = useCallback(async (sourcePath: string, targetDirectoryPath: string): Promise<CopyMoveResult | null> => {
    try {
      const result = await apiClient.copyOrMoveItem(sourcePath, targetDirectoryPath, true)
      await revealDirectoryTarget(targetDirectoryPath)
      setClipboard((prev) => (
        prev?.isCut && prev.path === sourcePath
          ? null
          : prev
      ))
      return result
    } catch (err: unknown) {
      console.error('Failed to move item:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      alert(errorObj.response?.data?.detail || errorObj.message || 'Failed to move item')
      return null
    }
  }, [revealDirectoryTarget])

  useEffect(() => {
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (!selectedPath) return
      if ((document.activeElement as HTMLElement)?.tagName === 'INPUT') return

      if (event.key === 'F2') {
        event.preventDefault()
        setRenamingPath(selectedPath)
      } else if (event.key === 'Delete') {
        event.preventDefault()
        void handleDelete(selectedPath)
      } else if (event.key === 'c' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault()
        setClipboard({ path: selectedPath, isCut: false })
      } else if (event.key === 'x' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault()
        setClipboard({ path: selectedPath, isCut: true })
      } else if (event.key === 'v' && (event.ctrlKey || event.metaKey) && clipboard) {
        event.preventDefault()
        void handlePaste()
      }
    }

    const container = containerRef.current
    container?.addEventListener('keydown', handleKeyDown)
    return () => container?.removeEventListener('keydown', handleKeyDown)
  }, [selectedPath, clipboard, handleDelete, handlePaste, containerRef])

  const beginCreateItem = useCallback((
    type: CreatingItemState['type'],
    parentPath?: string | null,
  ) => {
    const targetDirectoryPath = resolveDirectoryActionTargetPath(parentPath)
    setRenamingPath(null)
    setCreatingItem({ type, parentPath: targetDirectoryPath })
    void revealDirectoryTarget(targetDirectoryPath)
  }, [resolveDirectoryActionTargetPath, revealDirectoryTarget])

  const handleNewFile = useCallback((parentPath?: string | null) => {
    beginCreateItem('file', parentPath)
  }, [beginCreateItem])

  const handleNewFolder = useCallback((parentPath?: string | null) => {
    beginCreateItem('folder', parentPath)
  }, [beginCreateItem])

  const handleCreateSubmit = useCallback(async (name: string) => {
    if (!creatingItem) return

    try {
      if (creatingItem.type === 'file') {
        await apiClient.createFile(creatingItem.parentPath, name)
      } else {
        await apiClient.createFolder(creatingItem.parentPath, name)
      }
      await revealDirectoryTarget(creatingItem.parentPath)
    } catch (err: unknown) {
      console.error('Failed to create item:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      alert(errorObj.response?.data?.detail || errorObj.message || 'Failed to create item')
    } finally {
      setCreatingItem(null)
    }
  }, [creatingItem, revealDirectoryTarget])

  const handleRenameSubmit = useCallback(async (path: string, newName: string) => {
    try {
      await apiClient.renameItem(path, newName)
    } catch (err: unknown) {
      console.error('Failed to rename:', err)
      const errorObj = err as { response?: { data?: { detail?: string } }; message?: string }
      alert(errorObj.response?.data?.detail || errorObj.message || 'Failed to rename')
    } finally {
      setRenamingPath(null)
    }
  }, [])

  const handleRenameCancel = useCallback(() => {
    setRenamingPath(null)
  }, [])

  const handleCopy = useCallback((path: string) => {
    setClipboard({ path, isCut: false })
  }, [])

  const handleCut = useCallback((path: string) => {
    setClipboard({ path, isCut: true })
  }, [])

  return {
    clipboard,
    creatingItem,
    renamingPath,
    setRenamingPath,
    setCreatingItem,
    handleDelete,
    handlePaste,
    handleMoveItem,
    handleNewFile,
    handleNewFolder,
    handleCreateSubmit,
    handleRenameSubmit,
    handleRenameCancel,
    handleCopy,
    handleCut,
  }
}
