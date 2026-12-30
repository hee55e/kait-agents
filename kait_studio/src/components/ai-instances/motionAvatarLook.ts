import type { AiMotionAvatar } from '../../api/aiMotionAvatar.contract'

export interface MotionAvatarPoint {
  x: number
  y: number
}

export interface MotionAvatarLookFrame {
  row: 9 | 10
  col: number
  index: number
  direction: string
}

export const MOTION_AVATAR_LOOK_STEP_DEGREES = 22.5
export const MOTION_AVATAR_DEFAULT_LOOK_DEADZONE_PX = 56

export const MOTION_AVATAR_LOOK_DIRECTIONS = [
  '000',
  '022.5',
  '045',
  '067.5',
  '090',
  '112.5',
  '135',
  '157.5',
  '180',
  '202.5',
  '225',
  '247.5',
  '270',
  '292.5',
  '315',
  '337.5',
] as const

export function supportsMotionAvatarLook(avatar: AiMotionAvatar | null | undefined): boolean {
  return avatar?.spriteVersionNumber === 2
    && Number(avatar.columns) >= 8
    && Number(avatar.rows) >= 11
}

export function readMotionAvatarLookDeadzone(avatar: AiMotionAvatar | null | undefined): number {
  const value = avatar?.look_deadzone_px
  return typeof value === 'number' && Number.isFinite(value) && value >= 0
    ? value
    : MOTION_AVATAR_DEFAULT_LOOK_DEADZONE_PX
}

/**
 * Resolve a hatch-pet v2 fixed look cell. Angles use screen-clock semantics:
 * 000 is up, 090 is screen-right, 180 is down, and 270 is screen-left.
 */
export function motionAvatarLookFrameForAngle(angleDegrees: number): MotionAvatarLookFrame {
  const finiteAngle = Number.isFinite(angleDegrees) ? angleDegrees : 0
  const normalized = ((finiteAngle % 360) + 360) % 360
  const index = Math.round(normalized / MOTION_AVATAR_LOOK_STEP_DEGREES) % 16
  return {
    row: index < 8 ? 9 : 10,
    col: index % 8,
    index,
    direction: MOTION_AVATAR_LOOK_DIRECTIONS[index],
  }
}

export function motionAvatarLookFrameForTarget(
  origin: MotionAvatarPoint,
  target: MotionAvatarPoint,
  deadzonePx = MOTION_AVATAR_DEFAULT_LOOK_DEADZONE_PX,
): MotionAvatarLookFrame | null {
  const dx = target.x - origin.x
  const dy = target.y - origin.y
  const distance = Math.hypot(dx, dy)
  if (!Number.isFinite(distance) || distance <= Math.max(0, deadzonePx)) return null

  // atan2(dx, -dy) rotates normal screen coordinates so 0deg points up and
  // positive angles advance clockwise, matching hatch-pet v2 row ordering.
  const angle = Math.atan2(dx, -dy) * (180 / Math.PI)
  return motionAvatarLookFrameForAngle(angle)
}

export function sameMotionAvatarLookFrame(
  left: MotionAvatarLookFrame | null,
  right: MotionAvatarLookFrame | null,
): boolean {
  return left?.row === right?.row && left?.col === right?.col
}
