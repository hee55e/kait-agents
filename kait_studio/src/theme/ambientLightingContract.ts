export const AMBIENT_LIGHTING_STORAGE_KEY = 'kait-ambient-lighting'

export interface AmbientLightingSettings {
  mode: 'off' | 'accent' | 'custom'
  top: string
  glow: string
  bottom: string
}

export const DEFAULT_AMBIENT_LIGHTING: Readonly<AmbientLightingSettings> = Object.freeze({
  mode: 'custom',
  top: '#f6e9e5',
  glow: '#f1eaf6',
  bottom: '#e9f3f9',
})

export function sanitizeAmbientLighting(value: unknown): AmbientLightingSettings {
  const input = value && typeof value === 'object' ? value as Partial<AmbientLightingSettings> : {}
  const color = (value: unknown, fallback: string) =>
    typeof value === 'string' && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : fallback
  return {
    mode: input.mode === 'off' || input.mode === 'accent' ? input.mode : 'custom',
    top: color(input.top, DEFAULT_AMBIENT_LIGHTING.top),
    glow: color(input.glow, DEFAULT_AMBIENT_LIGHTING.glow),
    bottom: color(input.bottom, DEFAULT_AMBIENT_LIGHTING.bottom),
  }
}

export function readInitialAmbientLighting(): AmbientLightingSettings {
  try {
    return sanitizeAmbientLighting(JSON.parse(window.localStorage.getItem(AMBIENT_LIGHTING_STORAGE_KEY) || 'null'))
  } catch {
    return { ...DEFAULT_AMBIENT_LIGHTING }
  }
}

export function applyAmbientLightingToRoot(root: HTMLElement, settings: AmbientLightingSettings): void {
  const safe = sanitizeAmbientLighting(settings)
  root.dataset.ambientLighting = safe.mode
  root.style.setProperty('--studio-ambient-custom-top', safe.top)
  root.style.setProperty('--studio-ambient-custom-glow', safe.glow)
  root.style.setProperty('--studio-ambient-custom-bottom', safe.bottom)
}

export function persistAmbientLighting(settings: AmbientLightingSettings): void {
  try {
    window.localStorage.setItem(AMBIENT_LIGHTING_STORAGE_KEY, JSON.stringify(sanitizeAmbientLighting(settings)))
  } catch {
    // The current session remains usable if storage is unavailable.
  }
}
