import type {
  ConnectorAuthCapability,
  ConnectorAvailability,
  ConnectorProviderHealth,
} from '../../../api/integrationOps.contract'

export interface ConnectorProviderGroupingMetadata {
  provider_group?: unknown
  provider_group_id?: unknown
  provider_group_name?: unknown
  provider_surface?: unknown
  lifecycle?: unknown
  api_compatibility?: unknown
  credential_profile?: unknown
  service_capabilities?: unknown
  capability_surface?: unknown
  capabilities?: unknown
  base_url?: unknown
  api_base_url?: unknown
  endpoint?: unknown
  endpoint_url?: unknown
  [key: string]: unknown
}

export interface ProviderGroupableConnector {
  id: string
  display_name?: string
  auth_mode?: string
  selected_auth_mode?: string
  auth_capability?: ConnectorAuthCapability
  availability?: ConnectorAvailability
  auth_modes?: string[]
  available_auth_modes?: string[]
  auth_type?: string
  token_env?: string
  connector_type?: string | null
  type?: string | null
  is_connected?: boolean
  provider_health?: ConnectorProviderHealth | null
  metadata?: ConnectorProviderGroupingMetadata | null
}

export interface ResolvedProviderGroup {
  id: string
  name: string
  credentialProfile?: string
  credentialProfiles: string[]
  serviceCapabilities: string[]
}

export interface ResolvedConnectorProviderMetadata {
  providerSurface: string | null
  endpoint: string | null
  credentialProfile: string | null
  lifecycleStatus: string | null
  deprecated: boolean
  readOnly: boolean
  primary: boolean
  replacementId: string | null
  replacementName: string | null
  apiCompatible: boolean | null
  apiCompatibilityReason: string | null
  serviceCapabilities: string[]
}

export interface ProviderGroupedConnectorEntry<T> {
  kind: 'provider_group'
  group: ResolvedProviderGroup
  entries: T[]
}

export interface UngroupedConnectorEntry<T> {
  kind: 'connector'
  entry: T
}

export type ConnectorProviderProjection<T> = ProviderGroupedConnectorEntry<T> | UngroupedConnectorEntry<T>
export type ConnectorProviderSurfaceTier = 'native' | 'mcp' | 'external'

export type ConnectorConnectionPresentation = 'disconnected' | 'connected' | 'credential_saved_unverified'

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

function normalizeIdentifier(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  return normalized || null
}

function normalizeDisplayName(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const normalized = value.trim()
  return normalized || null
}

function normalizeBoolean(value: unknown): boolean | null {
  if (typeof value === 'boolean') return value
  if (typeof value !== 'string') return null
  const normalized = value.trim().toLowerCase()
  if (normalized === 'true' || normalized === 'yes') return true
  if (normalized === 'false' || normalized === 'no') return false
  return null
}


export function hasAuthoritativeProviderVerification(
  projection: Pick<ProviderGroupableConnector, 'provider_health'> | null | undefined,
): boolean {
  return normalizeIdentifier(projection?.provider_health?.status) === 'healthy'
}

function normalizeStringList(value: unknown): string[] {
  const result: string[] = []
  const add = (candidate: unknown) => {
    const normalized = normalizeDisplayName(candidate)
    if (normalized && !result.includes(normalized)) result.push(normalized)
  }

  if (Array.isArray(value)) {
    value.forEach((item) => {
      if (isRecord(item)) add(item.id ?? item.name ?? item.label ?? item.capability)
      else add(item)
    })
    return result
  }

  if (isRecord(value)) {
    Object.entries(value).forEach(([key, entry]) => {
      if (entry === true) add(key)
      else if (isRecord(entry) && entry.enabled !== false) add(entry.id ?? entry.name ?? entry.label ?? key)
    })
  }
  return result
}

function firstText(...values: unknown[]): string | null {
  for (const value of values) {
    const normalized = normalizeDisplayName(value)
    if (normalized) return normalized
  }
  return null
}

function firstBoolean(...values: unknown[]): boolean | null {
  for (const value of values) {
    const normalized = normalizeBoolean(value)
    if (normalized !== null) return normalized
  }
  return null
}

