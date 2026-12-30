import {
  lazy,
  memo,
  Suspense,
  startTransition,
  useState,
  useEffect,
  useRef,
  useCallback,
  useMemo,
  type CSSProperties,
  type ReactNode,
  type FormEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import { createPortal } from 'react-dom'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import {
  X,
  Plus,
  PlugZap,
  Loader2,
  Unplug,
  Settings,
  Check,
  AlertCircle,
  HardDrive,
  Terminal,
  MessageSquare,
  User,
  Box,
  Search,
  Code2,
  Cpu,
  Eye,
  EyeOff,
} from 'lucide-react'
import apiClient, { type ConnectorCredentialField } from '../../api/client'
import type {
  ConnectorAuthCapability,
  ConnectorAvailability,
  ConnectorProviderHealth,
  ConnectorTokenResponse,
} from '../../api/integrationOps.contract'
import useStore from '../../stores/useStore'
import type { ConnectorProfileUseSiteContext } from '../../stores/uiStore'
import { useInterval, useTimeout } from '../../hooks/useTimeout'
import { getConnectorApiErrorMessage } from './shared/apiError'
import { resolveConnectorPresentation } from './shared/connectorLocalization'
import { useConnectorIconOwnsTile } from './shared/connectorIconTileMode'
import { ConnectorStatusToast } from './shared/ConnectorStatusToast'
import { useConnectorFeedback } from './shared/useConnectorFeedback'
import {
  hasAuthoritativeProviderVerification,
  isXbrushManualTokenConnector,
  projectConnectorsByProviderGroup,
  resolveConnectorConnectionPresentation,
  resolveConnectorProviderMetadata,
  resolveConnectorProviderSurfaceTier,
} from './shared/providerGrouping'
import {
  buildToolConnectorProfiles,
  getCapabilityGroupToolNames,
  getProfileToolLabel,
  getProfileToolNames,
  type ConnectorLike,
  type ToolConnectorProfile,
} from './shared/toolConnectorProjection'

import {
  aggregateConnectorToolExposure,
  applyExplicitToolExposure,
  getConnectorBulkExposureTarget,
  resolveEffectiveToolExposure,
  setToolExposureOverride,
  normalizeToolExposurePolicy,
  type ToolExposurePolicy,
  type ConnectorToolExposureState,
  type ToolExposureBindingDefault,
  type ToolExposureMode,
  type ToolExposureOverride,
} from './shared/toolExposurePolicy'
import { useProcessorToolExposurePolicy } from './shared/useProcessorToolExposurePolicy'
import DeviceMeshSuiteCard from './deviceMesh/DeviceMeshSuiteCard'
import { isDeviceMeshConnector, projectDeviceMeshSuite } from './deviceMesh/deviceMeshGrouping'
import { useTranslation } from '../../locales'
import { toRenderableProfileImageUrl } from '../../utils/profileImageGuard'
import { safeErrorType } from '../../utils/safeErrorType'
import { loadAIInstancesCached } from '../../resources/aiCatalogResource'
import LocalMcpRuntimePolicyPanel from './LocalMcpRuntimePolicyPanel'
import { useModalLifecycle } from '../ui/modalLifecycle'
import ConnectorPresetToolbar from './ConnectorPresetToolbar'
import { connectorPresetRepository } from './shared/connectorPresetRepository'
import { captureConnectorPresetDraft } from './shared/connectorPresetCapture'
import type { ConnectorPresetSnapshot } from './shared/connectorPresetDraft'
import type { ConnectorsModalProcessorToolBindingCallback } from '../../stores/uiStore'

import { invalidateToolDiscoveryCache } from '../../resources/toolDiscoveryResource'
import { refreshOAuthRegisteredToolsBestEffort } from './oauthToolRefresh'

import { finalizeOAuthPopupBlocked, scheduleOAuthPopupCloseFinality } from './oauthPopupCloseFinality'

import { consumeAcceptedOAuthErrorCallback } from './oauthCallbackFinality'

import {
  projectConnectorAuthPresentation,
  resolveOAuthCredentialRequirement,
  type AuthPresentationItem,
} from './authPresentation'


const ConnectorCredentialsModal = lazy(() => import('./ConnectorCredentialsModal'))
const ConnectorTokenModal = lazy(() => import('./ConnectorTokenModal'))
const ConnectorDetailsModal = lazy(() => import('./ConnectorDetailsModal'))
const GenerateConnectorPlatformModal = lazy(() => import('./GenerateConnectorPlatformModal'))
const FeedbackConnectorPanel = lazy(() => import('./FeedbackConnectorPanel'))
const WorldConnectorPlatformModal = lazy(() => import('./WorldConnectorPlatformModal'))
const EnvVarSaveDialog = lazy(() => import('./EnvVarSaveDialog'))
const FileSystemConnectorPanel = lazy(() => import('./FileSystemConnectorPanel'))
const ProviderNativeToolsPanel = lazy(() => import('./ProviderNativeToolsPanel'))
const ConnectorBindingDetailPanel = lazy(() => import('./ConnectorBindingDetailPanel'))
const TerminalConnectorPanel = lazy(() => import('./TerminalConnectorPanel'))
const MessengerConnectorPanel = lazy(() => import('./MessengerConnectorPanel'))

const ConnectorProfilesPanel = lazy(() => import('./ConnectorProfilesPanel'))

function ConnectorSecondaryFallback() {
  return (
    <div className="flex min-h-32 items-center justify-center text-ide-muted" role="status">
      <Loader2 size={22} className="animate-spin" />
    </div>
  )
}


function getProfileToolExposureBindingDefault(
  profile: ToolConnectorProfile,
): ToolExposureBindingDefault {
  const connectorType = String(
    profile.connector?.connector_type || profile.connector?.type || '',
  ).trim().toLowerCase()
  return connectorType === 'native' ? 'native' : 'external'
}

function ConnectorExposureBadge({
  state,
  className,
  onToggle,
  disabled = false,
}: {
  state: ConnectorToolExposureState
  className?: string
  // 카드 그리드에서 설정 화면을 열지 않고 커넥터 단위 접힘/펼침을 바로 전환한다.
  // 미지정 시 기존처럼 읽기 전용 상태 배지다.
  onToggle?: () => void
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const label = state === 'all-expanded'
    ? t('connectors.binding.exposureBadgeExpanded')
    : state === 'all-folded'
      ? t('connectors.binding.exposureBadgeFolded')
      : t('connectors.binding.exposureBadgeMixed')
  const title = state === 'all-expanded'
    ? t('connectors.binding.exposureStateExpanded')
    : state === 'all-folded'
      ? t('connectors.binding.exposureStateFolded')
      : t('connectors.binding.exposureStateMixed')
  const actionLabel = state === 'all-expanded'
    ? t('connectors.binding.exposureFoldAction')
    : t('connectors.binding.exposureExpandAction')

  const content = (
    <>
      {state === 'mixed' ? (
        <span className="connector-exposure-badge-icons" aria-hidden="true">
          <Eye size={10} />
          <EyeOff size={10} />
        </span>
      ) : state === 'all-expanded' ? (
        <Eye size={11} aria-hidden="true" />
      ) : (
        <EyeOff size={11} aria-hidden="true" />
      )}
      <span>{label}</span>
    </>
  )

  if (!onToggle) {
    return (
      <span
        className={clsx(
          'connector-exposure-badge',
          `connector-exposure-badge--${state}`,
          className,
        )}
        title={title}
        aria-label={title}
      >
        {content}
      </span>
    )
  }

  return (
    <button
      type="button"
      className={clsx(
        'connector-exposure-badge',
        'connector-exposure-badge--toggle',
        `connector-exposure-badge--${state}`,
        className,
      )}
      title={`${title} · ${actionLabel}`}
      aria-label={actionLabel}
      aria-pressed={state === 'mixed' ? 'mixed' : state === 'all-expanded'}
      disabled={disabled}
      onClick={(event) => {
        event.stopPropagation()
        onToggle()
      }}
    >
      {content}
    </button>
  )
}

/**
 * ConnectorsModal Types
 */
interface Connector {
  local_execution?: { transport: string; approval_required: boolean; approval_status?: string }
  id: string
  display_name?: string
  description?: string
  icon_url?: string
  is_custom?: boolean
  is_connected: boolean
  is_ready?: boolean
  status?: 'connected' | 'disconnected' | 'pending' | 'expired' | 'reauth_required' | 'invalid_config' | 'error' | string
  status_message?: string
  expires_at?: string
  auth_mode?: 'oauth2' | 'oauth1' | 'token' | 'bearer' | 'aksk_jwt' | 'none' | string
  selected_auth_mode?: string
  auth_capability?: ConnectorAuthCapability
  availability?: ConnectorAvailability
  available_auth_modes?: string[]
  auth_type?: 'oauth2' | 'token' | string
  connector_type?: string
  token_env?: string
  type?: string
  metadata?: Record<string, unknown>
  dynamic_client_registration?: Record<string, unknown>
  credential_fields?: ConnectorCredentialField[]
  provider_health?: ConnectorProviderHealth
}

interface ConnectorTool {
  name: string
  description?: string
  registered: boolean
}

interface CredentialsModalData {
  connector_id: string
  connector_name: string
  auth_mode?: string
  client_id_env?: string
  client_secret_env?: string
  redirect_uri_env?: string
  has_user_credentials?: boolean
  has_server_credentials?: boolean
  metadata?: Record<string, unknown>
  credential_fields?: ConnectorCredentialField[]
  auth_item?: AuthPresentationItem
}

interface TokenModalData {
  connector_id: string
  connector_name: string
  token_env?: string
  metadata?: Record<string, unknown>
  auth_purpose?: AuthPresentationItem['purpose']
}

interface EnvVarDialogData {
  connector_id: string
  connector_name: string
  token_env?: string
}

interface ApiError {
  response?: {
    status?: number
    data?: {
      detail?: string | {
        connector_id?: string
        connector_name?: string
        client_id_env?: string
        client_secret_env?: string
        redirect_uri_env?: string
        metadata?: Record<string, unknown>
        credential_fields?: ConnectorCredentialField[]
      }
    }
  }
}

interface OAuthCallbackToolRegistration {
  attempted?: boolean
  status?: string
  error_code?: string | null
  error?: string | null
}

interface OAuthCallbackData {
  type: 'oauth_callback'
  status: 'success' | 'error'
  connector: string
  connector_name?: string
  error?: string
  error_description?: string
  oauth_attempt_id?: string
  tool_registration?: OAuthCallbackToolRegistration | null
}

interface MessengerChannelSummary {
  channel_id?: string
  ai_instance_id?: string | null
}

interface AIInstanceSummary {
  ai_instance_id?: string
  profile_image_url?: string
}

interface ConnectorCardProps {
  connector: Connector
  connecting?: boolean
  onConnect?: (connectorId: string) => void
  onDisconnect?: (connectorId: string) => void
  onDetails: (connectorId: string) => void
  icon?: ReactNode
  tier?: ConnectorTier
  bindingMode?: boolean
  selectedToolCount?: number
  recommendedToolCount?: number
  exposureState?: ConnectorToolExposureState | null
  onToggleRecommended?: (connectorId: string) => void
  onToggleExposure?: (connectorId: string) => void
  exposureToggleDisabled?: boolean
}

type ConnectorTier = 'all' | 'native' | 'mcp' | 'external' | 'preview'
type ConnectorTierEntry = { connector: Connector; tier: Exclude<ConnectorTier, 'all'> }
const MESSENGER_CHANNEL_CONNECTOR_PREFIX = 'messenger-channel:'
const NATIVE_GENERATE_CONNECTOR_ID = 'native-generate'
const NATIVE_WORLD_CONNECTOR_ID = 'native-world'
const CONNECTOR_LIST_EAGER_CARD_COUNT = 18
const CONNECTOR_LIST_IDLE_BATCH_SIZE = 16
const CONNECTOR_LIST_IDLE_BATCH_DELAY_MS = 120

type ConnectorsModalMode = 'manage' | 'processor_tool_binding'

function isNativeGenerateConnectorId(connectorId: string): boolean {
  return connectorId === NATIVE_GENERATE_CONNECTOR_ID
}

function isNativeWorldConnectorId(connectorId: string): boolean {
  return connectorId === NATIVE_WORLD_CONNECTOR_ID
}

function isNativePlatformConnectorId(connectorId: string): boolean {
  return isNativeGenerateConnectorId(connectorId) || isNativeWorldConnectorId(connectorId)
}


function humanizeConnectorMetadataToken(value: string): string {
  return value
    .trim()
    .split(/[._-]+/)
    .filter(Boolean)
    .map((part) => part.length <= 4 ? part.toUpperCase() : `${part[0].toUpperCase()}${part.slice(1)}`)
    .join(' ')
}

function formatConnectorEndpoint(value: string): string {
  try {
    const parsed = new URL(value)
    const path = parsed.pathname === '/' ? '' : parsed.pathname.replace(/\/$/, '')
    return `${parsed.host}${path}`
  } catch {
    return value
  }
}

function isMessengerChannelConnectorId(connectorId: string): boolean {
  return connectorId.toLowerCase().startsWith(MESSENGER_CHANNEL_CONNECTOR_PREFIX)
}

function extractMessengerChannelId(connectorId: string): string | null {
  if (!isMessengerChannelConnectorId(connectorId)) return null
  const parts = connectorId.split(':')
  if (parts.length < 3) return null
  const channelId = parts[parts.length - 1]?.trim()
  return channelId || null
}

export function resolveAvailableAuthModes(connector: Connector): string[] {
  const projection = projectConnectorAuthPresentation(connector)
  if (projection.items.length > 0) {
    return projection.items.map((item) => item.legacyActionAlias)
  }
  return projection.issues.length > 0 ? [] : ['none']
}

export function isConnectorDefinitionSelectable(connector: Connector): boolean {
  if (typeof connector.availability?.selectable === 'boolean') {
    return connector.availability.selectable
  }
  return connector.is_ready !== false
}


// Only canonical local-MCP readiness messages are UI copy. Preserve arbitrary
// provider diagnostics verbatim rather than feeding backend text to translation.
export function resolveBindingConnectorStatusMessage(
  connector: Connector,
  t: ReturnType<typeof useTranslation>['t'],
): string | undefined {
  const message = connector.status_message
  if (connector.local_execution?.transport !== 'stdio') return message
  if (message === 'Execution approved; register tools'
    && connector.local_execution.approval_required === false) {
    return t('connectors.binding.executionApproved')
  }
  if (message === 'Local code execution approval required'
    && connector.local_execution.approval_required === true) {
    return t('connectors.binding.executionApprovalRequired')
  }
  if (message === 'Complete connector account authentication') {
    return t('connectors.binding.accountAuthenticationRequired')
  }
  if (message === 'MCP tools registered; task execution is verified separately') {
    return t('connectors.binding.toolsRegistered')
  }
  return message
}

function isEnabledConnectorCapability(value: unknown): boolean {
  return Boolean(
    value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    (value as Record<string, unknown>).enabled === true
  )
}

export function usesDynamicClientRegistration(connector: Connector | undefined): boolean {
  if (!connector) return false
  if (isEnabledConnectorCapability(connector.dynamic_client_registration)) return true

  const oauthSetup = connector.metadata?.oauth_setup
  if (!oauthSetup || typeof oauthSetup !== 'object' || Array.isArray(oauthSetup)) return false
  return isEnabledConnectorCapability(
    (oauthSetup as Record<string, unknown>).dynamic_client_registration
  )
}


export function isDirectCredentialsAuthMode(mode: string): boolean {
  return mode === 'aksk_jwt' || mode === 'static_credential_pair' || mode === 'coupang_hmac'
}

function isCredentiallessConnector(connector: Connector): boolean {
  return String(connector.auth_mode || connector.auth_type || '').trim().toLowerCase() === 'none'
}

function isRenderableConnectorImageUrl(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const normalized = value.trim()
  if (!normalized) return false
  return /^https?:\/\//.test(normalized) || normalized.startsWith('/') || normalized.startsWith('data:image/')
}

function getConnectorGlyph(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  if (!normalized || isRenderableConnectorImageUrl(normalized)) return null
  return normalized
}

/* Icon-less connectors get a store-style monogram tile (deterministic pastel
   gradient + initial) instead of the generic plug glyph. The 🔌 emoji is the
   legacy default marker, so it routes to the monogram too. */
const GENERIC_PLUG_GLYPH = '🔌'

function getConnectorMonogram(displayName: string): string {
  const trimmed = displayName.trim()
  if (!trimmed) return '?'
  return [...trimmed][0].toUpperCase()
}

function getConnectorMonogramHue(connectorId: string): number {
  let hash = 0
  for (let i = 0; i < connectorId.length; i += 1) {
    hash = ((hash * 31) + connectorId.charCodeAt(i)) >>> 0
  }
  return hash % 360
}

function getConnectorMonogramStyle(connectorId: string): CSSProperties {
  return { '--monogram-hue': String(getConnectorMonogramHue(connectorId)) } as CSSProperties
}

function areStringMapsEqual(
  previous: Record<string, string>,
  next: Record<string, string>
): boolean {
  if (previous === next) return true
  const previousKeys = Object.keys(previous)
  const nextKeys = Object.keys(next)
  if (previousKeys.length !== nextKeys.length) return false
  for (const key of previousKeys) {
    if (previous[key] !== next[key]) return false
  }
  return true
}

/**
 * Connector icon mapping (Legacy: moved to manifest)
 */
const CONNECTOR_ICONS: Record<string, string> = {}

/**
 * AddCustomConnectorForm
 */
function AddCustomConnectorForm({ onAdd, onCancel }: { onAdd: () => void; onCancel: () => void }) {
  const { t } = useTranslation()
  const [name, setName] = useState('')
  const [transport, setTransport] = useState<'sse' | 'http' | 'stdio'>('sse')
  const [url, setUrl] = useState('')
  const [command, setCommand] = useState('')
  const [args, setArgs] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const transportTypes = ['sse', 'http', 'stdio'] as const
  const transportIndex = transportTypes.indexOf(transport)

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!name) return alert(t('connectors.addCustom.nameRequired'))
    if (transport !== 'stdio' && !url) return alert(t('connectors.addCustom.urlRequired'))
    if (transport === 'stdio' && !command) return alert(t('connectors.addCustom.commandRequired'))

    setSubmitting(true)
    try {
      await apiClient.createConnectorDirect({
        display_name: name,
        transport,
        mcp_server_url: url,
        command,
        args: args.split(/\s+/).filter(Boolean),
        auth_type: 'none',
      })
      onAdd()
      } catch (err) {
      console.error(err)
      alert(t('connectors.addCustom.failed'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="connector-add-custom-overlay animate-in fade-in slide-in-from-top-2 duration-200">
        <div className="connector-add-custom-header">
          <h3 className="connector-add-custom-title">{t('connectors.addCustom.title')}</h3>
        <button onClick={onCancel} className="connector-add-custom-close btn-icon-xs"><X size={14} /></button>
      </div>
      <form onSubmit={handleSubmit} className="space-y-3">
        <div>
          <label className="connector-form-label">
            {t('connectors.addCustom.displayName')}
          </label>
          <input
            className="connector-form-input"
            value={name}
            onChange={e => setName(e.target.value)}
            placeholder={t('connectors.addCustom.displayNamePlaceholder')}
          />
        </div>
        <div>
          <label className="connector-form-label">
            {t('connectors.addCustom.transportType')}
          </label>
          <div
            className="segment-control connector-transport-segment"
            role="radiogroup"
            aria-label={t('connectors.addCustom.transportType')}
          >
            <span
              className="segment-slider"
              style={{
                width: 'calc((100% - 8px) / 3)',
                transform: `translateX(${transportIndex * 100}%)`,
              }}
            />
            {transportTypes.map((transportType) => (
              <button
                key={transportType}
                type="button"
                onClick={() => setTransport(transportType)}
                className={clsx(
                  'segment-option',
                  transport === transportType && 'segment-option--active'
                )}
                aria-pressed={transport === transportType}
              >
                {transportType.toUpperCase()}
              </button>
            ))}
          </div>
        </div>
        {transport !== 'stdio' ? (
          <div>
            <label className="connector-form-label">
              {t('connectors.addCustom.serverUrl')}
            </label>
            <input
              className="connector-form-input"
              value={url}
              onChange={e => setUrl(e.target.value)}
              placeholder="http://localhost:3000/sse"
            />
          </div>
        ) : (
          <>
            <div>
              <label className="connector-form-label">
                {t('connectors.addCustom.command')}
              </label>
              <input
                className="connector-form-input connector-form-input--monospace"
                value={command}
                onChange={e => setCommand(e.target.value)}
                placeholder="npx"
              />
            </div>
            <div>
              <label className="connector-form-label">
                {t('connectors.addCustom.arguments')}
              </label>
              <input
                className="connector-form-input connector-form-input--monospace"
                value={args}
                onChange={e => setArgs(e.target.value)}
                placeholder="-y @modelcontextprotocol/server-memory"
              />
            </div>
          </>
        )}
        <div className="connector-form-actions">
          <button type="button" onClick={onCancel} className="btn-secondary-sm">{t('common.cancel')}</button>
          <button type="submit" disabled={submitting} className="btn-primary-sm px-4">
            {submitting ? <Loader2 size={14} className="animate-spin" /> : <Plus size={14} />}
            <span>{t('connectors.addCustom.submit')}</span>
          </button>
        </div>
      </form>
    </div>
  )
}

/**
 * ConnectorsModal
 * Connector connect/manage modal (Zustand store based)
 */
export default function ConnectorsModal() {
  const { t } = useTranslation()
  const {
    error,
    success,
    notice,
    clearError,
    clearSuccess,
    clearNotice,
    showError,
    showSuccess,
    showNotice,
    clearAll,
  } = useConnectorFeedback()

  // ==================== Store State & Actions ====================
  const {
    closeConnectorsModal,
    connectorsModalMode,
    connectorsModalProcessorId,
    connectorsModalProcessorName,
    connectorsModalPresetDraft,
    connectorsModalConnectorProfileContext,
    connectorsModalProcessorToolBindingCallback,
    connectors,
    connectingId,
    allTools,
    pendingToolSelection,
    loadAllTools,
    replaceToolSelection,
    openToolBrowser,
  } = useStore((state) => ({
    closeConnectorsModal: state.closeConnectorsModal,
    connectorsModalMode: ((state as any).connectorsModalMode || 'manage') as ConnectorsModalMode,
    connectorsModalProcessorId: ((state as any).connectorsModalProcessorId || null) as string | null,
    connectorsModalProcessorName: ((state as any).connectorsModalProcessorName || null) as string | null,
    connectorsModalPresetDraft: state.connectorsModalPresetDraft,
    connectorsModalConnectorProfileContext: ((state as any).connectorsModalConnectorProfileContext || null) as ConnectorProfileUseSiteContext | null,
    connectorsModalProcessorToolBindingCallback: ((state as any).connectorsModalProcessorToolBindingCallback || null) as ConnectorsModalProcessorToolBindingCallback,
    connectors: state.connectors as Connector[],
    connectingId: state.connectingId,
    allTools: (((state as any).allTools || []) as any[]),
    pendingToolSelection: (((state as any).pendingToolSelection || []) as string[]),
    loadAllTools: (state as any).loadAllTools as ((force?: boolean) => Promise<any[]>),
    replaceToolSelection: (state as any).replaceToolSelection as ((toolNames: string[]) => void),
    openToolBrowser: (state as any).openToolBrowser as ((mode?: 'browse' | 'select', callback?: ((tools: string[]) => void) | null) => void),
  }), shallow)
  const isProcessorToolBindingMode = connectorsModalMode === 'processor_tool_binding'
  const [presetSnapshot, setPresetSnapshot] = useState<ConnectorPresetSnapshot | null>(connectorsModalPresetDraft)
  const [presetChanged, setPresetChanged] = useState(false)
  const [stagedExposure, setStagedExposure] = useState<ToolExposurePolicy | null>(null)
  const exposureIsStaged = isProcessorToolBindingMode && Boolean(connectorsModalPresetDraft)
  const [bindingSavePending, setBindingSavePending] = useState(false)

  const presetBindingRoot = useRef<HTMLDivElement>(null)
  useModalLifecycle({
    open: isProcessorToolBindingMode && Boolean(connectorsModalPresetDraft),
    containerRef: presetBindingRoot,
    trapFocus: true,
    onEscape: bindingSavePending ? undefined : closeConnectorsModal,
  })
  useEffect(() => {
    setPresetSnapshot(connectorsModalPresetDraft)
    setPresetChanged(false)
    setStagedExposure(null)
  }, [connectorsModalPresetDraft])
  const presetCatalog = useMemo(() => ({
    tools: allTools.map(tool => String(tool.name || tool.tool_name || '')).filter(Boolean),
    connectors: connectors.map(connector => connector.id),
  }), [allTools, connectors])
  const handlePresetDraftChange = useCallback((next: ConnectorPresetSnapshot, exposureStaged: boolean) => {
    setPresetSnapshot(next)
    setPresetChanged(true)
    setStagedExposure(exposureStaged && next.tool_exposure_policy ? normalizeToolExposurePolicy(next.tool_exposure_policy) : null)
    replaceToolSelection(next.allowed_tools)
  }, [replaceToolSelection])

  const toolExposureController = useProcessorToolExposurePolicy(
    isProcessorToolBindingMode && !connectorsModalPresetDraft?.tool_exposure_policy ? connectorsModalProcessorId : null,
  )

  const editorExposure = useMemo(() => connectorsModalPresetDraft?.tool_exposure_policy
    ? normalizeToolExposurePolicy(connectorsModalPresetDraft.tool_exposure_policy)
    : null, [connectorsModalPresetDraft])
  const exposurePolicy = stagedExposure || editorExposure || toolExposureController.policy
  const exposureDisabled = bindingSavePending || toolExposureController.loading || toolExposureController.saving
  const presetDraft = useMemo<ConnectorPresetSnapshot>(() => ({
    allowed_tools: pendingToolSelection,
    connector_settings: presetSnapshot?.connector_settings || {},
    tool_exposure_policy: exposurePolicy,
  }), [pendingToolSelection, presetSnapshot, exposurePolicy])
  const draftForSave = useMemo<ConnectorPresetSnapshot | undefined>(() => presetChanged || stagedExposure ? {
    ...presetDraft,
    tool_exposure_policy: stagedExposure ?? undefined,
  } : undefined, [presetChanged, stagedExposure, presetDraft])

  const updateToolExposurePolicy = useCallback((mutation: (current: ToolExposurePolicy) => ToolExposurePolicy) => {
    if (exposureDisabled) return
    if (!exposureIsStaged) return toolExposureController.updatePolicy(mutation)
    setStagedExposure(previous => normalizeToolExposurePolicy(mutation(previous || exposurePolicy)))
    return undefined
  }, [exposureDisabled, exposureIsStaged, exposurePolicy, toolExposureController.updatePolicy])

  const {
    loadConnectors,
    startOAuthConnect,
    completeOAuthConnect,
    completeOAuthError,
    cancelConnect,
    disconnectConnector,
  } = useMemo(() => {
    const state = useStore.getState()
    return {
      loadConnectors: state.loadConnectors,
      startOAuthConnect: state.startOAuthConnect,
      completeOAuthConnect: state.completeOAuthConnect,
      completeOAuthError: state.completeOAuthError,
      cancelConnect: state.cancelConnect,
      disconnectConnector: state.disconnectConnector,
    }
  }, [])

  // ==================== Local UI State ====================
  const [selectedConnectorId, setSelectedConnectorId] = useState<string | null>(null)
  const [settingsModalType, setSettingsModalType] = useState<'filesystem' | 'terminal' | 'messenger' | null>(null)
  const [messengerEditingChannelId, setMessengerEditingChannelId] = useState<string | null>(null)
  const [messengerFocusedAIInstanceId, setMessengerFocusedAIInstanceId] = useState<string | null>(null)
  const [activeTierScope, setActiveTierScope] = useState<ConnectorTier>('all')
  // Provider native tools live behind a dedicated bottom sidebar tab (they are
  // model features from the provider manifest, not connectors).
  const [providerNativeActive, setProviderNativeActive] = useState(false)

  // Setting Profiles are reusable connector-domain assets, not ConnectorDefinitions or Connections.
  const [configurationProfilesActive, setConfigurationProfilesActive] = useState(false)
  // 현재 바인딩 뷰 — 카탈로그 티어와 같은 문법의 하단 탭으로, 메인 패널을 전환한다.
  const [boundViewActive, setBoundViewActive] = useState(false)
  // 바인딩 모드의 커넥터 상세 — 모달 스택 대신 메인 패널 인플레이스 전환(목록→상세→뒤로).
  const [bindingDetailConnectorId, setBindingDetailConnectorId] = useState<string | null>(null)
  const [searchQuery, setSearchQuery] = useState('')
  const [showAddCustom, setShowAddCustom] = useState(false)
  const [connectorListReady, setConnectorListReady] = useState(false)
  const [connectorCardRenderLimit, setConnectorCardRenderLimit] = useState(CONNECTOR_LIST_EAGER_CARD_COUNT)
  const [messengerChannelIconByConnectorId, setMessengerChannelIconByConnectorId] = useState<Record<string, string>>({})
  const [messengerChannelAIInstanceByChannelId, setMessengerChannelAIInstanceByChannelId] = useState<Record<string, string>>({})

  const [credentialsModal, setCredentialsModal] = useState<CredentialsModalData | null>(null)
  const [tokenModal, setTokenModal] = useState<TokenModalData | null>(null)
  const [authModeModal, setAuthModeModal] = useState<{ connector: Connector; items: AuthPresentationItem[] } | null>(null)
  const [envVarDialog, setEnvVarDialog] = useState<EnvVarDialogData | null>(null)
  const popupWindowRef = useRef<Window | null>(null)
  const { set: startPopupCloseWatcher, clear: clearPopupCloseWatcher } = useInterval()
  const { set: scheduleConnectorReload, clear: clearConnectorReload } = useTimeout()
  const connectingIdRef = useRef<string | null>(null)
  const activeOAuthAttemptRef = useRef<{ connectorId: string; attemptId: string } | null>(null)
  const handledOAuthCallbacksRef = useRef<Set<string>>(new Set())
  const connectorListRevealFrameRef = useRef<number | null>(null)
  const connectorListRevealCommitFrameRef = useRef<number | null>(null)
  const connectorsRef = useRef<Connector[]>([])
  const messengerChannelAIInstanceByChannelIdRef = useRef<Record<string, string>>({})

  const clearOAuthPopupWatcher = useCallback(() => {
    clearPopupCloseWatcher()
    popupWindowRef.current = null
  }, [clearPopupCloseWatcher])

  const resolveConnectorDisplayName = useCallback(
    (connectorId: string, fallbackName?: string): string => {
      const connectedConnector = connectorsRef.current.find((c) => c.id === connectorId)
      if (connectedConnector) return resolveConnectorPresentation(connectedConnector, t).displayName
      return fallbackName || connectorId
    },
    [t]
  )

  const presentOAuthSuccess = useCallback(
    (
      connectorId: string,
      connectorName?: string,
      toolRegistration?: OAuthCallbackToolRegistration | null
    ) => {
      const displayName = resolveConnectorDisplayName(connectorId, connectorName)
      const matchedConnector = connectorsRef.current.find((c) => c.id === connectorId)
      const isDynamicOAuthConnector = usesDynamicClientRegistration(matchedConnector)

      const noTools = toolRegistration?.error_code === 'no_tools_discovered'
      if (noTools) {
        setSelectedConnectorId(connectorId)
        setEnvVarDialog(null)
        showError(t('connectors.feedback.connectedButRegistrationFailed', {
          name: displayName,
          error: `${t('connectorDetails.capabilities.emptyTitle')}. ${t('connectors.feedback.registrationFallback')}`,
        }), 9000)
        return
      }

      if (isDynamicOAuthConnector || connectorId === 'canva') {
        setSelectedConnectorId(connectorId)
        setEnvVarDialog(null)
        if (String(toolRegistration?.status || '') === 'error') {
          showError(
            t('connectors.feedback.connectedButRegistrationFailed', {
              name: displayName,
              error: toolRegistration?.error || t('connectors.feedback.registrationFallback'),
            }),
            9000
          )
          return
        }
        showSuccess(t('connectors.feedback.oauthConnected', { name: displayName }), 6000)
        return
      }

      showSuccess(t('connectors.feedback.oauthConnected', { name: displayName }), 4500)
      setEnvVarDialog({
        connector_id: connectorId,
        connector_name: connectorName || displayName,
        token_env: matchedConnector?.token_env,
      })
    },
    [resolveConnectorDisplayName, showError, showSuccess, t]
  )

  const finalizeOAuthSuccess = useCallback(
    async (
      connectorId: string,
      oauthAttemptId: string,
      connectorName?: string,
      toolRegistration?: OAuthCallbackToolRegistration | null
    ) => {
      const accepted = await completeOAuthConnect(connectorId, oauthAttemptId)
      if (!accepted) return false
      activeOAuthAttemptRef.current = null
      if (String(toolRegistration?.status || '') === 'registered') {
        refreshOAuthRegisteredToolsBestEffort({
          invalidateDiscoveryCache: invalidateToolDiscoveryCache,
          invalidateToolCache: () => useStore.getState().invalidateToolCache(),
          loadAllTools,
        })
      }
      presentOAuthSuccess(connectorId, connectorName, toolRegistration)
      return true
    },
    [completeOAuthConnect, loadAllTools, presentOAuthSuccess]
  )

  useEffect(() => {
    connectorsRef.current = connectors
  }, [connectors])

  useEffect(() => {
    connectingIdRef.current = connectingId
  }, [connectingId])

  useEffect(() => {
    messengerChannelAIInstanceByChannelIdRef.current = messengerChannelAIInstanceByChannelId
  }, [messengerChannelAIInstanceByChannelId])

  const selectedToolSet = useMemo(() => new Set((pendingToolSelection || []).filter(Boolean)), [pendingToolSelection])

  const connectorProfiles = useMemo(() => (
    buildToolConnectorProfiles(
      allTools as any[],
      connectors as ConnectorLike[],
      pendingToolSelection,
    )
  ), [allTools, connectors, pendingToolSelection])

  const connectorProfileByConnectorId = useMemo(() => {
    const index = new Map<string, ToolConnectorProfile>()
    for (const profile of connectorProfiles) {
      const connectorId = String(profile.connector?.id || '').trim()
      if (connectorId) index.set(connectorId, profile)
    }
    return index
  }, [connectorProfiles])


  const bindingDetailExposureProjection = useMemo(() => {
    if (!bindingDetailConnectorId) return null
    const profile = connectorProfileByConnectorId.get(bindingDetailConnectorId)
    if (!profile) return null
    const connectorKey = String(profile.connector?.id || bindingDetailConnectorId).trim()
    if (!connectorKey) return null
    const toolNames = getProfileToolNames(profile).filter((toolName) => selectedToolSet.has(toolName))
    const bindingDefault = getProfileToolExposureBindingDefault(profile)
    return {
      connectorKey,
      toolNames,
      bindingDefault,
      state: aggregateConnectorToolExposure(exposurePolicy, {
        connectorKey,
        toolNames,
        bindingDefault,
        boundToolNames: selectedToolSet,
      }),
    }
  }, [
    bindingDetailConnectorId,
    connectorProfileByConnectorId,
    selectedToolSet,
    exposurePolicy,
  ])

  const handleToggleBindingDetailExposure = useCallback(() => {
    if (!bindingDetailExposureProjection) return
    const target = getConnectorBulkExposureTarget(bindingDetailExposureProjection.state)
    void updateToolExposurePolicy((current) => applyExplicitToolExposure(current, {
      toolNames: bindingDetailExposureProjection.toolNames,
      target,
    }))
  }, [bindingDetailExposureProjection, updateToolExposurePolicy])

  // 카드 배지는 설정 화면의 도구별 상태를 상속으로 남기지 않는다. 선택된
  // 도구마다 접힘/펼침을 명시해야 설정 안에서 실제 전환으로 보인다.
  const handleToggleCardExposure = useCallback((connectorId: string) => {
    const profile = connectorProfileByConnectorId.get(connectorId)
    if (!profile) return
    const connectorKey = String(profile.connector?.id || connectorId).trim()
    if (!connectorKey) return
    const toolNames = profile.selectedToolNames.filter((toolName) => selectedToolSet.has(toolName))
    if (toolNames.length === 0) return
    const bindingDefault = getProfileToolExposureBindingDefault(profile)
    const state = aggregateConnectorToolExposure(exposurePolicy, {
      connectorKey,
      toolNames,
      bindingDefault,
      boundToolNames: selectedToolSet,
    })
    void updateToolExposurePolicy((current) => applyExplicitToolExposure(current, {
      toolNames,
      target: getConnectorBulkExposureTarget(state),
    }))
  }, [
    connectorProfileByConnectorId,
    selectedToolSet,
    exposurePolicy,
    updateToolExposurePolicy,
  ])

  const handleSetBindingDetailToolExposureOverride = useCallback((
    toolName: string,
    override: ToolExposureOverride,
  ) => {
    void updateToolExposurePolicy((current) => (
      setToolExposureOverride(current, toolName, override)
    ))
  }, [updateToolExposurePolicy])

  const selectedBindingConnectorCount = useMemo(() => {
    let count = 0
    for (const profile of connectorProfiles) {
      if (profile.selectedToolNames.length > 0) count += 1
    }
    return count
  }, [connectorProfiles])

  // 좌측 사이드바 "현재 바인딩" 독 — 커넥터별로 묶은 선택 도구 목록.
  // 레지스트리에서 사라진 stale 이름도 해제할 수 있도록 잔여 그룹으로 노출한다.
  const boundToolGroups = useMemo(() => {
    if (!isProcessorToolBindingMode) return [] as Array<{
      key: string
      displayName: string
      iconUrl: string | null
      connectorId: string | null
      exposureState: ConnectorToolExposureState | null
      items: Array<{ toolName: string; label: string; exposure: ToolExposureMode | null }>
    }>
    const covered = new Set<string>()
    const groups: Array<{
      key: string
      displayName: string
      iconUrl: string | null
      connectorId: string | null
      exposureState: ConnectorToolExposureState | null
      items: Array<{ toolName: string; label: string; exposure: ToolExposureMode | null }>
    }> = []
    for (const profile of connectorProfiles) {
      if (profile.selectedToolNames.length === 0) continue
      const connectorKey = String(profile.connector?.id || profile.id).trim()
      const bindingDefault = getProfileToolExposureBindingDefault(profile)
      const items = profile.selectedToolNames.map((toolName) => {
        covered.add(toolName)
        return {
          toolName,
          label: getProfileToolLabel(profile, toolName),
          exposure: resolveEffectiveToolExposure(exposurePolicy, {
            connectorKey,
            toolName,
            bindingDefault,
            isBound: true,
          }),
        }
      })
      groups.push({
        key: profile.id,
        displayName: profile.displayName,
        iconUrl: profile.iconUrl,
        connectorId: profile.connector?.id ? String(profile.connector.id) : null,
        exposureState: aggregateConnectorToolExposure(exposurePolicy, {
          connectorKey,
          toolNames: profile.selectedToolNames,
          bindingDefault,
          boundToolNames: selectedToolSet,
        }),
        items,
      })
    }
    const leftovers = (pendingToolSelection || []).filter((name) => Boolean(name) && !covered.has(name))
    if (leftovers.length > 0) {
      groups.push({
        key: '__unresolved__',
        displayName: t('connectors.binding.otherGroup'),
        iconUrl: null,
        connectorId: null,
        exposureState: null,
        items: leftovers.map((toolName) => ({ toolName, label: toolName, exposure: null })),
      })
    }
    return groups
  }, [
    connectorProfiles,
    isProcessorToolBindingMode,
    pendingToolSelection,
    selectedToolSet,
    t,
    exposurePolicy,
  ])

  const messengerConnectorIds = useMemo(
    () => connectors
      .map((connector) => connector.id)
      .filter((connectorId) => isMessengerChannelConnectorId(String(connectorId || ''))),
    [connectors]
  )

  useEffect(() => {
    if (messengerConnectorIds.length === 0) {
      setMessengerChannelIconByConnectorId((current) => (Object.keys(current).length === 0 ? current : {}))
      setMessengerChannelAIInstanceByChannelId((current) => (Object.keys(current).length === 0 ? current : {}))
      return
    }

    let disposed = false

    const hydrateMessengerChannelIcons = async () => {
      try {
        const [channelsResponse, aiInstancesRaw] = await Promise.all([
          apiClient.get('/connectors/messenger/channels') as Promise<{ data?: { channels?: MessengerChannelSummary[] } }>,
          loadAIInstancesCached() as Promise<AIInstanceSummary[]>,
        ])
        if (disposed) return

        const aiProfileImageById = new Map<string, string>()
        for (const aiInstance of aiInstancesRaw || []) {
          const aiInstanceId = typeof aiInstance.ai_instance_id === 'string' ? aiInstance.ai_instance_id : ''
          if (!aiInstanceId) continue
          const profileImageUrl = toRenderableProfileImageUrl(aiInstance.profile_image_url)
          if (!profileImageUrl) continue
          aiProfileImageById.set(aiInstanceId, profileImageUrl)
        }

        const aiInstanceByChannelId = new Map<string, string>()
        for (const channel of channelsResponse.data?.channels || []) {
          const channelId = typeof channel.channel_id === 'string' ? channel.channel_id : ''
          const aiInstanceId = typeof channel.ai_instance_id === 'string' ? channel.ai_instance_id : ''
          if (!channelId || !aiInstanceId) continue
          aiInstanceByChannelId.set(channelId, aiInstanceId)
        }
        const nextAIInstanceByChannelId = Object.fromEntries(aiInstanceByChannelId.entries()) as Record<string, string>
        setMessengerChannelAIInstanceByChannelId((current) =>
          areStringMapsEqual(current, nextAIInstanceByChannelId) ? current : nextAIInstanceByChannelId
        )

        const nextIconByConnectorId: Record<string, string> = {}
        for (const connectorId of messengerConnectorIds) {
          const channelId = extractMessengerChannelId(connectorId)
          if (!channelId) continue
          const aiInstanceId = aiInstanceByChannelId.get(channelId)
          if (!aiInstanceId) continue
          const profileImageUrl = aiProfileImageById.get(aiInstanceId)
          if (!profileImageUrl) continue
          nextIconByConnectorId[connectorId] = profileImageUrl
        }

        setMessengerChannelIconByConnectorId((current) =>
          areStringMapsEqual(current, nextIconByConnectorId) ? current : nextIconByConnectorId
        )
      } catch (err) {
        console.error('Failed to hydrate messenger channel connector icons:', err)
        if (!disposed) {
          setMessengerChannelIconByConnectorId((current) => (Object.keys(current).length === 0 ? current : {}))
          setMessengerChannelAIInstanceByChannelId((current) => (Object.keys(current).length === 0 ? current : {}))
        }
      }
    }

    void hydrateMessengerChannelIcons()
    return () => {
      disposed = true
    }
  }, [messengerConnectorIds])

  // ==================== Effects ====================

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.requestAnimationFrame !== 'function') {
      setConnectorListReady(true)
      return
    }

    connectorListRevealFrameRef.current = window.requestAnimationFrame(() => {
      connectorListRevealFrameRef.current = null
      connectorListRevealCommitFrameRef.current = window.requestAnimationFrame(() => {
        connectorListRevealCommitFrameRef.current = null
        startTransition(() => {
          setConnectorListReady(true)
        })
      })
    })

    return () => {
      if (connectorListRevealFrameRef.current !== null) {
        window.cancelAnimationFrame(connectorListRevealFrameRef.current)
        connectorListRevealFrameRef.current = null
      }
      if (connectorListRevealCommitFrameRef.current !== null) {
        window.cancelAnimationFrame(connectorListRevealCommitFrameRef.current)
        connectorListRevealCommitFrameRef.current = null
      }
    }
  }, [])

  useEffect(() => {
    loadConnectors()
  }, [loadConnectors])

  useEffect(() => {
    if (!isProcessorToolBindingMode) return
    void loadAllTools?.(false)
  }, [isProcessorToolBindingMode, loadAllTools])

  useEffect(() => {
    clearAll()
    return () => {
      clearAll()
    }
  }, [clearAll])

  useEffect(() => {
    const handleOAuthCallback = (payload: OAuthCallbackData) => {
      if (!payload || payload.type !== 'oauth_callback') return

      const oauthAttemptId = String(payload.oauth_attempt_id || '').trim()
      const activeAttempt = activeOAuthAttemptRef.current
      if (!oauthAttemptId || !activeAttempt || oauthAttemptId !== activeAttempt.attemptId) return

      const callbackConnectorId = String(payload.connector || '').trim()
      const connectorId = callbackConnectorId && callbackConnectorId !== 'unknown'
        ? callbackConnectorId
        : activeAttempt.connectorId
      if (connectorId !== activeAttempt.connectorId || handledOAuthCallbacksRef.current.has(oauthAttemptId)) return
      handledOAuthCallbacksRef.current.add(oauthAttemptId)

      clearOAuthPopupWatcher()

      if (payload.status === 'success') {
        void finalizeOAuthSuccess(
          connectorId,
          oauthAttemptId,
          payload.connector_name,
          payload.tool_registration,
        ).catch(() => {
          showError(t('connectors.feedback.syncFailed'), 6000)
        })
      } else {
        const detail = [payload.error, payload.error_description].filter(Boolean).join(' - ')
        if (!consumeAcceptedOAuthErrorCallback(
          { connectorId, oauthAttemptId },
          completeOAuthError,
        )) return
        activeOAuthAttemptRef.current = null
        showError(
          detail
            ? t('connectors.feedback.oauthFailedDetail', { detail })
            : t('connectors.feedback.oauthFailed'),
          6500
        )
      }
    }

    const handleMessage = (event: MessageEvent<OAuthCallbackData>) => {
      if (event.data?.type === 'oauth_callback') {
        handleOAuthCallback(event.data)
      }
    }

    const handleStorage = (event: StorageEvent) => {
      if (event.key !== 'kait_connector_oauth_callback') return
      const raw = event.newValue || event.oldValue
      if (!raw) return

      try {
        const parsed = JSON.parse(raw) as OAuthCallbackData
        handleOAuthCallback(parsed)
      } catch {
        return
      }
    }

    window.addEventListener('message', handleMessage)
    window.addEventListener('storage', handleStorage)
    return () => {
      clearOAuthPopupWatcher()
      window.removeEventListener('message', handleMessage)
      window.removeEventListener('storage', handleStorage)
    }
  }, [
    clearOAuthPopupWatcher,
    finalizeOAuthSuccess,
    completeOAuthError,
    showError,
    t,
  ])

  // ==================== Handlers ====================
  const connectConnectorByMode = useCallback(async (connector: Connector, item: AuthPresentationItem) => {
    const connectorDisplayName = resolveConnectorPresentation(connector, t).displayName
    const mode = item.legacyActionAlias
    if (mode === 'token') {
      setTokenModal({
        connector_id: connector.id,
        connector_name: connectorDisplayName,
        token_env: connector.token_env,
        metadata: connector.metadata,
        auth_purpose: item.purpose,
      })
      return
    }

    const isDirectCredentialsMode = isDirectCredentialsAuthMode(mode)
    const hasDynamicClientRegistration = item.mode
      ? item.mode.application_ownership === 'dynamic_registration'
      : mode === 'oauth2' && usesDynamicClientRegistration(connector)

    const openCredentialsModal = (credentialStatus?: Record<string, any>) => {
      setCredentialsModal({
        connector_id: credentialStatus?.connector_id || connector.id,
        connector_name: credentialStatus?.connector_name || connectorDisplayName,
        auth_mode: credentialStatus?.auth_mode || mode,
        client_id_env: credentialStatus?.client_id_env,
        client_secret_env: credentialStatus?.client_secret_env,
        redirect_uri_env: credentialStatus?.redirect_uri_env,
        has_user_credentials: Boolean(credentialStatus?.has_user_credentials),
        has_server_credentials: Boolean(credentialStatus?.has_server_credentials),
        metadata: credentialStatus?.metadata || connector.metadata,
        credential_fields: credentialStatus?.credential_fields || connector.credential_fields,
        auth_item: item,
      })
    }

    if (mode === 'oauth2' || isDirectCredentialsMode) {
      try {
        const credentialStatus = await apiClient.getConnectorCredentialsStatus(connector.id)
        const hasUserCredentials = Boolean(credentialStatus?.has_user_credentials)
        const hasServerCredentials = Boolean(credentialStatus?.has_server_credentials)
        const hasUserRedirectUri = Boolean((credentialStatus as any)?.has_user_redirect_uri)
        const hasServerRedirectUri = Boolean((credentialStatus as any)?.has_server_redirect_uri)
        const needsRedirectUri =
          mode === 'oauth2' &&
          Boolean((credentialStatus as any)?.redirect_uri_env) &&
          !hasUserRedirectUri &&
          !hasServerRedirectUri

        if (isDirectCredentialsMode) {
          if (!hasUserCredentials && !hasServerCredentials) {
            openCredentialsModal(credentialStatus as Record<string, any>)
            return
          }
          await loadConnectors({ force: true })
          return
        }

        const credentialRequirement = resolveOAuthCredentialRequirement({
          item,
          usesDynamicClientRegistration: hasDynamicClientRegistration,
          hasServerCredentials,
          hasUserCredentials,
          needsRedirectUri,
        })
        if (credentialRequirement === 'open_own_oauth_app') {
          openCredentialsModal(credentialStatus as Record<string, any>)
          return
        }
        if (credentialRequirement === 'deployment_not_configured') {
          showError(t('connectors.feedback.deploymentOAuthNotConfigured', { name: connectorDisplayName }))
          return
        }
      } catch (statusError) {
        if (isDirectCredentialsMode || item.purpose === 'own_oauth_app') {
          openCredentialsModal()
          return
        }
        if (!hasDynamicClientRegistration) {
          console.warn(`Failed to check connector credential status before OAuth (error_type=${safeErrorType(statusError)})`)
          showError(t('connectors.feedback.credentialStatusUnavailable', { name: connectorDisplayName }), 7000)
          return
        }
      }
    }

    if (isDirectCredentialsMode) return

    try {
      const oauthStart = await startOAuthConnect(connector)
      const authorizationUrl = oauthStart.authorization_url
      const oauthAttemptId = oauthStart.oauth_attempt_id
      handledOAuthCallbacksRef.current.delete(oauthAttemptId)
      connectingIdRef.current = connector.id
      activeOAuthAttemptRef.current = { connectorId: connector.id, attemptId: oauthAttemptId }
      const width = 600
      const height = 700
      const screenLeft = (window.screenLeft ?? window.screenX ?? 0)
      const screenTop = (window.screenTop ?? window.screenY ?? 0)
      const viewportWidth = window.innerWidth || document.documentElement.clientWidth || window.screen.width
      const viewportHeight = window.innerHeight || document.documentElement.clientHeight || window.screen.height
      const left = Math.max(0, Math.round(screenLeft + (viewportWidth - width) / 2))
      const top = Math.max(0, Math.round(screenTop + (viewportHeight - height) / 2))

      const popup = window.open(
        authorizationUrl,
        `oauth_${connector.id}`,
        `width=${width},height=${height},left=${left},top=${top},toolbar=no,menubar=no,scrollbars=yes`
      )

      if (!popup) {
        await finalizeOAuthPopupBlocked({
          isAttemptPending: () => (
            activeOAuthAttemptRef.current?.connectorId === connector.id
            && activeOAuthAttemptRef.current.attemptId === oauthAttemptId
            && !handledOAuthCallbacksRef.current.has(oauthAttemptId)
          ),
          cancelAttempt: () => cancelConnect(connector.id, oauthAttemptId),
          clearAttempt: () => {
            if (
              activeOAuthAttemptRef.current?.connectorId === connector.id
              && activeOAuthAttemptRef.current.attemptId === oauthAttemptId
            ) {
              activeOAuthAttemptRef.current = null
            }
          },
          presentPopupBlocked: () => showError(t('connectors.feedback.popupBlocked'), 6500),
          presentCancellationFailed: () => showError(t('connectors.feedback.syncFailed'), 6000),
        })
        return
      }

      clearOAuthPopupWatcher()
      popupWindowRef.current = popup
      startPopupCloseWatcher(() => {
        if (!popupWindowRef.current || popupWindowRef.current.closed) {
          clearOAuthPopupWatcher()
          if (
            activeOAuthAttemptRef.current?.connectorId === connector.id
            && activeOAuthAttemptRef.current.attemptId === oauthAttemptId
            && !handledOAuthCallbacksRef.current.has(oauthAttemptId)
          ) {
            clearConnectorReload()
            scheduleOAuthPopupCloseFinality({
              schedule: scheduleConnectorReload,
              isAttemptPending: () => (
                activeOAuthAttemptRef.current?.connectorId === connector.id
                && activeOAuthAttemptRef.current.attemptId === oauthAttemptId
                && !handledOAuthCallbacksRef.current.has(oauthAttemptId)
              ),
              cancelAttempt: async () => {
                const cancelled = await cancelConnect(connector.id, oauthAttemptId)
                if (
                  cancelled
                  && activeOAuthAttemptRef.current?.connectorId === connector.id
                  && activeOAuthAttemptRef.current.attemptId === oauthAttemptId
                ) {
                  activeOAuthAttemptRef.current = null
                }
                return cancelled
              },
              presentNotCompleted: () => {
                showError(t('connectors.feedback.oauthNotCompleted'), 5000)
              },
              presentCancellationFailed: () => {
                showError(t('connectors.feedback.syncFailed'), 6000)
              },
            })
          }
        }
      }, 500)
    } catch (err) {
      const apiError = err as ApiError
      if (apiError.response?.status === 428) {
        const requirement = resolveOAuthCredentialRequirement({
          item,
          usesDynamicClientRegistration: hasDynamicClientRegistration,
          hasServerCredentials: false,
          hasUserCredentials: false,
          needsRedirectUri: true,
        })
        if (requirement === 'open_own_oauth_app') {
          const detail = apiError.response.data?.detail
          openCredentialsModal(typeof detail === 'object' ? detail as Record<string, any> : undefined)
          return
        }
        showError(t('connectors.feedback.deploymentOAuthNotConfigured', { name: connectorDisplayName }))
        return
      }
      showError(getConnectorApiErrorMessage(err, t('connectors.feedback.connectFailed')), 6000)
    }
  }, [
    t,
    startOAuthConnect,
    cancelConnect,
    showError,
    loadConnectors,
    clearOAuthPopupWatcher,
    startPopupCloseWatcher,
    clearConnectorReload,
    scheduleConnectorReload,
  ])

  const handleConnect = useCallback(async (connector: Connector) => {

    clearAll()
    if (connector.local_execution?.approval_required || (
      connector.local_execution?.transport === 'stdio' &&
      (connector.auth_mode === 'none' || connector.auth_type === 'none')
    )) {
      setSelectedConnectorId(connector.id)
      return
    }
    const projection = projectConnectorAuthPresentation(connector)
    if (projection.items.length === 0) {
      const issueKey = projection.issues.some((issue) => issue.code === 'ambiguous_legacy_alias')
        ? 'connectors.feedback.authModesAmbiguous'
        : 'connectors.feedback.authModesUnavailable'
      showError(t(issueKey), 7000)
      return
    }
    if (projection.items.length > 1) {
      setAuthModeModal({ connector, items: projection.items })
      return
    }
    await connectConnectorByMode(connector, projection.items[0])
  }, [clearAll, connectConnectorByMode, showError, t])

  const handleCredentialsSaved = useCallback(
    async (connectorId: string, item?: AuthPresentationItem) => {
      setCredentialsModal(null)
      clearConnectorReload()

      if (!item) {
        showError(t('connectors.feedback.authModesUnavailable'), 6000)
        return
      }
      if (isDirectCredentialsAuthMode(item.legacyActionAlias)) {
        await loadConnectors()
        return
      }

      const latestConnectors = await loadConnectors()
      const targetConnector = (latestConnectors || connectorsRef.current).find(
        (entry: Connector) => entry.id === connectorId
      )

      if (!targetConnector) {
        showError(t('connectors.feedback.syncFailed'), 6000)
        return
      }

      await connectConnectorByMode(targetConnector, item)
    },
    [clearConnectorReload, connectConnectorByMode, loadConnectors, showError, t]
  )

  const handleTokenConnected = useCallback(
    async (receipt: ConnectorTokenResponse, fallbackName?: string) => {
      clearConnectorReload()

      const connectorId = receipt.connector_id
      const latestConnectors = await loadConnectors({ force: true })
      const targetConnector = (latestConnectors || connectorsRef.current).find(
        (entry: Connector) => entry.id === connectorId
      )

      if (!targetConnector || !targetConnector.is_connected) {
        throw new Error(t('connectors.feedback.tokenSavedButNotConnected', { connectorId }))
      }

      const displayName = resolveConnectorPresentation(targetConnector, t).displayName || fallbackName || connectorId
      const registration = receipt.tool_registration
      const registrationStatus = String(registration?.status || 'unknown')
      const registeredCount = Number(registration?.registered_count || 0)
      const isXbrushManualToken = isXbrushManualTokenConnector(targetConnector)
      const providerVerified = hasAuthoritativeProviderVerification(targetConnector)

      setTokenModal(null)

      if (isXbrushManualToken && !providerVerified) {
        setSelectedConnectorId(null)
        if (registrationStatus === 'error') {
          showError(
            t('connectors.feedback.tokenSavedUnverifiedRegistrationFailed', {
              name: displayName,
              error: registration?.error || t('connectors.feedback.registrationFallback'),
            }),
            9000
          )
          return
        }

        const savedMessage = registrationStatus === 'registered'
          ? t('connectors.feedback.tokenSavedUnverifiedRegistered', { name: displayName, count: registeredCount })
          : registrationStatus === 'up_to_date'
            ? t('connectors.feedback.tokenSavedUnverifiedUpToDate', { name: displayName })
            : t('connectors.feedback.tokenSavedUnverified', { name: displayName })
        showNotice(savedMessage, 8000)
        return
      }

      setSelectedConnectorId(connectorId)

      if (registrationStatus === 'error') {
        showError(
          t('connectors.feedback.connectedButRegistrationFailed', {
            name: displayName,
            error: registration?.error || t('connectors.feedback.registrationFallback'),
          }),
          9000
        )
        return
      }

      const successMessage = registrationStatus === 'registered'
        ? t('connectors.feedback.tokenConnectedRegistered', { name: displayName, count: registeredCount })
        : registrationStatus === 'up_to_date'
          ? t('connectors.feedback.tokenConnectedUpToDate', { name: displayName })
          : t('connectors.feedback.tokenConnected', { name: displayName })
      showSuccess(successMessage, 6000)
    },
    [clearConnectorReload, loadConnectors, showError, showNotice, showSuccess, t]
  )

  const handleDisconnect = useCallback(async (connectorId: string) => {
    if (!confirm(t('connectors.disconnect.confirm'))) return
    const disconnectedAttempt = activeOAuthAttemptRef.current?.connectorId === connectorId
      ? activeOAuthAttemptRef.current
      : null
    if (disconnectedAttempt) activeOAuthAttemptRef.current = null
    try {
      await disconnectConnector(connectorId)
      setSelectedConnectorId((current) => (current === connectorId ? null : current))
    } catch (err) {
      if (!activeOAuthAttemptRef.current && disconnectedAttempt) {
        activeOAuthAttemptRef.current = disconnectedAttempt
      }
      alert(getConnectorApiErrorMessage(err, t('connectors.disconnect.failed')))
    }
  }, [disconnectConnector, t])

  const nativeTerminalConnector = useMemo(
    () => connectors.find((connector) => connector.id === 'native-terminal') ?? null,
    [connectors]
  )

  const connectorsWithResolvedIcons = useMemo(
    () => connectors.map((connector) => {
      const messengerIcon = messengerChannelIconByConnectorId[connector.id]
      if (!messengerIcon || connector.icon_url === messengerIcon) return connector
      return {
        ...connector,
        icon_url: messengerIcon,
      }
    }),
    [connectors, messengerChannelIconByConnectorId]
  )

  const getConnectorType = (connector: Connector) => connector.connector_type || connector.type || ''

  // 커넥터 클릭: 바인딩 모드는 메인 패널 인플레이스 상세로, manage 모드는 상세 모달로.
  const handleOpenConnector = useCallback((connectorId: string) => {
    if (isProcessorToolBindingMode) {
      setBindingDetailConnectorId(connectorId)
      setBoundViewActive(false)
      setProviderNativeActive(false)
      return
    }
    if (isMessengerChannelConnectorId(connectorId)) {
      const channelId = extractMessengerChannelId(connectorId)
      if (channelId) {
        setSelectedConnectorId(null)
        setMessengerEditingChannelId(channelId)
        setMessengerFocusedAIInstanceId(messengerChannelAIInstanceByChannelIdRef.current[channelId] || null)
        setSettingsModalType('messenger')
        return
      }
    }
    setSelectedConnectorId(connectorId)
  }, [isProcessorToolBindingMode])

  const handleConnectById = useCallback((connectorId: string) => {
    const connector = connectorsRef.current.find((entry) => entry.id === connectorId)
    if (!connector) return
    void handleConnect(connector)
  }, [handleConnect])

  const getProfileForConnectorId = useCallback((connectorId: string) => (
    connectorProfileByConnectorId.get(connectorId) || null
  ), [connectorProfileByConnectorId])

  const getRecommendedToolNamesForConnectorId = useCallback((connectorId: string): string[] => {
    const profile = getProfileForConnectorId(connectorId)
    if (!profile) return []
    const actionNames = getCapabilityGroupToolNames(profile, 'action')
    return actionNames.length > 0 ? actionNames : getProfileToolNames(profile)
  }, [getProfileForConnectorId])

  const replaceBindingSelection = useCallback((nextToolNames: string[]) => {
    const unique = Array.from(new Set(nextToolNames.filter(Boolean)))
    replaceToolSelection?.(unique)
  }, [replaceToolSelection])

  const handleToggleRecommendedTools = useCallback((connectorId: string) => {
    if (!isProcessorToolBindingMode) return
    const recommendedToolNames = getRecommendedToolNamesForConnectorId(connectorId)
    if (recommendedToolNames.length === 0) {
      handleOpenConnector(connectorId)
      return
    }

    const allSelected = recommendedToolNames.every((toolName) => selectedToolSet.has(toolName))
    const nextSet = new Set(pendingToolSelection.filter(Boolean))
    if (allSelected) {
      recommendedToolNames.forEach((toolName) => nextSet.delete(toolName))
    } else {
      recommendedToolNames.forEach((toolName) => nextSet.add(toolName))
    }
    replaceBindingSelection(Array.from(nextSet))
  }, [getRecommendedToolNamesForConnectorId, handleOpenConnector, isProcessorToolBindingMode, pendingToolSelection, replaceBindingSelection, selectedToolSet])

  const handleToggleBindingTool = useCallback((toolName: string) => {
    if (!toolName) return
    const nextSet = new Set(pendingToolSelection.filter(Boolean))
    if (nextSet.has(toolName)) nextSet.delete(toolName)
    else nextSet.add(toolName)
    replaceBindingSelection(Array.from(nextSet))
  }, [pendingToolSelection, replaceBindingSelection])

  const handleApplyProcessorToolBinding = useCallback(async () => {
    setBindingSavePending(true)
    try {
      await connectorsModalProcessorToolBindingCallback?.(pendingToolSelection, draftForSave)
      closeConnectorsModal()
    } catch (caught) {
      showError(getConnectorApiErrorMessage(caught, t('connectors.presets.saveError')))
    } finally { setBindingSavePending(false) }
  }, [closeConnectorsModal, connectorsModalProcessorToolBindingCallback, pendingToolSelection, draftForSave, showError, t])

  // Hand off to the developer raw tool registry, preserving the binding callback
  // and the shared pendingToolSelection so the current selection carries over.
  const handleOpenRawToolRegistry = useCallback(() => {
    const callback = connectorsModalProcessorToolBindingCallback
    closeConnectorsModal()
    openToolBrowser?.('select', callback ? (tools) => callback(
      tools, draftForSave ? { ...draftForSave, allowed_tools: tools } : undefined,
    ) : null)
  }, [connectorsModalProcessorToolBindingCallback, closeConnectorsModal, draftForSave, openToolBrowser])

  const handleDisconnectById = useCallback((connectorId: string) => {
    void handleDisconnect(connectorId)
  }, [handleDisconnect])

  const getConnectorTier = (connector: Connector): Exclude<ConnectorTier, 'all'> => {
    const connectorWithResolvedType = {
      ...connector,
      connector_type: getConnectorType(connector),
    }

    if (isDeviceMeshConnector(connectorWithResolvedType)) return 'preview'

    return resolveConnectorProviderSurfaceTier(connectorWithResolvedType)
  }

  const getConnectorTierLabel = (tier: ConnectorTier) => {
    if (tier === 'native') return t('connectors.tierLabel.native')
    if (tier === 'mcp') return t('connectors.tierLabel.mcp')
    if (tier === 'preview') return t('connectors.tierLabel.preview')
    if (tier === 'all') return t('connectors.tierLabel.all')
    return t('connectors.tierLabel.external')
  }

  const renderConnectorItem = (
    connector: Connector,
    tier: ConnectorTier,
    options: { enableConnect?: boolean; enableDisconnect?: boolean } = {}
  ) => {
    const { enableConnect = true, enableDisconnect = true } = options
    const profile = getProfileForConnectorId(connector.id)
    const recommendedToolCount = getRecommendedToolNamesForConnectorId(connector.id).length
    const selectedToolNames = profile?.selectedToolNames || []
    const exposureState = profile && selectedToolNames.length > 0
      ? aggregateConnectorToolExposure(exposurePolicy, {
        connectorKey: String(profile.connector?.id || connector.id),
        toolNames: selectedToolNames,
        bindingDefault: getProfileToolExposureBindingDefault(profile),
        boundToolNames: selectedToolSet,
      })
      : null
    const canMutateConnection = !isCredentiallessConnector(connector)
    return (
      <ConnectorCard
        key={connector.id}
        connector={connector}
        tier={tier}
        connecting={connectingId === connector.id}
        onConnect={!isProcessorToolBindingMode && enableConnect && canMutateConnection ? handleConnectById : undefined}
        onDisconnect={!isProcessorToolBindingMode && enableDisconnect && canMutateConnection ? handleDisconnectById : undefined}
        onDetails={handleOpenConnector}
        bindingMode={isProcessorToolBindingMode}
        selectedToolCount={selectedToolNames.length}
        recommendedToolCount={recommendedToolCount}
        exposureState={exposureState}
        onToggleRecommended={isProcessorToolBindingMode ? handleToggleRecommendedTools : undefined}
        onToggleExposure={isProcessorToolBindingMode ? handleToggleCardExposure : undefined}
        exposureToggleDisabled={exposureDisabled}
      />
    )
  }

  const selectedConnector = useMemo(
    () => connectorsWithResolvedIcons.find((connector) => connector.id === selectedConnectorId),
    [connectorsWithResolvedIcons, selectedConnectorId]
  )

  // manage 모드 상세는 메인 패널 인플레이스로 렌더한다.
  // generate/world는 전용 플랫폼 모달 표면을 유지하므로 제외.
  const manageDetailConnector = useMemo(() => {
    if (isProcessorToolBindingMode || !selectedConnector) return null
    if (selectedConnector.id === 'native-feedback' || isNativeGenerateConnectorId(selectedConnector.id) || isNativeWorldConnectorId(selectedConnector.id)) return null
    return selectedConnector
  }, [isProcessorToolBindingMode, selectedConnector])

  const connectorTierGroups = useMemo(
    () => connectorsWithResolvedIcons.map((connector) => ({ connector, tier: getConnectorTier(connector) })),
    [connectorsWithResolvedIcons]
  )


  const primaryConnectorTierGroups = useMemo(
    () => connectorTierGroups.filter((entry) => entry.tier !== 'preview'),
    [connectorTierGroups]
  )

  const groupedConnectorEntries = useMemo(() => {
    const grouped: Record<Exclude<ConnectorTier, 'all'>, ConnectorTierEntry[]> = {
      native: [],
      mcp: [],
      external: [],
      preview: [],
    }

    for (const entry of connectorTierGroups) {
      grouped[entry.tier].push(entry)
    }

    return grouped
  }, [connectorTierGroups])

  const connectorCountsByTier = useMemo(
    () => ({
      all: primaryConnectorTierGroups.length,
      native: groupedConnectorEntries.native.length,
      mcp: groupedConnectorEntries.mcp.length,
      external: groupedConnectorEntries.external.length,
      preview: groupedConnectorEntries.preview.length,
    }),
    [groupedConnectorEntries, primaryConnectorTierGroups.length]
  )

  const visibleConnectorGroups = useMemo(() => {
    if (activeTierScope === 'all') return primaryConnectorTierGroups
    return connectorTierGroups.filter((entry) => entry.tier === activeTierScope)
  }, [activeTierScope, connectorTierGroups, primaryConnectorTierGroups])

  const normalizedConnectorQuery = searchQuery.trim().toLowerCase()

  const connectorMatchesQuery = useCallback((connector: Connector) => {
    if (!normalizedConnectorQuery) return true
    const { displayName, description } = resolveConnectorPresentation(connector, t)
    const haystack = `${displayName} ${connector.id} ${description || ''}`.toLowerCase()
    return haystack.includes(normalizedConnectorQuery)
  }, [normalizedConnectorQuery, t])

  const searchedGroupedConnectorEntries = useMemo(() => {
    if (!normalizedConnectorQuery) return groupedConnectorEntries
    return {
      native: groupedConnectorEntries.native.filter((entry) => connectorMatchesQuery(entry.connector)),
      mcp: groupedConnectorEntries.mcp.filter((entry) => connectorMatchesQuery(entry.connector)),
      external: groupedConnectorEntries.external.filter((entry) => connectorMatchesQuery(entry.connector)),
      preview: groupedConnectorEntries.preview.filter((entry) => connectorMatchesQuery(entry.connector)),
    }
  }, [normalizedConnectorQuery, groupedConnectorEntries, connectorMatchesQuery])

  const searchedVisibleConnectorGroups = useMemo(() => {
    if (!normalizedConnectorQuery) return visibleConnectorGroups
    return visibleConnectorGroups.filter((entry) => connectorMatchesQuery(entry.connector))
  }, [normalizedConnectorQuery, visibleConnectorGroups, connectorMatchesQuery])

  useEffect(() => {
    setConnectorCardRenderLimit(CONNECTOR_LIST_EAGER_CARD_COUNT)
  }, [activeTierScope])

  useEffect(() => {
    if (!connectorListReady) return

    const targetCardCount = visibleConnectorGroups.length
    if (targetCardCount === 0 || connectorCardRenderLimit >= targetCardCount) return

    if (typeof window === 'undefined') {
      setConnectorCardRenderLimit(targetCardCount)
      return
    }

    let timeoutId: number | null = null
    let frameId: number | null = null

    timeoutId = window.setTimeout(() => {
      timeoutId = null
      const revealNextBatch = () => {
        frameId = null
        startTransition(() => {
          setConnectorCardRenderLimit((current) => {
            if (current >= targetCardCount) return current
            return Math.min(targetCardCount, current + CONNECTOR_LIST_IDLE_BATCH_SIZE)
          })
        })
      }

      if (typeof window.requestAnimationFrame === 'function') {
        frameId = window.requestAnimationFrame(revealNextBatch)
      } else {
        revealNextBatch()
      }
    }, CONNECTOR_LIST_IDLE_BATCH_DELAY_MS)

    return () => {
      if (timeoutId !== null) window.clearTimeout(timeoutId)
      if (frameId !== null && typeof window.cancelAnimationFrame === 'function') {
        window.cancelAnimationFrame(frameId)
      }
    }
  }, [connectorCardRenderLimit, connectorListReady, visibleConnectorGroups.length])

  const visibleConnectorRenderLimit = connectorListReady
    ? Math.min(connectorCardRenderLimit, visibleConnectorGroups.length)
    : 0
  const deferredConnectorCount = connectorListReady
    ? Math.max(0, visibleConnectorGroups.length - visibleConnectorRenderLimit)
    : 0

  const connectedCount = useMemo(
    () => connectors.reduce(
      (count, connector) => count + (resolveConnectorConnectionPresentation(connector) === 'connected' ? 1 : 0),
      0
    ),
    [connectors]
  )

  const handleTierScopeChange = useCallback((scope: ConnectorTier) => {
    setProviderNativeActive(false)

    setConfigurationProfilesActive(false)
    setBoundViewActive(false)
    setBindingDetailConnectorId(null)
    setSelectedConnectorId(null)
    if (scope === activeTierScope) return
    setConnectorCardRenderLimit(CONNECTOR_LIST_EAGER_CARD_COUNT)
    startTransition(() => {
      setActiveTierScope(scope)
    })
  }, [activeTierScope])

  const renderConnectorList = () => {
    if (!connectorListReady) {
      return (
        <div className="connector-empty connector-list-staged" aria-busy="true">
          {t('common.loadingCompact')}
        </div>
      )
    }

    const hasConnectorQuery = normalizedConnectorQuery.length > 0
    const groupedEntriesForRender = hasConnectorQuery ? searchedGroupedConnectorEntries : groupedConnectorEntries
    const visibleGroupsForRender = hasConnectorQuery ? searchedVisibleConnectorGroups : visibleConnectorGroups

    if (visibleGroupsForRender.length === 0) {
      return (
        <div className="connector-empty">
          {hasConnectorQuery
            ? t('connectors.search.empty', { query: searchQuery.trim() })
            : t('connectors.list.empty')}
        </div>
      )
    }

    let remainingConnectorRenderBudget = hasConnectorQuery
      ? Number.POSITIVE_INFINITY
      : visibleConnectorRenderLimit

    const renderBudgetedConnectorItem = (
      connector: Connector,
      tier: ConnectorTier,
      options: { enableConnect?: boolean; enableDisconnect?: boolean } = {}
    ) => {
      if (remainingConnectorRenderBudget <= 0) return null
      remainingConnectorRenderBudget -= 1
      return renderConnectorItem(connector, tier, options)
    }

    const renderDeferredConnectorPlaceholder = () => {
      if (hasConnectorQuery) return null
      if (deferredConnectorCount <= 0) return null
      return (
        <div className="connector-empty connector-list-deferred" aria-busy="true">
          {t('common.loadingCompact')}
        </div>
      )
    }

    const renderBudgetedDeviceMeshSuite = (entries: ConnectorTierEntry[]) => {
      if (remainingConnectorRenderBudget <= 0) return null
      remainingConnectorRenderBudget -= Math.max(1, entries.length)
      return (
        <DeviceMeshSuiteCard
          key="device-mesh-suite"
          entries={entries}
          onDetails={handleOpenConnector}
        />
      )
    }

    const installedEntries = visibleGroupsForRender.filter(
      ({ connector }) => resolveConnectorConnectionPresentation(connector) === 'connected'
    )
    const installedStrip = !hasConnectorQuery && !isProcessorToolBindingMode && installedEntries.length > 0 ? (
      <section className="connector-installed-strip-section" aria-label={t('connectors.list.installed')}>
        <div className="connector-tier-section-header">
          <h3 className="connector-tier-section-title">{t('connectors.list.installed')}</h3>
          <span className="connector-tier-section-count">{installedEntries.length}</span>
        </div>
        <div className="connector-installed-strip">
          {installedEntries.map(({ connector, tier }) => (
            <InstalledStripItem
              key={connector.id}
              connector={connector}
              tier={tier}
              onOpen={handleOpenConnector}
            />
          ))}
        </div>
      </section>
    ) : null

    if (activeTierScope === 'all') {
      const sectionOrder: Array<Exclude<ConnectorTier, 'all' | 'preview'>> = ['native', 'mcp', 'external']

      return (
        <div className="connector-sections">
          {installedStrip}
          {sectionOrder.map((tier) => {
            const entries = groupedEntriesForRender[tier]
            if (entries.length === 0) return null
            const projectedEntries = tier === 'external'
              ? projectConnectorsByProviderGroup(entries)
              : entries.map((entry) => ({ kind: 'connector' as const, entry }))
            const renderedSectionItems = projectedEntries.map((projectedEntry) => {
              if (projectedEntry.kind === 'provider_group') {
                const renderedProviderItems = projectedEntry.entries.map(({ connector, tier: connectorTier }) => {
                  const canConnect = connectorTier !== 'native'
                  return renderBudgetedConnectorItem(connector, connectorTier, {
                    enableConnect: canConnect,
                    enableDisconnect: canConnect,
                  })
                }).filter(Boolean)

                if (renderedProviderItems.length === 0) return null

                return (
                  <div key={`provider-${projectedEntry.group.id}`} className="connector-provider-group">
                    <div className="connector-provider-group-header">
                      <span className="connector-provider-group-name">{projectedEntry.group.name}</span>
                      <span className="connector-provider-group-count">{projectedEntry.entries.length}</span>
                      {projectedEntry.group.credentialProfile && (
                        <span className="connector-provider-group-profile">
                          {projectedEntry.group.credentialProfile}
                        </span>
                      )}
                    </div>
                    <div className="connector-provider-group-grid">
                      {renderedProviderItems}
                    </div>
                  </div>
                )
              }

              const { connector, tier: connectorTier } = projectedEntry.entry
              const canConnect = connectorTier !== 'native'
              return renderBudgetedConnectorItem(connector, connectorTier, {
                enableConnect: canConnect,
                enableDisconnect: canConnect,
              })
            }).filter(Boolean)

            if (renderedSectionItems.length === 0) return null

            return (
              <section key={tier} className={clsx('connector-tier-section', `connector-tier-section--${tier}`)}>
                <div className="connector-tier-section-header">
                  <span className="connector-tier-section-accent" aria-hidden="true" />
                  <h3 className={clsx('connector-tier-section-title', `connector-tier-section-title--${tier}`)}>
                    {t(`connectors.tiers.${tier}`)}
                  </h3>
                  <span className="connector-tier-section-count">{entries.length}</span>
                </div>

                <div className="connector-grid connector-grid--section">
                  {renderedSectionItems}
                </div>
              </section>
            )
          })}
          {renderDeferredConnectorPlaceholder()}
        </div>
      )
    }

    const tierOrder: Record<Exclude<ConnectorTier, 'all'>, number> = {
      native: 0,
      mcp: 1,
      external: 2,
      preview: 3,
    }

    const sortedVisibleConnectorGroups = [...visibleGroupsForRender].sort(
      (a, b) => tierOrder[a.tier] - tierOrder[b.tier]
    )
    const projectedVisibleConnectorGroups = activeTierScope === 'external'
      ? projectConnectorsByProviderGroup(sortedVisibleConnectorGroups)
      : activeTierScope === 'preview'
        ? projectDeviceMeshSuite(sortedVisibleConnectorGroups)
        : sortedVisibleConnectorGroups.map((entry) => ({ kind: 'connector' as const, entry }))

    return (
      <div className="connector-grid">
        {projectedVisibleConnectorGroups.map((projectedEntry) => {
          if (projectedEntry.kind === 'device_mesh_suite') {
            return renderBudgetedDeviceMeshSuite(projectedEntry.entries)
          }

          if (projectedEntry.kind === 'provider_group') {
            const renderedProviderItems = projectedEntry.entries.map(({ connector, tier }) => {
              const canConnect = tier !== 'native'
              return renderBudgetedConnectorItem(connector, tier, {
                enableConnect: canConnect,
                enableDisconnect: canConnect,
              })
            }).filter(Boolean)

            if (renderedProviderItems.length === 0) return null

            return (
              <div key={`provider-${projectedEntry.group.id}`} className="connector-provider-group">
                <div className="connector-provider-group-header">
                  <span className="connector-provider-group-name">{projectedEntry.group.name}</span>
                  <span className="connector-provider-group-count">{projectedEntry.entries.length}</span>
                  {projectedEntry.group.credentialProfile && (
                    <span className="connector-provider-group-profile">
                      {projectedEntry.group.credentialProfile}
                    </span>
                  )}
                </div>
                <div className="connector-provider-group-grid">
                  {renderedProviderItems}
                </div>
              </div>
            )
          }

          const { connector, tier } = projectedEntry.entry
          const canConnect = tier !== 'native'
          return renderBudgetedConnectorItem(connector, tier, {
            enableConnect: canConnect,
            enableDisconnect: canConnect,
          })
        })}
        {renderDeferredConnectorPlaceholder()}
      </div>
    )
  }

  const tierOptions: Array<{ key: ConnectorTier; label: string; count: number; }> = [
    { key: 'all', label: t('connectors.tiers.all'), count: connectorCountsByTier.all },
    { key: 'native', label: t('connectors.tiers.native'), count: connectorCountsByTier.native },
    { key: 'mcp', label: t('connectors.tiers.mcp'), count: connectorCountsByTier.mcp },
    { key: 'external', label: t('connectors.tiers.external'), count: connectorCountsByTier.external },
    { key: 'preview', label: t('connectors.tiers.preview'), count: connectorCountsByTier.preview },
  ]

  return createPortal(
    <div ref={presetBindingRoot} className="modal-overlay-heavy modal-mobile-native-overlay"
      style={isProcessorToolBindingMode && connectorsModalPresetDraft ? { zIndex: 'var(--z-modal)' } : undefined}
      role={isProcessorToolBindingMode && connectorsModalPresetDraft ? 'dialog' : undefined}
      aria-modal={isProcessorToolBindingMode && connectorsModalPresetDraft ? true : undefined}
      aria-label={isProcessorToolBindingMode ? t('processorEditor.manageTools') : undefined}>
      <div
        className={clsx(
          'modal-surface-solid modal-mobile-native-shell connector-modal modal-product-opaque',
          isProcessorToolBindingMode && 'connector-modal--binding'
        )}
      >
        {/* Header */}
        <div className="connector-modal-header modal-mobile-native-header">
          <div className="connector-modal-mobile-topline">
            <div className="modal-mobile-native-handle connector-modal-mobile-handle" aria-hidden="true" />
            <span className="connector-modal-mobile-count">
              <span className="connector-modal-mobile-count-num">{isProcessorToolBindingMode ? pendingToolSelection.length : connectedCount}</span>{' '}
              {isProcessorToolBindingMode ? t('connectors.binding.selected') : t('connectors.footer.active')}
            </span>
          </div>
          <div className="connector-modal-heading-row">
            <div className="connector-modal-title">
              <div className="connector-modal-icon">
                <PlugZap size={22} className="text-ide-accent" />
              </div>
              <div className="connector-modal-title-copy">
                <h2 className="text-lg font-semibold text-ide-text">
                  {isProcessorToolBindingMode ? t('connectors.binding.title') : t('connectors.header.title')}
                </h2>
                <p className="text-xs text-ide-muted">
                  {isProcessorToolBindingMode
                    ? connectorsModalProcessorName
                      ? t('connectors.binding.subtitleFor', { name: connectorsModalProcessorName })
                      : t('connectors.binding.subtitle')
                    : t('connectors.header.subtitle')}
                </p>
              </div>
            </div>
            <button onClick={closeConnectorsModal} className="btn-icon connector-modal-close-btn" aria-label={t('common.close')}>
              <X size={20} />
            </button>
          </div>
        </div>

        {/* Content */}
        <div className="connector-modal-content">
          <aside className="connector-tier-sidebar">
            {tierOptions.map((option) => (
              <button
                key={option.key}
                className={clsx(
                  'connector-tier-btn',
                  option.key !== 'all' && `connector-tier-btn--tone-${option.key}`,
                  !providerNativeActive && !boundViewActive && !configurationProfilesActive && activeTierScope === option.key && 'connector-tier-btn--active'
                )}
                onClick={() => handleTierScopeChange(option.key)}
              >
                <span
                  className={clsx(
                    'connector-tier-btn-label',
                    option.key !== 'all' && `connector-tier-btn-label--${option.key}`
                  )}
                  title={option.label}
                >
                  {option.label}
                </span>
                <span className="connector-tier-btn-count">{option.count}</span>
              </button>
            ))}
            {!isProcessorToolBindingMode && (
              <>
                <div className="connector-tier-divider" aria-hidden="true" />
                <button
                  className={clsx(
                    'connector-tier-btn connector-tier-btn--profiles',
                    configurationProfilesActive && 'connector-tier-btn--active'
                  )}
                  onClick={() => {
                    setConfigurationProfilesActive(true)
                    setProviderNativeActive(false)
                    setBoundViewActive(false)
                    setBindingDetailConnectorId(null)
                    setSelectedConnectorId(null)
                  }}
                >
                  <span className="connector-tier-btn-label inline-flex items-center gap-1.5" title="Setting Profiles">
                    <Settings size={12} />
                    Profiles
                  </span>
                </button>
              </>
            )}
            {isProcessorToolBindingMode && connectorsModalProcessorId && (
              <>
                {/* Bottom slot: 현재 바인딩(선택 요약 뷰)과 프로바이더 도구는 카탈로그
                    티어가 아니므로 같은 문법의 하단 탭으로 분리한다. */}
                <div className="connector-tier-divider" aria-hidden="true" />
                <button
                  className={clsx(
                    'connector-tier-btn connector-tier-btn--bound',
                    boundViewActive && 'connector-tier-btn--active'
                  )}
                  onClick={() => {
                    setBoundViewActive(true)
                    setProviderNativeActive(false)
                    setBindingDetailConnectorId(null)
                  }}
                >
                  {/* 티어 버튼과 같은 라벨+카운트 문법 — 아이콘 없이 한 줄을 보장한다. */}
                  <span className="connector-tier-btn-label" title={t('connectors.binding.boundTitle')}>
                    {t('connectors.binding.boundTitle')}
                  </span>
                  <span className="connector-tier-btn-count">{pendingToolSelection.length}</span>
                </button>
                <button
                  className={clsx(
                    'connector-tier-btn connector-tier-btn--provider-native',
                    providerNativeActive && 'connector-tier-btn--active'
                  )}
                  onClick={() => {
                    setProviderNativeActive(true)
                    setBoundViewActive(false)
                    setBindingDetailConnectorId(null)
                  }}
                >
                  <span
                    className="connector-tier-btn-label inline-flex items-center gap-1.5"
                    title={t('connectors.providerNative.tab')}
                  >
                    <Cpu size={12} />
                    {t('connectors.providerNative.tab')}
                  </span>
                </button>
              </>
            )}
          </aside>

          <div className="connector-main-panel">
            {!isProcessorToolBindingMode && !configurationProfilesActive && (
              <LocalMcpRuntimePolicyPanel onChanged={() => loadConnectors({ force: true })} />
            )}

            <ConnectorStatusToast
              error={error}
              success={success}
              notice={notice}
              className="connector-modal-feedback"
              dismissLabel={t('common.close')}
              onDismissError={clearError}
              onDismissSuccess={clearSuccess}
              onDismissNotice={clearNotice}
            />
            {!isProcessorToolBindingMode && configurationProfilesActive ? (
              <Suspense fallback={<ConnectorSecondaryFallback />}>
                <ConnectorProfilesPanel />
              </Suspense>
            ) : isProcessorToolBindingMode && bindingDetailConnectorId ? (
              <Suspense fallback={<ConnectorSecondaryFallback />}>
                <ConnectorBindingDetailPanel
                  key={`${connectorsModalProcessorId || ''}:${bindingDetailConnectorId}`}
                  profile={connectorProfileByConnectorId.get(bindingDetailConnectorId) || null}
                  connector={connectorsWithResolvedIcons.find((entry) => entry.id === bindingDetailConnectorId) || null}
                  processorId={connectorsModalProcessorId as string}
                  connectorProfileUseSiteContext={connectorsModalConnectorProfileContext}
                  fallbackName={resolveConnectorDisplayName(bindingDetailConnectorId)}
                  selectedToolSet={selectedToolSet}
                  recommendedToolNames={getRecommendedToolNamesForConnectorId(bindingDetailConnectorId)}
                  onToggleTool={handleToggleBindingTool}
                  onToggleRecommended={() => handleToggleRecommendedTools(bindingDetailConnectorId)}
                  onBack={() => setBindingDetailConnectorId(null)}

                  toolExposurePolicy={exposurePolicy}
                  toolExposureState={bindingDetailExposureProjection?.state}
                  toolExposureBindingDefault={bindingDetailExposureProjection?.bindingDefault}
                  toolExposureDisabled={exposureDisabled}
                  toolExposureError={toolExposureController.error}
                  toolExposureStaged={exposureIsStaged}
                  onToggleToolExposure={handleToggleBindingDetailExposure}
                  onSetToolExposureOverride={handleSetBindingDetailToolExposureOverride}
                />
              </Suspense>
            ) : isProcessorToolBindingMode && boundViewActive ? (
              <div className="connector-bound-panel">
                <div className="connector-bound-panel-header">
                  <div className="connector-bound-panel-heading">
                    <span className="connector-grid-toolbar-title">{t('connectors.binding.boundTitle')}</span>
                    <p className="connector-bound-panel-subtitle">{t('connectors.binding.viewSubtitle')}</p>
                  </div>
                  {pendingToolSelection.length > 0 && (
                    <button
                      type="button"
                      className="connector-bound-clear-btn"
                      onClick={() => replaceBindingSelection([])}
                    >
                      {t('connectors.binding.clearAll')}
                    </button>
                  )}
                </div>
                {boundToolGroups.length === 0 ? (
                  <div className="connector-bound-empty">
                    <p className="connector-bound-empty-title">{t('connectors.binding.empty')}</p>
                    <p className="connector-bound-empty-hint">{t('connectors.binding.emptyHint')}</p>
                  </div>
                ) : (
                  <div className="connector-bound-groups scrollbar-thin">
                    {boundToolGroups.map((group) => (
                      <section key={group.key} className="connector-bound-group">
                        <div className="connector-bound-group-header">
                          {group.iconUrl ? (
                            <img src={group.iconUrl} alt="" className="connector-bound-group-icon" draggable={false} />
                          ) : (
                            <span className="connector-bound-group-icon connector-bound-group-icon--fallback" aria-hidden="true">
                              <PlugZap size={13} />
                            </span>
                          )}
                          <span className="connector-bound-group-name">{group.displayName}</span>
                          <span className="connector-tier-btn-count">{group.items.length}</span>
                          {group.exposureState && (
                            <ConnectorExposureBadge
                              state={group.exposureState}
                              className="connector-bound-group-exposure"
                            />
                          )}
                          {group.connectorId && (
                            <button
                              type="button"
                              className="connector-bound-open-btn"
                              onClick={() => handleOpenConnector(group.connectorId as string)}
                            >
                              {t('connectors.binding.openConnector')}
                            </button>
                          )}
                        </div>
                        <div className="connector-bound-tools">
                          {group.items.map((item) => (
                            <div key={item.toolName} className="connector-bound-tool" title={item.toolName}>
                              <span className="connector-bound-tool-copy">
                                <span className="connector-bound-tool-label">{item.label}</span>
                                <span className="connector-bound-tool-name">{item.toolName}</span>
                              </span>
                              {item.exposure && (
                                <ConnectorExposureBadge
                                  state={item.exposure === 'expanded' ? 'all-expanded' : 'all-folded'}
                                  className="connector-bound-tool-exposure-state"
                                />
                              )}
                              <button
                                type="button"
                                className="connector-bound-tool-remove"
                                onClick={() => handleToggleBindingTool(item.toolName)}
                                aria-label={t('connectors.binding.removeTool', { label: item.label })}
                                title={t('connectors.binding.removeTool', { label: item.label })}
                              >
                                <X size={12} />
                              </button>
                            </div>
                          ))}
                        </div>
                      </section>
                    ))}
                  </div>
                )}
              </div>
            ) : providerNativeActive && connectorsModalProcessorId ? (
              <Suspense fallback={<ConnectorSecondaryFallback />}>
                <ProviderNativeToolsPanel processorId={connectorsModalProcessorId} />
              </Suspense>
            ) : !isProcessorToolBindingMode && manageDetailConnector ? (
              <div className="connector-manage-detail-host">
                <Suspense fallback={<ConnectorSecondaryFallback />}>
                  <ConnectorDetailsModal
                    key={manageDetailConnector.id}
                    inline
                    connector={manageDetailConnector}
                    onClose={() => setSelectedConnectorId(null)}
                    mode={connectorsModalMode}
                  />
                </Suspense>
              </div>
            ) : (
              <>
            {isProcessorToolBindingMode && connectorsModalPresetDraft && <div className="px-3 pt-2 pb-1">
              <ConnectorPresetToolbar repository={connectorPresetRepository} draft={presetDraft} exposureStaged={stagedExposure !== null} onChange={handlePresetDraftChange} catalog={presetCatalog} disabled={exposureDisabled || Boolean(toolExposureController.error)}
                captureDraft={() => captureConnectorPresetDraft(presetDraft, connectorsModalConnectorProfileContext, connectorsModalProcessorId, presetChanged)} />
            </div>}
            <div className="connector-search-field">
              <Search size={15} className="connector-search-icon" aria-hidden="true" />
              <input
                className="connector-search-input"
                type="text"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder={t('connectors.search.placeholder')}
                aria-label={t('connectors.search.placeholder')}
              />
              {searchQuery && (
                <button
                  type="button"
                  className="connector-search-clear"
                  onClick={() => setSearchQuery('')}
                  aria-label={t('connectors.search.clear')}
                >
                  <X size={13} />
                </button>
              )}
            </div>
            <div className="connector-grid-toolbar">
                  <span
                    className={clsx(
                      'connector-grid-toolbar-title',
                      activeTierScope !== 'all' && `connector-grid-toolbar-title--${activeTierScope}`
                    )}
                  >
                    {getConnectorTierLabel(activeTierScope)}
                  </span>
              {!isProcessorToolBindingMode && (activeTierScope === 'all' || activeTierScope === 'mcp') && (
                <button
                  onClick={() => setShowAddCustom((prev) => !prev)}
                  className={clsx(
                    'connector-add-custom-btn',
                    showAddCustom ? 'connector-add-custom-btn--active' : ''
                  )}
                >
                  <Plus size={14} />
                  <span>{t('connectors.toolbar.addCustom')}</span>
                </button>
              )}
            </div>

            {showAddCustom && (
              <AddCustomConnectorForm
                onAdd={() => {
                  setShowAddCustom(false)
                  loadConnectors({ force: true })
                }}
                onCancel={() => setShowAddCustom(false)}
              />
            )}

            <div
              className={clsx(
                'connector-list-shell',
                activeTierScope !== 'all' && `connector-list-shell--${activeTierScope}`,
                deferredConnectorCount > 0 && 'connector-list-shell--deferred'
              )}
            >
              {renderConnectorList()}
            </div>
              </>
            )}
          </div>
        </div>

        {/* Footer */}
        <div
          className={clsx(
            'connector-modal-footer',
            isProcessorToolBindingMode && 'connector-modal-footer--binding'
          )}
        >
          <span className="connector-count">
            <span className="connector-count-num">{isProcessorToolBindingMode ? pendingToolSelection.length : connectedCount}</span>{' '}
            {isProcessorToolBindingMode
              ? t('connectors.binding.selectionSummary', { count: selectedBindingConnectorCount })
              : t('connectors.footer.active')}
          </span>
          {isProcessorToolBindingMode ? (
            <div className="connector-modal-binding-actions flex items-center gap-2">
              <button
                onClick={handleOpenRawToolRegistry}
                disabled={bindingSavePending}
                className="btn-secondary connector-modal-binding-raw px-3"
                title={t('connectors.binding.rawRegistryTitle')}
              >
                <Code2 size={14} />
                <span>{t('connectors.binding.rawRegistry')}</span>
              </button>
              <button onClick={closeConnectorsModal} className="btn-secondary connector-modal-binding-cancel px-5">
                {t('common.cancel')}
              </button>
              <button onClick={() => void handleApplyProcessorToolBinding()} disabled={bindingSavePending} className="btn-primary connector-modal-binding-save px-5">
                <Check size={15} />
                <span>{t('common.save')} ({pendingToolSelection.length})</span>
              </button>
            </div>
          ) : (
            <button onClick={closeConnectorsModal} className="btn-secondary px-6">{t('common.close')}</button>
          )}
        </div>
      </div>

      {/* 바인딩 모드는 인패널 상세로 전환하므로 상세 모달 스택은 manage 모드 전용이다. */}
      {selectedConnector && !isProcessorToolBindingMode && (
        <Suspense fallback={<ConnectorSecondaryFallback />}>
          {selectedConnector.id === 'native-feedback' ? (
            <FeedbackConnectorPanel onClose={() => setSelectedConnectorId(null)} />
          ) : !isProcessorToolBindingMode && isNativeGenerateConnectorId(selectedConnector.id) ? (
            <GenerateConnectorPlatformModal
              connector={selectedConnector}
              onClose={() => setSelectedConnectorId(null)}
            />
          ) : !isProcessorToolBindingMode && isNativeWorldConnectorId(selectedConnector.id) ? (
            <WorldConnectorPlatformModal
              connector={selectedConnector}
              onClose={() => setSelectedConnectorId(null)}
            />
          ) : null /* 일반 상세는 메인 패널 인라인(manageDetailConnector 분기)으로 렌더된다. */}
        </Suspense>
      )}

      {authModeModal && (
        <div className="fixed inset-0 z-[1200] flex items-center justify-center p-4">
          <div className="modal-backdrop-heavy" />
          <div className="modal-surface-solid modal-product-opaque relative w-full max-w-sm overflow-hidden rounded-xl p-5">
            <h3 className="text-sm font-semibold text-ide-text mb-2">{t('connectors.authModeModal.title')}</h3>
            <p className="text-xs text-ide-muted mb-4">
              {resolveConnectorPresentation(authModeModal.connector, t).displayName}
            </p>
            <div className="space-y-4">
              {(['standard', 'advanced'] as const).map((group) => {
                const groupItems = authModeModal.items.filter((item) => item.group === group)
                if (groupItems.length === 0) return null
                return (
                  <section key={group} className="space-y-2">
                    <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                      {t(group === 'standard' ? 'connectors.authModeModal.recommended' : 'connectors.authModeModal.advanced')}
                    </p>
                    {groupItems.map((item) => (
                      <button
                        key={item.canonicalModeId}
                        className="interactive-row-surface w-full rounded-lg px-3 py-2 text-left"
                        onClick={() => {
                          const target = authModeModal.connector
                          setAuthModeModal(null)
                          void connectConnectorByMode(target, item)
                        }}
                      >
                        <span className="flex items-center justify-between gap-3 text-sm font-medium text-ide-text">
                          <span>{t(item.labelKey)}</span>
                          {item.isPrimary && (
                            <span className="rounded-full border border-ide-border px-2 py-0.5 text-[10px] text-ide-muted">
                              {t('connectors.authModeModal.default')}
                            </span>
                          )}
                        </span>
                        <span className="mt-1 block text-xs leading-5 text-ide-muted">{t(item.descriptionKey)}</span>
                      </button>
                    ))}
                  </section>
                )
              })}
            </div>
            <div className="mt-4 flex justify-end">
              <button className="btn-secondary-sm" onClick={() => setAuthModeModal(null)}>
                {t('common.cancel')}
              </button>
            </div>
          </div>
        </div>
      )}

      {credentialsModal && (
        <Suspense fallback={<ConnectorSecondaryFallback />}>
          <ConnectorCredentialsModal
            connector={credentialsModal as any}
            onClose={() => setCredentialsModal(null)}
            onSaved={() => handleCredentialsSaved(credentialsModal.connector_id, credentialsModal.auth_item)}
            onDeleted={async () => {
              setCredentialsModal(null)
              await loadConnectors({ force: true })
            }}
          />
        </Suspense>
      )}

      {tokenModal && (
        <Suspense fallback={<ConnectorSecondaryFallback />}>
          <ConnectorTokenModal
            connector={tokenModal as any}
            onClose={() => setTokenModal(null)}
            onConnected={(receipt) => handleTokenConnected(receipt, tokenModal.connector_name)}
          />
        </Suspense>
      )}

      {envVarDialog && (
        <Suspense fallback={<ConnectorSecondaryFallback />}>
          <EnvVarSaveDialog
            connector={envVarDialog as any}
            onClose={() => setEnvVarDialog(null)}
            onSaved={() => setEnvVarDialog(null)}
          />
        </Suspense>
      )}

      {/* Settings Panels Modal */}
      {settingsModalType && (
        <div className="modal-overlay-heavy">
          <div className="modal-surface-solid modal-product-opaque connector-modal max-w-2xl">
            <div className="connector-modal-header">
              <div className="flex items-center gap-3">
                {settingsModalType === 'filesystem' && <HardDrive className="w-5 h-5" />}
                {settingsModalType === 'terminal' && <Terminal className="w-5 h-5" />}
                {settingsModalType === 'messenger' && <MessageSquare className="w-5 h-5" />}
                <h2 className="font-semibold text-ide-text-primary">
                  {settingsModalType === 'filesystem' && t('connectors.settingsModal.filesystem')}
                  {settingsModalType === 'terminal' && t('connectors.settingsModal.terminal')}
                  {settingsModalType === 'messenger' && t('connectors.settingsModal.messenger')}
                </h2>
              </div>
              <button
                onClick={() => {
                  setSettingsModalType(null)
                  setMessengerEditingChannelId(null)
                  setMessengerFocusedAIInstanceId(null)
                }}
                className="p-2 rounded-lg transition-colors text-ide-muted hover:text-ide-text-primary hover:bg-ide-bg-secondary"
              >
                <X size={18} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-4">
              <Suspense fallback={<ConnectorSecondaryFallback />}>
                {settingsModalType === 'filesystem' && <FileSystemConnectorPanel />}
                {settingsModalType === 'terminal' && <TerminalConnectorPanel connector={nativeTerminalConnector} />}
                {settingsModalType === 'messenger' && (
                  <MessengerConnectorPanel
                    initialEditingChannelId={messengerEditingChannelId}
                    focusedAIInstanceId={messengerFocusedAIInstanceId}
                  />
                )}
              </Suspense>
            </div>
          </div>
        </div>
      )}
    </div>,
    document.body
  )
}

