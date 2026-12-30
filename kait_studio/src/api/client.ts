import type { BrowserLoginEnvelope } from './browserLoginEnvelope'
import type { SecretEnvelope } from './secretEnvelope'
import axios, { AxiosInstance, InternalAxiosRequestConfig, AxiosResponse, AxiosRequestConfig } from 'axios'
import { createFeedbackApi, type FeedbackApi } from './feedbackApi'
import {
  reconcileAIProfileImageResponse,
  sanitizeAIProfileImageRequest,
  sanitizeProfileImageField,
} from '../utils/profileImageGuard'
import { sanitizeIconField } from '../utils/iconUrlGuard'
import type {
  APIKeyListData,
  CreateAPIKeyData,
  CreateAPIKeyResponse,
  LoginResponse,
  RegisterData,
  SocialAuthProviderInfo,
  SocialAuthProvidersResponse,
  SocialAuthStartResponse,
  UpdateAPIKeyData,
  UpdateUserData,
  User,
  UserAPIKey,
} from './client.meta.contract'
import type {
  BindingFillRequest,
  BindingFillResponse,
  ConversationSessionSeedResponse,
  SendVoiceMessageParams,
  VoiceProviderSummary,
  VoicePlaybackAckRequest,
  VoicePlaybackAckResponse,
  VoiceSLOSummary,
} from './bindingVoice.contract'
import type {
  AIExportData,
  AIExportValidationResult,
  AIImportRequest,
  AIImportResult,
  AIInstance,
  ContextFilter,
  CreateAIInstanceData,
  CreateProcessorData,
  CreateUserToolData,
  CreateUserToolTemplateData,
  DuplicateProcessorData,
  GenerateToolResponse,
  GroupedFilters,
  PipelineGraph,
  ProcessorManifest,
  ProcessorTypeInfo,
  ProcessorUnit,
  ToolExecuteResult,
  ToolTestResult,
  ToolValidationResult,
  UTCPTool,
  UTCPToolCategorySummary,
  UTCPToolCategoryTreeNode,
  UpdateAIInstanceData,
  UpdateProcessorData,
  UpdateUserToolData,
  UpdateUserToolTemplateData,
  UserTool,
  UserToolListResponse,
  UserToolTemplate,
  UserToolTemplateResolveResult,
} from './aiCore.contract'
import type {
  CustomTemplateCreate,
  CustomTemplateRecord,
  CustomTemplateUpdate,
  TemplateCaptureAIStateRequest,
  TemplateCatalogEntry,
  TemplateCatalogListParams,
  TemplateCatalogListResponse,
  TemplateFamily,
  TemplateForkRequest,
  TemplateMaterializeRequest,
  TemplateMaterializeResponse,
  TemplatePromoteSystemRequest,
  TemplatePromoteSystemResponse,
  TemplateResolveRequest,
  TemplateResolveResponse,
} from './templateCatalog.contract'

import type {
  ProcessorConfigPresetActivationResult,
  ProcessorConfigPresetCollection,
} from './processorConfigPresets.contract'
import type { ProviderCredentialsResponse } from './providerCredentials.contract'

import type {
  AddMCPServerResponse,
  EdgeCompatibilityResult,
  EdgeTypeInfo,
  EdgeTypesResponse,
  EmitEventResult,
  EventBusSubscriptions,
  FireTriggerResult,
  MCPAppBridgeRequest,
  MCPAppBridgeMethod,
  MCPAppBridgeResponse,
  MCPAppStateDeleteResponse,
  MCPAppStateGetResponse,
  MCPAppStateRequest,
  MCPAppStateSetRequest,
  MCPAppStateSetResponse,
  MCPServer,
  MCPServerConfig,
  MCPServerTool,
  MCPServersResponse,
  MCPTestResult,
  NodeSchema,
  NodeSchemaInfo,
  NodeSchemaResult,
  ProviderInfo,
  ProviderSchema,
  ReloadTriggersResult,
  SchedulerStatus,
  Trigger,
  TriggerGateResponse,
  TriggerListResponse,
  TriggerStatus,
  ValidateAllEdgesResult,
  WebhookInfo,
  WebhookTestResult,
} from './integrationOps.contract'
import {
  DEFAULT_SESSION_HISTORY_OPEN_LIMIT,
  DEFAULT_SESSION_HISTORY_PAGE_LIMIT,
  MAX_SESSION_HISTORY_OPEN_LIMIT,
} from './conversationCorpus.contract'
import type {
  BulkMoveImprintsResult,
  CorpusEdge,
  CorpusGraphData,
  CreateAIFromNLRequest,
  CreateAIFromNLResponse,
  CreateCorpusEdgeData,
  ConversationTokenPreviewRequest,
  ConversationTokenPreviewResponse,
  CreateNeuralImprintData,
  CreateNeuralImprintOptions,
  EmbedStats,
  EphemeralSession,
  EphemeralStats,
  GalleryQueryParams,
  GraphTestResult,
  HitlResolveBinding,
  HitlResolveResponse,
  Message,
  NeuralImprint,
  ReindexResult,
  ResumeFromCheckpointRequest,
  SSEEvent,
  SaveInterruptedMessageRequest,
  SessionHistoryOptions,
  SessionHistoryPageBeforeOptions,
  SessionHistoryPageResponse,
  SessionCollaborationOptions,
  SessionCollaborationResponse,
  SessionObservedActorResponse,
  Session,
  SessionGoalLifecycleRequest,
  SessionGoalLifecycleResponse,
  SessionPlanningProjectionResponse,
  SessionListResponse,
  TokenLedgerHistoryResponse,
  UpdateSessionData,
} from './conversationCorpus.contract'
import type { CorpusAutoIndexResponse, CorpusEmbeddingRuntimeResponse, RagScopesRuntimeResponse, RagScopeSettingUpdate } from './corpusEmbedding.contract'
import type { DelegatedWorkerActivityResponse } from './delegatedWorkerActivity.contract'
import type {
  MessageLongInputRangeOptions,
  MessageLongInputRangeResponse,
} from './conversationLongInput.contract'
import type {
  GovernanceSessionAssignmentResponse,
  GovernanceSessionAssignmentUpsertRequest,
} from './governance.contract'
import type {
  CopyMoveResult,
  CreateFileResult,
  DeleteItemResult,
  DirectoryListing,
  FileContent,
  FileEntry,
  ListDirectoryOptions,
  PathValidation,
  ReadFilePreviewPdfOptions,
  ReadFileRawOptions,
  PluginInfo,
  PluginPathResponse,
  PluginPathsResponse,
  PluginsResponse,
  RenameItemResult,
  ViewportActionResult,
  ViewportAppCaptureSnapshot,
  ViewportAppDeleteResponse,
  ViewportAppDetail,
  ViewportAppListResponse,
  ViewportAppVersionDetail,
  ViewportAppVersionsResponse,
  ViewportListResponse,
  ViewportSession,
  ViewportSlotType,
  ViewportTerminalSessionsResponse,
  WriteFileResult,
} from './uiRuntime.contract'
import type { WorkspaceSearchOptions, WorkspaceSearchResult } from './workspaceSearch.contract'
import {
  normalizeTemplateSlug,
  stripTemplateCatalogPrefix,
  TEMPLATE_CUSTOM_ID_PREFIX,
  TEMPLATE_LEGACY_USER_TOOL_PREFIX,
  toUserToolTemplate,
  toUserToolTemplateFromCustomRecord,
} from './client.helpers'
import type { DeleteConversationMessageResponse, RuntimeFlags, RuntimeFlagsUpdate } from './client.helpers'
import type { CreateUserEnvData, UpdateUserEnvData, UserEnvVariable } from './userEnv.contract'
import type { VaultEntry, VaultEntryMetadataData, VaultEntryUpsertData, VaultListData } from './vault.contract'
import { ELECTRON_APP_INFO_TIMEOUT_MS, shouldForceSameOriginApi, toApiV1BaseUrl, withTimeout } from './client.runtimeBaseUrl'
import { readRuntimeConfiguredApiBaseUrl, shouldUseRelativeProxyUrlInDev } from '../utils/runtimeOrigin'
import { removeStoredAuthAccount, readStoredActiveAuthAccountId, syncLegacyActiveTokenFromRegistry } from '../stores/authAccountsStorage'
import type { TaxonomyEntitySearchResponseDTO, TaxonomyTreeResponseDTO } from './client.taxonomy.dto'
import { createUserSkillsApi, type UserSkillsApi } from './userSkillsApi'

import { createUserAgentsApi, type UserAgentsApi } from './userAgentsApi'

import { createGalleryLinkApi, type GalleryLinkApi } from './galleryLinkApi'
import { createConnectorApi, type ConnectorApi } from './connectorApi'
import { createExecutorConfigApi, type ExecutorConfigApi } from './executorConfigApi'

import { createCategoryFilesystemApi, type CategoryFilesystemApi } from './categoryFilesystemApi'
import {
  sendVoiceMessageRequest,
  sendVoiceObservationRequest,
  streamBindingFill,
  streamGalleryQueryEvents,
  streamGraphTestEvents,
  streamResumeFromCheckpointEvents,
  subscribeViewportSessionEvents,
} from './streaming/operations'
import type { BindingFillStreamCallbacks, StreamingOpsDeps } from './streaming/operations'
export * from './client.exports'
export type { ConnectorCredentialField, ConnectorCredentialsStatus } from './connectorApi'

const API_BASE_URL = '/api/v1'

export interface ConversationAttachmentUploadResponse {
  filename: string
  mime: string
  url: string
  size_bytes: number
  temporary: boolean
  ttl_seconds?: number | null
  expires_at?: string | null
}

// Account-scoped Feedback uses the same runtime-origin/auth bridge as other root /api routes.
class KAITApiClient {
  public readonly listFeedback!: FeedbackApi['listFeedback']
  public readonly getFeedback!: FeedbackApi['getFeedback']
  public readonly submitFeedback!: FeedbackApi['submitFeedback']
  public readonly updateFeedback!: FeedbackApi['updateFeedback']
  public readonly commentFeedback!: FeedbackApi['commentFeedback']
  public readonly listConnectorConfigPresets!: ConnectorApi['listConnectorConfigPresets']
  public readonly createConnectorConfigPreset!: ConnectorApi['createConnectorConfigPreset']
  public readonly updateConnectorConfigPreset!: ConnectorApi['updateConnectorConfigPreset']
  public readonly deleteConnectorConfigPreset!: ConnectorApi['deleteConnectorConfigPreset']
  public readonly setDefaultConnectorConfigPreset!: ConnectorApi['setDefaultConnectorConfigPreset']
  public readonly captureConnectorConfigPreset!: ConnectorApi['captureConnectorConfigPreset']
  public readonly previewConnectorConfigPreset!: ConnectorApi['previewConnectorConfigPreset']
  public readonly createConnectorProfile!: ConnectorApi['createConnectorProfile']
  public readonly listConnectorProfiles!: ConnectorApi['listConnectorProfiles']
  public readonly importConnectorProfile!: ConnectorApi['importConnectorProfile']
  public readonly previewEffectiveConnectorProfile!: ConnectorApi['previewEffectiveConnectorProfile']
  public readonly getConnectorProfile!: ConnectorApi['getConnectorProfile']
  public readonly updateConnectorProfileMetadata!: ConnectorApi['updateConnectorProfileMetadata']
  public readonly deleteConnectorProfile!: ConnectorApi['deleteConnectorProfile']
  public readonly listConnectorProfileRevisions!: ConnectorApi['listConnectorProfileRevisions']
  public readonly createConnectorProfileRevision!: ConnectorApi['createConnectorProfileRevision']
  public readonly exportConnectorProfile!: ConnectorApi['exportConnectorProfile']
  public readonly getAIConnectorProfileAssignment!: ConnectorApi['getAIConnectorProfileAssignment']
  public readonly assignAIConnectorProfile!: ConnectorApi['assignAIConnectorProfile']
  public readonly removeAIConnectorProfileAssignment!: ConnectorApi['removeAIConnectorProfileAssignment']
  public readonly listAIConnectorConnectionBindings!: ConnectorApi['listAIConnectorConnectionBindings']
  public readonly bindAIConnectorConnection!: ConnectorApi['bindAIConnectorConnection']
  public readonly removeAIConnectorConnectionBinding!: ConnectorApi['removeAIConnectorConnectionBinding']
  public readonly listAIConnectorUseSiteOverrides!: ConnectorApi['listAIConnectorUseSiteOverrides']
  public readonly upsertAIConnectorUseSiteOverride!: ConnectorApi['upsertAIConnectorUseSiteOverride']
  public readonly removeAIConnectorUseSiteOverride!: ConnectorApi['removeAIConnectorUseSiteOverride']
  public readonly listAvailableConnectors!: ConnectorApi['listAvailableConnectors']
  public readonly listActiveConnectors!: ConnectorApi['listActiveConnectors']
  public readonly listAllConnectors!: ConnectorApi['listAllConnectors']
  public readonly getConnectorDetail!: ConnectorApi['getConnectorDetail']
  public readonly listConnectorTools!: ConnectorApi['listConnectorTools']
  public readonly registerConnectorTool!: ConnectorApi['registerConnectorTool']
  public readonly removeConnectorTool!: ConnectorApi['removeConnectorTool']
  public readonly disconnectConnector!: ConnectorApi['disconnectConnector']
  public readonly startConnectorOAuth!: ConnectorApi['startConnectorOAuth']
  public readonly cancelConnectorOAuthAttempt!: ConnectorApi['cancelConnectorOAuthAttempt']
  public readonly setConnectorCredentials!: ConnectorApi['setConnectorCredentials']
  public readonly setConnectorStaticCredentials!: ConnectorApi['setConnectorStaticCredentials']
  public readonly getConnectorCredentialsStatus!: ConnectorApi['getConnectorCredentialsStatus']
  public readonly deleteConnectorCredentials!: ConnectorApi['deleteConnectorCredentials']
  public readonly createCustomConnector!: ConnectorApi['createCustomConnector']
  public readonly createConnectorDirect!: ConnectorApi['createConnectorDirect']
  public readonly getLocalMcpRuntimePolicy!: ConnectorApi['getLocalMcpRuntimePolicy']
  public readonly enableLocalMcpRuntimePolicy!: ConnectorApi['enableLocalMcpRuntimePolicy']
  public readonly disableLocalMcpRuntimePolicy!: ConnectorApi['disableLocalMcpRuntimePolicy']
  public readonly getLocalMcpApproval!: ConnectorApi['getLocalMcpApproval']
  public readonly previewLocalMcpApproval!: ConnectorApi['previewLocalMcpApproval']
  public readonly approveLocalMcp!: ConnectorApi['approveLocalMcp']
  public readonly revokeLocalMcpApproval!: ConnectorApi['revokeLocalMcpApproval']
  public readonly registerAllMCPTools!: ConnectorApi['registerAllMCPTools']
  public readonly removeAllMCPTools!: ConnectorApi['removeAllMCPTools']
  public readonly saveConnectorTokenToEnv!: ConnectorApi['saveConnectorTokenToEnv']
  public readonly setConnectorToken!: ConnectorApi['setConnectorToken']
  public readonly getConnectorTokenStatus!: ConnectorApi['getConnectorTokenStatus']
  public readonly moveCategoryFilesystemSubtree!: CategoryFilesystemApi['moveCategoryFilesystemSubtree']
  public readonly getCategoryFilesystemScope!: CategoryFilesystemApi['getCategoryFilesystemScope']
  public readonly saveCategoryFilesystemScope!: CategoryFilesystemApi['saveCategoryFilesystemScope']
  public readonly getExecutorConfig!: ExecutorConfigApi['getExecutorConfig']
  public readonly updateExecutorConfig!: ExecutorConfigApi['updateExecutorConfig']
  public readonly resetExecutorConfig!: ExecutorConfigApi['resetExecutorConfig']
  public readonly getExecutorDefaults!: ExecutorConfigApi['getExecutorDefaults']
  public readonly getAuxiliaryIntelligence!: ExecutorConfigApi['getAuxiliaryIntelligence']
  public readonly updateAuxiliaryIntelligence!: ExecutorConfigApi['updateAuxiliaryIntelligence']
  public readonly getToolAuthorization!: ExecutorConfigApi['getToolAuthorization']
  public readonly updateToolAuthorization!: ExecutorConfigApi['updateToolAuthorization']
  public readonly getEffectiveToolAuthorization!: ExecutorConfigApi['getEffectiveToolAuthorization']
  public readonly getExecutorAttachmentSchema!: ExecutorConfigApi['getExecutorAttachmentSchema']
  public readonly getWorkspaceCanvasState!: ExecutorConfigApi['getWorkspaceCanvasState']
  public readonly updateWorkspaceCanvasState!: ExecutorConfigApi['updateWorkspaceCanvasState']
  public readonly clearWorkspaceCanvasState!: ExecutorConfigApi['clearWorkspaceCanvasState']
  public readonly getSegmentStyleSchema!: ExecutorConfigApi['getSegmentStyleSchema']
  public readonly getCurrentSegmentStyles!: ExecutorConfigApi['getCurrentSegmentStyles']
  public readonly getStylePresets!: ExecutorConfigApi['getStylePresets']
  public readonly updateSegmentStyle!: ExecutorConfigApi['updateSegmentStyle']
  public readonly resetSegmentStyle!: ExecutorConfigApi['resetSegmentStyle']
  public readonly createStylePreset!: ExecutorConfigApi['createStylePreset']
  public readonly deleteStylePreset!: ExecutorConfigApi['deleteStylePreset']
  public readonly getSegmentTemplateSchema!: ExecutorConfigApi['getSegmentTemplateSchema']
  public readonly getCurrentSegmentTemplates!: ExecutorConfigApi['getCurrentSegmentTemplates']
  public readonly updateSegmentTemplates!: ExecutorConfigApi['updateSegmentTemplates']
  public readonly resetSegmentTemplate!: ExecutorConfigApi['resetSegmentTemplate']
  private _authCheckPromise: Promise<'valid' | 'rejected' | 'unknown'> | null = null
  private _runtimeBaseUrl: string | null = null
  private _runtimeBaseUrlPromise: Promise<string> | null = null
  public client: AxiosInstance
  public systemClient: AxiosInstance
  public readonly getSkillFavorites: UserSkillsApi['getSkillFavorites']
  public readonly setSkillFavorite: UserSkillsApi['setSkillFavorite']
  public readonly getSkillRatingSummary: UserSkillsApi['getSkillRatingSummary']
  public readonly setSkillRating: UserSkillsApi['setSkillRating']
  public readonly clearSkillRating: UserSkillsApi['clearSkillRating']
  public readonly listSkillComments: UserSkillsApi['listSkillComments']
  public readonly createSkillComment: UserSkillsApi['createSkillComment']
  public readonly deleteSkillComment: UserSkillsApi['deleteSkillComment']
  public readonly setSkillCommentReaction: UserSkillsApi['setSkillCommentReaction']
  public readonly setSkillIcon: UserSkillsApi['setSkillIcon']
  public readonly clearSkillIcon: UserSkillsApi['clearSkillIcon']
  public readonly listUserSkills: UserSkillsApi['listUserSkills']
  public readonly listAvailableSkills: UserSkillsApi['listAvailableSkills']
  public readonly getAvailableSkill: UserSkillsApi['getAvailableSkill']
  public readonly getAvailableSkillPackage: UserSkillsApi['getAvailableSkillPackage']
  public readonly getAvailableSkillPackageFile: UserSkillsApi['getAvailableSkillPackageFile']
  public readonly getUserSkill: UserSkillsApi['getUserSkill']
  public readonly createUserSkill: UserSkillsApi['createUserSkill']
  public readonly updateUserSkill: UserSkillsApi['updateUserSkill']
  public readonly deleteUserSkill: UserSkillsApi['deleteUserSkill']
  public readonly setProcessorSkillBinding: UserSkillsApi['setProcessorSkillBinding']
  public readonly setProcessorSkillBindingsBulk: UserSkillsApi['setProcessorSkillBindingsBulk']

