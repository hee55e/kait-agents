/**
 * Canvas media ingestion — turns dropped/pasted/imported files into media nodes.
 *
 * Owns the async flow so the WorkspaceCanvas god-file stays thin: for each supported file it
 * creates a blob preview, reads intrinsic size, spawns a media node immediately (instant
 * preview), then uploads to the gallery and patches the node with the durable `mediaRef`.
 *
 * The blob `objectUrl` is intentionally kept on the live node (no flicker) and simply not
 * persisted; on reload the node re-renders from the durable `mediaRef`. Revoking blobs on node
 * unmount is a Phase-2 polish.
 */
import { useCallback } from 'react'

import { computeMediaNodeSize, type CanvasMediaKind, type CanvasMediaSource } from './mediaDescriptor'
import { isSupportedCanvasMediaFile, uploadCanvasMediaFile } from './mediaUpload'

export interface CanvasMediaSpawnRequest {
  anchor: { x: number; y: number }
  /** Which point of the node the anchor pins. Drops pin the top-left; pastes center on the anchor. */
  anchorOrigin: 'top-left' | 'center'
  size: { width: number; height: number }
  data: {
    mediaKind: CanvasMediaKind
    mediaMime: string
    objectUrl: string
    mediaSource: CanvasMediaSource
    mediaStatus: 'pending'
    naturalWidth?: number
    naturalHeight?: number
  }
}

export interface UseCanvasMediaIngestionDeps {
  /** Spawn a media node and return its id (undefined if the spawn was rejected). */
  spawnMediaNode: (request: CanvasMediaSpawnRequest) => string | undefined
  /** Patch a node's durable ref / lifecycle status after upload resolves. */
  patchMediaNode: (nodeId: string, patch: { mediaRef?: string; mediaStatus?: 'ready' | 'error' }) => void
}

/** True when a drag/drop carries OS files (must be preventDefault'd or the app navigates away). */
export function hasCanvasFilePayload(dataTransfer: DataTransfer | null | undefined): boolean {
  if (!dataTransfer) return false
  const types = Array.from(dataTransfer.types || [])
  if (types.includes('Files')) return true
  if (dataTransfer.items && Array.from(dataTransfer.items).some((item) => item.kind === 'file')) return true
  return (dataTransfer.files?.length ?? 0) > 0
}

/**
 * Files carried by a `paste` event (screenshots, "Copy image" from a browser, files copied in the OS
 * file manager). Reads `items` first because some sources expose the image only there.
 */
export function extractCanvasClipboardFiles(clipboardData: DataTransfer | null | undefined): File[] {
  if (!clipboardData) return []
  const fromItems = Array.from(clipboardData.items || [])
    .filter((item) => item.kind === 'file')
    .map((item) => item.getAsFile())
    .filter((file): file is File => Boolean(file))
  const files = fromItems.length > 0 ? fromItems : Array.from(clipboardData.files || [])
  return files.filter(isSupportedCanvasMediaFile)
}

function inferKind(file: File): CanvasMediaKind {
  return (file.type || '').toLowerCase().startsWith('video/') ? 'video' : 'image'
}

function loadNaturalSize(url: string, kind: CanvasMediaKind): Promise<{ width: number; height: number } | null> {
  return new Promise((resolve) => {
    if (kind === 'video') {
      const video = document.createElement('video')
      video.preload = 'metadata'
      video.onloadedmetadata = () =>
        resolve(video.videoWidth > 0 && video.videoHeight > 0 ? { width: video.videoWidth, height: video.videoHeight } : null)
      video.onerror = () => resolve(null)
      video.src = url
      return
    }
    const img = new Image()
    img.onload = () =>
      resolve(img.naturalWidth > 0 && img.naturalHeight > 0 ? { width: img.naturalWidth, height: img.naturalHeight } : null)
    img.onerror = () => resolve(null)
    img.src = url
  })
}

export interface CanvasMediaIngestOptions {
  /** How the files arrived; recorded on the node. Defaults to 'drop'. */
  source?: Extract<CanvasMediaSource, 'drop' | 'paste' | 'import'>
  /** Defaults to 'top-left' (drop point = node corner). */
  anchorOrigin?: 'top-left' | 'center'
}

export function useCanvasMediaIngestion(deps: UseCanvasMediaIngestionDeps): {
  ingestFiles: (files: File[], anchor: { x: number; y: number }, options?: CanvasMediaIngestOptions) => number
} {
  const { spawnMediaNode, patchMediaNode } = deps

  /** Returns how many files were accepted (0 = nothing on the canvas will change). */
  const ingestFiles = useCallback(
    (files: File[], anchor: { x: number; y: number }, options?: CanvasMediaIngestOptions): number => {
      const source = options?.source ?? 'drop'
      const anchorOrigin = options?.anchorOrigin ?? 'top-left'
      const supported = files.filter(isSupportedCanvasMediaFile)
      supported.forEach((file, index) => {
        const kind = inferKind(file)
        const objectUrl = URL.createObjectURL(file)
        const offsetAnchor = { x: anchor.x + index * 24, y: anchor.y + index * 24 }

        void (async () => {
          const natural = await loadNaturalSize(objectUrl, kind)
          const size = computeMediaNodeSize(natural?.width, natural?.height)
          const nodeId = spawnMediaNode({
            anchor: offsetAnchor,
            anchorOrigin,
            size,
            data: {
              mediaKind: kind,
              mediaMime: file.type || (kind === 'video' ? 'video/mp4' : 'image/png'),
              objectUrl,
              mediaSource: source,
              mediaStatus: 'pending',
              naturalWidth: natural?.width,
              naturalHeight: natural?.height,
            },
          })
          if (!nodeId) {
            URL.revokeObjectURL(objectUrl)
            return
          }

          try {
            const uploaded = await uploadCanvasMediaFile(file)
            patchMediaNode(nodeId, uploaded ? { mediaRef: uploaded.mediaRef, mediaStatus: 'ready' } : { mediaStatus: 'error' })
          } catch {
            patchMediaNode(nodeId, { mediaStatus: 'error' })
          }
        })()
      })
      return supported.length
    },
    [spawnMediaNode, patchMediaNode]
  )

  return { ingestFiles }
}
