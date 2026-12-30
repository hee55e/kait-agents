import { useState, useEffect, useCallback, useRef, useMemo, lazy, Suspense, type KeyboardEvent, type ReactNode } from 'react'
import clsx from 'clsx'
import {
  ArrowLeft,
  X,
  Plus,
  Loader2,
  AlertCircle,
  Check,
} from 'lucide-react'
import apiClient, { type ExecutorConfig, type ExecutorDefaults, type AttachmentSchema, type RuntimeFlags } from '../../api/client'
import { shallow } from 'zustand/shallow'
import useStore, { type StoreState } from '../../stores/useStore'
import {
  filterTtsVoiceGroupsForModel,
  type STTProvider,
  type TTSProvider,
  type VoiceSettings as VoiceSettingsState,
} from '../../stores/voiceStore'
import useEnvStore from '../../stores/envStore'
import { useTranslation } from '../../locales'
import { getCommunicationMode, setCommunicationMode } from '../chat/utils/streamChat'
import { DisplaySettingsPanel } from './DisplaySettingsPanel'
import { PerformanceSettingsPanel } from './PerformanceSettingsPanel'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { confirmsAccountProfileImages, useAccountProfileImages } from '../common/useAccountProfileImages'
import { getColorStyleCatalogForTheme } from '../../theme/colorStyleCatalog'
import { FONT_CATALOG } from '../../theme/fontCatalog'
import { resolveFontStack } from '../../theme/themeContract'
import { syncVoiceApiKeyToUserEnv } from '../voice/voiceApiKeyEnvSync'
import { useOverlayDismissGuard } from '../ui/useOverlayDismissGuard'
import useMediaQuery from '../../hooks/useMediaQuery'
import LoginPage from '../auth/LoginPage'
import KaitMark from '../brand/KaitMark'
import type { AuthAccountSummary } from '../../stores/authAccountsStorage'

import type { ProfileData } from './ProfileSettingsSection'
import UserSettingsDesktopSidebar from './UserSettingsDesktopSidebar'
import { fetchProfileDashboardMetrics } from './profile/profileMetricsApi'
import { buildProfileMetricsProjection } from './profile/profileMetricsProjection'
import type { ProfileMetricsState } from './profile/profileMetricsTypes'
import {
  updateLongInputExternalizationSetting as applyLongInputExternalizationSetting,
  type LongInputExternalizationEditableField,
} from './executor/longInputSettings'
import {
  MOBILE_SETTINGS_CARD_SUBTITLE_KEYS,
  USER_SETTINGS_TAB_ITEMS,
  type AppearanceSectionId,
  type UserSettingsTabId,
} from './userSettingsNavigation.contract'


const ATTACHMENT_TEXT_LIMIT_FALLBACK_MIN = 1000
const ProfileSettingsSection = lazy(() => import('./ProfileSettingsSection'))
const ProvidersSettingsSection = lazy(() => import('./providers/ProvidersSettingsSection'))
const AuxiliarySettingsSection = lazy(() => import('./AuxiliarySettingsSection'))
const ConnectorsSettingsSection = lazy(() => import('./ConnectorsSettingsSection'))
const EnvSettingsSection = lazy(() => import('./EnvSettingsSection'))
const VaultSettingsSection = lazy(() => import('./VaultSettingsSection'))
const ExecutorSettingsSection = lazy(() => import('./ExecutorSettingsSection'))
const VoiceSettingsSection = lazy(() => import('./VoiceSettingsSection'))
const AppearanceSettingsSection = lazy(() => import('./AppearanceSettingsSection'))
const SegmentTemplateSettings = lazy(() => import('./SegmentTemplateSettings'))

function SettingsSectionFallback() {
  const { t } = useTranslation()
  return (
    <div className="flex items-center justify-center py-12 text-ide-muted" role="status">
      <Loader2 size={24} className="animate-spin mr-2" />
      {t('common.loading')}
    </div>
  )
}

/**
 * Type Definitions
 */
type TabType = UserSettingsTabId
type CommunicationModeType = 'sse' | 'websocket'

interface ApiError {
  response?: {
    data?: {
      detail?: unknown
    }
  }
}

interface UserSettingsStoreSlice {
  closeUserSettings: StoreState['closeUserSettings']
  userSettingsInitialTab: StoreState['userSettingsInitialTab']
  userSettingsInSignup: StoreState['userSettingsInSignup']
  clearUserSettingsInitialTab: StoreState['clearUserSettingsInitialTab']
  auth: StoreState['auth']
  authAccounts: StoreState['authAccounts']
  activeAuthAccountId: StoreState['activeAuthAccountId']
  activateAuthAccount: StoreState['activateAuthAccount']
  removeAuthAccount: StoreState['removeAuthAccount']
  setAuth: StoreState['setAuth']
  voiceSettings: VoiceSettingsState
  setVoiceSettings: (updates: Partial<VoiceSettingsState>) => void
  resetVoiceSettings: () => void
  syncFromConfig: (config?: VoiceSettingsState) => void
  sttProviders: STTProvider[]
  ttsProviders: TTSProvider[]
  voiceProvidersLoading: boolean
  voiceProvidersLoaded: boolean
  fetchVoiceProviders: () => Promise<void>
  applySttPreset: (presetId: string) => void
  applyTtsPreset: (presetId: string) => void
  theme: StoreState['theme']
  themePreference: StoreState['themePreference']
  setThemePreference: StoreState['setThemePreference']
  texture: StoreState['texture']
  setTexture: StoreState['setTexture']
  effect: StoreState['effect']
  setEffect: StoreState['setEffect']
  colorStyleSlots: StoreState['colorStyleSlots']
  setColorStyleForTheme: StoreState['setColorStyleForTheme']
  diffAppearance: StoreState['diffAppearance']
  setDiffAppearanceMode: StoreState['setDiffAppearanceMode']
  setDiffAppearanceInsertedBaseColor: StoreState['setDiffAppearanceInsertedBaseColor']
  setDiffAppearanceRemovedBaseColor: StoreState['setDiffAppearanceRemovedBaseColor']
  setDiffAppearanceTextHighlightIntensity: StoreState['setDiffAppearanceTextHighlightIntensity']
  setDiffAppearanceLineHighlightIntensity: StoreState['setDiffAppearanceLineHighlightIntensity']
  setDiffAppearanceGutterTintIntensity: StoreState['setDiffAppearanceGutterTintIntensity']
  setDiffAppearanceUnchangedRegionTintIntensity: StoreState['setDiffAppearanceUnchangedRegionTintIntensity']
  setDiffAppearanceHighContrast: StoreState['setDiffAppearanceHighContrast']
  setDiffAppearanceAutoContrastText: StoreState['setDiffAppearanceAutoContrastText']
  font: StoreState['font']
  setFont: StoreState['setFont']
  customFontFamily: StoreState['customFontFamily']
  setCustomFontFamily: StoreState['setCustomFontFamily']
  fontSizePx: StoreState['fontSizePx']
  setFontSizePx: StoreState['setFontSizePx']
  backgroundType: StoreState['backgroundType']
  setBackgroundType: StoreState['setBackgroundType']
  backgroundUrl: StoreState['backgroundUrl']
  setBackgroundUrl: StoreState['setBackgroundUrl']
  backgroundOpacity: StoreState['backgroundOpacity']
  setBackgroundOpacity: StoreState['setBackgroundOpacity']
  backgroundBrightness: StoreState['backgroundBrightness']
  setBackgroundBrightness: StoreState['setBackgroundBrightness']
  backgroundBlur: StoreState['backgroundBlur']
  setBackgroundBlur: StoreState['setBackgroundBlur']
}

const readAuthUserString = (user: Record<string, unknown> | null | undefined, key: string): string => {
  if (!user) return ''
  const value = user[key]
  return typeof value === 'string' ? value : ''
}

