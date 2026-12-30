import type { ProjectFile } from './projectDetector'

export interface CorpusDropDirectoryPlan {
  name: string
  relativePath: string
  parentRelativePath: string | null
}

export interface CorpusDropFilePlan {
  name: string
  relativePath: string
  parentRelativePath: string | null
  projectFile: ProjectFile
}

export interface CorpusDropImportPlan {
  directories: CorpusDropDirectoryPlan[]
  files: CorpusDropFilePlan[]
}

const TEXT_LIKE_EXTENSIONS = new Set([
  '.txt', '.md', '.mdx', '.markdown', '.json', '.jsonl', '.yaml', '.yml', '.toml', '.ini', '.cfg',
  '.csv', '.tsv', '.log', '.xml', '.html', '.htm', '.css', '.scss', '.sass', '.less',
  '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.py', '.rb', '.php', '.java', '.kt',
  '.c', '.cc', '.cpp', '.h', '.hpp', '.go', '.rs', '.swift', '.sql', '.sh', '.bash',
  '.zsh', '.ps1', '.bat', '.cmd', '.env', '.gitignore',
])

function normalizeDroppedPath(path: string): string {
  return path
    .replace(/\\/g, '/')
    .replace(/^\.\//, '')
    .replace(/^\/+/, '')
    .replace(/\/+/g, '/')
    .replace(/\/$/, '')
}

function getParentRelativePath(path: string): string | null {
  const normalized = normalizeDroppedPath(path)
  const lastSlash = normalized.lastIndexOf('/')
  if (lastSlash < 0) return null
  return normalized.slice(0, lastSlash) || null
}

function getPathDepth(path: string): number {
  return normalizeDroppedPath(path).split('/').filter(Boolean).length
}

function compareByDepthThenPath(a: string, b: string): number {
  const depthDelta = getPathDepth(a) - getPathDepth(b)
  if (depthDelta !== 0) return depthDelta
  return a.localeCompare(b)
}

function getFileExtension(name: string): string {
  const normalized = name.toLowerCase()
  const lastDot = normalized.lastIndexOf('.')
  return lastDot >= 0 ? normalized.slice(lastDot) : ''
}

export function buildCorpusDropImportPlan(projectFiles: ProjectFile[]): CorpusDropImportPlan {
  const directoryMap = new Map<string, CorpusDropDirectoryPlan>()
  const filePlans: CorpusDropFilePlan[] = []

  projectFiles.forEach((projectFile) => {
    const relativePath = normalizeDroppedPath(projectFile.relativePath || projectFile.path || projectFile.name)
    if (!relativePath) return

    if (projectFile.isDirectory) {
      if (!directoryMap.has(relativePath)) {
        directoryMap.set(relativePath, {
          name: projectFile.name,
          relativePath,
          parentRelativePath: getParentRelativePath(relativePath),
        })
      }
      return
    }

    filePlans.push({
      name: projectFile.name,
      relativePath,
      parentRelativePath: getParentRelativePath(relativePath),
      projectFile,
    })
  })

  return {
    directories: Array.from(directoryMap.values()).sort((left, right) =>
      compareByDepthThenPath(left.relativePath, right.relativePath)
    ),
    files: filePlans.sort((left, right) => compareByDepthThenPath(left.relativePath, right.relativePath)),
  }
}

export function buildCorpusDropMetadata(
  relativePath: string,
  options: {
    isDirectory: boolean
    uploadedAt: string
    file?: File | null
    rootKind?: 'knowledge' | 'memory' | 'other'
  }
): Record<string, unknown> {
  const normalizedPath = normalizeDroppedPath(relativePath)
  const rootKind = options.rootKind || 'knowledge'
  const rootedPath = `/${rootKind}/${normalizedPath}`.replace(/\/+/g, '/')
  const relativeParent = getParentRelativePath(normalizedPath)
  const rootedFolder = relativeParent ? `/${rootKind}/${relativeParent}`.replace(/\/+/g, '/') : `/${rootKind}`
  const file = options.file ?? null

  return {
    formation_source: 'upload',
    upload_source: 'drag_drop',
    uploaded_at: options.uploadedAt,
    path: rootedPath,
    vfs_path: rootedPath,
    folder: rootedFolder,
    is_dir: options.isDirectory,
    vfs: true,
    original_filename: file?.name || normalizedPath.split('/').pop() || normalizedPath,
    mime_type: file?.type || null,
    size_bytes: file?.size ?? null,
  }
}

function isTextLikeProjectFile(projectFile: ProjectFile): boolean {
  const file = projectFile.file
  if (file?.type?.startsWith('text/')) {
    return true
  }

  return TEXT_LIKE_EXTENSIONS.has(getFileExtension(projectFile.name))
}

export async function readProjectFileContentForCorpus(projectFile: ProjectFile): Promise<string> {
  if (typeof projectFile.content === 'string') {
    return projectFile.content
  }

  const file = projectFile.file
  if (!file) {
    return `[File] ${projectFile.name}\n(Content extraction not available in drag-and-drop import)`
  }

  if (!isTextLikeProjectFile(projectFile)) {
    return `[Binary File] ${file.name}\nType: ${file.type || 'application/octet-stream'}\nSize: ${file.size} bytes\n(Content extraction not available in drag-and-drop import)`
  }

  if (typeof file.text === 'function') {
    return file.text()
  }

  if (typeof file.arrayBuffer === 'function') {
    const buffer = await file.arrayBuffer()
    return new TextDecoder('utf-8').decode(buffer)
  }

  return `[Text File] ${file.name}\n(Content extraction unavailable in current runtime)`
}
