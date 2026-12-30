import { stableComparablePayloadSignature } from '../../../../utils/chatComparablePayload'

export interface AttachmentInput {
  type: string
  id?: string
  attachment_id?: string
  attachmentId?: string
  file_id?: string
  openai_file_id?: string
  asset_id?: string
  assetId?: string
  mime?: string
  content_base64?: string
  filename?: string
  preview_url?: string
  local_file?: File
  [key: string]: unknown
}

type UserInputPart = {
  type?: string
  text?: string
  mime_type?: string
  mime?: string
  data?: string
  content_base64?: string
  base64?: string
  content?: string
  filename?: string
  file_name?: string
  file_url?: string
  reference?: string
  id?: string
  attachment_id?: string
  attachmentId?: string
  file_id?: string
  openai_file_id?: string
  asset_id?: string
  assetId?: string
  audio_url?: string
  video_url?: string
  url?: string
  video_window?: unknown
  image_url?: { url?: string } | string | null
}

function isTextLikePart(part: UserInputPart): boolean {
  return part.type === 'text' && typeof part.text === 'string' && part.text.trim().length > 0
}

function isImageLikePart(part: UserInputPart): boolean {
  const type = typeof part.type === 'string' ? part.type : ''
  if (type === 'image' || type === 'image_url') return true
  if (type === 'inline_data') {
    const mime = typeof part.mime_type === 'string'
      ? part.mime_type
      : typeof part.mime === 'string'
        ? part.mime
        : ''
    return mime.startsWith('image/')
  }
  if (type === 'file') {
    const mime = typeof part.mime_type === 'string'
      ? part.mime_type
      : typeof part.mime === 'string'
        ? part.mime
        : ''
    if (mime.startsWith('image/')) return true
  }
  return false
}

export function reorderImageLikePartsBeforeText<T extends UserInputPart>(parts: T[]): T[] {
  const imageParts: T[] = []
  const textParts: T[] = []
  const reorderableIndices: number[] = []

  parts.forEach((part, index) => {
    if (isImageLikePart(part)) {
      imageParts.push(part)
      reorderableIndices.push(index)
      return
    }
    if (isTextLikePart(part)) {
      textParts.push(part)
      reorderableIndices.push(index)
    }
  })

  if (imageParts.length === 0 || textParts.length === 0) {
    return parts
  }

  const reorderedParts = [...parts]
  const replacements = [...imageParts, ...textParts]
  reorderableIndices.forEach((index, replacementIndex) => {
    reorderedParts[index] = replacements[replacementIndex] as T
  })
  return reorderedParts
}

function normalizeAndReorderPayloadParts(messagePayload: string | unknown[]): UserInputPart[] {
  return reorderImageLikePartsBeforeText(normalizePayloadParts(messagePayload))
}

function normalizeAndReorderCombinedParts(
  messagePayload: string | unknown[],
  attachments: AttachmentInput[]
): UserInputPart[] {
  const payloadParts = normalizeAndReorderPayloadParts(messagePayload)
  const attachmentParts = attachments
    .map((attachment) => attachmentToUserInputPart(attachment))
    .filter((part): part is UserInputPart => part !== null)
  return reorderImageLikePartsBeforeText([...payloadParts, ...attachmentParts])
}

function inferAttachmentTypeFromMime(mime?: string): string {
  if (!mime) return 'file'
  if (mime.startsWith('image/')) return 'image'
  if (mime.startsWith('audio/')) return 'audio'
  if (mime.startsWith('video/')) return 'video'
  return 'file'
}

function inferAttachmentTypeFromFilename(filename?: string): string {
  if (!filename) return 'file'
  const lower = filename.toLowerCase()
  if (/\.(png|jpe?g|gif|webp|bmp|svg|ico|heic|heif)$/.test(lower)) return 'image'
  if (/\.(mp3|wav|m4a|aac|ogg|flac|weba)$/.test(lower)) return 'audio'
  if (/\.(mp4|mov|avi|mkv|webm|m4v)$/.test(lower)) return 'video'
  return 'file'
}

function normalizeDeclaredAttachmentType(type?: string): string | undefined {
  if (!type) return undefined
  if (type.includes('/')) return undefined
  if (type === 'image_url') return 'image'
  if (type === 'audio_url') return 'audio'
  if (type === 'video_url') return 'video'
  if (type === 'file_url') return 'file'
  return type
}

function inferAttachmentType(mime?: string, filename?: string, declaredType?: string): string {
  const normalizedDeclared = normalizeDeclaredAttachmentType(declaredType)
  if (normalizedDeclared && normalizedDeclared !== 'inline_data') {
    return normalizedDeclared
  }
  const byMime = inferAttachmentTypeFromMime(mime)
  if (byMime !== 'file') return byMime
  return inferAttachmentTypeFromFilename(filename)
}

function buildSegmentPartKey(part: UserInputPart): string {
  return stableComparablePayloadSignature(part)
}

function readStringField(source: Record<string, unknown>, key: string): string | undefined {
  const value = source[key]
  return typeof value === 'string' && value.trim().length > 0 ? value : undefined
}

function identityFields(source: Record<string, unknown>): Partial<UserInputPart> {
  const id = readStringField(source, 'id')
  const attachmentId = readStringField(source, 'attachment_id') ?? readStringField(source, 'attachmentId')
  const fileId = readStringField(source, 'file_id') ?? readStringField(source, 'openai_file_id')
  const assetId = readStringField(source, 'asset_id') ?? readStringField(source, 'assetId')
  return {
    ...(id ? { id } : {}),
    ...(attachmentId ? { attachment_id: attachmentId } : {}),
    ...(fileId ? { file_id: fileId } : {}),
    ...(assetId ? { asset_id: assetId } : {}),
  }
}

