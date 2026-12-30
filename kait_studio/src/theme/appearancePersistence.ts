import { ACCENT_STORAGE_KEY, CUSTOM_ACCENT_STORAGE_KEY } from './accentContract'
import { LEGACY_COLOR_STYLE_STORAGE_KEY, COLOR_STYLE_STORAGE_KEY } from './colorStyleContract'
import { COLOR_STYLE_GRADIENT_STORAGE_KEY } from './colorStyleGradientContract'
import { CUPERTINO_TEXTURE_STORAGE_KEY } from './cupertinoTextureContract'
import { DIFF_APPEARANCE_STORAGE_KEY } from './diffAppearanceContract'
import { GLASS_TEXTURE_STORAGE_KEY } from './glassTextureContract'
import { PAPER_TEXTURE_STORAGE_KEY } from './paperTextureContract'
import {
  BACKGROUND_BLUR_STORAGE_KEY,
  BACKGROUND_BRIGHTNESS_STORAGE_KEY,
  BACKGROUND_OPACITY_STORAGE_KEY,
  BACKGROUND_TYPE_STORAGE_KEY,
  BACKGROUND_URL_STORAGE_KEY,
  CUSTOM_FONT_FAMILY_STORAGE_KEY,
  EFFECT_STORAGE_KEY,
  FONT_SIZE_STORAGE_KEY,
  FONT_STORAGE_KEY,
  TEXTURE_STORAGE_KEY,
  THEME_PREFERENCE_STORAGE_KEY,
  THEME_STORAGE_KEY,
} from './themeContract'

// Explicit reset helper for appearance preferences.
// Do not call this during bootstrap: user-selected appearance state is persistent.
export const APPEARANCE_STORAGE_KEYS = [
  THEME_PREFERENCE_STORAGE_KEY,
  THEME_STORAGE_KEY,
  TEXTURE_STORAGE_KEY,
  EFFECT_STORAGE_KEY,
  FONT_STORAGE_KEY,
  CUSTOM_FONT_FAMILY_STORAGE_KEY,
  FONT_SIZE_STORAGE_KEY,
  BACKGROUND_TYPE_STORAGE_KEY,
  BACKGROUND_URL_STORAGE_KEY,
  BACKGROUND_OPACITY_STORAGE_KEY,
  BACKGROUND_BRIGHTNESS_STORAGE_KEY,
  BACKGROUND_BLUR_STORAGE_KEY,
  LEGACY_COLOR_STYLE_STORAGE_KEY,
  COLOR_STYLE_STORAGE_KEY,
  COLOR_STYLE_GRADIENT_STORAGE_KEY,
  ACCENT_STORAGE_KEY,
  CUSTOM_ACCENT_STORAGE_KEY,
  GLASS_TEXTURE_STORAGE_KEY,
  PAPER_TEXTURE_STORAGE_KEY,
  CUPERTINO_TEXTURE_STORAGE_KEY,
  DIFF_APPEARANCE_STORAGE_KEY,
] as const

export function clearPersistedAppearanceState(storage: Pick<Storage, 'removeItem'>): void {
  APPEARANCE_STORAGE_KEYS.forEach((key) => storage.removeItem(key))
}

export function purgePersistedAppearanceState(): void {
  if (typeof window === 'undefined') return
  clearPersistedAppearanceState(window.localStorage)
}
