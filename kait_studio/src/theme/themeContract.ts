export const THEME_STORAGE_KEY = 'kait-theme'
export const THEME_PREFERENCE_STORAGE_KEY = 'kait-theme-preference'
export const TEXTURE_STORAGE_KEY = 'kait-texture'
export const EFFECT_STORAGE_KEY = 'kait-effect'
export const FONT_STORAGE_KEY = 'kait-font'
export const CUSTOM_FONT_FAMILY_STORAGE_KEY = 'kait-font-custom-family'
export const FONT_SIZE_STORAGE_KEY = 'kait-font-size-px'
export const BACKGROUND_TYPE_STORAGE_KEY = 'kait-background-type'
export const BACKGROUND_URL_STORAGE_KEY = 'kait-background-url'
export const BACKGROUND_OPACITY_STORAGE_KEY = 'kait-background-opacity'
export const BACKGROUND_BRIGHTNESS_STORAGE_KEY = 'kait-background-brightness'
export const BACKGROUND_BLUR_STORAGE_KEY = 'kait-background-blur'

export const THEME_VALUES = ['light', 'dark'] as const
export type ThemeMode = (typeof THEME_VALUES)[number]

export const THEME_PREFERENCE_VALUES = ['system', ...THEME_VALUES] as const
export type ThemePreference = (typeof THEME_PREFERENCE_VALUES)[number]

export const TEXTURE_VALUES = [
  'clean',
  'glass',
  'paper',
  'cupertino',
] as const
export type TextureMode = (typeof TEXTURE_VALUES)[number]

export const EFFECT_VALUES = [
  'none',
  'neobrutalism',
  'clay',
  'blueprint',
  'spatial',
] as const
export type EffectMode = (typeof EFFECT_VALUES)[number]

export const FONT_VALUES = [
  'inter',
  'pretendard',
  'noto',
  'system',
  'humanistSerif',
  'aegeanSans',
] as const
export type FontMode = (typeof FONT_VALUES)[number]

export type BackgroundType = 'none' | 'image' | 'video'

export interface BackgroundOptions {
  type: BackgroundType
  url: string
  opacity: number
  brightness: number
  blur: number
}

export const DEFAULT_THEME: ThemeMode = 'dark'
export const DEFAULT_THEME_PREFERENCE: ThemePreference = 'system'
export const DEFAULT_TEXTURE: TextureMode = 'clean'
export const DEFAULT_EFFECT: EffectMode = 'none'
export const DEFAULT_FONT: FontMode = 'inter'
export const DEFAULT_FONT_SIZE_PX = 13
export const DEFAULT_BACKGROUND_TYPE: BackgroundType = 'none'
export const DEFAULT_BACKGROUND_OPACITY = 1.0
export const DEFAULT_BACKGROUND_BRIGHTNESS = 1.0
export const DEFAULT_BACKGROUND_BLUR = 0
export const MIN_FONT_SIZE_PX = 12
export const MAX_FONT_SIZE_PX = 28

const THEME_COLOR_META_SELECTOR = 'meta[name="theme-color"]'
const FALLBACK_THEME_SURFACE_BY_MODE: Readonly<Record<ThemeMode, string>> = Object.freeze({
  dark: '#0b1020',
  light: '#f6f7fb',
})

const TEXTURE_VALUE_SET = new Set<TextureMode>(TEXTURE_VALUES)
const EFFECT_VALUE_SET = new Set<EffectMode>(EFFECT_VALUES)
const FONT_VALUE_SET = new Set<FontMode>(FONT_VALUES)

type FontTuning = {
  letterSpacing: string
  lineHeight: string
}

export const FONT_STACKS: Readonly<Record<FontMode, string>> = Object.freeze({
  inter: "'Inter', 'Pretendard Variable', 'Pretendard', 'Noto Sans KR', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif",
  pretendard: "'Pretendard Variable', 'Pretendard', 'Inter', 'Noto Sans KR', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif",
  noto: "'Noto Sans KR', 'Noto Sans', 'Pretendard Variable', 'Pretendard', 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif",
  system: "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Apple SD Gothic Neo', 'Noto Sans KR', 'Malgun Gothic', Roboto, 'Helvetica Neue', Arial, sans-serif",
  humanistSerif: "'Iowan Old Style', 'Palatino Linotype', Palatino, 'Book Antiqua', Georgia, 'Nanum Myeongjo', 'Noto Serif KR', 'Apple SD Gothic Neo', 'Malgun Gothic', serif",
  aegeanSans: "Optima, 'Avenir Next', Candara, 'Gill Sans', 'Trebuchet MS', 'Pretendard Variable', 'Pretendard', 'Noto Sans KR', 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif",
})

