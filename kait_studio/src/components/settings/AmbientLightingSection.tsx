import useStore from '../../stores/useStore'
import { useTranslation } from '../../locales'
import { DEFAULT_AMBIENT_LIGHTING } from '../../theme/ambientLightingContract'

export default function AmbientLightingSection() {
  const { t } = useTranslation()
  const settings = useStore(state => state.ambientLighting)
  const update = useStore(state => state.setAmbientLighting)
  const texture = useStore(state => state.texture)
  const backgroundType = useStore(state => state.backgroundType)
  const active = texture === 'clean' && backgroundType === 'none'

  return (
    <details className="settings-note-surface rounded-xl p-4" data-testid="ambient-lighting-settings">
      <summary className="cursor-pointer text-sm font-medium text-ide-text">{t('ambientLighting.title')}</summary>
      <div className="mt-4 space-y-4">
        <p className="text-xs leading-5 text-ide-muted">{t('ambientLighting.description')}</p>
        <fieldset className="flex flex-wrap gap-4">
          <legend className="sr-only">{t('ambientLighting.mode')}</legend>
          {(['off', 'accent', 'custom'] as const).map(mode => (
            <label key={mode} className="flex cursor-pointer items-center gap-2 text-xs text-ide-text">
              <input type="radio" name="ambient-lighting-mode" value={mode} checked={settings.mode === mode} onChange={() => update({ mode })} />
              {t(mode === 'off' ? 'ambientLighting.off' : mode === 'accent' ? 'ambientLighting.accent' : 'ambientLighting.custom')}
            </label>
          ))}
        </fieldset>
        {settings.mode !== 'off' && <div data-testid="ambient-lighting-preview" className="h-14 rounded-lg" aria-hidden="true" style={{ background: 'linear-gradient(90deg, var(--studio-ambient-top, var(--bg-primary)), var(--studio-ambient-glow, var(--bg-primary)), var(--studio-ambient-bottom, var(--bg-secondary)))' }} />}
        {settings.mode === 'custom' && (
          <div className="flex flex-wrap gap-5">
            {(['top', 'glow', 'bottom'] as const).map(role => (
              <label key={role} className="flex items-center gap-2 text-xs text-ide-text">
                <input type="color" value={settings[role]} aria-label={t(role === 'top' ? 'ambientLighting.top' : role === 'glow' ? 'ambientLighting.glow' : 'ambientLighting.bottom')} onChange={event => update({ [role]: event.target.value })} className="h-8 w-10 cursor-pointer rounded" />
                {t(role === 'top' ? 'ambientLighting.top' : role === 'glow' ? 'ambientLighting.glow' : 'ambientLighting.bottom')}
              </label>
            ))}
          </div>
        )}
        {!active && <p role="status" className="text-xs text-ide-muted">{t('ambientLighting.inactive')}</p>}
        <button type="button" className="settings-action-btn px-3 py-2 text-xs" onClick={() => update({ ...DEFAULT_AMBIENT_LIGHTING })}>{t('ambientLighting.reset')}</button>
      </div>
    </details>
  )
}
