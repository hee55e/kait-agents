import { fileToBase64 } from '../../utils/messageHelpers'
import type { Attachment } from '../types'
import { forEachSequential } from '../../../../utils/asyncBatch'

export type AttachmentTransportMaterializationState = 'idle' | 'pending' | 'ready' | 'error'
export type AttachmentReferenceUploadState = 'idle' | 'pending' | 'uploading' | 'ready' | 'error'

export interface AttachmentReferenceUploadResult {
  filename?: string
  mime?: string
  url?: string
  file_url?: string
  size_bytes?: number
  temporary?: boolean
  ttl_seconds?: number | null
  expires_at?: string | null
}

export type UploadLocalAttachmentToReference = (
  file: File,
  attachment: Attachment,
) => Promise<AttachmentReferenceUploadResult>

type AttachmentTransportUpdate = Attachment & {
  transport_materialization_status?: AttachmentTransportMaterializationState
  transport_materialization_error?: string
}

type AttachmentReferenceUpdate = Attachment & {
  reference_upload_status?: AttachmentReferenceUploadState
  reference_upload_error?: string
}

type BackgroundTransportQueueItem = {
  attachment: Attachment
  index: number
}

type BackgroundReferenceQueueItem = {
  attachment: Attachment
  index: number
  upload: UploadLocalAttachmentToReference
}

let backgroundTransportQueue: Promise<void> = Promise.resolve()
let backgroundReferenceQueue: Promise<void> = Promise.resolve()

