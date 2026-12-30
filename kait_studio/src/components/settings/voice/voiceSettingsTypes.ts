import type { ChangeEvent } from 'react'
import type { STTModel, STTProvider, TTSModel, TTSProvider, TTSVoice, VoiceSettings } from '../../../stores/voiceStore'

export type VoiceSettingsState = VoiceSettings

export interface VoiceSettingsSectionProps {
  voiceSettings: VoiceSettingsState
  setVoiceSettings: (updates: Partial<VoiceSettingsState>) => void
  resetVoiceSettings: () => void
  sttProviders: STTProvider[]
  ttsProviders: TTSProvider[]
  voiceProvidersLoading: boolean
  currentSttProvider: STTProvider | null
  currentTtsProvider: TTSProvider | null
  currentSttModels: STTModel[]
  currentTtsModels: TTSModel[]
  currentTtsVoices: Record<string, TTSVoice[]>
  currentSttApiKeyEnv: string
  currentTtsApiKeyEnv: string
  currentSttModelName: string
  currentTtsModelName: string
  currentTtsVoiceLabel: string
  hasCurrentTtsVoiceOption: boolean
  allowsManualTtsVoiceEntry: boolean
  isElevenLabsTtsProvider: boolean
  savingVoice: boolean
  onSttProviderChange: (provider: string) => void
  onTtsProviderChange: (provider: string) => void
  onSyncVoiceApiKeyEnv: (params: { apiKeyEnv: string; apiKey: string; channel: 'stt' | 'tts' }) => void | Promise<void>
  onSaveVoiceSettings: () => void | Promise<void>
  onResetSuccess: (message: string) => void
}

export type InputChangeEvent = ChangeEvent<HTMLInputElement>
export type SelectChangeEvent = ChangeEvent<HTMLSelectElement>
export type TextAreaChangeEvent = ChangeEvent<HTMLTextAreaElement>
