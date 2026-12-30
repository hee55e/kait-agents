type PreviewArtifactType = 'html' | 'svg' | 'mermaid' | 'react'
type PreviewMediaType = 'markdown' | 'text' | 'document'

export type FileViewportPrimaryAction =
  | {
      kind: 'preview'
      label: 'Preview'
      title: string
      target: 'app'
      viewportTitle: string
      viewportId: string
      appId: string
      artifactType: PreviewArtifactType
      language: string
    }
  | {
      kind: 'preview'
      label: 'Preview'
      title: string
      target: 'preview'
      viewportTitle: string
      mediaType: PreviewMediaType
    }
  | {
      kind: 'run'
      label: 'Run'
      title: string
      command: string
      cwd: string
      runtimeLabel: string
    }

interface ResolveFileViewportPrimaryActionInput {
  filePath: string
  fileName?: string | null
  content?: string | null
}

function getFileName(filePath: string): string {
  const separatorIndex = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'))
  return separatorIndex >= 0 ? filePath.slice(separatorIndex + 1) : filePath
}

function getFileExtension(fileName: string): string | null {
  const dotIndex = fileName.lastIndexOf('.')
  if (dotIndex < 0) return null
  const extension = fileName.slice(dotIndex + 1).trim().toLowerCase()
  return extension.length > 0 ? extension : null
}

function getDirectoryPath(filePath: string): string {
  const normalizedPath = filePath.replace(/[\\/]+$/, '')
  const separatorIndex = Math.max(normalizedPath.lastIndexOf('/'), normalizedPath.lastIndexOf('\\'))
  if (separatorIndex < 0) return '.'

  const directory = normalizedPath.slice(0, separatorIndex)
  if (/^[A-Za-z]:$/.test(directory)) {
    return `${directory}\\`
  }
  if (directory.length > 0) {
    return directory
  }
  return normalizedPath.startsWith('/') ? '/' : '.'
}

function isWindowsAbsolutePath(filePath: string): boolean {
  return /^[A-Za-z]:[\\/]/.test(filePath)
}

function quoteCommandArg(value: string): string {
  return `"${value.replace(/(["`$\\])/g, '\\$1')}"`
}

function looksLikeSvgMarkup(content: string): boolean {
  return content.trimStart().toLowerCase().startsWith('<svg')
}

function buildFilePreviewViewportId(filePath: string, target: string): string {
  return `file-preview:${target}:${filePath}`
}

function resolvePreviewAction(
  fileName: string,
  filePath: string,
  extension: string,
  content: string
): FileViewportPrimaryAction | null {
  const viewportTitle = `Preview: ${fileName}`
  switch (extension) {
    case 'html':
    case 'htm':
    case 'xhtml':
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview as HTML',
        target: 'app',
        viewportTitle,
        viewportId: buildFilePreviewViewportId(filePath, 'html'),
        appId: buildFilePreviewViewportId(filePath, 'html'),
        artifactType: 'html',
        language: 'html',
      }
    case 'svg':
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview as SVG',
        target: 'app',
        viewportTitle,
        viewportId: buildFilePreviewViewportId(filePath, 'svg'),
        appId: buildFilePreviewViewportId(filePath, 'svg'),
        artifactType: 'svg',
        language: 'svg',
      }
    case 'xml':
      if (!looksLikeSvgMarkup(content)) return null
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview as SVG',
        target: 'app',
        viewportTitle,
        viewportId: buildFilePreviewViewportId(filePath, 'svg'),
        appId: buildFilePreviewViewportId(filePath, 'svg'),
        artifactType: 'svg',
        language: 'svg',
      }
    case 'mermaid':
    case 'mmd':
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview as Mermaid',
        target: 'app',
        viewportTitle,
        viewportId: buildFilePreviewViewportId(filePath, 'mermaid'),
        appId: buildFilePreviewViewportId(filePath, 'mermaid'),
        artifactType: 'mermaid',
        language: 'mermaid',
      }
    case 'jsx':
    case 'tsx':
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview as React',
        target: 'app',
        viewportTitle,
        viewportId: buildFilePreviewViewportId(filePath, 'react'),
        appId: buildFilePreviewViewportId(filePath, 'react'),
        artifactType: 'react',
        language: extension,
      }
    case 'md':
    case 'markdown':
    case 'mdx':
      return {
        kind: 'preview',
        label: 'Preview',
        title: 'Preview Markdown',
        target: 'preview',
        viewportTitle,
        mediaType: 'markdown',
      }
    default:
      return null
  }
}

function resolveRunAction(fileName: string, filePath: string, extension: string): FileViewportPrimaryAction | null {
  const cwd = getDirectoryPath(filePath)
  const fileArg = quoteCommandArg(fileName)
  const isWindowsPath = isWindowsAbsolutePath(filePath)

  switch (extension) {
    case 'py':
      return {
        kind: 'run',
        label: 'Run',
        title: 'Run with Python',
        command: `python ${fileArg}`,
        cwd,
        runtimeLabel: 'Python',
      }
    case 'js':
    case 'mjs':
    case 'cjs':
      return {
        kind: 'run',
        label: 'Run',
        title: 'Run with Node.js',
        command: `node ${fileArg}`,
        cwd,
        runtimeLabel: 'Node.js',
      }
    case 'sh':
    case 'bash':
      return {
        kind: 'run',
        label: 'Run',
        title: 'Run with Bash',
        command: `bash ${fileArg}`,
        cwd,
        runtimeLabel: 'Bash',
      }
    case 'ps1':
      return {
        kind: 'run',
        label: 'Run',
        title: 'Run with PowerShell',
        command: isWindowsPath
          ? `powershell -NoProfile -ExecutionPolicy Bypass -File ${fileArg}`
          : `pwsh -NoProfile -File ${fileArg}`,
        cwd,
        runtimeLabel: 'PowerShell',
      }
    case 'cmd':
    case 'bat':
      if (!isWindowsPath) return null
      return {
        kind: 'run',
        label: 'Run',
        title: 'Run in Command Prompt',
        command: `cmd /c ${fileArg}`,
        cwd,
        runtimeLabel: 'Command Prompt',
      }
    default:
      return null
  }
}

export function resolveFileViewportPrimaryAction({
  filePath,
  fileName,
  content,
}: ResolveFileViewportPrimaryActionInput): FileViewportPrimaryAction | null {
  const resolvedFileName = (fileName || getFileName(filePath)).trim()
  if (!resolvedFileName) return null

  const extension = getFileExtension(resolvedFileName)
  if (!extension) return null

  const preview = resolvePreviewAction(resolvedFileName, filePath, extension, content || '')
  if (preview) {
    return preview
  }

  return resolveRunAction(resolvedFileName, filePath, extension)
}
