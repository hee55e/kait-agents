import type { CSSProperties, Dispatch, KeyboardEvent, SetStateAction } from 'react'
import clsx from 'clsx'
import { Moon, Monitor, RotateCcw, Sun } from 'lucide-react'

import type { Locale } from '../../locales'
import { useTranslation } from '../../locales'
import type { StoreState } from '../../stores/useStore'
import type { ColorStyleMode } from '../../theme/colorStyleContract'
import type { ColorStyleCatalogItem } from '../../theme/colorStyleCatalog'
import { EFFECT_CATALOG } from '../../theme/effectCatalog'
import { FONT_CATALOG, type FontCatalogItem } from '../../theme/fontCatalog'
import { TEXTURE_CATALOG } from '../../theme/textureCatalog'
import { DEFAULT_FONT_SIZE_PX, MAX_FONT_SIZE_PX, MIN_FONT_SIZE_PX } from '../../theme/themeContract'
import CustomBackgroundSection from './CustomBackgroundSection'
import DiffAppearanceSection from './DiffAppearanceSection'
import TextureLabControls from './TextureLabControls'
import AccentColorPicker from '../ui/AccentColorPicker'
import {
  APPEARANCE_SECTION_ITEMS,
  type AppearanceSectionId,
} from './userSettingsNavigation.contract'

interface AppearanceSettingsSectionProps {
  isMobileSettings: boolean
  activeAppearanceSection: AppearanceSectionId
  setActiveAppearanceSection: (sectionId: AppearanceSectionId) => void
  mobileDetailSectionClassName: string
  compactMobileOptionGridClassName: string
  stackedMobileOptionGridClassName: string
  locale: Locale
  setLocale: (locale: Locale) => void
  locales: readonly Locale[]
  getLocaleLabel: (locale: Locale) => string
  theme: StoreState['theme']
  themePreference: StoreState['themePreference']
  setThemePreference: StoreState['setThemePreference']
  texture: StoreState['texture']
  setTexture: StoreState['setTexture']
  effect: StoreState['effect']
  setEffect: StoreState['setEffect']
  colorStyleSlots: StoreState['colorStyleSlots']
  setColorStyleForTheme: StoreState['setColorStyleForTheme']
  darkColorStyleOptions: readonly ColorStyleCatalogItem[]
  lightColorStyleOptions: readonly ColorStyleCatalogItem[]
  diffAppearance: StoreState['diffAppearance']
  setDiffAppearanceMode: StoreState['setDiffAppearanceMode']
  setDiffAppearanceInsertedBaseColor: StoreState['setDiffAppearanceInsertedBaseColor']
  setDiffAppearanceRemovedBaseColor: StoreState['setDiffAppearanceRemovedBaseColor']
  setDiffAppearanceTextHighlightIntensity: StoreState['setDiffAppearanceTextHighlightIntensity']
  setDiffAppearanceLineHighlightIntensity: StoreState['setDiffAppearanceLineHighlightIntensity']
  setDiffAppearanceGutterTintIntensity: StoreState['setDiffAppearanceGutterTintIntensity']
  setDiffAppearanceUnchangedRegionTintIntensity: StoreState['setDiffAppearanceUnchangedRegionTintIntensity']
  setDiffAppearanceHighContrast: StoreState['setDiffAppearanceHighContrast']
  setDiffAppearanceAutoContrastText: StoreState['setDiffAppearanceAutoContrastText']
  font: StoreState['font']
  setFont: StoreState['setFont']
  customFontFamily: StoreState['customFontFamily']
  setCustomFontFamily: StoreState['setCustomFontFamily']
  fontSizePx: StoreState['fontSizePx']
  setFontSizePx: StoreState['setFontSizePx']
  fontSizeInput: string
  setFontSizeInput: Dispatch<SetStateAction<string>>
  commitFontSizeInput: (rawValue: string) => void
  handleFontSizeInputKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void
  activeFontOption: FontCatalogItem
  typographyPreviewStyle: CSSProperties
  effectiveFontStack: string
  backgroundType: StoreState['backgroundType']
  setBackgroundType: StoreState['setBackgroundType']
  backgroundUrl: StoreState['backgroundUrl']
  setBackgroundUrl: StoreState['setBackgroundUrl']
  backgroundOpacity: StoreState['backgroundOpacity']
  setBackgroundOpacity: StoreState['setBackgroundOpacity']
  backgroundBrightness: StoreState['backgroundBrightness']
  setBackgroundBrightness: StoreState['setBackgroundBrightness']
  backgroundBlur: StoreState['backgroundBlur']
  setBackgroundBlur: StoreState['setBackgroundBlur']
  onError: (message: string | null) => void
  onSuccess: (message: string | null) => void
}