export const CODE_FONT_STACK = "'JetBrains Mono', 'Fira Code', ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace"

const FONT_TUNING: Readonly<Record<FontMode, FontTuning>> = Object.freeze({
  inter: { letterSpacing: '-0.005em', lineHeight: '1.55' },
  pretendard: { letterSpacing: '-0.01em', lineHeight: '1.6' },
  noto: { letterSpacing: '-0.01em', lineHeight: '1.62' },
  system: { letterSpacing: '-0.006em', lineHeight: '1.58' },
  humanistSerif: { letterSpacing: '-0.004em', lineHeight: '1.66' },
  aegeanSans: { letterSpacing: '0.002em', lineHeight: '1.62' },
})

export interface FontAppearanceOptions {
  customFontFamily?: string
  fontSizePx?: number
}

export function isThemeMode(value: unknown): value is ThemeMode {
  return value === 'light' || value === 'dark'
}

export function isThemePreference(value: unknown): value is ThemePreference {
  return value === 'system' || isThemeMode(value)
}

export function isTextureMode(value: unknown): value is TextureMode {
  return typeof value === 'string' && TEXTURE_VALUE_SET.has(value as TextureMode)
}

export function isEffectMode(value: unknown): value is EffectMode {
  return typeof value === 'string' && EFFECT_VALUE_SET.has(value as EffectMode)
}

export function isFontMode(value: unknown): value is FontMode {
  return typeof value === 'string' && FONT_VALUE_SET.has(value as FontMode)
}

export function sanitizeCustomFontFamily(value: unknown): string {
  if (typeof value !== 'string') return ''
  return value.replace(/\s+/g, ' ').trim().slice(0, 240)
}

export function sanitizeFontSizePx(value: unknown): number {
  const parsed = typeof value === 'number' ? value : Number.parseFloat(String(value ?? ''))
  if (!Number.isFinite(parsed)) return DEFAULT_FONT_SIZE_PX
  return Math.min(MAX_FONT_SIZE_PX, Math.max(MIN_FONT_SIZE_PX, Math.round(parsed)))
}

