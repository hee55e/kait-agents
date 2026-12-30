import apiClient from '../../../../api/client'
import { deriveDurableMediaRef } from '../../../layout/canvasMedia/mediaDescriptor'
import type { BoardSnapshotMaterialization } from './boardTypes'

const MAX_CAPTURE_EDGE = 4096

function safeSnapshotFileStem(value: string): string {
  const normalized = value.trim().replace(/[^a-zA-Z0-9가-힣_-]+/g, '_').replace(/^_+|_+$/g, '')
  return normalized || 'native_board'
}

function canvasToPngBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob)
      else reject(new Error('Board snapshot encoding returned no image bytes'))
    }, 'image/png')
  })
}

export async function captureBoardElement(element: HTMLElement): Promise<{
  blob: Blob
  width: number
  height: number
}> {
  const html2canvas = (await import('html2canvas')).default
  const canvas = await html2canvas(element, {
    backgroundColor: null,
    scale: Math.min(2, Math.max(1, window.devicePixelRatio || 1)),
    useCORS: true,
    allowTaint: false,
    logging: false,
    imageTimeout: 15_000,
    windowWidth: element.scrollWidth,
    windowHeight: element.scrollHeight,
  })

  if (canvas.width < 1 || canvas.height < 1) {
    throw new Error('Board snapshot capture produced an empty canvas')
  }
  if (canvas.width > MAX_CAPTURE_EDGE || canvas.height > MAX_CAPTURE_EDGE) {
    throw new Error(`Board snapshot exceeds the ${MAX_CAPTURE_EDGE}px capture edge limit`)
  }

  return {
    blob: await canvasToPngBlob(canvas),
    width: canvas.width,
    height: canvas.height,
  }
}

export async function materializeBoardSnapshot(input: {
  blob: Blob
  boardId: string
  boardTitle: string
  capturedRevision: number
  projection: string
  aiInstanceId?: string | null
  width: number
  height: number
}): Promise<BoardSnapshotMaterialization> {
  const title = `${input.boardTitle} · r${input.capturedRevision} · ${input.projection}`
  const fileName = `${safeSnapshotFileStem(input.boardTitle)}_r${input.capturedRevision}_${input.projection}.png`
  const file = new File([input.blob], fileName, { type: 'image/png' })
  const result = await apiClient.uploadGalleryImage(
    file,
    title,
    `Native Board visual snapshot for ${input.boardId} at revision ${input.capturedRevision}`,
    'native-board,snapshot',
    { aiInstanceId: input.aiInstanceId ?? null },
  )
  const assetRef = deriveDurableMediaRef({ kind: 'image', id: result.image_id, url: result.url ?? null })
  if (!assetRef) {
    throw new Error('Gallery upload succeeded without a durable Board snapshot reference')
  }

  return {
    assetRef,
    assetId: result.image_id,
    mediaType: 'image/png',
    width: input.width,
    height: input.height,
    byteSize: input.blob.size,
    title,
  }
}