function mergeUniqueStrings(first: string[], second: string[]): string[] {
  const merged = [...first]
  for (const item of second) {
    if (!merged.includes(item)) merged.push(item)
  }
  return merged
}

function summarizeCredentialProfiles(profiles: string[]): string | undefined {
  if (profiles.length === 0) return undefined
  if (profiles.length === 1) return profiles[0]
  return `${profiles.length} credential profiles`
}

function mergeProviderGroup(existing: ResolvedProviderGroup, next: ResolvedProviderGroup): ResolvedProviderGroup {
  const credentialProfiles = mergeUniqueStrings(existing.credentialProfiles, next.credentialProfiles)
  return {
    ...existing,
    credentialProfile: summarizeCredentialProfiles(credentialProfiles),
    credentialProfiles,
    serviceCapabilities: mergeUniqueStrings(existing.serviceCapabilities, next.serviceCapabilities),
  }
}

function resolveReplacement(lifecycle: Record<string, unknown>, metadata: ConnectorProviderGroupingMetadata): {
  id: string | null
  name: string | null
} {
  const rawReplacement = lifecycle.replacement
    ?? lifecycle.replaced_by
    ?? metadata.replacement
    ?? metadata.replaced_by
  if (isRecord(rawReplacement)) {
    return {
      id: firstText(rawReplacement.connector_id, rawReplacement.id),
      name: firstText(rawReplacement.display_name, rawReplacement.name, rawReplacement.label),
    }
  }
  const replacementText = normalizeDisplayName(rawReplacement)
  return {
    id: firstText(lifecycle.replacement_connector_id, metadata.replacement_connector_id, replacementText),
    name: firstText(lifecycle.replacement_display_name, metadata.replacement_display_name),
  }
}

export function resolveConnectorProviderMetadata(connector: ProviderGroupableConnector): ResolvedConnectorProviderMetadata {
  const metadata = isRecord(connector.metadata) ? connector.metadata : {}
  const lifecycle = isRecord(metadata.lifecycle) ? metadata.lifecycle : {}
  const providerSurface = isRecord(metadata.provider_surface) ? metadata.provider_surface : {}
  const apiCompatibility = isRecord(metadata.api_compatibility) ? metadata.api_compatibility : {}
  const capabilitySurface = isRecord(metadata.capability_surface) ? metadata.capability_surface : {}
  const lifecycleStatus = firstText(
    typeof metadata.lifecycle === 'string' ? metadata.lifecycle : null,
    lifecycle.status,
    lifecycle.state,
    lifecycle.stage,
  )
  const normalizedLifecycleStatus = lifecycleStatus?.toLowerCase().replace(/[\s-]+/g, '_') || ''
  const replacement = resolveReplacement(lifecycle, metadata)
  const deprecated = firstBoolean(
    lifecycle.deprecated,
    lifecycle.is_deprecated,
    metadata.deprecated,
    metadata.is_deprecated,
  ) === true || normalizedLifecycleStatus === 'deprecated' || normalizedLifecycleStatus === 'legacy'
  const readOnly = firstBoolean(
    lifecycle.read_only,
    lifecycle.readOnly,
    providerSurface.read_only,
    providerSurface.readOnly,
    capabilitySurface.read_only,
    capabilitySurface.readOnly,
    metadata.read_only,
    metadata.readOnly,
  ) === true
  const primary = firstBoolean(
    lifecycle.primary,
    lifecycle.is_primary,
    providerSurface.primary,
    providerSurface.is_primary,
    metadata.primary,
    metadata.is_primary,
  ) === true || normalizedLifecycleStatus === 'canonical' || normalizedLifecycleStatus === 'primary'
  // `legacy_compatible` is the canonical manifest field on a current surface and
  // answers whether that surface is compatible with its declared legacy peer.
  // Its polarity is direct: false means incompatible, not "legacy disabled".
  const apiCompatible = firstBoolean(
    apiCompatibility.compatible,
    apiCompatibility.is_compatible,
    apiCompatibility.legacy_compatible,
  )
  const serviceCapabilities = mergeUniqueStrings(
    normalizeStringList(metadata.service_capabilities),
    mergeUniqueStrings(
      normalizeStringList(metadata.capabilities),
      normalizeStringList(capabilitySurface.service_capabilities),
    ),
  )

  return {
    providerSurface: firstText(
      typeof metadata.provider_surface === 'string' ? metadata.provider_surface : null,
      providerSurface.display_name,
      providerSurface.name,
      providerSurface.label,
      providerSurface.id,
      metadata.api_surface,
    ),
    endpoint: firstText(
      metadata.base_url,
      metadata.api_base_url,
      metadata.endpoint_url,
      metadata.endpoint,
      providerSurface.base_url,
      providerSurface.api_base_url,
      providerSurface.endpoint_url,
      providerSurface.endpoint,
      providerSurface.url,
      apiCompatibility.package_base_url,
      apiCompatibility.base_url,
    ),
    credentialProfile: firstText(
      metadata.credential_profile,
      providerSurface.credential_profile,
      connector.token_env,
    ),
    lifecycleStatus,
    deprecated,
    readOnly,
    primary,
    replacementId: replacement.id,
    replacementName: replacement.name,
    apiCompatible,
    apiCompatibilityReason: firstText(apiCompatibility.reason, apiCompatibility.detail, apiCompatibility.message),
    serviceCapabilities,
  }
}

