import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'
import clsx from 'clsx'
import { Check, RotateCcw, Sparkles } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import type { ThemeMode, TextureMode } from '../../theme/themeContract'
import { TEXTURE_CATALOG } from '../../theme/textureCatalog'
import { getTextureDetailContract } from '../../theme/textureDetailRegistry'
import {
  COLOR_STYLE_GRADIENT_CONTROLS,
  COLOR_STYLE_GRADIENT_DEFAULTS,
  COLOR_STYLE_GRADIENT_TEMPLATE_IDS,
  applyColorStyleGradientSettingsToRoot,
  buildColorStyleGradientVariableMap,
  isColorStyleGradientTemplateId,
  isGradientColorStyle,
  persistColorStyleGradientSettings,
  readInitialColorStyleGradientSettings,
  readInitialColorStyleGradientSettingsMap,
  sanitizeColorStyleGradientSettings,
  type ColorStyleGradientControlId,
  type ColorStyleGradientSettings,
  type ColorStyleGradientTemplateId,
  type GradientColorStyleMode,
} from '../../theme/colorStyleGradientContract'
import ColorStyleSlotTray, { type ColorStyleSlotControl } from '../theme/ColorStyleSlotTray'
import { getTextureDetailRenderer } from './textureDetailRenderers'

interface TextureLabControlsProps {
  texture: TextureMode
  currentTheme: ThemeMode
  paletteSlots: readonly ColorStyleSlotControl[]
}

const GRADIENT_FIELD_GROUPS: ReadonlyArray<readonly ColorStyleGradientControlId[]> = Object.freeze([
  ['focusAX', 'focusAY', 'focusAStop', 'focusBX', 'focusBY', 'focusBStop'],
  ['softness', 'blend', 'interpolation'],
  ['canvasAngle', 'canvasMidStop', 'panelAngle', 'panelMidStop', 'chromeAngle', 'chromeMidStop'],
])

const gradientFieldLabelKey = (fieldId: ColorStyleGradientControlId): TranslationKey => (
  `userSettings.appearance.colorStyle.gradient.fields.${fieldId}.label` as TranslationKey
)

const gradientFieldDescriptionKey = (fieldId: ColorStyleGradientControlId): TranslationKey => (
  `userSettings.appearance.colorStyle.gradient.fields.${fieldId}.description` as TranslationKey
)

const gradientTemplateTitleKey = (templateId: ColorStyleGradientTemplateId): TranslationKey => (
  `userSettings.appearance.colorStyle.gradient.templates.${templateId}.title` as TranslationKey
)

const gradientTemplateDescriptionKey = (templateId: ColorStyleGradientTemplateId): TranslationKey => (
  `userSettings.appearance.colorStyle.gradient.templates.${templateId}.description` as TranslationKey
)

const formatGradientControlValue = (
  id: ColorStyleGradientControlId,
  value: number,
  unit: string,
): string => {
  if (id.endsWith('Angle')) return `${value.toFixed(0)}${unit}`
  return `${value.toFixed(0)}${unit}`
}

