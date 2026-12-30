import { useEffect, useRef, useState } from 'react'
import { Check, ChevronDown, Languages, Moon, Palette, RotateCcw, Sun } from 'lucide-react'

import useTranslation, { type Locale, type TranslationKey } from '../../../locales'
import useStore from '../../../stores/useStore'
import type { ColorStyle, Theme } from '../../../stores/uiStore'
import {
  ACCENT_PRESETS,
  DEFAULT_ACCENT,
  applyAccentToRoot,
  persistAccent,
  persistCustomAccent,
  readRuntimeAccentState,
  type AccentMode,
  type AccentPresetMode,
} from '../../../theme/accentContract'
import { getColorStyleCatalogForTheme } from '../../../theme/colorStyleCatalog'

const utilitySelector = (state: ReturnType<typeof useStore.getState>) => ({
  theme: state.theme,
  colorStyle: state.colorStyle,
  colorStyleSlots: state.colorStyleSlots,
  setTheme: state.setTheme,
  setColorStyleForTheme: state.setColorStyleForTheme,
})

type UtilityMenu = 'palette' | 'accent' | 'language'

const accentNameKey = (accent: AccentPresetMode): TranslationKey =>
  `authLogin.utilities.accentNames.${accent}` as TranslationKey

export function LoginUtilityBar() {
  const { theme, colorStyle, colorStyleSlots, setTheme, setColorStyleForTheme } = useStore(utilitySelector)
  const { t, locale, setLocale, locales, getLocaleLabel } = useTranslation()
  const [openMenu, setOpenMenu] = useState<UtilityMenu | null>(null)
  const [accentState, setAccentState] = useState(() => (
    typeof document === 'undefined'
      ? { accent: DEFAULT_ACCENT as AccentMode, customColor: '#3B82F6' }
      : readRuntimeAccentState(document.documentElement)
  ))
  const barRef = useRef<HTMLDivElement>(null)

  const colorStyleOptions = getColorStyleCatalogForTheme(theme)
  const activeColorStyle = colorStyleSlots[theme] ?? colorStyle
  const activeOption = colorStyleOptions.find((option) => option.id === activeColorStyle)
  const nextTheme: Theme = theme === 'dark' ? 'light' : 'dark'
  const nextThemeLabel = nextTheme === 'dark' ? t('theme.dark') : t('theme.light')
  const activeAccentPreset = ACCENT_PRESETS.find((preset) => preset.id === accentState.accent)
  const activeAccentColor = accentState.accent === 'custom'
    ? accentState.customColor
    : activeAccentPreset?.color ?? '#3B82F6'
  const activeAccentLabel = accentState.accent === 'custom'
    ? t('authLogin.utilities.customAccent')
    : t(accentNameKey((activeAccentPreset?.id ?? DEFAULT_ACCENT) as AccentPresetMode))

  useEffect(() => {
    if (typeof document === 'undefined') return

    const root = document.documentElement
    const syncAccent = () => setAccentState(readRuntimeAccentState(root))
    const observer = new MutationObserver(syncAccent)

    observer.observe(root, {
      attributes: true,
      attributeFilter: ['data-accent', 'style'],
    })

    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (!openMenu || typeof document === 'undefined') return

    const closeFromOutside = (event: PointerEvent) => {
      const target = event.target
      if (target instanceof Node && !barRef.current?.contains(target)) {
        setOpenMenu(null)
      }
    }

    const closeFromKeyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenMenu(null)
      }
    }

    document.addEventListener('pointerdown', closeFromOutside, true)
    document.addEventListener('keydown', closeFromKeyboard)
    return () => {
      document.removeEventListener('pointerdown', closeFromOutside, true)
      document.removeEventListener('keydown', closeFromKeyboard)
    }
  }, [openMenu])

  const toggleMenu = (menu: UtilityMenu) => {
    setOpenMenu((currentMenu) => currentMenu === menu ? null : menu)
  }

  const selectColorStyle = (nextColorStyle: ColorStyle) => {
    setColorStyleForTheme(theme, nextColorStyle)
    setOpenMenu(null)
  }

  const selectLocale = (nextLocale: Locale) => {
    setLocale(nextLocale)
    setOpenMenu(null)
  }

  const applyAccent = (accent: AccentMode, customColor = accentState.customColor) => {
    if (typeof document === 'undefined') return

    applyAccentToRoot(document.documentElement, accent, customColor)
    persistAccent(accent)
    if (accent === 'custom') {
      persistCustomAccent(customColor)
    }
    setAccentState({ accent, customColor })
  }

  const selectAccentPreset = (accent: AccentPresetMode) => {
    applyAccent(accent)
    setOpenMenu(null)
  }

  const selectCustomAccent = (customColor: string) => {
    applyAccent('custom', customColor)
  }

  return (
    <div ref={barRef} className="auth-utility-bar" aria-label={t('authLogin.utilities.aria')}>
      <button
        type="button"
        className="auth-utility-button auth-utility-button--theme"
        onClick={() => {
          setOpenMenu(null)
          setTheme(nextTheme)
        }}
        aria-label={t('authLogin.utilities.switchThemeAria', { theme: nextThemeLabel })}
        title={t('authLogin.utilities.switchThemeAria', { theme: nextThemeLabel })}
      >
        {theme === 'dark' ? <Sun size={14} strokeWidth={1.75} /> : <Moon size={14} strokeWidth={1.75} />}
        <span>{theme === 'dark' ? t('theme.light') : t('theme.dark')}</span>
      </button>

      <button
        type="button"
        className="auth-utility-menu-trigger auth-utility-menu-trigger--palette"
        onClick={() => toggleMenu('palette')}
        aria-haspopup="menu"
        aria-expanded={openMenu === 'palette'}
        aria-controls="auth-utility-palette-menu"
        title={t('authLogin.utilities.palette')}
      >
        <Palette size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="auth-utility-menu-trigger__label">{t('authLogin.utilities.palette')}</span>
        <span className="auth-utility-menu-trigger__value" aria-hidden="true">
          {activeOption?.previewLabel ?? activeColorStyle}
        </span>
        <ChevronDown className="auth-utility-menu-trigger__chevron" size={12} strokeWidth={1.8} aria-hidden="true" />
      </button>

      <button
        type="button"
        className="auth-utility-menu-trigger auth-utility-menu-trigger--accent"
        onClick={() => toggleMenu('accent')}
        aria-haspopup="menu"
        aria-expanded={openMenu === 'accent'}
        aria-controls="auth-utility-accent-menu"
        title={t('authLogin.utilities.accent')}
      >
        <Palette size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="auth-utility-menu-trigger__label">{t('authLogin.utilities.accent')}</span>
        <span
          className="auth-utility-accent-dot"
          style={{ backgroundColor: activeAccentColor }}
          aria-label={activeAccentLabel}
        />
        <ChevronDown className="auth-utility-menu-trigger__chevron" size={12} strokeWidth={1.8} aria-hidden="true" />
      </button>

      <button
        type="button"
        className="auth-utility-menu-trigger auth-utility-menu-trigger--language"
        onClick={() => toggleMenu('language')}
        aria-haspopup="menu"
        aria-expanded={openMenu === 'language'}
        aria-controls="auth-utility-language-menu"
        title={t('authLogin.utilities.language')}
      >
        <Languages size={14} strokeWidth={1.75} aria-hidden="true" />
        <span className="auth-utility-menu-trigger__label">{t('authLogin.utilities.language')}</span>
        <span className="auth-utility-menu-trigger__value" aria-hidden="true">{locale.toUpperCase()}</span>
        <ChevronDown className="auth-utility-menu-trigger__chevron" size={12} strokeWidth={1.8} aria-hidden="true" />
      </button>

      {openMenu === 'palette' && (
        <div
          id="auth-utility-palette-menu"
          className="auth-utility-popover auth-utility-popover--palette"
          role="menu"
          aria-label={t('authLogin.utilities.palette')}
        >
          <div className="auth-utility-popover__header">
            <div>
              <strong>{t('authLogin.utilities.palette')}</strong>
              <span>{t('authLogin.utilities.paletteDescription')}</span>
            </div>
            <span className="auth-utility-popover__current">{activeOption?.previewLabel ?? activeColorStyle}</span>
          </div>
          <div className="auth-utility-option-list">
            {colorStyleOptions.map((option) => {
              const selected = option.id === activeColorStyle
              return (
                <button
                  key={option.id}
                  type="button"
                  className="auth-utility-option"
                  role="menuitemradio"
                  aria-checked={selected}
                  onClick={() => selectColorStyle(option.id as ColorStyle)}
                >
                  <span className="auth-utility-option__code" aria-hidden="true">{option.previewLabel}</span>
                  <span className="auth-utility-option__copy">
                    <strong>{t(option.titleKey)}</strong>
                    <span>{t(option.descriptionKey)}</span>
                  </span>
                  <span className="auth-utility-option__check" aria-hidden="true">
                    {selected && <Check size={14} strokeWidth={2} />}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}

      {openMenu === 'accent' && (
        <div
          id="auth-utility-accent-menu"
          className="auth-utility-popover auth-utility-popover--accent"
          role="menu"
          aria-label={t('authLogin.utilities.accent')}
        >
          <div className="auth-utility-popover__header">
            <div>
              <strong>{t('authLogin.utilities.accent')}</strong>
              <span>{t('authLogin.utilities.accentDescription')}</span>
            </div>
            <span className="auth-utility-popover__accent-current">
              <span style={{ backgroundColor: activeAccentColor }} aria-hidden="true" />
              {activeAccentLabel}
            </span>
          </div>

          <div className="auth-utility-accent-grid">
            {ACCENT_PRESETS.map((preset) => {
              const selected = accentState.accent === preset.id
              const swatchBackground = preset.id === 'neutral'
                ? 'linear-gradient(135deg, #f4f4f1 0 46%, #92928d 46% 54%, #242422 54% 100%)'
                : preset.color
              const label = t(accentNameKey(preset.id))
              return (
                <button
                  key={preset.id}
                  type="button"
                  className="auth-utility-accent-swatch"
                  role="menuitemradio"
                  aria-checked={selected}
                  aria-label={label}
                  title={label}
                  onClick={() => selectAccentPreset(preset.id)}
                  style={{ background: swatchBackground }}
                >
                  {selected && <Check size={14} strokeWidth={2.2} />}
                </button>
              )
            })}
          </div>

          <div className="auth-utility-custom-accent">
            <label htmlFor="auth-utility-custom-accent-input">
              <span>
                <strong>{t('authLogin.utilities.customAccent')}</strong>
                <small>{accentState.customColor.toUpperCase()}</small>
              </span>
              <input
                id="auth-utility-custom-accent-input"
                type="color"
                value={accentState.customColor}
                onChange={(event) => selectCustomAccent(event.target.value)}
                aria-label={t('authLogin.utilities.customAccent')}
              />
            </label>
            <button
              type="button"
              className="auth-utility-reset-accent"
              onClick={() => selectAccentPreset(DEFAULT_ACCENT)}
              title={t('authLogin.utilities.resetAccent')}
              aria-label={t('authLogin.utilities.resetAccent')}
            >
              <RotateCcw size={14} strokeWidth={1.8} />
            </button>
          </div>
        </div>
      )}

      {openMenu === 'language' && (
        <div
          id="auth-utility-language-menu"
          className="auth-utility-popover auth-utility-popover--language"
          role="menu"
          aria-label={t('authLogin.utilities.language')}
        >
          <div className="auth-utility-popover__header">
            <div>
              <strong>{t('authLogin.utilities.language')}</strong>
              <span>{t('authLogin.utilities.languageDescription')}</span>
            </div>
            <span className="auth-utility-popover__current">{locale.toUpperCase()}</span>
          </div>
          <div className="auth-utility-option-list auth-utility-option-list--language">
            {locales.map((availableLocale) => {
              const selected = availableLocale === locale
              return (
                <button
                  key={availableLocale}
                  type="button"
                  className="auth-utility-option auth-utility-option--language"
                  role="menuitemradio"
                  aria-checked={selected}
                  onClick={() => selectLocale(availableLocale)}
                >
                  <span className="auth-utility-option__code" aria-hidden="true">{availableLocale.toUpperCase()}</span>
                  <span className="auth-utility-option__copy">
                    <strong>{getLocaleLabel(availableLocale)}</strong>
                  </span>
                  <span className="auth-utility-option__check" aria-hidden="true">
                    {selected && <Check size={14} strokeWidth={2} />}
                  </span>
                </button>
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}
