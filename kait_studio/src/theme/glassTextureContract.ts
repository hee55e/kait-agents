export const GLASS_TEXTURE_STORAGE_KEY = 'kait-glass-texture-settings'

export const GLASS_TEXTURE_CONTROL_IDS = [
  'depth',
  'blur',
  'saturation',
  'surfaceAlpha',
  'tint',
  'borderAlpha',
  'shadow',
  'glow',
  'noise',
  'grid',
  'radius',
  'accentSoftness',
  'canvasDepth',
] as const

export type GlassTextureControlId = (typeof GLASS_TEXTURE_CONTROL_IDS)[number]

export interface GlassTextureSettings {
  depth: number
  blur: number
  saturation: number
  surfaceAlpha: number
  tint: number
  borderAlpha: number
  shadow: number
  glow: number
  noise: number
  grid: number
  radius: number
  accentSoftness: number
  canvasDepth: number
}

export interface GlassTextureControlDefinition {
  id: GlassTextureControlId
  min: number
  max: number
  step: number
  unit: string
}

const GLASS_TEXTURE_CONTROL_DEFINITION_MAP: Readonly<
  Record<GlassTextureControlId, GlassTextureControlDefinition>
> = Object.freeze({
  depth: { id: 'depth', min: 0, max: 100, step: 1, unit: '%' },
  blur: { id: 'blur', min: 8, max: 60, step: 1, unit: 'px' },
  saturation: { id: 'saturation', min: 100, max: 240, step: 5, unit: '%' },
  surfaceAlpha: { id: 'surfaceAlpha', min: 3, max: 18, step: 1, unit: '%' },
  tint: { id: 'tint', min: 0, max: 24, step: 1, unit: '%' },
  borderAlpha: { id: 'borderAlpha', min: 3, max: 18, step: 1, unit: '%' },
  shadow: { id: 'shadow', min: 0, max: 100, step: 1, unit: '%' },
  glow: { id: 'glow', min: 0, max: 100, step: 1, unit: '%' },
  noise: { id: 'noise', min: 0, max: 8, step: 0.5, unit: '%' },
  grid: { id: 'grid', min: 0, max: 8, step: 0.5, unit: '%' },
  radius: { id: 'radius', min: 14, max: 30, step: 1, unit: 'px' },
  accentSoftness: { id: 'accentSoftness', min: 0, max: 36, step: 1, unit: '%' },
  canvasDepth: { id: 'canvasDepth', min: 0, max: 100, step: 1, unit: '%' },
})

export const GLASS_TEXTURE_CONTROLS: readonly GlassTextureControlDefinition[] = Object.freeze(
  GLASS_TEXTURE_CONTROL_IDS.map((id) => GLASS_TEXTURE_CONTROL_DEFINITION_MAP[id]),
)

export const GLASS_TEXTURE_PRESET_IDS = ['void', 'prism', 'crystal', 'liquid'] as const
export type GlassTexturePresetId = (typeof GLASS_TEXTURE_PRESET_IDS)[number]

export const GLASS_TEXTURE_DEFAULTS: Readonly<GlassTextureSettings> = Object.freeze({
  depth: 48,
  blur: 28,
  saturation: 150,
  surfaceAlpha: 18,
  tint: 4,
  borderAlpha: 10,
  shadow: 38,
  glow: 3,
  noise: 0,
  grid: 0,
  radius: 22,
  accentSoftness: 32,
  canvasDepth: 18,
})

export const GLASS_TEXTURE_PRESETS: Readonly<Record<GlassTexturePresetId, GlassTextureSettings>> =
  Object.freeze({
    void: Object.freeze({
      depth: 48,
      blur: 28,
      saturation: 150,
      surfaceAlpha: 18,
      tint: 4,
      borderAlpha: 10,
      shadow: 38,
      glow: 3,
      noise: 0,
      grid: 0,
      radius: 22,
      accentSoftness: 32,
      canvasDepth: 18,
    }),
    prism: Object.freeze({
      depth: 56,
      blur: 32,
      saturation: 158,
      surfaceAlpha: 18,
      tint: 8,
      borderAlpha: 12,
      shadow: 44,
      glow: 6,
      noise: 0,
      grid: 0,
      radius: 22,
      accentSoftness: 26,
      canvasDepth: 22,
    }),
    crystal: Object.freeze({
      depth: 36,
      blur: 20,
      saturation: 132,
      surfaceAlpha: 16,
      tint: 2,
      borderAlpha: 13,
      shadow: 24,
      glow: 1,
      noise: 0,
      grid: 0,
      radius: 18,
      accentSoftness: 36,
      canvasDepth: 14,
    }),
    liquid: Object.freeze({
      depth: 62,
      blur: 40,
      saturation: 180,
      surfaceAlpha: 14,
      tint: 5,
      borderAlpha: 12,
      shadow: 48,
      glow: 12,
      noise: 1.5,
      grid: 0,
      radius: 26,
      accentSoftness: 22,
      canvasDepth: 24,
    }),
  })

