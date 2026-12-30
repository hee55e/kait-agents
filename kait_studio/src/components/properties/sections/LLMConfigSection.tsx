import clsx from 'clsx'
import { memo, useState, useCallback, useEffect, useRef, useMemo, type ChangeEvent } from 'react'
import { Loader2 } from 'lucide-react'
import PropertyField from '../PropertyField'
import PropertySection from '../PropertySection'
import { DynamicField, ModelBadges, NodeSchemaField, NativeToolsSection, ToolSelector } from '../fields'
import { apiClient } from '../../../api/client'
import ExpressionTemplateEditor from '../../common/expression/ExpressionTemplateEditor'
import RawJsonConfigEditor, { buildRawJsonConfigEditorLabels } from '../../common/RawJsonConfigEditor'
import { DEFAULT_LLM_USER_PROMPT } from '../../../features/expression/catalog'
import { useTranslation } from '../../../locales'
import { resolveModelCompatWarning } from '../../../utils/modelCompatWarnings'
import {
  duplicateOAuthProfileIds,
  formatOAuthProfileLabel,
  formatOAuthProfileOptionLabel,
} from '../../../utils/oauthProfilePresentation'
import ExpandedEditorModal, { ExpandEditorButton } from '../../common/ExpandedEditorModal'
import {
  completeProviderOAuthFlow,
  startProviderOAuthFlow,
  subscribeProviderOAuthDevicePolling,
  subscribeProviderOAuthRefresh,
  useProviderOAuthProfileLoadLifecycle,
  type ProviderOAuthRefreshEvent,
} from '../../../services/providerOAuthFlow'
import {
  applyProviderConfigOptionValue,
  readProviderConfigOptionValue,
  replaceLlmProviderConfig,
} from '../../common/providerConfigOptionStorage'
import CompactionSummaryModelField, {
  type CompactionSummaryBinding,
} from './CompactionSummaryModelField'

/** Provider type */
interface Provider {
  provider: string
  display_name: string
}

/** Supported model */
interface SupportedModel {
  id: string
  display_name?: string
  supports?: string[]
  context_window?: number
}

/** Config option from provider schema */
interface ConfigOption {
  key: string
  type: string
  label: string
  helper?: string
  default?: unknown
  storage_scope?: 'root' | string
  nested_options?: Array<{ key: string }>
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
  [key: string]: unknown
}

interface AuthMethod {
  id: string
  label?: string
  kind?: string
}

interface OAuthProfile {
  display_name?: string | null
  enabled?: boolean
  priority?: number
  status?: string
  reauth_required?: boolean
  error_code?: string | null
  id: string
  label: string
  account_id?: string | null
  provider_email?: string | null
  project_id?: string | null
  expires_at?: number | null
  expired?: boolean
}

