export function isCurrentAriaMotionAvatarAssetUrl(value: unknown): boolean {
  return typeof value === 'string' && value.includes('aria_motion_avatar_v2_20260713.webp')
}


export function isLegacyAriaMotionAvatarAssetUrl(value: unknown): boolean {
  if (typeof value !== 'string') return false
  return value.includes('aria_motion_avatar_standard_v2.png')
    || value.includes('aria_spritesheet.webp')
    || value.includes('aria_petdex_6x9_padded_atlas.png')
    || value.includes('aria_petdex_spritesheet.png')
    || value.includes('aria_petdex_spritesheet_transparent.png')
}
