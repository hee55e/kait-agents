import { IGNORED_PATTERNS } from './constants'
import type { ProjectConfig, ProjectFile } from './types'

export function getExtension(filename: string): string {
  const lastDot = filename.lastIndexOf('.')
  return lastDot > 0 ? filename.slice(lastDot).toLowerCase() : ''
}

export function shouldIgnore(path: string): boolean {
  return IGNORED_PATTERNS.some((pattern) =>
    path.includes(`/${pattern}/`) ||
    path.includes(`\\${pattern}\\`) ||
    path.endsWith(`/${pattern}`) ||
    path.endsWith(`\\${pattern}`),
  )
}

export function extractProjectName(files: ProjectFile[]): string {
  if (files.length === 0) return 'Unknown Project'

  if (files.length === 1 && !files[0].isDirectory) {
    const name = files[0].name
    const ext = getExtension(name)
    return ext ? name.slice(0, -ext.length) : name
  }

  const firstPath = files[0].relativePath
  const rootDir = firstPath.split(/[/\\]/)[0]
  return rootDir || 'Project'
}

export function buildProjectConfig(overrides: Partial<ProjectConfig> = {}): ProjectConfig {
  return {
    hasPackageJson: false,
    hasViteConfig: false,
    hasIndexHtml: false,
    hasTsConfig: false,
    ...overrides,
  }
}