export const GLASS_TEXTURE_ROOT_VARIABLES = [
  '--texture-glass-depth',
  '--texture-glass-blur',
  '--texture-glass-blur-heavy',
  '--texture-glass-saturation',
  '--texture-glass-saturation-heavy',
  '--texture-glass-surface-alpha',
  '--texture-glass-surface-elevated-alpha',
  '--texture-glass-input-alpha',
  '--texture-glass-hover-alpha',
  '--texture-glass-tint-weight',
  '--texture-glass-tint-alpha',
  '--texture-glass-border-alpha',
  '--texture-glass-border-strong-alpha',
  '--texture-glass-highlight-alpha',
  '--texture-glass-shadow-opacity',
  '--texture-glass-shadow-y',
  '--texture-glass-shadow-blur',
  '--texture-glass-ambient-opacity',
  '--texture-glass-ambient-blur',
  '--texture-glass-glow-opacity',
  '--texture-glass-glow-blur',
  '--texture-glass-noise-opacity',
  '--texture-glass-grid-line-opacity',
  '--texture-glass-grid-dot-opacity',
  '--texture-glass-radius-panel',
  '--texture-glass-radius-card',
  '--texture-glass-radius-button',
  '--texture-glass-radius-input',
  '--texture-glass-accent-weight',
  '--texture-glass-accent-hover-weight',
  '--texture-glass-accent-muted-alpha',
  '--texture-glass-accent-glow-alpha',
  '--texture-glass-canvas-vignette-opacity',
  '--texture-glass-shell-spotlight-alpha',
] as const

type GlassTextureStoragePayload = Partial<Record<GlassTextureControlId, unknown>>

function readStoredGlassTextureSettings(): GlassTextureStoragePayload | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = localStorage.getItem(GLASS_TEXTURE_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as unknown
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null
    return parsed as GlassTextureStoragePayload
  } catch {
    return null
  }
}

const clamp = (value: number, min: number, max: number): number => Math.min(max, Math.max(min, value))

const round = (value: number, digits: number = 3): number => {
  const precision = 10 ** digits
  return Math.round(value * precision) / precision
}

export function sanitizeGlassTextureSettings(
  input?: Partial<Record<GlassTextureControlId, unknown>> | null,
): GlassTextureSettings {
  const next = { ...GLASS_TEXTURE_DEFAULTS }

  GLASS_TEXTURE_CONTROLS.forEach(({ id, min, max }) => {
    const raw = input?.[id]
    if (typeof raw !== 'number' || Number.isNaN(raw)) return
    next[id] = clamp(raw, min, max)
  })

  return next
}

export function readInitialGlassTextureSettings(): GlassTextureSettings {
  return sanitizeGlassTextureSettings(readStoredGlassTextureSettings())
}

export function persistGlassTextureSettings(settings: GlassTextureSettings): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(GLASS_TEXTURE_STORAGE_KEY, JSON.stringify(sanitizeGlassTextureSettings(settings)))
  } catch {
    // Persistence is best-effort; runtime variables remain authoritative for this session.
  }
}

export function clearGlassTextureSettingsFromRoot(root: HTMLElement): void {
  GLASS_TEXTURE_ROOT_VARIABLES.forEach((variable) => {
    root.style.removeProperty(variable)
  })
}

