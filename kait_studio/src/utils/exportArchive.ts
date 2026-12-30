import JSZip from 'jszip'

export interface ExportArchiveEntry {
  path: string
  content?: string
  directory?: boolean
}

export interface DownloadEntriesAsZipOptions {
  fileName: string
  entries: ExportArchiveEntry[]
}

const INVALID_ARCHIVE_SEGMENT_CHARS = new RegExp(String.raw`[<>:"|?*\x00-\x1f]`, 'g')

export function sanitizeArchiveSegment(value: string | null | undefined, fallback = 'untitled'): string {
  const trimmed = typeof value === 'string' ? value.trim() : ''
  const collapsed = trimmed
    .replace(/[\\/]+/g, '_')
    .replace(INVALID_ARCHIVE_SEGMENT_CHARS, '_')
    .replace(/\s+/g, ' ')
    .replace(/^\.+$/, '')
    .trim()

  return collapsed || fallback
}

export function sanitizeArchivePath(value: string): string {
  return value
    .replace(/\\/g, '/')
    .split('/')
    .map((segment) => segment.trim())
    .filter(Boolean)
    .map((segment) => sanitizeArchiveSegment(segment))
    .join('/')
}

export function ensureArchiveDirectoryPath(value: string): string {
  const sanitized = sanitizeArchivePath(value)
  if (!sanitized) return ''
  return sanitized.endsWith('/') ? sanitized : `${sanitized}/`
}

export function createTimestampSlug(date = new Date()): string {
  const year = String(date.getFullYear())
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  const hours = String(date.getHours()).padStart(2, '0')
  const minutes = String(date.getMinutes()).padStart(2, '0')
  const seconds = String(date.getSeconds()).padStart(2, '0')
  return `${year}${month}${day}-${hours}${minutes}${seconds}`
}

export function triggerBlobDownload(blob: Blob, fileName: string): void {
  const objectUrl = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = objectUrl
  link.download = fileName
  link.rel = 'noopener noreferrer'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(objectUrl)
}

export async function downloadEntriesAsZip({
  fileName,
  entries,
}: DownloadEntriesAsZipOptions): Promise<void> {
  const zip = new JSZip()

  for (const entry of entries) {
    if (!entry?.path) continue

    if (entry.directory) {
      const directoryPath = ensureArchiveDirectoryPath(entry.path)
      if (!directoryPath) continue
      zip.folder(directoryPath)
      continue
    }

    const filePath = sanitizeArchivePath(entry.path)
    if (!filePath) continue
    zip.file(filePath, entry.content ?? '')
  }

  const blob = await zip.generateAsync({
    type: 'blob',
    compression: 'DEFLATE',
    compressionOptions: { level: 6 },
  })

  triggerBlobDownload(blob, fileName)
}