export function resolveSystemTheme(): ThemeMode {
  if (typeof window === 'undefined') return DEFAULT_THEME
  if (typeof window.matchMedia !== 'function') return DEFAULT_THEME
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function resolveThemePreference(preference: ThemePreference): ThemeMode {
  return preference === 'system' ? resolveSystemTheme() : preference
}

export function readInitialThemePreference(): ThemePreference {
  if (typeof window === 'undefined') return DEFAULT_THEME_PREFERENCE

  const storedPreference = localStorage.getItem(THEME_PREFERENCE_STORAGE_KEY)
  if (isThemePreference(storedPreference)) {
    localStorage.removeItem(THEME_STORAGE_KEY)
    return storedPreference
  }

  const legacyStoredTheme = localStorage.getItem(THEME_STORAGE_KEY)
  if (isThemeMode(legacyStoredTheme)) {
    persistThemePreference(legacyStoredTheme)
    return legacyStoredTheme
  }

  return DEFAULT_THEME_PREFERENCE
}

export function readInitialTheme(): ThemeMode {
  return resolveThemePreference(readInitialThemePreference())
}

export function readInitialTexture(): TextureMode {
  if (typeof window === 'undefined') return DEFAULT_TEXTURE
  const stored = localStorage.getItem(TEXTURE_STORAGE_KEY)
  if (isTextureMode(stored)) return stored
  return DEFAULT_TEXTURE
}

export function readInitialEffect(): EffectMode {
  if (typeof window === 'undefined') return DEFAULT_EFFECT
  const stored = localStorage.getItem(EFFECT_STORAGE_KEY)
  if (isEffectMode(stored)) return stored
  return DEFAULT_EFFECT
}

export function readInitialFont(): FontMode {
  if (typeof window === 'undefined') return DEFAULT_FONT
  const stored = localStorage.getItem(FONT_STORAGE_KEY)
  if (isFontMode(stored)) return stored
  return DEFAULT_FONT
}

export function readInitialCustomFontFamily(): string {
  if (typeof window === 'undefined') return ''
  return sanitizeCustomFontFamily(localStorage.getItem(CUSTOM_FONT_FAMILY_STORAGE_KEY))
}

export function readInitialFontSizePx(): number {
  if (typeof window === 'undefined') return DEFAULT_FONT_SIZE_PX
  return sanitizeFontSizePx(localStorage.getItem(FONT_SIZE_STORAGE_KEY))
}

export function readInitialBackgroundType(): BackgroundType {
  if (typeof window === 'undefined') return DEFAULT_BACKGROUND_TYPE
  const stored = localStorage.getItem(BACKGROUND_TYPE_STORAGE_KEY)
  if (stored === 'image' || stored === 'video') return stored
  return 'none'
}

export function readInitialBackgroundUrl(): string {
  if (typeof window === 'undefined') return ''
  return localStorage.getItem(BACKGROUND_URL_STORAGE_KEY) || ''
}

export function readInitialBackgroundOpacity(): number {
  if (typeof window === 'undefined') return DEFAULT_BACKGROUND_OPACITY
  const stored = localStorage.getItem(BACKGROUND_OPACITY_STORAGE_KEY)
  if (stored === null) return DEFAULT_BACKGROUND_OPACITY
  const parsed = Number.parseFloat(stored)
  return Number.isNaN(parsed) ? DEFAULT_BACKGROUND_OPACITY : parsed
}

export function readInitialBackgroundBrightness(): number {
  if (typeof window === 'undefined') return DEFAULT_BACKGROUND_BRIGHTNESS
  const stored = localStorage.getItem(BACKGROUND_BRIGHTNESS_STORAGE_KEY)
  if (stored === null) return DEFAULT_BACKGROUND_BRIGHTNESS
  const parsed = Number.parseFloat(stored)
  return Number.isNaN(parsed) ? DEFAULT_BACKGROUND_BRIGHTNESS : parsed
}

export function readInitialBackgroundBlur(): number {
  if (typeof window === 'undefined') return DEFAULT_BACKGROUND_BLUR
  const stored = localStorage.getItem(BACKGROUND_BLUR_STORAGE_KEY)
  if (stored === null) return DEFAULT_BACKGROUND_BLUR
  const parsed = Number.parseFloat(stored)
  return Number.isNaN(parsed) ? DEFAULT_BACKGROUND_BLUR : parsed
}

export function persistThemePreference(preference: ThemePreference): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(THEME_PREFERENCE_STORAGE_KEY, preference)
  localStorage.removeItem(THEME_STORAGE_KEY)
}

export function persistTexture(texture: TextureMode): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(TEXTURE_STORAGE_KEY, texture)
}

export function persistEffect(effect: EffectMode): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(EFFECT_STORAGE_KEY, effect)
}

export function persistFont(font: FontMode): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(FONT_STORAGE_KEY, font)
}

export function persistCustomFontFamily(customFontFamily: string): void {
  if (typeof window === 'undefined') return

  const sanitized = sanitizeCustomFontFamily(customFontFamily)
  if (!sanitized) {
    localStorage.removeItem(CUSTOM_FONT_FAMILY_STORAGE_KEY)
    return
  }
  localStorage.setItem(CUSTOM_FONT_FAMILY_STORAGE_KEY, sanitized)
}

export function persistFontSizePx(fontSizePx: number): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(FONT_SIZE_STORAGE_KEY, String(sanitizeFontSizePx(fontSizePx)))
}

export function persistBackgroundType(type: BackgroundType): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(BACKGROUND_TYPE_STORAGE_KEY, type)
}

export function persistBackgroundUrl(url: string): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(BACKGROUND_URL_STORAGE_KEY, url)
}

export function persistBackgroundOpacity(opacity: number): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(BACKGROUND_OPACITY_STORAGE_KEY, String(opacity))
}

export function persistBackgroundBrightness(brightness: number): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(BACKGROUND_BRIGHTNESS_STORAGE_KEY, String(brightness))
}

export function persistBackgroundBlur(blur: number): void {
  if (typeof window === 'undefined') return
  localStorage.setItem(BACKGROUND_BLUR_STORAGE_KEY, String(blur))
}