export function applyGlassTextureSettingsToRoot(
  root: HTMLElement,
  input?: Partial<GlassTextureSettings> | null,
): GlassTextureSettings {
  const settings = sanitizeGlassTextureSettings(input)

  const depthRatio = settings.depth / 100
  const canvasDepthRatio = settings.canvasDepth / 100
  const shadowRatio = settings.shadow / 100
  const glowRatio = settings.glow / 100
  const softnessRatio = settings.accentSoftness / 100
  const tintRatio = settings.tint / 100

  const surfaceAlpha = round(settings.surfaceAlpha / 100)
  const elevatedAlpha = round(Math.min(0.24, surfaceAlpha + 0.024 + depthRatio * 0.018))
  const inputAlpha = round(Math.min(0.2, surfaceAlpha + 0.018))
  const hoverAlpha = round(Math.min(0.16, surfaceAlpha * 0.75 + 0.036))
  const tintAlpha = round(0.012 + tintRatio * 0.18 + depthRatio * 0.02)
  const borderAlpha = round(settings.borderAlpha / 100)
  const borderStrongAlpha = round(Math.min(0.48, borderAlpha + 0.10 + depthRatio * 0.08))
  const highlightAlpha = round(Math.min(0.72, 0.22 + borderAlpha * 1.6 + depthRatio * 0.14))

  const shadowOpacity = round(0.12 + shadowRatio * 0.15 + depthRatio * 0.08)
  const shadowY = `${round(10 + shadowRatio * 10 + depthRatio * 4, 1)}px`
  const shadowBlur = `${round(24 + shadowRatio * 28 + depthRatio * 14, 1)}px`
  const ambientOpacity = round(0.03 + shadowRatio * 0.05 + canvasDepthRatio * 0.04)
  const ambientBlur = `${round(18 + shadowRatio * 36 + canvasDepthRatio * 18, 1)}px`

  const glowOpacity = round(0.004 + glowRatio * 0.038 + tintRatio * 0.012)
  const glowBlur = `${round(10 + glowRatio * 18 + depthRatio * 6, 1)}px`

  const noiseOpacity = round((settings.noise / 100) * 0.5, 4)
  const gridLineOpacity = round((settings.grid / 100) * 0.32, 4)
  const gridDotOpacity = round((settings.grid / 100) * 0.46, 4)

  const panelRadius = `${settings.radius}px`
  const cardRadius = `${Math.max(12, settings.radius - 4)}px`
  const buttonRadius = `${Math.max(10, settings.radius - 8)}px`
  const inputRadius = `${Math.max(10, settings.radius - 10)}px`

  const accentWeight = `${round(30 + (1 - softnessRatio) * 24 + tintRatio * 10, 1)}%`
  const accentHoverWeight = `${round(36 + (1 - softnessRatio) * 24 + tintRatio * 12, 1)}%`
  const accentMutedAlpha = round(0.04 + (1 - softnessRatio) * 0.02 + tintRatio * 0.03)
  const accentGlowAlpha = round(0.02 + glowRatio * 0.04 + (1 - softnessRatio) * 0.02)

  const canvasVignette = round(0.02 + canvasDepthRatio * 0.06 + shadowRatio * 0.03)
  const shellSpotlight = round(
    canvasDepthRatio * 0.016 + tintRatio * 0.024 + glowRatio * 0.008,
    4,
  )

  root.style.setProperty('--texture-glass-depth', String(settings.depth))
  root.style.setProperty('--texture-glass-blur', `${settings.blur}px`)
  root.style.setProperty(
    '--texture-glass-blur-heavy',
    `${round(settings.blur + 8 + depthRatio * 2.5, 1)}px`,
  )
  root.style.setProperty('--texture-glass-saturation', `${settings.saturation}%`)
  root.style.setProperty(
    '--texture-glass-saturation-heavy',
    `${round(settings.saturation + 6 + depthRatio * 6, 1)}%`,
  )
  root.style.setProperty('--texture-glass-surface-alpha', String(surfaceAlpha))
  root.style.setProperty('--texture-glass-surface-elevated-alpha', String(elevatedAlpha))
  root.style.setProperty('--texture-glass-input-alpha', String(inputAlpha))
  root.style.setProperty('--texture-glass-hover-alpha', String(hoverAlpha))
  root.style.setProperty('--texture-glass-tint-weight', `${settings.tint}%`)
  root.style.setProperty('--texture-glass-tint-alpha', String(tintAlpha))
  root.style.setProperty('--texture-glass-border-alpha', String(borderAlpha))
  root.style.setProperty('--texture-glass-border-strong-alpha', String(borderStrongAlpha))
  root.style.setProperty('--texture-glass-highlight-alpha', String(highlightAlpha))
  root.style.setProperty('--texture-glass-shadow-opacity', String(shadowOpacity))
  root.style.setProperty('--texture-glass-shadow-y', shadowY)
  root.style.setProperty('--texture-glass-shadow-blur', shadowBlur)
  root.style.setProperty('--texture-glass-ambient-opacity', String(ambientOpacity))
  root.style.setProperty('--texture-glass-ambient-blur', ambientBlur)
  root.style.setProperty('--texture-glass-glow-opacity', String(glowOpacity))
  root.style.setProperty('--texture-glass-glow-blur', glowBlur)
  root.style.setProperty('--texture-glass-noise-opacity', String(noiseOpacity))
  root.style.setProperty('--texture-glass-grid-line-opacity', String(gridLineOpacity))
  root.style.setProperty('--texture-glass-grid-dot-opacity', String(gridDotOpacity))
  root.style.setProperty('--texture-glass-radius-panel', panelRadius)
  root.style.setProperty('--texture-glass-radius-card', cardRadius)
  root.style.setProperty('--texture-glass-radius-button', buttonRadius)
  root.style.setProperty('--texture-glass-radius-input', inputRadius)
  root.style.setProperty('--texture-glass-accent-weight', accentWeight)
  root.style.setProperty('--texture-glass-accent-hover-weight', accentHoverWeight)
  root.style.setProperty('--texture-glass-accent-muted-alpha', String(accentMutedAlpha))
  root.style.setProperty('--texture-glass-accent-glow-alpha', String(accentGlowAlpha))
  root.style.setProperty('--texture-glass-canvas-vignette-opacity', String(canvasVignette))
  root.style.setProperty('--texture-glass-shell-spotlight-alpha', String(shellSpotlight))

  return settings
}
