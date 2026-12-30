import { useCallback, useState } from 'react'
import { RotateCcw } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import {
  PAPER_TEXTURE_CONTROLS,
  PAPER_TEXTURE_DEFAULTS,
  applyPaperTextureSettingsToRoot,
  persistPaperTextureSettings,
  readInitialPaperTextureSettings,
  sanitizePaperTextureSettings,
  type PaperTextureControlId,
  type PaperTextureSettings,
} from '../../theme/paperTextureContract'

const fieldLabelKey = (fieldId: PaperTextureControlId): TranslationKey => (
  `userSettings.appearance.paper.fields.${fieldId}.label` as TranslationKey
)

const fieldDescriptionKey = (fieldId: PaperTextureControlId): TranslationKey => (
  `userSettings.appearance.paper.fields.${fieldId}.description` as TranslationKey
)

const formatControlValue = (
  id: PaperTextureControlId,
  value: number,
  unit: string,
): string => {
  if (id === 'softness') return `${value.toFixed(0)}${unit}`
  return `${value.toFixed(0)}${unit}`
}

function PaperTextureDetailPanel() {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<PaperTextureSettings>(() => readInitialPaperTextureSettings())

  const commitSettings = useCallback(
    (updater: Partial<PaperTextureSettings> | ((prev: PaperTextureSettings) => Partial<PaperTextureSettings>)) => {
      setSettings((prev) => {
        const patch = typeof updater === 'function' ? updater(prev) : updater
        const next = sanitizePaperTextureSettings({
          ...prev,
          ...patch,
        })
        applyPaperTextureSettingsToRoot(document.documentElement, next)
        persistPaperTextureSettings(next)
        return next
      })
    },
    [],
  )

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs font-semibold uppercase tracking-[0.16em]">
          {t('userSettings.appearance.paper.controlsTitle')}
        </div>
        <button
          type="button"
          onClick={() => commitSettings(PAPER_TEXTURE_DEFAULTS)}
          className="settings-action-btn inline-flex items-center gap-2 px-3 py-1.5 text-xs font-medium"
        >
          <RotateCcw size={14} />
          {t('userSettings.appearance.textureLab.reset')}
        </button>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        {PAPER_TEXTURE_CONTROLS.map((field) => (
          <div key={field.id} className="settings-glass-card space-y-3 p-4">
            <label className="block space-y-2">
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
                  commitSettings({ [field.id]: nextValue } as Partial<PaperTextureSettings>)
                }}
                className="settings-range-track h-2 w-full cursor-pointer appearance-none rounded-full"
                style={{ accentColor: 'var(--accent-primary)' }}
              />
            </label>
          </div>
        ))}
      </div>
    </div>
  )
}

export default PaperTextureDetailPanel
