import { useCallback, useMemo, useState } from 'react'
import clsx from 'clsx'
import { Check, RotateCcw } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import {
  GLASS_TEXTURE_CONTROLS,
  GLASS_TEXTURE_DEFAULTS,
  GLASS_TEXTURE_PRESET_IDS,
  GLASS_TEXTURE_PRESETS,
  applyGlassTextureSettingsToRoot,
  persistGlassTextureSettings,
  readInitialGlassTextureSettings,
  sanitizeGlassTextureSettings,
  type GlassTextureControlId,
  type GlassTexturePresetId,
  type GlassTextureSettings,
} from '../../theme/glassTextureContract'

const FIELD_GROUPS: ReadonlyArray<readonly GlassTextureControlId[]> = Object.freeze([
  ['depth', 'canvasDepth', 'shadow', 'glow'],
  ['blur', 'saturation', 'surfaceAlpha', 'borderAlpha', 'tint'],
  ['radius', 'accentSoftness', 'noise', 'grid'],
])

const isSameSettings = (left: GlassTextureSettings, right: GlassTextureSettings): boolean => (
  GLASS_TEXTURE_CONTROLS.every(({ id }) => left[id] === right[id])
)

const formatControlValue = (
  id: GlassTextureControlId,
  value: number,
  unit: string,
): string => {
  if (id === 'saturation') return `${value.toFixed(0)}${unit}`
  if (id === 'blur' || id === 'radius') return `${value.toFixed(0)}${unit}`
  return `${value.toFixed(1).replace(/\.0$/, '')}${unit}`
}

const presetTitleKey = (presetId: GlassTexturePresetId): TranslationKey => (
  `userSettings.appearance.glass.presets.${presetId}.title` as TranslationKey
)

const presetDescriptionKey = (presetId: GlassTexturePresetId): TranslationKey => (
  `userSettings.appearance.glass.presets.${presetId}.description` as TranslationKey
)

const fieldLabelKey = (fieldId: GlassTextureControlId): TranslationKey => (
  `userSettings.appearance.glass.fields.${fieldId}.label` as TranslationKey
)

const fieldDescriptionKey = (fieldId: GlassTextureControlId): TranslationKey => (
  `userSettings.appearance.glass.fields.${fieldId}.description` as TranslationKey
)

function GlassTextureDetailPanel() {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<GlassTextureSettings>(() => readInitialGlassTextureSettings())

  const commitSettings = useCallback(
    (updater: Partial<GlassTextureSettings> | ((prev: GlassTextureSettings) => Partial<GlassTextureSettings>)) => {
      setSettings((prev) => {
        const patch = typeof updater === 'function' ? updater(prev) : updater
        const next = sanitizeGlassTextureSettings({
          ...prev,
          ...patch,
        })
        applyGlassTextureSettingsToRoot(document.documentElement, next)
        persistGlassTextureSettings(next)
        return next
      })
    },
    [],
  )

  const activePresetId = useMemo(() => {
    return GLASS_TEXTURE_PRESET_IDS.find((presetId) => isSameSettings(settings, GLASS_TEXTURE_PRESETS[presetId])) ?? null
  }, [settings])

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs font-semibold uppercase tracking-[0.16em]">
          {t('userSettings.appearance.glass.controlsTitle')}
        </div>
        <button
          type="button"
          onClick={() => commitSettings(GLASS_TEXTURE_DEFAULTS)}
          className="settings-action-btn inline-flex items-center gap-2 px-3 py-1.5 text-xs font-medium"
        >
          <RotateCcw size={14} />
          {t('userSettings.appearance.textureLab.reset')}
        </button>
      </div>

      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <div className="text-xs font-semibold uppercase tracking-[0.16em]">
            {t('userSettings.appearance.glass.presetsTitle')}
          </div>
        </div>
        <div className="grid gap-3 lg:grid-cols-3">
          {GLASS_TEXTURE_PRESET_IDS.map((presetId) => {
            const isActive = presetId === activePresetId
            return (
              <button
                type="button"
                key={presetId}
                onClick={() => commitSettings(GLASS_TEXTURE_PRESETS[presetId])}
                className={clsx(
                  'settings-option-card group px-4 py-4 text-left',
                  isActive && 'settings-option-card--active',
                )}
              >
                <div className="mb-2 flex items-center justify-between">
                  <div className="text-sm font-medium text-ide-text">
                    {t(presetTitleKey(presetId))}
                  </div>
                  {isActive ? <Check size={15} className="text-ide-accent" /> : null}
                </div>
                <p className="text-xs leading-5 text-ide-muted">
                  {t(presetDescriptionKey(presetId))}
                </p>
              </button>
            )
          })}
        </div>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        {FIELD_GROUPS.map((group, groupIndex) => (
          <div
            key={`glass-group-${groupIndex}`}
            className="settings-glass-card space-y-3 p-4"
          >
            {group.map((fieldId) => {
              const field = GLASS_TEXTURE_CONTROLS.find((item) => item.id === fieldId)
              if (!field) return null

              return (
                <label key={field.id} className="block space-y-2">
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-ide-text">
                        {t(fieldLabelKey(field.id))}
                      </div>
                      <div className="text-[11px] leading-5 text-ide-muted">
                        {t(fieldDescriptionKey(field.id))}
                      </div>
                    </div>
                    <span className="settings-inline-chip px-2 py-0.5 text-[10px] font-medium tracking-[0.12em]">
                      {formatControlValue(field.id, settings[field.id], field.unit)}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    value={settings[field.id]}
                    onChange={(event) => {
                      const nextValue = Number(event.currentTarget.value)
                      commitSettings({ [field.id]: nextValue } as Partial<GlassTextureSettings>)
                    }}
                    className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                    style={{ accentColor: 'var(--accent-primary)' }}
                  />
                </label>
              )
            })}
          </div>
        ))}
      </div>
    </div>
  )
}

export default GlassTextureDetailPanel
