import type { BoardAggregate, BoardAttachment, BoardFrame, BoardPatchOperation } from './boardTypes'

const REVIEW = 'studio_visual_review_v1'
const MEMO_LIMIT = 180
export { MEMO_LIMIT }

export const REVIEW_IMAGE_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/avif'])
const ASSET_REF = /^(?:assets:\/\/runtime\/image\/|\/?api\/v1\/image-search\/assets\/)([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/

type Pin = { attachmentId: string; frameId: string | null; assetId: string; version: string; mediaType: string }
export type ReviewImage = { pin: Pin; title: string }
type Approval = { pin: Pin; basisRevision: number }
export type Review = { reference: Pin; current: Pin; memo: string; approved: Approval | null }
export type ReviewState = { kind: 'new' } | { kind: 'invalid' } | { kind: 'ready'; frame: BoardFrame; review: Review }

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function readPin(value: unknown): Pin | null {
  const p = record(value)
  if (!p || typeof p.attachmentId !== 'string' || !p.attachmentId || (p.frameId !== null && typeof p.frameId !== 'string') ||
    typeof p.assetId !== 'string' || !ASSET_REF.test(`assets://runtime/image/${p.assetId}`) ||
    typeof p.version !== 'string' || typeof p.mediaType !== 'string' || !REVIEW_IMAGE_TYPES.has(p.mediaType)) return null
  return { attachmentId: p.attachmentId, frameId: p.frameId, assetId: p.assetId, version: p.version, mediaType: p.mediaType }
}

export function readReview(board: BoardAggregate): ReviewState {
  if (board.truncated || board.projection !== 'full') return { kind: 'invalid' }
  const frames = board.frames.filter((f) => f.custom_type === REVIEW || Object.hasOwn(f.content, REVIEW))
  if (!frames.length) return { kind: 'new' }
  if (frames.length !== 1 || frames[0].frame_type !== 'decision' || frames[0].custom_type !== REVIEW) return { kind: 'invalid' }
  const frame = frames[0]
  const body = record(frame.content[REVIEW])
  const reference = readPin(body?.reference)
  const current = readPin(body?.current)
  const approvedBody = record(body?.approved)
  const approvedPin = readPin(approvedBody?.pin)
  const basisRevision = approvedBody?.basisRevision
  const approved = approvedPin && typeof basisRevision === 'number' && Number.isSafeInteger(basisRevision) &&
    basisRevision > 0 && basisRevision < board.current_revision ? { pin: approvedPin, basisRevision } : null
  if (!body || !reference || !current || reference.assetId === current.assetId ||
    typeof body.memo !== 'string' || body.memo.length > MEMO_LIMIT || (body.approved !== null && !approved) ||
    approved?.pin.assetId === reference.assetId) return { kind: 'invalid' }
  return { kind: 'ready', frame, review: { reference, current, memo: body.memo, approved } }
}

function asImage(board: BoardAggregate, a: BoardAttachment): ReviewImage | null {
  const assetId = ASSET_REF.exec(a.ref_id)?.[1]
  const mediaType = a.media_type?.trim().toLowerCase()
  const frame = board.frames.find((f) => f.frame_id === a.frame_id)
  if (a.board_id !== board.board_id || a.attachment_kind !== 'asset' || a.role === 'thumbnail' || a.role === 'snapshot' ||
    !assetId || !mediaType || !REVIEW_IMAGE_TYPES.has(mediaType) || (a.frame_id && !frame)) return null
  return {
    pin: { attachmentId: a.attachment_id, frameId: a.frame_id, assetId, version: a.ref_version ?? '', mediaType },
    title: a.label || frame?.title || a.attachment_id,
  }
}

export function listReviewImages(board: BoardAggregate): ReviewImage[] {
  return board.attachments.flatMap((a) => {
    const image = asImage(board, a)
    return image ? [image] : []
  })
}

export function samePin(a: Pin, b: Pin): boolean {
  return a.attachmentId === b.attachmentId && a.frameId === b.frameId && a.assetId === b.assetId &&
    a.version === b.version && a.mediaType === b.mediaType
}

export function resolveReviewImage(images: ReviewImage[], pin: Pin | null): ReviewImage | null {
  return (pin && images.find((image) => samePin(pin, image.pin))) || null
}

export function reviewOperation(state: ReviewState, review: Review, title: string): BoardPatchOperation {
  if (state.kind === 'invalid') throw new Error('Cannot edit an invalid review frame')
  if (state.kind === 'new') return {
    op: 'add', entity: 'frame', value: { frame_type: 'decision', custom_type: REVIEW, title, content: { [REVIEW]: review } },
  }
  return {
    op: 'update', entity: 'frame', id: state.frame.frame_id, if_entity_revision: state.frame.entity_revision,
    patch: { content: { ...state.frame.content, [REVIEW]: review } },
  }
}
