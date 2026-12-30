/**
 * Voice Store - Voice settings 관리 (STT/TTS)
 *
 * manifest.json 기반 provider/model Settings 지원
 * STT와 TTS를 독립적으로 구성 가능
 */
import type { StateCreator } from 'zustand'
import apiClient from '../api/client'
import type { ProviderSchema } from '../api/integrationOps.contract'

// ============================================
// Types
// ============================================

export interface STTPreset {
  id: string
  name: string
  baseUrl: string
  model: string
  apiKeyEnv: string
}

export interface STTModel {
  id: string
  name: string
  provider: string
}

export interface STTProvider {
  id: string
  name: string
  description: string
  presets: STTPreset[]
  models: STTModel[]
  icon?: string
  color?: string
}

export interface TTSVoice {
  id: string
  name: string
  desc: string
}

export interface TTSPreset {
  id: string
  name: string
  baseUrl?: string
  model: string
  voice: string
  apiKeyEnv: string
  note?: string
}

export interface TTSModel {
  id: string
  name: string
  provider: string
}

export interface TTSProvider {
  id: string
  name: string
  description: string
  presets: TTSPreset[]
  models: TTSModel[]
  voices: Record<string, TTSVoice[]>
  icon?: string
  color?: string
}

export interface VoiceSettings {
  sttProvider: string
  sttPreset: string
  sttModel: string
  sttBaseUrl: string
  sttLanguage: string
  sttPrompt: string
  sttTask: string
  sttApiKey: string
  sttApiKeyEnv: string
  ttsProvider: string
  ttsPreset: string
  ttsModel: string
  ttsBaseUrl: string
  ttsVoice: string
  ttsApiKey: string
  ttsApiKeyEnv: string
  voiceModeEnabled: boolean
  continuousMode: boolean
  autoPlay: boolean
  /**
   * Session-persistent realtime speech instead of the turn-based
   * record -> STT -> LLM -> TTS pipeline. Off by default: the turn-based path
   * stays the default and realtime is an opt-in alternative.
   */
  realtimeMode: boolean
}

export interface STTConfig {
  engine: string
  model: string
  baseUrl: string
  apiKey: string
  language: string
  prompt: string
  task: string
}

export interface TTSConfig {
  engine: string
  model: string
  baseUrl: string
  voice: string
  apiKey: string
}

export interface VoiceApiKeys {
  openai?: string
  groq?: string
  elevenlabs?: string
  google?: string
  [key: string]: string | undefined
}

export interface VoiceState {
  voiceSettings: VoiceSettings
  voiceApiKeys: VoiceApiKeys
  sttProviders: STTProvider[]
  ttsProviders: TTSProvider[]
  isLoading: boolean
  isLoaded: boolean
}

export interface VoiceActions {
  setVoiceSettings: (updates: Partial<VoiceSettings>) => void
  resetVoiceSettings: () => void
  toggleVoiceMode: () => void
  setApiKey: (provider: string, apiKey: string) => void
  getApiKey: (provider: string) => string
  applySttPreset: (presetId: string) => void
  applyTtsPreset: (presetId: string) => void
  getSttConfig: () => STTConfig
  getTtsConfig: () => TTSConfig
  syncFromConfig: (config?: VoiceSettings) => void
  fetchVoiceProviders: () => Promise<void>
}

export type VoiceStore = VoiceState & VoiceActions

// ============================================
// Constants
// ============================================

const VOICE_STORAGE_KEY = 'kait_voice_settings'
const VOICE_API_KEYS_KEY = 'kait_voice_api_keys'
const OPENAI_LEGACY_TTS_MODEL_IDS = new Set(['tts-1', 'tts-1-hd'])
const OPENAI_LEGACY_TTS_VOICE_IDS = new Set([
  'alloy',
  'ash',
  'coral',
  'echo',
  'fable',
  'onyx',
  'nova',
  'sage',
  'shimmer',
])

