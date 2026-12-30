/**
 * VoiceSettingsModal - Voice settings 모달
 *
 * STT/TTS를 독립적으로 Settings할 수 있는 탭 기반 UI
 */
import { useEffect, useMemo, useState, type ChangeEvent, type Dispatch, type SetStateAction } from 'react'
import { X, Settings, Mic, Volume2, Check, Info, AlertTriangle, Key, ChevronDown, Sliders } from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import useStore from '../../stores/useStore'
import {
  filterTtsVoiceGroupsForModel,
  normalizeVoiceApiKeySlot,
  resolveCompatibleTtsVoice,
} from '../../stores/voiceStore'
import apiClient from '../../api/client'
import { Modal } from '../ui'
import { useTranslation } from '../../locales'
import { syncVoiceApiKeyToUserEnv } from './voiceApiKeyEnvSync'

/** Tab type */
type TabType = 'general' | 'tts' | 'stt'

/** Voice settings */
interface VoiceSettings {
  continuousMode: boolean
  autoPlay: boolean
  realtimeMode?: boolean
  ttsPreset: string
  ttsProvider: string
  ttsModel: string
  ttsVoice: string
  ttsBaseUrl: string
  sttPreset: string
  sttProvider: string
  sttModel: string
  sttBaseUrl: string
  sttLanguage: string
  sttPrompt: string
  sttTask: string
}

/** Voice API keys */
interface VoiceApiKeys {
  openai?: string
  groq?: string
  elevenlabs?: string
  google?: string
  [key: string]: string | undefined
}

/** Voice model */
interface VoiceModel {
  id: string
  name: string
}

/** Voice option */
interface VoiceOption {
  id: string
  name: string
  desc: string
}

/** Provider preset */
interface ProviderPreset {
  id: string
  name: string
  note?: string
  apiKeyEnv: string
}

/** Provider */
interface Provider {
  id: string
  description: string
  presets: ProviderPreset[]
  models: VoiceModel[]
  voices?: Record<string, VoiceOption[]>
}

/** Store state subset */
interface StoreState {
  voiceSettings: VoiceSettings
  voiceApiKeys: VoiceApiKeys
  sttProviders: Provider[]
  ttsProviders: Provider[]
  isLoaded: boolean
  fetchVoiceProviders: () => void
  setVoiceSettings: (settings: Partial<VoiceSettings>) => void
  setApiKey: (provider: string, value: string) => void
  applySttPreset: (presetId: string) => void
  applyTtsPreset: (presetId: string) => void
}

/** Preset info */
interface PresetInfo {
  provider: Provider
  preset: ProviderPreset
}

/** VoiceSettingsModal props */
export interface VoiceSettingsModalProps {
  isOpen: boolean
  onClose: () => void
}

