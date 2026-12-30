import {
  isThemeMode,
  syncThemeSurfaceToDocument,
  type TextureMode,
  type ThemeMode,
  type ThemeRootApplyOptions,
} from './themeContract'

export const LEGACY_COLOR_STYLE_STORAGE_KEY = 'kait-color-style'
export const COLOR_STYLE_STORAGE_KEY = 'kait-color-style-slots'

export const COLOR_STYLE_VALUES = [
  'void',
  'obsidianOpal',
  'classic',
  'midnight',
  'aurora',
  'ember',
  'burgundy',
  'moss',
  'stormPetrol',
  'amethystAsh',
  'eclipse',
  'neonSakura',
  'copperPatina',
  'roseNoir',
  'pureBlack',
  'daylight',
  'pearlGraphite',
  'porcelainMint',
  'boneClay',
  'ricePaper',
  'frost',
  'burgundyLight',
  'fibonacci',
  'linen',
  'sage',
  'lavenderHaze',
  'peachSorbet',
  'citrusYuzu',
  'ceruleanSky',
  'pureWhite',
] as const
export type ColorStyleMode = (typeof COLOR_STYLE_VALUES)[number]

export type ColorStyleSlots = Record<ThemeMode, ColorStyleMode>

const COLOR_STYLE_VALUE_SET = new Set<ColorStyleMode>(COLOR_STYLE_VALUES)
const DARK_COLOR_STYLE_SET = new Set<ColorStyleMode>(['void', 'obsidianOpal', 'classic', 'midnight', 'aurora', 'ember', 'burgundy', 'moss', 'stormPetrol', 'amethystAsh', 'eclipse', 'neonSakura', 'copperPatina', 'roseNoir', 'pureBlack'])
const LIGHT_COLOR_STYLE_SET = new Set<ColorStyleMode>(['daylight', 'pearlGraphite', 'porcelainMint', 'boneClay', 'ricePaper', 'frost', 'burgundyLight', 'fibonacci', 'linen', 'sage', 'lavenderHaze', 'peachSorbet', 'citrusYuzu', 'ceruleanSky', 'pureWhite'])
const LEGACY_COLOR_STYLE_MIGRATION_MAP: Readonly<Record<string, ColorStyleMode>> = Object.freeze({
  sepia: 'sage',
})

export const DEFAULT_COLOR_STYLE_BY_THEME: Readonly<ColorStyleSlots> = Object.freeze({
  dark: 'void',
  light: 'daylight',
})

function normalizeLegacyColorStyleValue(value: unknown): unknown {
  if (typeof value !== 'string') return value
  return LEGACY_COLOR_STYLE_MIGRATION_MAP[value] ?? value
}

export function isColorStyleMode(value: unknown): value is ColorStyleMode {
  return typeof value === 'string' && COLOR_STYLE_VALUE_SET.has(value as ColorStyleMode)
}

export function isColorStyleAllowedForTheme(theme: ThemeMode, value: unknown): value is ColorStyleMode {
  const normalizedValue = normalizeLegacyColorStyleValue(value)
  if (typeof normalizedValue !== 'string' || !isColorStyleMode(normalizedValue)) return false
  return theme === 'dark'
    ? DARK_COLOR_STYLE_SET.has(normalizedValue)
    : LIGHT_COLOR_STYLE_SET.has(normalizedValue)
}

export function resolveDefaultColorStyleForTheme(theme: ThemeMode): ColorStyleMode {
  return DEFAULT_COLOR_STYLE_BY_THEME[theme]
}

export function resolveRecommendedColorStyle(params: {
  theme: ThemeMode
  texture: TextureMode
}): ColorStyleMode {
  const { theme, texture } = params
  if (theme === 'dark' && texture === 'clean') return 'classic'
  return resolveDefaultColorStyleForTheme(theme)
}

function buildBootstrapSlots(texture: TextureMode): ColorStyleSlots {
  return {
    dark: resolveRecommendedColorStyle({ theme: 'dark', texture }),
    light: resolveDefaultColorStyleForTheme('light'),
  }
}

function readStoredColorStyleSlots(params: {
  theme: ThemeMode
  texture: TextureMode
}): ColorStyleSlots | null {
  if (typeof window === 'undefined') return null

  const bootstrap = buildBootstrapSlots(params.texture)
  try {
    const rawSlots = localStorage.getItem(COLOR_STYLE_STORAGE_KEY)
    if (rawSlots) {
      const parsed = JSON.parse(rawSlots) as Partial<ColorStyleSlots>
      if (parsed && typeof parsed === 'object') {
        const dark = normalizeLegacyColorStyleValue(parsed.dark)
        const light = normalizeLegacyColorStyleValue(parsed.light)
        return {
          dark: isColorStyleAllowedForTheme('dark', dark) ? dark : bootstrap.dark,
          light: isColorStyleAllowedForTheme('light', light) ? light : bootstrap.light,
        }
      }
    }

    const legacy = normalizeLegacyColorStyleValue(localStorage.getItem(LEGACY_COLOR_STYLE_STORAGE_KEY))
    if (isColorStyleAllowedForTheme(params.theme, legacy)) {
      return {
        ...bootstrap,
        [params.theme]: legacy,
      }
    }
  } catch {
    return null
  }

  return null
}

export function readInitialColorStyleSlots(params: {
  theme: ThemeMode
  texture: TextureMode
}): ColorStyleSlots {
  return readStoredColorStyleSlots(params) ?? buildBootstrapSlots(params.texture)
}

export function readInitialColorStyle(params: {
  theme: ThemeMode
  texture: TextureMode
}): ColorStyleMode {
  return readInitialColorStyleSlots(params)[params.theme]
}

export function persistColorStyleSlots(colorStyleSlots: ColorStyleSlots): void {
  if (typeof window === 'undefined') return
  try {
    localStorage.setItem(COLOR_STYLE_STORAGE_KEY, JSON.stringify(colorStyleSlots))
    localStorage.removeItem(LEGACY_COLOR_STYLE_STORAGE_KEY)
  } catch {
    // Persistence is best-effort; runtime state and root attributes remain authoritative for this session.
  }
}

export function applyColorStyleToRoot(
  root: HTMLElement,
  colorStyle: ColorStyleMode,
  options: ThemeRootApplyOptions = {},
): void {
  root.setAttribute('data-color-style', colorStyle)
  if (options.syncSurface === false) {
    return
  }
  const currentTheme = root.getAttribute('data-theme')
  if (isThemeMode(currentTheme)) {
    syncThemeSurfaceToDocument(root, currentTheme)
  }
}