/**
 * ConnectorCard - iOS App Store style connector card.
 */
const InstalledStripItem = memo(function InstalledStripItem({
  connector,
  tier,
  onOpen,
}: {
  connector: Connector
  tier: Exclude<ConnectorTier, 'all'>
  onOpen: (connectorId: string) => void
}) {
  const { t } = useTranslation()
  const iconCandidate = CONNECTOR_ICONS[connector.id] || connector.icon_url
  const iconUrl = isRenderableConnectorImageUrl(iconCandidate) ? iconCandidate : null
  const [failedIconUrl, setFailedIconUrl] = useState<string | null>(null)
  const renderableIconUrl = iconUrl && iconUrl !== failedIconUrl ? iconUrl : null
  const iconGlyph = getConnectorGlyph(iconCandidate)
  const isMessengerChannel = isMessengerChannelConnectorId(connector.id)
  const isNativeTileIcon = Boolean(renderableIconUrl && renderableIconUrl.startsWith('/connector-icons/native/'))
  const detectedTileIcon = useConnectorIconOwnsTile(isNativeTileIcon || isMessengerChannel ? null : renderableIconUrl)
  const isFullBleedIcon = isNativeTileIcon || detectedTileIcon
  const hasEmojiGlyph = Boolean(iconGlyph && iconGlyph !== GENERIC_PLUG_GLYPH)
  const showMonogram = !renderableIconUrl && !hasEmojiGlyph
  const { displayName } = resolveConnectorPresentation(connector, t)
  return (
    <button
      type="button"
      className="connector-installed-item"
      title={displayName}
      aria-label={displayName}
      onClick={() => onOpen(connector.id)}
    >
      <div className={clsx('connector-squircle', `connector-squircle--tier-${tier}`, (isFullBleedIcon || showMonogram) && 'connector-squircle--app-tile')}>
        {renderableIconUrl ? (
          <div className={clsx(
            'connector-squircle-content w-full h-full flex items-center justify-center',
            isFullBleedIcon ? 'p-0' : isMessengerChannel ? 'p-0.5' : 'p-1.5'
          )}>
            <img
              src={renderableIconUrl}
              alt=""
              onError={() => setFailedIconUrl(renderableIconUrl)}
              className={clsx(
                'w-full h-full',
                isFullBleedIcon ? 'object-cover' : isMessengerChannel ? 'object-cover rounded-full' : 'object-contain'
              )}
            />
          </div>
        ) : hasEmojiGlyph ? (
          <div className="connector-squircle-content flex items-center justify-center w-full h-full text-[1.2rem]">{iconGlyph}</div>
        ) : (
          <div className="connector-squircle-content connector-monogram" style={getConnectorMonogramStyle(connector.id)} aria-hidden="true">
            {getConnectorMonogram(displayName)}
          </div>
        )}
      </div>
    </button>
  )
})

