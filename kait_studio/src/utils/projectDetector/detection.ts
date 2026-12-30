import {
  CODE_EXTENSIONS,
  IMAGE_EXTENSIONS,
  MEDIA_EXTENSIONS,
  UNSUPPORTED_EXTENSIONS,
} from './constants'
import { buildProjectConfig, extractProjectName, getExtension } from './helpers'
import type { DetectedProject, DropAnalysis, ProjectConfig, ProjectFile, ProjectType } from './types'

type SingleFileType =
  | 'single-html'
  | 'single-markdown'
  | 'single-svg'
  | 'single-image'
  | 'single-media'
  | 'single-code'

interface MultiFileSignals {
  hasPackageJson: boolean
  hasViteConfig: boolean
  hasIndexHtml: boolean
  hasTsConfig: boolean
  hasJsx: boolean
  hasCode: boolean
}

interface MultiFileContext {
  files: ProjectFile[]
  actualFiles: ProjectFile[]
  name: string
  indexHtmlPath: string | null
  signals: MultiFileSignals
}

interface ProjectDescriptor {
  type: Exclude<ProjectType, 'unsupported'>
  isPreviewable: boolean
  description: string
  config: ProjectConfig
  entryPoint: string | null
  files: ProjectFile[]
  name: string
}

function toSupportedAnalysis(descriptor: ProjectDescriptor): DropAnalysis {
  const project: DetectedProject = {
    type: descriptor.type,
    name: descriptor.name,
    entryPoint: descriptor.entryPoint,
    files: descriptor.files,
    config: descriptor.config,
    isPreviewable: descriptor.isPreviewable,
    description: descriptor.description,
  }

  return { isSupported: true, project }
}

function toUnsupportedAnalysis(error: string): DropAnalysis {
  return {
    isSupported: false,
    project: null,
    error,
  }
}

function hasSuffix(fileName: string, suffixes: string[]): boolean {
  return suffixes.some((suffix) => fileName.toLowerCase().endsWith(suffix))
}

function buildSingleFileDescriptor(
  type: SingleFileType,
  name: string,
  file: ProjectFile,
  allFiles: ProjectFile[],
): ProjectDescriptor {
  const isHtml = type === 'single-html'
  return {
    type,
    name,
    entryPoint: file.relativePath,
    files: allFiles,
    config: buildProjectConfig({ hasIndexHtml: isHtml }),
    isPreviewable: type !== 'single-code',
    description: getSingleFileDescription(type),
  }
}

function getSingleFileDescription(type: SingleFileType): string {
  const descriptionMap: Record<SingleFileType, string> = {
    'single-html': 'HTML file - can be previewed directly',
    'single-markdown': 'Markdown file - can be rendered to HTML',
    'single-svg': 'SVG file - can be rendered directly',
    'single-image': 'Image file',
    'single-media': 'Media file',
    'single-code': 'Code file - can be viewed in editor',
  }
  return descriptionMap[type]
}

function resolveSingleFileType(ext: string): SingleFileType | null {
  if (ext === '.html' || ext === '.htm') return 'single-html'
  if (ext === '.md' || ext === '.markdown') return 'single-markdown'
  if (ext === '.svg') return 'single-svg'
  if (IMAGE_EXTENSIONS.has(ext)) return 'single-image'
  if (MEDIA_EXTENSIONS.has(ext)) return 'single-media'
  if (CODE_EXTENSIONS.has(ext)) return 'single-code'
  return null
}

function detectSingleFile(file: ProjectFile, allFiles: ProjectFile[]): DropAnalysis {
  const ext = getExtension(file.name)
  if (UNSUPPORTED_EXTENSIONS.has(ext)) {
    return toUnsupportedAnalysis(`Unsupported file type: ${ext}`)
  }

  const name = extractProjectName(allFiles)
  const resolvedType = resolveSingleFileType(ext)
  if (resolvedType) {
    return toSupportedAnalysis(buildSingleFileDescriptor(resolvedType, name, file, allFiles))
  }

  return toSupportedAnalysis({
    type: 'single-code',
    name,
    entryPoint: file.relativePath,
    files: allFiles,
    config: buildProjectConfig(),
    isPreviewable: false,
    description: 'File - can be viewed as text',
  })
}

function buildMultiFileSignals(files: ProjectFile[], actualFiles: ProjectFile[]): MultiFileSignals {
  const fileNames = new Set(files.map((file) => file.name.toLowerCase()))

  return {
    hasPackageJson: fileNames.has('package.json'),
    hasViteConfig: files.some((file) => file.name.toLowerCase().startsWith('vite.config')),
    hasIndexHtml: fileNames.has('index.html'),
    hasTsConfig: fileNames.has('tsconfig.json'),
    hasJsx: actualFiles.some((file) => hasSuffix(file.name, ['.jsx', '.tsx'])),
    hasCode: actualFiles.some((file) => CODE_EXTENSIONS.has(getExtension(file.name))),
  }
}

