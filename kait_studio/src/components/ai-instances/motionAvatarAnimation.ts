const MAX_FRAME_TRANSITION_MS = 250


// Generated companion atlases read more naturally with a calmer hold than
// pixel-art pets. Keep this runtime-side so persisted/older avatar payloads
// receive the same motion quality improvement without a data migration.
export const MOTION_AVATAR_FRAME_HOLD_MULTIPLIER = 1.25

export interface MotionAvatarFrameOffset {
  x: number
  y: number
}

export function motionAvatarFrameOffset(
  offsetsByState: unknown,
  state: string,
  col: number,
): MotionAvatarFrameOffset {
  if (!offsetsByState || typeof offsetsByState !== 'object' || Array.isArray(offsetsByState)) return { x: 0, y: 0 }
  const stateOffsets = (offsetsByState as Record<string, unknown>)[state]
  if (!Array.isArray(stateOffsets)) return { x: 0, y: 0 }
  const value = stateOffsets[col]
  if (!value || typeof value !== 'object' || Array.isArray(value)) return { x: 0, y: 0 }
  const x = (value as Record<string, unknown>).x
  const y = (value as Record<string, unknown>).y
  return {
    x: typeof x === 'number' && Number.isFinite(x) ? x : 0,
    y: typeof y === 'number' && Number.isFinite(y) ? y : 0,
  }
}

export function motionAvatarFrameHoldMs(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return value
  return value * MOTION_AVATAR_FRAME_HOLD_MULTIPLIER
}

export function readMotionAvatarFrameTransitionMs(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return 0
  return Math.min(value, MAX_FRAME_TRANSITION_MS)
}

export function motionAvatarTransitionProgress(elapsedMs: number, durationMs: number): number {
  if (!Number.isFinite(durationMs) || durationMs <= 0) return 1
  const linear = Math.max(0, Math.min(1, elapsedMs / durationMs))
  // Smoothstep avoids the visible velocity jump of a linear alpha hand-off.
  return linear * linear * (3 - 2 * linear)
}

export function motionAvatarEffectiveTransitionMs({
  configuredMs,
  fixedFrame,
  frameHoldMs,
  reducedMotion,
}: {
  configuredMs: number
  fixedFrame: boolean
  frameHoldMs: number
  reducedMotion: boolean
}): number {
  if (reducedMotion || configuredMs <= 0) return 0
  if (fixedFrame) return Math.min(configuredMs, 60)
  if (!Number.isFinite(frameHoldMs) || frameHoldMs <= 0) return 0
  return Math.min(configuredMs, frameHoldMs * 0.4)
}
