/**
 * User-initiated actions for a canvas media object.
 *
 * Download resolves the durable/preview source to a loadable URL and saves it; on any fetch
 * failure (e.g. CORS) it falls back to opening the media in a new tab. Image copy writes the
 * actual image blob to the system clipboard when supported, with a URL text fallback for
 * restricted browser/Electron clipboard environments.
 */
import { copyTextToClipboard } from '../../../utils/clipboard'
import { resolveMediaUrlForRender } from '../../../utils/mediaUrl'
import type { CanvasMediaKind } from './mediaDescriptor'

function extensionFor(kind: CanvasMediaKind, mime?: string): string {
  if (mime && mime.includes('/')) {
    const ext = mime.split('/')[1].split(';')[0].trim().toLowerCase()
    if (ext) return ext === 'jpeg' ? 'jpg' : ext
  }
  return kind === 'video' ? 'mp4' : 'png'
}

function suggestedFileName(title: string | undefined, kind: CanvasMediaKind, mime?: string): string {
  const base = (title || 'media').replace(/[^\w.-]+/g, '_').replace(/^_+|_+$/g, '') || 'media'
  return `${base}.${extensionFor(kind, mime)}`
}

async function transcodeImageBlobToPng(blob: Blob): Promise<Blob> {
  if (blob.type.toLowerCase() === 'image/png') return blob
  if (typeof document === 'undefined' || typeof Image === 'undefined') {
    throw new Error('PNG image conversion is unavailable')
  }

  const objectUrl = URL.createObjectURL(blob)
  try {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const element = new Image()
      element.onload = () => resolve(element)
      element.onerror = () => reject(new Error('image decode failed'))
      element.src = objectUrl
    })
    const width = Math.max(1, image.naturalWidth || image.width)
    const height = Math.max(1, image.naturalHeight || image.height)
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = height
    const context = canvas.getContext('2d')
    if (!context) throw new Error('PNG image conversion context is unavailable')
    context.drawImage(image, 0, 0, width, height)
    const pngBlob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'))
    if (!pngBlob || pngBlob.type.toLowerCase() !== 'image/png') {
      throw new Error('PNG image conversion failed')
    }
    return pngBlob
  } finally {
    URL.revokeObjectURL(objectUrl)
  }
}

export type CanvasImageCopyResult = 'image' | 'text'

export async function copyCanvasImage(source: string, mime?: string): Promise<CanvasImageCopyResult> {
  const url = resolveMediaUrlForRender(source) || source
  let binaryClipboardError: unknown = null
  const clipboard = typeof navigator !== 'undefined' ? navigator.clipboard : undefined
  const ClipboardItemConstructor = typeof ClipboardItem !== 'undefined' ? ClipboardItem : null

  if (clipboard?.write && ClipboardItemConstructor) {
    try {
      // Pass the async blob through ClipboardItem immediately so transient user activation is
      // retained while the source is fetched/decoded (important in Chromium/Electron and Safari).
      const pngBlobPromise = fetch(url)
        .then((response) => {
          if (!response.ok) throw new Error(`copy image failed: ${response.status}`)
          return response.blob()
        })
        .then((fetchedBlob) => {
          const normalizedBlob = fetchedBlob.type.toLowerCase().startsWith('image/')
            ? fetchedBlob
            : fetchedBlob.slice(0, fetchedBlob.size, mime?.toLowerCase().startsWith('image/') ? mime : 'image/png')
          return transcodeImageBlobToPng(normalizedBlob)
        })
      await clipboard.write([
        new ClipboardItemConstructor({
          'image/png': pngBlobPromise,
        }),
      ])
      return 'image'
    } catch (error) {
      binaryClipboardError = error
    }
  }

  try {
    await copyTextToClipboard(url)
    return 'text'
  } catch (textClipboardError) {
    throw binaryClipboardError instanceof Error ? binaryClipboardError : textClipboardError
  }
}

export async function downloadCanvasMedia(
  source: string,
  kind: CanvasMediaKind,
  title?: string,
  mime?: string
): Promise<void> {
  const url = resolveMediaUrlForRender(source) || source
  const fileName = suggestedFileName(title, kind, mime)
  try {
    const response = await fetch(url)
    if (!response.ok) throw new Error(`download failed: ${response.status}`)
    const blob = await response.blob()
    const objectUrl = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = fileName
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
  } catch {
    window.open(url, '_blank', 'noopener')
  }
}
