import { Languages, MessageSquareText, Server } from 'lucide-react'

import { useTranslation } from '../../../locales'
import VoiceCredentialsPanel from './VoiceCredentialsPanel'
import VoiceSectionCard from './VoiceSectionCard'
import type { SelectChangeEvent, TextAreaChangeEvent, InputChangeEvent, VoiceSettingsSectionProps } from './voiceSettingsTypes'

interface VoiceSttSectionProps {
  props: VoiceSettingsSectionProps
}

export default function VoiceSttSection({ props }: VoiceSttSectionProps) {
  const { t } = useTranslation()
  const {
    voiceSettings,
    setVoiceSettings,
    sttProviders,
    currentSttModels,
    currentSttApiKeyEnv,
    onSttProviderChange,
    onSyncVoiceApiKeyEnv,
  } = props

  return (
    <VoiceSectionCard
      title={t('userSettings.voice.sttTitle')}
      description={t('userSettings.voice.sttDescription')}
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
              value={voiceSettings.sttProvider}
              onChange={(event: SelectChangeEvent) => onSttProviderChange(event.target.value)}
              className="select min-h-[42px]"
            >
              {sttProviders.map((provider) => (
                <option key={provider.id} value={provider.id}>{provider.name}</option>
              ))}
            </select>
          </div>
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.modelLabel')}</label>
            <select
              value={voiceSettings.sttModel}
              onChange={(event: SelectChangeEvent) => setVoiceSettings({ sttModel: event.target.value })}
              className="select min-h-[42px]"
            >
              {currentSttModels.map((model) => (
                <option key={model.id} value={model.id}>{model.name}</option>
              ))}
            </select>
          </div>
        </div>
      </div>

      <VoiceCredentialsPanel
        apiKey={voiceSettings.sttApiKey || ''}
        apiKeyEnv={currentSttApiKeyEnv}
        baseUrl={voiceSettings.sttBaseUrl}
        onApiKeyChange={(value) => setVoiceSettings({ sttApiKey: value })}
        onBaseUrlChange={(value) => setVoiceSettings({ sttBaseUrl: value })}
        onSync={() => onSyncVoiceApiKeyEnv({
          apiKeyEnv: currentSttApiKeyEnv,
          apiKey: voiceSettings.sttApiKey || '',
          channel: 'stt',
        })}
      />

      <div className="space-y-3">
        <div className="flex items-center gap-2 text-xs font-medium text-ide-muted">
          <Languages size={13} />
          {t('userSettings.voice.advancedGroupTitle')}
        </div>
        <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(180px,0.72fr)_minmax(0,1.28fr)]">
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.languageHintOptionalLabel')}</label>
            <input
              type="text"
              value={voiceSettings.sttLanguage}
              onChange={(event: InputChangeEvent) => setVoiceSettings({ sttLanguage: event.target.value })}
              placeholder={t('userSettings.voice.languageHintPlaceholder')}
              className="input min-h-[42px]"
            />
          </div>
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.promptOptionalLabel')}</label>
            <div className="relative">
              <MessageSquareText size={14} className="pointer-events-none absolute left-3 top-3.5 text-ide-muted" />
              <textarea
                value={voiceSettings.sttPrompt}
                onChange={(event: TextAreaChangeEvent) => setVoiceSettings({ sttPrompt: event.target.value })}
                placeholder={t('userSettings.voice.promptPlaceholder')}
                className="input min-h-[104px] resize-y pl-9 leading-6"
              />
            </div>
          </div>
        </div>
      </div>
    </VoiceSectionCard>
  )
}
