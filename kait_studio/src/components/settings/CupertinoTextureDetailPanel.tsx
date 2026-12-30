import { useCallback, useState } from 'react'
import { RotateCcw } from 'lucide-react'

import { useTranslation, type TranslationKey } from '../../locales'
import {
  CUPERTINO_TEXTURE_CONTROLS,
  CUPERTINO_TEXTURE_DEFAULTS,
  applyCupertinoTextureSettingsToRoot,
  persistCupertinoTextureSettings,
  readInitialCupertinoTextureSettings,
  sanitizeCupertinoTextureSettings,
  type CupertinoTextureControlId,
  type CupertinoTextureSettings,
} from '../../theme/cupertinoTextureContract'

const fieldLabelKey = (fieldId: CupertinoTextureControlId): TranslationKey => (
  `userSettings.appearance.cupertino.fields.${fieldId}.label` as TranslationKey
)

const fieldDescriptionKey = (fieldId: CupertinoTextureControlId): TranslationKey => (
  `userSettings.appearance.cupertino.fields.${fieldId}.description` as TranslationKey
)

function CupertinoTextureDetailPanel() {
  const { t } = useTranslation()
  const [settings, setSettings] = useState<CupertinoTextureSettings>(() => readInitialCupertinoTextureSettings())

  const commitSettings = useCallback(
    (updater: Partial<CupertinoTextureSettings> | ((prev: CupertinoTextureSettings) => Partial<CupertinoTextureSettings>)) => {
      setSettings((prev) => {
        const patch = typeof updater === 'function' ? updater(prev) : updater
        const next = sanitizeCupertinoTextureSettings({
          ...prev,
          ...patch,
        })
        applyCupertinoTextureSettingsToRoot(document.documentElement, next)
        persistCupertinoTextureSettings(next)
        return next
      })
    },
    [],
  )

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-xs font-semibold uppercase tracking-[0.16em]">
          {t('userSettings.appearance.cupertino.controlsTitle')}
        </div>
        <button
          type="button"
          onClick={() => commitSettings(CUPERTINO_TEXTURE_DEFAULTS)}
          className="settings-action-btn inline-flex items-center gap-2 px-3 py-1.5 text-xs font-medium"
        >
          <RotateCcw size={14} />
          {t('userSettings.appearance.textureLab.reset')}
        </button>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        {CUPERTINO_TEXTURE_CONTROLS.map((field) => (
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
                  {`${settings[field.id].toFixed(0)}${field.unit}`}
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
                  commitSettings({ [field.id]: nextValue } as Partial<CupertinoTextureSettings>)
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

export default CupertinoTextureDetailPanel
