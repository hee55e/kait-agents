import { Loader2, RotateCcw, Save } from 'lucide-react'

import { useTranslation } from '../../locales'
import { SettingsSwitch } from './shared/SettingsSwitch'
import VoiceSttSection from './voice/VoiceSttSection'
import VoiceTtsSection from './voice/VoiceTtsSection'
import type { VoiceSettingsSectionProps } from './voice/voiceSettingsTypes'

export default function VoiceSettingsSection(props: VoiceSettingsSectionProps) {
  const { t } = useTranslation()
  const {
    voiceSettings,
    setVoiceSettings,
    resetVoiceSettings,
    voiceProvidersLoading,
    savingVoice,
    onSaveVoiceSettings,
    onResetSuccess,
  } = props

  if (voiceProvidersLoading) {
    return (
      <div className="flex items-center justify-center px-5 py-14 text-ide-muted">
        <Loader2 size={22} className="mr-2 animate-spin" />
        {t('common.loading')}
      </div>
    )
  }

  return (
    <div className="mx-auto w-full max-w-[980px] space-y-8">
      {/* No hero block, no provider pills, no three-column summary strip.
          The reference settings page opens straight into labelled rows; the
          pills and tiles restated values that the rows below already show,
          and the 18px headline made a settings tab read like a landing page. */}
      <VoiceSttSection props={props} />
      <VoiceTtsSection props={props} />

      <section className="space-y-1">
        <div className="pb-1">
          <h3 className="text-sm font-medium text-ide-text">{t('userSettings.voice.optionsTitle')}</h3>
        </div>
        <div className="flex min-h-[4.3125rem] items-center justify-between gap-6 border-b border-ide-border/40 py-2">
          <div className="min-w-0">
            <div className="text-sm font-medium text-ide-text">{t('userSettings.voice.autoPlayResponses')}</div>
            <p className="mt-1 max-w-[70ch] text-xs leading-5 text-ide-muted">
              {t('userSettings.voice.autoPlayDescription')}
            </p>
          </div>
          <SettingsSwitch
            checked={voiceSettings.autoPlay}
            onChange={(checked) => setVoiceSettings({ autoPlay: checked })}
            ariaLabel={t('userSettings.voice.autoPlayResponses')}
          />
        </div>
        <div className="flex min-h-[4.3125rem] items-center justify-between gap-6 border-b border-ide-border/40 py-2">
          <div className="min-w-0">
            <div className="text-sm font-medium text-ide-text">{t('userSettings.voice.realtimeModeTitle')}</div>
            <p className="mt-1 max-w-[70ch] text-xs leading-5 text-ide-muted">
              {t('userSettings.voice.realtimeModeDescription')}
            </p>
          </div>
          <SettingsSwitch
            checked={Boolean(voiceSettings.realtimeMode)}
            onChange={(checked) => setVoiceSettings({ realtimeMode: checked })}
            ariaLabel={t('userSettings.voice.realtimeModeTitle')}
          />
        </div>
      </section>

      <div className="sticky bottom-0 z-10 bg-ide-bg px-3.5 py-3 sm:px-4">
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <div className="text-sm font-semibold text-ide-text">{t('userSettings.voice.saveFooterTitle')}</div>
            <p className="mt-1 max-w-[58ch] text-[12px] leading-5">
              {t('userSettings.voice.saveFooterDescription')}
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
            <button
              type="button"
              onClick={() => {
                resetVoiceSettings()
                onResetSuccess(t('userSettings.messages.voiceSettingsReset'))
              }}
              className="btn-secondary justify-center"
            >
              <RotateCcw size={16} />
              {t('userSettings.executor.buttons.resetDefaults')}
            </button>
            <button
              type="button"
              onClick={onSaveVoiceSettings}
              disabled={savingVoice}
              className="btn-primary justify-center sm:min-w-[168px]"
            >
              {savingVoice ? (
                <>
                  <Loader2 size={16} className="animate-spin" />
                  {t('userSettings.executor.buttons.saving')}
                </>
              ) : (
                <>
                  <Save size={16} />
                  {t('userSettings.executor.buttons.saveSettings')}
                </>
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
