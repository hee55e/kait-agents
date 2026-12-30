import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'

export type CompanionStatus = 'idle' | 'running' | 'waiting' | 'review' | 'failed'

// The desktop overlay window hugs the character crop. These margins only reserve
// room for the ground shadow and the hover quick-action button — the character
// itself fills the rest, so dragging grabs the pet, not an empty card.
export const OVERLAY_MARGIN_X = 14
export const OVERLAY_MARGIN_TOP = 10
export const OVERLAY_MARGIN_BOTTOM = 22
export const OVERLAY_MIN_W = 120
export const OVERLAY_MIN_H = 150

const DEFAULT_FRAME_W = 192
const DEFAULT_FRAME_H = 208
// scale multiplies the content crop (see readContentRect); 0.9 is the fallback for
// avatars that ship no scale field.
const DEFAULT_SCALE = 0.9
const MIN_SCALE = 0.45
const MAX_SCALE = 1.8

function readFrameWidth(avatar: AiMotionAvatar | null | undefined): number {
  return typeof avatar?.frame_width === 'number' && avatar.frame_width > 0 ? avatar.frame_width : DEFAULT_FRAME_W
}

function readFrameHeight(avatar: AiMotionAvatar | null | undefined): number {
  return typeof avatar?.frame_height === 'number' && avatar.frame_height > 0 ? avatar.frame_height : DEFAULT_FRAME_H
}

export interface MotionAvatarRect {
  x: number
  y: number
  width: number
  height: number
}

// The tight character region inside each frame cell. PetDex frames pad the
// character with big transparent margins, so we sample only this box and scale it
// up — that is what stops the pet from looking small and floating in empty space.
// Falls back to the whole frame when the avatar declares no content_rect.
export function readContentRect(avatar: AiMotionAvatar | null | undefined): MotionAvatarRect {
  const fw = readFrameWidth(avatar)
  const fh = readFrameHeight(avatar)
  const r = avatar?.content_rect
  if (
    r &&
    typeof r.x === 'number' && typeof r.y === 'number' &&
    typeof r.width === 'number' && typeof r.height === 'number' &&
    r.width > 0 && r.height > 0
  ) {
    const x = Math.max(0, Math.min(r.x, fw - 1))
    const y = Math.max(0, Math.min(r.y, fh - 1))
    return { x, y, width: Math.min(r.width, fw - x), height: Math.min(r.height, fh - y) }
  }
  return { x: 0, y: 0, width: fw, height: fh }
}

export function readAvatarScale(avatar: AiMotionAvatar | null | undefined): number {
  const scale = typeof avatar?.scale === 'number' && Number.isFinite(avatar.scale) ? avatar.scale : DEFAULT_SCALE
  return Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale))
}

// Callers that have already resolved the crop (e.g. via the auto-detect hook)
// pass it in; otherwise we fall back to the avatar's explicit/full-frame rect.
export function companionSize(
  avatar: AiMotionAvatar | null | undefined,
  rect: MotionAvatarRect = readContentRect(avatar),
): { width: number; height: number } {
  const scale = readAvatarScale(avatar)
  return {
    width: Math.max(32, Math.round(rect.width * scale)),
    height: Math.max(40, Math.round(rect.height * scale)),
  }
}

export function overlayWindowSize(
  avatar: AiMotionAvatar | null | undefined,
  rect: MotionAvatarRect = readContentRect(avatar),
): { width: number; height: number } {
  const { width, height } = companionSize(avatar, rect)
  return {
    width: Math.max(OVERLAY_MIN_W, width + OVERLAY_MARGIN_X * 2),
    height: Math.max(OVERLAY_MIN_H, height + OVERLAY_MARGIN_TOP + OVERLAY_MARGIN_BOTTOM),
  }
}

export function chooseCompanionState(avatar: AiMotionAvatar | null | undefined, status: CompanionStatus): string {
  if (!avatar) return 'idle'
  const rows = avatar.state_rows || {}
  const preferred = status === 'running'
    ? ['running', 'running-right', 'waiting', 'idle']
    : status === 'waiting'
      ? ['waiting', 'idle']
      : status === 'review'
        ? ['review', 'waving', 'idle']
        : status === 'failed'
          ? ['failed', 'idle']
          : [avatar.default_state || 'idle', 'idle']
  return preferred.find((key) => typeof rows[key] === 'number') || avatar.default_state || 'idle'
}
