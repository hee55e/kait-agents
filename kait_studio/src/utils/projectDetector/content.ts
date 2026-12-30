import type { ProjectFile } from './types'

export async function getFileContent(file: ProjectFile): Promise<string | null> {
  if (file.content !== undefined) {
    return file.content
  }

  if (!file.file) {
    return null
  }

  try {
    const content = await file.file.text()
    file.content = content
    return content
  } catch (error) {
    console.warn(`[ProjectDetector] Failed to read file content: ${file.path}`, error)
    return null
  }
}

export async function buildFileContentsMap(files: ProjectFile[]): Promise<Map<string, string>> {
  const contents = new Map<string, string>()

  for (const file of files) {
    if (file.isDirectory) continue

    const content = await getFileContent(file)
    if (content !== null) {
      contents.set(file.relativePath, content)
    }
  }

  return contents
}