function ensureThemeColorMeta(): HTMLMetaElement | null {
  if (typeof document === 'undefined') return null
  const existing = document.querySelector<HTMLMetaElement>(THEME_COLOR_META_SELECTOR)
  if (existing) return existing

  const head = document.head
  if (!head) return null

  const meta = document.createElement('meta')
  meta.name = 'theme-color'
  meta.setAttribute('data-kait-theme-color', 'true')
  head.appendChild(meta)
  return meta
}

function isTransparentColor(value: string): boolean {
  const normalized = value.trim().toLowerCase()
  return !normalized || normalized === 'transparent' || normalized === 'rgba(0, 0, 0, 0)' || normalized === 'rgba(0,0,0,0)'
}

function resolveDocumentSurfaceColor(root: HTMLElement, theme: ThemeMode): string {
  if (typeof window === 'undefined') return FALLBACK_THEME_SURFACE_BY_MODE[theme]

  const rootStyle = window.getComputedStyle(root)
  const rootCssSurface = rootStyle.getPropertyValue('--bg-primary').trim()
  if (!isTransparentColor(rootCssSurface)) return rootCssSurface

  const bodyStyle = window.getComputedStyle(document.body)
  const bodyCssSurface = bodyStyle.getPropertyValue('--bg-primary').trim()
  if (!isTransparentColor(bodyCssSurface)) return bodyCssSurface

  return FALLBACK_THEME_SURFACE_BY_MODE[theme]
}

export function syncThemeSurfaceToDocument(root: HTMLElement, theme: ThemeMode): void {
  const surfaceColor = resolveDocumentSurfaceColor(root, theme)
  root.style.backgroundColor = surfaceColor

  if (typeof document === 'undefined') return

  document.body.style.backgroundColor = surfaceColor
  const themeColorMeta = ensureThemeColorMeta()
  themeColorMeta?.setAttribute('content', surfaceColor)
}

export function applyThemePreferenceToRoot(
  root: HTMLElement,
  preference: ThemePreference,
): void {
  root.setAttribute('data-theme-preference', preference)
}

export interface ThemeRootApplyOptions {
  syncSurface?: boolean
}

export function applyThemeToRoot(
  root: HTMLElement,
  theme: ThemeMode,
  options: ThemeRootApplyOptions = {},
): void {
  root.setAttribute('data-theme', theme)
  root.style.colorScheme = theme
  if (options.syncSurface !== false) {
    syncThemeSurfaceToDocument(root, theme)
  }
}

export function applyTextureToRoot(root: HTMLElement, texture: TextureMode): void {
  root.setAttribute('data-texture', texture)
  const currentTheme = root.getAttribute('data-theme')
  if (isThemeMode(currentTheme)) {
    syncThemeSurfaceToDocument(root, currentTheme)
  }
}

export function applyEffectToRoot(root: HTMLElement, effect: EffectMode): void {
  root.setAttribute('data-effect', effect)
}

export function resolveFontStack(font: FontMode, customFontFamily?: string): string {
  const sanitizedCustomFontFamily = sanitizeCustomFontFamily(customFontFamily)
  if (!sanitizedCustomFontFamily) return FONT_STACKS[font]
  return `${sanitizedCustomFontFamily}, ${FONT_STACKS[font]}`
}

export function applyFontToRoot(root: HTMLElement, font: FontMode, options: FontAppearanceOptions = {}): void {
  const tuning = FONT_TUNING[font]
  const fontSizePx = sanitizeFontSizePx(options.fontSizePx)
  root.setAttribute('data-font', font)
  root.style.setProperty('--font-sans', resolveFontStack(font, options.customFontFamily))
  root.style.setProperty('--font-mono', CODE_FONT_STACK)
  root.style.setProperty('--font-family-mono', CODE_FONT_STACK)
  root.style.setProperty('--font-code', CODE_FONT_STACK)
  root.style.setProperty('--font-ui-letter-spacing', tuning.letterSpacing)
  root.style.setProperty('--font-ui-line-height', tuning.lineHeight)
  root.style.setProperty('--font-ui-base-size-px', String(fontSizePx))
}

export function applyBackgroundToRoot(root: HTMLElement, options: BackgroundOptions): void {
  root.setAttribute('data-background-type', options.type)
  root.style.setProperty('--kait-bg-opacity', String(options.opacity))
  root.style.setProperty('--kait-bg-brightness', String(options.brightness))
  root.style.setProperty('--kait-bg-blur', `${options.blur}px`)
}
