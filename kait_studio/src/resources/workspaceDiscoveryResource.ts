import type { FileEntry } from '../api/client'
import apiClient from '../api/client'
import { createCachedResource } from './createCachedResource'

const workspaceDrivesResource = createCachedResource<FileEntry[]>({
  name: 'workspace-drives',
  ttlMs: 30_000,
  load: async () => {
    const data = await apiClient.listWorkspaceDrives()
    return Array.isArray(data) ? data : []
  },
})

export function loadWorkspaceDrivesCached(options?: { force?: boolean; ttlMs?: number }): Promise<FileEntry[]> {
  return workspaceDrivesResource.load(options)
}