/** Native tool from provider schema */
interface NativeTool {
  type?: string
  name?: string
  display_name?: string
  description?: string
  applies_to_models?: string[]
  applies_to_capabilities?: string[]
  compatibility?: {
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

/** Tool categories metadata */
interface ToolCategories {
  native_tools?: {
    display_name?: string
    icon?: string
    description?: string
    exclusive?: boolean
    priority?: number
  }
  [key: string]: unknown
}

/** Provider schema type */
interface ProviderSchema {
  provider?: string
  display_name?: string
  supported_models?: SupportedModel[]
  config_options?: ConfigOption[]
  native_tools?: NativeTool[]
  tool_categories?: ToolCategories
  auth_methods?: AuthMethod[]
  auth_default?: string
  model_verification?: {
    selected_model?: string | null
    matched_model_id?: string | null
    status?: 'verified' | 'unverified' | 'unsupported' | 'unspecified' | string
    verified?: boolean
    warning?: string | null
    warning_i18n_key?: string | null
  }
}

/** Node schema config option */

/** Node schema type */
interface NodeSchema {
  config_options?: ConfigOption[]
}

/** LLM config type */
interface LLMConfig {
  provider?: string
  model?: string
  api_key?: string
  api_key_env?: string
  auth_mode?: string
  oauth_profile_id?: string
  user_prompt?: string
  system_prompt?: string
  tools?: string[]
  allowed_tools?: string[]
  [key: string]: unknown
}

/** Tool type */
interface Tool {
  name: string
  display_name?: string
}

/** Node data type */
interface NodeData {
  nodeType?: string
  processorId?: string
  llm_config?: LLMConfig
  [key: string]: unknown
}

/** Component props */
interface LLMConfigSectionProps {
  nodeId: string
  expanded: boolean
  onToggle: () => void
  localData: NodeData
  handleNestedChange: (parent: string, field: string, value: unknown) => void
  handleReplaceLLMConfig: (nextConfig: Record<string, unknown>) => void
  providers: Provider[]
  providersLoaded: boolean
  providerSchema: ProviderSchema | null
  loadingSchema: boolean
  nodeSchema: NodeSchema | null
  tools: Tool[]
}

/**
 * LLMConfigSection - LLM 노드 Settings 섹션
 *
 * 네이밍 규칙: API 데이터 필드는 snake_case (백엔드와 동일)
 */
function LLMConfigSection({
  nodeId,
  expanded,
  onToggle,
  localData,
  handleNestedChange,
  handleReplaceLLMConfig,
  providers,
  providersLoaded,
  providerSchema,
  loadingSchema,
  nodeSchema,
  tools,
}: LLMConfigSectionProps) {
  const { t } = useTranslation()
  const rawJsonLabels = useMemo(() => buildRawJsonConfigEditorLabels(t), [t])
  // Native tools 섹션 확장 상태
  const [nativeToolsExpanded, setNativeToolsExpanded] = useState(true)
  const [oauthLoading, setOauthLoading] = useState(false)
  const [oauthError, setOauthError] = useState<string | null>(null)
  const [oauthAuthUrl, setOauthAuthUrl] = useState<string | null>(null)
  const [manualOAuthState, setManualOAuthState] = useState<string | null>(null)
  const [manualRedirectUrl, setManualRedirectUrl] = useState('')
  const [oauthProfiles, setOauthProfiles] = useState<OAuthProfile[]>([])
  const [pendingProfileId, setPendingProfileId] = useState<string | null>(null)
  const [useCustomModel, setUseCustomModel] = useState(false)
  const [userPromptExpanded, setUserPromptExpanded] = useState(false)
  const [systemPromptExpanded, setSystemPromptExpanded] = useState(false)
  const [deviceFlow, setDeviceFlow] = useState<{
    state: string
    verification_uri?: string
    verification_uri_complete?: string
    user_code?: string
    interval?: number
    expires_at?: number
  } | null>(null)

  // KAIT provider (§16.7): nested upstream provider/model selection. The
  // upstream provider's manifest drives the model list and the ENTIRE
  // parameter/native-tool surface unchanged — the KAIT provider never
  // flattens upstream parameters. KAIT's own schema keeps owning auth.
  const isKaitProvider = String(localData.llm_config?.provider || '') === 'kait'
  const upstreamProvider = String(localData.llm_config?.upstream_provider || '')
  const upstreamModel = String(localData.llm_config?.upstream_model || '')
  const [upstreamSchema, setUpstreamSchema] = useState<typeof providerSchema>(null)
  const [loadingUpstreamSchema, setLoadingUpstreamSchema] = useState(false)

  useEffect(() => {
    let cancelled = false
    if (!isKaitProvider || !upstreamProvider) {
      setUpstreamSchema(null)
      return
    }
    setLoadingUpstreamSchema(true)
    apiClient
      .getProviderSchema(upstreamProvider, upstreamModel || null, 'api_key')
      .then((schema) => {
        if (!cancelled) setUpstreamSchema(schema as typeof providerSchema)
      })
      .catch(() => {
        if (!cancelled) setUpstreamSchema(null)
      })
      .finally(() => {
        if (!cancelled) setLoadingUpstreamSchema(false)
      })
    return () => {
      cancelled = true
    }
  }, [isKaitProvider, upstreamProvider, upstreamModel])

  // llm_node만 표시
  const isLLMNode = localData.nodeType === 'llm_node' && !localData.processorId

  useEffect(() => {
    if (!isLLMNode) return
    const userPrompt = typeof localData.llm_config?.user_prompt === 'string' ? localData.llm_config.user_prompt.trim() : ''
    if (userPrompt) return
    handleNestedChange('llm_config', 'user_prompt', DEFAULT_LLM_USER_PROMPT)
  }, [isLLMNode, localData.llm_config?.user_prompt, handleNestedChange])

  useEffect(() => {
    if (!isLLMNode) return
    const model = typeof localData.llm_config?.model === 'string' ? localData.llm_config.model.trim() : ''
    const legacyOverride =
      typeof localData.llm_config?.model_override === 'string' ? localData.llm_config.model_override.trim() : ''
    if (model || !legacyOverride) return
    handleNestedChange('llm_config', 'model', legacyOverride)
    handleNestedChange('llm_config', 'model_override', undefined)
  }, [isLLMNode, localData.llm_config?.model, localData.llm_config?.model_override, handleNestedChange])

  const readConfigOptionValue = useCallback((option: ConfigOption) => (
    readProviderConfigOptionValue(localData.llm_config || {}, option)
  ), [localData.llm_config])

  const handleConfigOptionChange = useCallback((option: ConfigOption, value: unknown) => {
    handleReplaceLLMConfig(
      applyProviderConfigOptionValue(localData.llm_config || {}, option, value),
    )
  }, [handleReplaceLLMConfig, localData.llm_config])

  const authMethods = providerSchema?.auth_methods || []
  const authDefault = providerSchema?.auth_default || authMethods[0]?.id
  const authMode = (localData.llm_config?.auth_mode as string) || authDefault || ''
  const isOAuthMode = authMethods.some(
    (method) => (method.kind === 'oauth' || method.kind === 'device_code') && method.id === authMode
  )
  const currentProfileId = localData.llm_config?.oauth_profile_id as string | undefined
  const { loadProfiles: loadOAuthProfiles } = useProviderOAuthProfileLoadLifecycle({
    provider: providerSchema?.provider,
    authMode,
    enabled: isOAuthMode,
    ownerKey: nodeId,
  })

  const resolveProfileId = useCallback((profiles: OAuthProfile[], preferredId?: string | null) => {
    const selectableProfiles = profiles.filter((profile) => profile.enabled !== false && !profile.reauth_required)
    if (!selectableProfiles.length) return null
    if (preferredId && selectableProfiles.some((p) => p.id === preferredId)) {
      return preferredId
    }
    const defaultProfile = selectableProfiles.find((p) => p.id === 'default')
    return defaultProfile?.id || selectableProfiles[0].id
  }, [])

  const applyProfiles = useCallback((profiles: OAuthProfile[], preferredId?: string | null, currentId?: string | null) => {
    setOauthProfiles(profiles)
    const resolvedId = resolveProfileId(profiles, preferredId ?? currentId ?? null)
    if (resolvedId && resolvedId !== currentId) {
      handleNestedChange('llm_config', 'oauth_profile_id', resolvedId)
    }
    if (!resolvedId && currentId) {
      handleNestedChange('llm_config', 'oauth_profile_id', undefined)
    }
  }, [handleNestedChange, resolveProfileId])

  const applyProfilesRef = useRef(applyProfiles)
  useEffect(() => {
    applyProfilesRef.current = applyProfiles
  }, [applyProfiles])

  useEffect(() => {
    if (providerSchema?.provider && authDefault && !localData.llm_config?.auth_mode) {
      handleNestedChange('llm_config', 'auth_mode', authDefault)
    }
  }, [providerSchema?.provider])

  useEffect(() => {
    if (!isOAuthMode) {
      setManualOAuthState(null)
      setManualRedirectUrl('')
      setDeviceFlow(null)
      setOauthLoading(false)
      setOauthAuthUrl(null)
      setOauthProfiles([])
      setPendingProfileId(null)
      setOauthError(null)
    }
  }, [isOAuthMode])

  useEffect(() => {
    setUseCustomModel(false)
  }, [localData.llm_config?.provider])

  useEffect(() => {
    const schemaForModel = isKaitProvider ? upstreamSchema : providerSchema
    if (!schemaForModel?.supported_models || schemaForModel.supported_models.length === 0) {
      return
    }
    const selected = (isKaitProvider ? upstreamModel : localData.llm_config?.model || '').trim()
    if (!selected) {
      return
    }
    const modelExists = schemaForModel.supported_models.some((modelInfo) => modelInfo.id === selected)
    setUseCustomModel(!modelExists)
  }, [localData.llm_config?.model, providerSchema?.supported_models, isKaitProvider, upstreamModel, upstreamSchema])

  useEffect(() => {
    let cancelled = false
    const fetchProfiles = async () => {
      if (!providerSchema?.provider || !isOAuthMode) {
        setOauthProfiles([])
        return
      }
      await loadOAuthProfiles({
        onProfiles: (profiles) => {
          if (!cancelled) {
            applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          }
        },
        onError: () => {
          if (!cancelled) {
            setOauthProfiles([])
          }
        },
      })
    }
    fetchProfiles()
    return () => { cancelled = true }
  }, [providerSchema?.provider, authMode, isOAuthMode, pendingProfileId, currentProfileId, loadOAuthProfiles])

  useEffect(() => {
    if (!deviceFlow || !providerSchema?.provider) return
    return subscribeProviderOAuthDevicePolling({
      provider: providerSchema.provider,
      flow: deviceFlow,
      onSuccess: () => {
        setDeviceFlow(null)
        setOauthLoading(false)
      },
      onError: (message) => {
        setDeviceFlow(null)
        setOauthLoading(false)
        setOauthError(message)
        setPendingProfileId(null)
      },
    })
  }, [deviceFlow?.state, providerSchema?.provider])

  useEffect(() => {
    return subscribeProviderOAuthRefresh((event: ProviderOAuthRefreshEvent) => {
      const provider = providerSchema?.provider
      if (!provider || (event.provider && event.provider !== provider)) return
      if (event.status === 'error') {
        setDeviceFlow(null)
        setOauthLoading(false)
        setOauthError(event.message || 'OAuth authentication failed')
        setPendingProfileId(null)
        return
      }
      setOauthError(null)
      void loadOAuthProfiles({
        onProfiles: (profiles) => {
          applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          setPendingProfileId(null)
          setOauthLoading(false)
          setManualOAuthState(null)
          setManualRedirectUrl('')
        },
        onError: () => {
          setOauthLoading(false)
          setOauthError('OAuth connected, but account status could not be refreshed.')
        },
      })
    })
  }, [providerSchema?.provider, authMode, pendingProfileId, currentProfileId, loadOAuthProfiles])

  const handleOAuthConnect = async () => {
    if (deviceFlow?.state) {
      try {
        await apiClient.cancelProviderOAuth(providerSchema?.provider || '', deviceFlow.state)
      } catch {
        // Best-effort replacement of a pending login.
      }
      setDeviceFlow(null)
    }
    if (!providerSchema?.provider) return
    setOauthError(null)
    setOauthLoading(true)
    try {
      const start = await startProviderOAuthFlow({
        provider: providerSchema.provider,
        profileId: null,
        authMode: authMode || null,
        intent: oauthProfiles.length > 0 ? 'add' : 'connect',
      })
      const returnedProfileId = start.profile_id
      setPendingProfileId(returnedProfileId || null)
      const authUrl = (start as any).authorization_url
      if (authUrl) {
        setOauthAuthUrl(authUrl)
        const popup = window.open(
          authUrl,
          `oauth_${providerSchema.provider}_${authMode || 'default'}`,
          'width=520,height=720'
        )
        if (!popup) {
          setOauthError('Popup was blocked. Open the link below manually.')
          setOauthLoading(false)
        }
        setManualOAuthState((start as any).state || null)
        setManualRedirectUrl('')
        return
      }
      const verificationUri = (start as any).verification_uri_complete || (start as any).verification_uri
      if (verificationUri) {
        setOauthAuthUrl(verificationUri)
        const popup = window.open(
          verificationUri,
          `oauth_${providerSchema.provider}_${authMode || 'default'}`,
          'width=520,height=720'
        )
        if (!popup) {
          setOauthError('Popup was blocked. Open the link below manually.')
          setOauthLoading(false)
        }
      }
      setDeviceFlow({
        state: (start as any).state,
        verification_uri: (start as any).verification_uri,
        verification_uri_complete: (start as any).verification_uri_complete,
        user_code: (start as any).user_code,
        interval: (start as any).interval,
        expires_at: (start as any).expires_at,
      })
    } catch (e) {
      setOauthLoading(false)
      setPendingProfileId(null)
      setOauthError('OAuth start failed: check configuration.')
    }
  }

  const handleOAuthComplete = async () => {
    if (!providerSchema?.provider || !manualOAuthState || !manualRedirectUrl.trim()) return
    setOauthError(null)
    setOauthLoading(true)
    try {
      await completeProviderOAuthFlow(providerSchema.provider, manualOAuthState, manualRedirectUrl.trim())
      await loadOAuthProfiles({
        onProfiles: (profiles) => {
          applyProfilesRef.current(profiles as OAuthProfile[], pendingProfileId, currentProfileId ?? null)
          setPendingProfileId(null)
          setManualOAuthState(null)
          setManualRedirectUrl('')
          setOauthLoading(false)
        },
        onError: () => {
          setOauthLoading(false)
          setPendingProfileId(null)
          setOauthError('OAuth connected, but account status could not be refreshed.')
        },
      })
    } catch (e) {
      setOauthLoading(false)
      setPendingProfileId(null)
      setOauthError('OAuth completion failed: check URL/code.')
    }
  }

  // Native tool 값 조회
  const getNativeToolValue = useCallback((configKey: string): boolean => {
    return (localData.llm_config?.[configKey] as boolean) ?? false
  }, [localData.llm_config])

  // Native tool 값 변경
  const handleNativeToolChange = useCallback((configKey: string, value: boolean) => {
    handleNestedChange('llm_config', configKey, value)
  }, [handleNestedChange])

  const selectedToolBindings = useMemo(() => {
    const rawTools = localData.llm_config?.tools
    if (Array.isArray(rawTools)) {
      return rawTools.filter((tool): tool is string => typeof tool === 'string')
    }

    const rawAllowedTools = localData.llm_config?.allowed_tools
    if (Array.isArray(rawAllowedTools)) {
      return rawAllowedTools.filter((tool): tool is string => typeof tool === 'string')
    }

    return []
  }, [localData.llm_config?.tools, localData.llm_config?.allowed_tools])

  const handleToolBindingsChange = useCallback((nextTools: string[]) => {
    const nextConfig: Record<string, unknown> = {
      ...(localData.llm_config || {}),
      tools: nextTools,
    }
    delete nextConfig.allowed_tools
    handleReplaceLLMConfig(nextConfig)
  }, [handleReplaceLLMConfig, localData.llm_config])

  const resolvedProfileId = resolveProfileId(oauthProfiles, currentProfileId ?? null)
  const duplicateOAuthProfileIdSet = useMemo(() => duplicateOAuthProfileIds(oauthProfiles), [oauthProfiles])
  const activeProfile = resolvedProfileId
    ? oauthProfiles.find((profile) => profile.id === resolvedProfileId)
    : undefined

  if (!isLLMNode) {
    return null
  }

  const authModeOption = (providerSchema?.config_options || []).find((opt) => opt.key === 'auth_mode')
  // KAIT mode (§16.7): the upstream provider's schema drives the model
  // list and the entire parameter surface; KAIT's own schema keeps only
  // auth + gateway credential/base_url options (rendered separately).
  const kaitCredentialKeys = ['api_key', 'api_key_env', 'base_url']
  const effectiveSchema = isKaitProvider ? upstreamSchema : providerSchema
  const effectiveLoadingSchema = isKaitProvider ? loadingUpstreamSchema : loadingSchema
  const kaitOwnOptions = isKaitProvider
    ? (providerSchema?.config_options || []).filter((opt) => kaitCredentialKeys.includes(opt.key))
    : []
  const configOptions = (effectiveSchema?.config_options || []).filter(
    (opt) =>
      opt.key !== 'auth_mode' &&
      opt.key !== 'model_override' &&
      (!isKaitProvider || !kaitCredentialKeys.includes(opt.key))
  )
  const supportedModels = effectiveSchema?.supported_models || []
  const hasSupportedModels = supportedModels.length > 0
  const modelFromConfig = (localData.llm_config?.model || '').trim()
  const modelFromLegacyOverride =
    typeof localData.llm_config?.model_override === 'string' ? localData.llm_config.model_override.trim() : ''
  const currentModel = isKaitProvider ? upstreamModel : modelFromConfig || modelFromLegacyOverride
  const setModelValue = (value: string) => {
    if (isKaitProvider) {
      // UI state + derived wire model kait/{upstream}/{model} — the wire
      // truth the kait provider sends to the gateway (§16.7).
      handleNestedChange('llm_config', 'upstream_model', value)
      handleNestedChange('llm_config', 'model', value ? `kait/${upstreamProvider}/${value}` : '')
      return
    }
    handleNestedChange('llm_config', 'model', value)
  }
  const currentModelInList = currentModel
    ? supportedModels.some((modelInfo) => modelInfo.id === currentModel)
    : false

  // Compaction strategy toggles live in the same root storage as token_settings
  // (storage_scope: root flattens nested options to root keys), which is exactly
  // where the compaction interpreter reads them.
  const summaryModelEnabled = localData.llm_config?.compaction_summary_model_enabled === true
  const rawSummaryBinding = localData.llm_config?.compaction_summary_llm
  const summaryBinding: CompactionSummaryBinding | undefined =
    rawSummaryBinding && typeof rawSummaryBinding === 'object' && !Array.isArray(rawSummaryBinding)
      ? (rawSummaryBinding as CompactionSummaryBinding)
      : undefined
  const modelVerificationStatus = effectiveSchema?.model_verification?.status || (currentModel && !currentModelInList ? 'unverified' : 'unspecified')
  const modelVerificationWarning = resolveModelCompatWarning(
    t,
    effectiveSchema?.model_verification?.warning,
    effectiveSchema?.model_verification?.warning_i18n_key
  )
  const handleSelectModelFromList = () => {
    if (currentModel && hasSupportedModels && !currentModelInList) {
      setModelValue('')
    }
    setUseCustomModel(false)
  }
  const handleSelectCustomModelInput = () => {
    setUseCustomModel(true)
  }
  const isXaiOAuthProvider = ['grok', 'xai', 'xai-oauth'].includes(String(providerSchema?.provider || '').toLowerCase())
  const oauthAuthPageHint = isXaiOAuthProvider
    ? t('modelCompat.oauthAuthPageXaiHint')
    : t('modelCompat.oauthAuthPageHint')
  const oauthManualPasteHint = isXaiOAuthProvider
    ? t('modelCompat.oauthPasteXaiManualCodeHint')
    : t('modelCompat.oauthPasteCodeOrRedirectHint')
  const redirectPlaceholder = (() => {
    const provider = providerSchema?.provider
    if (isXaiOAuthProvider) {
      return 'paste xAI authorization code or http://127.0.0.1:56121/callback?code=...'
    }
    if (provider === 'openai' || provider === 'openai-codex') {
      return 'http://127.0.0.1:1455/auth/callback?code=... or paste authorization code'
    }
    if (provider === 'anthropic' && authMode === 'oauth') {
      return 'http://localhost:54545/callback?code=... or paste authorization code'
    }
    if (provider === 'google-gemini-cli' || (provider === 'google' && authMode === 'oauth_gemini_cli')) {
      return 'http://localhost:8085/oauth2callback?code=... or paste authorization code'
    }
    if (provider === 'antigravity' || (provider === 'google' && authMode === 'oauth_antigravity')) {
      return 'http://localhost:51121/oauth-callback?code=... or paste authorization code'
    }
    return 'http://127.0.0.1:1455/auth/callback?code=... or paste authorization code'
  })()

  return (
    <PropertySection
      title={t('properties.llmConfig.title')}
      expanded={expanded}
      onToggle={onToggle}
    >
      {/* Provider Select */}
      <PropertyField label={t('nodeConfigModal.llm.provider')}>
        {!providersLoaded ? (
          <div className="flex items-center gap-2 px-2 py-1.5 bg-ide-panel border border-ide-border rounded text-sm text-ide-muted">
            <Loader2 size={12} className="animate-spin" />
            {localData.llm_config?.provider || t('common.loading')}
          </div>
        ) : (
          <select
            value={localData.llm_config?.provider || ''}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => {
              const nextProvider = e.target.value
              handleReplaceLLMConfig(
                replaceLlmProviderConfig(
                  (localData.llm_config || {}) as Record<string, unknown>,
                  nextProvider,
                  {
                    previousOwnedKeys: (providerSchema?.config_options || [])
                      .map((option) => option.key)
                      .filter((key) => key.length > 0),
                  },
                ),
              )
              setUseCustomModel(false)
            }}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          >
            <option value="">{t('nodeConfigModal.llm.selectProvider')}</option>
            {providers.map((p) => (
              <option key={p.provider} value={p.provider}>
                {p.display_name}
              </option>
            ))}
          </select>
        )}
      </PropertyField>

      {/* 인증 방식 (Provider Select 직후) */}
      {providerSchema && authModeOption && (
        <DynamicField
          key={authModeOption.key}
          option={authModeOption as any}
          value={localData.llm_config?.[authModeOption.key]}
          onChange={(val) => handleNestedChange('llm_config', authModeOption.key, val)}
          selectedModel={currentModel}
          supportedModels={providerSchema.supported_models}
          selectedAuthMode={authMode}
          modelVerificationStatus={modelVerificationStatus}
        />
      )}

      {providerSchema?.provider && isOAuthMode && (
        <PropertyField label={t('properties.llmConfig.oauthAccount')} helper={t('properties.llmConfig.oauthAccountHelper')}>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="btn-primary-sm px-3"
              disabled={oauthLoading}
              onClick={handleOAuthConnect}
            >
              {oauthLoading
                ? <Loader2 size={12} className="animate-spin" />
                : (oauthProfiles.length ? t('properties.llmConfig.addAccount') : t('properties.llmConfig.connectOAuth'))}
            </button>
            {activeProfile && !activeProfile.expired && (
              <span className="text-xs text-ide-muted">{t('properties.llmConfig.connected')}</span>
            )}
            {activeProfile?.expired && (
              <span className="text-xs text-red-400">{t('properties.llmConfig.expired')}</span>
            )}
          </div>
          {oauthAuthUrl && (
            <div className="mt-2 text-xs text-ide-muted">
              <div className="mb-1">{oauthAuthPageHint}</div>
              <a
                href={oauthAuthUrl}
                target="_blank"
                rel="noreferrer"
                className="text-xs text-ide-accent underline break-all"
              >
                {oauthAuthUrl}
              </a>
            </div>
          )}
          {oauthProfiles.length > 0 && (
            <>
              <div className="mt-2">
                <div className="mb-1 text-xs text-ide-muted">{t('properties.llmConfig.selectAccount')}</div>
                <select
                  value={resolvedProfileId || ''}
                  onChange={(e: ChangeEvent<HTMLSelectElement>) => handleNestedChange('llm_config', 'oauth_profile_id', e.target.value)}
                  className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-xs text-ide-text focus:outline-none focus:border-ide-accent"
                >
                  {oauthProfiles.map((profile) => (
                    <option key={profile.id} value={profile.id} disabled={profile.enabled === false || profile.reauth_required}>
                      {formatOAuthProfileOptionLabel(profile, duplicateOAuthProfileIdSet)}
                    </option>
                  ))}
                </select>
              </div>
              <div className="mt-2 space-y-1 text-xs text-ide-muted">
                {oauthProfiles.map((profile) => (
                  <div key={profile.id} className="flex items-center justify-between gap-2">
                    <div className="flex-1">
                      <span className="text-ide-text">{formatOAuthProfileLabel(profile, duplicateOAuthProfileIdSet)}</span>
                      {(profile.enabled === false || profile.reauth_required) && (
                        <span className="ml-2 text-[10px] text-red-400">{profile.enabled === false ? 'Disabled' : 'Re-auth required'}</span>
                      )}
                      {profile.project_id && (
                        <span className="ml-2 text-[10px] text-ide-muted">project: {profile.project_id}</span>
                      )}
                    </div>
                    <button
                      type="button"
                      className="text-xs text-red-400"
                      onClick={async () => {
                        try {
                          await apiClient.disconnectProviderOAuth(providerSchema.provider!, profile.id, authMode || null)
                          await loadOAuthProfiles({
                            onProfiles: (profiles) => {
                              applyProfilesRef.current(profiles as OAuthProfile[], null, currentProfileId ?? null)
                              setPendingProfileId(null)
                            },
                            onError: () => setOauthError(t('properties.llmConfig.disconnectFailed')),
                          })
                        } catch {
                          setOauthError(t('properties.llmConfig.disconnectFailed'))
                        }
                      }}
                    >
                      {t('modelCompat.remove')}
                    </button>
                  </div>
                ))}
              </div>
            </>
          )}
          {deviceFlow?.user_code && (
            <div className="mt-2 text-xs text-ide-muted">
              <div>{t('modelCompat.oauthAuthCodeLabel')}: <span className="font-mono text-ide-text">{deviceFlow.user_code}</span></div>
              <div className="mt-1">{t('properties.llmConfig.deviceFlowAutoConnect')}</div>
              <button
                type="button"
                className="mt-2 text-xs text-red-400"
                onClick={async () => {
                  try {
                    await apiClient.cancelProviderOAuth(providerSchema.provider!, deviceFlow.state)
                  } finally {
                    setDeviceFlow(null)
                    setOauthLoading(false)
                    setPendingProfileId(null)
                  }
                }}
              >
                Cancel sign-in
              </button>
            </div>
          )}
          {manualOAuthState && (
            <div className="mt-2 text-xs text-ide-muted">
              <div className="mb-1">{oauthManualPasteHint}</div>
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={manualRedirectUrl}
                  onChange={(e) => setManualRedirectUrl(e.target.value)}
                  placeholder={redirectPlaceholder}
                  className="flex-1 bg-ide-panel border border-ide-border rounded px-2 py-1 text-xs text-ide-text"
                />
                <button
                  type="button"
                  className="btn-primary-sm px-2"
                  disabled={oauthLoading || !manualRedirectUrl.trim()}
                  onClick={handleOAuthComplete}
                >
                  {t('common.done')}
                </button>
              </div>
            </div>
          )}
          {oauthError && (
            <div className="mt-2 text-xs text-red-400">{oauthError}</div>
          )}
        </PropertyField>
      )}

      {/* KAIT 자격증명 옵션 (auth_mode=api_key일 때 API key 등) */}
      {isKaitProvider &&
        kaitOwnOptions.map((opt) => (
          <DynamicField
            key={`kait-${opt.key}`}
            option={opt as any}
            value={localData.llm_config?.[opt.key]}
            onChange={(val) => handleNestedChange('llm_config', opt.key, val)}
            selectedModel={currentModel}
            supportedModels={providerSchema?.supported_models || []}
            selectedAuthMode={authMode}
            modelVerificationStatus={modelVerificationStatus}
          />
        ))}

      {/* KAIT upstream provider (§16.7): gateway 뒤의 실제 provider 선택.
          이후의 모델/파라미터/네이티브 도구 전부가 이 provider의
          manifest로 렌더된다 — 파라미터 표면 무손실. */}
      {isKaitProvider && (
        <PropertyField
          label={t('properties.llmConfig.kaitUpstreamProvider')}
          helper={t('properties.llmConfig.kaitUpstreamProviderHelper')}
        >
          <select
            value={upstreamProvider}
            onChange={(e: ChangeEvent<HTMLSelectElement>) => {
              const next = e.target.value
              handleNestedChange('llm_config', 'upstream_provider', next)
              handleNestedChange('llm_config', 'upstream_model', '')
              handleNestedChange('llm_config', 'model', '')
              setUseCustomModel(false)
            }}
            className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
          >
            <option value="">{t('nodeConfigModal.llm.selectProvider')}</option>
            {providers
              .filter((p) => p.provider !== 'kait')
              .map((p) => (
                <option key={p.provider} value={p.provider}>
                  {p.display_name}
                </option>
              ))}
          </select>
        </PropertyField>
      )}

      {/* 모델 Select (Schema 기반; KAIT 모드에서는 upstream schema) */}
      {effectiveLoadingSchema ? (
        <PropertyField label={t('nodeConfigModal.llm.model')}>
          <div className="flex items-center gap-2 px-2 py-1.5 bg-ide-panel border border-ide-border rounded text-sm text-ide-muted">
            <Loader2 size={12} className="animate-spin" />
            {currentModel || t('common.loading')}
          </div>
        </PropertyField>
      ) : effectiveSchema && (
        <>
          <PropertyField label={t('nodeConfigModal.llm.model')}>
            {hasSupportedModels && (
              <div className="mb-2 inline-flex rounded border border-ide-border p-0.5">
                <button
                  type="button"
                  onClick={handleSelectModelFromList}
                  className={clsx(
                    'px-2 py-1 text-xs rounded transition-colors',
                    !useCustomModel ? 'bg-ide-panel text-ide-text' : 'hover:text-ide-text'
                  )}
                >
                  {t('modelCompat.listSelect')}
                </button>
                <button
                  type="button"
                  onClick={handleSelectCustomModelInput}
                  className={clsx(
                    'px-2 py-1 text-xs rounded transition-colors',
                    useCustomModel ? 'bg-ide-panel text-ide-text' : 'hover:text-ide-text'
                  )}
                >
                  {t('modelCompat.customInput')}
                </button>
              </div>
            )}
            {!useCustomModel && hasSupportedModels ? (
              <select
                value={currentModel}
                onChange={(e: ChangeEvent<HTMLSelectElement>) => setModelValue(e.target.value)}
                className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
              >
                <option value="">{t('nodeConfigModal.llm.selectModel')}</option>
                {supportedModels.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.display_name}
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                value={currentModel}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setModelValue(e.target.value)}
                placeholder="gpt-4o-mini, claude-3-5-sonnet..."
                className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
              />
            )}
            {modelVerificationStatus === 'verified' && currentModel && (
              <div className="mt-1 text-2xs text-emerald-300">
                {t('modelCompat.manifestVerifiedAdvanced')}
              </div>
            )}
            {modelVerificationStatus === 'unverified' && currentModel && (
              <div className="mt-1 text-2xs text-amber-300">
                {modelVerificationWarning || t('modelCompat.customModelUnverifiedAdvancedFallback')}
              </div>
            )}
          </PropertyField>

          {/* 모델 Info */}
          {/* 동적 Config Options (API Key, Base URL, Temperature 등 모든 필드) */}
          {configOptions.map((opt) => (
            <DynamicField
              key={opt.key}
              option={opt as any}
              value={readConfigOptionValue(opt)}
              onChange={(val) => handleConfigOptionChange(opt, val)}
              selectedModel={currentModel}
              supportedModels={effectiveSchema.supported_models}
              selectedAuthMode={authMode}
              modelVerificationStatus={modelVerificationStatus}
            />
          ))}

          {summaryModelEnabled && (
            <CompactionSummaryModelField
              value={summaryBinding}
              onChange={(next) =>
                handleNestedChange('llm_config', 'compaction_summary_llm', next)
              }
              providers={providers}
              mainProvider={String(localData.llm_config?.provider || '')}
              mainModel={currentModel}
            />
          )}
        </>
      )}

      {/* User Prompt (Input 템플릿) */}
      <PropertyField label={t('nodeConfigModal.llm.userPromptTemplate')} helper={t('properties.llmConfig.userPromptHelper')}>
        <div className="mb-1 flex justify-end">
          <ExpandEditorButton
            onClick={() => setUserPromptExpanded(true)}
            title={t('common.expandEditor')}
          />
        </div>
        <ExpressionTemplateEditor
          nodeId={nodeId}
          value={localData.llm_config?.user_prompt as string}
          onChange={(nextValue) => handleNestedChange('llm_config', 'user_prompt', nextValue)}
          rows={3}
          placeholder={t('properties.llmConfig.userPromptPlaceholder')}
        />
        <p className="mt-1 text-[11px]">
          {t('properties.llmConfig.userPromptAutoApplyPrefix')}{' '}
          <code className="font-mono text-ide-accent">{DEFAULT_LLM_USER_PROMPT}</code>
          {' '}
          {t('properties.llmConfig.userPromptAutoApplySuffix')}</p>

        <ExpandedEditorModal
          open={userPromptExpanded}
          onClose={() => setUserPromptExpanded(false)}
          title={t('nodeConfigModal.llm.userPromptTemplate')}
          subtitle={t('properties.llmConfig.expressionTemplateEditor')}
          closeLabel={t('common.close')}
        >
          <ExpressionTemplateEditor
            nodeId={nodeId}
            value={localData.llm_config?.user_prompt as string}
            onChange={(nextValue) => handleNestedChange('llm_config', 'user_prompt', nextValue)}
            rows={14}
            placeholder={t('properties.llmConfig.userPromptPlaceholder')}
            className="h-full"
          />
        </ExpandedEditorModal>
      </PropertyField>

      {/* System Prompt */}
      <PropertyField label={t('nodeConfigModal.llm.systemPrompt')} helper={t('properties.llmConfig.systemPromptHelper')}>
        <div className="mb-1 flex justify-end">
          <ExpandEditorButton
            onClick={() => setSystemPromptExpanded(true)}
            title={t('common.expandEditor')}
          />
        </div>
        <textarea
          value={localData.llm_config?.system_prompt || ''}
          onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleNestedChange('llm_config', 'system_prompt', e.target.value)}
          rows={3}
          placeholder={t('nodeConfigModal.llm.systemPromptPlaceholder')}
          className="w-full bg-ide-panel border border-ide-border rounded px-2 py-1.5 text-sm text-ide-text focus:outline-none focus:border-ide-accent"
        />