export default function AppearanceSettingsSection({
  isMobileSettings,
  activeAppearanceSection,
  setActiveAppearanceSection,
  mobileDetailSectionClassName,
  compactMobileOptionGridClassName,
  stackedMobileOptionGridClassName,
  locale,
  setLocale,
  locales,
  getLocaleLabel,
  theme,
  themePreference,
  setThemePreference,
  texture,
  setTexture,
  effect,
  setEffect,
  colorStyleSlots,
  setColorStyleForTheme,
  darkColorStyleOptions,
  lightColorStyleOptions,
  diffAppearance,
  setDiffAppearanceMode,
  setDiffAppearanceInsertedBaseColor,
  setDiffAppearanceRemovedBaseColor,
  setDiffAppearanceTextHighlightIntensity,
  setDiffAppearanceLineHighlightIntensity,
  setDiffAppearanceGutterTintIntensity,
  setDiffAppearanceUnchangedRegionTintIntensity,
  setDiffAppearanceHighContrast,
  setDiffAppearanceAutoContrastText,
  font,
  setFont,
  customFontFamily,
  setCustomFontFamily,
  fontSizePx,
  setFontSizePx,
  fontSizeInput,
  setFontSizeInput,
  commitFontSizeInput,
  handleFontSizeInputKeyDown,
  activeFontOption,
  typographyPreviewStyle,
  effectiveFontStack,
  backgroundType,
  setBackgroundType,
  backgroundUrl,
  setBackgroundUrl,
  backgroundOpacity,
  setBackgroundOpacity,
  backgroundBrightness,
  setBackgroundBrightness,
  backgroundBlur,
  setBackgroundBlur,
  onError,
  onSuccess,
}: AppearanceSettingsSectionProps) {
  const { t } = useTranslation()

  const activeTextureOption = TEXTURE_CATALOG.find((option) => option.id === texture) ?? TEXTURE_CATALOG[0]
  const activeEffectOption = EFFECT_CATALOG.find((option) => option.id === effect) ?? EFFECT_CATALOG[0]
  const activeColorStyle = colorStyleSlots[theme]
  const activeColorStyleOptions = theme === 'dark' ? darkColorStyleOptions : lightColorStyleOptions
  const activeColorStyleOption = activeColorStyleOptions.find((option) => option.id === activeColorStyle)

  return (
    <div className={clsx('grid min-h-0 gap-4', !isMobileSettings && 'lg:grid-cols-[220px_minmax(0,1fr)]')}>
      <nav
        aria-label={t('userSettings.appearance.sectionNav.label')}
        className={clsx(
          'min-w-0',
          isMobileSettings
            ? 'flex gap-2 overflow-x-auto'
            : 'sticky top-0 h-fit'
        )}
      >
        {APPEARANCE_SECTION_ITEMS.map((section) => {
          const isActiveSection = activeAppearanceSection === section.id
          return (
            <button
              key={section.id}
              type="button"
              onClick={() => setActiveAppearanceSection(section.id)}
              aria-current={isActiveSection ? 'page' : undefined}
              className={clsx(
                'group flex min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ide-accent/35',
                isMobileSettings ? 'w-[184px] shrink-0' : 'w-full',
                isActiveSection
                  ? 'bg-ide-text/[0.08] text-ide-text'
                  : 'text-ide-muted hover:bg-ide-text/[0.05] hover:text-ide-text'
              )}
            >
              <span className="min-w-0">
                <span className="block truncate text-[13px] font-medium">{t(section.titleKey)}</span>
              </span>
            </button>
          )
        })}
      </nav>

      <div className={clsx('min-w-0 space-y-5', isMobileSettings && 'space-y-4')}>
        {activeAppearanceSection === 'language' ? (
          <>
            {/* 언어 섹션 */}
            <div className={clsx('space-y-4', mobileDetailSectionClassName)}>
              <h3 className="text-sm font-medium text-ide-text">{t('userSettings.appearance.language.title')}</h3>
              <p className="text-xs text-ide-muted">{t('userSettings.appearance.language.description')}</p>
              <div className={compactMobileOptionGridClassName}>
                {locales.map((optionLocale) => (
                  <button
                    key={optionLocale}
                    onClick={() => setLocale(optionLocale)}
                    className={`flex min-w-0 items-center justify-between gap-3 border-b border-ide-border/40 px-2 py-3 text-left transition-colors ${locale === optionLocale
                      ? 'text-ide-text'
                      : 'text-ide-muted hover:text-ide-text'
                      }`}
                  >
                    <div className="min-w-0 break-words font-medium">{getLocaleLabel(optionLocale)}</div>
                    <span className="shrink-0 text-xs uppercase text-ide-muted">{optionLocale}</span>
                  </button>
                ))}
              </div>
              <p className="text-xs text-ide-muted">{t('userSettings.appearance.language.help')}</p>
            </div>
          </>
        ) : null}

        {activeAppearanceSection === 'theme' ? (
          <div className={clsx('settings-theme-section', mobileDetailSectionClassName)}>
            <div className="settings-theme-header">
              <div className="settings-theme-header__copy">
                <h3>{t('userSettings.appearance.themeMode')}</h3>
              </div>
              <div className="settings-theme-mode-group" role="group" aria-label={t('userSettings.appearance.themeMode')}>
                {([
                  { id: 'system', Icon: Monitor, labelKey: 'userSettings.appearance.theme.systemTitle' },
                  { id: 'light', Icon: Sun, labelKey: 'userSettings.appearance.theme.lightTitle' },
                  { id: 'dark', Icon: Moon, labelKey: 'userSettings.appearance.theme.darkTitle' },
                ] as const).map(({ id, Icon, labelKey }) => (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setThemePreference(id)}
                    aria-pressed={themePreference === id}
                    title={t(labelKey)}
                    aria-label={t(labelKey)}
                    className={clsx(
                      'settings-theme-mode-btn',
                      themePreference === id && 'settings-theme-mode-btn--active'
                    )}
                  >
                    <Icon size={16} />
                  </button>
                ))}
              </div>
            </div>

            <div className="settings-theme-preview" data-preview-theme={theme}>
              <div className="settings-theme-preview__stage">
                <div className="settings-theme-preview__window">
                  <div className="settings-theme-preview__topbar">
                    <span />
                    <span />
                    <span />
                  </div>
                  <div className="settings-theme-preview__body">
                    <div className="settings-theme-preview__rail">
                      <span className="settings-theme-preview__rail-dot settings-theme-preview__rail-dot--active" />
                      <span className="settings-theme-preview__rail-dot" />
                      <span className="settings-theme-preview__rail-dot" />
                    </div>
                    <div className="settings-theme-preview__content">
                      <div className="settings-theme-preview__hero-line" />
                      <div className="settings-theme-preview__rows">
                        <span />
                        <span />
                        <span />
                      </div>
                      <div className="settings-theme-preview__cards">
                        <span />
                        <span />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
              <div className="settings-theme-preview__copy">
                <div className="settings-theme-preview__eyebrow">{t('userSettings.appearance.theme.previewEyebrow')}</div>
                <div className="settings-theme-preview__title">{t('userSettings.appearance.theme.previewTitle')}</div>
                <p>{t('userSettings.appearance.theme.previewDescription')}</p>
              </div>
            </div>

            <div className="settings-theme-control-panel">
              <div className="settings-theme-accent-row">
                <div className="settings-theme-accent-row__copy">
                  <div>{t('userSettings.appearance.theme.accentTitle')}</div>
                  <p>{t('userSettings.appearance.theme.accentDescription')}</p>
                </div>
                <AccentColorPicker
                  className="settings-theme-accent-picker"
                  surfaceVariant="solid"
                  preferredPlacement="bottom-end"
                  buttonLabel={t('settings.accentColor')}
                />
              </div>
            </div>
          </div>
        ) : null}

        {activeAppearanceSection === 'materials' ? (
          <div className="settings-materials-section">
            <div
              className={clsx('settings-materials-preview', mobileDetailSectionClassName)}
              data-material={texture}
              data-effect={effect}
              data-palette={activeColorStyle}
            >
              <div className="settings-materials-preview__visual" aria-hidden="true">
                <div className="settings-materials-preview__crescent">
                  <span className="settings-materials-preview__orb settings-materials-preview__orb--primary" />
                  <span className="settings-materials-preview__orb settings-materials-preview__orb--secondary" />
                  <span className="settings-materials-preview__surface" />
                </div>
              </div>
              <div className="settings-materials-preview__copy">
                <div className="settings-materials-preview__eyebrow">
                  {t('userSettings.appearance.sectionNav.materialsTitle')}
                </div>
                <div className="settings-materials-preview__title">
                  {t('userSettings.appearance.materialsPreview.title')}
                </div>
                <p>{t('userSettings.appearance.materialsPreview.description')}</p>
                <div className="settings-materials-preview__chips">
                  <span>
                    <strong>{t('userSettings.appearance.texture.title')}</strong>
                    {t(activeTextureOption.titleKey)}
                  </span>
                  <span>
                    <strong>{t('userSettings.appearance.effect.title')}</strong>
                    {t(activeEffectOption.titleKey)}
                  </span>
                  {activeColorStyleOption ? (
                    <span>
                      <strong>{t('userSettings.appearance.colorStyle.title')}</strong>
                      {t(activeColorStyleOption.titleKey)}
                    </span>
                  ) : null}
                </div>
              </div>
            </div>

            {/* 텍스처 팩 섹션 */}
            <div className={clsx('space-y-4', mobileDetailSectionClassName)}>
              <h3 className="text-sm font-medium text-ide-text">{t('userSettings.appearance.texture.title')}</h3>
              <p className="text-xs text-ide-muted">{t('userSettings.appearance.texture.description')}</p>
              <div className={stackedMobileOptionGridClassName}>
                {TEXTURE_CATALOG.map((textureOption) => {
                  const isActive = texture === textureOption.id
                  const titleAccentClass = textureOption.titleClassName || 'text-ide-text'
                  const descriptionAccentClass = textureOption.descriptionClassName || ''

                  return (
                    <button
                      key={textureOption.id}
                      onClick={() => setTexture(textureOption.id)}
                      className={clsx(
                        'settings-option-card min-w-0 p-4 text-left',
                        isActive && 'settings-option-card--active'
                      )}
                    >
                      <div className="mb-2 flex min-w-0 items-start gap-3">
                        <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border text-[10px] font-bold opacity-80 ${textureOption.previewClass}`}>
                          {textureOption.previewLabel}
                        </div>
                        <div className={clsx('min-w-0 break-words text-[15px] font-medium leading-6', titleAccentClass)}>
                          {t(textureOption.titleKey)}
                        </div>
                      </div>
                      <p className={clsx('break-words text-xs leading-5 text-ide-muted', descriptionAccentClass)}>
                        {t(textureOption.descriptionKey)}
                      </p>
                    </button>
                  )
                })}
              </div>
            </div>

            {/* 효과 레이어 섹션 */}
            <div className={clsx('space-y-4', mobileDetailSectionClassName)}>
              <h3 className="text-sm font-medium text-ide-text">{t('userSettings.appearance.effect.title')}</h3>
              <p className="text-xs text-ide-muted">{t('userSettings.appearance.effect.description')}</p>
              <div className={stackedMobileOptionGridClassName}>
                {EFFECT_CATALOG.map((effectOption) => {
                  const isActive = effect === effectOption.id

                  return (
                    <button
                      key={effectOption.id}
                      onClick={() => setEffect(effectOption.id)}
                      className={clsx(
                        'settings-option-card min-w-0 p-4 text-left',
                        isActive && 'settings-option-card--active'
                      )}
                    >
                      <div className="mb-2 flex min-w-0 items-start gap-3">
                        <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border text-[10px] font-bold opacity-80 ${effectOption.previewClass}`}>
                          {effectOption.previewLabel}
                        </div>
                        <div className="min-w-0 break-words text-[15px] font-medium leading-6 text-ide-text">
                          {t(effectOption.titleKey)}
                        </div>
                      </div>
                      <p className="break-words text-xs leading-5 text-ide-muted">
                        {t(effectOption.descriptionKey)}
                      </p>
                    </button>
                  )
                })}
              </div>
            </div>

            <TextureLabControls
              texture={texture}
              currentTheme={theme}
              paletteSlots={[
                {
                  theme: 'dark',
                  label: t('userSettings.appearance.colorStyle.darkPalette'),
                  activeStyle: colorStyleSlots.dark,
                  options: darkColorStyleOptions,
                  onSelect: (style: ColorStyleMode) => setColorStyleForTheme('dark', style),
                },
                {
                  theme: 'light',
                  label: t('userSettings.appearance.colorStyle.whitePalette'),
                  activeStyle: colorStyleSlots.light,
                  options: lightColorStyleOptions,
                  onSelect: (style: ColorStyleMode) => setColorStyleForTheme('light', style),
                },
              ]}
            />
          </div>
        ) : null}

        {activeAppearanceSection === 'editor' ? (
          <DiffAppearanceSection
            theme={theme}
            colorStyle={colorStyleSlots[theme]}
            texture={texture}
            diffAppearance={diffAppearance}
            setDiffAppearanceMode={setDiffAppearanceMode}
            setDiffAppearanceInsertedBaseColor={setDiffAppearanceInsertedBaseColor}
            setDiffAppearanceRemovedBaseColor={setDiffAppearanceRemovedBaseColor}
            setDiffAppearanceTextHighlightIntensity={setDiffAppearanceTextHighlightIntensity}
            setDiffAppearanceLineHighlightIntensity={setDiffAppearanceLineHighlightIntensity}
            setDiffAppearanceGutterTintIntensity={setDiffAppearanceGutterTintIntensity}
            setDiffAppearanceUnchangedRegionTintIntensity={setDiffAppearanceUnchangedRegionTintIntensity}
            setDiffAppearanceHighContrast={setDiffAppearanceHighContrast}
            setDiffAppearanceAutoContrastText={setDiffAppearanceAutoContrastText}
            containerClassName={mobileDetailSectionClassName}
            optionGridClassName={compactMobileOptionGridClassName}
          />
        ) : null}

        {activeAppearanceSection === 'typography' ? (
          <>
            {/* 폰트 섹션 */}
            <div className={clsx('space-y-4', mobileDetailSectionClassName)}>
              <h3 className="text-sm font-medium text-ide-text">{t('userSettings.appearance.font.title')}</h3>
              <p className="text-xs text-ide-muted">{t('userSettings.appearance.font.description')}</p>
              <div className={stackedMobileOptionGridClassName}>
                {FONT_CATALOG.map((fontOption) => {
                  const isActive = font === fontOption.id
                  return (
                    <button
                      key={fontOption.id}
                      onClick={() => setFont(fontOption.id)}
                      className={clsx(
                        'settings-option-card min-w-0 p-4 text-left',
                        isActive && 'settings-option-card--active'
                      )}
                    >
                      <div className="mb-2 flex min-w-0 items-start gap-3">
                        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-ide-border/70 text-[10px] font-bold opacity-80 text-ide-text">
                          {fontOption.previewLabel}
                        </div>
                        <div className="min-w-0 break-words text-[15px] font-medium leading-6 text-ide-text">
                          {t(fontOption.titleKey)}
                        </div>
                      </div>
                      <p className="break-words text-xs leading-5 text-ide-muted">
                        {t(fontOption.descriptionKey)}
                      </p>
                      <div
                        className="mt-3 rounded-md border border-ide-border/60 px-2 py-1.5 text-xs text-ide-text"
                        style={fontOption.previewStyle}
                      >
                        {fontOption.previewText}
                      </div>
                    </button>
                  )
                })}
              </div>

              <div className="grid gap-4 xl:grid-cols-2">
                <div className="settings-glass-card space-y-3 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-ide-text">
                        {t('userSettings.appearance.font.sizeLabel')}
                      </div>
                      <div className="text-[11px] leading-5 text-ide-muted">
                        {t('userSettings.appearance.font.sizeDescription')}
                      </div>
                    </div>
                    <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-medium tracking-[0.12em]">
                      {fontSizePx}px
                    </span>
                  </div>
                  <input
                    type="range"
                    min={MIN_FONT_SIZE_PX}
                    max={MAX_FONT_SIZE_PX}
                    step={1}
                    value={fontSizePx}
                    onChange={(event) => setFontSizePx(Number(event.currentTarget.value))}
                    className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                    style={{ accentColor: 'var(--accent-primary)' }}
                  />
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => setFontSizePx(fontSizePx - 1)}
                      disabled={fontSizePx <= MIN_FONT_SIZE_PX}
                      className="settings-action-btn inline-flex h-9 w-9 items-center justify-center text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      -
                    </button>
                    <input
                      type="number"
                      inputMode="numeric"
                      min={MIN_FONT_SIZE_PX}
                      max={MAX_FONT_SIZE_PX}
                      step={1}
                      value={fontSizeInput}
                      onChange={(event) => setFontSizeInput(event.currentTarget.value)}
                      onBlur={() => commitFontSizeInput(fontSizeInput)}
                      onKeyDown={handleFontSizeInputKeyDown}
                      className="input w-24"
                    />
                    <span className="text-xs text-ide-muted">px</span>
                    <button
                      type="button"
                      onClick={() => setFontSizePx(fontSizePx + 1)}
                      disabled={fontSizePx >= MAX_FONT_SIZE_PX}
                      className="settings-action-btn inline-flex h-9 w-9 items-center justify-center text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      +
                    </button>
                    <button
                      type="button"
                      onClick={() => setFontSizePx(DEFAULT_FONT_SIZE_PX)}
                      className="settings-action-btn inline-flex items-center gap-2 px-3 py-2 text-xs font-medium"
                    >
                      <RotateCcw size={14} />
                      {t('userSettings.appearance.font.sizeReset')}
                    </button>
                  </div>
                </div>

                <div className="settings-glass-card space-y-3 p-4">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-ide-text">
                        {t('userSettings.appearance.font.customLabel')}
                      </div>
                      <div className="text-[11px] leading-5 text-ide-muted">
                        {t('userSettings.appearance.font.customDescription')}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setCustomFontFamily('')}
                      disabled={!customFontFamily}
                      className="settings-action-btn inline-flex items-center gap-2 px-3 py-1.5 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      <RotateCcw size={14} />
                      {t('userSettings.appearance.font.customReset')}
                    </button>
                  </div>
                  <input
                    type="text"
                    value={customFontFamily}
                    onChange={(event) => setCustomFontFamily(event.currentTarget.value)}
                    placeholder={t('userSettings.appearance.font.customPlaceholder')}
                    className="input"
                    spellCheck={false}
                  />
                  <div className="text-[11px] leading-5 text-ide-muted">
                    {t('userSettings.appearance.font.customHelp')}
                  </div>
                </div>
              </div>

              <div className="settings-note-surface space-y-3 px-4 py-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-xs font-medium text-ide-text">
                      {t('userSettings.appearance.font.previewLabel')}
                    </div>
                    <div className="text-[11px] leading-5 text-ide-muted">
                      {t('userSettings.appearance.font.previewDescription')}
                    </div>
                  </div>
                  <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-medium tracking-[0.12em]">
                    {t(activeFontOption.titleKey)} · {fontSizePx}px
                  </span>
                </div>
                <div
                  className="rounded-md border border-ide-border/60 px-3 py-3 text-ide-text"
                  style={typographyPreviewStyle}
                >
                  {t('userSettings.appearance.font.previewSample')}
                </div>
                <div className="break-all text-[11px] leading-5 text-ide-muted">
                  {effectiveFontStack}
                </div>
              </div>
            </div>
          </>
        ) : null}

        {activeAppearanceSection === 'background' ? (
          <CustomBackgroundSection
            backgroundType={backgroundType}
            setBackgroundType={setBackgroundType}
            backgroundUrl={backgroundUrl}
            setBackgroundUrl={setBackgroundUrl}
            backgroundOpacity={backgroundOpacity}
            setBackgroundOpacity={setBackgroundOpacity}
            backgroundBrightness={backgroundBrightness}
            setBackgroundBrightness={setBackgroundBrightness}
            backgroundBlur={backgroundBlur}
            setBackgroundBlur={setBackgroundBlur}
            onError={onError}
            onSuccess={onSuccess}
            containerClassName={mobileDetailSectionClassName}
            optionGridClassName={compactMobileOptionGridClassName}
          />
        ) : null}
      </div>
    </div>
  )
}
