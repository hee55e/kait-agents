import { Server } from 'lucide-react'

import { useTranslation } from '../../../locales'
import { resolveCompatibleTtsVoice } from '../../../stores/voiceStore'
import VoiceCredentialsPanel from './VoiceCredentialsPanel'
import VoiceSectionCard from './VoiceSectionCard'
import type { InputChangeEvent, SelectChangeEvent, VoiceSettingsSectionProps } from './voiceSettingsTypes'

interface VoiceTtsSectionProps {
  props: VoiceSettingsSectionProps
}

export default function VoiceTtsSection({ props }: VoiceTtsSectionProps) {
  const { t } = useTranslation()
  const {
    voiceSettings,
    setVoiceSettings,
    ttsProviders,
    currentTtsProvider,
    currentTtsModels,
    currentTtsVoices,
    currentTtsApiKeyEnv,
    hasCurrentTtsVoiceOption,
    allowsManualTtsVoiceEntry,
    isElevenLabsTtsProvider,
    onTtsProviderChange,
    onSyncVoiceApiKeyEnv,
  } = props

  return (
    <VoiceSectionCard
      title={t('userSettings.voice.ttsTitle')}
      description={t('userSettings.voice.ttsDescription')}
    >
      <div className="space-y-3">
        <div className="flex items-center gap-2 text-xs font-medium text-ide-muted">
          <Server size={13} />
          {t('userSettings.voice.routingGroupTitle')}
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.providerLabel')}</label>
            <select
              value={voiceSettings.ttsProvider}
              onChange={(event: SelectChangeEvent) => onTtsProviderChange(event.target.value)}
              className="select min-h-[42px]"
            >
              {ttsProviders.map((provider) => (
                <option key={provider.id} value={provider.id}>{provider.name}</option>
              ))}
            </select>
          </div>
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.modelLabel')}</label>
            <select
              value={voiceSettings.ttsModel}
              onChange={(event: SelectChangeEvent) => {
                const nextModel = event.target.value
                const nextVoice = resolveCompatibleTtsVoice(currentTtsProvider?.voices, {
                  presetId: voiceSettings.ttsPreset,
                  model: nextModel,
                  currentVoice: voiceSettings.ttsVoice,
                })
                setVoiceSettings({ ttsModel: nextModel, ttsVoice: nextVoice })
              }}
              className="select min-h-[42px]"
            >
              {currentTtsModels.map((model) => (
                <option key={model.id} value={model.id}>{model.name}</option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(280px,0.9fr)]">
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.voiceLabel')}</label>
            <select
              value={voiceSettings.ttsVoice}
              onChange={(event: SelectChangeEvent) => setVoiceSettings({ ttsVoice: event.target.value })}
              className="select min-h-[42px]"
            >
              {voiceSettings.ttsVoice && !hasCurrentTtsVoiceOption ? (
                <option value={voiceSettings.ttsVoice}>
                  {t('userSettings.voice.customVoicePrefix')} {voiceSettings.ttsVoice}
                </option>
              ) : null}
              {Object.entries(currentTtsVoices).map(([group, voices]) => (
                <optgroup key={group} label={group}>
                  {Array.isArray(voices) && voices.map((voice) => (
                    <option key={voice.id} value={voice.id}>{voice.name} - {voice.desc || ''}</option>
                  ))}
                </optgroup>
              ))}
            </select>
          </div>

          {allowsManualTtsVoiceEntry ? (
            <div className="field min-w-0">
              <label className="field-label uppercase tracking-[0.08em]">
                {isElevenLabsTtsProvider
                  ? t('userSettings.voice.manualVoice.elevenLabs')
                  : t('userSettings.voice.manualVoice.openAi')}
              </label>
              <input
                type="text"
                value={voiceSettings.ttsVoice}
                onChange={(event: InputChangeEvent) => setVoiceSettings({ ttsVoice: event.target.value })}
                placeholder={isElevenLabsTtsProvider
                  ? 'pNInz6obpgDQGcFmaJgB or https://elevenlabs.io/app/voice-lab/share/...'
                  : 'voice_123abc'}
                className="input min-h-[42px] font-mono text-[12px]"
              />
            </div>
          ) : null}
        </div>
      </div>

      <VoiceCredentialsPanel
        apiKey={voiceSettings.ttsApiKey || ''}
        apiKeyEnv={currentTtsApiKeyEnv}
        baseUrl={voiceSettings.ttsBaseUrl}
        onApiKeyChange={(value) => setVoiceSettings({ ttsApiKey: value })}
        onBaseUrlChange={(value) => setVoiceSettings({ ttsBaseUrl: value })}
        onSync={() => onSyncVoiceApiKeyEnv({
          apiKeyEnv: currentTtsApiKeyEnv,
          apiKey: voiceSettings.ttsApiKey || '',
          channel: 'tts',
        })}
      />
    </VoiceSectionCard>
  )
}