InstalledStripItem.displayName = 'InstalledStripItem'

const ConnectorCard = memo(function ConnectorCard({
  connector,
  connecting,
  onConnect,
  onDisconnect,
  onDetails,
  icon,
  tier = 'external',
  bindingMode = false,
  selectedToolCount = 0,
  recommendedToolCount = 0,
  exposureState = null,
  onToggleRecommended,
  onToggleExposure,
  exposureToggleDisabled = false,
}: ConnectorCardProps) {
  const { t } = useTranslation()
  const { displayName, description } = resolveConnectorPresentation(connector, t)
  const isMessengerChannel = isMessengerChannelConnectorId(connector.id)
  const iconCandidate = CONNECTOR_ICONS[connector.id] || connector.icon_url
  const iconUrl = isRenderableConnectorImageUrl(iconCandidate) ? iconCandidate : null
  const [failedIconUrl, setFailedIconUrl] = useState<string | null>(null)
  const renderableIconUrl = iconUrl && iconUrl !== failedIconUrl ? iconUrl : null
  const iconGlyph = getConnectorGlyph(iconCandidate)
  const isNativeTileIcon = Boolean(renderableIconUrl && renderableIconUrl.startsWith('/connector-icons/native/'))
  const detectedTileIcon = useConnectorIconOwnsTile(isNativeTileIcon || isMessengerChannel ? null : renderableIconUrl)
  const isFullBleedIcon = isNativeTileIcon || detectedTileIcon
  const hasEmojiGlyph = Boolean(iconGlyph && iconGlyph !== GENERIC_PLUG_GLYPH)
  const showMonogram = !icon && !renderableIconUrl && !hasEmojiGlyph
  const ownsTile = isFullBleedIcon || showMonogram
  const isConnected = connector.is_connected
  const statusMessage = resolveBindingConnectorStatusMessage(connector, t)
  const normalizedStatus = String(connector.status || '').toLowerCase()
  const isError = normalizedStatus === 'error'
  const isExpired = normalizedStatus === 'expired' || normalizedStatus === 'reauth_required'
  const connectionPresentation = resolveConnectorConnectionPresentation(connector)
  const isCredentialSavedUnverified = connectionPresentation === 'credential_saved_unverified'
  const hasExistingConnection =
    isConnected || isExpired || isError
  const status = isError
    ? 'error'
    : (isExpired ? 'expired' : (isCredentialSavedUnverified ? 'saved-unverified' : connectionPresentation))
  const shouldUseConnectedVisual = status === 'connected'
  const definitionSelectable = isConnectorDefinitionSelectable(connector)
  const needsSetup = !definitionSelectable || !connector.is_ready || normalizedStatus === 'invalid_config'
  const mcpOriginLabel = connector.is_custom
    ? t('connectors.origin.userMcp')
    : t('connectors.origin.connectorMcp')
  const canOpenNativePlatform = isNativePlatformConnectorId(connector.id)
  const canOpenDetails = hasExistingConnection || isMessengerChannel || canOpenNativePlatform || bindingMode || connector.local_execution?.transport === 'stdio'
  const canTriggerConnect = !bindingMode && definitionSelectable && connector.is_ready !== false && !connecting && Boolean(onConnect)
  const hasBindingSelection = Boolean(bindingMode && selectedToolCount && selectedToolCount > 0)
  const providerMetadata = resolveConnectorProviderMetadata(connector)
  const providerEndpointLabel = providerMetadata.endpoint
    ? formatConnectorEndpoint(providerMetadata.endpoint)
    : null

  const handleCardClick = () => {
    if (bindingMode) {
      onToggleRecommended?.(connector.id)
      return
    }
    if (canOpenDetails) {
      onDetails(connector.id)
      return
    }
    if (canTriggerConnect && onConnect) onConnect(connector.id)
  }

  const handleCardKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!(canOpenDetails || canTriggerConnect || bindingMode)) return
    if (event.key !== 'Enter' && event.key !== ' ') return

    event.preventDefault()
    handleCardClick()
  }

  return (
    <div
      className={clsx(
        'connector-card group',
        `connector-card--tier-${tier}`,
        (shouldUseConnectedVisual || hasBindingSelection) && 'connector-card--connected',
        hasBindingSelection && 'connector-card--binding-selected',
        exposureState && `connector-card--binding-${exposureState}`,
        isCredentialSavedUnverified && 'connector-card--saved-unverified',
        status === 'disconnected' && !bindingMode && 'connector-card--disconnected',
        (canOpenDetails || canTriggerConnect || bindingMode) && 'connector-card--clickable'
      )}
      tabIndex={canOpenDetails || canTriggerConnect || bindingMode ? 0 : -1}
      role={canOpenDetails || canTriggerConnect || bindingMode ? 'button' : undefined}
      onKeyDown={handleCardKeyDown}
      onClick={handleCardClick}
    >
      <span className={clsx('connector-status-dot', `connector-status-dot--${status}`)} aria-hidden="true" />

      <div className={clsx('connector-squircle', `connector-squircle--tier-${tier}`, ownsTile && 'connector-squircle--app-tile')}>
        <span className={clsx('connector-tier-marker', `connector-tier-marker--${tier}`)} aria-hidden="true" />
        {tier === 'mcp' && (
          <span
            className={clsx(
              'connector-mcp-origin-badge',
              connector.is_custom ? 'connector-mcp-origin-badge--user' : 'connector-mcp-origin-badge--connector'
            )}
            title={mcpOriginLabel}
            aria-label={mcpOriginLabel}
          >
            {connector.is_custom ? <User size={9} /> : <Box size={9} />}
          </span>
        )}
        {icon ? (
          <div className="connector-squircle-content flex items-center justify-center w-full h-full text-ide-text/80">{icon}</div>
        ) : renderableIconUrl ? (
          <div className={clsx(
            'connector-squircle-content w-full h-full flex items-center justify-center',
            isFullBleedIcon ? 'p-0' : isMessengerChannel ? 'p-0.5' : 'p-1.5'
          )}>
            <img
              src={renderableIconUrl}
              alt={displayName}
              onError={() => setFailedIconUrl(renderableIconUrl)}
              className={clsx(
                'w-full h-full',
                isFullBleedIcon ? 'object-cover' : isMessengerChannel ? 'object-cover rounded-full' : 'object-contain'
              )}
            />
          </div>
        ) : hasEmojiGlyph ? (
          <div className="connector-squircle-content flex items-center justify-center w-full h-full text-[1.4rem]">{iconGlyph}</div>
        ) : (
          <div className="connector-squircle-content connector-monogram" style={getConnectorMonogramStyle(connector.id)} aria-hidden="true">
            {getConnectorMonogram(displayName)}
          </div>
        )}
      </div>

      <div className="connector-card-body">
        <h3 className="connector-card-name" title={displayName}>{displayName}</h3>
        {description && (
          <p className="connector-card-description" title={description}>{description}</p>
        )}
        {bindingMode && recommendedToolCount > 0 && (
          <div className="connector-card-binding-summary">
            <span className={clsx(
              'connector-card-binding-count',
              hasBindingSelection && 'connector-card-binding-count--selected',
            )}>
              {hasBindingSelection ? <Check size={10} aria-hidden="true" /> : <Plus size={10} aria-hidden="true" />}
              {t('connectors.binding.selectedOf', {
                selected: selectedToolCount || 0,
                total: recommendedToolCount || 0,
              })}
            </span>
            {hasBindingSelection && exposureState && (
              <ConnectorExposureBadge
                state={exposureState}
                disabled={exposureToggleDisabled}
                onToggle={onToggleExposure ? () => onToggleExposure(connector.id) : undefined}
              />
            )}
          </div>
        )}
        <div className="connector-card-tags">
          <span className={clsx('connector-card-tier-label', `connector-card-tier-label--${tier}`)}>
            {t(`connectors.tiers.${tier}`)}
          </span>

          {providerMetadata.providerSurface && (
            <span className="connector-card-tier-label" title={providerMetadata.providerSurface}>
              {humanizeConnectorMetadataToken(providerMetadata.providerSurface)}
            </span>
          )}
          {providerEndpointLabel && (
            <span className="connector-card-tier-label" title={providerMetadata.endpoint || providerEndpointLabel}>
              {providerEndpointLabel}
            </span>
          )}
          {(providerMetadata.lifecycleStatus || providerMetadata.deprecated) && (
            <span className="connector-card-tier-label">
              {humanizeConnectorMetadataToken(providerMetadata.lifecycleStatus || 'deprecated')}
            </span>
          )}

          {isCredentialSavedUnverified && (
            <span className="connector-card-tier-label connector-card-verification-label--unverified">
              {t('connectors.card.savedUnverified')}
            </span>
          )}
        </div>
        {statusMessage && status !== 'connected' && (
          <p className="connector-card-status-text" title={statusMessage}>
            {statusMessage}
          </p>
        )}
      </div>

      <div className="connector-card-action-overlay">
        {bindingMode ? (
          <div className="connector-card-actions">
            <button
              onClick={(e) => { e.stopPropagation(); onToggleRecommended?.(connector.id); }}
              className={clsx('connector-action-btn', hasBindingSelection && 'text-ide-success border-ide-success/30')}
              title={hasBindingSelection ? t('connectors.binding.recommendedClear') : t('connectors.binding.recommendedAll')}
              aria-label={hasBindingSelection ? t('connectors.binding.recommendedClear') : t('connectors.binding.recommendedAll')}
            >
              {hasBindingSelection ? <Check size={14} /> : <Plus size={14} />}
            </button>
            <button
              onClick={(e) => { e.stopPropagation(); onDetails(connector.id); }}
              className="connector-action-btn"
              title={t('connectors.binding.openToolDetails')}
              aria-label={t('connectors.binding.openToolDetails')}
            >
              <Settings size={14} />
            </button>
          </div>
        ) : hasExistingConnection ? (
          <div className="connector-card-actions">
            <button
              onClick={(e) => { e.stopPropagation(); onDetails(connector.id); }}
              className="connector-action-btn"
              title={t('common.settings')}
              aria-label={t('common.settings')}
            >
              <Settings size={14} />
            </button>
            {onDisconnect && (
              <button
                onClick={(e) => { e.stopPropagation(); onDisconnect(connector.id); }}
                className="connector-action-btn connector-action-btn--danger"
                title={t('connectors.card.disconnect')}
                aria-label={t('connectors.card.disconnect')}
              >
                <Unplug size={14} />
              </button>
            )}
          </div>
        ) : connecting ? (
          <div className="connector-card-status-connecting" title={t('connectors.card.connecting')} aria-label={t('connectors.card.connecting')}>
            <Loader2 size={14} className="animate-spin" />
            <span className="sr-only">{t('connectors.card.connecting')}</span>
          </div>
        ) : needsSetup ? (
          <span className="connector-card-status-badge" title={t('connectors.card.setup')} aria-label={t('connectors.card.setup')}>
            <AlertCircle size={14} />
          </span>
        ) : (
          onConnect && (
            <button
              onClick={(e) => { e.stopPropagation(); onConnect(connector.id); }}
              className="connector-action-btn"
              title={t('connectors.card.connect')}
              aria-label={t('connectors.card.connect')}
            >
              <Plus size={16} />
            </button>
          )
        )}
      </div>
    </div>
  )
})

ConnectorCard.displayName = 'ConnectorCard'