function createLocalAttachmentId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `attachment-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

function normalizeText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function resolveAttachmentFilename(file: File, index: number): string {
  const trimmedName = typeof file.name === 'string' ? file.name.trim() : ''
  if (trimmedName) return trimmedName
  return `attachment-${index + 1}`
}

function isMediaAttachment(attachment: Attachment): boolean {
  const mime = normalizeText(attachment.mime || attachment.type).toLowerCase()
  return mime.startsWith('image/') || mime.startsWith('audio/') || mime.startsWith('video/')
}

function resolveAttachmentReference(attachment: Attachment): string {
  return normalizeText(attachment.url || attachment.file_url)
}

function hasReadyAttachmentReference(attachment: Attachment): boolean {
  const reference = resolveAttachmentReference(attachment)
  if (!reference) return false
  const referenceReady = (attachment as { reference_ready?: unknown }).reference_ready
  if (referenceReady === false) return false
  const state = getAttachmentReferenceUploadState(attachment)
  return state !== 'pending' && state !== 'uploading' && state !== 'error'
}

function isFileLike(value: unknown): value is File {
  return typeof File !== 'undefined' && value instanceof File
}

function createAttachmentPreviewUrl(file: File): string | undefined {
  if (!file.type.startsWith('image/')) return undefined
  if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return undefined
  try {
    return URL.createObjectURL(file)
  } catch {
    return undefined
  }
}

function buildLocalAttachment(file: File, index: number): Attachment {
  const previewUrl = createAttachmentPreviewUrl(file)
  return {
    local_id: createLocalAttachmentId(),
    filename: resolveAttachmentFilename(file, index),
    mime: file.type || 'application/octet-stream',
    type: file.type || 'file',
    local_file: file,
    ...(previewUrl ? { preview_url: previewUrl } : {}),
  }
}

function resolveTransportMaterializationError(error: unknown): string {
  if (error instanceof Error && normalizeText(error.message)) return error.message
  if (typeof error === 'string' && normalizeText(error)) return error
  return 'Failed to prepare attachment for transport.'
}

function shouldMaterializeLocalAttachmentForTransport(attachment: Attachment): boolean {
  if (normalizeText(attachment.content_base64)) return false
  if (hasReadyAttachmentReference(attachment)) return false
  return isFileLike(attachment.local_file)
}

function withTransportMaterializationStatus(
  attachment: Attachment,
  status: AttachmentTransportMaterializationState,
  error?: string,
): AttachmentTransportUpdate {
  const {
    transport_materialization_error: _previousError,
    ...rest
  } = attachment as AttachmentTransportUpdate
  return {
    ...rest,
    transport_materialization_status: status,
    ...(error ? { transport_materialization_error: error } : {}),
  }
}

function scheduleBackgroundTransportTask(task: () => Promise<void>): Promise<void> {
  backgroundTransportQueue = backgroundTransportQueue
    .catch(() => undefined)
    .then(task)
    .catch((error) => {
      console.error('[localAttachments] Background transport materialization failed:', error)
    })
  return backgroundTransportQueue
}

function scheduleBackgroundReferenceTask(task: () => Promise<void>): Promise<void> {
  backgroundReferenceQueue = backgroundReferenceQueue
    .catch(() => undefined)
    .then(task)
    .catch((error) => {
      console.error('[localAttachments] Background reference upload failed:', error)
    })
  return backgroundReferenceQueue
}

function withReferenceUploadStatus(
  attachment: Attachment,
  status: AttachmentReferenceUploadState,
  error?: string,
): AttachmentReferenceUpdate {
  const {
    reference_upload_error: _previousError,
    ...rest
  } = attachment as AttachmentReferenceUpdate
  return {
    ...rest,
    reference_upload_status: status,
    ...(error ? { reference_upload_error: error } : {}),
  }
}
async function runBackgroundTransportMaterialization(args: {
  queue: BackgroundTransportQueueItem[]
  updateAttachment: (attachment: Attachment, index: number) => void | Promise<void>
  yieldEvery?: number
}): Promise<void> {
  await forEachSequential(
    args.queue,
    async ({ attachment, index }) => {
      try {
        const materialized = await materializeAttachmentForTransport(attachment)
        await args.updateAttachment(markAttachmentTransportMaterializationReady(materialized), index)
      } catch (error) {
        await args.updateAttachment(markAttachmentTransportMaterializationError(attachment, error), index)
      }
    },
    { yieldEvery: args.yieldEvery ?? 1 },
  )
}

async function runBackgroundReferenceUploads(args: {
  queue: BackgroundReferenceQueueItem[]
  updateAttachment: (attachment: Attachment, index: number) => void | Promise<void>
  yieldEvery?: number
}): Promise<void> {
  await forEachSequential(
    args.queue,
    async ({ attachment, index, upload }) => {
      const uploading = withReferenceUploadStatus(attachment, 'uploading')
      await args.updateAttachment(uploading, index)
      try {
        const result = await upload(attachment.local_file as File, attachment)
        const url = normalizeText(result.url || result.file_url)
        if (!url) throw new Error('Attachment upload did not return a reference URL.')
        const ready = withReferenceUploadStatus({
          ...attachment,
          ...result,
          url,
          ...(normalizeText(result.file_url) ? { file_url: result.file_url } : {}),
          reference_ready: true,
        }, 'ready')
        await args.updateAttachment(ready, index)
      } catch (error) {
        await args.updateAttachment(
          withReferenceUploadStatus(attachment, 'error', resolveTransportMaterializationError(error)),
          index,
        )
      }
    },
    { yieldEvery: args.yieldEvery ?? 1 },
  )
}

export function getAttachmentTransportMaterializationState(
  attachment: Attachment
): AttachmentTransportMaterializationState {
  if (normalizeText(attachment.content_base64)) return 'ready'

  const rawStatus = normalizeText(
    (attachment as { transport_materialization_status?: unknown }).transport_materialization_status
  ).toLowerCase()
  if (rawStatus === 'pending' || rawStatus === 'error') return rawStatus
  if (rawStatus === 'ready') return 'idle'
  return 'idle'
}

export function isAttachmentTransportMaterializationBlocking(attachment: Attachment): boolean {
  const state = getAttachmentTransportMaterializationState(attachment)
  return state === 'pending' || state === 'error'
}

export function markAttachmentTransportMaterializationPending(attachment: Attachment): Attachment {
  if (!shouldMaterializeLocalAttachmentForTransport(attachment)) {
    return normalizeText(attachment.content_base64)
      ? withTransportMaterializationStatus(attachment, 'ready')
      : attachment
  }
  return withTransportMaterializationStatus(attachment, 'pending')
}

export function markAttachmentTransportMaterializationReady(attachment: Attachment): Attachment {
  return normalizeText(attachment.content_base64)
    ? withTransportMaterializationStatus(attachment, 'ready')
    : attachment
}

export function markAttachmentTransportMaterializationError(
  attachment: Attachment,
  error: unknown,
): Attachment {
  return withTransportMaterializationStatus(
    attachment,
    'error',
    resolveTransportMaterializationError(error),
  )
}

export function mergeAttachmentUpdate(
  attachments: Attachment[],
  update: Attachment,
): Attachment[] {
  const updateLocalId = normalizeText(update.local_id)
  if (!updateLocalId) return attachments

  let didPatch = false
  const nextAttachments = attachments.map((attachment) => {
    if (normalizeText(attachment.local_id) !== updateLocalId) return attachment
    didPatch = true
    const next: Attachment = {
      ...attachment,
      ...update,
      local_id: attachment.local_id || update.local_id,
      ...(attachment.preview_url ? { preview_url: attachment.preview_url } : {}),
      ...(attachment.local_file ? { local_file: attachment.local_file } : {}),
    }

    const transportState = normalizeText(
      (update as { transport_materialization_status?: unknown }).transport_materialization_status
    ).toLowerCase()
    if (transportState && transportState !== 'error') {
      delete next.transport_materialization_error
    }

    const referenceState = normalizeText(
      (update as { reference_upload_status?: unknown }).reference_upload_status
    ).toLowerCase()
    if (referenceState && referenceState !== 'error') {
      delete next.reference_upload_error
    }
    return next
  })

  return didPatch ? nextAttachments : attachments
}

export function mergeAttachmentTransportMaterializationUpdate(
  attachments: Attachment[],
  update: Attachment,
): Attachment[] {
  return mergeAttachmentUpdate(attachments, update)
}

export async function appendLocalAttachmentsFromFiles(args: {
  files: Iterable<File>
  appendAttachment: (attachment: Attachment, index: number) => void | Promise<void>
  updateAttachment?: (attachment: Attachment, index: number) => void | Promise<void>
  materializeForTransport?: boolean
  uploadToReference?: UploadLocalAttachmentToReference
  awaitBackgroundPreparation?: boolean
  yieldEvery?: number
}): Promise<Attachment[]> {
  const queue = Array.isArray(args.files) ? args.files : Array.from(args.files)
  const backgroundQueue: BackgroundTransportQueueItem[] = []
  const referenceQueue: BackgroundReferenceQueueItem[] = []
  const resolvedAttachments: Attachment[] = []
  const shouldStartBackgroundMaterialization =
    args.materializeForTransport === true && typeof args.updateAttachment === 'function'

  await forEachSequential(
    queue,
    async (file, index) => {
      const attachment = buildLocalAttachment(file, index)
      const shouldUploadReference = Boolean(args.uploadToReference)
      const nextAttachment = shouldUploadReference
        ? withReferenceUploadStatus({ ...attachment, reference_ready: false }, 'pending')
        : shouldStartBackgroundMaterialization
          ? markAttachmentTransportMaterializationPending(attachment)
          : attachment
      await args.appendAttachment(nextAttachment, index)
      resolvedAttachments[index] = nextAttachment
      if (shouldUploadReference && args.uploadToReference) {
        referenceQueue.push({ attachment: nextAttachment, index, upload: args.uploadToReference })
      } else if (
        shouldStartBackgroundMaterialization &&
        getAttachmentTransportMaterializationState(nextAttachment) === 'pending'
      ) {
        backgroundQueue.push({ attachment: nextAttachment, index })
      }
    },
    { yieldEvery: args.yieldEvery ?? 1 },
  )

  const updateAttachment = args.updateAttachment
  const preparationTasks: Promise<void>[] = []
  const captureUpdate = async (attachment: Attachment, index: number): Promise<void> => {
    resolvedAttachments[index] = attachment
    await updateAttachment?.(attachment, index)
  }
  if (updateAttachment && referenceQueue.length > 0) {
    preparationTasks.push(scheduleBackgroundReferenceTask(() => runBackgroundReferenceUploads({
      queue: referenceQueue,
      updateAttachment: captureUpdate,
      yieldEvery: args.yieldEvery,
    })))
  }
  if (shouldStartBackgroundMaterialization && backgroundQueue.length > 0 && updateAttachment) {
    preparationTasks.push(scheduleBackgroundTransportTask(() => runBackgroundTransportMaterialization({
      queue: backgroundQueue,
      updateAttachment: captureUpdate,
      yieldEvery: args.yieldEvery,
    })))
  }
  if (args.awaitBackgroundPreparation && preparationTasks.length > 0) {
    await Promise.all(preparationTasks)
  }
  return resolvedAttachments
}

export async function materializeAttachmentForTransport(attachment: Attachment): Promise<Attachment> {
  const existingBase64 = normalizeText(attachment.content_base64)
  if (existingBase64) return markAttachmentTransportMaterializationReady(attachment)
  if (hasReadyAttachmentReference(attachment)) return attachment

  const localFile = attachment.local_file
  if (!isFileLike(localFile)) return attachment

  const contentBase64 = await fileToBase64(localFile)
  return markAttachmentTransportMaterializationReady({
    ...attachment,
    content_base64: contentBase64,
  })
}

export async function materializeAttachmentsForTransport(args: {
  attachments: Iterable<Attachment>
  yieldEvery?: number
}): Promise<Attachment[]> {
  const queue = Array.isArray(args.attachments) ? args.attachments : Array.from(args.attachments)
  const materialized: Attachment[] = []
  await forEachSequential(
    queue,
    async (attachment) => {
      materialized.push(await materializeAttachmentForTransport(attachment))
    },
    { yieldEvery: args.yieldEvery ?? 1 },
  )
  return materialized
}

export function isReferenceUploadBlocking(attachment: Attachment): boolean {
  const state = getAttachmentReferenceUploadState(attachment)
  return state === 'pending' || state === 'uploading' || state === 'error'
}

export function mergeAttachmentReferenceUploadUpdate(
  attachments: Attachment[],
  update: Attachment,
): Attachment[] {
  return mergeAttachmentUpdate(attachments, update)
}

export function getAttachmentReferenceUploadState(
  attachment: Attachment
): AttachmentReferenceUploadState {
  const rawStatus = normalizeText((attachment as { reference_upload_status?: unknown }).reference_upload_status).toLowerCase()
  if (rawStatus === 'pending' || rawStatus === 'uploading' || rawStatus === 'ready' || rawStatus === 'error') {
    return rawStatus
  }
  if ((attachment as { reference_ready?: unknown }).reference_ready === true && resolveAttachmentReference(attachment)) {
    return 'ready'
  }
  return 'idle'
}

export function getReferenceFirstImageUploadState(
  attachment: Attachment
): AttachmentReferenceUploadState {
  return getAttachmentReferenceUploadState(attachment)
}

export function resolveAttachmentPreviewSrc(
  attachment: Pick<Attachment, 'content_base64' | 'mime' | 'type'> & {
    preview_url?: unknown
    url?: unknown
    file_url?: unknown
  }
): string | null {
  const previewUrl = normalizeText(attachment.preview_url)
  if (previewUrl) return previewUrl

  const mime = normalizeText(attachment.mime)
  const type = normalizeText(attachment.type)
  const contentBase64 = normalizeText(attachment.content_base64)
  if (contentBase64) {
    if (contentBase64.startsWith('data:')) return contentBase64
    return `data:${mime || (type.includes('/') ? type : 'application/octet-stream')};base64,${contentBase64}`
  }

  const directUrl = normalizeText(attachment.url || attachment.file_url)
  if (directUrl) return directUrl
  return null
}

export function collectRevocableAttachmentPreviewUrls(
  attachments: Iterable<Attachment | null | undefined>
): string[] {
  const urls = new Set<string>()
  for (const attachment of attachments) {
    const previewUrl = normalizeText(attachment?.preview_url)
    if (!previewUrl.startsWith('blob:')) continue
    urls.add(previewUrl)
  }
  return Array.from(urls)
}

export function revokeAttachmentPreviewUrls(attachments: Iterable<Attachment | null | undefined>): void {
  if (typeof URL === 'undefined' || typeof URL.revokeObjectURL !== 'function') return
  collectRevocableAttachmentPreviewUrls(attachments).forEach((previewUrl) => {
    try {
      URL.revokeObjectURL(previewUrl)
    } catch {
      // Ignore preview URL revoke failures.
    }
  })
}
