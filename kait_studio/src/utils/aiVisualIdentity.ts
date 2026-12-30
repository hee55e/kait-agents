import type {
  AIInstance,
  AiVisualIdentity,
  AiVisualIdentityArchetype,
  AiVisualIdentityAura,
  AiVisualIdentityClickRippleStyle,
  AiVisualIdentityElement,
  AiVisualIdentityLabelMode,
  AiVisualIdentityRarity,
  AiVisualIdentityTrailStyle,
} from '../api/aiCore.contract'

export const AI_VISUAL_IDENTITY_PROJECTION_VERSION = 'v1' as const
export const AI_VISUAL_IDENTITY_DIGEST_PREFIX = 'kait.ai_visual_identity'

const CURSOR_TRAIL_STYLES = ['none', 'soft', 'ribbon', 'spark', 'scanline'] as const satisfies readonly AiVisualIdentityTrailStyle[]
const CURSOR_RIPPLE_STYLES = ['ring', 'pulse', 'spark', 'scanline'] as const satisfies readonly AiVisualIdentityClickRippleStyle[]
const CURSOR_LABEL_MODES = ['initials', 'name', 'avatar'] as const satisfies readonly AiVisualIdentityLabelMode[]
const TRAIT_ARCHETYPES = ['Navigator', 'Archivist', 'Builder', 'Sentinel', 'Conductor', 'Trickster'] as const satisfies readonly AiVisualIdentityArchetype[]
const TRAIT_ELEMENTS = ['Circuit', 'Solar', 'Lunar', 'Bloom', 'Ocean', 'Void', 'Ember'] as const satisfies readonly AiVisualIdentityElement[]
const TRAIT_AURAS = ['soft', 'pulse', 'scanline', 'ribbon', 'spark', 'glitch'] as const satisfies readonly AiVisualIdentityAura[]
const RARITY_BUCKETS = [
  ['common', 60],
  ['uncommon', 25],
  ['rare', 10],
  ['epic', 4],
  ['legendary', 1],
] as const satisfies readonly (readonly [AiVisualIdentityRarity, number])[]

const PALETTE_SATURATION = 72
const PALETTE_PRIMARY_LIGHTNESS = 54
const PALETTE_ACCENT_LIGHTNESS = 64
const PALETTE_GLOW_LIGHTNESS = 70
const HEX_COLOR_RE = /^#[0-9a-f]{6}$/

export function normalizeAiInstanceIdForVisualIdentity(aiInstanceId: unknown): string {
  const normalized = String(aiInstanceId || '').trim()
  if (!normalized) {
    throw new Error('ai_instance_id is required for AI visual identity projection')
  }
  return normalized
}

function utf8Bytes(value: string): Uint8Array {
  return new TextEncoder().encode(value)
}

function rotr(value: number, shift: number): number {
  return ((value >>> shift) | (value << (32 - shift))) >>> 0
}

function sha256(input: string | Uint8Array): Uint8Array {
  const bytes = typeof input === 'string' ? utf8Bytes(input) : input
  const bitLength = bytes.length * 8
  const paddedLength = (((bytes.length + 9 + 63) >> 6) << 6)
  const padded = new Uint8Array(paddedLength)
  padded.set(bytes)
  padded[bytes.length] = 0x80
  const view = new DataView(padded.buffer)
  const high = Math.floor(bitLength / 0x100000000)
  const low = bitLength >>> 0
  view.setUint32(paddedLength - 8, high, false)
  view.setUint32(paddedLength - 4, low, false)

  const hash = new Uint32Array([
    0x6a09e667,
    0xbb67ae85,
    0x3c6ef372,
    0xa54ff53a,
    0x510e527f,
    0x9b05688c,
    0x1f83d9ab,
    0x5be0cd19,
  ])
  const k = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5,
    0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
    0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
    0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5,
    0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ])
  const w = new Uint32Array(64)

  for (let offset = 0; offset < padded.length; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(offset + i * 4, false)
    }
    for (let i = 16; i < 64; i += 1) {
      const s0 = (rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)) >>> 0
      const s1 = (rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)) >>> 0
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0
    }

    let a = hash[0]
    let b = hash[1]
    let c = hash[2]
    let d = hash[3]
    let e = hash[4]
    let f = hash[5]
    let g = hash[6]
    let h = hash[7]

    for (let i = 0; i < 64; i += 1) {
      const s1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0
      const ch = ((e & f) ^ (~e & g)) >>> 0
      const temp1 = (h + s1 + ch + k[i] + w[i]) >>> 0
      const s0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0
      const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0
      const temp2 = (s0 + maj) >>> 0
      h = g
      g = f
      f = e
      e = (d + temp1) >>> 0
      d = c
      c = b
      b = a
      a = (temp1 + temp2) >>> 0
    }

    hash[0] = (hash[0] + a) >>> 0
    hash[1] = (hash[1] + b) >>> 0
    hash[2] = (hash[2] + c) >>> 0
    hash[3] = (hash[3] + d) >>> 0
    hash[4] = (hash[4] + e) >>> 0
    hash[5] = (hash[5] + f) >>> 0
    hash[6] = (hash[6] + g) >>> 0
    hash[7] = (hash[7] + h) >>> 0
  }

  const output = new Uint8Array(32)
  const outputView = new DataView(output.buffer)
  for (let i = 0; i < hash.length; i += 1) {
    outputView.setUint32(i * 4, hash[i], false)
  }
  return output
}