  public readonly listAvailableAgentTypes: UserAgentsApi['listAvailableAgentTypes']
  public readonly getProcessorAgentProfile: UserAgentsApi['getProcessorAgentProfile']
  public readonly replaceProcessorAgentProfile: UserAgentsApi['replaceProcessorAgentProfile']
  public readonly setProcessorAgentSurface: UserAgentsApi['setProcessorAgentSurface']
  public readonly setProcessorAgentBinding: UserAgentsApi['setProcessorAgentBinding']
  public readonly setProcessorAgentBindingsBulk: UserAgentsApi['setProcessorAgentBindingsBulk']

  public readonly getGalleryItems: GalleryLinkApi['getGalleryItems']
  public readonly getGalleryStats: GalleryLinkApi['getGalleryStats']
  public readonly getGallerySources: GalleryLinkApi['getGallerySources']
  public readonly deleteGalleryItem: GalleryLinkApi['deleteGalleryItem']
  /** @deprecated 새 코드에서는 getGalleryItems() 사용 */
  public readonly getGalleryAssets: GalleryLinkApi['getGalleryAssets']
  /** @deprecated 새 코드에서는 deleteGalleryItem() 사용 */
  public readonly deleteGalleryAsset: GalleryLinkApi['deleteGalleryAsset']
  public readonly uploadGalleryImage: GalleryLinkApi['uploadGalleryImage']
  public readonly uploadGalleryVideo: GalleryLinkApi['uploadGalleryVideo']
  public readonly uploadGalleryAudio: GalleryLinkApi['uploadGalleryAudio']
  public readonly uploadGalleryMedia: GalleryLinkApi['uploadGalleryMedia']
  public readonly uploadIdentityImage: GalleryLinkApi['uploadIdentityImage']
  public readonly downloadGalleryImage: GalleryLinkApi['downloadGalleryImage']
  public readonly getLinkPreview: GalleryLinkApi['getLinkPreview']
  public readonly getLinkPreviewStats: GalleryLinkApi['getLinkPreviewStats']
  public readonly clearLinkPreviewCache: GalleryLinkApi['clearLinkPreviewCache']

  constructor() {
    this.client = this._createClient(API_BASE_URL)
    this.systemClient = this._createClient(API_BASE_URL)
    Object.assign(this, createConnectorApi(this.client), createExecutorConfigApi(this.client))

    Object.assign(this, createCategoryFilesystemApi((url, init) => this.fetchWithAuth(url, init)))
    Object.assign(this, createFeedbackApi((url, init) => this.fetchWithAuth(url, init)))
    const userSkillsApi = createUserSkillsApi(this.client)

    this.getSkillFavorites = userSkillsApi.getSkillFavorites
    this.setSkillFavorite = userSkillsApi.setSkillFavorite
    this.getSkillRatingSummary = userSkillsApi.getSkillRatingSummary
    this.setSkillRating = userSkillsApi.setSkillRating
    this.clearSkillRating = userSkillsApi.clearSkillRating
    this.listSkillComments = userSkillsApi.listSkillComments
    this.createSkillComment = userSkillsApi.createSkillComment
    this.deleteSkillComment = userSkillsApi.deleteSkillComment
    this.setSkillCommentReaction = userSkillsApi.setSkillCommentReaction
    this.setSkillIcon = userSkillsApi.setSkillIcon
    this.clearSkillIcon = userSkillsApi.clearSkillIcon
    this.listUserSkills = userSkillsApi.listUserSkills
    this.listAvailableSkills = userSkillsApi.listAvailableSkills
    this.getAvailableSkill = userSkillsApi.getAvailableSkill
    this.getAvailableSkillPackage = userSkillsApi.getAvailableSkillPackage
    this.getAvailableSkillPackageFile = userSkillsApi.getAvailableSkillPackageFile
    this.getUserSkill = userSkillsApi.getUserSkill
    this.createUserSkill = userSkillsApi.createUserSkill
    this.updateUserSkill = userSkillsApi.updateUserSkill
    this.deleteUserSkill = userSkillsApi.deleteUserSkill
    this.setProcessorSkillBinding = userSkillsApi.setProcessorSkillBinding
    this.setProcessorSkillBindingsBulk = userSkillsApi.setProcessorSkillBindingsBulk


    const userAgentsApi = createUserAgentsApi(this.client)
    this.listAvailableAgentTypes = userAgentsApi.listAvailableAgentTypes
    this.getProcessorAgentProfile = userAgentsApi.getProcessorAgentProfile
    this.replaceProcessorAgentProfile = userAgentsApi.replaceProcessorAgentProfile
    this.setProcessorAgentSurface = userAgentsApi.setProcessorAgentSurface
    this.setProcessorAgentBinding = userAgentsApi.setProcessorAgentBinding
    this.setProcessorAgentBindingsBulk = userAgentsApi.setProcessorAgentBindingsBulk

    const galleryLinkApi = createGalleryLinkApi({
      client: this.client,
      fetchWithAuth: (pathOrUrl, init) => this.fetchWithAuth(pathOrUrl, init),
      ensureResponseOk: (response, context) => this.ensureResponseOk(response, context),
    })
    this.getGalleryItems = galleryLinkApi.getGalleryItems
    this.getGalleryStats = galleryLinkApi.getGalleryStats
    this.getGallerySources = galleryLinkApi.getGallerySources
    this.deleteGalleryItem = galleryLinkApi.deleteGalleryItem
    this.getGalleryAssets = galleryLinkApi.getGalleryAssets
    this.deleteGalleryAsset = galleryLinkApi.deleteGalleryAsset
    this.uploadGalleryImage = galleryLinkApi.uploadGalleryImage
    this.uploadGalleryVideo = galleryLinkApi.uploadGalleryVideo
    this.uploadGalleryAudio = galleryLinkApi.uploadGalleryAudio
    this.uploadGalleryMedia = galleryLinkApi.uploadGalleryMedia
    this.uploadIdentityImage = galleryLinkApi.uploadIdentityImage
    this.downloadGalleryImage = galleryLinkApi.downloadGalleryImage
    this.getLinkPreview = galleryLinkApi.getLinkPreview
    this.getLinkPreviewStats = galleryLinkApi.getLinkPreviewStats
    this.clearLinkPreviewCache = galleryLinkApi.clearLinkPreviewCache
  }

  public warmRuntimeBaseUrl(): void {
    if (typeof window === 'undefined') return
    void this.getRuntimeBaseUrl().catch(() => {})
  }

  private applyResolvedRuntimeBaseUrl(baseURL: string): string {
    this._runtimeBaseUrl = baseURL
    if (typeof window !== 'undefined') {
      window.__KAIT_RUNTIME_CONFIG__ = {
        ...(window.__KAIT_RUNTIME_CONFIG__ || {}),
        apiBaseUrl: baseURL,
      }
    }
    this.client.defaults.baseURL = baseURL
    this.systemClient.defaults.baseURL = baseURL
    return baseURL
  }

  private async getRuntimeBaseUrl(): Promise<string> {
    if (this._runtimeBaseUrl) return this._runtimeBaseUrl
    if (this._runtimeBaseUrlPromise) return this._runtimeBaseUrlPromise

    this._runtimeBaseUrlPromise = (async () => {
      const configuredApiUrl = readRuntimeConfiguredApiBaseUrl() || ''

      if (typeof window !== 'undefined' && window.kaitDesktop?.isElectron === true) {
        try {
          const appInfo = await withTimeout(
            window.kaitDesktop.getAppInfo(),
            ELECTRON_APP_INFO_TIMEOUT_MS,
            'Electron app info'
          )
          const engineUrl = String(appInfo?.engineUrl || '').trim()
          if (engineUrl) {
            return this.applyResolvedRuntimeBaseUrl(toApiV1BaseUrl(engineUrl))
          }
        } catch (error) {
          console.warn('[API Client] Failed to resolve Electron engine URL, falling back to default API base', error)
        }
      }

      if (configuredApiUrl) {
        if (import.meta.env.DEV && shouldForceSameOriginApi(configuredApiUrl)) {
          return this.applyResolvedRuntimeBaseUrl(API_BASE_URL)
        }
        return this.applyResolvedRuntimeBaseUrl(toApiV1BaseUrl(configuredApiUrl))
      }

      return this.applyResolvedRuntimeBaseUrl(API_BASE_URL)
    })().catch((error) => {
      this._runtimeBaseUrl = null
      this._runtimeBaseUrlPromise = null
      throw error
    })

    return this._runtimeBaseUrlPromise
  }

  private _createClient(baseURL: string): AxiosInstance {
    const client = axios.create({
      baseURL,
      headers: {
        'Content-Type': 'application/json',
      },
    })

    // 요청 인터셉터: 토큰 Add
    client.interceptors.request.use(async (config: InternalAxiosRequestConfig) => {
      const token = this.readActiveToken()
      if (token) {
        config.headers.Authorization = `Bearer ${token}`
      }
      config.baseURL = this._runtimeBaseUrl ?? await this.getRuntimeBaseUrl()
      return config
    })

    // 응답 인터셉터: 에러 처리
    client.interceptors.response.use(
      (response: AxiosResponse) => response,
      async (error: unknown) => {
        const axiosError = error as { response?: { status: number }; config?: { url?: string; method?: string } }
        if (axiosError.response?.status === 401 || axiosError.response?.status === 403) {
          await this.handleAuthRejection(axiosError)
        }

        return Promise.reject(error)
      }
    )

    return client
  }

  private readActiveToken(): string | null {
    try {
      return syncLegacyActiveTokenFromRegistry()
    } catch {
      return localStorage.getItem('kait_token')
    }
  }

  private clearRejectedActiveToken(): void {
    const activeAccountId = readStoredActiveAuthAccountId()
    if (activeAccountId) {
      removeStoredAuthAccount(activeAccountId)
      return
    }
    localStorage.removeItem('kait_token')
  }

  private async verifyActiveToken(): Promise<'valid' | 'rejected' | 'unknown'> {
    if (!this._authCheckPromise) {
      this._authCheckPromise = this.fetchWithAuth('/auth/me', { method: 'GET' })
        .then((res) => {
          if (res.status === 200) return 'valid' as const
          if (res.status === 401 || res.status === 403) return 'rejected' as const
          return 'unknown' as const
        })
        .catch(() => 'unknown' as const)
        .finally(() => {
          this._authCheckPromise = null
        })
    }

    return this._authCheckPromise
  }

  private async handleAuthRejection(axiosError: { response?: { status: number }; config?: { url?: string; method?: string } }): Promise<void> {
    const token = this.readActiveToken()
    if (!token) {
      window.dispatchEvent(new CustomEvent('kait:auth-invalid'))
      return
    }

    const authStatus = await this.verifyActiveToken()
    if (authStatus === 'rejected') {
      this.clearRejectedActiveToken()
      window.dispatchEvent(new CustomEvent('kait:auth-invalid'))
      return
    }

    window.dispatchEvent(
      new CustomEvent('kait:api-unauthorized', {
        detail: {
          url: axiosError.config?.url,
          method: axiosError.config?.method,
          status: axiosError.response?.status,
          authStatus,
        },
      })
    )
  }

