export const ACCENT_STORAGE_KEY = 'kait-accent-color'
export const CUSTOM_ACCENT_STORAGE_KEY = 'kait-custom-accent-color'

export const ACCENT_VALUES = [
  'neutral',
  'blue',
  'sky',
  'cyan',
  'teal',
  'emerald',
  'lime',
  'gold',
  'amber',
  'orange',
  'red',
  'rose',
  'pink',
  'fuchsia',
  'purple',
  'violet',
  'indigo',
  'slate',
  'custom',
] as const

export type AccentMode = (typeof ACCENT_VALUES)[number]
export type AccentPresetMode = Exclude<AccentMode, 'custom'>

export interface AccentPresetDefinition {
  id: AccentPresetMode
  name: string
  color: string
  description: string
  primary: string
  hover: string
}

export const ACCENT_PRESETS: readonly AccentPresetDefinition[] = Object.freeze([
  { id: 'neutral', name: 'Neutral', color: '#767676', description: 'No accent tint, adapts to theme', primary: 'oklch(0.5658 0.0004 281.8)', hover: 'oklch(0.4858 0.0004 281.8)' },
  { id: 'blue', name: 'Blue', color: '#3B82F6', description: 'Professional & Calm', primary: 'oklch(0.623 0.185 259.7)', hover: 'oklch(0.553 0.185 259.7)' },
  { id: 'sky', name: 'Sky', color: '#0EA5E9', description: 'Bright & Airy', primary: 'oklch(0.685 0.145 236.6)', hover: 'oklch(0.615 0.145 236.6)' },
  { id: 'cyan', name: 'Cyan', color: '#06B6D4', description: 'Tech & Cool', primary: 'oklch(0.715 0.124 213.9)', hover: 'oklch(0.645 0.124 213.9)' },
  { id: 'teal', name: 'Teal', color: '#14B8A6', description: 'Fresh & Natural', primary: 'oklch(0.704 0.123 181.0)', hover: 'oklch(0.634 0.123 181.0)' },
  { id: 'emerald', name: 'Emerald', color: '#10B981', description: 'Nature & Balanced', primary: 'oklch(0.696 0.150 161.4)', hover: 'oklch(0.626 0.150 161.4)' },
  { id: 'lime', name: 'Lime', color: '#84CC16', description: 'Fresh & Lively', primary: 'oklch(0.768 0.205 130.6)', hover: 'oklch(0.698 0.205 130.6)' },
  { id: 'gold', name: 'Gold', color: '#EAB308', description: 'Premium & Luxurious', primary: 'oklch(0.795 0.159 86.0)', hover: 'oklch(0.725 0.159 86.0)' },
  { id: 'amber', name: 'Amber', color: '#F59E0B', description: 'Warm & Inviting', primary: 'oklch(0.769 0.161 69.6)', hover: 'oklch(0.699 0.161 69.6)' },
  { id: 'orange', name: 'Orange', color: '#F97316', description: 'Energetic & Bold', primary: 'oklch(0.705 0.182 46.3)', hover: 'oklch(0.635 0.182 46.3)' },
  { id: 'red', name: 'Red', color: '#EF4444', description: 'Bold & Powerful', primary: 'oklch(0.637 0.205 23.5)', hover: 'oklch(0.567 0.205 23.5)' },
  { id: 'rose', name: 'Rose', color: '#F43F5E', description: 'Playful & Warm', primary: 'oklch(0.645 0.214 14.6)', hover: 'oklch(0.575 0.214 14.6)' },
  { id: 'pink', name: 'Pink', color: '#EC4899', description: 'Soft & Playful', primary: 'oklch(0.656 0.213 352.6)', hover: 'oklch(0.586 0.213 352.6)' },
  { id: 'fuchsia', name: 'Fuchsia', color: '#D946EF', description: 'Vibrant & Electric', primary: 'oklch(0.667 0.262 321.4)', hover: 'oklch(0.597 0.262 321.4)' },
  { id: 'purple', name: 'Purple', color: '#8B5CF6', description: 'Creative & Modern', primary: 'oklch(0.606 0.219 292.8)', hover: 'oklch(0.536 0.219 292.8)' },
  { id: 'violet', name: 'Violet', color: '#7C3AED', description: 'Royal & Elegant', primary: 'oklch(0.541 0.247 293.0)', hover: 'oklch(0.471 0.247 293.0)' },
  { id: 'indigo', name: 'Indigo', color: '#6366F1', description: 'Deep & Sophisticated', primary: 'oklch(0.585 0.202 277.2)', hover: 'oklch(0.515 0.202 277.2)' },
  { id: 'slate', name: 'Slate', color: '#64748B', description: 'Neutral & Professional', primary: 'oklch(0.554 0.040 257.4)', hover: 'oklch(0.484 0.040 257.4)' },
])

export const DEFAULT_ACCENT: AccentPresetMode = 'blue'
export const DEFAULT_CUSTOM_ACCENT = '#3B82F6'

