import React, { useEffect, useMemo, useState } from 'react'
import { ArrowLeft, X, Loader2, Wrench, Check, Plus, Trash2, Search, Info, ExternalLink } from 'lucide-react'
import clsx from 'clsx'
import { shallow } from 'zustand/shallow'
import apiClient from '../../api/client'
import useStore from '../../stores/useStore'

import { ConnectorSettingsSurface } from './shared/ConnectorSettingsSurface'
import ConnectorSkillsSurface from './shared/ConnectorSkillsSurface'
import { hasConnectorSkillLane } from './shared/connectorSkillSurface'
import { resolveConnectorPresentation, resolveConnectorToolPresentation } from './shared/connectorLocalization'
import { useConnectorIconOwnsTile } from './shared/connectorIconTileMode'

import {
  hasDeclaredConnectorCapabilities,
  resolveConnectorProviderMetadata,
} from './shared/providerGrouping'
import { useTranslation } from '../../locales'

import { projectConnectorAuthPresentation } from './authPresentation'
import LocalMcpApprovalPanel from './LocalMcpApprovalPanel'

// Reuse interfaces if possible, or redefine locally if not exported.
// Ideally these should be in a shared types file, but for now I'll adhere to the pattern.
interface ConnectorDetailsModalProps {
    connector: any // Using any to match existing loose typing in ConnectorsModal, but referencing the shape
    onClose: () => void
    mode?: 'manage' | 'processor_tool_binding'
    selectedToolNames?: string[]
    onToggleBindingTool?: (toolName: string) => void
    /** true면 모달 오버레이 없이 커넥터 모달의 메인 패널 안에 인라인 렌더된다(목록→상세 전환). */
    inline?: boolean
}

type ConnectorMetadata = Record<string, unknown>
type ConnectorToolsState = Record<string, unknown>
type McpToolsLoadingState = Record<string, unknown>

type ConnectorDetailTab = 'capabilities' | 'settings' | 'skills'

interface StoreState {
  connectorTools: ConnectorToolsState
  mcpToolsLoading: McpToolsLoadingState
  loadConnectorTools: (connectorId: string) => void
  registerMCPTools: (connectorId: string) => Promise<void> | void
  removeMCPTools: (connectorId: string) => Promise<void> | void
  toggleTool: (connectorId: string, toolName: string, isCurrentlyRegistered: boolean) => Promise<boolean> | boolean
}

const TOOL_DESCRIPTION_PREVIEW_MAX_LENGTH = 112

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

/* Mirrors the ConnectorsModal monogram fallback: icon-less connectors (and the
   legacy 🔌 default glyph) render a deterministic pastel monogram tile. */
const GENERIC_PLUG_GLYPH = '🔌'

function getConnectorMonogramStyle(connectorId: string): React.CSSProperties {
  let hash = 0
  for (let i = 0; i < connectorId.length; i += 1) {
    hash = ((hash * 31) + connectorId.charCodeAt(i)) >>> 0
  }
  return { '--monogram-hue': String(hash % 360) } as React.CSSProperties
}

function getCapabilityDescriptionPreview(text: string | undefined, fallback: string): string {
  const normalized = (text || '').trim()
  if (!normalized) return fallback

  const firstLine = normalized.split('\n')[0].trim()
  if (firstLine.length <= TOOL_DESCRIPTION_PREVIEW_MAX_LENGTH) {
    return firstLine
  }

  return `${firstLine.slice(0, TOOL_DESCRIPTION_PREVIEW_MAX_LENGTH).trimEnd()}…`
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function getText(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

function getStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []

  const normalized: string[] = []
  for (const item of value) {
    const text = getText(item)
    if (!text || normalized.includes(text)) continue
    normalized.push(text)
  }
  return normalized
}

function getStructuredSelectableAuthModes(connector: unknown): string[] {
  if (!isRecord(connector) || !isRecord(connector.auth_capability)) return []
  const supportedModes = connector.auth_capability.supported_modes
  if (!Array.isArray(supportedModes)) return []

  const normalized: string[] = []
  for (const rawMode of supportedModes) {
    if (!isRecord(rawMode) || rawMode.selectable !== true) continue
    const mode = getText(rawMode.id)
    if (!mode || normalized.includes(mode)) continue
    normalized.push(mode)
  }
  return normalized
}

type ConnectorCapabilityAction = {
  id: string
  tool?: string
  label: string
  description?: string
  risk?: 'low' | 'medium' | 'high' | 'critical'
  presentation?: string
}

type ConnectorCapabilityDetailGroup = {
  id: string
  label: string
  description?: string
  collapsed: boolean
  tools: string[]
}

type ConnectorCapabilitySurface = {
  contractVersion?: number
  operatingPattern?: string
  summary?: string
  actions: ConnectorCapabilityAction[]
  detailGroups: ConnectorCapabilityDetailGroup[]
  policySurfaces: string[]
}

const CONNECTOR_ACTION_RISKS = new Set(['low', 'medium', 'high', 'critical'])

function normalizeConnectorActionRisk(value: unknown): ConnectorCapabilityAction['risk'] | undefined {
  const normalized = getText(value)?.toLowerCase()
  return normalized && CONNECTOR_ACTION_RISKS.has(normalized)
    ? normalized as ConnectorCapabilityAction['risk']
    : undefined
}

function readCapabilitySurface(metadata: ConnectorMetadata): ConnectorCapabilitySurface {
  const rawSurface = isRecord(metadata.capability_surface) ? metadata.capability_surface : {}
  const rawActions = Array.isArray(rawSurface.actions)
    ? rawSurface.actions
    : Array.isArray(metadata.actions)
      ? metadata.actions
      : []
  const rawDetailGroups = Array.isArray(rawSurface.detail_groups)
    ? rawSurface.detail_groups
    : Array.isArray(rawSurface.tool_groups)
      ? rawSurface.tool_groups
      : []

  const actions: ConnectorCapabilityAction[] = []
  const seenActions = new Set<string>()
  rawActions.forEach((entry, index) => {
    if (!isRecord(entry)) return
    const tool = getText(entry.tool) || getText(entry.tool_name) || undefined
    const id = getText(entry.id) || tool || `action-${index}`
    if (seenActions.has(id)) return
    seenActions.add(id)
    actions.push({
      id,
      tool,
      label: getText(entry.label) || humanizeToken(id),
      description: getText(entry.description) || undefined,
      risk: normalizeConnectorActionRisk(entry.risk),
      presentation: getText(entry.presentation) || undefined,
    })
  })

  const detailGroups: ConnectorCapabilityDetailGroup[] = []
  const seenGroups = new Set<string>()
  rawDetailGroups.forEach((entry, index) => {
    if (!isRecord(entry)) return
    const tools = getStringList(entry.tools)
    if (tools.length === 0) return
    const id = getText(entry.id) || `detail-${index}`
    if (seenGroups.has(id)) return
    seenGroups.add(id)
    detailGroups.push({
      id,
      label: getText(entry.label) || humanizeToken(id),
      description: getText(entry.description) || undefined,
      collapsed: typeof entry.collapsed === 'boolean' ? entry.collapsed : true,
      tools,
    })
  })

  return {
    contractVersion: typeof rawSurface.contract_version === 'number' ? rawSurface.contract_version : undefined,
    operatingPattern: getText(rawSurface.operating_pattern) || undefined,
    summary: getText(rawSurface.summary) || undefined,
    actions,
    detailGroups,
    policySurfaces: getStringList(rawSurface.policy_surfaces),
  }
}

function toolMatchesSearch(tool: any, searchTerm: string): boolean {
  const normalizedSearch = searchTerm.trim().toLowerCase()
  if (!normalizedSearch) return true
  const name = String(tool?.name || '').toLowerCase()
  const description = String(tool?.description || '').toLowerCase()
  return name.includes(normalizedSearch) || description.includes(normalizedSearch)
}

function actionMatchesSearch(action: ConnectorCapabilityAction, searchTerm: string): boolean {
  const normalizedSearch = searchTerm.trim().toLowerCase()
  if (!normalizedSearch) return true
  return [action.id, action.tool, action.label, action.description]
    .filter(Boolean)
    .some((value) => String(value).toLowerCase().includes(normalizedSearch))
}

function humanizeToken(value: string): string {
  const normalized = value.trim().toLowerCase()
  if (!normalized) return value
  if (normalized.includes('->')) {
    return normalized.split('->').map((part) => humanizeToken(part)).join(' → ')
  }
  if (normalized === 'oauth2') return 'OAuth 2.0'
  if (normalized === 'aksk_jwt') return 'AK/SK JWT'
  if (normalized === 'rest') return 'REST'
  if (normalized === 'mcp') return 'MCP'
  if (normalized === 'api') return 'API'

  return normalized
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => (part.length <= 4 ? part.toUpperCase() : `${part[0].toUpperCase()}${part.slice(1)}`))
    .join(' ')
}

