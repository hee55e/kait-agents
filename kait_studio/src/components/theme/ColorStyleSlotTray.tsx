import type { CSSProperties } from 'react'
import clsx from 'clsx'
import { Check } from 'lucide-react'

import { useTranslation } from '../../locales'
import type { ColorStyleCatalogItem } from '../../theme/colorStyleCatalog'
import type { ColorStyleMode } from '../../theme/colorStyleContract'
import type { TextureMode, ThemeMode } from '../../theme/themeContract'

export interface ColorStyleSlotControl {
  theme: ThemeMode
  label: string
  activeStyle: ColorStyleMode
  options: readonly ColorStyleCatalogItem[]
  onSelect: (style: ColorStyleMode) => void
}

interface ColorStyleSlotTrayProps {
  currentTheme: ThemeMode
  slots: readonly ColorStyleSlotControl[]
  layout?: 'inline' | 'stacked'
  className?: string
  showSimulator?: boolean
  previewTexture?: TextureMode
  previewStyleByColorStyle?: Partial<Record<ColorStyleMode, CSSProperties>>
  compact?: boolean
}

function ColorStyleSlotTray({
  currentTheme,
  slots,
  layout = 'inline',
  className,
  showSimulator = false,
  previewTexture = 'clean',
  previewStyleByColorStyle,
  compact = false,
}: ColorStyleSlotTrayProps) {
  const { t } = useTranslation()

  return (
    <div
      className={clsx(
        layout === 'inline' ? 'flex flex-wrap justify-end gap-2' : 'grid gap-2',
        className,
      )}
    >
      {slots.map((slot) => {
        const isLiveTheme = currentTheme === slot.theme
        const activeOption = slot.options.find((option) => option.id === slot.activeStyle) ?? slot.options[0]
        return (
          <div
            key={slot.theme}
            className={clsx(
              compact
                ? 'settings-slot-group settings-slot-group--compact min-w-0 px-2 py-2 transition-colors'
                : 'settings-slot-group min-w-0 px-3 py-3 transition-colors',
              isLiveTheme && 'settings-slot-group--live',
            )}
          >
            <div className={clsx('flex flex-wrap items-center gap-2', compact ? 'mb-1.5' : 'mb-2')}>
              <span className="text-[10px] font-semibold uppercase tracking-[0.18em]">
                {slot.label}
              </span>
              <span
                className={clsx(
                  'h-1.5 w-1.5 rounded-full',
                  isLiveTheme ? 'bg-ide-accent' : '',
                )}
              />
              {isLiveTheme ? (
                <span className="settings-inline-chip px-2 py-0.5 text-[9px] font-medium uppercase tracking-[0.16em]">
                  {t('userSettings.appearance.textureLab.live')}
                </span>
              ) : null}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {slot.options.map((option) => {
                const isSelected = option.id === slot.activeStyle
                return (
                  <button
                    type="button"
                    key={`${slot.theme}-${option.id}`}
                    onClick={() => {
                      if (isSelected) return
                      slot.onSelect(option.id)
                    }}
                    aria-pressed={isSelected}
                    className={clsx(
                      'settings-swatch-button group relative flex h-9 w-9 items-center justify-center rounded-full',
                      isSelected && 'settings-swatch-button--active',
                    )}
                    title={`${t(option.titleKey)} - ${t(option.descriptionKey)}`}
                  >
                    <span
                      className={clsx(
                        'flex h-7 w-7 items-center justify-center rounded-full border text-[9px] font-semibold uppercase tracking-[0.16em]',
                        option.previewClass,
                      )}
                    >
                      {option.previewLabel}
                    </span>
                    {isSelected ? (
                      <span className="settings-swatch-status absolute -right-0.5 -top-0.5 flex h-4 w-4 items-center justify-center rounded-full">
                        <Check size={10} />
                      </span>
                    ) : null}
                  </button>
                )
              })}
            </div>
            {showSimulator && activeOption ? (
              <div className="settings-slot-preview mt-3">
                <div
                  data-theme={slot.theme}
                  data-color-style={activeOption.id}
                  data-texture={previewTexture}
                  className="settings-slot-preview-scope min-w-0"
                  style={previewStyleByColorStyle?.[activeOption.id]}
                >
                  <div className="settings-gradient-simulator" aria-hidden="true">
                    <span className="settings-gradient-simulator__badge">{activeOption.previewLabel}</span>
                    <span className="settings-gradient-simulator__focus settings-gradient-simulator__focus--a" />
                    <span className="settings-gradient-simulator__focus settings-gradient-simulator__focus--b" />
                    <div className="settings-gradient-simulator__stage">
                      <div className="settings-gradient-simulator__palette">
                        <span className="settings-gradient-simulator__palette-tone settings-gradient-simulator__palette-tone--base" />
                        <span className="settings-gradient-simulator__palette-tone settings-gradient-simulator__palette-tone--mantle" />
                        <span className="settings-gradient-simulator__palette-tone settings-gradient-simulator__palette-tone--surface" />
                        <span className="settings-gradient-simulator__palette-tone settings-gradient-simulator__palette-tone--elevated" />
                        <span className="settings-gradient-simulator__palette-tone settings-gradient-simulator__palette-tone--chrome" />
                      </div>
                      <div className="settings-gradient-simulator__workspace">
                        <div className="settings-gradient-simulator__rail">
                          <span className="settings-gradient-simulator__rail-dot settings-gradient-simulator__rail-dot--active" />
                          <span className="settings-gradient-simulator__rail-dot" />
                          <span className="settings-gradient-simulator__rail-dot" />
                        </div>
                        <div className="settings-gradient-simulator__hero">
                          <div className="settings-gradient-simulator__hero-kicker" />
                          <div className="settings-gradient-simulator__hero-line settings-gradient-simulator__hero-line--title" />
                          <div className="settings-gradient-simulator__hero-line settings-gradient-simulator__hero-line--body" />
                          <div className="settings-gradient-simulator__hero-grid">
                            <span className="settings-gradient-simulator__hero-card settings-gradient-simulator__hero-card--surface" />
                            <span className="settings-gradient-simulator__hero-card settings-gradient-simulator__hero-card--elevated" />
                            <span className="settings-gradient-simulator__hero-card settings-gradient-simulator__hero-card--chrome" />
                          </div>
                        </div>
                      </div>
                      <div className="settings-gradient-simulator__panel">
                        <div className="settings-gradient-simulator__chrome" />
                        <div className="settings-gradient-simulator__content">
                          <div className="settings-gradient-simulator__pill" />
                          <div className="settings-gradient-simulator__line" />
                          <div className="settings-gradient-simulator__line settings-gradient-simulator__line--short" />
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
                <div className="mt-2 space-y-1">
                  <div className="text-[11px] font-medium text-ide-text">
                    {t(activeOption.titleKey)}
                  </div>
                  <p className="text-[10px] leading-4 text-ide-muted">
                    {t(activeOption.descriptionKey)}
                  </p>
                </div>
              </div>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}

export default ColorStyleSlotTray