  private async resolveFetchUrl(pathOrUrl: string): Promise<string> {
    if (/^https?:\/\//i.test(pathOrUrl)) return pathOrUrl

    const baseURL = await this.getRuntimeBaseUrl()

    if (pathOrUrl.startsWith('/api/')) {
      if (shouldUseRelativeProxyUrlInDev(baseURL)) return pathOrUrl
      if (/^https?:\/\//i.test(baseURL)) {
        const origin = baseURL.replace(/\/api\/v1\/?$/, '')
        return `${origin}${pathOrUrl}`
      }
      return pathOrUrl
    }

    if (pathOrUrl.startsWith('/')) return `${baseURL}${pathOrUrl}`
    return `${baseURL}/${pathOrUrl}`
  }

  private buildFetchHeaders(headers?: HeadersInit, includeJsonContentType = false): Headers {
    const merged = new Headers(headers || {})
    const token = this.getToken()

    if (token && !merged.has('Authorization')) {
      merged.set('Authorization', `Bearer ${token}`)
    }
    if (includeJsonContentType && !merged.has('Content-Type')) {
      merged.set('Content-Type', 'application/json')
    }

    return merged
  }

  private async fetchWithAuth(
    pathOrUrl: string,
    init: RequestInit = {},
    options: { json?: boolean } = {}
  ): Promise<Response> {
    const resolvedUrl = await this.resolveFetchUrl(pathOrUrl)
    return fetch(resolvedUrl, {
      ...init,
      headers: this.buildFetchHeaders(init.headers, Boolean(options.json)),
    })
  }

  async cancelBrowserLoginOffer(executionId: string, requestId: string, signal?: AbortSignal): Promise<unknown> {
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
    if (!uuid.test(executionId) || !uuid.test(requestId)) throw new Error('Invalid browser login offer')
    const response = await this.fetchWithAuth(`/conversation/browser-auth/offers/${executionId}/${requestId}`, {
      method: 'DELETE', cache: 'no-store', redirect: 'error', signal,
    })
    if (!response.ok) throw new Error('Browser login offer cancellation unavailable')
    return response.json()
  }
  async listBrowserLoginOffers(sessionId: string, signal?: AbortSignal, anchor?: { executionId?: string; turnId?: string; origin?: string; requestId?: string }): Promise<unknown[]> {
    if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(sessionId)) return []
    const params = new URLSearchParams()
    if (anchor?.executionId) params.set('execution_id', anchor.executionId)
    if (anchor?.turnId) params.set('turn_id', anchor.turnId)
    if (anchor?.origin) params.set('origin', anchor.origin)
    if (anchor?.requestId) params.set('request_id', anchor.requestId)
    const query = params.size ? `?${params}` : ''
    const response = await this.fetchWithAuth(`/conversation/browser-auth/offers/${sessionId}${query}`, { cache: 'no-store', redirect: 'error', signal })
    if (!response.ok) throw new Error('Browser login offers unavailable')
    const data = await response.json()
    return Array.isArray(data?.offers) ? data.offers : []
  }
  async submitBrowserLogin(challengeId: string, sealForRecipient: (publicKeySpki: string, attemptId: string) => Promise<BrowserLoginEnvelope>, signal?: AbortSignal,
    card?: { sessionId: string; executionId: string; requestId: string; origin: string }): Promise<'retry' | 'verified' | 'saved' | 'aborted'> {
    const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i
    if (!uuid.test(challengeId) || (card && ![card.sessionId, card.executionId, card.requestId].every(id => uuid.test(id)))) return 'aborted'
    try {
      const browserAuth = '/conversation/browser-auth'
      const inputPath = card
        ? `${browserAuth}/offers/${card.sessionId}/${card.executionId}/${card.requestId}/${challengeId}/attempt?${new URLSearchParams({ origin: card.origin })}`
        : `${browserAuth}/${challengeId}/key`
      const endpoint = new URL(await this.resolveFetchUrl(inputPath), window.location.origin)
      const loopback = ['127.0.0.1', 'localhost', '[::1]'].includes(endpoint.hostname)
      if (endpoint.protocol !== 'https:' && !(endpoint.protocol === 'http:' && loopback)) return 'aborted'
      const token = this.getToken()
      if (!token) return 'aborted'
      if (signal?.aborted) return 'aborted'
      const opts = { cache: 'no-store', redirect: 'error', signal, headers: { Authorization: `Bearer ${token}` } } as const
      const keyResponse = await this.fetchWithAuth(endpoint.href, card ? { ...opts, method: 'POST' } : opts)
      if (!keyResponse.ok) return 'aborted'
      const { public_key_spki, attempt_id } = await keyResponse.json()
      const attemptId = card ? attempt_id : challengeId
      if (typeof attemptId !== 'string' || !uuid.test(attemptId) || (card && attemptId === challengeId)) return 'aborted'
      if (typeof public_key_spki !== 'string') return 'aborted'
      if (signal?.aborted || this.getToken() !== token) return 'aborted'
      const body = await sealForRecipient(public_key_spki, attemptId)
      if (signal?.aborted || this.getToken() !== token) return 'aborted'
      endpoint.pathname = card
        ? endpoint.pathname.replace(/\/offers\/[^/]+\/[^/]+\/[^/]+\/[^/]+\/attempt$/, `/${attemptId}/submit-login`)
        : endpoint.pathname.replace(/\/key$/, '/submit-login')
      if (!endpoint.pathname.endsWith(`/${attemptId}/submit-login`)) return 'aborted'
      endpoint.search = ''
      const response = await this.fetchWithAuth(endpoint.href, { ...opts, method: 'POST', body: JSON.stringify(body) }, { json: true })
      if (!response.ok) return 'aborted'
      const { status } = await response.json()
      return status === 'retry' || status === 'verified' || status === 'saved' ? status : 'aborted'
    } catch { return 'aborted' }
  }
  /**
   * Submit one sealed secret to its declared destination.
   *
   * Two round trips on purpose: the offer mints a key that only this server process can use, and
   * the value is sealed against it before it leaves the tab. The plaintext is never a request body
   * field, so a captured request has nothing readable in it and a replayed one is already spent.
   *
   * `anchor` is the turn this write is made on behalf of, and it is sent on both round trips: the
   * offer records it and the submit must present the same one. The server rejects a submit that
   * names a different turn, so a card cannot be spent outside the turn that declared it.
   */
  async submitSecret(
    destination: { kind: string; key: string },
    label: string | undefined,
    sealForRecipient: (publicKeySpki: string, keyId: string) => Promise<SecretEnvelope>,
    anchor: { executionId: string; turnId?: string },
    signal?: AbortSignal,
  ): Promise<'stored' | 'retry' | 'aborted'> {
    try {
      const token = this.getToken()
      if (!token) return 'aborted'
      if (signal?.aborted) return 'aborted'
      const opts = { cache: 'no-store', redirect: 'error', signal, headers: { Authorization: `Bearer ${token}` } } as const
      const anchorBody = { execution_id: anchor.executionId, turn_id: anchor.turnId ?? null }
      const offerResponse = await this.fetchWithAuth(
        '/conversation/secret/offers',
        { ...opts, method: 'POST', body: JSON.stringify(anchorBody) },
        { json: true },
      )
      if (!offerResponse.ok) return 'aborted'
      const { public_key_spki, key_id } = await offerResponse.json()
      if (typeof public_key_spki !== 'string' || typeof key_id !== 'string') return 'aborted'
      if (!/^[0-9a-f]{32}$/.test(key_id)) return 'aborted'
      if (signal?.aborted || this.getToken() !== token) return 'aborted'
      const envelope = await sealForRecipient(public_key_spki, key_id)
      if (signal?.aborted || this.getToken() !== token) return 'aborted'
      const response = await this.fetchWithAuth(
        `/conversation/secret/offers/${key_id}/submit`,
        {
          ...opts,
          method: 'POST',
          body: JSON.stringify({
            destination,
            envelope,
            label: label ?? null,
            anchor: anchorBody,
          }),
        },
        { json: true },
      )
      if (!response.ok) return 'aborted'
      const { status } = await response.json()
      return status === 'stored' || status === 'retry' ? status : 'aborted'
    } catch { return 'aborted' }
  }
  private async readResponseErrorDetail(response: Response): Promise<string> {
    try {
      const payload = await response.clone().json() as Record<string, unknown>
      const detail = payload.detail ?? payload.message ?? payload.error
      if (typeof detail === 'string' && detail.trim().length > 0) {
        return detail.trim()
      }
    } catch {
      // Ignore parse errors
    }

    const text = await response.text().catch(() => '')
    return text.trim()
  }

  private async ensureResponseOk(response: Response, context: string): Promise<void> {
    if (response.ok) return
    const detail = await this.readResponseErrorDetail(response)
    throw new Error(`${context}: ${response.status}${detail ? ` ${detail}` : ''}`)
  }

  private getStreamingOpsDeps(): StreamingOpsDeps {
    return {
      fetchWithAuth: (pathOrUrl, init, options) => this.fetchWithAuth(pathOrUrl, init, options),
      ensureResponseOk: (response, context) => this.ensureResponseOk(response, context),
    }
  }

  // ==================== 인증 ====================
  async login(email: string, password: string): Promise<LoginResponse> {
    const formData = new URLSearchParams()
    formData.append('username', email)
    formData.append('password', password)

    const response = await this.client.post<LoginResponse>('/auth/login', formData, {
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    })
    return response.data
  }

  async register(userData: RegisterData): Promise<User> {
    const response = await this.client.post<User>('/auth/register', userData)
    return response.data
  }

  async listSocialAuthProviders(): Promise<SocialAuthProviderInfo[]> {
    const response = await this.client.get<SocialAuthProvidersResponse>('/auth/social/providers')
    return response.data.providers || []
  }

  async completeConnectorOAuthCallback(code: string, state: string): Promise<void> {
    await this.client.get('/connectors/auth/universal-callback', {
      params: { code, state },
    })
  }

  async startSocialAuthLogin(provider: string, stateMetadata?: Record<string, string>): Promise<SocialAuthStartResponse> {
    const response = await this.client.post<SocialAuthStartResponse>(
      `/auth/social/${encodeURIComponent(provider)}/start-login`,
      {
        state_metadata: stateMetadata || {},
      }
    )
    return response.data
  }

  async getCurrentUser(): Promise<User> {
    const response = await this.client.get<User>('/auth/me')
    return sanitizeProfileImageField(response.data)
  }

  async updateCurrentUser(data: UpdateUserData): Promise<User> {
    const response = await this.client.put<User>('/auth/me', data)
    return sanitizeProfileImageField(response.data)
  }

  // SIWC is a client-local API, not generic provider OAuth. Never forward the
  // active owner bearer off loopback or through a redirect.
  async requestOpenAISiwc<T>(path: `/${string}`, signal: AbortSignal, body?: object): Promise<T> {
    const token = this.getToken()
    const base = new URL(await this.getRuntimeBaseUrl(), window.location.origin)
    if (!token || token !== this.getToken() || signal.aborted || base.protocol !== 'http:'
      || !['127.0.0.1', 'localhost'].includes(base.hostname) || !base.port
      || base.username || base.password || base.search || base.hash || !/^\/api\/v1\/?$/.test(base.pathname)
      || window.location.origin !== base.origin) throw new Error('local_same_origin_required')
    const response = await fetch(`${base.origin}/api/v1/providers/openai_siwc${path}`, {
      method: body === undefined ? 'GET' : 'POST', signal, redirect: 'error', cache: 'no-store',
      credentials: 'omit', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    })
    const data = await response.json()
    if (token !== this.getToken() || signal.aborted) throw new Error('owner_changed')
    if (!response.ok) throw new Error(typeof data?.detail?.code === 'string' ? data.detail.code : 'siwc_request_failed')
    return data as T
  }

  // ==================== User Environment Variables ====================
  async listUserEnv(): Promise<UserEnvVariable[]> {
    const response = await this.client.get<{ variables: UserEnvVariable[] }>('/users/me/env')
    return response.data.variables
  }

  async createUserEnv(data: CreateUserEnvData): Promise<UserEnvVariable> {
    const response = await this.client.post<UserEnvVariable>('/users/me/env', data)
    return response.data
  }

  async updateUserEnv(key: string, data: UpdateUserEnvData): Promise<UserEnvVariable> {
    const response = await this.client.put<UserEnvVariable>(`/users/me/env/${key}`, data)
    return response.data
  }

  async deleteUserEnv(key: string): Promise<void> {
    await this.client.delete(`/users/me/env/${key}`)
  }

  // ==================== Login Vault ====================
  // The Owner's saved site sign-ins. No endpoint here returns a plaintext password:
  // filling one into a browser is a recipient-only path that never routes through HTTP.
  async listVaultEntries(): Promise<VaultEntry[]> {
    const response = await this.client.get<VaultListData>('/users/me/vault')
    return response.data.entries
  }

  async upsertVaultEntry(data: VaultEntryUpsertData): Promise<VaultEntry> {
    const response = await this.client.put<VaultEntry>('/users/me/vault', data)
    return response.data
  }

  /**
   * Rename or describe a saved sign-in. The sealed secret is untouched.
   *
   * A name is the Owner's bookkeeping, so this never asks for the password again.
   */
  async patchVaultEntry(data: VaultEntryMetadataData): Promise<void> {
    await this.client.patch('/users/me/vault', data)
  }

  /**
   * Delete one saved sign-in.
   *
   * `credentialId` is the precise address and the one to use whenever an origin may hold more
   * than one account. `origin` remains for the one-account case, where the API deletes it only
   * if exactly one entry matches — with several it answers 409 rather than guessing.
   */
  async deleteVaultEntry(target: { credentialId: string } | { origin: string }): Promise<void> {
    const params = 'credentialId' in target
      ? { credential_id: target.credentialId }
      : { origin: target.origin }
    await this.client.delete('/users/me/vault', { params })
  }

  // ==================== User API Keys ====================
  async listAPIKeys(): Promise<APIKeyListData> {
    const response = await this.client.get<APIKeyListData>('/users/me/api-keys')
    return response.data
  }

  async createAPIKey(data: CreateAPIKeyData): Promise<CreateAPIKeyResponse> {
    const response = await this.client.post<CreateAPIKeyResponse>('/users/me/api-keys', data)
    return response.data
  }

  async updateAPIKey(keyId: string, data: UpdateAPIKeyData): Promise<UserAPIKey> {
    const response = await this.client.put<UserAPIKey>(`/users/me/api-keys/${keyId}`, data)
    return response.data
  }

  async deleteAPIKey(keyId: string): Promise<void> {
    await this.client.delete(`/users/me/api-keys/${keyId}`)
  }

  // ==================== AI Instances ====================
  async listAIInstances(skip = 0, limit = 100): Promise<AIInstance[]> {
    const response = await this.client.get<AIInstance[]>('/ai-instances/', { params: { skip, limit } })
    return response.data.map((item) => reconcileAIProfileImageResponse(item))
  }

  async getAIInstance(aiInstanceId: string): Promise<AIInstance> {
    const response = await this.client.get<AIInstance>(`/ai-instances/${aiInstanceId}`)
    return reconcileAIProfileImageResponse(response.data)
  }

  async createAIInstance(data: CreateAIInstanceData): Promise<AIInstance> {
    const response = await this.client.post<AIInstance>('/ai-instances/', sanitizeAIProfileImageRequest(data))
    return reconcileAIProfileImageResponse(response.data)
  }

  async updateAIInstance(aiInstanceId: string, data: UpdateAIInstanceData): Promise<AIInstance> {
    const response = await this.client.put<AIInstance>(`/ai-instances/${aiInstanceId}`, sanitizeAIProfileImageRequest(data))
    return reconcileAIProfileImageResponse(response.data)
  }

