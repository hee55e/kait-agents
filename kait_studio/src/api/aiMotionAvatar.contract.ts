/**
 * One activity -> media binding inside `motion_avatar.slots`.
 *
 * `activity` is an open string on purpose. The renderer never learns what
 * "thinking", "browser" or "corpus" mean: it resolves the activity key to a
 * slot and plays whatever that slot declares, so a new activity needs no schema
 * change. `media: 'atlas'` borrows a sprite row from the parent atlas, which
 * lets a brand-new activity reuse existing art with no new rendering work.
 */
export interface AiMotionSlot {
  activity: string
  media?: 'atlas' | 'video'
  /** Where this slot may be drawn. Defaults to the profile surface. */
  surface?: 'profile' | 'overlay' | 'both'
  /** media='video' clip URL, or media='atlas' atlas URL. */
  asset_url?: string
  /** Still frame shown before video playback (mobile needs this). */
  poster_url?: string
  /** media='atlas' state row borrowed for this activity. */
  state?: string
  loop?: boolean
  muted?: boolean
  label?: string
  [key: string]: unknown
}

export interface AiMotionAvatar {
  format: 'petdex-atlas.v1' | 'motion-slots.v1'
  /**
   * Codex/PetDex atlas contract version. Version 1 is the original 8x9
   * animation atlas. Version 2 adds rows 9-10 with 16 fixed clockwise look
   * directions (000/up through 337.5/up-left).
   */
  spriteVersionNumber?: 1 | 2
  /**
   * Atlas lane. Optional because a slots-only avatar carries no spritesheet;
   * a payload must still provide `asset_url` or at least one slot.
   */
  asset_url?: string
  frame_width?: number
  frame_height?: number
  columns?: number
  rows?: number
  frames_by_row?: Record<string, number>
  state_rows?: Record<string, number>
  /** Per-activity media bindings, resolved by open activity key. */
  slots?: AiMotionSlot[]
  /** Activity resolution chain used when a requested activity has no slot. */
  fallback?: string[]
  loop_ms?: number
  scale?: number
  default_state?: string
  /** Optional per-state frame alignment offsets in frame-local pixels. */
  frame_offsets_by_state?: Record<string, Array<{ x?: number; y?: number }>>
  /** Optional eased alpha hand-off between generated sprite frames. */
  frame_transition_ms?: number
  /** Pointer distance inside which the v2 pet keeps its normal idle loop. */
  look_deadzone_px?: number
  /**
   * Character content region inside each frame cell, in cell-local pixels.
   * PetDex frames pad the character with large transparent margins; drawing the
   * full cell makes the pet look tiny and float in empty space. When set, only
   * this region is sampled and scaled to fill the pet, so the character is
   * cropped tight and grounded. Defaults to the full frame when omitted.
   */
  content_rect?: { x: number; y: number; width: number; height: number }
  /**
   * Per-state, per-frame hold times in milliseconds (the codex pet model).
   * When a state lists durations, each frame uses its own hold instead of a
   * uniform `loop_ms / frameCount`. This is what gives idle a natural breathing
   * rhythm (long rests punctuated by quick movements) rather than a mechanical
   * even cycle. States without an entry fall back to uniform timing.
   * The array length also defines that state's frame count.
   */
  frame_durations_ms?: Record<string, number[]>
  [key: string]: unknown
}