function TextureLabControls({
  texture,
  currentTheme,
  paletteSlots,
}: TextureLabControlsProps) {
  const { t } = useTranslation()
  const [gradientSettingsByStyle, setGradientSettingsByStyle] = useState<Record<
    GradientColorStyleMode,
    ColorStyleGradientSettings
  >>(() => readInitialColorStyleGradientSettingsMap())

  const liveColorStyle = useMemo(
    () => paletteSlots.find((slot) => slot.theme === currentTheme)?.activeStyle ?? null,
    [currentTheme, paletteSlots],
  )

  const gradientEditableSlots = useMemo(
    () => paletteSlots.filter((slot): slot is ColorStyleSlotControl & { activeStyle: GradientColorStyleMode } => (
      isGradientColorStyle(slot.activeStyle)
    )),
    [paletteSlots],
  )

  const preferredGradientTheme = useMemo<ThemeMode | null>(
    () => gradientEditableSlots.find((slot) => slot.theme === currentTheme)?.theme ?? gradientEditableSlots[0]?.theme ?? null,
    [currentTheme, gradientEditableSlots],
  )

  const [gradientTargetTheme, setGradientTargetTheme] = useState<ThemeMode | null>(preferredGradientTheme)

  useEffect(() => {
    if (!preferredGradientTheme) {
      if (gradientTargetTheme !== null) setGradientTargetTheme(null)
      return
    }

    if (!gradientTargetTheme || !gradientEditableSlots.some((slot) => slot.theme === gradientTargetTheme)) {
      setGradientTargetTheme(preferredGradientTheme)
    }
  }, [gradientEditableSlots, gradientTargetTheme, preferredGradientTheme])

  const gradientTargetSlot = useMemo(
    () => gradientEditableSlots.find((slot) => slot.theme === gradientTargetTheme) ?? gradientEditableSlots[0] ?? null,
    [gradientEditableSlots, gradientTargetTheme],
  )

  const gradientTargetStyle = gradientTargetSlot?.activeStyle ?? null
  const gradientTargetOption = gradientTargetSlot?.options.find((option) => option.id === gradientTargetStyle) ?? null
  const gradientTargetSettings = gradientTargetStyle ? gradientSettingsByStyle[gradientTargetStyle] : null

  const gradientPreviewStyleByColorStyle = useMemo<Partial<Record<string, CSSProperties>>>(() => {
    return Object.fromEntries(
      Object.entries(gradientSettingsByStyle).map(([colorStyle, recipe]) => [
        colorStyle,
        buildColorStyleGradientVariableMap(recipe) as CSSProperties,
      ]),
    )
  }, [gradientSettingsByStyle])

  const commitGradientSettings = useCallback(
    (
      colorStyle: GradientColorStyleMode,
      updater:
        | Partial<ColorStyleGradientSettings>
        | ((prev: ColorStyleGradientSettings) => Partial<ColorStyleGradientSettings>),
    ) => {
      setGradientSettingsByStyle((prev) => {
        const current = prev[colorStyle] ?? readInitialColorStyleGradientSettings(colorStyle)
        const patch = typeof updater === 'function' ? updater(current) : updater
        const next = sanitizeColorStyleGradientSettings(colorStyle, {
          ...current,
          ...patch,
        })
        persistColorStyleGradientSettings(colorStyle, next)
        if (liveColorStyle === colorStyle) {
          applyColorStyleGradientSettingsToRoot(document.documentElement, colorStyle, next)
        }
        return {
          ...prev,
          [colorStyle]: next,
        }
      })
    },
    [liveColorStyle],
  )

  const currentTextureOption = TEXTURE_CATALOG.find((option) => option.id === texture) ?? TEXTURE_CATALOG[0]
  const currentTextureLabel = t(currentTextureOption.titleKey)
  const detailContract = getTextureDetailContract(texture)
  const DetailPanel = getTextureDetailRenderer(detailContract.rendererId)

  return (
    <section className="settings-glass-section space-y-5 p-5">
      <div className="space-y-1.5">
        <div className="flex items-center gap-2 text-xs uppercase tracking-[0.22em]">
          <Sparkles size={14} />
          <span>{t('userSettings.appearance.textureLab.kicker')}</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-ide-text">{t('userSettings.appearance.textureLab.title')}</h3>
          <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-medium uppercase tracking-[0.18em]">
            {t('userSettings.appearance.textureLab.selectedTexture', { texture: currentTextureLabel })}
          </span>
        </div>
        <p className="max-w-3xl text-xs leading-5 text-ide-muted">
          {t('userSettings.appearance.textureLab.description', { texture: currentTextureLabel })}
        </p>
      </div>

      <ColorStyleSlotTray
        currentTheme={currentTheme}
        slots={paletteSlots}
        layout="stacked"
        className="grid gap-4 xl:grid-cols-2 xl:items-start"
        showSimulator
        previewTexture={texture}
        previewStyleByColorStyle={gradientPreviewStyleByColorStyle}
      />

      {detailContract.supportsDetailControls && DetailPanel ? (
        <DetailPanel />
      ) : (
        <div className="settings-note-surface px-4 py-3 text-xs leading-5 text-ide-muted">
          {t('userSettings.appearance.textureLab.detailUnavailable', { texture: currentTextureLabel })}
        </div>
      )}

      <div className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="text-xs font-semibold uppercase tracking-[0.16em]">
              {t('userSettings.appearance.colorStyle.gradient.title')}
            </div>
            <p className="max-w-3xl text-xs leading-5 text-ide-muted">
              {t('userSettings.appearance.colorStyle.gradient.description')}
            </p>
          </div>
          {gradientTargetStyle ? (
            <button
              type="button"
              onClick={() => commitGradientSettings(gradientTargetStyle, COLOR_STYLE_GRADIENT_DEFAULTS[gradientTargetStyle])}
              className="settings-action-btn inline-flex items-center gap-2 px-3 py-1.5 text-xs font-medium"
            >
              <RotateCcw size={14} />
              {t('userSettings.appearance.colorStyle.gradient.reset')}
            </button>
          ) : null}
        </div>

        {gradientEditableSlots.length > 1 ? (
          <div className="settings-segmented inline-flex flex-wrap items-center gap-2 rounded-full p-1">
            {gradientEditableSlots.map((slot) => {
              const isActiveSlot = slot.theme === gradientTargetTheme
              return (
                <button
                  type="button"
                  key={`gradient-slot-${slot.theme}`}
                  onClick={() => setGradientTargetTheme(slot.theme)}
                  className={clsx(
                    'settings-segmented-option rounded-full px-3 py-1.5 text-xs font-medium',
                    isActiveSlot && 'settings-segmented-option--active',
                  )}
                >
                  {slot.label}
                </button>
              )
            })}
          </div>
        ) : null}

        {gradientTargetStyle && gradientTargetOption ? (
          <>
            <div className="settings-note-surface flex flex-wrap items-center justify-between gap-2 px-4 py-3">
              <div className="text-xs font-medium text-ide-text">
                {gradientTargetSlot?.label} · {t(gradientTargetOption.titleKey)}
              </div>
              <div className="text-[11px] leading-5 text-ide-muted">
                {t('userSettings.appearance.colorStyle.gradient.liveHint')}
              </div>
            </div>

            <div className="space-y-3">
              <div className="text-xs font-semibold uppercase tracking-[0.16em]">
                {t('userSettings.appearance.colorStyle.gradient.templateTitle')}
              </div>
              <div className="grid gap-3 lg:grid-cols-3">
                {COLOR_STYLE_GRADIENT_TEMPLATE_IDS.map((templateId) => {
                  const isActive = gradientTargetSettings?.template === templateId
                  return (
                    <button
                      type="button"
                      key={`gradient-template-${templateId}`}
                      onClick={() => {
                        if (!gradientTargetStyle || !isColorStyleGradientTemplateId(templateId)) return
                        commitGradientSettings(gradientTargetStyle, { template: templateId })
                      }}
                      className={clsx(
                        'settings-option-card px-4 py-4 text-left',
                        isActive && 'settings-option-card--active',
                      )}
                    >
                      <div className="mb-2 flex items-center justify-between">
                        <div className="text-sm font-medium text-ide-text">
                          {t(gradientTemplateTitleKey(templateId))}
                        </div>
                        {isActive ? <Check size={15} className="text-ide-accent" /> : null}
                      </div>
                      <p className="text-xs leading-5 text-ide-muted">
                        {t(gradientTemplateDescriptionKey(templateId))}
                      </p>
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="grid gap-4 xl:grid-cols-3">
              {GRADIENT_FIELD_GROUPS.map((group, groupIndex) => {
                const activeSettings = gradientSettingsByStyle[gradientTargetStyle]
                return (
                  <div
                    key={`gradient-group-${groupIndex}`}
                    className="settings-glass-card space-y-3 p-4"
                  >
                    {group.map((fieldId) => {
                      const field = COLOR_STYLE_GRADIENT_CONTROLS.find((item) => item.id === fieldId)
                      if (!field) return null

                      return (
                        <label key={field.id} className="block space-y-2">
                          <div className="flex items-start justify-between gap-3">
                            <div className="min-w-0">
                              <div className="text-xs font-medium text-ide-text">
                                {t(gradientFieldLabelKey(field.id))}
                              </div>
                              <div className="text-[11px] leading-5 text-ide-muted">
                                {t(gradientFieldDescriptionKey(field.id))}
                              </div>
                            </div>
                            <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-medium tracking-[0.12em]">
                              {formatGradientControlValue(field.id, activeSettings[field.id], field.unit)}
                            </span>
                          </div>
                          <input
                            type="range"
                            min={field.min}
                            max={field.max}
                            step={field.step}
                            value={activeSettings[field.id]}
                            onChange={(event) => {
                              const nextValue = Number(event.currentTarget.value)
                              commitGradientSettings(gradientTargetStyle, {
                                [field.id]: nextValue,
                              } as Partial<ColorStyleGradientSettings>)
                            }}
                            className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                            style={{ accentColor: 'var(--accent-primary)' }}
                          />
                        </label>
                      )
                    })}
                  </div>
                )
              })}
            </div>
          </>
        ) : (
          <div className="settings-note-surface px-4 py-3 text-xs leading-5 text-ide-muted">
            {t('userSettings.appearance.colorStyle.gradient.inactive')}
          </div>
        )}
      </div>
    </section>
  )
}

export default TextureLabControls