const ACCENT_VALUE_SET = new Set<AccentMode>(ACCENT_VALUES)
const ACCENT_PRESET_MAP: Readonly<Record<AccentPresetMode, AccentPresetDefinition>> = Object.freeze(
  Object.fromEntries(ACCENT_PRESETS.map((preset) => [preset.id, preset])) as Record<AccentPresetMode, AccentPresetDefinition>
)
const HEX_COLOR_RE = /^#([a-f\d]{6})$/i

export function getAccentPreset(accent: AccentPresetMode): AccentPresetDefinition {
  return ACCENT_PRESET_MAP[accent] ?? ACCENT_PRESET_MAP[DEFAULT_ACCENT]
}

export function isAccentMode(value: unknown): value is AccentMode {
  return typeof value === 'string' && ACCENT_VALUE_SET.has(value as AccentMode)
}

export function isAccentHex(value: unknown): value is string {
  return typeof value === 'string' && HEX_COLOR_RE.test(value)
}

export function readInitialAccent(): AccentMode {
  if (typeof window === 'undefined') return DEFAULT_ACCENT
  const stored = localStorage.getItem(ACCENT_STORAGE_KEY)
  return isAccentMode(stored) ? stored : DEFAULT_ACCENT
}

export function readInitialCustomAccent(): string {
  if (typeof window === 'undefined') return DEFAULT_CUSTOM_ACCENT
  const stored = localStorage.getItem(CUSTOM_ACCENT_STORAGE_KEY)
  return isAccentHex(stored) ? stored : DEFAULT_CUSTOM_ACCENT
}

export interface RuntimeAccentState {
  accent: AccentMode
  customColor: string
}

export function readRuntimeAccentState(root: HTMLElement): RuntimeAccentState {
  const attributeAccent = root.getAttribute('data-accent')
  const accent = isAccentMode(attributeAccent) ? attributeAccent : DEFAULT_ACCENT

  const inlineCustomColor = root.style.getPropertyValue('--custom-accent-color').trim()
  const computedCustomColor = typeof window !== 'undefined'
    ? getComputedStyle(root).getPropertyValue('--custom-accent-color').trim()
    : ''
  const customColor = isAccentHex(inlineCustomColor)
    ? inlineCustomColor
    : isAccentHex(computedCustomColor)
      ? computedCustomColor
      : DEFAULT_CUSTOM_ACCENT

  return { accent, customColor }
}

export function persistAccent(accent: AccentMode): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(ACCENT_STORAGE_KEY, accent)
}

export function persistCustomAccent(color: string): void {
  if (typeof window === 'undefined') return
  if (!isAccentHex(color)) {
    localStorage.removeItem(CUSTOM_ACCENT_STORAGE_KEY)
    return
  }
  localStorage.setItem(CUSTOM_ACCENT_STORAGE_KEY, color)
}

function applyResolvedAccentTokens(root: HTMLElement, primary: string, hover: string): void {
  root.style.setProperty('--accent-primary', primary)
  root.style.setProperty('--accent-primary-hover', hover)
  root.style.setProperty('--accent-primary-muted', `oklch(from ${primary} l c h / 0.15)`)
  root.style.setProperty('--glow-accent', `0 0 32px oklch(from ${primary} l c h / 0.25)`)
  root.style.setProperty('--glow-accent-subtle', `0 0 24px oklch(from ${primary} l c h / 0.12)`)
}

function clearCustomAccentVariables(root: HTMLElement): void {
  root.style.removeProperty('--custom-accent-color')
  root.style.removeProperty('--custom-accent-color-hover')
  root.style.removeProperty('--custom-accent-color-muted')
  root.style.removeProperty('--custom-accent-color-glow')
  root.style.removeProperty('--custom-accent-color-glow-subtle')
}

export function applyCustomAccentToRoot(root: HTMLElement, color: string): void {
  if (!isAccentHex(color)) return

  root.style.setProperty('--custom-accent-color', color)
  root.style.setProperty('--custom-accent-color-hover', `oklch(from ${color} calc(l - 0.08) c h)`)
  root.style.setProperty('--custom-accent-color-muted', `oklch(from ${color} l c h / 0.15)`)
  root.style.setProperty('--custom-accent-color-glow', `oklch(from ${color} l c h / 0.4)`)
  root.style.setProperty('--custom-accent-color-glow-subtle', `oklch(from ${color} l c h / 0.2)`)

  applyResolvedAccentTokens(root, color, `oklch(from ${color} calc(l - 0.08) c h)`)
}

export function applyAccentToRoot(
  root: HTMLElement,
  accent: AccentMode,
  customColor: string = DEFAULT_CUSTOM_ACCENT,
): void {
  root.setAttribute('data-accent', accent)

  if (accent === 'custom') {
    applyCustomAccentToRoot(root, customColor)
    return
  }

  clearCustomAccentVariables(root)
  const primaryVar = `var(--accent-preset-${accent}-primary)`
  const hoverVar = `var(--accent-preset-${accent}-hover)`
  applyResolvedAccentTokens(root, primaryVar, hoverVar)
}