function normalizePayloadPart(raw: unknown): UserInputPart | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const part = raw as AttachmentInput
  const identity = identityFields(part)
  const type = typeof part.type === 'string' ? part.type : ''
  const filename = typeof part.filename === 'string'
    ? part.filename
    : typeof part.file_name === 'string'
      ? part.file_name
      : undefined
  const mime = typeof part.mime_type === 'string'
    ? part.mime_type
    : typeof part.mime === 'string'
      ? part.mime
      : undefined
  const reference =
    typeof part.file_url === 'string'
      ? part.file_url
      : typeof part.reference === 'string'
        ? part.reference
        : typeof part.url === 'string'
          ? part.url
          : undefined
  const videoWindow = part.video_window && typeof part.video_window === 'object'
    ? part.video_window
    : undefined

  if (type === 'text') {
    const text = typeof part.text === 'string' ? part.text : ''
    return text.trim().length > 0 ? { type: 'text', text } : null
  }

  if (type === 'inline_data') {
    const data = typeof part.data === 'string'
      ? part.data
      : typeof part.content_base64 === 'string'
        ? part.content_base64
        : typeof part.base64 === 'string'
          ? part.base64
          : typeof part.content === 'string'
            ? part.content
            : undefined
    if (!mime && !filename && !data) return null
    return {
      type: 'inline_data',
      ...identity,
      ...(mime ? { mime_type: mime } : {}),
      ...(filename ? { filename, file_name: filename } : {}),
      ...(data ? { data } : {}),
    }
  }

  if (type === 'image_url') {
    const imagePayload = part.image_url
    const imageUrl = typeof imagePayload === 'object' && imagePayload !== null && typeof (imagePayload as { url?: unknown }).url === 'string'
      ? (imagePayload as { url: string }).url
      : reference
    if (!imageUrl) return null
    return {
      type: 'image_url',
      ...identity,
      image_url: { url: imageUrl },
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      reference: imageUrl,
    }
  }

  if (type === 'audio' || type === 'audio_url') {
    const audioUrl = typeof part.audio_url === 'string' ? part.audio_url : reference
    if (!audioUrl) return null
    return {
      type: 'audio',
      ...identity,
      audio_url: audioUrl,
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      reference: audioUrl,
    }
  }

  if (type === 'video' || type === 'video_url') {
    const videoUrl = typeof part.video_url === 'string' ? part.video_url : reference
    if (!videoUrl) return null
    return {
      type: 'video',
      ...identity,
      video_url: videoUrl,
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      ...(videoWindow ? { video_window: videoWindow } : {}),
      reference: videoUrl,
    }
  }

  if (type === 'file' || filename || mime || reference) {
    if (!filename && !mime && !reference) return null
    return {
      type: 'file',
      ...identity,
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      ...(reference ? { file_url: reference, reference } : {}),
      ...(videoWindow ? { video_window: videoWindow } : {}),
    }
  }

  return null
}

function normalizePayloadParts(messagePayload: string | unknown[]): UserInputPart[] {
  if (typeof messagePayload === 'string') {
    return messagePayload.trim().length > 0 ? [{ type: 'text', text: messagePayload }] : []
  }

  if (!Array.isArray(messagePayload)) return []

  return messagePayload
    .map((part) => normalizePayloadPart(part))
    .filter((part): part is UserInputPart => part !== null)
}

function attachmentToUserInputPart(attachment: AttachmentInput): UserInputPart | null {
  const filename = typeof attachment.filename === 'string' ? attachment.filename : undefined
  const mime = typeof attachment.mime === 'string' ? attachment.mime : undefined
  const url = typeof attachment.url === 'string' ? attachment.url : undefined
  const contentBase64 = typeof attachment.content_base64 === 'string' ? attachment.content_base64 : undefined
  const declaredType = typeof attachment.type === 'string' ? attachment.type : undefined
  const kind = inferAttachmentType(mime, filename, declaredType)
  const identity = identityFields(attachment)

  if ((kind === 'image' || kind === 'audio' || kind === 'video') && contentBase64) {
    return {
      type: 'inline_data',
      ...identity,
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      data: contentBase64,
    }
  }
  if (kind === 'image' && url) {
    return {
      type: 'image_url',
      ...identity,
      image_url: { url },
      filename,
      mime_type: mime,
    }
  }
  if (kind === 'audio' && url) {
    return {
      type: 'audio',
      ...identity,
      audio_url: url,
      filename,
      mime_type: mime,
    }
  }
  if (kind === 'video' && url) {
    return {
      type: 'video',
      ...identity,
      video_url: url,
      filename,
      mime_type: mime,
    }
  }
  if (filename || mime || url) {
    return {
      type: 'file',
      ...identity,
      ...(filename ? { filename, file_name: filename } : {}),
      ...(mime ? { mime_type: mime } : {}),
      ...(url ? { file_url: url, reference: url } : {}),
    }
  }
  return null
}

export function buildUserInputSegments(
  messagePayload: string | unknown[],
  attachments: AttachmentInput[]
): Array<Record<string, unknown>> {
  const segmentParts: UserInputPart[] = []
  const seen = new Set<string>()
  const appendPart = (part: UserInputPart | null): void => {
    if (!part) return
    const key = buildSegmentPartKey(part)
    if (seen.has(key)) return
    seen.add(key)
    segmentParts.push(part)
  }

  normalizeAndReorderCombinedParts(messagePayload, attachments).forEach((part) => {
    appendPart(part)
  })

  if (segmentParts.length === 0) return []
  return [{ type: 'content', content: segmentParts }]
}