function VoiceSettingsModal({ isOpen, onClose }: VoiceSettingsModalProps) {
  const { t } = useTranslation()
  const {
    voiceSettings,
    voiceApiKeys,
    sttProviders,
    ttsProviders,
    isLoaded,
    fetchVoiceProviders,
    setVoiceSettings,
    setApiKey,
    applySttPreset,
    applyTtsPreset,
  } = useStore((state) => ({
    voiceSettings: (state as any).voiceSettings as VoiceSettings,
    voiceApiKeys: ((state as any).voiceApiKeys || {}) as VoiceApiKeys,
    sttProviders: (((state as any).sttProviders || []) as Provider[]),
    ttsProviders: (((state as any).ttsProviders || []) as Provider[]),
    isLoaded: Boolean((state as any).isLoaded),
    fetchVoiceProviders: (state as any).fetchVoiceProviders as () => void,
    setVoiceSettings: (state as any).setVoiceSettings as (settings: Partial<VoiceSettings>) => void,
    setApiKey: (state as any).setApiKey as (provider: string, value: string) => void,
    applySttPreset: (state as any).applySttPreset as (presetId: string) => void,
    applyTtsPreset: (state as any).applyTtsPreset as (presetId: string) => void,
  }), shallow) as StoreState

  const [activeTab, setActiveTab] = useState<TabType>('general')
  const [showApiKeyInputs, setShowApiKeyInputs] = useState<Record<string, boolean>>({})
  const [isSaving, setIsSaving] = useState(false)
  const [saveStatus, setSaveStatus] = useState<'idle' | 'saving' | 'success' | 'error'>('idle')

  // 매니페스트 로드
  useEffect(() => {
    if (isOpen && !isLoaded) {
      fetchVoiceProviders()
    }
  }, [isOpen, isLoaded, fetchVoiceProviders])

  // 현재 TTS provider의 voice 목록
  const ttsVoices = useMemo(() => {
    const provider = (ttsProviders as Provider[]).find((p) => p.id === voiceSettings.ttsProvider)
    if (!provider?.voices) return []
    const filteredVoices = filterTtsVoiceGroupsForModel(provider.voices, {
      presetId: voiceSettings.ttsPreset,
      model: voiceSettings.ttsModel,
    })

    // preset에 따른 voice 목록
    const presetConfig = voiceSettings.ttsPreset
    if (presetConfig === 'openai' && filteredVoices.openai) {
      return filteredVoices.openai
    }
    if (presetConfig === 'groq' && filteredVoices.groq) {
      return filteredVoices.groq
    }
    if (presetConfig === 'gemini' && filteredVoices.gemini) {
      return filteredVoices.gemini
    }

    // fallback: 첫 번째 voice 목록
    const firstKey = Object.keys(filteredVoices)[0]
    return firstKey ? filteredVoices[firstKey] : []
  }, [ttsProviders, voiceSettings.ttsProvider, voiceSettings.ttsPreset, voiceSettings.ttsModel])

  // 현재 Select된 프리셋 Info
  const currentTtsPreset = useMemo((): PresetInfo | null => {
    for (const provider of ttsProviders as Provider[]) {
      const preset = provider.presets.find((p) => p.id === voiceSettings.ttsPreset)
      if (preset) return { provider, preset }
    }
    return null
  }, [ttsProviders, voiceSettings.ttsPreset])

  const currentSttPreset = useMemo((): PresetInfo | null => {
    for (const provider of sttProviders as Provider[]) {
      const preset = provider.presets.find((p) => p.id === voiceSettings.sttPreset)
      if (preset) return { provider, preset }
    }
    return null
  }, [sttProviders, voiceSettings.sttPreset])

  const isElevenLabsTtsPreset = useMemo(() => {
    const providerId = String(currentTtsPreset?.provider.id || voiceSettings.ttsProvider || '').toLowerCase()
    const presetId = String(currentTtsPreset?.preset.id || voiceSettings.ttsPreset || '').toLowerCase()
    return providerId.includes('elevenlabs') || presetId.includes('elevenlabs')
  }, [currentTtsPreset, voiceSettings.ttsProvider, voiceSettings.ttsPreset])

  const isOpenAITtsPreset = useMemo(() => {
    const providerId = String(currentTtsPreset?.provider.id || voiceSettings.ttsProvider || '').toLowerCase()
    const presetId = String(currentTtsPreset?.preset.id || voiceSettings.ttsPreset || '').toLowerCase()
    return providerId === 'openai' || presetId === 'openai'
  }, [currentTtsPreset, voiceSettings.ttsProvider, voiceSettings.ttsPreset])

  const allowsManualTtsVoiceEntry = isElevenLabsTtsPreset || isOpenAITtsPreset

  const selectableTtsVoices = useMemo(() => {
    if (!allowsManualTtsVoiceEntry || !voiceSettings.ttsVoice) return ttsVoices
    if (ttsVoices.some((voice) => voice.id === voiceSettings.ttsVoice)) return ttsVoices
    return [{ id: voiceSettings.ttsVoice, name: t('voiceSettingsModal.customVoice'), desc: voiceSettings.ttsVoice }, ...ttsVoices]
  }, [allowsManualTtsVoiceEntry, t, ttsVoices, voiceSettings.ttsVoice])

  const resolvePresetApiKeySlot = (providerId: string, preset: ProviderPreset): string => {
    const byEnv = normalizeVoiceApiKeySlot(preset.apiKeyEnv)
    if (byEnv) return byEnv

    if (providerId === 'generic') {
      return normalizeVoiceApiKeySlot(preset.id)
    }

    return normalizeVoiceApiKeySlot(providerId)
  }

  const getApiKeyForPreset = (providerId: string, preset: ProviderPreset): string => {
    const slot = resolvePresetApiKeySlot(providerId, preset)
    return slot ? (voiceApiKeys[slot] || '') : ''
  }

  // API 키가 Settings되었는지 Confirm
  const hasApiKey = (providerId: string, preset: ProviderPreset): boolean => {
    return !!getApiKeyForPreset(providerId, preset)
  }

  const handleSaveApiKey = (slot: string, value: string, inputKey: string, apiKeyEnv?: string) => {
    setApiKey(slot, value)
    setShowApiKeyInputs((prev) => ({ ...prev, [inputKey]: false }))

    void syncVoiceApiKeyToUserEnv({ apiKeyEnv, apiKey: value, labelPrefix: 'Voice' }).catch((err) => {
      console.warn(`[VoiceSettingsModal] Failed to sync ${apiKeyEnv} to user env:`, err)
    })
  }

  // 서버에 Settings Save
  const handleSaveToServer = async () => {
    try {
      setIsSaving(true)
      setSaveStatus('saving')

      const config = await apiClient.getExecutorConfig()
      await apiClient.updateExecutorConfig({
        ...config,
        custom_settings: {
          ...config.custom_settings,
          voice: voiceSettings
        }
      } as any)

      setSaveStatus('success')
      setTimeout(() => setSaveStatus('idle'), 2000)
    } catch (err) {
      console.error('[VoiceSettingsModal] Failed to save to server:', err)
      setSaveStatus('error')
      setTimeout(() => setSaveStatus('idle'), 3000)
    } finally {
      setIsSaving(false)
    }
  }

  return (
    <Modal
      open={isOpen}
      onClose={onClose}
      size="lg"
      showCloseButton={false}
      overlayClassName="!z-[10010] p-4 backdrop-blur-md"
      className="modal-surface-solid max-h-[85vh] overflow-hidden flex flex-col rounded-xl"
      aria-label={t('voiceSettingsModal.title')}
    >
        {/* 헤더 */}
        <div className="border-b border-white/10 flex-shrink-0">
          <div className="p-5 pb-0">
            <div className="flex items-center justify-between mb-4">
              <div className="flex items-center gap-3">
                <div className="p-2 rounded-lg">
                  <Settings size={18} className="text-ide-accent" />
                </div>
                <div>
                  <h2 className="text-lg font-semibold text-ide-text">{t('voiceSettingsModal.title')}</h2>
                  <p className="text-xs text-ide-muted mt-0.5">{t('voiceSettingsModal.subtitle')}</p>
                </div>
              </div>
              <button
                onClick={onClose}
                className="btn-icon"
              >
                <X size={18} className="text-ide-muted" />
              </button>
            </div>

            {/* 탭 */}
            <div className="flex gap-1">
              <button
                onClick={() => setActiveTab('general')}
                className={clsx(
                  'px-4 py-2 text-sm font-medium transition-colors relative rounded-t-lg',
                  activeTab === 'general'
                    ? 'text-ide-accent bg-ide-bg'
                    : 'text-ide-muted hover:text-ide-text'
                )}
              >
                <Sliders size={14} className="inline mr-1.5" />
                {t('voiceSettingsModal.tabs.general')}
              </button>
              <button
                onClick={() => setActiveTab('tts')}
                className={clsx(
                  'px-4 py-2 text-sm font-medium transition-colors relative rounded-t-lg',
                  activeTab === 'tts'
                    ? 'text-ide-accent bg-ide-bg'
                    : 'text-ide-muted hover:text-ide-text'
                )}
              >
                <Volume2 size={14} className="inline mr-1.5" />
                {t('voiceSettingsModal.tabs.tts')}
              </button>
              <button
                onClick={() => setActiveTab('stt')}
                className={clsx(
                  'px-4 py-2 text-sm font-medium transition-colors relative rounded-t-lg',
                  activeTab === 'stt'
                    ? 'text-ide-accent bg-ide-bg'
                    : 'text-ide-muted hover:text-ide-text'
                )}
              >
                <Mic size={14} className="inline mr-1.5" />
                {t('voiceSettingsModal.tabs.stt')}
              </button>
            </div>
          </div>
        </div>

        {/* 컨텐츠 */}
        <div className="p-5 overflow-y-auto flex-grow bg-ide-bg">
          {/* 일반 탭 */}
          {activeTab === 'general' && (
            <div className="space-y-4">
              {/* 연속 리스닝 모드 */}
              <div className="p-4 border border-ide-border rounded-lg">
                <div className="flex items-start justify-between">
                  <div>
                    <h3 className="font-medium text-ide-text text-sm">{t('voiceSettingsModal.general.continuousTitle')}</h3>
                    <p className="text-xs text-ide-muted mt-1">
                      {t('voiceSettingsModal.general.continuousDescriptionLine1')}<br />
                      {t('voiceSettingsModal.general.continuousDescriptionLine2')}
                    </p>
                  </div>
                  <label className="settings-toggle">
                    <input
                      type="checkbox"
                      checked={voiceSettings.continuousMode}
                      onChange={(e: ChangeEvent<HTMLInputElement>) =>
                        setVoiceSettings({ continuousMode: e.target.checked })
                      }
                    />
                    <span className="settings-toggle-knob" />
                  </label>
                </div>
              </div>

              {/* 자동 재생 */}
              <div className="p-4 border border-ide-border rounded-lg">
                <div className="flex items-start justify-between">
                  <div>
                    <h3 className="font-medium text-ide-text text-sm">{t('voiceSettingsModal.general.autoPlayTitle')}</h3>
                    <p className="text-xs text-ide-muted mt-1">
                      {t('voiceSettingsModal.general.autoPlayDescription')}
                    </p>
                  </div>
                  <label className="settings-toggle">
                    <input
                      type="checkbox"
                      checked={voiceSettings.autoPlay}
                      onChange={(e: ChangeEvent<HTMLInputElement>) =>
                        setVoiceSettings({ autoPlay: e.target.checked })
                      }
                    />
                    <span className="settings-toggle-knob" />
                  </label>
                </div>
              </div>

              {/* 실시간 대화 모드 */}
              <div className="p-4 border border-ide-border rounded-lg">
                <div className="flex items-start justify-between">
                  <div>
                    <h3 className="font-medium text-ide-text text-sm">{t('voiceSettingsModal.general.realtimeTitle')}</h3>
                    <p className="text-xs text-ide-muted mt-1">
                      {t('voiceSettingsModal.general.realtimeDescription')}
                    </p>
                  </div>
                  <label className="settings-toggle">
                    <input
                      type="checkbox"
                      checked={Boolean(voiceSettings.realtimeMode)}
                      onChange={(e: ChangeEvent<HTMLInputElement>) =>
                        setVoiceSettings({ realtimeMode: e.target.checked })
                      }
                    />
                    <span className="settings-toggle-knob" />
                  </label>
                </div>
              </div>

              {/* 사용 안내 */}
              <div className="p-3 border rounded-lg">
                <div className="flex items-start gap-2">
                  <Info size={14} className="text-ide-accent mt-0.5" />
                  <div className="text-xs text-ide-text">
                    <p className="font-medium">{t('voiceSettingsModal.general.guideTitle')}</p>
                    <ul className="text-ide-muted mt-1 space-y-0.5 list-disc list-inside">
                      <li>{t('voiceSettingsModal.general.guideEnable')}</li>
                      <li>{t('voiceSettingsModal.general.guideSilence')}</li>
                      <li>{t('voiceSettingsModal.general.guideInterrupt')}</li>
                      <li>{t('voiceSettingsModal.general.guideTextInput')}</li>
                    </ul>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* TTS 탭 */}
          {activeTab === 'tts' && (
            <div className="space-y-4">
              {/* 프리셋 Select */}
              <div>
                <label className="block text-sm font-medium text-ide-text mb-2">{t('voiceSettingsModal.fields.selectPreset')}</label>
                <div className="space-y-2">
                  {(ttsProviders as Provider[]).flatMap((provider) =>
                    provider.presets.map((preset) => (
                      <div
                        key={preset.id}
                        onClick={() => applyTtsPreset(preset.id)}
                        className={clsx(
                          'p-3 border rounded-lg cursor-pointer transition-all',
                          voiceSettings.ttsPreset === preset.id
                            ? 'border-ide-accent'
                            : 'border-ide-border hover:border-ide-muted'
                        )}
                      >
                        <div className="flex items-start justify-between">
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="font-medium text-ide-text text-sm">{preset.name}</span>
                              {hasApiKey(provider.id, preset) && (
                                <span className="text-xs text-green-500 flex items-center gap-0.5">
                                  <Check size={10} /> {t('voiceSettingsModal.apiKey.configured')}
                                </span>
                              )}
                            </div>
                            <p className="text-xs text-ide-muted mt-0.5">{provider.description}</p>
                            {preset.note && (
                              <p className="text-xs text-amber-500 mt-1 flex items-center gap-1">
                                <AlertTriangle size={10} /> {preset.note}
                              </p>
                            )}
                          </div>
                          {voiceSettings.ttsPreset === preset.id && (
                            <Check size={16} className="text-ide-accent" />
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>

              {/* API 키 Settings */}
              {currentTtsPreset && (
                <ApiKeySection
                  presetId={currentTtsPreset.preset.id}
                  apiKeyEnv={currentTtsPreset.preset.apiKeyEnv}
                  currentKey={getApiKeyForPreset(currentTtsPreset.provider.id, currentTtsPreset.preset)}
                  onSave={(value) => {
                    const slot = resolvePresetApiKeySlot(currentTtsPreset.provider.id, currentTtsPreset.preset)
                    handleSaveApiKey(slot, value, currentTtsPreset.preset.id, currentTtsPreset.preset.apiKeyEnv)
                  }}
                  showInput={showApiKeyInputs[currentTtsPreset.preset.id]}
                  setShowInput={(show: any) => setShowApiKeyInputs((prev) => ({ ...prev, [currentTtsPreset.preset.id]: show }))}
                />
              )}

              {/* 모델 Select */}
              <div>
                <label className="block text-sm font-medium text-ide-text mb-2">{t('voiceSettingsModal.fields.model')}</label>
                <select
                  value={voiceSettings.ttsModel}
                  onChange={(e: ChangeEvent<HTMLSelectElement>) => {
                    const nextModel = e.target.value
                    const provider = (ttsProviders as Provider[]).find((p) => p.id === voiceSettings.ttsProvider)
                    const nextVoice = resolveCompatibleTtsVoice(provider?.voices, {
                      presetId: voiceSettings.ttsPreset,
                      model: nextModel,
                      currentVoice: voiceSettings.ttsVoice,
                    })
                    setVoiceSettings({ ttsModel: nextModel, ttsVoice: nextVoice })
                  }}
                  className="input-field w-full"
                >
                  {(ttsProviders as Provider[]).find((p) => p.id === voiceSettings.ttsProvider)?.models.map((model) => (
                    <option key={model.id} value={model.id}>
                      {model.name}
                    </option>
                  ))}
                </select>
              </div>

              {/* 음성 Select */}
              {(selectableTtsVoices.length > 0 || allowsManualTtsVoiceEntry) && (
                <div>
                  <label className="block text-sm font-medium text-ide-text mb-2">{t('voiceSettingsModal.fields.voice')}</label>
                  {selectableTtsVoices.length > 0 && (
                    <select
                      value={voiceSettings.ttsVoice}
                      onChange={(e: ChangeEvent<HTMLSelectElement>) => setVoiceSettings({ ttsVoice: e.target.value })}
                      className="input-field w-full"
                    >
                      {selectableTtsVoices.map((voice) => (
                        <option key={voice.id} value={voice.id}>
                          {voice.name} - {voice.desc}
                        </option>
                      ))}
                    </select>
                  )}

                  {allowsManualTtsVoiceEntry && (
                    <div className="mt-2">
                      <label className="block text-xs font-medium text-ide-muted mb-1">
                        {isElevenLabsTtsPreset
                          ? t('voiceSettingsModal.fields.elevenLabsVoiceId')
                          : t('voiceSettingsModal.fields.openAiVoiceId')}
                      </label>
                      <input
                        type="text"
                        value={voiceSettings.ttsVoice}
                        onChange={(e: ChangeEvent<HTMLInputElement>) => setVoiceSettings({ ttsVoice: e.target.value })}
                        placeholder={
                          isElevenLabsTtsPreset
                            ? 'pNInz6obpgDQGcFmaJgB or https://elevenlabs.io/app/voice-lab/share/...'
                            : 'voice_123abc'
                        }
                        className="input-field w-full text-sm"
                      />
                      <p className="text-xs text-ide-muted mt-1">
                        {t('voiceSettingsModal.fields.voiceIdServerHint')}
                      </p>
                    </div>
                  )}
                </div>
              )}

              {/* 고급 Settings */}
              <details className="group">
                <summary className="text-sm text-ide-muted cursor-pointer flex items-center gap-1 hover:text-ide-text">
                  <ChevronDown size={14} className="group-open:rotate-180 transition-transform" />
                  {t('voiceSettingsModal.fields.advancedSettings')}
                </summary>
                <div className="mt-3 space-y-3 pl-5">
                  <div>
                    <label className="block text-xs font-medium text-ide-muted mb-1">{t('voiceSettingsModal.fields.baseUrlOptional')}</label>
                    <input
                      type="text"
                      value={voiceSettings.ttsBaseUrl}
                      onChange={(e: ChangeEvent<HTMLInputElement>) => setVoiceSettings({ ttsBaseUrl: e.target.value })}
                      placeholder="https://api.openai.com/v1"
                      className="input-field w-full text-sm"
                    />
                  </div>
                </div>
              </details>
            </div>
          )}

          {/* STT 탭 */}
          {activeTab === 'stt' && (
            <div className="space-y-4">
              {/* 안내 */}
              <div className="p-3 border rounded-lg">
                <div className="flex items-start gap-2">
                  <Info size={14} className="text-ide-accent mt-0.5" />
                  <div className="text-xs text-ide-text">
                    <p className="font-medium">{t('voiceSettingsModal.stt.title')}</p>
                    <p className="text-ide-muted mt-0.5">{t('voiceSettingsModal.stt.description')}</p>
                  </div>
                </div>
              </div>

              {/* 프리셋 Select */}
              <div>
                <label className="block text-sm font-medium text-ide-text mb-2">{t('voiceSettingsModal.fields.selectPreset')}</label>
                <div className="space-y-2">
                  {(sttProviders as Provider[]).flatMap((provider) =>
                    provider.presets.map((preset) => (
                      <div
                        key={preset.id}
                        onClick={() => applySttPreset(preset.id)}
                        className={clsx(
                          'p-3 border rounded-lg cursor-pointer transition-all',
                          voiceSettings.sttPreset === preset.id
                            ? 'border-ide-accent'
                            : 'border-ide-border hover:border-ide-muted'
                        )}
                      >
                        <div className="flex items-start justify-between">
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="font-medium text-ide-text text-sm">{preset.name}</span>
                              {hasApiKey(provider.id, preset) && (
                                <span className="text-xs text-green-500 flex items-center gap-0.5">
                                  <Check size={10} /> {t('voiceSettingsModal.apiKey.configured')}
                                </span>
                              )}
                            </div>
                            <p className="text-xs text-ide-muted mt-0.5">{provider.description}</p>
                          </div>
                          {voiceSettings.sttPreset === preset.id && (
                            <Check size={16} className="text-ide-accent" />
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>
              </div>

              {/* API 키 Settings */}
              {currentSttPreset && (
                <ApiKeySection
                  presetId={currentSttPreset.preset.id}
                  apiKeyEnv={currentSttPreset.preset.apiKeyEnv}
                  currentKey={getApiKeyForPreset(currentSttPreset.provider.id, currentSttPreset.preset)}
                  onSave={(value) => {
                    const slot = resolvePresetApiKeySlot(currentSttPreset.provider.id, currentSttPreset.preset)
                    handleSaveApiKey(
                      slot,
                      value,
                      `stt_${currentSttPreset.preset.id}`,
                      currentSttPreset.preset.apiKeyEnv
                    )
                  }}
                  showInput={showApiKeyInputs[`stt_${currentSttPreset.preset.id}`]}
                  setShowInput={(show: any) => setShowApiKeyInputs((prev) => ({ ...prev, [`stt_${currentSttPreset.preset.id}`]: show }))}
                />
              )}

              {/* 모델 Select */}
              <div>
                <label className="block text-sm font-medium text-ide-text mb-2">{t('voiceSettingsModal.fields.model')}</label>
                <select
                  value={voiceSettings.sttModel}
                  onChange={(e: ChangeEvent<HTMLSelectElement>) => setVoiceSettings({ sttModel: e.target.value })}
                  className="input-field w-full"
                >
                  {(sttProviders as Provider[]).find((p) => p.id === voiceSettings.sttProvider)?.models.map((model) => (
                    <option key={model.id} value={model.id}>
                      {model.name}
                    </option>
                  ))}
                </select>
              </div>

              {/* 고급 Settings */}
              <details className="group">
                <summary className="text-sm text-ide-muted cursor-pointer flex items-center gap-1 hover:text-ide-text">
                  <ChevronDown size={14} className="group-open:rotate-180 transition-transform" />
                  {t('voiceSettingsModal.fields.advancedSettings')}
                </summary>
                <div className="mt-3 space-y-3 pl-5">
                  <div>
                    <label className="block text-xs font-medium text-ide-muted mb-1">{t('voiceSettingsModal.fields.baseUrlOptional')}</label>
                    <input
                      type="text"
                      value={voiceSettings.sttBaseUrl}
                      onChange={(e: ChangeEvent<HTMLInputElement>) => setVoiceSettings({ sttBaseUrl: e.target.value })}
                      placeholder="https://api.openai.com/v1"
                      className="input-field w-full text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-ide-muted mb-1">{t('voiceSettingsModal.fields.languageHintOptional')}</label>
                    <input
                      type="text"
                      value={voiceSettings.sttLanguage}
                      onChange={(e: ChangeEvent<HTMLInputElement>) => setVoiceSettings({ sttLanguage: e.target.value })}
                      placeholder={t('voiceSettingsModal.fields.languageHintPlaceholder')}
                      className="input-field w-full text-sm"
                    />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-ide-muted mb-1">{t('voiceSettingsModal.fields.promptOptional')}</label>
                    <textarea
                      value={voiceSettings.sttPrompt}
                      onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setVoiceSettings({ sttPrompt: e.target.value })}
                      placeholder={t('voiceSettingsModal.fields.promptPlaceholder')}
                      className="input-field w-full min-h-[88px] resize-y text-sm"
                    />
                  </div>
                </div>
              </details>
            </div>
          )}
        </div>

        {/* 푸터 */}
        <div className="border-t border-ide-border p-4 flex justify-between items-center flex-shrink-0">
          <div className="text-xs">
            {saveStatus === 'success' && <span className="text-green-500 flex items-center gap-1"><Check size={12} /> {t('voiceSettingsModal.status.savedToServer')}</span>}
            {saveStatus === 'error' && <span className="text-red-500">{t('voiceSettingsModal.status.saveFailed')}</span>}
          </div>
          <div className="flex gap-2">
            <button
              onClick={handleSaveToServer}
              disabled={isSaving}
              className="btn-primary"
            >
              {isSaving ? t('voiceSettingsModal.status.saving') : t('voiceSettingsModal.actions.saveToServer')}
            </button>
            <button
              onClick={onClose}
              className="btn-secondary"
            >
              {t('common.close')}
            </button>
          </div>
        </div>
    </Modal>
  )
}

/** ApiKeySection props */
interface ApiKeySectionProps {
  presetId: string
  apiKeyEnv: string
  currentKey?: string
  onSave: (value: string) => void
  showInput?: boolean
  setShowInput: Dispatch<SetStateAction<boolean>> | ((show: boolean) => void)
}

// API 키 Input 섹션 컴포넌트
function ApiKeySection({ presetId, apiKeyEnv, currentKey, onSave, showInput, setShowInput }: ApiKeySectionProps) {
  const { t } = useTranslation()
  const [tempKey, setTempKey] = useState(currentKey || '')

  const handleSave = () => {
    onSave(tempKey)
    setShowInput(false)
  }

  if (!showInput && currentKey) {
    return (
      <div className="p-3 bg-green-500/10 border border-green-500/20 rounded-lg">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Key size={14} className="text-green-500" />
            <span className="text-sm text-ide-text">{t('voiceSettingsModal.apiKey.configured')}</span>
            <span className="text-xs text-ide-muted">({apiKeyEnv})</span>
          </div>
          <button
            onClick={() => {
              setTempKey(currentKey)
              setShowInput(true)
            }}
            className="text-xs text-ide-accent hover:underline"
          >
            {t('common.change')}
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="p-3 border border-ide-border rounded-lg">
      <label className="block text-sm font-medium text-ide-text mb-2">
        <Key size={12} className="inline mr-1" />
        {t('voiceSettingsModal.apiKey.enter', { env: apiKeyEnv })}
      </label>
      <div className="flex gap-2">
        <input
          type="password"
          value={tempKey}
          onChange={(e: ChangeEvent<HTMLInputElement>) => setTempKey(e.target.value)}
          placeholder={t('voiceSettingsModal.apiKey.placeholder', { env: apiKeyEnv })}
          className="input-field flex-1 text-sm"
        />
        <button
          onClick={handleSave}
          className="btn-primary px-3"
        >
          {t('common.save')}
        </button>
      </div>
      <p className="text-xs text-ide-muted mt-1">
        {t('voiceSettingsModal.apiKey.localStorageHint')}
      </p>
    </div>
  )
}

export default VoiceSettingsModal
