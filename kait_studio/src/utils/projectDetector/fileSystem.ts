import { CODE_EXTENSIONS, PREVIEWABLE_EXTENSIONS } from './constants'
import { detectProjectType } from './detection'
import { getExtension, shouldIgnore } from './helpers'
import type { DropAnalysis, ProjectFile } from './types'

function isSmallTextFile(file: File, extension: string): boolean {
  const isTextFile =
    CODE_EXTENSIONS.has(extension) ||
    PREVIEWABLE_EXTENSIONS.has(extension) ||
    extension === '.json' ||
    extension === '.css' ||
    extension === '.html' ||
    extension === '.htm'

  return isTextFile && file.size < 1024 * 1024
}

async function readFileEntry(entry: FileSystemFileEntry, fullPath: string): Promise<ProjectFile | null> {
  try {
    const file = await new Promise<File>((resolve, reject) => {
      entry.file(resolve, reject)
    })

    let content: string | undefined
    const extension = getExtension(entry.name)
    if (isSmallTextFile(file, extension)) {
      try {
        content = await file.text()
      } catch {
        console.warn(`[ProjectDetector] Failed to read content: ${fullPath}`)
      }
    }

    return {
      name: entry.name,
      path: fullPath,
      relativePath: fullPath,
      isDirectory: false,
      size: file.size,
      content,
      file,
    }
  } catch (error) {
    console.warn(`[ProjectDetector] Failed to read file: ${fullPath}`, error)
    return null
  }
}

async function readAllDirectoryEntries(dirEntry: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const reader = dirEntry.createReader()
  const entries: FileSystemEntry[] = []

  while (true) {
    const batch = await new Promise<FileSystemEntry[]>((resolve, reject) => {
      reader.readEntries(resolve, reject)
    })

    if (batch.length === 0) {
      return entries
    }

    entries.push(...batch)
  }
}

async function readDirectoryEntries(dirEntry: FileSystemDirectoryEntry, fullPath: string): Promise<ProjectFile[]> {
  const directoryRecord: ProjectFile = {
    name: dirEntry.name,
    path: fullPath,
    relativePath: fullPath,
    isDirectory: true,
  }

  const entries = await readAllDirectoryEntries(dirEntry)

  const files: ProjectFile[] = [directoryRecord]
  for (const childEntry of entries) {
    const childFiles = await readEntry(childEntry, fullPath)
    files.push(...childFiles)
  }

  return files
}

async function readEntry(entry: FileSystemEntry, basePath: string): Promise<ProjectFile[]> {
  const fullPath = basePath ? `${basePath}/${entry.name}` : entry.name
  if (shouldIgnore(fullPath)) {
    return []
  }

  if (entry.isFile) {
    const file = await readFileEntry(entry as FileSystemFileEntry, fullPath)
    return file ? [file] : []
  }

  if (entry.isDirectory) {
    return readDirectoryEntries(entry as FileSystemDirectoryEntry, fullPath)
  }

  return []
}

async function buildFallbackProjectFile(file: File): Promise<ProjectFile> {
  const relativePath = (typeof file.webkitRelativePath === 'string' && file.webkitRelativePath.trim()) || file.name

  return {
    name: file.name,
    path: relativePath,
    relativePath,
    isDirectory: false,
    size: file.size,
    file,
  }
}

export async function collectDataTransferFiles(dataTransfer: DataTransfer): Promise<ProjectFile[]> {
  const files: ProjectFile[] = []
  const seen = new Set<string>()
  const { items } = dataTransfer
  let sawDirectoryEntry = false

  const pushUnique = (projectFile: ProjectFile) => {
    const key = `${projectFile.isDirectory ? 'dir' : 'file'}:${projectFile.relativePath}`
    if (seen.has(key)) return
    seen.add(key)
    files.push(projectFile)
  }

  for (let index = 0; index < items.length; index += 1) {
    const item = items[index]
    if (item.kind !== 'file') continue

    const entry = item.webkitGetAsEntry?.()
    if (entry) {
      if (entry.isDirectory) sawDirectoryEntry = true
      const entryFiles = await readEntry(entry, '')
      entryFiles.forEach(pushUnique)
      continue
    }

    const file = item.getAsFile()
    if (file) {
      pushUnique(await buildFallbackProjectFile(file))
    }
  }

  const plainDroppedFiles = Array.from(dataTransfer.files || [])
  if (!sawDirectoryEntry && files.filter((item) => !item.isDirectory).length < plainDroppedFiles.length) {
    for (const file of plainDroppedFiles) {
      pushUnique(await buildFallbackProjectFile(file))
    }
  }

  return files
}

export async function analyzeDataTransfer(dataTransfer: DataTransfer): Promise<DropAnalysis> {
  const files = await collectDataTransferFiles(dataTransfer)

  if (files.length === 0) {
    return {
      isSupported: false,
      project: null,
      error: 'No files detected in drop',
    }
  }

  const filteredFiles = files.filter((file) => !shouldIgnore(file.path))
  return detectProjectType(filteredFiles)
}
