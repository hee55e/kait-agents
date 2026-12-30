export type ProjectType =
  | 'react-vite'
  | 'react-cra'
  | 'html'
  | 'single-html'
  | 'single-markdown'
  | 'single-svg'
  | 'single-code'
  | 'single-image'
  | 'single-media'
  | 'unsupported'

export interface ProjectFile {
  name: string
  path: string
  relativePath: string
  isDirectory: boolean
  size?: number
  content?: string
  file?: File
}

export interface DetectedProject {
  type: ProjectType
  name: string
  entryPoint: string | null
  files: ProjectFile[]
  config: ProjectConfig
  isPreviewable: boolean
  description: string
}

export interface ProjectConfig {
  hasPackageJson: boolean
  hasViteConfig: boolean
  hasIndexHtml: boolean
  hasTsConfig: boolean
  framework?: string
  dependencies?: string[]
}

export interface DropAnalysis {
  isSupported: boolean
  project: DetectedProject | null
  error?: string
}
