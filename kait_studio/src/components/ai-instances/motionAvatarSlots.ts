import type { AiMotionAvatar, AiMotionSlot } from '../../api/aiMotionAvatar.contract'

/**
 * Activity -> motion slot resolution.
 *
 * The renderer never learns what an activity means. It is handed an open
 * activity key ("thinking", "browser", "corpus", anything the runtime or the
 * Owner invents) and asks this module which slot answers for it. That is what
 * keeps the activity vocabulary out of the schema: a new activity is data, not
 * a code change.
 *
 * Resolution order:
 *   1. an exact slot for the requested activity,
 *   2. the avatar's `fallback` chain, in declared order,
 *   3. nothing (the caller keeps whatever it was already showing).
 *
 * `default_state` is deliberately NOT part of this chain. It names an atlas
 * sprite ROW (`state_rows`), and the backend validator enforces exactly that
 * (cognitive_architecture.py: `default_state must exist in state_rows`).
 * Reading it as a slot activity key made one field mean two things, so any
 * activity without a slot silently played the resting slot and the Owner's
 * per-activity distinction disappeared. A slots avatar that wants a resting
 * motion declares it in `fallback` instead, which is what that field is for.
 */
export function resolveMotionSlot(
  avatar: AiMotionAvatar | null | undefined,
  activity: string | null | undefined,
): AiMotionSlot | null {
  if (!avatar) return null
  const slots = Array.isArray(avatar.slots) ? avatar.slots : []
  if (!slots.length) return null

  const byActivity = new Map<string, AiMotionSlot>()
  for (const slot of slots) {
    const key = typeof slot?.activity === 'string' ? slot.activity.trim() : ''
    if (!key || byActivity.has(key)) continue
    byActivity.set(key, slot)
  }
  if (!byActivity.size) return null

  const requested = typeof activity === 'string' ? activity.trim() : ''
  if (requested) {
    const direct = byActivity.get(requested)
    if (direct) return direct
  }

  const fallback = Array.isArray(avatar.fallback) ? avatar.fallback : []
  for (const candidate of fallback) {
    const key = typeof candidate === 'string' ? candidate.trim() : ''
    if (!key) continue
    const slot = byActivity.get(key)
    if (slot) return slot
  }

  return null
}

/**
 * Whether a slot may be drawn on a given surface. A slot that declares no
 * surface belongs to the profile surface only: the desktop overlay hugs a
 * transparent character crop, and a square video would show its background.
 */
export function motionSlotFitsSurface(
  slot: AiMotionSlot | null | undefined,
  surface: 'profile' | 'overlay',
): boolean {
  if (!slot) return false
  const declared = slot.surface ?? 'profile'
  if (declared === 'both') return true
  return declared === surface
}

/**
 * The media lane a slot renders through. `atlas` borrows a sprite row from the
 * parent atlas so a new activity can reuse existing art with no new work.
 */
export function motionSlotMedia(slot: AiMotionSlot | null | undefined): 'atlas' | 'video' | null {
  if (!slot) return null
  if (slot.media === 'atlas') return slot.state ? 'atlas' : null
  if (slot.media === 'video') return slot.asset_url ? 'video' : null
  // Unset media: infer from what the slot actually carries.
  if (slot.asset_url) return 'video'
  if (slot.state) return 'atlas'
  return null
}

/** True when the avatar can render something through either lane. */
export function hasRenderableMotion(avatar: AiMotionAvatar | null | undefined): boolean {
  if (!avatar) return false
  if (typeof avatar.asset_url === 'string' && avatar.asset_url.trim()) return true
  const slots = Array.isArray(avatar.slots) ? avatar.slots : []
  return slots.some((slot) => motionSlotMedia(slot) !== null)
}

/**
 * Which slot the stage should draw, given what it drew last time.
 *
 * Removing `default_state` from the resolution chain fixed the overload but
 * opened a hole: an atlas avatar still has the canvas underneath, while a
 * slots-only avatar has nothing, so an activity with no slot would blank the
 * stage. The documented contract is that the caller keeps whatever it was
 * already showing, so that is what this does for slots-only avatars only.
 *
 * Holding the previous slot for an atlas avatar would freeze the pet on a
 * stale motion, so there the canvas keeps the stage instead.
 *
 * This does NOT reintroduce the overload: it never reads `default_state`.
 *
 * The previous slot is remembered by its ACTIVITY KEY, not by object identity.
 * The desktop overlay receives a freshly deserialized payload on every push, so
 * an identity check would never match there and the hold would be dead code.
 */
export function pickMotionSlotForStage(args: {
  avatar: AiMotionAvatar | null | undefined
  activity: string | null | undefined
  surface: 'profile' | 'overlay'
  previousActivity: string | null
}): AiMotionSlot | null {
  const { avatar, activity, surface, previousActivity } = args
  const usable = (slot: AiMotionSlot | null | undefined): AiMotionSlot | null =>
    slot && motionSlotFitsSurface(slot, surface) && motionSlotMedia(slot) ? slot : null

  const resolved = usable(resolveMotionSlot(avatar, activity))
  if (resolved) return resolved

  const hasAtlas = typeof avatar?.asset_url === 'string' && avatar.asset_url.trim().length > 0
  if (hasAtlas) return null

  if (previousActivity) {
    const held = usable(resolveMotionSlot(avatar, previousActivity))
    if (held) return held
  }

  // Deterministic last resort so a slots-only avatar is never blank.
  const slots = Array.isArray(avatar?.slots) ? avatar.slots : []
  for (const slot of slots) {
    const candidate = usable(slot)
    if (candidate) return candidate
  }
  return null
}