function getAuthAccountDisplayName(account: AuthAccountSummary): string {
  return account.full_name || account.username || account.email
}

function getAuthAccountInitials(account: AuthAccountSummary): string {
  const source = getAuthAccountDisplayName(account).trim()
  if (!source) return 'AI'
  const parts = source.split(/\s+/).filter(Boolean)
  if (parts.length >= 2) {
    return `${parts[0][0] ?? ''}${parts[1][0] ?? ''}`.toUpperCase()
  }
  return source.slice(0, 2).toUpperCase()
}

interface ValidationErrorDetail {
  loc?: Array<string | number>
  msg: string
}

function normalizeApiErrorMessage(err: unknown, fallback: string): string {
  const apiError = err as ApiError
  const detail = apiError?.response?.data?.detail

  if (typeof detail === 'string' && detail.trim()) {
    return detail
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') return item
        if (!item || typeof item !== 'object') return null
        const record = item as ValidationErrorDetail & { loc?: Array<string | number>; msg?: string }
        const loc = Array.isArray(record.loc) ? record.loc.map((v) => String(v)).join('.') : ''
        const msg = typeof record.msg === 'string' ? record.msg : ''
        if (loc && msg) return `${loc}: ${msg}`
        return msg || null
      })
      .filter(Boolean)
      .join(', ')
    if (messages) return messages
  }

  if (detail && typeof detail === 'object') {
    const msg = (detail as { msg?: unknown }).msg
    if (typeof msg === 'string' && msg.trim()) return msg
  }

  if (err instanceof Error && err.message) return err.message
  return fallback
}

function toUiMessage(value: unknown): string {
  if (typeof value === 'string') return value
  if (value instanceof Error && value.message) return value.message
  if (value && typeof value === 'object') {
    const msg = (value as { msg?: unknown }).msg
    if (typeof msg === 'string') return msg
  }
  return ''
}

/**
 * UserSettingsModal
 * 사용자 Settings 모달 (프로필 + 환경변수)
 */