type ProviderWithPresetMeta = {
  id: string
  presets: Array<{ id: string; apiKeyEnv?: string }>
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readString(value: unknown): string | undefined {
  return typeof value === 'string' ? value : undefined
}

function readSchemaPresets(schema: ProviderSchema): Array<{
  id: string
  displayName: string
  model: string
  baseUrl: string
  voice: string
  apiKeyEnv: string
}> {
  if (!Array.isArray(schema.presets)) return []

  return schema.presets.flatMap((preset) => {
    if (!isRecord(preset)) return []
    const id = readString(preset.id)?.trim()
    if (!id) return []

    const config = isRecord(preset.config) ? preset.config : {}
    return [{
      id,
      displayName: readString(preset.display_name)?.trim() || id,
      model: readString(config.model)?.trim() || '',
      baseUrl: readString(config.base_url)?.trim() || '',
      voice: readString(config.voice)?.trim() || '',
      apiKeyEnv: readString(config.api_key_env)?.trim() || '',
    }]
  })
}

function readSchemaModels(
  schema: ProviderSchema,
  providerId: string
): Array<{ id: string; name: string; provider: string }> {
  if (!Array.isArray(schema.supported_models)) return []

  return schema.supported_models.flatMap((model) => {
    if (typeof model === 'string') {
      const normalized = model.trim()
      return normalized
        ? [{ id: normalized, name: normalized, provider: providerId }]
        : []
    }

    if (!isRecord(model)) return []
    const id = readString(model.id)?.trim()
    if (!id) return []

    return [{
      id,
      name: readString(model.display_name)?.trim() || id,
      provider: providerId,
    }]
  })
}

function readSchemaVoices(schema: ProviderSchema): Record<string, TTSVoice[]> {
  if (!isRecord(schema.voices)) return {}

  return Object.fromEntries(
    Object.entries(schema.voices).flatMap(([group, value]) => {
      if (!Array.isArray(value)) return []

      const voices = value.flatMap((voice) => {
        if (!isRecord(voice)) return []
        const id = readString(voice.id)?.trim()
        if (!id) return []
        return [{
          id,
          name: readString(voice.name)?.trim() || id,
          desc: readString(voice.description)?.trim() || readString(voice.desc)?.trim() || '',
        }]
      })

      return [[group, voices] as const]
    })
  )
}

export const filterTtsVoiceGroupsForModel = (
  voices: Record<string, TTSVoice[]> | undefined,
  {
    presetId,
    model,
  }: {
    presetId: string
    model: string
  }
): Record<string, TTSVoice[]> => {
  if (!voices) return {}

  const normalizedPresetId = String(presetId || '').trim().toLowerCase()
  if (normalizedPresetId !== 'openai') return voices

  if (!OPENAI_LEGACY_TTS_MODEL_IDS.has(String(model || '').trim())) {
    return voices
  }

  return Object.fromEntries(
    Object.entries(voices).map(([group, groupVoices]) => {
      if (group !== 'openai' || !Array.isArray(groupVoices)) {
        return [group, groupVoices]
      }
      return [group, groupVoices.filter((voice) => OPENAI_LEGACY_TTS_VOICE_IDS.has(voice.id))]
    })
  )
}

export const resolveCompatibleTtsVoice = (
  voices: Record<string, TTSVoice[]> | undefined,
  {
    presetId,
    model,
    currentVoice,
  }: {
    presetId: string
    model: string
    currentVoice: string
  }
): string => {
  const filtered = filterTtsVoiceGroupsForModel(voices, { presetId, model })
  const hasCurrentVoice = Object.values(filtered).some((groupVoices) => (
    Array.isArray(groupVoices) && groupVoices.some((voice) => voice.id === currentVoice)
  ))
  if (hasCurrentVoice) return currentVoice

  for (const groupVoices of Object.values(filtered)) {
    if (Array.isArray(groupVoices) && groupVoices[0]?.id) {
      return groupVoices[0].id
    }
  }

  return currentVoice
}

export const normalizeVoiceApiKeySlot = (raw: string | undefined | null): string => {
  const key = String(raw || '').trim().toLowerCase()
  if (!key) return ''

  if (key.includes('openai')) return 'openai'
  if (key.includes('groq')) return 'groq'
  if (key.includes('elevenlabs')) return 'elevenlabs'
  if (key.includes('gemini') || key.includes('google')) return 'google'

  return key
}

const normalizeVoiceApiKeys = (raw: VoiceApiKeys | null | undefined): VoiceApiKeys => {
  const normalized: VoiceApiKeys = {}
  const source = raw || {}

  for (const [rawKey, rawValue] of Object.entries(source)) {
    if (typeof rawValue !== 'string') continue
    const slot = normalizeVoiceApiKeySlot(rawKey)
    if (!slot) continue
    if (!normalized[slot] || rawValue) {
      normalized[slot] = rawValue
    }
  }

  return normalized
}

const findPresetApiKeyEnv = (
  providers: ProviderWithPresetMeta[],
  providerId: string,
  presetId: string
): string | undefined => {
  const provider = providers.find((item) => item.id === providerId)
  if (provider) {
    const preset = provider.presets.find((item) => item.id === presetId)
    if (preset?.apiKeyEnv) return preset.apiKeyEnv
  }

  for (const item of providers) {
    const preset = item.presets.find((entry) => entry.id === presetId)
    if (preset?.apiKeyEnv) return preset.apiKeyEnv
  }

  return undefined
}

const resolveVoiceApiKeySlot = ({
  providerId,
  presetId,
  baseUrl,
  providers,
}: {
  providerId: string
  presetId: string
  baseUrl: string
  providers: ProviderWithPresetMeta[]
}): string => {
  const presetEnv = findPresetApiKeyEnv(providers, providerId, presetId)
  const byEnv = normalizeVoiceApiKeySlot(presetEnv)
  if (byEnv) return byEnv

  if (providerId === 'generic') {
    return baseUrl?.includes('groq.com') ? 'groq' : 'openai'
  }

  const byProvider = normalizeVoiceApiKeySlot(providerId)
  if (byProvider) return byProvider

  return normalizeVoiceApiKeySlot(presetId)
}

const resolveSttApiKeySlot = (
  settings: VoiceSettings,
  providers: ProviderWithPresetMeta[]
): string => {
  return resolveVoiceApiKeySlot({
    providerId: settings.sttProvider,
    presetId: settings.sttPreset,
    baseUrl: settings.sttBaseUrl || '',
    providers,
  })
}

const resolveTtsApiKeySlot = (
  settings: VoiceSettings,
  providers: ProviderWithPresetMeta[]
): string => {
  return resolveVoiceApiKeySlot({
    providerId: settings.ttsProvider,
    presetId: settings.ttsPreset,
    baseUrl: settings.ttsBaseUrl || '',
    providers,
  })
}

const upsertApiKeyBySlot = (
  source: VoiceApiKeys,
  slot: string,
  apiKey: string
): VoiceApiKeys => {
  const normalizedSlot = normalizeVoiceApiKeySlot(slot)
  if (!normalizedSlot) return source
  return normalizeVoiceApiKeys({ ...source, [normalizedSlot]: apiKey })
}

const hydrateDirectApiKeysFromSlots = (
  settings: VoiceSettings,
  apiKeys: VoiceApiKeys,
  sttProviders: ProviderWithPresetMeta[],
  ttsProviders: ProviderWithPresetMeta[]
): VoiceSettings => {
  const sttSlot = resolveSttApiKeySlot(settings, sttProviders)
  const ttsSlot = resolveTtsApiKeySlot(settings, ttsProviders)
  const sttSlotApiKey = typeof apiKeys[sttSlot] === 'string' ? String(apiKeys[sttSlot] || '') : ''
  const ttsSlotApiKey = typeof apiKeys[ttsSlot] === 'string' ? String(apiKeys[ttsSlot] || '') : ''
  return {
    ...settings,
    sttApiKey: sttSlotApiKey,
    ttsApiKey: ttsSlotApiKey,
  }
}

// STT Provider 목록
export const STT_PROVIDERS: STTProvider[] = [
  {
    id: 'generic',
    name: 'OpenAI Compatible',
    description: 'OpenAI Audio Transcriptions API and compatible services (e.g., Groq)',
    presets: [
      {
        id: 'openai',
        name: 'OpenAI Transcribe',
        baseUrl: 'https://api.openai.com/v1',
        model: 'gpt-4o-mini-transcribe',
        apiKeyEnv: 'OPENAI_API_KEY',
      },
      {
        id: 'groq',
        name: 'Groq Whisper (Free)',
        baseUrl: 'https://api.groq.com/openai/v1',
        model: 'whisper-large-v3',
        apiKeyEnv: 'GROQ_API_KEY',
      },
    ],
    models: [
      { id: 'gpt-4o-mini-transcribe', name: 'GPT-4o Mini Transcribe', provider: 'openai' },
      { id: 'gpt-4o-transcribe', name: 'GPT-4o Transcribe', provider: 'openai' },
      { id: 'gpt-4o-transcribe-diarize', name: 'GPT-4o Transcribe Diarize', provider: 'openai' },
      { id: 'whisper-1', name: 'Whisper-1', provider: 'openai' },
      { id: 'whisper-large-v3', name: 'Whisper Large V3', provider: 'groq' },
      { id: 'whisper-large-v3-turbo', name: 'Whisper V3 Turbo', provider: 'groq' },
      { id: 'distil-whisper-large-v3-en', name: 'Distil Whisper (English)', provider: 'groq' },
    ],
  },
  {
    id: 'elevenlabs',
    name: 'ElevenLabs',
    description: 'High-quality STT (Scribe)',
    presets: [
      {
        id: 'elevenlabs',
        name: 'ElevenLabs Scribe',
        baseUrl: 'https://api.elevenlabs.io/v1',
        model: 'scribe_v1',
        apiKeyEnv: 'ELEVENLABS_API_KEY',
      },
    ],
    models: [
      { id: 'scribe_v1', name: 'Scribe V1', provider: 'elevenlabs' },
    ],
  },
]

// TTS Provider 목록
export const TTS_PROVIDERS: TTSProvider[] = [
  {
    id: 'generic',
    name: 'OpenAI Compatible',
    description: 'OpenAI TTS and compatible services (e.g., Groq PlayAI)',
    presets: [
      {
        id: 'openai',
        name: 'OpenAI TTS',
        baseUrl: 'https://api.openai.com/v1',
        model: 'gpt-4o-mini-tts',
        voice: 'marin',
        apiKeyEnv: 'OPENAI_API_KEY',
      },
      {
        id: 'groq',
        name: 'Groq PlayAI (Free)',
        baseUrl: 'https://api.groq.com/openai/v1',
        model: 'playai-tts',
        voice: 'Aaliyah-PlayAI',
        apiKeyEnv: 'GROQ_API_KEY',
        note: 'Terms agreement required at https://console.groq.com/playground',
      },
    ],
    models: [
      { id: 'gpt-4o-mini-tts', name: 'GPT-4o Mini TTS', provider: 'openai' },
      { id: 'tts-1', name: 'TTS-1', provider: 'openai' },
      { id: 'tts-1-hd', name: 'TTS-1 HD', provider: 'openai' },
      { id: 'playai-tts', name: 'PlayAI TTS', provider: 'groq' },
    ],
    voices: {
      openai: [
        { id: 'alloy', name: 'Alloy', desc: 'Neutral' },
        { id: 'ash', name: 'Ash', desc: 'Clear and calm' },
        { id: 'ballad', name: 'Ballad', desc: 'Soft and lyrical' },
        { id: 'coral', name: 'Coral', desc: 'Bright and friendly' },
        { id: 'echo', name: 'Echo', desc: 'Masculine' },
        { id: 'fable', name: 'Fable', desc: 'Soft masculine' },
        { id: 'onyx', name: 'Onyx', desc: 'Deep masculine' },
        { id: 'nova', name: 'Nova', desc: 'Warm feminine' },
        { id: 'sage', name: 'Sage', desc: 'Clear and steady' },
        { id: 'shimmer', name: 'Shimmer', desc: 'Bright feminine' },
        { id: 'verse', name: 'Verse', desc: 'Narrative' },
        { id: 'marin', name: 'Marin', desc: 'Recommended' },
        { id: 'cedar', name: 'Cedar', desc: 'Recommended' },
      ],
      groq: [
        { id: 'Aaliyah-PlayAI', name: 'Aaliyah', desc: 'Female (US)' },
        { id: 'Adelaide-PlayAI', name: 'Adelaide', desc: 'Female (UK)' },
        { id: 'Angelo-PlayAI', name: 'Angelo', desc: 'Male (US)' },
        { id: 'Ariana-PlayAI', name: 'Ariana', desc: 'Female (US)' },
        { id: 'Atlas-PlayAI', name: 'Atlas', desc: 'Male (US)' },
        { id: 'Basil-PlayAI', name: 'Basil', desc: 'Male (UK)' },
        { id: 'Celeste-PlayAI', name: 'Celeste', desc: 'Female (US)' },
        { id: 'Jennifer-PlayAI', name: 'Jennifer', desc: 'Female (US)' },
        { id: 'Nova-PlayAI', name: 'Nova', desc: 'Female (US)' },
        { id: 'Ruby-PlayAI', name: 'Ruby', desc: 'Female (US)' },
      ],
    },
  },
  {
    id: 'elevenlabs',
    name: 'ElevenLabs',
    description: 'High-quality TTS (multilingual support)',
    presets: [
      {
        id: 'elevenlabs',
        name: 'ElevenLabs Multilingual',
        baseUrl: 'https://api.elevenlabs.io/v1',
        model: 'eleven_multilingual_v2',
        voice: 'pNInz6obpgDQGcFmaJgB', // Adam
        apiKeyEnv: 'ELEVENLABS_API_KEY',
      },
    ],
    models: [
      { id: 'eleven_multilingual_v2', name: 'Multilingual V2', provider: 'elevenlabs' },
      { id: 'eleven_turbo_v2_5', name: 'Turbo V2.5', provider: 'elevenlabs' },
      { id: 'eleven_flash_v2_5', name: 'Flash V2.5', provider: 'elevenlabs' },
    ],
    voices: {},
  },
  {
    id: 'gemini',
    name: 'Google Gemini',
    description: 'Gemini AI-based TTS',
    presets: [
      {
        id: 'gemini',
        name: 'Gemini TTS',
        model: 'gemini-2.0-flash',
        voice: 'Puck',
        apiKeyEnv: 'GOOGLE_API_KEY',
      },
    ],
    models: [
      { id: 'gemini-2.0-flash', name: 'Gemini 2.0 Flash', provider: 'gemini' },
      { id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash', provider: 'gemini' },
    ],
    voices: {
      gemini: [
        { id: 'Puck', name: 'Puck', desc: 'Lively' },
        { id: 'Charon', name: 'Charon', desc: 'Informative' },
        { id: 'Kore', name: 'Kore', desc: 'Firm' },
        { id: 'Fenrir', name: 'Fenrir', desc: 'Excited' },
        { id: 'Aoede', name: 'Aoede', desc: 'Breezy' },
        { id: 'Zephyr', name: 'Zephyr', desc: 'Bright' },
      ],
    },
  },
]

// 기본 Voice settings
const DEFAULT_VOICE_SETTINGS: VoiceSettings = {
  sttProvider: 'generic',
  sttPreset: 'groq',
  sttModel: 'whisper-large-v3',
  sttBaseUrl: 'https://api.groq.com/openai/v1',
  sttLanguage: '',
  sttPrompt: '',
  sttTask: '',
  sttApiKey: '',
  sttApiKeyEnv: '',
  ttsProvider: 'generic',
  ttsPreset: 'groq',
  ttsModel: 'playai-tts',
  ttsBaseUrl: 'https://api.groq.com/openai/v1',
  ttsVoice: 'Aaliyah-PlayAI',
  ttsApiKey: '',
  ttsApiKeyEnv: '',
  voiceModeEnabled: false,
  continuousMode: true,
  autoPlay: true,
  realtimeMode: false,
}

// ============================================
// Helper Functions
// ============================================

// localStorage에서 Settings 로드
const loadVoiceSettings = (): VoiceSettings => {
  try {
    const saved = localStorage.getItem(VOICE_STORAGE_KEY)
    if (saved) {
      return { ...DEFAULT_VOICE_SETTINGS, ...JSON.parse(saved) }
    }
  } catch (e) {
    console.error('Failed to load voice settings:', e)
  }
  return DEFAULT_VOICE_SETTINGS
}

// localStorage에 Settings Save
const saveVoiceSettings = (settings: VoiceSettings): void => {
  try {
    localStorage.setItem(VOICE_STORAGE_KEY, JSON.stringify(settings))
  } catch (e) {
    console.error('Failed to save voice settings:', e)
  }
}

// API 키 로드 (별도 Save)
const loadApiKeys = (): VoiceApiKeys => {
  try {
    const saved = localStorage.getItem(VOICE_API_KEYS_KEY)
    if (saved) {
      const parsed = JSON.parse(saved) as VoiceApiKeys
      const normalized = normalizeVoiceApiKeys(parsed)
      if (JSON.stringify(parsed) !== JSON.stringify(normalized)) {
        localStorage.setItem(VOICE_API_KEYS_KEY, JSON.stringify(normalized))
      }
      return normalized
    }
  } catch (e) {
    console.error('Failed to load API keys:', e)
  }
  return {}
}

// API 키 Save
const saveApiKeys = (keys: VoiceApiKeys): void => {
  try {
    localStorage.setItem(VOICE_API_KEYS_KEY, JSON.stringify(keys))
  } catch (e) {
    console.error('Failed to save API keys:', e)
  }
}

// ============================================
// Slice Creator
// ============================================

export const createVoiceSlice: StateCreator<VoiceStore, [], [], VoiceStore> = (set, get) => {
  const initialApiKeys = loadApiKeys()
  const initialVoiceSettings = hydrateDirectApiKeysFromSlots(
    loadVoiceSettings(),
    initialApiKeys,
    STT_PROVIDERS,
    TTS_PROVIDERS
  )

  return {
  voiceSettings: initialVoiceSettings,
  voiceApiKeys: initialApiKeys,
  sttProviders: STT_PROVIDERS, // Initial fallback
  ttsProviders: TTS_PROVIDERS, // Initial fallback
  isLoading: false,
  isLoaded: false,

  // Voice settings 업데이트
  setVoiceSettings: (updates) => {
    const state = get()
    const current = state.voiceSettings
    const newSettings = { ...current, ...updates }

    let newApiKeys = state.voiceApiKeys
    if (Object.prototype.hasOwnProperty.call(updates, 'sttApiKey')) {
      const sttSlot = resolveSttApiKeySlot(newSettings, state.sttProviders)
      newApiKeys = upsertApiKeyBySlot(newApiKeys, sttSlot, String(newSettings.sttApiKey || ''))
    }
    if (Object.prototype.hasOwnProperty.call(updates, 'ttsApiKey')) {
      const ttsSlot = resolveTtsApiKeySlot(newSettings, state.ttsProviders)
      newApiKeys = upsertApiKeyBySlot(newApiKeys, ttsSlot, String(newSettings.ttsApiKey || ''))
    }

    const canonicalSettings = hydrateDirectApiKeysFromSlots(
      newSettings,
      newApiKeys,
      state.sttProviders,
      state.ttsProviders
    )
    saveVoiceSettings(canonicalSettings)
    if (newApiKeys !== state.voiceApiKeys) {
      saveApiKeys(newApiKeys)
      set({ voiceSettings: canonicalSettings, voiceApiKeys: newApiKeys })
      return
    }
    set({ voiceSettings: canonicalSettings })
  },

  // Voice settings Reset
  resetVoiceSettings: () => {
    const state = get()
    const canonicalSettings = hydrateDirectApiKeysFromSlots(
      DEFAULT_VOICE_SETTINGS,
      state.voiceApiKeys,
      state.sttProviders,
      state.ttsProviders
    )
    saveVoiceSettings(canonicalSettings)
    set({ voiceSettings: canonicalSettings })
  },

  // 음성 모드 토글
  toggleVoiceMode: () => {
    const current = get().voiceSettings
    const newSettings = { ...current, voiceModeEnabled: !current.voiceModeEnabled }
    saveVoiceSettings(newSettings)
    set({ voiceSettings: newSettings })
  },

  // API 키 Settings
  setApiKey: (provider, apiKey) => {
    const state = get()
    const current = state.voiceApiKeys
    const normalizedProvider = normalizeVoiceApiKeySlot(provider)
    const newKeys = normalizeVoiceApiKeys({ ...current, [normalizedProvider]: apiKey })
    const currentSettings = state.voiceSettings
    const sttSlot = resolveSttApiKeySlot(currentSettings, state.sttProviders)
    const ttsSlot = resolveTtsApiKeySlot(currentSettings, state.ttsProviders)

    const touchesActiveSlot =
      Boolean(normalizedProvider && normalizedProvider === sttSlot) ||
      Boolean(normalizedProvider && normalizedProvider === ttsSlot)
    const canonicalSettings = hydrateDirectApiKeysFromSlots(
      currentSettings,
      newKeys,
      state.sttProviders,
      state.ttsProviders
    )
    saveApiKeys(newKeys)
    if (touchesActiveSlot) {
      saveVoiceSettings(canonicalSettings)
      set({ voiceApiKeys: newKeys, voiceSettings: canonicalSettings })
      return
    }
    set({ voiceApiKeys: newKeys })
  },

  // API 키 가져오기
  getApiKey: (provider) => {
    const normalizedProvider = normalizeVoiceApiKeySlot(provider)
    return get().voiceApiKeys[normalizedProvider] || ''
  },

  // STT 프리셋 Apply
  applySttPreset: (presetId) => {
    const providers = get().sttProviders
    const provider = providers.find((p) =>
      p.presets.some((pr) => pr.id === presetId)
    )
    if (!provider) return

    const preset = provider.presets.find((pr) => pr.id === presetId)
    if (!preset) return

    get().setVoiceSettings({
      sttProvider: provider.id,
      sttPreset: presetId,
      sttModel: preset.model,
      sttBaseUrl: preset.baseUrl || '',
    })
  },

  // TTS 프리셋 Apply
  applyTtsPreset: (presetId) => {
    const providers = get().ttsProviders
    const provider = providers.find((p) =>
      p.presets.some((pr) => pr.id === presetId)
    )
    if (!provider) return

    const preset = provider.presets.find((pr) => pr.id === presetId)
    if (!preset) return

    get().setVoiceSettings({
      ttsProvider: provider.id,
      ttsPreset: presetId,
      ttsModel: preset.model,
      ttsBaseUrl: preset.baseUrl || '',
      ttsVoice: preset.voice || '',
    })
  },

  // STT Settings 객체 Create (API call용)
  getSttConfig: () => {
    const settings = get().voiceSettings
    const apiKeys = get().voiceApiKeys
    const apiKeySlot = resolveSttApiKeySlot(settings, get().sttProviders)
    const directApiKey = typeof settings.sttApiKey === 'string' ? settings.sttApiKey.trim() : ''
    const slotApiKey = typeof apiKeys[apiKeySlot] === 'string' ? String(apiKeys[apiKeySlot] || '').trim() : ''
    const apiKey = slotApiKey || directApiKey || ''

    return {
      engine: settings.sttProvider,
      model: settings.sttModel,
      baseUrl: settings.sttBaseUrl,
      apiKey,
      language: settings.sttLanguage,
      prompt: settings.sttPrompt,
      task: settings.sttTask,
    }
  },

  // TTS Settings 객체 Create (API call용)
  getTtsConfig: () => {
    const settings = get().voiceSettings
    const apiKeys = get().voiceApiKeys
    const apiKeySlot = resolveTtsApiKeySlot(settings, get().ttsProviders)
    const directApiKey = typeof settings.ttsApiKey === 'string' ? settings.ttsApiKey.trim() : ''
    const slotApiKey = typeof apiKeys[apiKeySlot] === 'string' ? String(apiKeys[apiKeySlot] || '').trim() : ''
    const apiKey = slotApiKey || directApiKey || ''

    return {
      engine: settings.ttsProvider,
      model: settings.ttsModel,
      baseUrl: settings.ttsBaseUrl,
      voice: settings.ttsVoice,
      apiKey,
    }
  },

  // 서버 Settings으로부터 동기화
  syncFromConfig: (config) => {
    if (!config) return
    const state = get()
    const newSettings = { ...state.voiceSettings, ...config }
    let nextApiKeys = state.voiceApiKeys

    // Backfill slot API keys from incoming direct keys only when local slot is empty.
    const sttSlot = resolveSttApiKeySlot(newSettings, state.sttProviders)
    const ttsSlot = resolveTtsApiKeySlot(newSettings, state.ttsProviders)
    const incomingSttDirect = typeof config.sttApiKey === 'string' ? config.sttApiKey.trim() : ''
    const incomingTtsDirect = typeof config.ttsApiKey === 'string' ? config.ttsApiKey.trim() : ''

    if (incomingSttDirect && !String(nextApiKeys[sttSlot] || '').trim()) {
      nextApiKeys = upsertApiKeyBySlot(nextApiKeys, sttSlot, incomingSttDirect)
    }
    if (incomingTtsDirect && !String(nextApiKeys[ttsSlot] || '').trim()) {
      nextApiKeys = upsertApiKeyBySlot(nextApiKeys, ttsSlot, incomingTtsDirect)
    }

    const canonicalSettings = hydrateDirectApiKeysFromSlots(
      newSettings,
      nextApiKeys,
      state.sttProviders,
      state.ttsProviders
    )

    saveVoiceSettings(canonicalSettings)
    if (nextApiKeys !== state.voiceApiKeys) {
      saveApiKeys(nextApiKeys)
      set({ voiceSettings: canonicalSettings, voiceApiKeys: nextApiKeys })
      return
    }
    set({ voiceSettings: canonicalSettings })
  },

  // 프로바이더 목록 및 스키마 로드
  fetchVoiceProviders: async () => {
    if (get().isLoading) return
    set({ isLoading: true })

    try {
      const [sttListRes, ttsListRes] = await Promise.all([
        apiClient.listSTTProviders(),
        apiClient.listTTSProviders(),
      ])

      // 스키마 가져와서 프리셋 및 모델 Info 채우기
      const [sttSchemas, ttsSchemas] = await Promise.all([
        Promise.all(sttListRes.map((provider) => apiClient.getSTTProviderSchema(provider.provider))),
        Promise.all(ttsListRes.map((provider) => apiClient.getTTSProviderSchema(provider.provider))),
      ])

      const mappedStt: STTProvider[] = sttListRes.map((provider, idx: number) => {
        const schema = sttSchemas[idx]
        const presets = schema ? readSchemaPresets(schema) : []
        const models = schema ? readSchemaModels(schema, provider.provider) : []
        return {
          id: provider.provider,
          name: provider.display_name || provider.provider,
          description: provider.description || '',
          icon: provider.icon,
          color: provider.color,
          presets: presets.map((preset) => ({
            id: preset.id,
            name: preset.displayName,
            model: preset.model,
            baseUrl: preset.baseUrl,
            apiKeyEnv: preset.apiKeyEnv,
          })),
          models,
        }
      })

      const mappedTts: TTSProvider[] = ttsListRes.map((provider, idx: number) => {
        const schema = ttsSchemas[idx]
        const presets = schema ? readSchemaPresets(schema) : []
        const models = schema ? readSchemaModels(schema, provider.provider) : []
        const voices = schema ? readSchemaVoices(schema) : {}

        return {
          id: provider.provider,
          name: provider.display_name || provider.provider,
          description: provider.description || '',
          icon: provider.icon,
          color: provider.color,
          presets: presets.map((preset) => ({
            id: preset.id,
            name: preset.displayName,
            model: preset.model,
            voice: preset.voice,
            baseUrl: preset.baseUrl,
            apiKeyEnv: preset.apiKeyEnv,
          })),
          models,
          voices,
        }
      })

      const nextSttProviders = mappedStt.length > 0 ? mappedStt : STT_PROVIDERS
      const nextTtsProviders = mappedTts.length > 0 ? mappedTts : TTS_PROVIDERS
      const currentState = get()
      const canonicalSettings = hydrateDirectApiKeysFromSlots(
        currentState.voiceSettings,
        currentState.voiceApiKeys,
        nextSttProviders,
        nextTtsProviders
      )
      saveVoiceSettings(canonicalSettings)

      set({
        sttProviders: nextSttProviders,
        ttsProviders: nextTtsProviders,
        voiceSettings: canonicalSettings,
        isLoaded: true
      })
    } catch (err) {
      console.error('Failed to fetch voice providers:', err)
    } finally {
      set({ isLoading: false })
    }
  },
}
}
