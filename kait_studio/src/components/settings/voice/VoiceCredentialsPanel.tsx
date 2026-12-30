import { KeyRound, ShieldCheck } from 'lucide-react'

import { useTranslation } from '../../../locales'
import type { InputChangeEvent } from './voiceSettingsTypes'

interface VoiceCredentialsPanelProps {
  apiKey: string
  apiKeyEnv: string
  baseUrl: string
  onApiKeyChange: (value: string) => void
  onBaseUrlChange: (value: string) => void
  onSync: () => void | Promise<void>
}

export default function VoiceCredentialsPanel({
  apiKey,
  apiKeyEnv,
  baseUrl,
  onApiKeyChange,
  onBaseUrlChange,
  onSync,
}: VoiceCredentialsPanelProps) {
  const { t } = useTranslation()

  return (
    <div className="rounded-[22px] border border-ide-border/60 p-3.5 sm:p-4">
      <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.14em] text-ide-muted">
        <ShieldCheck size={13} className="text-ide-accent" />
        {t('userSettings.voice.credentialsGroupTitle')}
      </div>
      <div className="mt-3 space-y-3">
        <div className="field">
          <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.directApiKeyLabel')}</label>
          <div className="relative">
            <KeyRound size={14} className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ide-muted" />
            <input
              type="password"
              value={apiKey || ''}
              onChange={(event: InputChangeEvent) => onApiKeyChange(event.target.value)}
              placeholder="sk-..."
              className="input min-h-[42px] pl-9 font-mono text-[12px]"
            />
          </div>
        </div>
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(240px,0.82fr)]">
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.apiKeyEnvLabel')}</label>
            <div className="flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={apiKeyEnv}
                readOnly
                placeholder="OPENAI_API_KEY"
                className="input min-h-[42px] font-mono text-[12px] sm:flex-1"
                title={t('userSettings.voice.apiKeyEnvManagedTitle')}
              />
              <button
                type="button"
                onClick={() => { void onSync() }}
                disabled={!apiKeyEnv || !String(apiKey || '').trim()}
                className="btn-secondary min-h-[42px] justify-center whitespace-nowrap"
              >
                {t('userSettings.voice.syncApiKeyToEnv')}
              </button>
            </div>
            <p className="mt-1.5 text-[11px] leading-5">
              {t('userSettings.voice.apiKeyEnvReadonlyHint')}
            </p>
          </div>
          <div className="field min-w-0">
            <label className="field-label uppercase tracking-[0.08em]">{t('userSettings.voice.baseUrlOptionalLabel')}</label>
            <input
              type="text"
              value={baseUrl}
              onChange={(event: InputChangeEvent) => onBaseUrlChange(event.target.value)}
              placeholder="https://api.groq.com/openai/v1"
              className="input min-h-[42px] font-mono text-[12px]"
            />
          </div>
        </div>
      </div>
    </div>
  )
}