        <ExpandedEditorModal
          open={systemPromptExpanded}
          onClose={() => setSystemPromptExpanded(false)}
          title={t('nodeConfigModal.llm.systemPrompt')}
          subtitle={t('properties.llmConfig.systemPromptSubtitle')}
          closeLabel={t('common.close')}
        >
          <textarea
            value={localData.llm_config?.system_prompt || ''}
            onChange={(e: ChangeEvent<HTMLTextAreaElement>) => handleNestedChange('llm_config', 'system_prompt', e.target.value)}
            rows={18}
            placeholder={t('nodeConfigModal.llm.systemPromptPlaceholder')}
            className="input h-full min-h-[420px] resize-none font-mono text-sm leading-relaxed"
          />
        </ExpandedEditorModal>
      </PropertyField>

      {/* Regular Tool Bindings */}
      <PropertyField
        label={t('nodeConfigModal.llm.toolBindings')}
        helper={t('nodeConfigModal.llm.selectToolsForNode')}
      >
        <ToolSelector
          value={selectedToolBindings}
          onChange={handleToolBindingsChange}
          availableTools={tools}
          variant="embedded"
          listMaxHeightClassName="max-h-[260px]"
        />
      </PropertyField>

      {/* Node Schema 기반 동적 옵션 */}
      {nodeSchema && (nodeSchema.config_options || [])
        .filter((opt) => opt.key !== 'system_prompt')
        .map((opt) => (
          <NodeSchemaField
            key={opt.key}
            option={opt as any}
            value={localData.llm_config?.[opt.key]}
            onChange={(val) => handleNestedChange('llm_config', opt.key, val)}
            llmConfig={localData.llm_config}
            availableTools={tools}
          />
        ))
      }

      <RawJsonConfigEditor
        value={(localData.llm_config as Record<string, unknown>) || {}}
        onApply={handleReplaceLLMConfig}
        title={t('modelCompat.rawJson.title')}
        description={t('modelCompat.rawJson.description')}
        labels={rawJsonLabels}
        rows={10}
      />

      {/* Native Tools (KAIT 모드에서는 upstream provider의 native tools) */}
      {effectiveSchema?.native_tools && effectiveSchema.native_tools.length > 0 && (
        <NativeToolsSection
          expanded={nativeToolsExpanded}
          onToggle={() => setNativeToolsExpanded(!nativeToolsExpanded)}
          nativeTools={effectiveSchema.native_tools}
          toolCategories={effectiveSchema.tool_categories}
          providerDisplayName={effectiveSchema.display_name}
          selectedModel={currentModel}
          supportedModels={effectiveSchema.supported_models}
          modelVerification={effectiveSchema.model_verification}
          getValue={getNativeToolValue}
          onChange={handleNativeToolChange}
        />
      )}
    </PropertySection>
  )
}

export default memo(LLMConfigSection)