function buildMultiFileContext(files: ProjectFile[]): MultiFileContext {
  const actualFiles = files.filter((file) => !file.isDirectory)
  const indexHtmlPath = files.find((file) => file.name.toLowerCase() === 'index.html')?.relativePath || null

  return {
    files,
    actualFiles,
    name: extractProjectName(files),
    indexHtmlPath,
    signals: buildMultiFileSignals(files, actualFiles),
  }
}

function detectReactVite(context: MultiFileContext): DropAnalysis | null {
  const { signals } = context
  if (!signals.hasPackageJson || !signals.hasViteConfig || !signals.hasJsx) {
    return null
  }

  return toSupportedAnalysis({
    type: 'react-vite',
    name: context.name,
    entryPoint: context.indexHtmlPath,
    files: context.files,
    config: buildProjectConfig({
      hasPackageJson: true,
      hasViteConfig: true,
      hasIndexHtml: signals.hasIndexHtml,
      hasTsConfig: signals.hasTsConfig,
      framework: 'React + Vite',
    }),
    isPreviewable: true,
    description: 'React + Vite project - can be previewed with sandbox',
  })
}

function detectReactProject(context: MultiFileContext): DropAnalysis | null {
  const { signals } = context
  if (!signals.hasPackageJson || !signals.hasJsx || !signals.hasIndexHtml) {
    return null
  }

  return toSupportedAnalysis({
    type: 'react-cra',
    name: context.name,
    entryPoint: context.indexHtmlPath,
    files: context.files,
    config: buildProjectConfig({
      hasPackageJson: true,
      hasViteConfig: signals.hasViteConfig,
      hasIndexHtml: true,
      hasTsConfig: signals.hasTsConfig,
      framework: 'React',
    }),
    isPreviewable: true,
    description: 'React project - can be previewed with sandbox',
  })
}

function detectIndexHtmlProject(context: MultiFileContext): DropAnalysis | null {
  if (!context.signals.hasIndexHtml) {
    return null
  }

  return toSupportedAnalysis({
    type: 'html',
    name: context.name,
    entryPoint: context.indexHtmlPath,
    files: context.files,
    config: buildProjectConfig({
      hasPackageJson: context.signals.hasPackageJson,
      hasViteConfig: context.signals.hasViteConfig,
      hasIndexHtml: true,
      hasTsConfig: context.signals.hasTsConfig,
    }),
    isPreviewable: true,
    description: 'HTML project - can be previewed directly',
  })
}

function detectAnyHtmlProject(context: MultiFileContext): DropAnalysis | null {
  const firstHtml = context.actualFiles.find((file) => hasSuffix(file.name, ['.html', '.htm']))
  if (!firstHtml) {
    return null
  }

  return toSupportedAnalysis({
    type: 'html',
    name: context.name,
    entryPoint: firstHtml.relativePath,
    files: context.files,
    config: buildProjectConfig({
      hasPackageJson: context.signals.hasPackageJson,
      hasViteConfig: context.signals.hasViteConfig,
      hasIndexHtml: false,
      hasTsConfig: context.signals.hasTsConfig,
    }),
    isPreviewable: true,
    description: 'HTML files found - can be previewed',
  })
}

function detectCodeProject(context: MultiFileContext): DropAnalysis | null {
  if (!context.signals.hasCode) {
    return null
  }

  return toSupportedAnalysis({
    type: 'single-code',
    name: context.name,
    entryPoint: context.actualFiles[0]?.relativePath || null,
    files: context.files,
    config: buildProjectConfig({
      hasPackageJson: context.signals.hasPackageJson,
      hasViteConfig: context.signals.hasViteConfig,
      hasIndexHtml: context.signals.hasIndexHtml,
      hasTsConfig: context.signals.hasTsConfig,
    }),
    isPreviewable: false,
    description: 'Code files - can be viewed in editor',
  })
}

function detectMultiFileProject(files: ProjectFile[]): DropAnalysis {
  const context = buildMultiFileContext(files)
  const detectors = [
    detectReactVite,
    detectReactProject,
    detectIndexHtmlProject,
    detectAnyHtmlProject,
    detectCodeProject,
  ]

  for (const detector of detectors) {
    const result = detector(context)
    if (result) return result
  }

  return toUnsupportedAnalysis('No previewable files found in project')
}

export function detectProjectType(files: ProjectFile[]): DropAnalysis {
  const actualFiles = files.filter((file) => !file.isDirectory)

  if (actualFiles.length === 0) {
    return toUnsupportedAnalysis('No valid files found')
  }

  if (actualFiles.length === 1) {
    return detectSingleFile(actualFiles[0], files)
  }

  return detectMultiFileProject(files)
}