function UserSettingsModal({ inSignup = false }: { inSignup?: boolean } = {}) {
  const { t, locale, setLocale, locales, getLocaleLabel } = useTranslation()

  const {
    closeUserSettings,
    userSettingsInitialTab,
    userSettingsInSignup,
    clearUserSettingsInitialTab,
    auth,
    authAccounts,
    activeAuthAccountId,
    activateAuthAccount,
    removeAuthAccount,
    setAuth,
    voiceSettings,
    setVoiceSettings,
    resetVoiceSettings,
    syncFromConfig,
    sttProviders,
    ttsProviders,
    voiceProvidersLoading,
    voiceProvidersLoaded,
    fetchVoiceProviders,
    applySttPreset,
    applyTtsPreset,
    theme,
    themePreference,
    setThemePreference,
    texture,
    setTexture,
    effect,
    setEffect,
    colorStyleSlots,
    setColorStyleForTheme,
    diffAppearance,
    setDiffAppearanceMode,
    setDiffAppearanceInsertedBaseColor,
    setDiffAppearanceRemovedBaseColor,
    setDiffAppearanceTextHighlightIntensity,
    setDiffAppearanceLineHighlightIntensity,
    setDiffAppearanceGutterTintIntensity,
    setDiffAppearanceUnchangedRegionTintIntensity,
    setDiffAppearanceHighContrast,
    setDiffAppearanceAutoContrastText,
    font,
    setFont,
    customFontFamily,
    setCustomFontFamily,
    fontSizePx,
    setFontSizePx,
    backgroundType,
    setBackgroundType,
    backgroundUrl,
    setBackgroundUrl,
    backgroundOpacity,
    setBackgroundOpacity,
    backgroundBrightness,
    setBackgroundBrightness,
    backgroundBlur,
    setBackgroundBlur,
  } = useStore((state): UserSettingsStoreSlice => ({
    closeUserSettings: state.closeUserSettings,
    userSettingsInitialTab: state.userSettingsInitialTab,
    userSettingsInSignup: state.userSettingsInSignup,
    clearUserSettingsInitialTab: state.clearUserSettingsInitialTab,
    auth: state.auth,
    authAccounts: state.authAccounts,
    activeAuthAccountId: state.activeAuthAccountId,
    activateAuthAccount: state.activateAuthAccount,
    removeAuthAccount: state.removeAuthAccount,
    setAuth: state.setAuth,
    voiceSettings: state.voiceSettings as unknown as VoiceSettingsState,
    setVoiceSettings: state.setVoiceSettings as unknown as (updates: Partial<VoiceSettingsState>) => void,
    resetVoiceSettings: state.resetVoiceSettings,
    syncFromConfig: state.syncFromConfig as unknown as (config?: VoiceSettingsState) => void,
    sttProviders: state.sttProviders,
    ttsProviders: state.ttsProviders,
    voiceProvidersLoading: state.isLoading,
    voiceProvidersLoaded: state.isLoaded,
    fetchVoiceProviders: state.fetchVoiceProviders,
    applySttPreset: state.applySttPreset,
    applyTtsPreset: state.applyTtsPreset,
    theme: state.theme,
    themePreference: state.themePreference,
    setThemePreference: state.setThemePreference,
    texture: state.texture,
    setTexture: state.setTexture,
    effect: state.effect,
    setEffect: state.setEffect,
    colorStyleSlots: state.colorStyleSlots,
    setColorStyleForTheme: state.setColorStyleForTheme,
    diffAppearance: state.diffAppearance,
    setDiffAppearanceMode: state.setDiffAppearanceMode,
    setDiffAppearanceInsertedBaseColor: state.setDiffAppearanceInsertedBaseColor,
    setDiffAppearanceRemovedBaseColor: state.setDiffAppearanceRemovedBaseColor,
    setDiffAppearanceTextHighlightIntensity: state.setDiffAppearanceTextHighlightIntensity,
    setDiffAppearanceLineHighlightIntensity: state.setDiffAppearanceLineHighlightIntensity,
    setDiffAppearanceGutterTintIntensity: state.setDiffAppearanceGutterTintIntensity,
    setDiffAppearanceUnchangedRegionTintIntensity: state.setDiffAppearanceUnchangedRegionTintIntensity,
    setDiffAppearanceHighContrast: state.setDiffAppearanceHighContrast,
    setDiffAppearanceAutoContrastText: state.setDiffAppearanceAutoContrastText,
    font: state.font,
    setFont: state.setFont,
    customFontFamily: state.customFontFamily,
    setCustomFontFamily: state.setCustomFontFamily,
    fontSizePx: state.fontSizePx,
    setFontSizePx: state.setFontSizePx,
    backgroundType: state.backgroundType,
    setBackgroundType: state.setBackgroundType,
    backgroundUrl: state.backgroundUrl,
    setBackgroundUrl: state.setBackgroundUrl,
    backgroundOpacity: state.backgroundOpacity,
    setBackgroundOpacity: state.setBackgroundOpacity,
    backgroundBrightness: state.backgroundBrightness,
    setBackgroundBrightness: state.setBackgroundBrightness,
    backgroundBlur: state.backgroundBlur,
    setBackgroundBlur: state.setBackgroundBlur,
  }), shallow)

  const darkColorStyleOptions = getColorStyleCatalogForTheme('dark')
  const lightColorStyleOptions = getColorStyleCatalogForTheme('light')

  const {
    envVars,
    loadEnvVars: loadEnvVarsFromStore,
  } = useEnvStore((state) => ({
    envVars: state.envVars,
    loadEnvVars: state.loadEnvVars,
  }), shallow)

  const [activeTab, setActiveTab] = useState<TabType>('profile')
  const [activeAppearanceSection, setActiveAppearanceSection] = useState<AppearanceSectionId>('theme')
  const isMobileSettings = useMediaQuery('(max-width: 767px)', {
    defaultValue: typeof window !== 'undefined' ? window.innerWidth <= 767 : false,
  })
  const [mobileSettingsHome, setMobileSettingsHome] = useState<boolean>(() => (
    typeof window !== 'undefined' ? window.innerWidth <= 767 : false
  ))
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [accountLoginOpen, setAccountLoginOpen] = useState(false)
  const [accountActionPendingId, setAccountActionPendingId] = useState<string | null>(null)

  // 통신 방식 상태
  const [communicationModeState, setCommunicationModeState] = useState<CommunicationModeType>(getCommunicationMode())

  // 실행기 Settings 상태
  const [executorConfig, setExecutorConfig] = useState<ExecutorConfig | null>(null)
  const [loadingExecutor, setLoadingExecutor] = useState(false)
  const [savingExecutor, setSavingExecutor] = useState(false)
  const [executorAttachmentSchema, setExecutorAttachmentSchema] = useState<AttachmentSchema | null>(null)
  const [executorDefaults, setExecutorDefaults] = useState<ExecutorDefaults | null>(null)

  const attachmentTextLimitMin = executorAttachmentSchema?.text_limit?.min ?? ATTACHMENT_TEXT_LIMIT_FALLBACK_MIN
  const [runtimeFlags, setRuntimeFlags] = useState<RuntimeFlags | null>(null)
  const [loadingRuntimeFlags, setLoadingRuntimeFlags] = useState(false)
  const [savingRuntimeFlags, setSavingRuntimeFlags] = useState(false)

  // 프로필 상태
  const [profile, setProfile] = useState<ProfileData>({
    full_name: '',
    username: '',
    description: '',
  })
  const [profileMetricsState, setProfileMetricsState] = useState<ProfileMetricsState>({
    status: 'idle',
    data: null,
    error: null,
  })
  const profileImages = useAccountProfileImages(auth.user, async (file) => (await apiClient.uploadIdentityImage(file)).url)

  const profileMetricsLoadedRef = useRef(false)
  const [fontSizeInput, setFontSizeInput] = useState<string>(() => String(fontSizePx))

  // Voice settings 상태
  const [savingVoice, setSavingVoice] = useState(false)
  const executorLoadedRef = useRef(false)
  const runtimeFlagsLoadedRef = useRef(false)
  const voiceLoadedRef = useRef(false)
  const effectiveFontStack = useMemo(
    () => resolveFontStack(font, customFontFamily),
    [font, customFontFamily]
  )
  const activeFontOption = useMemo(
    () => FONT_CATALOG.find((fontOption) => fontOption.id === font) ?? FONT_CATALOG[0],
    [font]
  )
  const typographyPreviewStyle = useMemo(
    () => ({
      fontFamily: effectiveFontStack,
      fontSize: `${fontSizePx}px`,
      letterSpacing: 'var(--font-ui-letter-spacing)',
      lineHeight: 'var(--font-ui-line-height)',
    }),
    [effectiveFontStack, fontSizePx]
  )

  useEffect(() => {
    setFontSizeInput(String(fontSizePx))
  }, [fontSizePx])

  const commitFontSizeInput = useCallback((rawValue: string) => {
    const trimmed = rawValue.trim()
    if (!trimmed) {
      setFontSizeInput(String(fontSizePx))
      return
    }

    const parsed = Number.parseInt(trimmed, 10)
    if (!Number.isFinite(parsed)) {
      setFontSizeInput(String(fontSizePx))
      return
    }

    setFontSizePx(parsed)
  }, [fontSizePx, setFontSizePx])

  const handleFontSizeInputKeyDown = useCallback((event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== 'Enter') return
    commitFontSizeInput(event.currentTarget.value)
    event.currentTarget.blur()
  }, [commitFontSizeInput])

  useEffect(() => {
    if (!isMobileSettings) {
      setMobileSettingsHome(false)
    }
  }, [isMobileSettings])

  // 프로필 Reset
  useEffect(() => {
    if (auth.user) {
      setProfile({
        full_name: readAuthUserString(auth.user, 'full_name'),
        username: readAuthUserString(auth.user, 'username'),
        description: readAuthUserString(auth.user, 'description'),
      })
    }
  }, [auth.user])

  const loadProfileMetrics = useCallback(async (options?: { force?: boolean }) => {
    if (profileMetricsLoadedRef.current && !options?.force) return
    try {
      setProfileMetricsState({ status: 'loading', data: null, error: null })
      const metrics = await fetchProfileDashboardMetrics()
      profileMetricsLoadedRef.current = true
      setProfileMetricsState({ status: 'ready', data: metrics, error: null })
    } catch (err) {
      console.warn('Profile metrics unavailable; hiding optional profile activity panel.', err)
      profileMetricsLoadedRef.current = true
      setProfileMetricsState({ status: 'idle', data: null, error: null })
    }
  }, [])

  useEffect(() => {
    if (activeTab === 'profile' && auth.isAuthenticated) {
      void loadProfileMetrics()
    }
  }, [activeTab, auth.isAuthenticated, loadProfileMetrics])

  const openAdvancedEnvFromProviders = useCallback(() => {
    setActiveTab('env')
    if (isMobileSettings) {
      setMobileSettingsHome(false)
    }
  }, [isMobileSettings])

  const refreshEnvVarsAfterProviderChange = useCallback(async () => {
    await loadEnvVarsFromStore(true)
  }, [loadEnvVarsFromStore])
  // 실행기 Settings 로드
  const loadExecutorConfig = useCallback(async (options?: { force?: boolean }) => {
    if (executorLoadedRef.current && !options?.force) return
    try {
      setLoadingExecutor(true)
      const config = await apiClient.getExecutorConfig()
      setExecutorConfig(config as ExecutorConfig)
      executorLoadedRef.current = true
    } catch (err) {
      console.error('Failed to load executor config:', err)
      setError(t('userSettings.messages.executorConfigLoadFailed'))
    } finally {
      setLoadingExecutor(false)
    }
  }, [t])

  const loadExecutorAttachmentSchema = useCallback(async () => {
    try {
      const schema = await apiClient.getExecutorAttachmentSchema()
      setExecutorAttachmentSchema(schema)
    } catch (err) {
      console.error('Failed to load executor attachment schema:', err)
      setExecutorAttachmentSchema(null)
    }
  }, [])

  const loadExecutorDefaults = useCallback(async () => {
    try {
      const defaults = await apiClient.getExecutorDefaults()
      setExecutorDefaults(defaults)
    } catch (err) {
      console.error('Failed to load executor defaults:', err)
      setExecutorDefaults(null)
    }
  }, [])

  const loadRuntimeFlags = useCallback(async (options?: { force?: boolean }) => {
    if (runtimeFlagsLoadedRef.current && !options?.force) return
    try {
      setLoadingRuntimeFlags(true)
      const flags = await apiClient.getRuntimeFlags()
      setRuntimeFlags(flags as RuntimeFlags)
      runtimeFlagsLoadedRef.current = true
    } catch (err) {
      console.error('Failed to load runtime flags:', err)
      setError(t('userSettings.messages.runtimeFlagsLoadFailed'))
    } finally {
      setLoadingRuntimeFlags(false)
    }
  }, [t])

  useEffect(() => {
    if (activeTab === 'executor') {
      loadExecutorConfig()
      loadExecutorDefaults()
      loadExecutorAttachmentSchema()
      loadRuntimeFlags()
    }
  }, [activeTab, loadExecutorConfig, loadExecutorDefaults, loadExecutorAttachmentSchema, loadRuntimeFlags])

  const handleToggleLocalUnrestrictedSandbox = useCallback(async () => {
    if (!runtimeFlags) return
    try {
      setSavingRuntimeFlags(true)
      setError(null)
      setSuccess(null)
      const nextValue = !runtimeFlags.local_unrestricted_sandbox
      const updated = await apiClient.updateRuntimeFlags({ local_unrestricted_sandbox: nextValue })
      setRuntimeFlags(updated as RuntimeFlags)
      setSuccess(
        nextValue
          ? t('userSettings.messages.localUnrestrictedEnabled')
          : t('userSettings.messages.localUnrestrictedDisabled')
      )
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('Failed to update runtime flags:', err)
      setError(t('userSettings.messages.localUnrestrictedToggleFailed'))
    } finally {
      setSavingRuntimeFlags(false)
    }
  }, [runtimeFlags, setError, setSuccess, t])

  const handleSaveVoiceSettings = async () => {
    try {
      setSavingVoice(true)
      setError(null)
      setSuccess(null)

      let currentConfig = executorConfig
      if (!currentConfig) {
        currentConfig = await apiClient.getExecutorConfig() as ExecutorConfig
      }

      const updatedConfig = await apiClient.updateExecutorConfig({
        ...currentConfig,
        custom_settings: {
          ...currentConfig.custom_settings,
          voice: voiceSettings
        }
      } as any)

      setExecutorConfig(updatedConfig as ExecutorConfig)
      setSuccess(t('userSettings.messages.voiceSettingsSavedOnServer'))
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('Failed to save voice settings:', err)
      setError(t('userSettings.messages.voiceSettingsSaveFailed'))
    } finally {
      setSavingVoice(false)
    }
  }

  const currentSttProvider = useMemo(() => {
    return sttProviders.find((provider) => provider.id === voiceSettings.sttProvider) || sttProviders[0] || null
  }, [sttProviders, voiceSettings.sttProvider])

  const currentTtsProvider = useMemo(() => {
    return ttsProviders.find((provider) => provider.id === voiceSettings.ttsProvider) || ttsProviders[0] || null
  }, [ttsProviders, voiceSettings.ttsProvider])

  const currentSttModels = useMemo(() => currentSttProvider?.models || [], [currentSttProvider])
  const currentTtsModels = useMemo(() => currentTtsProvider?.models || [], [currentTtsProvider])

  const currentTtsVoices = useMemo(() => {
    return filterTtsVoiceGroupsForModel(currentTtsProvider?.voices, {
      presetId: voiceSettings.ttsPreset,
      model: voiceSettings.ttsModel,
    })
  }, [currentTtsProvider, voiceSettings.ttsPreset, voiceSettings.ttsModel])

  const currentSttApiKeyEnv = useMemo(() => {
    const matchedPreset = currentSttProvider?.presets.find((preset) => preset.id === voiceSettings.sttPreset)
    return matchedPreset?.apiKeyEnv || currentSttProvider?.presets[0]?.apiKeyEnv || ''
  }, [currentSttProvider, voiceSettings.sttPreset])

  const currentTtsApiKeyEnv = useMemo(() => {
    const matchedPreset = currentTtsProvider?.presets.find((preset) => preset.id === voiceSettings.ttsPreset)
    return matchedPreset?.apiKeyEnv || currentTtsProvider?.presets[0]?.apiKeyEnv || ''
  }, [currentTtsProvider, voiceSettings.ttsPreset])

  const handleSyncVoiceApiKeyEnv = useCallback(async (
    params: { apiKeyEnv: string; apiKey: string; channel: 'stt' | 'tts' }
  ) => {
    const envName = String(params.apiKeyEnv || '').trim()
    const apiKey = String(params.apiKey || '').trim()

    if (!envName) {
      setError(t('userSettings.messages.voiceApiKeyEnvMissing'))
      return
    }
    if (!apiKey) {
      setError(t('userSettings.messages.voiceApiKeyEmpty'))
      return
    }

    try {
      const result = await syncVoiceApiKeyToUserEnv({
        apiKeyEnv: envName,
        apiKey,
        labelPrefix: params.channel === 'stt' ? 'Voice STT' : 'Voice TTS',
      })
      if (!result.synced) {
        setError(t('userSettings.messages.voiceApiKeySyncFailed', { env: envName }))
        return
      }
      setSuccess(t('userSettings.messages.voiceApiKeySyncedToEnv', { env: envName }))
      setTimeout(() => setSuccess(null), 2000)
    } catch (err) {
      console.error('Failed to sync voice API key to env:', err)
      setError(t('userSettings.messages.voiceApiKeySyncFailed', { env: envName }))
    }
  }, [t])

  // 음성 프로바이더 로드
  const loadVoiceProviders = useCallback(async (options?: { force?: boolean }) => {
    if (voiceLoadedRef.current && !options?.force) return
    try {
      // Ensure executorConfig is loaded to sync settings
      let currentExecutorConfig = executorConfig
      if (!currentExecutorConfig) {
        currentExecutorConfig = await apiClient.getExecutorConfig() as ExecutorConfig
        setExecutorConfig(currentExecutorConfig)
      }

      // Sync store with server config if available
      const serverVoiceSettings = currentExecutorConfig?.custom_settings?.voice
      if (serverVoiceSettings && typeof serverVoiceSettings === 'object') {
        syncFromConfig(serverVoiceSettings as unknown as VoiceSettingsState)
      }
      if (options?.force || !voiceProvidersLoaded) {
        await fetchVoiceProviders()
      }
      voiceLoadedRef.current = true
    } catch (err) {
      console.error('Failed to load voice providers:', err)
    }
  }, [executorConfig, fetchVoiceProviders, syncFromConfig, voiceProvidersLoaded])

  useEffect(() => {
    if (activeTab === 'voice') {
      loadVoiceProviders()
    }
  }, [activeTab, loadVoiceProviders])

  // STT 프로바이더 변경 시 스키마 로드
  const handleSttProviderChange = (provider: string) => {
    const selectedProvider = sttProviders.find((item) => item.id === provider)
    if (!selectedProvider) {
      setVoiceSettings({ sttProvider: provider })
      return
    }

    const firstPreset = selectedProvider.presets[0]
    if (firstPreset) {
      applySttPreset(firstPreset.id)
      return
    }

    setVoiceSettings({
      sttProvider: provider,
      sttModel: selectedProvider.models[0]?.id || '',
    })
  }

  // TTS 프로바이더 변경 시 스키마 로드
  const handleTtsProviderChange = (provider: string) => {
    const selectedProvider = ttsProviders.find((item) => item.id === provider)
    if (!selectedProvider) {
      setVoiceSettings({ ttsProvider: provider })
      return
    }

    const firstPreset = selectedProvider.presets[0]
    if (firstPreset) {
      applyTtsPreset(firstPreset.id)
      return
    }

    const firstVoiceGroup = Object.values(selectedProvider.voices || {})[0]
    setVoiceSettings({
      ttsProvider: provider,
      ttsModel: selectedProvider.models[0]?.id || '',
      ttsVoice: Array.isArray(firstVoiceGroup) && firstVoiceGroup[0] ? firstVoiceGroup[0].id : '',
    })
  }

  const isElevenLabsTtsProvider = String(voiceSettings.ttsProvider || '').toLowerCase().includes('elevenlabs')
  const isOpenAITtsPreset = String(voiceSettings.ttsPreset || '').toLowerCase() === 'openai'
  const allowsManualTtsVoiceEntry = isElevenLabsTtsProvider || isOpenAITtsPreset

  const hasCurrentTtsVoiceOption = Boolean(
    voiceSettings.ttsVoice &&
    Object.values(currentTtsVoices).some((voices) => (
      Array.isArray(voices) && voices.some((voice) => voice.id === voiceSettings.ttsVoice)
    ))
  )

  const currentSttModelName = useMemo(() => {
    return currentSttModels.find((model) => model.id === voiceSettings.sttModel)?.name || voiceSettings.sttModel || t('userSettings.voice.presetValue')
  }, [currentSttModels, t, voiceSettings.sttModel])

  const currentTtsModelName = useMemo(() => {
    return currentTtsModels.find((model) => model.id === voiceSettings.ttsModel)?.name || voiceSettings.ttsModel || t('userSettings.voice.presetValue')
  }, [currentTtsModels, t, voiceSettings.ttsModel])

  const currentTtsVoiceLabel = useMemo(() => {
    if (!voiceSettings.ttsVoice) return t('userSettings.voice.presetValue')
    for (const voices of Object.values(currentTtsVoices)) {
      if (!Array.isArray(voices)) continue
      const match = voices.find((voice) => voice.id === voiceSettings.ttsVoice)
      if (match) return match.name
    }
    return voiceSettings.ttsVoice
  }, [currentTtsVoices, t, voiceSettings.ttsVoice])

  // 실행기 Settings Save
  const handleSaveExecutorConfig = async () => {
    if (!executorConfig) return

    try {
      setSavingExecutor(true)
      setError(null)
      setSuccess(null)

      // 업데이트할 필드만 추출 (config_id, user_id, created_at, updated_at 제외)
      const updatePayload = {
        max_iterations: executorConfig.max_iterations,
        max_recursive_iterations: executorConfig.max_recursive_iterations,
        max_self_invokes: executorConfig.max_self_invokes,
        max_message_preview_length: executorConfig.max_message_preview_length,
        max_log_summary_length: executorConfig.max_log_summary_length,
        max_tool_result_length: executorConfig.max_tool_result_length,
        tool_execution_timeout: executorConfig.tool_execution_timeout,
        llm_request_timeout: executorConfig.llm_request_timeout,
        streaming_chunk_size: executorConfig.streaming_chunk_size,
        streaming_enabled: executorConfig.streaming_enabled,
        debug_messages: executorConfig.debug_messages,
        debug_tool_calls: executorConfig.debug_tool_calls,
        debug_execution_logs: executorConfig.debug_execution_logs,
        persist_attachments: executorConfig.persist_attachments,
        save_parsed_to_history: executorConfig.save_parsed_to_history,
        // The generic endpoint deep-merges these namespaces. Never replay
        // authorization, planning, workspace or other settings owned elsewhere.
        custom_settings: Object.fromEntries(
          ['parser_settings', 'attachment_parsing', 'long_input_externalization']
            .filter((key) => Object.prototype.hasOwnProperty.call(executorConfig.custom_settings ?? {}, key))
            .map((key) => [key, executorConfig.custom_settings![key]])
        ),
      }

      const updatedConfig = await apiClient.updateExecutorConfig(updatePayload as ExecutorConfig)
      // 응답으로 상태 업데이트 (백엔드가 값을 클램프/정규화할 수 있으므로, 가능하면 즉시 재조회로 동기화)
      setExecutorConfig(updatedConfig as ExecutorConfig)
      try {
        const fresh = await apiClient.getExecutorConfig()
        setExecutorConfig(fresh as ExecutorConfig)
      } catch {
        // ignore
      }
      setSuccess(t('userSettings.messages.executorConfigSaved'))
    } catch (err) {
      console.error('Failed to save executor config:', err)
      const apiError = err as ApiError
      const detail = apiError.response?.data?.detail
      // 유효성 검증 에러 상세 표시
      if (Array.isArray(detail)) {
        const messages = detail.map((d: ValidationErrorDetail) => `${d.loc?.join('.')}: ${d.msg}`).join(', ')
        setError(t('userSettings.messages.executorConfigValidationFailed', { messages }))
      } else {
        setError(normalizeApiErrorMessage(err, t('userSettings.messages.executorConfigSaveFailed')))
      }
    } finally {
      setSavingExecutor(false)
    }
  }

  // 실행기 Settings Reset
  const handleResetExecutorConfig = async () => {
    if (!confirm(t('userSettings.messages.executorConfigResetConfirm'))) return

    try {
      setSavingExecutor(true)
      setError(null)

      const resetConfig = await apiClient.resetExecutorConfig()
      setExecutorConfig(resetConfig as ExecutorConfig)
      setSuccess(t('userSettings.messages.executorConfigResetSuccess'))
    } catch (err) {
      console.error('Failed to reset executor config:', err)
      setError(normalizeApiErrorMessage(err, t('userSettings.messages.executorConfigResetFailed')))
    } finally {
      setSavingExecutor(false)
    }
  }

  // 실행기 Settings 필드 업데이트
  const updateExecutorField = <K extends keyof ExecutorConfig>(field: K, value: ExecutorConfig[K]) => {
    setExecutorConfig((prev) => prev ? { ...prev, [field]: value } : null)
  }

  const updateExecutorParserSetting = (key: string, value: boolean) => {
    setExecutorConfig((prev) => {
      if (!prev) return prev
      const prevCustom = (prev.custom_settings || {}) as Record<string, unknown>
      const prevParser = (prevCustom.parser_settings || {}) as Record<string, boolean>
      return {
        ...prev,
        custom_settings: {
          ...prevCustom,
          parser_settings: {
            ...prevParser,
            [key]: value,
          },
        },
      }
    })
  }

  const updateExecutorAttachmentMaxChars = (value: number | null) => {
    setExecutorConfig((prev) => {
      if (!prev) return prev
      const prevCustom = (prev.custom_settings || {}) as Record<string, unknown>
      const attachmentParsingRaw = prevCustom.attachment_parsing
      const prevAttachmentParsing = (
        attachmentParsingRaw &&
        typeof attachmentParsingRaw === 'object' &&
        !Array.isArray(attachmentParsingRaw)
      )
        ? (attachmentParsingRaw as Record<string, unknown>)
        : {}

      const nextAttachmentParsing: Record<string, unknown> = { ...prevAttachmentParsing }
      if (typeof value === 'number' && Number.isFinite(value)) {
        const normalized = Math.floor(value)
        if (normalized >= attachmentTextLimitMin) {
          nextAttachmentParsing.max_chars = normalized
        } else {
          delete nextAttachmentParsing.max_chars
        }
      } else {
        delete nextAttachmentParsing.max_chars
      }

      const nextCustom: Record<string, unknown> = { ...prevCustom }
      if (Object.keys(nextAttachmentParsing).length > 0) {
        nextCustom.attachment_parsing = nextAttachmentParsing
      } else {
        delete nextCustom.attachment_parsing
      }

      return {
        ...prev,
        custom_settings: nextCustom,
      }
    })
  }

  const updateLongInputExternalizationSetting = (
    field: LongInputExternalizationEditableField,
    value: boolean | number | null,
  ) => {
    const schema = executorDefaults?.custom_settings_schema?.long_input_externalization
    if (!schema) return
    setExecutorConfig((prev) => (
      prev ? applyLongInputExternalizationSetting(prev, schema, field, value) : prev
    ))
  }

  // 프로필 Save
  const handleSaveProfile = async () => {
    if (!auth.user || loading || profileImages.uploading) return
    try {
      setLoading(true)
      setError(null)
      setSuccess(null)

      const imageUpdate = profileImages.imageUpdate
      const updated = await apiClient.updateCurrentUser({ ...profile, ...imageUpdate })
      const latestAuth = useStore.getState().auth
      if (latestAuth.user !== auth.user || latestAuth.token !== auth.token) return
      if (imageUpdate && !confirmsAccountProfileImages(updated, imageUpdate)) {
        setError(t('userSettings.profile.gallery.unconfirmedSave'))
        return
      }
      setAuth({ user: updated as unknown as Record<string, unknown> })
      setSuccess(t('userSettings.messages.profileSaved'))
    } catch (err) {
      console.error('Failed to save profile:', err)
      setError(normalizeApiErrorMessage(err, t('userSettings.messages.profileSaveFailed')))
    } finally {
      setLoading(false)
    }
  }

  const overlayDismiss = useOverlayDismissGuard(closeUserSettings)
  const activeTabItem = useMemo(
    () => USER_SETTINGS_TAB_ITEMS.find((tab) => tab.id === activeTab) ?? USER_SETTINGS_TAB_ITEMS[0],
    [activeTab]
  )
  const userDisplayName = profile.full_name || readAuthUserString(auth.user, 'full_name') || readAuthUserString(auth.user, 'username') || t('userSettings.mobile.fallbackName')
  const userEmail = readAuthUserString(auth.user, 'email')
  const userHandle = profile.username || readAuthUserString(auth.user, 'username')
  const currentThemeLabel = themePreference === 'system'
    ? t('userSettings.appearance.theme.systemActive', {
        theme: t(theme === 'light' ? 'theme.light' : 'theme.dark'),
      })
    : t(themePreference === 'light' ? 'theme.light' : 'theme.dark')
  const mobileCardSubtitles = useMemo<Record<TabType, string>>(() => ({
    profile: userEmail || t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.profile),
    providers: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.providers),
    auxiliary: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.auxiliary),
    connectors: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.connectors),
    env: envVars.length > 0
      ? t('userSettings.mobile.cards.envSubtitleCount', { count: envVars.length })
      : t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.env),
    vault: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.vault),
    executor: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.executor),
    voice: voiceSettings.ttsProvider || voiceSettings.sttProvider || t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.voice),
    segments: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.segments),
    appearance: `${currentThemeLabel} · ${getLocaleLabel(locale)}`,
    display: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.display),
    performance: t(MOBILE_SETTINGS_CARD_SUBTITLE_KEYS.performance),
  }), [currentThemeLabel, envVars.length, getLocaleLabel, locale, t, userEmail, voiceSettings.sttProvider, voiceSettings.ttsProvider])
  const userMetaLine = useMemo(() => {
    const parts = [userHandle ? `@${userHandle}` : null, userEmail || null].filter(Boolean)
    return parts.join(' · ')
  }, [userEmail, userHandle])

  const profileMetricsProjection = useMemo(
    () => buildProfileMetricsProjection(
      profileMetricsState.status === 'ready' ? profileMetricsState.data : null,
      t
    ),
    [profileMetricsState, t]
  )
  const handleOpenMobileTab = useCallback((tabId: TabType) => {
    setActiveTab(tabId)
    setMobileSettingsHome(false)
  }, [])

  useEffect(() => {
    if (!userSettingsInitialTab) return
    setActiveTab(userSettingsInitialTab)
    setMobileSettingsHome(false)
    clearUserSettingsInitialTab()
  }, [clearUserSettingsInitialTab, userSettingsInitialTab])
  const handleMobileBack = useCallback(() => {
    if (mobileSettingsHome) {
      closeUserSettings()
      return
    }
    setActiveTab('profile')
    setMobileSettingsHome(true)
  }, [closeUserSettings, mobileSettingsHome])
  const handleOpenAccountLogin = useCallback(() => {
    setError(null)
    setSuccess(null)
    setAccountLoginOpen(true)
  }, [])
  const handleCloseAccountLogin = useCallback(() => {
    setAccountLoginOpen(false)
  }, [])
  const handleAccountLoginSuccess = useCallback(() => {
    setAccountLoginOpen(false)
    closeUserSettings()
    window.location.reload()
  }, [closeUserSettings])
  const handleActivateStoredAccount = useCallback((accountId: string) => {
    setError(null)
    setSuccess(null)

    if (auth.isAuthenticated && activeAuthAccountId === accountId) {
      closeUserSettings()
      return
    }

    setAccountActionPendingId(accountId)
    const activated = activateAuthAccount(accountId)
    if (!activated) {
      setAccountActionPendingId(null)
      setError(t('userSettings.accounts.messages.activateFailed'))
      return
    }

    closeUserSettings()
    window.location.reload()
  }, [activateAuthAccount, activeAuthAccountId, auth.isAuthenticated, closeUserSettings, t])
  const handleRemoveStoredAccount = useCallback((accountId: string) => {
    setError(null)
    setSuccess(null)
    setAccountActionPendingId(accountId)

    const removingActiveAccount = activeAuthAccountId === accountId
    const removed = removeAuthAccount(accountId)
    setAccountActionPendingId(null)

    if (!removed) {
      setError(t('userSettings.accounts.messages.removeFailed'))
      return
    }

    setSuccess(
      removingActiveAccount
        ? t('userSettings.accounts.messages.loggedOutCurrent')
        : t('userSettings.accounts.messages.removed')
    )

    if (removingActiveAccount) {
      closeUserSettings()
    }
  }, [activeAuthAccountId, closeUserSettings, removeAuthAccount, t])
  const renderAccountSection = useCallback((layout: 'mobile' | 'desktop'): ReactNode => {
    const isMobile = layout === 'mobile'
    // Desktop follows reference ②: an unboxed section whose rows are hairline-separated
    // label/control pairs. `bg-ide-bg-secondary` is not a defined token (the scale is
    // bg/sidebar/panel/elevated/surface), so the old class painted nothing anyway —
    // the box was border-only, which is exactly the "everything in a box" look.
    const sectionClassName = isMobile
      ? 'rounded-[30px] border border-ide-border/70 bg-ide-bg-secondary/20 p-4'
      : 'min-w-0'

    return (
      <section className={sectionClassName}>
        <div className={clsx('flex gap-3', isMobile ? 'flex-col' : 'items-baseline justify-between')}>
          <div className="min-w-0 flex-1">
            {isMobile ? (
              <p className="text-[11px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                {t('userSettings.accounts.eyebrow')}
              </p>
            ) : null}
            <h3 className={clsx('font-semibold text-ide-text', isMobile ? 'mt-1.5 text-[19px]' : 'text-[15px]')}>
              {t('userSettings.accounts.title')}
            </h3>
            <p className={clsx(isMobile ? 'mt-1 text-[13px]' : 'mt-1 text-[12px] text-ide-muted')}>
              {t('userSettings.accounts.subtitle')}
            </p>
          </div>
          <button
            type="button"
            onClick={handleOpenAccountLogin}
            className="btn-secondary"
          >
            <Plus size={16} />
            {t('userSettings.accounts.addAccount')}
          </button>
        </div>

        <div className={clsx(isMobile ? 'mt-4 space-y-3' : 'mt-3')}>
          {authAccounts.length > 0 ? (
            authAccounts.map((account) => {
              const isActive = auth.isAuthenticated && activeAuthAccountId === account.account_id
              const isPending = accountActionPendingId === account.account_id
              const displayName = getAuthAccountDisplayName(account)
              const imageUrl = toRenderableProfileImageUrl(account.profile_image_url)

              return (
                <div
                  key={account.account_id}
                  className={clsx(
                    'flex gap-3',
                    isMobile
                      ? 'flex-col rounded-[22px] border border-ide-border/70 bg-ide-bg px-3 py-3'
                      : 'items-center justify-between border-t border-[var(--settings-hairline)] py-3'
                  )}
                >
                  <div className="flex min-w-0 items-center gap-3">
                    {imageUrl ? (
                      <img
                        src={imageUrl}
                        alt=""
                        className={clsx('h-11 w-11 rounded-full object-cover', isMobile && 'border border-ide-border/70')}
                      />
                    ) : (
                      <div className={clsx('flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-sm font-semibold text-ide-text', isMobile && 'border border-ide-border/70')}>
                        {getAuthAccountInitials(account)}
                      </div>
                    )}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-semibold text-ide-text">{displayName}</p>
                      <p className="mt-1 truncate text-xs">{account.email}</p>
                    </div>
                  </div>

                  <div className={clsx('flex flex-wrap items-center gap-2', isMobile && 'justify-end')}>
                    {isActive ? (
                      <span className="inline-flex items-center rounded-full px-2.5 py-1 text-[11px] font-medium text-ide-accent">
                        {t('userSettings.accounts.currentBadge')}
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleActivateStoredAccount(account.account_id)}
                        disabled={Boolean(accountActionPendingId)}
                        className="btn-secondary"
                      >
                        {isPending ? <Loader2 size={14} className="animate-spin" /> : null}
                        {t('userSettings.accounts.switchAction')}
                      </button>
                    )}

                    <button
                      type="button"
                      onClick={() => handleRemoveStoredAccount(account.account_id)}
                      disabled={Boolean(accountActionPendingId)}
                      className={clsx(
                        'inline-flex items-center gap-2 text-[12px] font-medium transition',
                        isMobile ? 'rounded-full border px-3 py-2' : 'px-1 py-1',
                        isActive
                          ? 'text-ide-error'
                          : isMobile
                            ? 'border-ide-border/70 text-ide-text'
                            : 'text-ide-muted hover:text-ide-text'
                      )}
                    >
                      {isPending ? <Loader2 size={14} className="animate-spin" /> : null}
                      {isActive ? t('app.header.logout') : t('common.delete')}
                    </button>
                  </div>
                </div>
              )
            })
          ) : (
            <div className={clsx(
              'text-sm',
              isMobile
                ? 'rounded-[22px] border border-dashed border-ide-border/70 bg-ide-bg px-4 py-4'
                : 'border-t border-[var(--settings-hairline)] py-3 text-ide-muted'
            )}>
              {t('userSettings.accounts.empty')}
            </div>
          )}
        </div>
      </section>
    )
  }, [accountActionPendingId, activeAuthAccountId, auth.isAuthenticated, authAccounts, handleActivateStoredAccount, handleOpenAccountLogin, handleRemoveStoredAccount, t])
  const mobileDetailSectionClassName = isMobileSettings ? 'rounded-[26px] border border-ide-border/70 bg-ide-bg-secondary/20 p-4' : ''
  const compactMobileOptionGridClassName = isMobileSettings ? 'grid grid-cols-2 gap-3' : 'grid grid-cols-2 gap-4'
  const stackedMobileOptionGridClassName = isMobileSettings ? 'grid grid-cols-1 gap-3' : 'grid grid-cols-2 gap-4'

  return (
    <div
      className={clsx(
        'fixed inset-0 z-50 flex',
        isMobileSettings ? 'items-stretch justify-center p-0' : 'items-center justify-center p-4'
      )}
      onPointerDownCapture={overlayDismiss.onRootPointerDownCapture}
    >
      {/* 백드롭 */}
      <div
        className="modal-backdrop-heavy"
        onPointerDown={overlayDismiss.onOverlayPointerDown}
        onClick={overlayDismiss.onOverlayClick}
      />

      {/* 모달 */}
      <div
        className={clsx(
          'modal-surface-solid user-settings-modal relative flex w-full flex-col overflow-hidden',
          isMobileSettings
            ? 'user-settings-modal--mobile h-[100dvh] max-w-none rounded-none border-0'
            : 'user-settings-modal--desktop h-[min(860px,90vh)] max-w-[min(1180px,94vw)] rounded-2xl'
        )}
      >
        {isMobileSettings ? (
          <div className="border-b border-ide-border/60 bg-ide-bg px-4 pb-3 pt-[calc(env(safe-area-inset-top)+0.75rem)]">
            {mobileSettingsHome ? (
              <div className="flex items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <div className="settings-brand-mark flex h-10 w-10 items-center justify-center rounded-2xl border">
                    <KaitMark className="h-[23px] w-[23px] text-ide-accent" decorative />
                  </div>
                  <div>
                    <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">KAIT Studio</p>
                    <p className="mt-0.5 text-[13px]">{t('userSettings.mobile.runtimeSettingsSubtitle')}</p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={closeUserSettings}
                  className="flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/70 text-ide-text transition-colors"
                  aria-label={t('common.close')}
                >
                  <X size={18} />
                </button>
              </div>
            ) : (
              <>
                <div className="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    onClick={handleMobileBack}
                    className="flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/70 text-ide-text transition-colors"
                    aria-label={t('mobilePublic.back')}
                  >
                    <ArrowLeft size={24} />
                  </button>
                  <button
                    type="button"
                    onClick={closeUserSettings}
                    className="flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/70 text-ide-text transition-colors"
                    aria-label={t('common.close')}
                  >
                    <X size={18} />
                  </button>
                </div>
                <div className="mt-4 px-1">
                  <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                    {t('userSettings.mobile.detailEyebrow')}
                  </p>
                  <h2 className="mt-2.5 text-[24px] font-semibold leading-tight text-ide-text">
                    {t(activeTabItem.titleKey)}
                  </h2>
                  <p className="mt-1 text-[13px]">
                    {activeTab === 'auxiliary' ? t('settings.auxiliary.description') : t('userSettings.mobile.detailSubtitle')}
                  </p>
                </div>
              </>
            )}
          </div>
        ) : (
          <header className="user-settings-modal__topbar">
            <h2 className="user-settings-modal__topbar-title">{t('userSettings.frameTitle')}</h2>
            <button
              type="button"
              onClick={closeUserSettings}
              className="btn-icon user-settings-modal__close"
              aria-label={t('common.close')}
            >
              <X size={20} />
            </button>
          </header>
        )}

        <div className={clsx(
          'user-settings-modal__body min-h-0 flex-1 overflow-hidden',
          isMobileSettings ? 'modal-surface-fill-solid flex flex-col' : 'flex'
        )}>
          {!isMobileSettings ? (
            <UserSettingsDesktopSidebar
              activeTab={activeTab}
              email={readAuthUserString(auth.user, 'email')}
              onSelectTab={setActiveTab}
            />
          ) : null}

          <div className={clsx(
            isMobileSettings ? 'contents' : 'user-settings-modal__main flex min-w-0 flex-1 flex-col overflow-clip'
          )}>
          {/* 알림 메시지 */}
          {(error || success) && (
            <div className={clsx(
              isMobileSettings ? 'mx-4 mt-3' : 'mx-6 mt-4',
              'flex items-center gap-2 rounded-lg border px-3 py-2.5',
              error
                ? 'text-ide-error'
                : 'text-ide-success'
            )}>
              {error ? <AlertCircle size={16} /> : <Check size={16} />}
              <span className="text-sm">
                {toUiMessage(error || success)}
              </span>
            </div>
          )}

          {/* 컨텐츠 */}
          <div className={clsx(
            'user-settings-modal__content flex-1 min-h-0 overflow-y-auto overflow-x-hidden',
            isMobileSettings
              ? 'px-4 pb-[calc(env(safe-area-inset-bottom)+1.5rem)] pt-4'
              : 'px-7 pb-7 pt-5 xl:px-8'
          )} data-settings-page={activeTab}>
          <Suspense fallback={<SettingsSectionFallback />}>
          {activeTab === 'profile' ? (
            <ProfileSettingsSection
              profileImages={profileImages}
              profile={profile}
              setProfile={setProfile}
              isMobileSettings={isMobileSettings}
              mobileSettingsHome={mobileSettingsHome}
              userEmail={userEmail}
              userDisplayName={userDisplayName}
              userMetaLine={userMetaLine}
              mobileCardSubtitles={mobileCardSubtitles}
              loading={loading}
              profileMetricsState={profileMetricsState}
              profileMetricsProjection={profileMetricsProjection}
              renderAccountSection={renderAccountSection}
              onOpenMobileTab={handleOpenMobileTab}
              onOpenAccountLogin={handleOpenAccountLogin}
              onSaveProfile={handleSaveProfile}
            />
          ) : activeTab === 'providers' ? (
            <>
              <ProvidersSettingsSection
                onOpenAdvancedEnv={openAdvancedEnvFromProviders}
                onEnvChanged={refreshEnvVarsAfterProviderChange}
                inSignup={inSignup || userSettingsInSignup}
              />
              {/* The reference puts its one trailing link at the END of the list
                  (01-plugins.png: "플러그인 탐색" below the last row), never above
                  the search field. An underlined link sitting alone at the top
                  of the page read as the page title. */}
              {!(inSignup || userSettingsInSignup) && (
                <a className="mt-6 inline-block text-sm underline underline-offset-4" href="?onboarding=1">
                  {t('signupOnboarding.reopen')}
                </a>
              )}
            </>
          ) : activeTab === 'auxiliary' ? (
            <AuxiliarySettingsSection key={activeAuthAccountId ?? readAuthUserString(auth.user, 'user_id')} mobile={isMobileSettings} />
          ) : activeTab === 'connectors' ? (
            <ConnectorsSettingsSection />
          ) : activeTab === 'env' ? (
            <EnvSettingsSection
              setError={setError}
              setSuccess={setSuccess}
              normalizeApiErrorMessage={normalizeApiErrorMessage}
            />
          ) : activeTab === 'vault' ? (
            <VaultSettingsSection />
          ) : activeTab === 'executor' ? (
            <ExecutorSettingsSection
              loadingExecutor={loadingExecutor}
              executorConfig={executorConfig}
              loadingRuntimeFlags={loadingRuntimeFlags}
              runtimeFlags={runtimeFlags}
              savingRuntimeFlags={savingRuntimeFlags}
              communicationModeState={communicationModeState}
              executorAttachmentSchema={executorAttachmentSchema}
              executorDefaults={executorDefaults}
              savingExecutor={savingExecutor}
              updateExecutorField={updateExecutorField}
              updateExecutorAttachmentMaxChars={updateExecutorAttachmentMaxChars}
              updateExecutorParserSetting={updateExecutorParserSetting}
              updateLongInputExternalizationSetting={updateLongInputExternalizationSetting}
              onToggleLocalUnrestrictedSandbox={handleToggleLocalUnrestrictedSandbox}
              onSetCommunicationMode={(mode) => {
                setCommunicationMode(mode)
                setCommunicationModeState(mode)
              }}
              onSaveExecutorConfig={handleSaveExecutorConfig}
              onResetExecutorConfig={handleResetExecutorConfig}
            />
          ) : activeTab === 'voice' ? (
            <VoiceSettingsSection
              voiceSettings={voiceSettings}
              setVoiceSettings={setVoiceSettings}
              resetVoiceSettings={resetVoiceSettings}
              sttProviders={sttProviders}
              ttsProviders={ttsProviders}
              voiceProvidersLoading={voiceProvidersLoading}
              currentSttProvider={currentSttProvider}
              currentTtsProvider={currentTtsProvider}
              currentSttModels={currentSttModels}
              currentTtsModels={currentTtsModels}
              currentTtsVoices={currentTtsVoices}
              currentSttApiKeyEnv={currentSttApiKeyEnv}
              currentTtsApiKeyEnv={currentTtsApiKeyEnv}
              currentSttModelName={currentSttModelName}
              currentTtsModelName={currentTtsModelName}
              currentTtsVoiceLabel={currentTtsVoiceLabel}
              hasCurrentTtsVoiceOption={hasCurrentTtsVoiceOption}
              allowsManualTtsVoiceEntry={allowsManualTtsVoiceEntry}
              isElevenLabsTtsProvider={isElevenLabsTtsProvider}
              savingVoice={savingVoice}
              onSttProviderChange={handleSttProviderChange}
              onTtsProviderChange={handleTtsProviderChange}
              onSyncVoiceApiKeyEnv={handleSyncVoiceApiKeyEnv}
              onSaveVoiceSettings={handleSaveVoiceSettings}
              onResetSuccess={(message) => {
                setSuccess(message)
                setTimeout(() => setSuccess(null), 2000)
              }}
            />
          ) : activeTab === 'segments' ? (
            <SegmentTemplateSettings />
          ) : activeTab === 'appearance' ? (
            <AppearanceSettingsSection
              isMobileSettings={isMobileSettings}
              activeAppearanceSection={activeAppearanceSection}
              setActiveAppearanceSection={setActiveAppearanceSection}
              mobileDetailSectionClassName={mobileDetailSectionClassName}
              compactMobileOptionGridClassName={compactMobileOptionGridClassName}
              stackedMobileOptionGridClassName={stackedMobileOptionGridClassName}
              locale={locale}
              setLocale={setLocale}
              locales={locales}
              getLocaleLabel={getLocaleLabel}
              theme={theme}
              themePreference={themePreference}
              setThemePreference={setThemePreference}
              texture={texture}
              setTexture={setTexture}
              effect={effect}
              setEffect={setEffect}
              colorStyleSlots={colorStyleSlots}
              setColorStyleForTheme={setColorStyleForTheme}
              darkColorStyleOptions={darkColorStyleOptions}
              lightColorStyleOptions={lightColorStyleOptions}
              diffAppearance={diffAppearance}
              setDiffAppearanceMode={setDiffAppearanceMode}
              setDiffAppearanceInsertedBaseColor={setDiffAppearanceInsertedBaseColor}
              setDiffAppearanceRemovedBaseColor={setDiffAppearanceRemovedBaseColor}
              setDiffAppearanceTextHighlightIntensity={setDiffAppearanceTextHighlightIntensity}
              setDiffAppearanceLineHighlightIntensity={setDiffAppearanceLineHighlightIntensity}
              setDiffAppearanceGutterTintIntensity={setDiffAppearanceGutterTintIntensity}
              setDiffAppearanceUnchangedRegionTintIntensity={setDiffAppearanceUnchangedRegionTintIntensity}
              setDiffAppearanceHighContrast={setDiffAppearanceHighContrast}
              setDiffAppearanceAutoContrastText={setDiffAppearanceAutoContrastText}
              font={font}
              setFont={setFont}
              customFontFamily={customFontFamily}
              setCustomFontFamily={setCustomFontFamily}
              fontSizePx={fontSizePx}
              setFontSizePx={setFontSizePx}
              fontSizeInput={fontSizeInput}
              setFontSizeInput={setFontSizeInput}
              commitFontSizeInput={commitFontSizeInput}
              handleFontSizeInputKeyDown={handleFontSizeInputKeyDown}
              activeFontOption={activeFontOption}
              typographyPreviewStyle={typographyPreviewStyle}
              effectiveFontStack={effectiveFontStack}
              backgroundType={backgroundType}
              setBackgroundType={setBackgroundType}
              backgroundUrl={backgroundUrl}
              setBackgroundUrl={setBackgroundUrl}
              backgroundOpacity={backgroundOpacity}
              setBackgroundOpacity={setBackgroundOpacity}
              backgroundBrightness={backgroundBrightness}
              setBackgroundBrightness={setBackgroundBrightness}
              backgroundBlur={backgroundBlur}
              setBackgroundBlur={setBackgroundBlur}
              onError={setError}
              onSuccess={setSuccess}
            />
          ) : activeTab === 'display' ? (
            <DisplaySettingsPanel />
          ) : activeTab === 'performance' ? (
            /* 성능 Settings 탭 */
            <PerformanceSettingsPanel />
          ) : null}
          </Suspense>
          </div>
          </div>
        </div>

        {accountLoginOpen ? (
          <div className="absolute inset-0 z-[60] flex items-stretch justify-center backdrop-blur-sm">
            <button
              type="button"
              className="absolute inset-0"
              aria-label={t('common.close')}
              onClick={handleCloseAccountLogin}
            />
            <div className="relative z-[61] h-full w-full">
              <div className="absolute right-4 top-4 z-[62]">
                <button
                  type="button"
                  onClick={handleCloseAccountLogin}
                  className="flex h-10 w-10 items-center justify-center rounded-full border border-ide-border/70 text-ide-text transition-colors"
                  aria-label={t('common.close')}
                >
                  <X size={18} />
                </button>
              </div>
              <LoginPage
                fillParent
                onLoginSuccess={handleAccountLoginSuccess}
              />
            </div>
          </div>
        ) : null}
      </div>
    </div>
  )
}

export default UserSettingsModal
