import { useCallback, useEffect, useState } from 'react'

import { loadFilesystemConfigFromConnectorEnv } from '../connectors/shared/filesystemConfigStore'
import { sanitizeFileBrowserRoots } from '../../utils/fileBrowserPath'
import type { FileExplorerScopeMode } from './fileExplorerContracts'

interface UseFileExplorerScopeModeResult {
  allowedRoots: string[]
  hasAllowedRoots: boolean
  isAllowedMode: boolean
  reloadScopeConfig: () => Promise<void>
  setAllowedMode: (enabled: boolean) => void
  scopeMode: FileExplorerScopeMode
}

export default function useFileExplorerScopeMode(): UseFileExplorerScopeModeResult {
  const [scopeMode, setScopeMode] = useState<FileExplorerScopeMode>('filesystem')
  const [allowedRoots, setAllowedRoots] = useState<string[]>([])

  const reloadScopeConfig = useCallback(async () => {
    try {
      const config = await loadFilesystemConfigFromConnectorEnv()
      const nextAllowedRoots = sanitizeFileBrowserRoots(config.allowed_paths)

      setAllowedRoots(nextAllowedRoots)
      setScopeMode((prev) => (
        nextAllowedRoots.length > 0 && prev === 'allowed'
          ? 'allowed'
          : 'filesystem'
      ))
    } catch (error) {
      console.error('Failed to load file explorer scope config:', error)
      setAllowedRoots([])
      setScopeMode('filesystem')
    }
  }, [])

  useEffect(() => {
    void reloadScopeConfig()
  }, [reloadScopeConfig])

  const hasAllowedRoots = allowedRoots.length > 0
  const isAllowedMode = scopeMode === 'allowed' && hasAllowedRoots

  const setAllowedMode = useCallback((enabled: boolean) => {
    setScopeMode(enabled && hasAllowedRoots ? 'allowed' : 'filesystem')
  }, [hasAllowedRoots])

  return {
    allowedRoots,
    hasAllowedRoots,
    isAllowedMode,
    reloadScopeConfig,
    setAllowedMode,
    scopeMode,
  }
}