  async deleteAIInstance(aiInstanceId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/ai-instances/${aiInstanceId}`)
    return response.data
  }

  async favoriteAIInstance(aiInstanceId: string): Promise<AIInstance> {
    const response = await this.client.post<AIInstance>(`/ai-instances/${aiInstanceId}/favorite`)
    return reconcileAIProfileImageResponse(response.data)
  }

  async unfavoriteAIInstance(aiInstanceId: string): Promise<AIInstance> {
    const response = await this.client.delete<AIInstance>(`/ai-instances/${aiInstanceId}/favorite`)
    return reconcileAIProfileImageResponse(response.data)
  }

  async replaceFavoriteAIInstances(favoriteAIInstanceIds: string[]): Promise<AIInstance[]> {
    const response = await this.client.put<AIInstance[]>('/ai-instances/favorites', {
      favorite_ai_instance_ids: favoriteAIInstanceIds,
    })
    return response.data.map((item) => reconcileAIProfileImageResponse(item))
  }

  async updateAIInstancePipeline(aiInstanceId: string, pipelineGraph: PipelineGraph): Promise<AIInstance> {
    const asRecord = (value: unknown): Record<string, unknown> | null => (
      value && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : null
    )

    const normalizePipelineGraph = (rawPipeline: unknown): Record<string, unknown> => {
      const source = asRecord(rawPipeline) || {}
      const rawNodes = asRecord(source.nodes) || {}

      const nodes: Record<string, Record<string, unknown>> = {}
      Object.entries(rawNodes).forEach(([rawNodeId, rawNode]) => {
        const nodeId = rawNodeId.trim()
        const node = asRecord(rawNode)
        if (!nodeId || !node) return
        nodes[nodeId] = node
      })

      const nodeIds = Object.keys(nodes)
      if (nodeIds.length === 0) {
        throw new Error('Graph save blocked: pipeline has no nodes.')
      }

      const nodeIdSet = new Set(nodeIds)
      const validEdgeTypes = new Set([
        'linear',
        'conditional',
        'selective',
        'parallel',
        'cyclic',
        'await',
        'error',
        'interrupt',
        'routing',
      ])

      const toValidNodeId = (value: unknown): string | null => {
        if (typeof value !== 'string') return null
        const normalized = value.trim()
        if (!normalized) return null
        return nodeIdSet.has(normalized) ? normalized : null
      }

      const normalizedEdges = (Array.isArray(source.edges) ? source.edges : [])
        .map((rawEdge, index) => {
          const edge = asRecord(rawEdge)
          if (!edge) return null

          const sourceId = toValidNodeId(edge.source)
          const targetId = toValidNodeId(edge.target)
          if (!sourceId || !targetId) return null

          const rawType = typeof edge.type === 'string' ? edge.type.trim() : ''
          const edgeType = validEdgeTypes.has(rawType) ? rawType : 'linear'

          const edgeId = typeof edge.id === 'string' && edge.id.trim().length > 0
            ? edge.id.trim()
            : `edge_${index}`

          const nextEdge: Record<string, unknown> = {
            ...edge,
            id: edgeId,
            source: sourceId,
            target: targetId,
            type: edgeType,
          }

          const singleNodeFields = ['default_node_id', 'fallback_node_id', 'exit_node_id', 'merge_node_id']
          singleNodeFields.forEach((field) => {
            if (!(field in nextEdge)) return
            const candidate = toValidNodeId(nextEdge[field])
            if (candidate) {
              nextEdge[field] = candidate
            } else {
              delete nextEdge[field]
            }
          })

          if (Array.isArray(nextEdge.targets)) {
            const normalizedTargets = nextEdge.targets
              .map((candidate) => toValidNodeId(candidate))
              .filter((candidate): candidate is string => Boolean(candidate))
            if (normalizedTargets.length > 0) {
              nextEdge.targets = normalizedTargets
            } else {
              delete nextEdge.targets
            }
          }

          const routes = asRecord(nextEdge.routes)
          if (routes) {
            const normalizedRoutes: Record<string, unknown> = {}
            Object.entries(routes).forEach(([routeKey, routeValue]) => {
              if (!routeKey.trim()) return
              if (typeof routeValue === 'string') {
                const nodeId = toValidNodeId(routeValue)
                if (nodeId) normalizedRoutes[routeKey] = nodeId
                return
              }
              const routeObj = asRecord(routeValue)
              if (!routeObj) return
              const nodeId = toValidNodeId(routeObj.node_id)
              if (!nodeId) return
              normalizedRoutes[routeKey] = {
                ...routeObj,
                node_id: nodeId,
              }
            })
            if (Object.keys(normalizedRoutes).length > 0) {
              nextEdge.routes = normalizedRoutes
            } else {
              delete nextEdge.routes
            }
          }

          if (Array.isArray(nextEdge.conditions)) {
            const normalizedConditions = nextEdge.conditions
              .map((condition) => {
                const conditionObj = asRecord(condition)
                if (!conditionObj) return null
                const target = toValidNodeId(conditionObj.target)
                if (!target) return null
                return {
                  ...conditionObj,
                  target,
                }
              })
              .filter(
                (condition): condition is ({ target: string } & Record<string, unknown>) => Boolean(condition)
              )

            if (normalizedConditions.length > 0) {
              nextEdge.conditions = normalizedConditions
            } else {
              delete nextEdge.conditions
            }
          }

          return nextEdge
        })
        .filter((edge): edge is Record<string, unknown> => Boolean(edge))

      const rawEntry = typeof source.entry_node_id === 'string' ? source.entry_node_id.trim() : ''
      const preferredEntry = rawEntry && nodeIdSet.has(rawEntry) ? rawEntry : null
      const inferredEntry = nodeIds.find((nodeId) => {
        const node = nodes[nodeId]
        return node.is_entry === true || node.isEntry === true
      }) || null
      const entryNodeId = preferredEntry || inferredEntry || nodeIds[0]

      return {
        ...source,
        nodes,
        edges: normalizedEdges,
        entry_node_id: entryNodeId,
      }
    }

    const normalizedPipelineGraph = normalizePipelineGraph(pipelineGraph as unknown)
    const response = await this.client.put<AIInstance>(`/ai-instances/${aiInstanceId}/pipeline`, {
      pipeline_graph: normalizedPipelineGraph,
    })
    return reconcileAIProfileImageResponse(response.data)
  }

  async getAIInstanceCategoryTree(): Promise<TaxonomyTreeResponseDTO> {
    const response = await this.fetchWithAuth('/api/intelligence-taxonomy/instances/categories')
    await this.ensureResponseOk(response, 'Failed to fetch AI instance category tree')
    return response.json()
  }

  async searchAIInstancesByCategory(category: string, includeSubcategories = true): Promise<TaxonomyEntitySearchResponseDTO> {
    const params = new URLSearchParams({
      category,
      include_subcategories: includeSubcategories ? 'true' : 'false',
    })

    const response = await this.fetchWithAuth(`/api/intelligence-taxonomy/instances/search?${params}`)
    await this.ensureResponseOk(response, 'Failed to search AI instances by category')
    return response.json()
  }

  // ==================== AI Export/Import ====================
  /**
   * AI Instance를 JSON으로 Export
   * Self-Modifying AI 기반: AI가 자신의 "코드"(JSON)를 볼 수 있음
   *
   * @param includeProfileImage - true(기본): base64 포함(백업용), false: 제외(AIAnalyze용)
   */
  async exportAIInstance(
    aiInstanceId: string,
    includeSystemTools = false,
    includeProfileImage = true
  ): Promise<AIExportData> {
    const response = await this.client.get<AIExportData>(`/ai-instances/${aiInstanceId}/export`, {
      params: {
        include_system_tools: includeSystemTools,
        include_profile_image: includeProfileImage,
      },
    })
    return response.data
  }

  /**
   * Export된 JSON에서 AI Instance 가져오기
   */
  async importAIInstance(importRequest: AIImportRequest): Promise<AIImportResult> {
    const response = await this.client.post<AIImportResult>('/ai-instances/import', importRequest)
    return response.data
  }

  /**
   * Import 전 데이터 검증
   */
  async validateAIImport(exportData: AIExportData): Promise<AIExportValidationResult> {
    const response = await this.client.post<AIExportValidationResult>('/ai-instances/import/validate', exportData)
    return response.data
  }

  // ==================== Processors ====================
  async listProcessors(skip = 0, limit = 100): Promise<ProcessorUnit[]> {
    const response = await this.client.get<ProcessorUnit[]>('/processors/', { params: { skip, limit } })
    return response.data
  }

  async getProcessor(processorId: string): Promise<ProcessorUnit> {
    const response = await this.client.get<ProcessorUnit>(`/processors/${processorId}`)
    return response.data
  }


  async listProcessorConfigPresets(processorId: string): Promise<ProcessorConfigPresetCollection> {
    const response = await this.client.get<ProcessorConfigPresetCollection>(
      `/processors/${processorId}/config-presets`
    )
    return response.data
  }

  async createProcessorConfigPreset(
    processorId: string,
    name: string,
    config: Record<string, unknown>,
  ): Promise<ProcessorConfigPresetCollection> {
    const response = await this.client.post<ProcessorConfigPresetCollection>(
      `/processors/${processorId}/config-presets`,
      { name, config },
    )
    return response.data
  }

  async saveCurrentProcessorConfigPreset(
    processorId: string,
    presetId: string,
    config: Record<string, unknown>,
  ): Promise<ProcessorConfigPresetCollection> {
    const response = await this.client.put<ProcessorConfigPresetCollection>(
      `/processors/${processorId}/config-presets/${presetId}/save-current`,
      { config },
    )
    return response.data
  }

  async renameProcessorConfigPreset(
    processorId: string,
    presetId: string,
    name: string,
  ): Promise<ProcessorConfigPresetCollection> {
    const response = await this.client.patch<ProcessorConfigPresetCollection>(
      `/processors/${processorId}/config-presets/${presetId}`,
      { name },
    )
    return response.data
  }

  async activateProcessorConfigPreset(
    processorId: string,
    presetId: string,
  ): Promise<ProcessorConfigPresetActivationResult> {
    const response = await this.client.post<ProcessorConfigPresetActivationResult>(
      `/processors/${processorId}/config-presets/${presetId}/activate`
    )
    return response.data
  }

  async deleteProcessorConfigPreset(
    processorId: string,
    presetId: string,
  ): Promise<ProcessorConfigPresetCollection> {
    const response = await this.client.delete<ProcessorConfigPresetCollection>(
      `/processors/${processorId}/config-presets/${presetId}`
    )
    return response.data
  }

  async createProcessor(data: CreateProcessorData): Promise<ProcessorUnit> {
    const response = await this.client.post<ProcessorUnit>('/processors/', data)
    return response.data
  }

  /**
   * Copy one Processor into a new, independent Processor owned by the caller.
   *
   * The copy carries model config, hard-bound tools, skills/sub-agent approvals,
   * context filters and config presets, so a node pasted into another AI behaves
   * like the original instead of sharing one Processor with it.
   */
  async duplicateProcessor(
    processorId: string,
    data: DuplicateProcessorData = {}
  ): Promise<ProcessorUnit> {
    const response = await this.client.post<ProcessorUnit>(
      `/processors/${processorId}/duplicate`,
      data
    )
    return response.data
  }

  async updateProcessor(processorId: string, data: UpdateProcessorData): Promise<ProcessorUnit> {
    const response = await this.client.put<ProcessorUnit>(`/processors/${processorId}`, data)
    return response.data
  }

  async deleteProcessor(processorId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/processors/${processorId}`)
    return response.data
  }

  async listProcessorTypes(): Promise<ProcessorTypeInfo[]> {
    const response = await this.client.get<ProcessorTypeInfo[]>('/processors/types')
    // Polyfill deprecated fields (type/label) from backend fields (type_name/display_name)
    return response.data.map(info => ({
      ...info,
      type: info.type ?? info.type_name,
      label: info.label ?? info.display_name
    }))
  }

  async getProcessorManifest(processorType: string): Promise<ProcessorManifest> {
    const response = await this.client.get<ProcessorManifest>(`/processors/types/${processorType}/manifest`)
    const data = response.data
    return {
      ...data,
      type: data.type ?? data.type_name,
      label: data.label ?? data.display_name
    }
  }

  // ==================== UTCP Tools ====================
  async listTools(): Promise<UTCPTool[]> {
    const response = await this.client.get<UTCPTool[]>('/utcp/tools')
    return response.data
  }

  async getToolManifest(toolName: string): Promise<UTCPTool> {
    const response = await this.client.get<UTCPTool>(`/utcp/tools/${toolName}`)
    return response.data
  }

  async listToolCategories(): Promise<UTCPToolCategorySummary[]> {
    const response = await this.client.get<UTCPToolCategorySummary[]>('/utcp/categories')
    return response.data
  }

  async listToolCategoryTree(): Promise<UTCPToolCategoryTreeNode[]> {
    const response = await this.client.get<UTCPToolCategoryTreeNode[]>('/utcp/categories/tree')
    return response.data
  }

  // ==================== User Tools (Custom UTCP) ====================
  async listUserTools(category: string | null = null, isActive = true): Promise<UserTool[]> {
    const params: Record<string, unknown> = { is_active: isActive }
    if (category) params.category = category
    const response = await this.client.get<UserTool[] | UserToolListResponse>('/user/tools', { params })
    const payload = response.data
    if (Array.isArray(payload)) {
      return payload
    }
    if (payload && typeof payload === 'object' && Array.isArray(payload.tools)) {
      return payload.tools
    }
    return []
  }

  async getUserTool(toolId: string): Promise<UserTool> {
    const response = await this.client.get<UserTool>(`/user/tools/${toolId}`)
    return response.data
  }

  async createUserTool(toolData: CreateUserToolData): Promise<UserTool> {
    const response = await this.client.post<UserTool>('/user/tools', toolData)
    return response.data
  }

  async updateUserTool(toolId: string, toolData: UpdateUserToolData): Promise<UserTool> {
    const response = await this.client.put<UserTool>(`/user/tools/${toolId}`, toolData)
    return response.data
  }

  async deleteUserTool(toolId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/user/tools/${toolId}`)
    return response.data
  }

  async getToolMetadata(): Promise<Record<string, unknown>> {
    const response = await this.client.get<Record<string, unknown>>('/user/tools/metadata')
    return response.data
  }

  async validateUserToolDefinition(definition: UTCPTool): Promise<ToolValidationResult> {
    const response = await this.client.post<ToolValidationResult>('/user/tools/validate', { definition })
    return response.data
  }

  async testUserTool(params: {
    toolId?: string
    definition?: UTCPTool
    testInputs?: Record<string, unknown>
    clientSecrets?: Record<string, string>
  }): Promise<ToolTestResult> {
    const response = await this.client.post<ToolTestResult>('/user/tools/test', {
      tool_id: params.toolId,
      definition: params.definition,
      test_inputs: params.testInputs,
      client_secrets: params.clientSecrets,
    })
    return response.data
  }

  // ==================== Template Catalog (Unified System/Custom Templates) ====================
  async listTemplates(params: TemplateCatalogListParams = {}): Promise<TemplateCatalogEntry[]> {
    const requestParams: Record<string, unknown> = {}
    if (params.scope) requestParams.scope = params.scope
    if (params.family) requestParams.family = params.family
    if (params.status && params.status !== 'all') requestParams.status = params.status
    if (params.q) requestParams.q = params.q

    const response = await this.client.get<TemplateCatalogListResponse>('/templates', { params: requestParams })
    const payload = response.data
    return Array.isArray(payload?.templates) ? payload.templates : []
  }

  async listTemplateFamily(family: TemplateFamily, params: Omit<TemplateCatalogListParams, 'family'> = {}): Promise<TemplateCatalogEntry[]> {
    return this.listTemplates({ ...params, family })
  }

  async getTemplate(templateId: string): Promise<TemplateCatalogEntry> {
    const response = await this.client.get<TemplateCatalogEntry>(`/templates/${encodeURIComponent(templateId)}`)
    return response.data
  }

  async resolveTemplate(request: TemplateResolveRequest): Promise<TemplateResolveResponse> {
    const response = await this.client.post<TemplateResolveResponse>('/templates/resolve', request)
    return response.data
  }

  async createCustomTemplate(data: CustomTemplateCreate): Promise<CustomTemplateRecord> {
    const response = await this.client.post<CustomTemplateRecord>('/templates/custom', data)
    return response.data
  }

  async updateCustomTemplate(templateId: string, data: CustomTemplateUpdate): Promise<CustomTemplateRecord> {
    const customId = stripTemplateCatalogPrefix(templateId, TEMPLATE_CUSTOM_ID_PREFIX)
    const response = await this.client.patch<CustomTemplateRecord>(`/templates/custom/${customId}`, data)
    return response.data
  }

  async deleteCustomTemplate(templateId: string): Promise<{ success: boolean; message?: string }> {
    const customId = stripTemplateCatalogPrefix(templateId, TEMPLATE_CUSTOM_ID_PREFIX)
    const response = await this.client.delete<{ message?: string }>(`/templates/custom/${customId}`)
    return { success: true, message: response.data?.message }
  }

  async forkTemplate(templateId: string, data: TemplateForkRequest): Promise<CustomTemplateRecord> {
    const response = await this.client.post<CustomTemplateRecord>(`/templates/${encodeURIComponent(templateId)}/fork`, data)
    return response.data
  }

  async captureAIStateTemplate(
    aiInstanceId: string,
    data: TemplateCaptureAIStateRequest = {}
  ): Promise<CustomTemplateRecord> {
    const response = await this.client.post<CustomTemplateRecord>(
      `/templates/ai-instances/${aiInstanceId}/capture`,
      data
    )
    return response.data
  }

  async materializeTemplate(request: TemplateMaterializeRequest): Promise<TemplateMaterializeResponse> {
    const response = await this.client.post<TemplateMaterializeResponse>('/templates/materialize', request)
    return response.data
  }

  async promoteTemplateToSystem(
    templateId: string,
    request: TemplatePromoteSystemRequest = {}
  ): Promise<TemplatePromoteSystemResponse> {
    const response = await this.client.post<TemplatePromoteSystemResponse>(
      `/templates/${encodeURIComponent(templateId)}/promote-system`,
      request
    )
    return response.data
  }

  // ==================== User Tool Templates (legacy facade over Template Catalog tool_combo) ====================
  async listUserToolTemplates(category: string | null = null, isActive = true): Promise<UserToolTemplate[]> {
    const templates = await this.listTemplateFamily('tool_combo', {
      scope: 'all',
      status: isActive ? 'active' : 'archived',
    })
    const toolTemplates = templates.map(toUserToolTemplate)
    if (!category) return toolTemplates
    return toolTemplates.filter((template) => template.category === category)
  }

  async getUserToolTemplate(templateId: string): Promise<UserToolTemplate> {
    if (!templateId.includes(':')) {
      const response = await this.client.get<UserToolTemplate>(`/user/tool-templates/${templateId}`)
      return response.data
    }
    return toUserToolTemplate(await this.getTemplate(templateId))
  }

  async createUserToolTemplate(data: CreateUserToolTemplateData): Promise<UserToolTemplate> {
    const created = await this.createCustomTemplate({
      family: 'tool_combo',
      slug: normalizeTemplateSlug(data.name),
      name: data.name,
      category: data.category || 'general',
      description: data.description || null,
      tags: [],
      status: 'active',
      payload_schema_version: 1,
      payload: {
        tool_refs: data.tool_names || [],
        resolution_policy: 'allow_partial',
      },
    })
    return toUserToolTemplateFromCustomRecord(created)
  }

  async updateUserToolTemplate(templateId: string, data: UpdateUserToolTemplateData): Promise<UserToolTemplate> {
    if (templateId.startsWith(TEMPLATE_CUSTOM_ID_PREFIX)) {
      const updated = await this.updateCustomTemplate(templateId, {
        ...(data.name !== undefined ? { name: data.name } : {}),
        ...(data.category !== undefined ? { category: data.category } : {}),
        ...(data.description !== undefined ? { description: data.description } : {}),
        ...(data.is_active !== undefined ? { status: data.is_active ? 'active' : 'archived' } : {}),
        ...(data.tool_names !== undefined
          ? { payload: { tool_refs: data.tool_names, resolution_policy: 'allow_partial' } }
          : {}),
      })
      return toUserToolTemplateFromCustomRecord(updated)
    }

    if (templateId.startsWith(TEMPLATE_LEGACY_USER_TOOL_PREFIX)) {
      const legacyId = stripTemplateCatalogPrefix(templateId, TEMPLATE_LEGACY_USER_TOOL_PREFIX)
      const response = await this.client.put<UserToolTemplate>(`/user/tool-templates/${legacyId}`, data)
      return response.data
    }

    if (templateId.startsWith('system:')) {
      throw new Error('System templates are read-only. Fork the template before editing.')
    }

    const response = await this.client.put<UserToolTemplate>(`/user/tool-templates/${templateId}`, data)
    return response.data
  }

  async deleteUserToolTemplate(templateId: string): Promise<{ success: boolean; message?: string }> {
    if (templateId.startsWith(TEMPLATE_CUSTOM_ID_PREFIX)) {
      return this.deleteCustomTemplate(templateId)
    }
    if (templateId.startsWith(TEMPLATE_LEGACY_USER_TOOL_PREFIX)) {
      const legacyId = stripTemplateCatalogPrefix(templateId, TEMPLATE_LEGACY_USER_TOOL_PREFIX)
      const response = await this.client.delete<{ message?: string }>(`/user/tool-templates/${legacyId}`)
      return { success: true, message: response.data?.message }
    }
    if (templateId.startsWith('system:')) {
      throw new Error('System templates are read-only. Fork the template before deleting or editing.')
    }
    const response = await this.client.delete<{ message?: string }>(`/user/tool-templates/${templateId}`)
    return {
      success: true,
      message: response.data?.message,
    }
  }

  async resolveUserToolTemplate(templateId: string): Promise<UserToolTemplateResolveResult> {
    if (!templateId.includes(':')) {
      const response = await this.client.post<UserToolTemplateResolveResult>(`/user/tool-templates/${templateId}/resolve`)
      return response.data
    }

    const resolved = await this.resolveTemplate({ template_id: templateId, target_type: 'processor_unit' })
    const patch = resolved.patch_preview || {}
    const resolvedToolNames = Array.isArray(patch.resolved_tool_names)
      ? patch.resolved_tool_names.filter((item): item is string => typeof item === 'string')
      : Array.isArray(patch.allowed_tools)
        ? patch.allowed_tools.filter((item): item is string => typeof item === 'string')
        : []
    const missingToolNames = Array.isArray(patch.missing_tool_names)
      ? patch.missing_tool_names.filter((item): item is string => typeof item === 'string')
      : []

    return {
      template_id: templateId,
      resolved_tool_names: resolvedToolNames,
      missing_tool_names: missingToolNames,
      available_count: resolvedToolNames.length,
      missing_count: missingToolNames.length,
    }
  }

  /**
   * Magic Paste: cURL, OpenAPI, 자연어에서 UTCP 도구 자동 Create
   */
  async generateToolFromSource(
    source: string,
    serviceName: string | null = null,
    useLlm = true
  ): Promise<GenerateToolResponse> {
    const response = await this.client.post<GenerateToolResponse>('/tools/generate', {
      source,
      service_name: serviceName,
      use_llm: useLlm,
    })
    return response.data
  }

  async executeUtcpTool(toolName: string, inputs: Record<string, unknown>): Promise<ToolExecuteResult> {
    try {
      const response = await this.client.post<ToolExecuteResult>('/utcp/execute', {
        tool_name: toolName,
        inputs,
        parameters: inputs,
      })
      return response.data
    } catch (error) {
      if (axios.isAxiosError(error)) {
        const detail = error.response?.data?.detail
        const message = typeof detail === 'string' && detail.length > 0 ? detail : error.message
        return {
          success: false,
          output: null,
          error: message,
        }
      }
      throw error
    }
  }

  // ==================== Context Filters ====================
  async listFilters(): Promise<ContextFilter[]> {
    const response = await this.client.get<ContextFilter[]>('/filters/')
    return response.data
  }

  async listGroupedFilters(): Promise<GroupedFilters> {
    const response = await this.client.get<GroupedFilters>('/filters/grouped')
    return response.data
  }

  /**
   * 워크스페이스에서 파일명 패턴으로 Search files
   */
  async searchWorkspaceFiles(
    rootPath: string,
    filenames: string | string[],
    options: WorkspaceSearchOptions = {}
  ): Promise<WorkspaceSearchResult> {
    const response = await this.client.post<WorkspaceSearchResult>('/filters/workspace/search-files', {
      root_path: rootPath,
      filenames,
      max_depth: options.maxDepth ?? 10,
      case_sensitive: options.caseSensitive ?? false,
      exclude_patterns: options.excludePatterns ?? null,
    })
    return response.data
  }

  async listWorkspaceDirectory(path: string | null = null, options: ListDirectoryOptions = {}): Promise<DirectoryListing> {
    const params: { path?: string; t: number } & ListDirectoryOptions = {
      t: Date.now(),
      ...options,
    }
    if (path) params.path = path
    const response = await this.client.get<DirectoryListing>('/filters/workspace/list', { params })
    return response.data
  }

  async listWorkspaceDrives(): Promise<FileEntry[]> {
    const response = await this.client.get<FileEntry[]>('/filters/workspace/drives')
    return response.data
  }

  // ==================== Conversation (Chat) ====================
  async uploadConversationAttachment(
    file: File,
    options: { sessionId?: string | null; temporary?: boolean } = {}
  ): Promise<ConversationAttachmentUploadResponse> {
    const formData = new FormData()
    formData.append('file', file)
    const sessionId = typeof options.sessionId === 'string' ? options.sessionId.trim() : ''
    formData.append('temporary', String(options.temporary !== false))
    if (sessionId) formData.append('session_id', sessionId)

    const response = await this.client.post<ConversationAttachmentUploadResponse>(
      '/conversation/attachments/upload',
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    )
    return response.data
  }
  async listSessions(
    aiInstanceId: string,
    options?: {
      limit?: number
      offset?: number
      daysBack?: number
      includeDisplayMessageCounts?: boolean
      includeRuntimeSummary?: boolean
    }
  ): Promise<Session[]> {
    const response = await this.client.get<SessionListResponse>(`/conversation/sessions/${aiInstanceId}`, {
      params: {
        ...(typeof options?.limit === 'number' ? { limit: options.limit } : {}),
        ...(typeof options?.offset === 'number' ? { offset: options.offset } : {}),
        ...(typeof options?.daysBack === 'number' ? { days_back: options.daysBack } : {}),
        ...(typeof options?.includeDisplayMessageCounts === 'boolean'
          ? { include_display_message_counts: options.includeDisplayMessageCounts }
          : {}),
        ...(typeof options?.includeRuntimeSummary === 'boolean'
          ? { include_runtime_summary: options.includeRuntimeSummary }
          : {}),
      },
    })
    return response.data.sessions
  }

  async getSessionHistory(
    sessionId: string,
    optionsOrSignal?: SessionHistoryOptions | AbortSignal
  ): Promise<Message[]> {
    const options = optionsOrSignal instanceof AbortSignal
      ? { signal: optionsOrSignal }
      : (optionsOrSignal || {})
    const rawLimit = typeof options.limit === 'number'
      ? options.limit
      : DEFAULT_SESSION_HISTORY_OPEN_LIMIT
    const limit = Math.min(
      Math.max(1, Math.trunc(rawLimit)),
      MAX_SESSION_HISTORY_OPEN_LIMIT
    )
    const response = await this.client.get<Message[]>(`/conversation/history/${sessionId}`, {
      signal: options.signal,
      params: { limit },
    })
    const history = Array.isArray(response.data) ? response.data : []
    return history
  }

  async readConversationResult(messageId: string, resultId: string, signal?: AbortSignal): Promise<string> {
    return (await this.readConversationResultBlob(messageId, resultId, signal)).text()
  }

  async createConversationResultDownloadLink(messageId: string, resultId: string): Promise<{ url: string; filename: string }> {
    const response = await this.client.get<{ path: string; filename: string }>(
      `/conversation/messages/${encodeURIComponent(messageId)}/result/${encodeURIComponent(resultId)}/download-link`,
    )
    const path = String(response.data?.path || '')
    if (!path) throw new Error('Download link response did not include a path')
    // A mobile WebView cannot attach Authorization to a top-level download, so the
    // server issues a short-lived ticket URL that owns the authorization instead.
    const base = this.client.defaults.baseURL || API_BASE_URL
    const origin = typeof window === 'undefined' ? 'http://localhost' : window.location.origin
    return { url: new URL(path, new URL(base, origin).toString()).toString(), filename: String(response.data?.filename || '') }
  }

  async readConversationResultBlob(messageId: string, resultId: string, signal?: AbortSignal): Promise<Blob> {
    const response = await this.client.get<Blob>(
      `/conversation/messages/${encodeURIComponent(messageId)}/result/${encodeURIComponent(resultId)}`,
      { signal, responseType: 'blob' },
    )
    return response.data
  }

  async getMessageLongInputRange(
    messageId: string,
    options: MessageLongInputRangeOptions = {},
  ): Promise<MessageLongInputRangeResponse> {
    const offset = Math.max(0, Math.trunc(options.offset ?? 0))
    const maxChars = Math.min(Math.max(1, Math.trunc(options.maxChars ?? 12_000)), 60_000)
    const response = await this.client.get<MessageLongInputRangeResponse>(
      `/conversation/messages/${messageId}/long-input`,
      {
        signal: options.signal,
        params: {
          offset,
          max_chars: maxChars,
        },
      },
    )
    return response.data
  }

  async getSessionHistoryPageBefore(
    sessionId: string,
    options: SessionHistoryPageBeforeOptions
  ): Promise<SessionHistoryPageResponse> {
    const rawLimit = typeof options.limit === 'number'
      ? options.limit
      : DEFAULT_SESSION_HISTORY_PAGE_LIMIT
    const limit = Math.min(
      Math.max(1, Math.trunc(rawLimit)),
      MAX_SESSION_HISTORY_OPEN_LIMIT
    )
    const beforeMessageOrder = Math.max(1, Math.trunc(options.beforeMessageOrder))
    const response = await this.client.get<SessionHistoryPageResponse>(
      `/conversation/history/${sessionId}/page-before`,
      {
        signal: options.signal,
        params: {
          before_message_order: beforeMessageOrder,
          limit,
        },
      }
    )
    const page = response.data
    const items = Array.isArray(page?.items) ? page.items : []
    return {
      session_id: typeof page?.session_id === 'string' ? page.session_id : sessionId,
      items,
      limit,
      before_message_order: typeof page?.before_message_order === 'number'
        ? page.before_message_order
        : beforeMessageOrder,
      oldest_message_order: typeof page?.oldest_message_order === 'number'
        ? page.oldest_message_order
        : null,
      newest_message_order: typeof page?.newest_message_order === 'number'
        ? page.newest_message_order
        : null,
      next_before_message_order: typeof page?.next_before_message_order === 'number'
        ? page.next_before_message_order
        : null,
      has_more: Boolean(page?.has_more),
    }
  }

  async getSessionCollaboration(
    sessionId: string,
    options?: SessionCollaborationOptions
  ): Promise<SessionCollaborationResponse> {
    const historyLimit = Math.min(
      Math.max(1, Math.trunc(options?.historyLimit ?? 100)),
      MAX_SESSION_HISTORY_OPEN_LIMIT
    )
    const activityLimit = Math.min(Math.max(1, Math.trunc(options?.activityLimit ?? 50)), 100)
    const workerLimit = Math.min(Math.max(1, Math.trunc(options?.workerLimit ?? 20)), 20)
    const workerScanLimit = Math.min(Math.max(1, Math.trunc(options?.workerScanLimit ?? 240)), 1000)
    const response = await this.client.get<SessionCollaborationResponse>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/collaboration`,
      {
        signal: options?.signal,
        params: {
          history_limit: historyLimit,
          activity_limit: activityLimit,
          worker_limit: workerLimit,
          worker_scan_limit: workerScanLimit,
        },
      }
    )
    return response.data
  }

  async getSessionGenerateActivity(
    sessionId: string, taskIds: string[], signal: AbortSignal,
  ): Promise<Record<string, 'active' | 'terminal'>> {
    const params = new URLSearchParams()
    for (const id of taskIds) params.append('task_id', id)
    const response = await this.client.get<Record<string, 'active' | 'terminal'>>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/activity/generate`,
      { params, signal, timeout: 5_000 },
    )
    return response.data
  }

  async getSessionWorkerActivity(
    sessionId: string,
    options?: { limit?: number; scanLimit?: number; signal?: AbortSignal; timeout?: number }
  ): Promise<DelegatedWorkerActivityResponse> {
    const response = await this.client.get<DelegatedWorkerActivityResponse>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/activity/workers`,
      {
        signal: options?.signal,
        ...(typeof options?.timeout === 'number' ? { timeout: options.timeout } : {}),
        params: {
          ...(typeof options?.limit === 'number' ? { limit: options.limit } : {}),
          ...(typeof options?.scanLimit === 'number' ? { scan_limit: options.scanLimit } : {}),
        },
      }
    )
    return response.data
  }

  async getSessionObservedActors(
    sessionId: string,
    options?: { scanLimit?: number; signal?: AbortSignal }
  ): Promise<SessionObservedActorResponse> {
    const response = await this.client.get<SessionObservedActorResponse>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/activity/actors`,
      {
        signal: options?.signal,
        params: {
          ...(typeof options?.scanLimit === 'number' ? { scan_limit: options.scanLimit } : {}),
        },
      }
    )
    return response.data
  }

  async previewConversationTokens(
    data: ConversationTokenPreviewRequest,
    signal?: AbortSignal
  ): Promise<ConversationTokenPreviewResponse> {
    const response = await this.client.post<ConversationTokenPreviewResponse>(
      '/conversation/token-preview',
      data,
      { signal }
    )
    return response.data
  }

  async getSessionTokenLedger(
    sessionId: string,
    limit: number = 200,
    signal?: AbortSignal
  ): Promise<TokenLedgerHistoryResponse> {
    const response = await this.client.get<TokenLedgerHistoryResponse>(
      `/conversation/history/${sessionId}/token-ledger`,
      {
        params: { limit },
        signal,
      }
    )
    return response.data
  }

  async updateSession(sessionId: string, data: UpdateSessionData): Promise<Session> {
    const response = await this.client.put<Session>(`/conversation/sessions/${sessionId}`, data)
    return response.data
  }

  async updateSessionGoalLifecycle(
    sessionId: string,
    data: SessionGoalLifecycleRequest
  ): Promise<SessionGoalLifecycleResponse> {
    const response = await this.client.post<SessionGoalLifecycleResponse>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/goal`,
      data
    )
    return response.data
  }

  async getSessionPlanningProjection(sessionId: string): Promise<SessionPlanningProjectionResponse> {
    const response = await this.client.get<SessionPlanningProjectionResponse>(
      `/conversation/sessions/${encodeURIComponent(sessionId)}/planning`
    )
    return response.data
  }

  async getSessionGovernance(sessionId: string): Promise<GovernanceSessionAssignmentResponse> {
    const response = await this.client.get<GovernanceSessionAssignmentResponse>(`/governance/sessions/${sessionId}`)
    return response.data
  }

  async upsertSessionGovernance(
    sessionId: string,
    data: GovernanceSessionAssignmentUpsertRequest
  ): Promise<GovernanceSessionAssignmentResponse> {
    const response = await this.client.put<GovernanceSessionAssignmentResponse>(`/governance/sessions/${sessionId}`, data)
    return response.data
  }

  async disableSessionGovernance(sessionId: string): Promise<GovernanceSessionAssignmentResponse> {
    const response = await this.client.delete<GovernanceSessionAssignmentResponse>(`/governance/sessions/${sessionId}`)
    return response.data
  }

  async saveInterruptedMessage(data: SaveInterruptedMessageRequest): Promise<{ status: string; session_id: string }> {
    const response = await this.client.post<{ status: string; session_id: string }>(
      '/conversation/messages/save-interrupted',
      data
    )
    return response.data
  }

  async resumeFromCheckpoint(
    request: ResumeFromCheckpointRequest,
    onEvent: (data: SSEEvent) => void
  ): Promise<void> {
    return streamResumeFromCheckpointEvents(this.getStreamingOpsDeps(), request, onEvent)
  }

  async deleteSession(sessionId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/conversation/history/${sessionId}`)
    return response.data
  }

  async updateMessage(messageId: string, content: string): Promise<Message> {
    const response = await this.client.put<Message>(`/conversation/messages/${messageId}`, { content })
    return response.data
  }

  async deleteMessage(messageId: string): Promise<DeleteConversationMessageResponse> {
    const response = await this.client.delete<DeleteConversationMessageResponse>(`/conversation/messages/${messageId}`)
    return response.data
  }

  async deleteTurn(messageId: string): Promise<DeleteConversationMessageResponse> {
    const response = await this.client.delete<DeleteConversationMessageResponse>(`/conversation/turn/${messageId}`)
    return response.data
  }

  async resolveHitlDecision(
    resumeToken: string,
    approved: boolean,
    modifiedArgs: Record<string, unknown> | null = null,
    binding: HitlResolveBinding = {},
    /**
     * ASK answer payload for interrupt_type 'question'. Kept out of
     * modified_args on purpose — the backend replays modified_args as the tool's
     * arguments, so an answer placed there would be executed, not read.
     */
    answer: Record<string, unknown> | null = null
  ): Promise<HitlResolveResponse> {
    const response = await this.client.post<HitlResolveResponse>('/conversation/hitl/resolve', {
      resume_token: resumeToken,
      approved,
      modified_args: modifiedArgs,
      answer,
      session_id: binding.session_id,
      execution_id: binding.execution_id,
    })
    return response.data
  }

  // ==================== LLM Providers ====================
  async listProviders(): Promise<ProviderInfo[]> {
    const response = await this.systemClient.get<ProviderInfo[]>('/providers/')
    return response.data
  }

  async getProviderSchema(
    provider: string,
    model: string | null = null,
    authMode: string | null = null
  ): Promise<ProviderSchema> {
    const params: Record<string, string> = {}
    if (model) {
      params.model = model
    }
    if (authMode) {
      params.auth_mode = authMode
    }
    const response = await this.systemClient.get<ProviderSchema>(`/providers/${provider}/schema`, { params })
    return response.data
  }

  async listProviderCredentials(): Promise<ProviderCredentialsResponse> {
    const response = await this.client.get<ProviderCredentialsResponse>('/providers/credentials')
    return response.data
  }

  async startProviderOAuth(
    provider: string,
    profileId?: string | null,
    authMode?: string | null,
    intent?: 'connect' | 'add' | 'reauth' | null
  ): Promise<unknown> {
    const payload: Record<string, string> = {}
    if (profileId) {
      payload.profile_id = profileId
    }
    if (authMode) {
      payload.auth_mode = authMode
    }
    if (intent) {
      payload.intent = intent
    }
    const response = await this.client.post(`/providers/${provider}/oauth/start`, payload)
    return response.data
  }

  async pollProviderOAuth(provider: string, state: string): Promise<unknown> {
    const response = await this.client.post(`/providers/${provider}/oauth/device/poll`, { state })
    return response.data
  }

  async cancelProviderOAuth(provider: string, state: string): Promise<{ success: boolean; status: string }> {
    const response = await this.client.post(`/providers/${provider}/oauth/cancel`, { state })
    return response.data
  }

  async completeProviderOAuth(provider: string, state: string, redirectUrl: string): Promise<unknown> {
    const response = await this.client.post(`/providers/${provider}/oauth/complete`, {
      state,
      redirect_url: redirectUrl,
    })
    return response.data
  }

  async getProviderOAuthStatus(
    provider: string,
    authMode?: string | null,
    profileId?: string | null
  ): Promise<unknown> {
    const params: Record<string, string> = {}
    if (authMode) {
      params.auth_mode = authMode
    }
    if (profileId) {
      params.profile_id = profileId
    }
    const response = await this.client.get(`/providers/${provider}/oauth/status`, {
      params: Object.keys(params).length ? params : undefined,
    })
    return response.data
  }

  async getProviderOAuthProfiles(provider: string, authMode?: string | null): Promise<unknown> {
    const params = authMode ? { auth_mode: authMode } : undefined
    const response = await this.client.get(`/providers/${provider}/oauth/profiles`, { params })
    return response.data
  }

  async updateProviderOAuthProfile(
    provider: string,
    profileId: string,
    payload: import('./providerCredentials.contract').ProviderOAuthProfileUpdate,
    authMode?: string | null
  ): Promise<unknown> {
    const params = authMode ? { auth_mode: authMode } : undefined
    const response = await this.client.patch(
      `/providers/${provider}/oauth/profiles/${encodeURIComponent(profileId)}`,
      payload,
      { params }
    )
    return response.data
  }

  async disconnectProviderOAuth(
    provider: string,
    profileId?: string | null,
    authMode?: string | null
  ): Promise<{ success: boolean }> {
    const params: Record<string, string> = {}
    if (profileId) {
      params.profile_id = profileId
    }
    if (authMode) {
      params.auth_mode = authMode
    }
    const response = await this.client.delete<{ success: boolean }>(`/providers/${provider}/oauth`, { params })
    return response.data
  }

  // ==================== Node Schemas ====================
  async listNodeSchemas(): Promise<NodeSchemaInfo[]> {
    const response = await this.systemClient.get<NodeSchemaInfo[]>('/node-schemas/')
    return response.data
  }

  async getNodeSchema(nodeType: string): Promise<NodeSchema> {
    const response = await this.systemClient.get<NodeSchema>(`/node-schemas/${nodeType}`)
    return response.data
  }

  // ==================== Triggers ====================
  async listTriggers(aiInstanceId: string): Promise<TriggerListResponse> {
    const response = await this.client.get<TriggerListResponse>(`/triggers/ai-instances/${aiInstanceId}/triggers`)
    return response.data
  }

  async setTriggerGate(aiInstanceId: string, enabled: boolean): Promise<TriggerGateResponse> {
    const response = await this.client.put<TriggerGateResponse>(
      `/triggers/ai-instances/${aiInstanceId}/trigger-gate`,
      { enabled },
    )
    return response.data
  }

  async replaceTriggerDefinitions(aiInstanceId: string, triggers: Trigger[]): Promise<Trigger[]> {
    const response = await this.client.put<TriggerListResponse>(
      `/triggers/ai-instances/${aiInstanceId}/triggers`,
      { triggers },
    )
    return response.data.triggers
  }

  async getTriggerStatus(aiInstanceId: string, triggerId: string): Promise<TriggerStatus> {
    const response = await this.client.get<TriggerStatus>(
      `/triggers/ai-instances/${aiInstanceId}/triggers/${triggerId}`
    )
    return response.data
  }

  async fireTrigger(
    aiInstanceId: string,
    triggerId: string,
    payload: {
      user_input?: unknown
      input_type?: string | null
      attachments?: unknown[]
      session_id?: string
      world_session_id?: string
      extra?: Record<string, unknown>
      [key: string]: unknown
    } = {}
  ): Promise<FireTriggerResult> {
    const response = await this.client.post<FireTriggerResult>(
      `/triggers/ai-instances/${aiInstanceId}/triggers/${triggerId}/fire`,
      payload
    )
    return response.data
  }

  async reloadTriggers(aiInstanceId: string): Promise<ReloadTriggersResult> {
    const response = await this.client.post<ReloadTriggersResult>(
      `/triggers/ai-instances/${aiInstanceId}/triggers/reload`
    )
    return response.data
  }

  async emitEvent(topic: string, payload: Record<string, unknown> = {}): Promise<EmitEventResult> {
    const response = await this.client.post<EmitEventResult>('/triggers/events/emit', { topic, payload })
    return response.data
  }

  async getSchedulerStatus(): Promise<SchedulerStatus> {
    const response = await this.client.get<SchedulerStatus>('/triggers/scheduler/status')
    return response.data
  }

  async getEventBusSubscriptions(): Promise<EventBusSubscriptions> {
    const response = await this.client.get<EventBusSubscriptions>('/triggers/event-bus/subscriptions')
    return response.data
  }

  async getWebhookInfo(aiInstanceId: string, triggerId: string): Promise<WebhookInfo> {
    const response = await this.client.get<WebhookInfo>(`/webhooks/info/${aiInstanceId}/${triggerId}`)
    return response.data
  }

  async testWebhook(
    aiInstanceId: string,
    triggerId: string,
    payload: Record<string, unknown> = {}
  ): Promise<WebhookTestResult> {
    const response = await this.client.post<WebhookTestResult>(`/webhooks/test/${aiInstanceId}/${triggerId}`, payload)
    return response.data
  }

 // ==================== MCP Servers ====================
  async listMCPServers(): Promise<MCPServer[]> {
    const response = await this.client.get<MCPServersResponse>('/tools/mcp/servers')
    return response.data.servers.map((server) => sanitizeIconField(server))
  }

  async addMCPServer(serverConfig: MCPServerConfig): Promise<AddMCPServerResponse> {
    const response = await this.client.post<AddMCPServerResponse>('/tools/mcp/servers', serverConfig)
    return response.data
  }

  async syncMCPServer(serverId: string): Promise<{ success: boolean; toolCount: number; updatedCount: number; tools: MCPServerTool[] }> {
    const response = await this.client.post<{ success: boolean; toolCount: number; updatedCount: number; tools: MCPServerTool[] }>(
      `/tools/mcp/servers/${serverId}/sync`
    )
    return response.data
  }

  async updateMCPServer(
    serverId: string,
    data: { name?: string; description?: string; icon_url?: string }
  ): Promise<{ success: boolean; message?: string; [key: string]: unknown }> {
    const payload: { name?: string; description?: string; icon_url?: string | null } = { ...data }
    if ('icon_url' in payload && typeof payload.icon_url === 'string') {
      if (!payload.icon_url.trim()) {
        payload.icon_url = ''
      } else {
        payload.icon_url = sanitizeIconField({ icon_url: payload.icon_url }).icon_url || undefined
      }
    }

    const response = await this.client.patch<{ success: boolean; message?: string; [key: string]: unknown }>(
      `/tools/mcp/servers/${serverId}`,
      payload
    )
    return response.data
  }

  async removeMCPServer(serverId: string): Promise<{ success: boolean; deletedTools: number; message: string }> {
    const response = await this.client.delete<{ success: boolean; deletedTools: number; message: string }>(`/tools/mcp/servers/${serverId}`)
    return response.data
  }

  async testMCPConnection(provider: Record<string, unknown>): Promise<MCPTestResult> {
    const response = await this.client.post<MCPTestResult>('/tools/mcp/test', { provider })
    return response.data
  }

  async registerMCPTools(tools: Record<string, unknown>[]): Promise<{ success: boolean; registered: string[]; message: string }> {
    const response = await this.client.post<{ success: boolean; registered: string[]; message: string }>('/tools/mcp/register', { tools })
    return response.data
  }

  async bridgeToolApp(
    toolName: string,
    method: MCPAppBridgeMethod,
    params: Record<string, unknown> = {}
  ): Promise<MCPAppBridgeResponse> {
    const payload: MCPAppBridgeRequest = {
      tool_name: toolName,
      method,
      params,
    }
    const response = await this.client.post<MCPAppBridgeResponse>('/tools/apps/bridge', payload)
    return response.data
  }

  // Backward compatibility alias
  async bridgeMCPApp(
    toolName: string,
    method: MCPAppBridgeMethod,
    params: Record<string, unknown> = {}
  ): Promise<MCPAppBridgeResponse> {
    return this.bridgeToolApp(toolName, method, params)
  }

  async getToolAppState(
    toolName: string,
    key: string,
    namespace?: string
  ): Promise<MCPAppStateGetResponse> {
    const payload: MCPAppStateRequest = {
      tool_name: toolName,
      key,
      ...(namespace ? { namespace } : {}),
    }
    const response = await this.client.post<MCPAppStateGetResponse>('/tools/apps/state/get', payload)
    return response.data
  }

  async setToolAppState(
    toolName: string,
    key: string,
    value: unknown,
    namespace?: string
  ): Promise<MCPAppStateSetResponse> {
    const payload: MCPAppStateSetRequest = {
      tool_name: toolName,
      key,
      value,
      ...(namespace ? { namespace } : {}),
    }
    const response = await this.client.post<MCPAppStateSetResponse>('/tools/apps/state/set', payload)
    return response.data
  }

  async deleteToolAppState(
    toolName: string,
    key: string,
    namespace?: string
  ): Promise<MCPAppStateDeleteResponse> {
    const payload: MCPAppStateRequest = {
      tool_name: toolName,
      key,
      ...(namespace ? { namespace } : {}),
    }
    const response = await this.client.post<MCPAppStateDeleteResponse>('/tools/apps/state/delete', payload)
    return response.data
  }

  // Backward compatibility aliases
  async getMCPAppState(toolName: string, key: string, namespace?: string): Promise<MCPAppStateGetResponse> {
    return this.getToolAppState(toolName, key, namespace)
  }

  async setMCPAppState(
    toolName: string,
    key: string,
    value: unknown,
    namespace?: string
  ): Promise<MCPAppStateSetResponse> {
    return this.setToolAppState(toolName, key, value, namespace)
  }

  async deleteMCPAppState(toolName: string, key: string, namespace?: string): Promise<MCPAppStateDeleteResponse> {
    return this.deleteToolAppState(toolName, key, namespace)
  }

 // ==================== Runtime Flags ====================
  async getRuntimeFlags(): Promise<RuntimeFlags> {
    const response = await this.client.get<RuntimeFlags>('/system/runtime-flags')
    return response.data
  }

  async updateRuntimeFlags(data: RuntimeFlagsUpdate): Promise<RuntimeFlags> {
    const response = await this.client.put<RuntimeFlags>('/system/runtime-flags', data)
    return response.data
  }

  // ==================== Schema Validation (Edge Compatibility) ====================
  async checkEdgeCompatibility(
    aiInstanceId: string,
    sourceNodeId: string,
    targetNodeId: string,
    strict = false
  ): Promise<EdgeCompatibilityResult> {
    const response = await this.client.post<EdgeCompatibilityResult>(
      `/ai-instances/${aiInstanceId}/graph/check-compatibility`,
      {
        source: sourceNodeId,
        target: targetNodeId,
        source_node_id: sourceNodeId,
        target_node_id: targetNodeId,
        strict,
      }
    )
    return response.data
  }

  async getGraphNodeSchema(aiInstanceId: string, nodeId: string): Promise<NodeSchemaResult> {
    const response = await this.client.get<NodeSchemaResult>(
      `/ai-instances/${aiInstanceId}/graph/node/${nodeId}/schema`
    )
    return response.data
  }

  async validateAllEdgesSchema(aiInstanceId: string, strict = false): Promise<ValidateAllEdgesResult> {
    const response = await this.client.post<ValidateAllEdgesResult>(
      `/ai-instances/${aiInstanceId}/graph/validate-all-edges`,
      { strict }
    )
    return response.data
  }

  // ==================== Edge Types (Graph Metadata) ====================
  /**
   * 등록된 모든 엣지 타입 Info 반환
   * manifest 기반 동적 UI 구성에 사용
   */
  async listEdgeTypes(): Promise<EdgeTypesResponse> {
    const response = await this.client.get<EdgeTypesResponse>('/graph/edge-types')
    return response.data
  }

  /**
   * 특정 엣지 타입 상세 Info 반환
   */
  async getEdgeType(typeName: string): Promise<EdgeTypeInfo> {
    const response = await this.client.get<EdgeTypeInfo>(`/graph/edge-types/${typeName}`)
    return response.data
  }

  // ==================== Voice Providers ====================
  async listSTTProviders(): Promise<VoiceProviderSummary[]> {
    const response = await this.systemClient.get<VoiceProviderSummary[]>('/providers/stt/')
    return response.data
  }

  async listTTSProviders(): Promise<VoiceProviderSummary[]> {
    const response = await this.systemClient.get<VoiceProviderSummary[]>('/providers/tts/')
    return response.data
  }

  async getSTTProviderSchema(provider: string): Promise<ProviderSchema> {
    const response = await this.systemClient.get<ProviderSchema>(`/providers/stt/${provider}/schema`)
    return response.data
  }

  async getTTSProviderSchema(provider: string): Promise<ProviderSchema> {
    const response = await this.systemClient.get<ProviderSchema>(`/providers/tts/${provider}/schema`)
    return response.data
  }

  // ==================== AI Creator (Phase 6) ====================
  async createAIFromNaturalLanguage(request: CreateAIFromNLRequest): Promise<CreateAIFromNLResponse> {
    const response = await this.client.post<CreateAIFromNLResponse>('/ai-creator/create', request)
    return response.data
  }

  // ==================== Voice ====================
  async issueConversationSessionSeed(ttlSeconds = 300): Promise<ConversationSessionSeedResponse> {
    const response = await this.client.post<ConversationSessionSeedResponse>('/conversation/session-seed', null, {
      params: { ttl_seconds: ttlSeconds },
    })
    return response.data
  }

  async sendVoiceMessage(params: SendVoiceMessageParams): Promise<Response> {
    return sendVoiceMessageRequest(this.getStreamingOpsDeps(), params)
  }

  async sendVoiceObservation(payload: import('./bindingVoice.contract').VoiceObservationRequest): Promise<void> {
    return sendVoiceObservationRequest(this.getStreamingOpsDeps(), payload)
  }

  async resolveVoicePlaybackAck(payload: VoicePlaybackAckRequest): Promise<VoicePlaybackAckResponse> {
    const response = await this.client.post<VoicePlaybackAckResponse>('/conversation/voice/playback-ack', {
      playback_id: payload.playbackId,
      played_segment_ids: payload.playedSegmentIds,
      active_segment_id: payload.activeSegmentId ?? null,
      active_elapsed_ms: payload.activeElapsedMs ?? null,
      active_total_ms: payload.activeTotalMs ?? null,
    })
    return response.data
  }

  async getVoiceSLO(params?: { window?: number; sessionId?: string | null }): Promise<VoiceSLOSummary> {
    const response = await this.client.get<VoiceSLOSummary>('/conversation/voice/slo', {
      params: {
        window: params?.window ?? 50,
        session_id: params?.sessionId ?? undefined,
      },
    })
    return response.data
  }

  // 토큰 가져오기 (내부용)
  getToken(): string | null {
    return this.readActiveToken()
  }

  // ==================== Ephemeral Sessions ====================
  async testGraphStream(
    graph: PipelineGraph,
    inputData: Record<string, unknown>,
    userInput: string,
    onEvent: (event: SSEEvent) => void,
    sessionId: string | null = null
  ): Promise<void> {
    return streamGraphTestEvents(this.getStreamingOpsDeps(), graph, inputData, userInput, onEvent, sessionId)
  }

  async testGraphSync(
    graph: PipelineGraph,
    inputData: Record<string, unknown>,
    userInput: string
  ): Promise<GraphTestResult> {
    return new Promise((resolve, reject) => {
      let result: GraphTestResult | null = null

      this.testGraphStream(
        graph,
        inputData,
        userInput,
        (event) => {
          if (event.event === 'graph_test_complete') {
            result = event.data as GraphTestResult
          } else if (event.event === 'error') {
            const errorData = event.data as { error?: string }
            reject(new Error(errorData?.error || 'Unknown error'))
          }
        }
      )
        .then(() => {
          if (result) {
            resolve(result)
          } else {
            reject(new Error('No result received'))
          }
        })
        .catch(reject)
    })
  }

  async listEphemeralSessions(): Promise<EphemeralSession[]> {
    const response = await this.client.get<EphemeralSession[]>('/ephemeral/sessions')
    return response.data
  }

  async getEphemeralStats(): Promise<EphemeralStats> {
    const response = await this.client.get<EphemeralStats>('/ephemeral/stats')
    return response.data
  }

  async deleteEphemeralSession(sessionId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/ephemeral/sessions/${sessionId}`)
    return response.data
  }

  // ==================== Gallery AI Binding ====================
  async createGallerySession(ttlSeconds = 1800): Promise<EphemeralSession> {
    const response = await this.client.post<EphemeralSession>('/ephemeral/sessions', null, {
      params: { ttl_seconds: ttlSeconds, max_messages: 50 },
    })
    return response.data
  }

  async runGalleryQuery(params: GalleryQueryParams): Promise<void> {
    return streamGalleryQueryEvents(this.getStreamingOpsDeps(), params)
  }

  // ==================== Corpus (Neural Imprints) ====================
  async getNeuralImprints(processorId: string): Promise<NeuralImprint[]> {
    const response = await this.client.get<NeuralImprint[]>(`/corpus/${processorId}/imprints`)
    return response.data
  }

  async getContentProjectionNeuralImprints(processorId: string): Promise<NeuralImprint[]> {
    const response = await this.client.get<NeuralImprint[]>(
      `/corpus/${processorId}/imprints/projection/content`
    )
    return response.data
  }

  async createNeuralImprint(
    processorId: string,
    imprintData: CreateNeuralImprintData,
    options: CreateNeuralImprintOptions = {}
  ): Promise<NeuralImprint> {
    const { parentId, autoExtract = true } = options
    const params = new URLSearchParams()
    if (parentId) params.append('parent_id', parentId)
    if (!autoExtract) params.append('auto_extract', 'false')
    const queryString = params.toString()
    const url = `/corpus/${processorId}/imprints${queryString ? `?${queryString}` : ''}`
    const response = await this.client.post<NeuralImprint>(url, imprintData)
    return response.data
  }

  async getNeuralImprint(processorId: string, imprintId: string): Promise<NeuralImprint> {
    const response = await this.client.get<NeuralImprint>(`/corpus/${processorId}/imprints/${imprintId}`)
    return response.data
  }

  async updateNeuralImprint(
    processorId: string,
    imprintId: string,
    imprintData: Partial<CreateNeuralImprintData>
  ): Promise<NeuralImprint> {
    const response = await this.client.put<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}`,
      imprintData
    )
    return response.data
  }

  async deleteNeuralImprint(processorId: string, imprintId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(
      `/corpus/${processorId}/imprints/${imprintId}`
    )
    return response.data
  }

  async bulkMoveNeuralImprints(
    processorId: string,
    imprintIds: string[],
    targetFolderId: string | null
  ): Promise<BulkMoveImprintsResult> {
    const url = `/corpus/${processorId}/imprints/move`
    const payload = {
      imprint_ids: imprintIds,
      target_folder_id: targetFolderId,
    }

    try {
      const response = await this.client.post<BulkMoveImprintsResult>(url, payload)
      return response.data
    } catch (error) {
      if (axios.isAxiosError(error)) {
        const status = error.response?.status
        if (status === 404 || status === 405) {
          const fallbackResponse = await this.client.put<BulkMoveImprintsResult>(url, payload)
          return fallbackResponse.data
        }
      }
      throw error
    }
  }

  // Current backend capability: UTF-8 text/code documents only. Unsupported binary
  // or parser-dependent payloads fail with HTTP 415/corpus_import_unsupported.
  async uploadCorpusFile(
    processorId: string,
    file: File
  ): Promise<NeuralImprint> {
    const formData = new FormData()
    formData.append('file', file)

    const response = await this.client.post<NeuralImprint>(
      `/corpus/${processorId}/upload`,
      formData
    )
    return response.data
  }

  // ==================== Corpus Graph (지식 그래프) ====================
  async getCorpusGraph(processorId: string): Promise<CorpusGraphData> {
    const response = await this.client.get<CorpusGraphData>(`/corpus/${processorId}/graph`)
    return response.data
  }

  async getCorpusEdges(processorId: string): Promise<CorpusEdge[]> {
    const response = await this.client.get<CorpusEdge[]>(`/corpus/${processorId}/edges`)
    return response.data
  }

  async createCorpusEdge(processorId: string, edgeData: CreateCorpusEdgeData): Promise<CorpusEdge> {
    const response = await this.client.post<CorpusEdge>(`/corpus/${processorId}/edges`, edgeData)
    return response.data
  }

  async deleteCorpusEdge(processorId: string, edgeId: string): Promise<{ success: boolean }> {
    const response = await this.client.delete<{ success: boolean }>(`/corpus/${processorId}/edges/${edgeId}`)
    return response.data
  }

  async updateNodePosition(
    processorId: string,
    imprintId: string,
    position: { x: number; y: number }
  ): Promise<NeuralImprint> {
    const response = await this.client.put<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}/position`,
      position
    )
    return response.data
  }

  // ==================== Embedding Control ====================
  async toggleEmbedEnabled(
    processorId: string,
    imprintId: string,
    embedEnabled: boolean,
    cascade = false
  ): Promise<NeuralImprint> {
    const response = await this.client.put<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}/embed`,
      { embed_enabled: embedEnabled, cascade }
    )
    return response.data
  }

  async getEmbedStats(processorId: string): Promise<EmbedStats> {
    const response = await this.client.get<EmbedStats>(`/corpus/${processorId}/embed-stats`)
    return response.data
  }

  async getCorpusEmbeddingRuntime(processorId: string): Promise<CorpusEmbeddingRuntimeResponse> {
    const response = await this.client.get<CorpusEmbeddingRuntimeResponse>(
      `/corpus/${processorId}/embedding-runtime`
    )
    return response.data
  }

  async getRagScopesRuntime(
    processorId: string,
    aiInstanceId?: string | null
  ): Promise<RagScopesRuntimeResponse> {
    const response = await this.client.get<RagScopesRuntimeResponse>(
      `/corpus/${processorId}/rag-scopes`,
      // The session scope is partitioned per AI instance; omitting the id asks
      // for the global row, which is the pre-existing behaviour.
      { params: aiInstanceId ? { ai_instance_id: aiInstanceId } : undefined }
    )
    return response.data
  }

  async setRagScopeSetting(
    processorId: string,
    scope: 'corpus' | 'session' | 'repo',
    update: RagScopeSettingUpdate,
    aiInstanceId?: string | null
  ): Promise<RagScopesRuntimeResponse> {
    // The response is the fresh projection, so the surface never has to guess
    // whether the write landed or re-fetch to find out.
    const response = await this.client.put<RagScopesRuntimeResponse>(
      `/corpus/${processorId}/rag-scopes/${scope}`,
      update,
      { params: aiInstanceId ? { ai_instance_id: aiInstanceId } : undefined }
    )
    return response.data
  }

  async getCorpusAutoIndex(processorId: string): Promise<CorpusAutoIndexResponse> {
    const response = await this.client.get<CorpusAutoIndexResponse>(
      `/corpus/${processorId}/auto-index`
    )
    return response.data
  }

  async setCorpusAutoIndex(processorId: string, enabled: boolean): Promise<CorpusAutoIndexResponse> {
    const response = await this.client.put<CorpusAutoIndexResponse>(
      `/corpus/${processorId}/auto-index`,
      { enabled }
    )
    return response.data
  }

  async reindexAll(processorId: string): Promise<ReindexResult> {
    const response = await this.client.post<ReindexResult>(`/corpus/${processorId}/reindex`)
    return response.data
  }

  async reindexSingle(processorId: string, imprintId: string): Promise<NeuralImprint> {
    const response = await this.client.post<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}/reindex`
    )
    return response.data
  }

  async enableEmbedding(processorId: string, imprintId: string): Promise<NeuralImprint> {
    const response = await this.client.post<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}/enable`
    )
    return response.data
  }

  async disableEmbedding(processorId: string, imprintId: string): Promise<NeuralImprint> {
    const response = await this.client.post<NeuralImprint>(
      `/corpus/${processorId}/imprints/${imprintId}/disable`
    )
    return response.data
  }

  // ==================== File Browser ====================
  async listDirectory(path: string | null = null, options: ListDirectoryOptions = {}): Promise<DirectoryListing> {
    const params: { path?: string; t: number } & ListDirectoryOptions = {
      t: Date.now(),
      ...options,
    } // Cache busting + options
    if (path) params.path = path
    const response = await this.client.get<DirectoryListing>('/file-browser/list', { params })
    return response.data
  }

  async listDrives(): Promise<FileEntry[]> {
    const response = await this.client.get<FileEntry[]>('/file-browser/drives')
    return response.data
  }

  async validatePath(path: string): Promise<PathValidation> {
    const response = await this.client.post<PathValidation>('/file-browser/validate', null, {
      params: { path },
    })
    return response.data
  }

  async readFileContent(
    path: string,
    options: {
      noCache?: boolean
    } = {}
  ): Promise<FileContent> {
    const { noCache = true } = options
    const response = await this.client.get<FileContent>('/file-browser/content', {
      params: noCache ? { path, t: Date.now() } : { path },
    })
    return response.data
  }

  async readFileRawBlob(path: string, options: ReadFileRawOptions = {}): Promise<Blob> {
    const { noCache = true } = options
    const response = await this.client.get<Blob>('/file-browser/raw', {
      params: noCache ? { path, t: Date.now() } : { path },
      responseType: 'blob',
    })
    return response.data
  }

  async readFilePreviewPdfBlob(path: string, options: ReadFilePreviewPdfOptions = {}): Promise<Blob> {
    const { noCache = true } = options
    const response = await this.client.get<Blob>('/file-browser/preview/pdf', {
      params: noCache ? { path, t: Date.now() } : { path },
      responseType: 'blob',
    })
    return response.data
  }

  async writeFileContent(path: string, content: string): Promise<WriteFileResult> {
    const response = await this.client.post<WriteFileResult>('/file-browser/write', {
      path,
      content,
    })
    return response.data
  }

  async createFile(parentPath: string, name: string): Promise<CreateFileResult> {
    const response = await this.client.post<CreateFileResult>('/file-browser/create-file', {
      path: parentPath,
      name,
    })
    return response.data
  }

  async createFolder(parentPath: string, name: string): Promise<CreateFileResult> {
    const response = await this.client.post<CreateFileResult>('/file-browser/create-folder', {
      path: parentPath,
      name,
    })
    return response.data
  }

  async deleteItem(path: string): Promise<DeleteItemResult> {
    const response = await this.client.post<DeleteItemResult>('/file-browser/delete', { path })
    return response.data
  }

  async renameItem(path: string, newName: string): Promise<RenameItemResult> {
    const response = await this.client.post<RenameItemResult>('/file-browser/rename', {
      path,
      new_name: newName,
    })
    return response.data
  }

  async copyOrMoveItem(sourcePath: string, destPath: string, isMove = false): Promise<CopyMoveResult> {
    const response = await this.client.post<CopyMoveResult>('/file-browser/copy-move', {
      source_path: sourcePath,
      dest_path: destPath,
      is_move: isMove,
    })
    return response.data
  }

  // ==================== Generic HTTP Methods ====================
  public async get<T>(url: string, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    return this.client.get<T>(url, config)
  }

  public async post<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    return this.client.post<T>(url, data, config)
  }


  public async patch<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    return this.client.patch<T>(url, data, config)
  }

  public async put<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    return this.client.put<T>(url, data, config)
  }

  public async delete<T>(url: string, config?: AxiosRequestConfig): Promise<AxiosResponse<T>> {
    return this.client.delete<T>(url, config)
  }

  // ==================== Viewport ====================
  async createViewport(
    slotType: ViewportSlotType,
    config: Record<string, unknown> = {},
    options?: { sessionId?: string | null; signal?: AbortSignal | null }
  ): Promise<ViewportSession> {
    const sessionId = typeof options?.sessionId === 'string' ? options.sessionId.trim() : ''
    const response = await this.client.post<ViewportSession>('/viewport/sessions', {
      slot_type: slotType,
      config,
      ...(sessionId ? { session_id: sessionId } : {}),
    }, {
      timeout: 60000, // 60 seconds - Playwright browser startup can take time
      ...(options?.signal ? { signal: options.signal } : {}),
    })
    return response.data
  }

  async getSessionInfo(
    sessionId: string,
    ownerProfileId?: string | null,
    boundAiId?: string | null
  ): Promise<ViewportSession> {
    const owner = typeof ownerProfileId === 'string' ? ownerProfileId.trim() : ''
    const boundAi = typeof boundAiId === 'string' ? boundAiId.trim() : ''
    const params = owner || boundAi
      ? {
        ...(owner ? { owner_id: owner } : {}),
        ...(boundAi ? { bound_ai_id: boundAi } : {}),
      }
      : undefined
    const response = await this.client.get<ViewportSession>(`/viewport/sessions/${sessionId}`, { params })
    return response.data
  }

  async viewportAction(
    sessionId: string,
    action: string,
    params: Record<string, unknown> = {},
    ownerProfileId?: string | null,
    boundAiId?: string | null
  ): Promise<ViewportActionResult> {
    const owner = typeof ownerProfileId === 'string' ? ownerProfileId.trim() : ''
    const boundAi = typeof boundAiId === 'string' ? boundAiId.trim() : ''
    const queryParams = owner || boundAi
      ? {
        ...(owner ? { owner_id: owner } : {}),
        ...(boundAi ? { bound_ai_id: boundAi } : {}),
      }
      : undefined
    const response = await this.client.post<ViewportActionResult>(`/viewport/sessions/${sessionId}/action`, {
      action,
      params,
    }, { params: queryParams })
    return response.data
  }

  async closeViewport(
    sessionId: string,
    ownerProfileId?: string | null,
    boundAiId?: string | null
  ): Promise<{ success: boolean; message: string }> {
    const owner = typeof ownerProfileId === 'string' ? ownerProfileId.trim() : ''
    const boundAi = typeof boundAiId === 'string' ? boundAiId.trim() : ''
    const params = owner || boundAi
      ? {
        ...(owner ? { owner_id: owner } : {}),
        ...(boundAi ? { bound_ai_id: boundAi } : {}),
      }
      : undefined
    const response = await this.client.delete<{ success: boolean; message: string }>(
      `/viewport/sessions/${sessionId}`,
      { params }
    )
    return response.data
  }

  async listViewports(slotType: ViewportSlotType | null = null): Promise<ViewportListResponse> {
    const params = slotType ? { slot_type: slotType } : {}
    const response = await this.client.get<ViewportListResponse>('/viewport/sessions', { params })
    return response.data
  }

  async listViewportApps(): Promise<ViewportAppListResponse> {
    const response = await this.client.get<ViewportAppListResponse>('/viewport/apps')
    return response.data
  }

  async getViewportApp(appId: string): Promise<ViewportAppDetail> {
    const response = await this.client.get<ViewportAppDetail>(`/viewport/apps/${encodeURIComponent(appId)}`)
    return response.data
  }

  async listViewportAppVersions(appId: string): Promise<ViewportAppVersionsResponse> {
    const response = await this.client.get<ViewportAppVersionsResponse>(
      `/viewport/apps/${encodeURIComponent(appId)}/versions`
    )
    return response.data
  }

  async getViewportAppVersion(appId: string, version: number): Promise<ViewportAppVersionDetail> {
    const response = await this.client.get<ViewportAppVersionDetail>(
      `/viewport/apps/${encodeURIComponent(appId)}/versions/${version}`
    )
    return response.data
  }

  async deleteViewportApp(appId: string): Promise<ViewportAppDeleteResponse> {
    const response = await this.client.delete<ViewportAppDeleteResponse>(`/viewport/apps/${encodeURIComponent(appId)}`)
    return response.data
  }

  async getViewportAppCaptureSnapshot(token: string): Promise<ViewportAppCaptureSnapshot> {
    const response = await this.client.get<ViewportAppCaptureSnapshot>('/viewport/apps/capture-snapshot', {
      params: { token },
    })
    return response.data
  }

  async listViewportTerminalSessions(includeRuntime: boolean = true): Promise<ViewportTerminalSessionsResponse> {
    const response = await this.client.get<ViewportTerminalSessionsResponse>('/viewport/terminal-sessions', {
      params: { include_runtime: includeRuntime },
    })
    return response.data
  }

  async closeRuntimeTerminal(
    terminalId: string,
    force: boolean = false
  ): Promise<{ message: string; terminal_id: string }> {
    const query = force ? '?force=true' : ''
    const response = await this.fetchWithAuth(`/api/terminal/${encodeURIComponent(terminalId)}${query}`, {
      method: 'DELETE',
    })
    await this.ensureResponseOk(response, 'Failed to close runtime terminal')

    return response.json() as Promise<{ message: string; terminal_id: string }>
  }

  // ==================== Plugins ====================

  /**
   * List all registered plugins across all categories
   */
  async listPlugins(): Promise<PluginsResponse> {
    const response = await this.client.get<PluginsResponse>('/plugins/')
    return response.data
  }

  /**
   * List handler plugins only
   */
  async listHandlerPlugins(): Promise<PluginInfo[]> {
    const response = await this.client.get<PluginInfo[]>('/plugins/handlers')
    return response.data
  }

  /**
   * List direct provider plugins only
   */
  async listDirectPlugins(): Promise<PluginInfo[]> {
    const response = await this.client.get<PluginInfo[]>('/plugins/directs')
    return response.data
  }

  async listFilterPlugins(): Promise<PluginInfo[]> {
    const response = await this.client.get<PluginInfo[]>('/plugins/filters')
    return response.data
  }

  /**
   * Add a plugin path and discover plugins
   */
  async addPluginPath(path: string): Promise<PluginPathResponse> {
    const response = await this.client.post<PluginPathResponse>('/plugins/paths', { path })
    return response.data
  }

  /**
   * List all registered plugin paths
   */
  async listPluginPaths(): Promise<PluginPathsResponse> {
    const response = await this.client.get<PluginPathsResponse>('/plugins/paths')
    return response.data
  }

  /**
   * Refresh plugins from all registered paths
   */
  async refreshPlugins(): Promise<PluginPathResponse> {
    const response = await this.client.post<PluginPathResponse>('/plugins/refresh')
    return response.data
  }

  /**
   * Get detailed information about a specific plugin
   */
  async getPluginDetail(pluginType: 'handlers' | 'directs' | 'filters', typeName: string): Promise<{
    type_name: string
    manifest: Record<string, unknown>
    is_loaded: boolean
  }> {
    const response = await this.client.get(`/plugins/${pluginType}/${typeName}`)
    return response.data
  }

  async subscribeViewportStream(
    sessionId: string,
    onEvent: (data: SSEEvent) => void,
    signal?: AbortSignal,
    ownerProfileId?: string | null,
    boundAiId?: string | null
  ): Promise<void> {
    return subscribeViewportSessionEvents(this.getStreamingOpsDeps(), sessionId, onEvent, signal, ownerProfileId, boundAiId)
  }

  // ==================== Chromium Browser Live View ====================

  /**
   * Ask the owner's browser to start or stop sharing its screen.
   *
   * This is what lets a phone watch the browser the desktop is already showing. It carries
   * no new permission: the backend resolves the same authenticated controller as every other
   * browser command, so a caller who cannot command the browser cannot watch it either.
   */
  async setChromiumBrowserLiveView(
    viewportId: string,
    enabled: boolean,
    scope?: { ownerProfileId?: string | null; boundAiId?: string | null }
  ): Promise<{ success: boolean; error?: string; data?: Record<string, unknown> }> {
    const response = await this.client.post('/chromium-browser/' + encodeURIComponent(viewportId) + '/live-view', null, {
      params: {
        enabled,
        owner_profile_id: scope?.ownerProfileId || undefined,
        bound_ai_id: scope?.boundAiId || undefined,
      },
    })
    return response.data
  }

  /**
   * Send one tap to the owner's browser at frame pixel coordinates.
   *
   * Coordinates are the frame's own pixels, not normalized: the frame reports the size it
   * was captured at, so what the owner touched is what the page receives.
   */
  async clickChromiumBrowser(
    viewportId: string,
    x: number,
    y: number,
    scope?: { ownerProfileId?: string | null; boundAiId?: string | null; button?: string }
  ): Promise<{ success: boolean; error?: string }> {
    const response = await this.client.post('/chromium-browser/' + encodeURIComponent(viewportId) + '/click', null, {
      params: {
        x: Math.round(x),
        y: Math.round(y),
        button: scope?.button || 'left',
        owner_profile_id: scope?.ownerProfileId || undefined,
        bound_ai_id: scope?.boundAiId || undefined,
      },
    })
    return response.data
  }

  /** Type text into the owner's browser (a captcha answer or a form field). */
  async typeChromiumBrowser(
    viewportId: string,
    text: string,
    scope?: { ownerProfileId?: string | null; boundAiId?: string | null }
  ): Promise<{ success: boolean; error?: string }> {
    const response = await this.client.post('/chromium-browser/' + encodeURIComponent(viewportId) + '/type', null, {
      params: {
        text,
        owner_profile_id: scope?.ownerProfileId || undefined,
        bound_ai_id: scope?.boundAiId || undefined,
      },
    })
    return response.data
  }

  /** Read the owner's browser state (current url, title, connectivity). */
  async getChromiumBrowserState(
    viewportId: string,
    scope?: { ownerProfileId?: string | null; boundAiId?: string | null }
  ): Promise<{ success: boolean; error?: string; data?: Record<string, unknown> }> {
    const response = await this.client.get('/chromium-browser/' + encodeURIComponent(viewportId) + '/state', {
      params: {
        owner_profile_id: scope?.ownerProfileId || undefined,
        bound_ai_id: scope?.boundAiId || undefined,
      },
    })
    return response.data
  }

  // ==================== Binding AI APIs ====================

  /**
   * Binding Fill - AI가 빈 칸을 채움
   *
   * @param request Binding fill request
   * @returns Binding result with payload
   */
  async bindingFill(request: BindingFillRequest): Promise<BindingFillResponse> {
    const response = await this.client.post<BindingFillResponse>('/binding/fill', request)
    return response.data
  }

  /**
   * Binding Fill Stream - AI가 빈 칸을 채움 (스트리밍)
   */
  async bindingFillStream(
    request: BindingFillRequest,
    callbacks: BindingFillStreamCallbacks
  ): Promise<void> {
    return streamBindingFill(this.getStreamingOpsDeps(), request, callbacks)
  }

  /**
   * Binding Health Check
   */
  async bindingHealth(): Promise<{ status: string; version: string }> {
    const response = await this.client.get<{ status: string; version: string }>('/binding/health')
    return response.data
  }

}
export const apiClient = new KAITApiClient()
export default apiClient