export function hasDeclaredConnectorCapabilities(connector: ProviderGroupableConnector): boolean {
  const metadata = isRecord(connector.metadata) ? connector.metadata : {}
  const capabilitySurface = isRecord(metadata.capability_surface) ? metadata.capability_surface : {}
  if (resolveConnectorProviderMetadata(connector).serviceCapabilities.length > 0) return true
  if (Array.isArray(capabilitySurface.actions) && capabilitySurface.actions.length > 0) return true
  if (Array.isArray(capabilitySurface.detail_groups) && capabilitySurface.detail_groups.length > 0) return true
  if (Array.isArray(capabilitySurface.tool_groups) && capabilitySurface.tool_groups.length > 0) return true
  if (Array.isArray(capabilitySurface.expected_tools) && capabilitySurface.expected_tools.length > 0) return true
  for (const value of [
    capabilitySurface.exposed_tool_count,
    capabilitySurface.package_tool_count,
    metadata.tools_available,
  ]) {
    if (typeof value === 'number' && value > 0) return true
  }
  return false
}

export function resolveConnectorProviderGroup(connector: ProviderGroupableConnector): ResolvedProviderGroup | null {
  const metadata = connector.metadata && typeof connector.metadata === 'object' ? connector.metadata : null
  if (!metadata) return null

  const rawGroup = metadata.provider_group
  let id: string | null = null
  let name: string | null = null
  let credentialProfile = normalizeDisplayName(metadata.credential_profile) || undefined
  let serviceCapabilities = normalizeStringList(metadata.service_capabilities)

  if (typeof rawGroup === 'string') {
    id = normalizeIdentifier(rawGroup)
    name = normalizeDisplayName(rawGroup)
  } else if (rawGroup && typeof rawGroup === 'object' && !Array.isArray(rawGroup)) {
    const groupRecord = rawGroup as Record<string, unknown>
    id = normalizeIdentifier(groupRecord.id)
    name = normalizeDisplayName(groupRecord.name)
    credentialProfile = normalizeDisplayName(groupRecord.credential_profile) || credentialProfile
    const groupCapabilities = normalizeStringList(groupRecord.service_capabilities)
    if (groupCapabilities.length > 0) serviceCapabilities = groupCapabilities
  }

  id = id || normalizeIdentifier(metadata.provider_group_id)
  name = name || normalizeDisplayName(metadata.provider_group_name)

  if (!id || !name) return null

  const credentialProfiles = credentialProfile ? [credentialProfile] : []

  return {
    id,
    name,
    credentialProfile,
    credentialProfiles,
    serviceCapabilities,
  }
}


export function isXbrushProviderConnector(connector: ProviderGroupableConnector): boolean {
  // Canonical provider verification belongs only to the Public API connector.
  // A shared provider group is presentation metadata, not lifecycle identity.
  return connector.id === 'xbrush'
}

