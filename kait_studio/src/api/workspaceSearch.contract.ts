export interface WorkspaceSearchOptions {
  maxDepth?: number
  caseSensitive?: boolean
  excludePatterns?: string[] | null
}

export interface WorkspaceSearchResult {
  success: boolean
  files: Array<{
    path: string
    name: string
    size: number
    modified: string
  }>
  total_found: number
  message: string
}
