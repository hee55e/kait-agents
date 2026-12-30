import type { GitChangedFile } from './types'

export type GitFileTreeNodeKind = 'directory' | 'file'

export interface GitFileTreeNode {
  id: string
  kind: GitFileTreeNodeKind
  name: string
  path: string
  depth: number
  children: GitFileTreeNode[]
  file?: GitChangedFile
  fileCount: number
  additions: number
  deletions: number
}

function normalizePath(path: string | null | undefined): string {
  return (path || '').replace(/\\+/g, '/').replace(/^\.\//, '').replace(/\/$/, '')
}

function pathSegments(file: GitChangedFile): string[] {
  const normalized = normalizePath(file.display_path || file.path)
  return normalized.split('/').filter(Boolean)
}

function hasKnownAdditions(file: GitChangedFile): file is GitChangedFile & { additions: number } {
  return typeof file.additions === 'number' && Number.isFinite(file.additions)
}

function hasKnownDeletions(file: GitChangedFile): file is GitChangedFile & { deletions: number } {
  return typeof file.deletions === 'number' && Number.isFinite(file.deletions)
}

function stableFileKey(file: GitChangedFile, fallbackIndex: number): string {
  return `${file.repo_id}:${file.path}:${file.old_path || ''}:${fallbackIndex}`
}

function sortTreeNodes(nodes: GitFileTreeNode[]): GitFileTreeNode[] {
  return nodes
    .sort((left, right) => {
      if (left.kind !== right.kind) return left.kind === 'directory' ? -1 : 1
      return left.name.localeCompare(right.name, undefined, { sensitivity: 'base', numeric: true })
    })
    .map((node) => ({
      ...node,
      children: sortTreeNodes(node.children),
    }))
}

function flattenTree(nodes: GitFileTreeNode[]): GitFileTreeNode[] {
  const flattened: GitFileTreeNode[] = []
  const visit = (node: GitFileTreeNode) => {
    flattened.push(node)
    node.children.forEach(visit)
  }
  nodes.forEach(visit)
  return flattened
}

export function buildChangedFileTree(files: GitChangedFile[]): GitFileTreeNode[] {
  const roots: GitFileTreeNode[] = []
  const directoryByPath = new Map<string, GitFileTreeNode>()

  files.forEach((file, index) => {
    const segments = pathSegments(file)
    if (segments.length === 0) return
    let siblings = roots
    let parentPath = ''
    segments.slice(0, -1).forEach((segment, segmentIndex) => {
      const nextPath = parentPath ? `${parentPath}/${segment}` : segment
      let directory = directoryByPath.get(nextPath)
      if (!directory) {
        directory = {
          id: `dir:${nextPath}`,
          kind: 'directory',
          name: segment,
          path: nextPath,
          depth: segmentIndex,
          children: [],
          fileCount: 0,
          additions: 0,
          deletions: 0,
        }
        directoryByPath.set(nextPath, directory)
        siblings.push(directory)
      }
      if (hasKnownAdditions(file)) directory.additions += file.additions
      if (hasKnownDeletions(file)) directory.deletions += file.deletions
      directory.fileCount += 1
      siblings = directory.children
      parentPath = nextPath
    })

    const filename = segments[segments.length - 1]
    const filePath = parentPath ? `${parentPath}/${filename}` : filename
    siblings.push({
      id: `file:${stableFileKey(file, index)}`,
      kind: 'file',
      name: filename,
      path: filePath,
      depth: Math.max(0, segments.length - 1),
      children: [],
      file,
      fileCount: 1,
      additions: hasKnownAdditions(file) ? file.additions : 0,
      deletions: hasKnownDeletions(file) ? file.deletions : 0,
    })
  })

  return sortTreeNodes(roots)
}

export function flattenChangedFileTree(files: GitChangedFile[]): GitFileTreeNode[] {
  return flattenTree(buildChangedFileTree(files))
}

export function summarizeChangedFiles(files: GitChangedFile[]): { additions: number; deletions: number; known: boolean } {
  const initialSummary: { additions: number; deletions: number; known: boolean } = {
    additions: 0,
    deletions: 0,
    known: false,
  }
  return files.reduce((summary, file) => {
    if (hasKnownAdditions(file)) {
      summary.additions += file.additions
      summary.known = true
    }
    if (hasKnownDeletions(file)) {
      summary.deletions += file.deletions
      summary.known = true
    }
    return summary
  }, initialSummary)
}