export function namespaceDigest(aiInstanceId: unknown, namespace: string): Uint8Array {
  const normalizedAiId = normalizeAiInstanceIdForVisualIdentity(aiInstanceId)
  const normalizedNamespace = String(namespace || '').trim()
  if (!normalizedNamespace) {
    throw new Error('namespace is required for AI visual identity projection')
  }
  return sha256(`${AI_VISUAL_IDENTITY_DIGEST_PREFIX}.${normalizedNamespace}:${normalizedAiId}`)
}

function digestByte(digest: Uint8Array, index: number): number {
  return digest[index % digest.length]
}

function pick<T extends string>(options: readonly T[], digest: Uint8Array, index = 0): T {
  return options[digestByte(digest, index) % options.length]
}

function weightedPick<T extends string>(options: readonly (readonly [T, number])[], digest: Uint8Array, index = 0): T {
  const total = options.reduce((sum, [, weight]) => sum + weight, 0)
  const roll = digestByte(digest, index) % total
  let cursor = 0
  for (const [value, weight] of options) {
    cursor += weight
    if (roll < cursor) return value
  }
  return options[options.length - 1][0]
}

function hslToRgb(hue: number, saturation: number, lightness: number): [number, number, number] {
  const chroma = (1 - Math.abs(2 * lightness - 1)) * saturation
  const huePrime = ((hue % 360) + 360) % 360 / 60
  const x = chroma * (1 - Math.abs((huePrime % 2) - 1))
  let red = 0
  let green = 0
  let blue = 0
  if (huePrime >= 0 && huePrime < 1) {
    red = chroma
    green = x
  } else if (huePrime >= 1 && huePrime < 2) {
    red = x
    green = chroma
  } else if (huePrime >= 2 && huePrime < 3) {
    green = chroma
    blue = x
  } else if (huePrime >= 3 && huePrime < 4) {
    green = x
    blue = chroma
  } else if (huePrime >= 4 && huePrime < 5) {
    red = x
    blue = chroma
  } else if (huePrime >= 5 && huePrime < 6) {
    red = chroma
    blue = x
  }
  const match = lightness - chroma / 2
  return [
    Math.round((red + match) * 255),
    Math.round((green + match) * 255),
    Math.round((blue + match) * 255),
  ]
}

function rgbToHex(rgb: readonly [number, number, number]): string {
  return `#${rgb.map((channel) => Math.max(0, Math.min(255, channel)).toString(16).padStart(2, '0')).join('')}`
}

function hslHex(hue: number, saturationPercent: number, lightnessPercent: number): string {
  return rgbToHex(hslToRgb(hue, saturationPercent / 100, lightnessPercent / 100))
}

function relativeLuminance(hexColor: string): number {
  if (!HEX_COLOR_RE.test(hexColor)) {
    throw new Error(`invalid hex color: ${hexColor}`)
  }
  const channels = [1, 3, 5].map((index) => Number.parseInt(hexColor.slice(index, index + 2), 16) / 255)
  const [red, green, blue] = channels.map((channel) => (
    channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
  ))
  return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue)
}

export function contrastRatio(foreground: string, background: string): number {
  const lighter = Math.max(relativeLuminance(foreground), relativeLuminance(background))
  const darker = Math.min(relativeLuminance(foreground), relativeLuminance(background))
  return (lighter + 0.05) / (darker + 0.05)
}

function digestHex(digest: Uint8Array): string {
  return Array.from(digest, (value) => value.toString(16).padStart(2, '0')).join('')
}

function derivePalette(aiInstanceId: string): AiVisualIdentity['palette'] {
  const digest = namespaceDigest(aiInstanceId, 'palette.v1')
  const hue = ((digest[0] << 8) | digest[1]) % 360
  const accentHue = (hue + 35 + (digestByte(digest, 2) % 49)) % 360
  const glowHue = (hue + 305 + (digestByte(digest, 3) % 43)) % 360
  const palette = {
    primary: hslHex(hue, PALETTE_SATURATION, PALETTE_PRIMARY_LIGHTNESS),
    accent: hslHex(accentHue, PALETTE_SATURATION, PALETTE_ACCENT_LIGHTNESS),
    glow: hslHex(glowHue, PALETTE_SATURATION, PALETTE_GLOW_LIGHTNESS),
    contrast: '#ffffff',
  }
  if (contrastRatio(palette.contrast, '#0b1020') < 4.5) {
    palette.contrast = '#0b1020'
  }
  return palette
}

