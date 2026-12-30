// OpenAI speech engines (TEXT->TTS, AUDIO->STT): defaults and API-key route facts.
// No UI state, requests, secret storage, or OAuth handling lives here.
import {
  type GenerateCapabilityRow,
  type GenerateEngineOptions,
  type GenerateSlot,
  toNonEmptyString,
} from './generateContract'

export const OPENAI_TTS_ENGINE_ID = 'openai_tts'
export const OPENAI_STT_ENGINE_ID = 'openai_stt'

export const OPENAI_TTS_DEFAULT_MODEL = 'gpt-realtime-2.1-mini'
export const OPENAI_TTS_DEFAULT_VOICE = 'marin'
export const OPENAI_STT_DEFAULT_MODEL = 'gpt-transcribe'

// The only credential path these engines use. Reuses the existing encrypted
// UserEnv connection; it is never the ChatGPT/Codex OAuth login.
export const OPENAI_AUDIO_ENV_KEY = 'OPENAI_API_KEY'

export const OPENAI_TTS_SUGGESTED_VOICES = [
  'marin',
  'cedar',
  'alloy',
  'ash',
  'ballad',
  'coral',
  'echo',
  'sage',
  'shimmer',
  'verse',
] as const

export const OPENAI_TTS_SUGGESTED_MODELS = [
  OPENAI_TTS_DEFAULT_MODEL,
] as const

export const OPENAI_STT_SUGGESTED_MODELS = [
  OPENAI_STT_DEFAULT_MODEL,
] as const

const OPENAI_AUDIO_SLOTS: Record<string, Extract<GenerateSlot, 'TTS' | 'STT'>> = {
  [OPENAI_TTS_ENGINE_ID]: 'TTS',
  [OPENAI_STT_ENGINE_ID]: 'STT',
}

export function isOpenAIAudioEngine(engineId: string | null | undefined): boolean {
  return Boolean(engineId && Object.prototype.hasOwnProperty.call(OPENAI_AUDIO_SLOTS, engineId))
}

export function openAIAudioSlotFor(
  engineId: string | null | undefined,
): Extract<GenerateSlot, 'TTS' | 'STT'> | null {
  if (!engineId) return null
  return OPENAI_AUDIO_SLOTS[engineId] || null
}

export function buildOpenAIAudioDefaultOptions(engineId: string | null | undefined): Record<string, unknown> | null {
  if (engineId === OPENAI_TTS_ENGINE_ID) {
    return { model: OPENAI_TTS_DEFAULT_MODEL, voice: OPENAI_TTS_DEFAULT_VOICE }
  }
  if (engineId === OPENAI_STT_ENGINE_ID) return { model: OPENAI_STT_DEFAULT_MODEL }
  return null
}

// Seeds a freshly selected engine only. A saved configuration is never rewritten,
// so reopening a binding set keeps exactly what the user stored.
export function seedOpenAIAudioEngineOptions(
  engineOptions: GenerateEngineOptions,
  engineId: string | null | undefined,
): GenerateEngineOptions {
  const defaults = buildOpenAIAudioDefaultOptions(engineId)
  if (!engineId || !defaults) return engineOptions
  const existing = engineOptions[engineId]
  if (existing && Object.keys(existing).length > 0) return engineOptions
  return { ...engineOptions, [engineId]: { ...defaults } }
}

export function readOpenAIAudioOption(
  engineOptions: GenerateEngineOptions,
  engineId: string,
  optionName: string,
): string {
  return toNonEmptyString(engineOptions[engineId]?.[optionName]) || ''
}

export function patchOpenAIAudioOption(
  engineOptions: GenerateEngineOptions,
  engineId: string,
  optionName: string,
  value: string | null | undefined,
): GenerateEngineOptions {
  const nextOptions = { ...(engineOptions[engineId] || {}) }
  const normalized = toNonEmptyString(value)
  if (normalized) nextOptions[optionName] = normalized
  else delete nextOptions[optionName]
  const nextEngineOptions = { ...engineOptions }
  if (Object.keys(nextOptions).length > 0) nextEngineOptions[engineId] = nextOptions
  else delete nextEngineOptions[engineId]
  return nextEngineOptions
}

export interface OpenAIAudioAuthRoute {
  /** api_key when the backend reports the OPENAI_API_KEY requirement; unknown until then. */
  route: 'api_key' | 'unknown'
  envKey: string | null
  /** These engines never use the ChatGPT/Codex OAuth login. */
  oauth: false
  /** True when the backend reports the requirement as satisfied. */
  ready: boolean
}

export function resolveOpenAIAudioAuthRoute(
  rows: GenerateCapabilityRow[],
  slot: GenerateSlot,
  engineId: string | null | undefined,
): OpenAIAudioAuthRoute {
  if (!engineId) return { route: 'unknown', envKey: null, oauth: false, ready: false }
  const relevant = rows.filter((row) => row.slot === slot && (
    row.selected_engine?.engine_id === engineId
    || row.resolved_route?.engine_id === engineId
    || row.configure_action?.engine_id === engineId
  ))
  let envKey: string | null = null
  let ready = false
  relevant.forEach((row) => {
    const readiness = row.credential_readiness
    readiness?.requirements.forEach((requirement) => {
      requirement.env_keys.forEach((key) => {
        if (key.default_env_key !== OPENAI_AUDIO_ENV_KEY) return
        envKey = envKey || key.default_env_key
        ready = ready || Boolean(readiness.satisfied && requirement.satisfied && key.present
          && key.env_key_ref === OPENAI_AUDIO_ENV_KEY && !key.overridden)
      })
    })
    if (!envKey && (readiness?.missing_env_keys || []).includes(OPENAI_AUDIO_ENV_KEY)) {
      envKey = OPENAI_AUDIO_ENV_KEY
    }
  })
  return {
    route: envKey ? 'api_key' : 'unknown',
    envKey,
    oauth: false,
    ready,
  }
}