function resolveCapabilityLabel<TKey extends string>(
  capability: string,
  t: (key: TKey) => string
): string {
  const key = `connectorDetails.details.capabilityLabels.${capability}`
  const translated = t(key as TKey)
  if (translated !== key) return translated
  return humanizeToken(capability)
}

export default function ConnectorDetailsModal({
    connector,
    onClose,
    mode = 'manage',
    selectedToolNames = [],
    onToggleBindingTool,
    inline = false,
}: ConnectorDetailsModalProps) {
    const { t } = useTranslation()
    const {
        connectorTools,
        mcpToolsLoading,
        loadConnectorTools,
        registerMCPTools,
        removeMCPTools,
        toggleTool
    } = useStore((state) => ({
        connectorTools: ((state as any).connectorTools || {}) as ConnectorToolsState,
        mcpToolsLoading: ((state as any).mcpToolsLoading || {}) as McpToolsLoadingState,
        loadConnectorTools: (state as any).loadConnectorTools as (connectorId: string) => void,
        registerMCPTools: (state as any).registerMCPTools as (connectorId: string) => Promise<void> | void,
        removeMCPTools: (state as any).removeMCPTools as (connectorId: string) => Promise<void> | void,
        toggleTool: (state as any).toggleTool as (connectorId: string, toolName: string, isCurrentlyRegistered: boolean) => Promise<boolean> | boolean,
    }), shallow) as StoreState

    const tools = connectorTools[connector.id]
    const toolsLoading = mcpToolsLoading[connector.id] // 'registering' | 'removing' | undefined
    const isProcessorToolBindingMode = mode === 'processor_tool_binding'
    const selectedBindingToolSet = useMemo(() => new Set((selectedToolNames || []).filter(Boolean)), [selectedToolNames])
    const areToolsLoading = tools === 'loading'
    const [searchTerm, setSearchTerm] = useState('')
    const [connectorDetail, setConnectorDetail] = useState<any | null>(null)

    useEffect(() => {
        let disposed = false

        setConnectorDetail(null)
        void apiClient.getConnectorDetail(connector.id)
            .then((detail) => {
                if (!disposed) {
                    setConnectorDetail(detail)
                }
            })
            .catch((error) => {
                console.error(`Failed to load connector detail for '${connector.id}':`, error)
            })

        return () => {
            disposed = true
        }
    }, [connector.id])

    const resolvedConnector = useMemo(() => {
        if (!connectorDetail) return connector

        return {
            ...connector,
            ...connectorDetail,
            metadata: {
                ...((connector?.metadata as ConnectorMetadata) || {}),
                ...((connectorDetail?.metadata as ConnectorMetadata) || {}),
            },
        }
    }, [connector, connectorDetail])

    const metadata = (resolvedConnector?.metadata || {}) as ConnectorMetadata

    const providerMetadata = useMemo(
        () => resolveConnectorProviderMetadata(resolvedConnector),
        [resolvedConnector]
    )

    const authPresentation = useMemo(
        () => projectConnectorAuthPresentation(resolvedConnector),
        [resolvedConnector]
    )
    const showConnectionPresentation = authPresentation.items.length > 0 || authPresentation.issues.length > 0
    const hasDeclaredCapabilities = useMemo(
        () => hasDeclaredConnectorCapabilities(resolvedConnector),
        [resolvedConnector]
    )
    const connectorType = connector?.connector_type || connector?.type || ''
    const resolvedConnectorType = resolvedConnector?.connector_type || resolvedConnector?.type || connectorType
    const isNative = resolvedConnectorType === 'native' || metadata?.ui_group === 'native'
    const hasSkillsLane = hasConnectorSkillLane(metadata)
    const [activeTab, setActiveTab] = useState<ConnectorDetailTab>('capabilities')

    useEffect(() => {
        setActiveTab('capabilities')
        setSearchTerm('')
    }, [connector?.id])

    const toolsArray = Array.isArray(tools) ? tools : []
    const filteredTools = toolsArray.filter((tool: any) => toolMatchesSearch(tool, searchTerm))

    const capabilitySurface = useMemo(() => readCapabilitySurface(metadata), [metadata])
    const connectorActions = useMemo(() => capabilitySurface.actions.map((action) => ({
        ...action,
        ...resolveConnectorToolPresentation(resolvedConnector.id, {
            id: action.id, label: action.label, description: action.description || '',
        }, t),
    })), [capabilitySurface.actions, resolvedConnector.id, t])
    const filteredConnectorActions = useMemo(
        () => connectorActions.filter((action) => actionMatchesSearch(action, searchTerm)),
        [connectorActions, searchTerm]
    )
    const actionToolNames = useMemo(() => new Set(
        connectorActions.flatMap((action) => action.tool ? [action.tool] : [])
    ), [connectorActions])
    const toolsByName = useMemo(() => {
        const index = new Map<string, any>()
        for (const tool of toolsArray) {
            if (tool?.name) index.set(String(tool.name), tool)
        }
        return index
    }, [toolsArray])
    const detailToolGroups = useMemo(() => {
        const groupedToolNames = new Set<string>()
        const groups = capabilitySurface.detailGroups.flatMap((group) => {
            const groupTools = group.tools.flatMap((toolName) => {
                groupedToolNames.add(toolName)
                const tool = toolsByName.get(toolName) || {
                    name: toolName,
                    description: '',
                    registered: true,
                    source: 'metadata',
                }
                return toolMatchesSearch(tool, searchTerm) ? [tool] : []
            })
            return groupTools.length > 0 ? [{ ...group, tools: groupTools }] : []
        })

        const ungroupedTools = filteredTools.filter((tool: any) => {
            const name = String(tool?.name || '')
            return name && !actionToolNames.has(name) && !groupedToolNames.has(name)
        })
        if (ungroupedTools.length > 0) {
            groups.push({
                id: 'other',
                label: 'Other tools',
                description: undefined,
                collapsed: true,
                tools: ungroupedTools,
            })
        }
        return groups
    }, [actionToolNames, capabilitySurface.detailGroups, filteredTools, searchTerm, toolsByName])
    const hasCapabilitySurface = connectorActions.length > 0 || capabilitySurface.detailGroups.length > 0

    const showCapabilities = activeTab === 'capabilities'
    const showSettings = activeTab === 'settings'
    const showSkills = activeTab === 'skills'
    const shouldLoadConnectorTools = showCapabilities && (
        !hasCapabilitySurface ||
        !isNative ||
        searchTerm.trim().length > 0
    )

    useEffect(() => {
        if (!shouldLoadConnectorTools) return
        if (tools === 'loading' || Array.isArray(tools)) return
        loadConnectorTools(connector.id)
    }, [connector.id, loadConnectorTools, shouldLoadConnectorTools, tools])
    const canManageTools = !isNative && !isProcessorToolBindingMode
    const canManageMcpTools = resolvedConnectorType === 'mcp' && !isProcessorToolBindingMode
    const requiresLocalMcpApproval = canManageMcpTools && resolvedConnector?.local_execution?.approval_required === true
    const canBindTools = isProcessorToolBindingMode && typeof onToggleBindingTool === 'function'
    const { displayName, description: connectorDescription } = resolveConnectorPresentation(resolvedConnector, t)
    const connectorIconUrl = isRenderableConnectorImageUrl(resolvedConnector.icon_url) ? resolvedConnector.icon_url : null
    const connectorGlyph = getConnectorGlyph(resolvedConnector.icon_url)
    const isNativeTileIconUrl = Boolean(connectorIconUrl && connectorIconUrl.startsWith('/connector-icons/native/'))
    const detectedTileIcon = useConnectorIconOwnsTile(isNativeTileIconUrl ? null : connectorIconUrl)
    const iconOwnsTile = isNativeTileIconUrl || detectedTileIcon

    const connectorDetailsLinks = useMemo(() => {
        const entries = [
            ['official_url', t('connectorDetails.details.officialSite')],
            ['documentation_url', t('connectorDetails.details.documentation')],
            ['api_reference_url', t('connectorDetails.details.apiReference')],
            ['service_home_url', t('connectorDetails.details.serviceHome')],
            ['oauth_guide_url', t('connectorDetails.details.oauthGuide')],
        ] as const

        return entries.flatMap(([key, label]) => {
            const url = getText(metadata[key])
            return url ? [{ key, label, url }] : []
        })
    }, [metadata, t])

    const connectorDetailsFacts = useMemo(() => {
        const factItems: Array<{ key: string; label: string; value: string }> = []
        const availabilityStatus = isRecord(resolvedConnector?.availability)
            ? getText(resolvedConnector.availability.status)
            : null
        const configuredScopes = Array.isArray(resolvedConnector?.scopes) ? resolvedConnector.scopes : []
        const toolsAvailable = typeof metadata.tools_available === 'number'
            ? String(metadata.tools_available)
            : null
        const registeredTools = Array.isArray(tools) ? String(tools.length) : null

        const connectorTypeValue = getText(resolvedConnectorType)
        if (connectorTypeValue) {
            factItems.push({
                key: 'connector-type',
                label: t('connectorDetails.details.connectorType'),
                value: humanizeToken(connectorTypeValue),
            })
        }


        if (providerMetadata.providerSurface) {
            factItems.push({
                key: 'provider-surface',
                label: t('connectorDetails.details.providerSurface'),
                value: humanizeToken(providerMetadata.providerSurface),
            })
        }

        if (providerMetadata.endpoint) {
            factItems.push({
                key: 'provider-endpoint',
                label: t('connectorDetails.details.endpoint'),
                value: providerMetadata.endpoint,
            })
        }

        if (providerMetadata.credentialProfile) {
            factItems.push({
                key: 'credential-profile',
                label: t('connectorDetails.details.credentialProfile'),
                value: providerMetadata.credentialProfile,
            })
        }

        const lifecycleStatus = providerMetadata.lifecycleStatus || (providerMetadata.deprecated ? 'deprecated' : null)
        if (lifecycleStatus) {
            factItems.push({
                key: 'lifecycle',
                label: t('connectorDetails.details.lifecycle'),
                value: humanizeToken(lifecycleStatus),
            })
        }

        if (providerMetadata.replacementName || providerMetadata.replacementId) {
            factItems.push({
                key: 'replacement',
                label: t('connectorDetails.details.replacement'),
                value: providerMetadata.replacementName || providerMetadata.replacementId || '',
            })
        }

        if (providerMetadata.apiCompatible !== null) {
            const compatibilityStatus = providerMetadata.apiCompatible
                ? t('connectorDetails.details.compatible')
                : t('connectorDetails.details.incompatible')
            factItems.push({
                key: 'api-compatibility',
                label: t('connectorDetails.details.apiCompatibility'),
                value: providerMetadata.apiCompatibilityReason
                    ? `${compatibilityStatus} — ${providerMetadata.apiCompatibilityReason}`
                    : compatibilityStatus,
            })
        }

        if (providerMetadata.readOnly) {
            factItems.push({
                key: 'access-mode',
                label: t('connectorDetails.details.accessMode'),
                value: t('connectorDetails.details.readOnly'),
            })
        }

        if (availabilityStatus) {
            factItems.push({
                key: 'availability',
                label: t('connectorDetails.details.availability'),
                value: humanizeToken(availabilityStatus),
            })
        }

        const apiFamily = getText(metadata.api_family)
        if (apiFamily) {
            factItems.push({
                key: 'api-family',
                label: t('connectorDetails.details.apiFamily'),
                value: apiFamily,
            })
        }

        const oauthProvider = getText(metadata.oauth_provider)
        if (oauthProvider) {
            factItems.push({
                key: 'oauth-provider',
                label: t('connectorDetails.details.oauthProvider'),
                value: oauthProvider,
            })
        }

        if (toolsAvailable) {
            factItems.push({
                key: 'tools-available',
                label: t('connectorDetails.details.toolsAvailable'),
                value: toolsAvailable,
            })
        }


        if (registeredTools !== null) {
            factItems.push({
                key: 'registered-tools',
                label: t('connectorDetails.details.registeredTools'),
                value: registeredTools,
            })
        }

        if (!toolsAvailable && configuredScopes.length > 0) {
            factItems.push({
                key: 'scope-count',
                label: t('connectorDetails.details.scopes'),
                value: String(configuredScopes.length),
            })
        }

        return factItems
    }, [metadata, providerMetadata, resolvedConnector, resolvedConnectorType, t, tools])

    const connectorCapabilities = useMemo(
        () => providerMetadata.serviceCapabilities,
        [providerMetadata.serviceCapabilities]
    )

    const connectorCapabilityDocs = useMemo(() => {
        if (!isRecord(metadata.capability_docs)) return []

        return Object.entries(metadata.capability_docs).flatMap(([capability, rawUrl]) => {
            const url = getText(rawUrl)
            if (!url) return []
            return [
                {
                    capability,
                    label: resolveCapabilityLabel(capability, t),
                    url,
                },
            ]
        })
    }, [metadata, t])

    const connectorScopes = useMemo(() => {
        const scopeValues = Array.isArray(resolvedConnector?.scopes) ? resolvedConnector.scopes : metadata.scopes
        return getStringList(scopeValues)
    }, [metadata.scopes, resolvedConnector?.scopes])

    const connectorNotes = getText(metadata.notes)
    const showConnectorDetailsPanel = (
        connectorDetailsLinks.length > 0 ||
        connectorDetailsFacts.length > 0 ||
        connectorCapabilities.length > 0 ||
        connectorCapabilityDocs.length > 0 ||
        connectorScopes.length > 0 ||
        Boolean(connectorNotes)
    )

    const settingsContent = showSettings
        ? <ConnectorSettingsSurface resolvedConnector={resolvedConnector} />
        : null
    const skillsContent = showSkills
        ? <ConnectorSkillsSurface metadata={metadata} />
        : null

    const renderToolRow = (tool: any) => {
        const descriptionText = (tool.description || '').trim()
        const descriptionFallback = t('connectorDetails.capabilities.noDescription')
        const descriptionPreview = getCapabilityDescriptionPreview(descriptionText, descriptionFallback)
        const descriptionFull = descriptionText || descriptionFallback
        const showDescriptionHint = Boolean(descriptionText) &&
          (descriptionText.length > TOOL_DESCRIPTION_PREVIEW_MAX_LENGTH ||
            descriptionText.includes('\n') ||
            descriptionText !== descriptionPreview)

        const toolName = String(tool.name || '')
        const isBindingSelected = selectedBindingToolSet.has(toolName)
        const isActive = isProcessorToolBindingMode ? isBindingSelected : Boolean(tool.registered)

        return (
            <div key={tool.name} className="group flex items-center justify-between p-3.5 rounded-xl border border-ide-border hover:border-ide-accent/30 transition-all duration-200">
                <div className="connector-details-tool-row">
                    <div className={clsx(
                        "mt-0.5 p-2 rounded-lg border text-ide-muted transition-colors",
                        isActive ? "text-ide-success" : "bg-ide-bg border-ide-border"
                    )}>
                        <Wrench size={14} />
                    </div>
                    <div className="connector-details-tool-meta">
                        <div className="connector-details-tool-title-wrap">
                            <span className="text-sm font-semibold text-ide-text truncate">{tool.name}</span>
                            {isActive && (
                                <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium text-ide-success border">
                                    {isProcessorToolBindingMode ? 'Selected' : (isNative ? t('connectorDetails.capabilities.available') : t('connectorDetails.capabilities.active'))}
                                </span>
                            )}
                            {isNative && (
                                <span className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-medium text-ide-accent border">
                                    {t('connectorDetails.capabilities.builtIn')}
                                </span>
                            )}
                            {showDescriptionHint && (
                                <span
                                    className="connector-details-tool-hint"
                                    title={descriptionFull}
                                >
                                    <Info size={11} />
                                </span>
                            )}
                        </div>
                        <p
                            className="connector-details-tool-description"
                            title={descriptionFull}
                        >
                            {descriptionPreview}
                        </p>
                    </div>
                </div>

                {(canManageTools || canBindTools) && (
                    <button
                        onClick={() => {
                            if (canBindTools) {
                                onToggleBindingTool?.(toolName)
                                return
                            }
                            toggleTool(connector.id, tool.name, tool.registered)
                        }}
                        className={clsx(
                            "flex-shrink-0 ml-2 w-9 h-9 flex items-center justify-center rounded-lg transition-all duration-200 border",
                            isActive
                                ? "bg-ide-bg text-ide-success hover:border-ide-success"
                                : "bg-ide-bg border-ide-border text-ide-muted hover:text-ide-text hover:border-ide-accent"
                        )}
                        title={canBindTools ? (isBindingSelected ? 'Remove from processor' : 'Add to processor') : (tool.registered ? t('connectorDetails.capabilities.unregisterTool') : t('connectorDetails.capabilities.registerTool'))}
                    >
                        {isActive ? <Check size={16} strokeWidth={2.5} /> : <Plus size={16} strokeWidth={2.5} />}
                    </button>
                )}
            </div>
        )
    }

    const renderActionCard = (action: ConnectorCapabilityAction) => {
        const backingTool = action.tool ? toolsByName.get(action.tool) : null
        const description = action.description || backingTool?.description || t('connectorDetails.capabilities.noDescription')
        const riskLabel = action.risk ? t(`connectorDetails.capabilities.risk.${action.risk}` as any) : null
        const actionToolName = action.tool || ''
        const isBindingSelected = actionToolName ? selectedBindingToolSet.has(actionToolName) : false
        const isActionRegistered = Boolean(backingTool?.registered)
        const canToggleActionTool = canManageTools && Boolean(actionToolName && backingTool)

        return (
            <div
                key={action.id}
                className={clsx(
                    "connector-details-action-card",
                    isProcessorToolBindingMode && actionToolName && "cursor-pointer",
                    isBindingSelected && "ring-1"
                )}
                onClick={() => {
                    if (!isProcessorToolBindingMode || !actionToolName) return
                    onToggleBindingTool?.(actionToolName)
                }}
                role={isProcessorToolBindingMode && actionToolName ? 'button' : undefined}
                tabIndex={isProcessorToolBindingMode && actionToolName ? 0 : undefined}
                onKeyDown={(event) => {
                    if (!isProcessorToolBindingMode || !actionToolName) return
                    if (event.key !== 'Enter' && event.key !== ' ') return
                    event.preventDefault()
                    onToggleBindingTool?.(actionToolName)
                }}
            >
                <div className="connector-details-action-card-shell">
                    <div className="connector-details-action-icon">
                        <Wrench size={15} />
                    </div>
                    <div className="connector-details-action-meta">
                        <div className="connector-details-action-title-row">
                            <h4 className="connector-details-action-title">{action.label}</h4>
                            <span className="connector-details-action-badge">
                                {t('connectorDetails.capabilities.actionBadge')}
                            </span>
                            {riskLabel && (
                                <span className="connector-details-risk-badge">
                                    {riskLabel}
                                </span>
                            )}
                            {isProcessorToolBindingMode && actionToolName && (
                                <span className={clsx(
                                    "inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold",
                                    isBindingSelected
                                        ? "text-ide-success"
                                        : "border-ide-border bg-ide-bg text-ide-muted"
                                )}>
                                    {isBindingSelected ? 'Selected' : 'Add'}
                                </span>
                            )}
                            {canToggleActionTool && (
                                <button
                                    type="button"
                                    onClick={(event) => {
                                        event.stopPropagation()
                                        void toggleTool(connector.id, actionToolName, isActionRegistered)
                                    }}
                                    className={clsx(
                                        "ml-auto inline-flex h-7 w-7 items-center justify-center rounded-lg border transition-colors",
                                        isActionRegistered
                                            ? "bg-ide-bg text-ide-success hover:border-ide-success"
                                            : "border-ide-border bg-ide-bg text-ide-muted hover:border-ide-accent hover:text-ide-text"
                                    )}
                                    title={isActionRegistered ? t('connectorDetails.capabilities.unregisterTool') : t('connectorDetails.capabilities.registerTool')}
                                    aria-label={isActionRegistered ? t('connectorDetails.capabilities.unregisterTool') : t('connectorDetails.capabilities.registerTool')}
                                >
                                    {isActionRegistered ? <Check size={14} strokeWidth={2.5} /> : <Plus size={14} strokeWidth={2.5} />}
                                </button>
                            )}
                        </div>
                        <p className="connector-details-action-description" title={description}>{description}</p>
                        {action.tool && (
                            <p className="connector-details-backing-tool">
                                {t('connectorDetails.capabilities.backingTool')}: <code>{action.tool}</code>
                            </p>
                        )}
                    </div>
                </div>
            </div>
        )
    }

    const detailSurface = (
            <div
                className={clsx(
                    'connector-details-modal flex flex-col overflow-hidden',
                    inline
                        ? 'connector-details-modal--inline'
                        : 'modal-surface-solid modal-product-opaque connector-modal animate-in fade-in zoom-in-95 duration-200',
                    showSettings && 'connector-details-modal--settings',
                    showSkills && 'connector-details-modal--skills',
                    showCapabilities && 'connector-details-modal--capabilities',
                )}
            >
                {/* Header */}
                <div className="surface-divider-bottom connector-details-modal-header flex items-center justify-between px-5 py-4">
                    <div className="connector-details-modal-header-row flex items-center gap-4">
                        {inline && (
                            <button
                                type="button"
                                onClick={onClose}
                                className="connector-details-modal-back btn-icon p-2 rounded-lg hover:bg-ide-hover transition-colors"
                                aria-label={t('connectors.binding.back')}
                                title={t('connectors.binding.back')}
                            >
                                <ArrowLeft size={16} />
                            </button>
                        )}
                        <div className="label-surface surface-outline flex items-center justify-center w-10 h-10 rounded-xl overflow-hidden shadow-none">
                            {connectorIconUrl ? (
                                <img
                                    src={connectorIconUrl}
                                    alt={displayName}
                                    className={iconOwnsTile ? 'w-full h-full object-cover' : 'w-6 h-6 object-contain'}
                                />
                            ) : connectorGlyph && connectorGlyph !== GENERIC_PLUG_GLYPH ? (
                                <span className="text-lg leading-none" aria-hidden="true">{connectorGlyph}</span>
                            ) : (
                                <span className="connector-monogram text-sm" style={getConnectorMonogramStyle(resolvedConnector.id)} aria-hidden="true">
                                    {(displayName.trim() ? [...displayName.trim()][0] : '?').toUpperCase()}
                                </span>
                            )}
                        </div>
                        <div className="connector-details-modal-title">
                            <h2 className="text-base font-bold text-ide-text leading-tight">{displayName}</h2>
                            <p className="text-xs text-ide-muted opacity-80">
                                {isProcessorToolBindingMode ? 'Choose action/core/raw tools for this processor.' : t('connectorDetails.headerSubtitle')}
                            </p>
                        </div>
                    </div>
                    {!inline && (
                        <button onClick={onClose} className="connector-details-modal-close btn-icon p-2 rounded-lg hover:bg-ide-hover transition-colors">
                            <X size={18} />
                        </button>
                    )}
                </div>

                {/* Toolbar */}
                <div className="surface-divider-bottom connector-details-modal-toolbar-shell px-5 py-3">
                    <div
                        className={clsx(
                            'connector-details-toolbar',
                            'connector-details-toolbar--with-tabs',
                        )}
                    >
                        <div
                            className="connector-details-tab-rail label-surface surface-outline flex items-center gap-2 rounded-lg p-1"
                            role="tablist"
                            aria-label={t('connectorDetails.tabs.label')}
                        >
                                <button
                                    type="button"
                                    id="connector-details-tab-capabilities"
                                    role="tab"
                                    aria-selected={activeTab === 'capabilities'}
                                    aria-controls="connector-details-panel-capabilities"
                                    onClick={() => setActiveTab('capabilities')}
                                    className={clsx(
                                        "connector-details-tab-btn px-3 py-1 text-[11px] font-semibold rounded-md transition-colors",
                                        activeTab === 'capabilities'
                                            ? "bg-ide-accent text-white"
                                            : "text-ide-muted hover:text-ide-text"
                                    )}
                                >
                                    {t('connectorDetails.tabs.capabilities')}
                                </button>
                                <button
                                    type="button"
                                    id="connector-details-tab-settings"
                                    role="tab"
                                    aria-selected={activeTab === 'settings'}
                                    aria-controls="connector-details-panel-settings"
                                    onClick={() => setActiveTab('settings')}
                                    className={clsx(
                                        "connector-details-tab-btn px-3 py-1 text-[11px] font-semibold rounded-md transition-colors",
                                        activeTab === 'settings'
                                            ? "bg-ide-accent text-white"
                                            : "text-ide-muted hover:text-ide-text"
                                    )}
                                >
                                    {t('connectorDetails.tabs.settings')}
                                </button>
                                <button
                                    type="button"
                                    id="connector-details-tab-skills"
                                    role="tab"
                                    aria-selected={activeTab === 'skills'}
                                    aria-controls="connector-details-panel-skills"
                                    onClick={() => setActiveTab('skills')}
                                    className={clsx(
                                        "connector-details-tab-btn px-3 py-1 text-[11px] font-semibold rounded-md transition-colors",
                                        activeTab === 'skills'
                                            ? "bg-ide-accent text-white"
                                            : "text-ide-muted hover:text-ide-text"
                                    )}
                                >
                                    {t('connectorDetails.tabs.skills')}
                                    {hasSkillsLane && <span className="connector-details-tab-dot" aria-hidden="true" />}
                                </button>
                            </div>

                        {showCapabilities && (
                            <div className="connector-details-toolbar-controls">
                                <div className="connector-details-search-wrap group">
                                    <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-ide-muted group-focus-within:text-ide-accent transition-colors" />
                                    <input
                                        type="text"
                                        placeholder={t('connectorDetails.searchPlaceholder')}
                                        value={searchTerm}
                                        onChange={(e) => setSearchTerm(e.target.value)}
                                        className="connector-details-search-field border border-ide-border"
                                    />
                                </div>

                                {canManageMcpTools && (
                                    <div className="flex gap-2">
                                        <button
                                            onClick={() => registerMCPTools(connector.id)}
                                            hidden={requiresLocalMcpApproval}
                                            disabled={requiresLocalMcpApproval || toolsLoading === 'registering' || areToolsLoading}
                                            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-ide-accent border rounded-lg hover:bg-ide-accent hover:text-white hover:border-ide-accent transition-all disabled:opacity-50 disabled:pointer-events-none"
                                        >
                                            {toolsLoading === 'registering' ? <Loader2 size={13} className="animate-spin" /> : <Plus size={13} />}
                                            <span>{t('connectorDetails.actions.registerAll')}</span>
                                        </button>
                                        <button
                                            onClick={() => removeMCPTools(connector.id)}
                                            disabled={toolsLoading === 'removing' || areToolsLoading}
                                            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-ide-muted bg-ide-bg border border-ide-border rounded-lg hover:text-ide-error transition-all disabled:opacity-50 disabled:pointer-events-none"
                                        >
                                            {toolsLoading === 'removing' ? <Loader2 size={13} className="animate-spin" /> : <Trash2 size={13} />}
                                            <span>{t('connectorDetails.actions.removeAll')}</span>
                                        </button>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                </div>

                {/* Content */}
                <div
                    className="connector-details-modal-content flex-1 overflow-y-auto p-4 scrollbar-thin"
                    data-active-tab={activeTab}
                    id={`connector-details-panel-${activeTab}`}
                    role="tabpanel"
                    aria-labelledby={`connector-details-tab-${activeTab}`}
                >
                    {requiresLocalMcpApproval && (showCapabilities || showSettings) && (
                        <LocalMcpApprovalPanel connectorId={connector.id} onRegister={() => registerMCPTools(connector.id)} />
                    )}
                    {showCapabilities ? (
                        <div className="space-y-3">
                            {connectorDescription && (
                                <p className="text-xs leading-relaxed text-ide-muted whitespace-pre-wrap">{connectorDescription}</p>
                            )}

                            {showConnectionPresentation && (
                                <section className="rounded-xl border border-ide-border p-3.5">
                                    <div className="mb-3">
                                        <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                            {t('connectorDetails.connection.title')}
                                        </p>
                                        <p className="mt-1 text-xs leading-5 text-ide-muted">
                                            {t('connectorDetails.connection.description')}
                                        </p>
                                    </div>

                                    {authPresentation.items.length > 0 ? (
                                        <div className="space-y-3">
                                            {(['standard', 'advanced'] as const).map((group) => {
                                                const items = authPresentation.items.filter((item) => item.group === group)
                                                if (items.length === 0) return null
                                                return (
                                                    <div key={group}>
                                                        <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                            {t(group === 'standard'
                                                                ? 'connectorDetails.connection.recommended'
                                                                : 'connectorDetails.connection.advanced')}
                                                        </p>
                                                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                                                            {items.map((item) => (
                                                                <div key={item.canonicalModeId} className="rounded-lg border border-ide-border px-3 py-2.5">
                                                                    <div className="flex items-center justify-between gap-2">
                                                                        <p className="text-sm font-semibold text-ide-text">{t(item.labelKey)}</p>
                                                                        {item.isPrimary && (
                                                                            <span className="rounded-full border border-ide-border px-2 py-0.5 text-[10px] text-ide-muted">
                                                                                {t('connectorDetails.connection.default')}
                                                                            </span>
                                                                        )}
                                                                    </div>
                                                                    <p className="mt-1 text-xs leading-5 text-ide-muted">{t(item.descriptionKey)}</p>
                                                                    <details className="mt-2">
                                                                        <summary className="cursor-pointer text-[11px] font-medium text-ide-accent">
                                                                            {t('connectorDetails.connection.technical')}
                                                                        </summary>
                                                                        <dl className="mt-2 space-y-1 text-[11px] text-ide-muted">
                                                                            <div className="flex justify-between gap-3">
                                                                                <dt>{t('connectorDetails.connection.canonicalMode')}</dt>
                                                                                <dd className="break-all text-right font-mono">{item.canonicalModeId}</dd>
                                                                            </div>
                                                                            <div className="flex justify-between gap-3">
                                                                                <dt>{t('connectorDetails.connection.runtimeAction')}</dt>
                                                                                <dd className="break-all text-right font-mono">{item.legacyActionAlias}</dd>
                                                                            </div>
                                                                            {item.mode && (
                                                                                <>
                                                                                    <div className="flex justify-between gap-3">
                                                                                        <dt>{t('connectorDetails.connection.applicationOwnership')}</dt>
                                                                                        <dd className="break-all text-right font-mono">{item.mode.application_ownership}</dd>
                                                                                    </div>
                                                                                    <div className="flex justify-between gap-3">
                                                                                        <dt>{t('connectorDetails.connection.protocol')}</dt>
                                                                                        <dd className="break-all text-right font-mono">{item.mode.protocol}</dd>
                                                                                    </div>
                                                                                </>
                                                                            )}
                                                                        </dl>
                                                                    </details>
                                                                </div>
                                                            ))}
                                                        </div>
                                                    </div>
                                                )
                                            })}
                                        </div>
                                    ) : (
                                        <p className="rounded-lg border border-ide-error/30 px-3 py-2 text-xs leading-5 text-ide-error">
                                            {t('connectorDetails.connection.blocked')}
                                        </p>
                                    )}
                                </section>
                            )}
                            {filteredConnectorActions.length > 0 && (
                                <section className="connector-details-action-section">
                                    <div className="connector-details-action-section-header">
                                        <div className="connector-details-action-section-copy">
                                            <p className="connector-details-action-kicker">
                                                {t('connectorDetails.capabilities.actionSection')}
                                            </p>
                                            <h3 className="connector-details-action-heading">{t('connectorDetails.capabilities.actionTitle')}</h3>
                                            <p className="connector-details-action-summary">
                                                {capabilitySurface.summary || t('connectorDetails.capabilities.actionDescription')}
                                            </p>
                                        </div>
                                        {capabilitySurface.operatingPattern && (
                                            <span className="connector-details-operating-pattern">
                                                {humanizeToken(capabilitySurface.operatingPattern)}
                                            </span>
                                        )}
                                    </div>
                                    <div className={clsx(
                                        'connector-details-action-grid',
                                        filteredConnectorActions.length > 1 && 'connector-details-action-grid--multi',
                                    )}>
                                        {filteredConnectorActions.map(renderActionCard)}
                                    </div>
                                </section>
                            )}
                            {showConnectorDetailsPanel && (
                                <section className="rounded-xl border border-ide-border p-3.5">
                                    <div className="mb-3 flex items-center gap-2">
                                        <div className="rounded-lg border border-ide-border bg-ide-bg p-1.5 text-ide-accent">
                                            <Info size={13} />
                                        </div>
                                        <h3 className="text-sm font-semibold text-ide-text">{t('connectorDetails.details.title')}</h3>
                                    </div>

                                    {connectorDetailsLinks.length > 0 && (
                                        <div className="mb-3 flex flex-wrap gap-2">
                                            {connectorDetailsLinks.map((link) => (
                                                <a
                                                    key={link.key}
                                                    href={link.url}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    title={t('connectorDetails.details.openLinkTitle', { label: link.label })}
                                                    className="inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[11px] font-medium text-ide-accent transition-colors hover:bg-ide-accent hover:text-white"
                                                >
                                                    <ExternalLink size={12} />
                                                    <span>{link.label}</span>
                                                </a>
                                            ))}
                                        </div>
                                    )}

                                    {connectorDetailsFacts.length > 0 && (
                                        <div className="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
                                            {connectorDetailsFacts.map((fact) => (
                                                <div key={fact.key} className="rounded-lg border border-ide-border px-3 py-2">
                                                    <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">{fact.label}</p>
                                                    <p className="mt-1 break-all text-xs text-ide-text">{fact.value}</p>
                                                </div>
                                            ))}
                                        </div>
                                    )}

                                    {connectorCapabilities.length > 0 && (
                                        <div className="mb-3">
                                            <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                {t('connectorDetails.details.capabilities')}
                                            </p>
                                            <div className="flex flex-wrap gap-1.5">
                                                {connectorCapabilities.map((capability) => (
                                                    <span
                                                        key={capability}
                                                        className="inline-flex items-center rounded-full border border-ide-border bg-ide-bg px-2.5 py-1 text-[11px] font-medium text-ide-text"
                                                    >
                                                        {resolveCapabilityLabel(capability, t)}
                                                    </span>
                                                ))}
                                            </div>
                                        </div>
                                    )}

                                    {connectorCapabilityDocs.length > 0 && (
                                        <div className="mb-3">
                                            <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                {t('connectorDetails.details.capabilityDocs')}
                                            </p>
                                            <div className="flex flex-wrap gap-2">
                                                {connectorCapabilityDocs.map((item) => (
                                                    <a
                                                        key={`${item.capability}-${item.url}`}
                                                        href={item.url}
                                                        target="_blank"
                                                        rel="noopener noreferrer"
                                                        title={t('connectorDetails.details.openLinkTitle', { label: item.label })}
                                                        className="inline-flex items-center gap-1.5 rounded-lg border border-ide-border bg-ide-bg px-2.5 py-1.5 text-[11px] font-medium text-ide-text transition-colors hover:border-ide-accent hover:text-ide-accent"
                                                    >
                                                        <ExternalLink size={12} />
                                                        <span>{item.label}</span>
                                                    </a>
                                                ))}
                                            </div>
                                        </div>
                                    )}

                                    {connectorScopes.length > 0 && (
                                        <div className="mb-3">
                                            <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                {t('connectorDetails.details.scopes')}
                                            </p>
                                            <div className="max-h-32 space-y-1 overflow-y-auto rounded-lg border border-ide-border px-3 py-2">
                                                {connectorScopes.map((scope) => (
                                                    <code key={scope} className="block break-all text-[11px] text-ide-muted">
                                                        {scope}
                                                    </code>
                                                ))}
                                            </div>
                                        </div>
                                    )}

                                    {connectorNotes && (
                                        <div>
                                            <p className="mb-2 text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                {t('connectorDetails.details.notes')}
                                            </p>
                                            <p className="rounded-lg border border-ide-border px-3 py-2 text-xs leading-5 text-ide-text">
                                                {connectorNotes}
                                            </p>
                                        </div>
                                    )}
                                </section>
                            )}

                            {areToolsLoading ? (
                                <div className="flex min-h-[180px] flex-col items-center justify-center gap-3 text-ide-muted">
                                    <Loader2 size={24} className="animate-spin text-ide-accent" />
                                    <p className="text-xs">{t('connectorDetails.capabilities.loading')}</p>
                                </div>
                            ) : (hasCapabilitySurface ? detailToolGroups.length > 0 : filteredTools.length > 0) ? (
                                hasCapabilitySurface ? (
                                    <div className="space-y-2.5">
                                        {detailToolGroups.length > 0 && (
                                            <section className="rounded-xl border border-ide-border p-3.5">
                                                <div className="mb-3 flex items-center justify-between gap-3">
                                                    <div>
                                                        <p className="text-[10px] font-semibold uppercase tracking-[0.16em] text-ide-muted">
                                                            {t('connectorDetails.capabilities.detailTools')}
                                                        </p>
                                                        <p className="mt-1 text-xs text-ide-muted">{t('connectorDetails.capabilities.detailToolsDescription')}</p>
                                                    </div>
                                                    {capabilitySurface.policySurfaces.length > 0 && (
                                                        <span className="rounded-full border border-ide-border bg-ide-bg px-2.5 py-1 text-[10px] font-medium text-ide-muted">
                                                            {t('connectorDetails.capabilities.policySurfaces')}: {capabilitySurface.policySurfaces.length}
                                                        </span>
                                                    )}
                                                </div>
                                                <div className="space-y-2">
                                                    {detailToolGroups.map((group) => (
                                                        <details key={group.id} className="rounded-xl border border-ide-border p-3" open={!group.collapsed}>
                                                            <summary className="cursor-pointer select-none text-sm font-semibold text-ide-text">
                                                                {group.label}
                                                                <span className="ml-2 text-[10px] font-medium text-ide-muted">({group.tools.length})</span>
                                                            </summary>
                                                            {group.description && (
                                                                <p className="mt-2 text-xs leading-5 text-ide-muted">{group.description}</p>
                                                            )}
                                                            <div className="mt-3 grid grid-cols-1 gap-2.5">
                                                                {group.tools.map(renderToolRow)}
                                                            </div>
                                                        </details>
                                                    ))}
                                                </div>
                                            </section>
                                        )}
                                    </div>
                                ) : (
                                    <div className="grid grid-cols-1 gap-2.5">
                                        {filteredTools.map(renderToolRow)}
                                    </div>
                                )
                            ) : filteredConnectorActions.length > 0 ? null : (
                                <div className="flex flex-col items-center justify-center min-h-[200px] border-2 border-dashed border-ide-border/50 rounded-xl m-2">
                                    <div className="p-4 rounded-full bg-ide-bg border border-ide-border mb-3">
                                        <Wrench size={24} className="opacity-40" />
                                    </div>
                                    <p className="text-sm font-medium">{t('connectorDetails.capabilities.emptyTitle')}</p>
                                    <p className="text-xs opacity-70 mt-1">
                                        {searchTerm
                                            ? t('connectorDetails.capabilities.emptyWithSearch')
                                            : hasDeclaredCapabilities
                                                ? t('connectorDetails.capabilities.emptyDeclaredNoRegistration')
                                                : t('connectorDetails.capabilities.emptyRegistrationUnknown')}
                                    </p>
                                    {!searchTerm && (
                                        <button onClick={() => loadConnectorTools(connector.id)} className="mt-4 px-4 py-2 text-xs font-medium bg-ide-bg border border-ide-border rounded-lg transition-colors">
                                            {t('connectorDetails.actions.reload')}
                                        </button>
                                    )}
                                </div>
                            )}
                        </div>
                    ) : showSettings ? (
                        settingsContent
                    ) : (
                        skillsContent
                    )}
                </div>

                {/* Footer — 인라인(인패널)에서는 헤더의 뒤로가기가 닫기를 대신한다. */}
                {!inline && (
                    <div className="connector-details-modal-footer px-5 py-4 border-t border-ide-border flex justify-end">
                        <button onClick={onClose} className="btn-secondary px-6 py-2 h-9 text-xs font-medium hover:bg-ide-hover transition-colors rounded-lg">{t('connectorDetails.actions.close')}</button>
                    </div>
                )}
            </div>
    )

    if (inline) return detailSurface

    return (
        <div className="modal-overlay-heavy z-modal">
            {detailSurface}
        </div>
    )
}