function deriveCursor(aiInstanceId: string, haloColor: string): AiVisualIdentity['cursor'] {
  const digest = namespaceDigest(aiInstanceId, 'cursor.v1')
  return {
    body: 'high_contrast_pointer',
    haloColor,
    trailStyle: pick(CURSOR_TRAIL_STYLES, digest, 0),
    clickRippleStyle: pick(CURSOR_RIPPLE_STYLES, digest, 1),
    labelMode: pick(CURSOR_LABEL_MODES, digest, 2),
  }
}

function deriveTraits(aiInstanceId: string): AiVisualIdentity['traits'] {
  const digest = namespaceDigest(aiInstanceId, 'traits.v1')
  return {
    rarity: weightedPick(RARITY_BUCKETS, digest, 0),
    shiny: (((digest[1] << 8) | digest[2]) % 100) === 0,
    archetype: pick(TRAIT_ARCHETYPES, digest, 3),
    element: pick(TRAIT_ELEMENTS, digest, 4),
    aura: pick(TRAIT_AURAS, digest, 5),
  }
}

function deriveFingerprint(aiInstanceId: string, traits: AiVisualIdentity['traits']): AiVisualIdentity['fingerprint'] {
  const digest = namespaceDigest(aiInstanceId, 'fingerprint.v1')
  const shortCode = digestHex(sha256(digest)).slice(0, 6).toUpperCase()
  return {
    shortCode,
    label: `${traits.archetype}-${traits.element}-${shortCode}`,
  }
}

export function deriveAiVisualIdentity(aiInstanceId: unknown): AiVisualIdentity {
  const normalizedAiId = normalizeAiInstanceIdForVisualIdentity(aiInstanceId)
  const palette = derivePalette(normalizedAiId)
  const cursor = deriveCursor(normalizedAiId, palette.glow)
  const traits = deriveTraits(normalizedAiId)
  return {
    ai_instance_id: normalizedAiId,
    version: AI_VISUAL_IDENTITY_PROJECTION_VERSION,
    source: {
      anchor: 'ai_instance_id',
      default_projection_version: AI_VISUAL_IDENTITY_PROJECTION_VERSION,
      has_override: false,
    },
    palette,
    cursor,
    traits,
    fingerprint: deriveFingerprint(normalizedAiId, traits),
  }
}

export function getAIInstanceId(ai: { ai_instance_id?: unknown; id?: unknown } | null | undefined): string | null {
  const aiInstanceId = typeof ai?.ai_instance_id === 'string' ? ai.ai_instance_id.trim() : ''
  if (aiInstanceId) return aiInstanceId
  const id = typeof ai?.id === 'string' ? ai.id.trim() : ''
  return id || null
}

function isAiVisualIdentityFor(aiInstanceId: string, value: unknown): value is AiVisualIdentity {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const identity = value as Partial<AiVisualIdentity>
  return (
    identity.ai_instance_id === aiInstanceId &&
    identity.version === AI_VISUAL_IDENTITY_PROJECTION_VERSION &&
    identity.source?.anchor === 'ai_instance_id' &&
    identity.source.default_projection_version === AI_VISUAL_IDENTITY_PROJECTION_VERSION &&
    Boolean(identity.palette?.primary) &&
    Boolean(identity.palette?.accent) &&
    Boolean(identity.palette?.glow) &&
    Boolean(identity.palette?.contrast) &&
    identity.cursor?.body === 'high_contrast_pointer' &&
    Boolean(identity.fingerprint?.shortCode)
  )
}

export function resolveAiVisualIdentity(
  ai: { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown } | null | undefined,
): AiVisualIdentity | null {
  const aiInstanceId = getAIInstanceId(ai)
  if (!aiInstanceId) return null
  if (isAiVisualIdentityFor(aiInstanceId, ai?.visual_identity)) {
    return ai.visual_identity
  }
  return deriveAiVisualIdentity(aiInstanceId)
}

export function resolveAiVisualIdentityById(
  aiInstanceId: unknown,
  aiInstances: readonly { id?: unknown; ai_instance_id?: unknown; visual_identity?: unknown }[] = [],
): AiVisualIdentity | null {
  const normalizedId = typeof aiInstanceId === 'string' ? aiInstanceId.trim() : ''
  if (!normalizedId) return null
  const matched = aiInstances.find((candidate) => getAIInstanceId(candidate) === normalizedId)
  if (!matched) return null
  return resolveAiVisualIdentity(matched)
}
