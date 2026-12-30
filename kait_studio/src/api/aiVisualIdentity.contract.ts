export type AiVisualIdentityVersion = 'v1'

export type AiVisualIdentityRarity = 'common' | 'uncommon' | 'rare' | 'epic' | 'legendary'
export type AiVisualIdentityArchetype = 'Navigator' | 'Archivist' | 'Builder' | 'Sentinel' | 'Conductor' | 'Trickster'
export type AiVisualIdentityElement = 'Circuit' | 'Solar' | 'Lunar' | 'Bloom' | 'Ocean' | 'Void' | 'Ember'
export type AiVisualIdentityAura = 'soft' | 'pulse' | 'scanline' | 'ribbon' | 'spark' | 'glitch'
export type AiVisualIdentityTrailStyle = 'none' | 'soft' | 'ribbon' | 'spark' | 'scanline'
export type AiVisualIdentityClickRippleStyle = 'ring' | 'pulse' | 'spark' | 'scanline'
export type AiVisualIdentityLabelMode = 'initials' | 'name' | 'avatar'

export interface AiVisualIdentitySource {
  anchor: 'ai_instance_id'
  default_projection_version: AiVisualIdentityVersion
  has_override: boolean
}

export interface AiVisualIdentityPalette {
  primary: string
  accent: string
  glow: string
  contrast: string
}

export interface AiVisualIdentityCursor {
  body: 'high_contrast_pointer'
  haloColor: string
  trailStyle: AiVisualIdentityTrailStyle
  clickRippleStyle: AiVisualIdentityClickRippleStyle
  labelMode: AiVisualIdentityLabelMode
}

export interface AiVisualIdentityTraits {
  rarity: AiVisualIdentityRarity
  shiny: boolean
  archetype: AiVisualIdentityArchetype
  element: AiVisualIdentityElement
  aura: AiVisualIdentityAura
}

export interface AiVisualIdentityFingerprint {
  shortCode: string
  label: string
}

export interface AiVisualIdentity {
  ai_instance_id: string
  version: AiVisualIdentityVersion
  source: AiVisualIdentitySource
  palette: AiVisualIdentityPalette
  cursor: AiVisualIdentityCursor
  traits: AiVisualIdentityTraits
  fingerprint: AiVisualIdentityFingerprint
}