export function isLegacyXbrushRunMcpConnector(connector: ProviderGroupableConnector): boolean {
  return connector.id === 'xbrush_run_mcp'
}

export function isXbrushManualTokenConnector(connector: ProviderGroupableConnector): boolean {
  if (!isXbrushProviderConnector(connector)) return false

  const modes = [
    ...(Array.isArray(connector.auth_capability?.supported_modes)
      ? connector.auth_capability.supported_modes
        .filter((mode) => mode?.selectable === true)
        .flatMap((mode) => [mode.id, mode.legacy_alias])
      : []),
    ...(Array.isArray(connector.available_auth_modes) ? connector.available_auth_modes : []),
    ...(Array.isArray(connector.auth_modes) ? connector.auth_modes : []),
    connector.selected_auth_mode,
    connector.auth_mode,
    connector.auth_type,
  ]
    .map((mode) => normalizeIdentifier(mode))
    .filter((mode): mode is string => Boolean(mode))

  return modes.includes('token') || modes.includes('bearer')
}

export function resolveConnectorConnectionPresentation(
  connector: ProviderGroupableConnector,
): ConnectorConnectionPresentation {
  if (connector.is_connected !== true) return 'disconnected'
  if (isXbrushManualTokenConnector(connector) && !hasAuthoritativeProviderVerification(connector)) {
    return 'credential_saved_unverified'
  }
  return 'connected'
}

export function resolveConnectorProviderSurfaceTier(connector: ProviderGroupableConnector): ConnectorProviderSurfaceTier {
  const connectorType = normalizeDisplayName(connector.connector_type || connector.type)?.toLowerCase() || ''
  if (connectorType === 'native') return 'native'
  // Provider-grouped connectors are external SaaS/provider capabilities even when
  // an individual capability is implemented through MCP under the hood. This is a
  // Studio projection only; runtime connector ids/auth modes remain backend-owned.
  if (resolveConnectorProviderGroup(connector)) return 'external'
  if (connectorType === 'mcp' || connector.id.toLowerCase().startsWith('mcp-')) return 'mcp'
  return 'external'
}

function providerEntryOrder(connector: ProviderGroupableConnector): number {
  const metadata = resolveConnectorProviderMetadata(connector)
  if (metadata.deprecated) return 30
  if (metadata.primary) return 0
  return 10
}

export function projectConnectorsByProviderGroup<T extends { connector: ProviderGroupableConnector }>(
  entries: T[],
): ConnectorProviderProjection<T>[] {
  const order: Array<{ type: 'group'; id: string } | { type: 'single'; index: number }> = []
  const grouped = new Map<string, { group: ResolvedProviderGroup; entries: Array<{ entry: T; inputIndex: number }> }>()
  const singles: T[] = []

  entries.forEach((entry, inputIndex) => {
    const group = resolveConnectorProviderGroup(entry.connector)
    if (!group) {
      const index = singles.push(entry) - 1
      order.push({ type: 'single', index })
      return
    }

    const existing = grouped.get(group.id)
    if (existing) {
      existing.group = mergeProviderGroup(existing.group, group)
      existing.entries.push({ entry, inputIndex })
    } else {
      grouped.set(group.id, { group, entries: [{ entry, inputIndex }] })
      order.push({ type: 'group', id: group.id })
    }
  })

  return order.map((item) => {
    if (item.type === 'single') {
      return { kind: 'connector', entry: singles[item.index] } satisfies UngroupedConnectorEntry<T>
    }
    const group = grouped.get(item.id)
    if (!group) throw new Error(`Provider group disappeared: ${item.id}`)
    const sortedEntries = [...group.entries]
      .sort((a, b) => providerEntryOrder(a.entry.connector) - providerEntryOrder(b.entry.connector) || a.inputIndex - b.inputIndex)
      .map(({ entry }) => entry)
    return { kind: 'provider_group', group: group.group, entries: sortedEntries } satisfies ProviderGroupedConnectorEntry<T>
  })
}
