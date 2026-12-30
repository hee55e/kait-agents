import {
  applyAccentToRoot,
  readInitialAccent,
  readInitialCustomAccent,
  type AccentMode,
} from '../theme/accentContract'
import {
  applyColorStyleToRoot,
  readInitialColorStyle,
  type ColorStyleMode,
} from '../theme/colorStyleContract'
import { applyColorStyleGradientSettingsToRoot } from '../theme/colorStyleGradientContract'
import {
  applyResolvedDiffAppearanceToRoot,
  buildThemeDefaultDiffAppearance,
  readInitialDiffAppearance,
  resolveDiffAppearanceSettings,
} from '../theme/diffAppearanceContract'
import {
  applyBackgroundToRoot,
  applyEffectToRoot,
  applyFontToRoot,
  applyTextureToRoot,
  applyThemePreferenceToRoot,
  applyThemeToRoot,
  readInitialBackgroundBlur,
  readInitialBackgroundBrightness,
  readInitialBackgroundOpacity,
  readInitialBackgroundType,
  readInitialBackgroundUrl,
  readInitialCustomFontFamily,
  readInitialEffect,
  readInitialFont,
  readInitialFontSizePx,
  readInitialTexture,
  readInitialThemePreference,
  resolveThemePreference,
  type BackgroundOptions,
  type EffectMode,
  type FontMode,
  type TextureMode,
  type ThemeMode,
  type ThemePreference,
} from '../theme/themeContract'
import { applyAmbientLightingToRoot, readInitialAmbientLighting } from '../theme/ambientLightingContract'
import { applyTextureDetailContractToRoot } from '../theme/textureDetailRuntime'

export type RootLocale = 'ko' | 'en'

export interface RootAppearanceOptions {
  themePreference?: ThemePreference
  theme?: ThemeMode
  texture?: TextureMode
  colorStyle?: ColorStyleMode
  effect?: EffectMode
  font?: FontMode
  customFontFamily?: string
  fontSizePx?: number
  background?: Partial<BackgroundOptions>
  accent?: AccentMode
  customAccent?: string
  locale?: RootLocale
  useStoredDiffAppearance?: boolean
}

export interface AppliedRootAppearance {
  themePreference: ThemePreference
  theme: ThemeMode
  texture: TextureMode
  colorStyle: ColorStyleMode
  locale: RootLocale
}

function normalizeLocale(value: unknown): RootLocale | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase().replace(/_/g, '-')
  if (normalized === 'ko' || normalized.startsWith('ko-')) return 'ko'
  if (normalized === 'en' || normalized.startsWith('en-')) return 'en'
  return null
}

function readStoredLocale(): RootLocale | null {
  if (typeof window === 'undefined') return null

  try {
    const raw = window.localStorage.getItem('kait-locale')
    const direct = normalizeLocale(raw)
    if (direct) return direct
    if (!raw) return null

    const parsed = JSON.parse(raw) as {
      state?: { locale?: unknown }
      locale?: unknown
    } | null
    return normalizeLocale(parsed?.state?.locale) ?? normalizeLocale(parsed?.locale)
  } catch {
    return null
  }
}

function readBrowserLocale(): RootLocale | null {
  if (typeof navigator === 'undefined') return null
  const candidates = [...(navigator.languages || []), navigator.language]
  for (const candidate of candidates) {
    const locale = normalizeLocale(candidate)
    if (locale) return locale
  }
  return null
}

export function readInitialRootLocale(): RootLocale {
  return readStoredLocale() ?? readBrowserLocale() ?? 'ko'
}

export function applyRootLocale(root: HTMLElement, locale: RootLocale): void {
  root.lang = locale
  root.setAttribute('data-locale', locale)
}

export function applyRootAppearance(
  root: HTMLElement,
  options: RootAppearanceOptions = {},
): AppliedRootAppearance {
  const themePreference = options.themePreference ?? options.theme ?? readInitialThemePreference()
  const theme = options.theme ?? resolveThemePreference(themePreference)
  const texture = options.texture ?? readInitialTexture()
  const colorStyle = options.colorStyle ?? readInitialColorStyle({ theme, texture })

  applyThemePreferenceToRoot(root, themePreference)
  applyThemeToRoot(root, theme)
  applyTextureToRoot(root, texture)
  applyColorStyleToRoot(root, colorStyle)
  applyColorStyleGradientSettingsToRoot(root, colorStyle)
  applyTextureDetailContractToRoot(root, texture)
  applyAmbientLightingToRoot(root, readInitialAmbientLighting())

  applyEffectToRoot(root, options.effect ?? readInitialEffect())
  applyFontToRoot(root, options.font ?? readInitialFont(), {
    customFontFamily: options.customFontFamily ?? readInitialCustomFontFamily(),
    fontSizePx: options.fontSizePx ?? readInitialFontSizePx(),
  })
  applyBackgroundToRoot(root, {
    type: options.background?.type ?? readInitialBackgroundType(),
    url: options.background?.url ?? readInitialBackgroundUrl(),
    opacity: options.background?.opacity ?? readInitialBackgroundOpacity(),
    brightness: options.background?.brightness ?? readInitialBackgroundBrightness(),
    blur: options.background?.blur ?? readInitialBackgroundBlur(),
  })
  applyAccentToRoot(
    root,
    options.accent ?? readInitialAccent(),
    options.customAccent ?? readInitialCustomAccent(),
  )

  const diffSettings = options.useStoredDiffAppearance === false
    ? buildThemeDefaultDiffAppearance({ theme, colorStyle, root })
    : readInitialDiffAppearance({ theme, colorStyle, root })
  applyResolvedDiffAppearanceToRoot(root, resolveDiffAppearanceSettings({
    settings: diffSettings,
    theme,
    colorStyle,
    root,
  }))

  const locale = options.locale ?? readInitialRootLocale()
  applyRootLocale(root, locale)

  return {
    themePreference,
    theme,
    texture,
    colorStyle,
    locale,
  }
}
