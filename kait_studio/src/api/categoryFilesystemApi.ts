import type { FilesystemConfigContract } from '../components/connectors/shared/filesystemConfigContract'

export type ProjectShellExecution = 'isolated' | 'local_workspace'

export type ProjectShellNetwork = 'none' | 'bridge'
export type CategoryProjectConfig = FilesystemConfigContract & { shell_execution?: ProjectShellExecution; shell_network?: ProjectShellNetwork }

export interface CategoryFilesystemScope {
  shell_execution?: ProjectShellExecution
  inherited_shell_execution?: ProjectShellExecution
  shell_network?: ProjectShellNetwork
  inherited_shell_network?: ProjectShellNetwork
  category: string
  independent: boolean
  source_category: string | null

  /** Kernel contract addition; absent only on pre-activation compatibility responses. */
  inherited_source_category?: string | null
  config: CategoryProjectConfig | null
  effective_config: FilesystemConfigContract
  inherited_config: FilesystemConfigContract
  working_directory: string | null
}
export interface CategoryFilesystemUpdate {
  independent: boolean
  config: CategoryProjectConfig | null
}

export function createCategoryFilesystemApi(fetchWithAuth: (url: string, init?: RequestInit) => Promise<Response>) {
  const route = (category: string) => `/api/intelligence-taxonomy/categories/filesystem-scope?${new URLSearchParams({ category })}`
  const read = async <T>(response: Response): Promise<T> => {
    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null)
      const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : null
      throw new Error(typeof detail === 'string' ? detail : `HTTP ${response.status}`)
    }
    return response.json() as Promise<T>
  }
  return {
    async moveCategoryFilesystemSubtree(oldCategory: string, newCategory: string): Promise<{ success: boolean; affected_count: number }> {
      return read(await fetchWithAuth('/api/intelligence-taxonomy/categories/move', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ old_category: oldCategory, new_category: newCategory }),
      }))
    },
    async getCategoryFilesystemScope(category: string): Promise<CategoryFilesystemScope> {
      return read(await fetchWithAuth(route(category)))
    },
    async saveCategoryFilesystemScope(category: string, update: CategoryFilesystemUpdate): Promise<CategoryFilesystemScope> {
      return read(await fetchWithAuth(route(category), { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(update) }))
    },
  }
}
export type CategoryFilesystemApi = ReturnType<typeof createCategoryFilesystemApi>
